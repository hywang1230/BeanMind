"""Single writer. Publish validated files, then roll forward from a durable manifest."""

import fcntl
import json
import os
import shutil
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from beancount.core import data, flags

from backend.persistence.projection import Projection, fingerprints
from .format import ACCOUNTS, COMMODITIES, MAIN, is_valid_account, main_text, month_path, uuid7
from .loader_adapter import InvalidLedger, load, read_manifest


class WriteConflict(RuntimeError):
    pass


class Unconfirmed(RuntimeError):
    pass


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    _sync(path.parent)


def _hash(path):
    return sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _now():
    return datetime.now(timezone.utc).isoformat()


class LedgerTransactionCoordinator:
    def __init__(self, projection: Projection):
        self.projection = projection
        self.root = projection.root
        self.stage = self.root.with_name("." + self.root.name + ".pending")
        self.engine = projection.engine

    @contextmanager
    def writer_slot(self):
        with self.projection.lock:
            if self.root.is_symlink() or self.stage.is_symlink():
                raise WriteConflict("Redirected ledger")
            self.root.parent.mkdir(exist_ok=True, parents=True)
            # Lock the parent inode: the ledger directory may not exist at bootstrap.
            fd = os.open(self.root.parent, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def operation(self, operation_id):
        with self.engine.connect() as db:
            row = (
                db.exec_driver_sql(
                    "SELECT operation_id,op_type,state,result_id,error_code FROM app_write_operations WHERE operation_id=?",
                    (str(operation_id),),
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def _state(self, key, state):
        with self.engine.begin() as db:
            if state == "FILES_COMMITTED":
                db.exec_driver_sql("UPDATE proj_meta SET value='DIRTY' WHERE key='state'")
            db.exec_driver_sql(
                "UPDATE app_write_operations SET state=?,updated_at=?,error_code=? WHERE operation_id=?",
                (state, _now(), "PREPARE_ABORTED" if state == "FAILED" else None, key),
            )

    def _publish(self, manifest):
        for name, (old, new) in manifest["changes"].items():
            dest = self.root / name
            source = self.stage / "candidate" / name
            if (
                dest.resolve() != self.root.resolve() / name
                or source.resolve() != self.stage.resolve() / "candidate" / name
            ):
                raise WriteConflict("Redirected file")
            current = _hash(dest)
            if current == new:
                continue
            if current != old or _hash(source) != new:
                raise WriteConflict("Conflicting external change")
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, dest)
            for directory in dest.parents:
                _sync(directory)
                if directory == self.root.parent:
                    break
        self._state(manifest["id"], "PROJECTION_PENDING")

    def recover(self):
        with self.writer_slot():
            self._recover()

    def _clear(self):
        if self.stage.exists():
            shutil.rmtree(self.stage)
            _sync(self.root.parent)

    def _recover(self):
        with self.engine.connect() as db:
            pending = db.exec_driver_sql(
                "SELECT operation_id,state FROM app_write_operations WHERE state NOT IN ('COMPLETED','FAILED')"
            ).all()
        if not pending:
            if self.stage.exists():
                marker = self.stage / "owner"
                if not marker.is_file() or marker.read_text() != "BeanMind v5":
                    raise WriteConflict("Unrecognized staging directory")
                self._clear()
            return
        if len(pending) != 1:
            raise WriteConflict("Ambiguous pending operations")
        key, state = pending[0]
        if state == "PREPARED":
            self._state(key, "FAILED")
        else:
            if state == "FILES_COMMITTED":
                manifest = json.loads((self.stage / "manifest.json").read_text())
                if manifest["id"] != key:
                    raise WriteConflict("Unexpected manifest")
                main_text(
                    manifest["currency"],
                    {ACCOUNTS, COMMODITIES} | (set(manifest["changes"]) - {MAIN}),
                )
                self._publish(manifest)
            manifest = json.loads((self.stage / "manifest.json").read_text())
            main_text(
                manifest["currency"], {ACCOUNTS, COMMODITIES} | (set(manifest["changes"]) - {MAIN})
            )
            if manifest["id"] != key or any(
                (self.root / name).resolve() != self.root.resolve() / name
                or _hash(self.root / name) != new
                for name, (_, new) in manifest["changes"].items()
            ):
                raise WriteConflict("Published snapshot differs from manifest")
            if state != "PROJECTION_READY" or self.projection.check()["state"] != "READY":
                self.projection.rebuild()
                self._state(key, "PROJECTION_READY")
            self._state(key, "COMPLETED")
        self._clear()

    def _existing(self, key, op_type):
        self._recover()
        previous = self.operation(key)
        if previous and (previous["op_type"] != op_type or previous["state"] != "COMPLETED"):
            raise WriteConflict("Operation ID already used")
        return previous

    def initialize(self, operation_id: UUID, files: dict[str, str]):
        with self.writer_slot():
            key = str(operation_id)
            previous = self._existing(key, "bootstrap")
            if previous:
                return previous
            if self.root.exists() and any(self.root.iterdir()):
                raise WriteConflict("Not an empty ledger")
            if MAIN not in files:
                raise InvalidLedger("Missing manifest")
            main_text("CNY", set(files) - {MAIN})
            return self._commit(key, "bootstrap", None, files, {}, False)

    def replace(
        self,
        operation_id: UUID,
        op_type: str,
        changes: dict[str, str],
        expected: dict,
        result_id=None,
    ):
        """Internal L3 command. Require a complete source fingerprint, not a stale editor copy."""
        with self.writer_slot():
            key = str(operation_id)
            previous = self._existing(key, op_type)
            if previous:
                return previous
            before = fingerprints(self.root)
            if before != expected:
                raise WriteConflict("Stale snapshot")
            currency, paths = read_manifest(self.root)
            if MAIN in changes or not changes:
                raise InvalidLedger("Invalid change set")
            updated = main_text(currency, set(paths) | set(changes))
            if set(changes) - set(paths):
                changes = {**changes, MAIN: updated}
            return self._commit(key, op_type, result_id, changes, before, False)

    def append_simple(
        self,
        operation_id: UUID,
        day: date,
        debit: str,
        credit: str,
        amount: Decimal,
        currency: str,
        narration: str,
    ):
        if not amount.is_finite() or amount <= 0 or debit == credit:
            raise InvalidLedger("Invalid simple transaction")
        return self.append_transaction(
            operation_id,
            day,
            [
                {"account": debit, "amount": amount, "currency": currency},
                {"account": credit, "amount": amount.copy_negate(), "currency": currency},
            ],
            narration,
        )

    def append_transaction(
        self,
        operation_id: UUID,
        day: date,
        postings: list[dict],
        narration: str = "",
        *,
        payee: str | None = None,
        flag: str = "*",
        tags: list[str] | tuple[str, ...] = (),
        links: list[str] | tuple[str, ...] = (),
        tx_kind: str | None = None,
        meta: dict[str, str] | None = None,
        op_type: str = "tx_create",
    ):
        from .format import slug as check_slug

        with self.writer_slot():
            key = str(operation_id)
            previous = self._existing(key, op_type)
            if previous:
                return previous
            if (
                flag not in ("*", "!")
                or not isinstance(narration, str)
                or any(ord(c) < 32 for c in narration)
                or (payee is not None and (not isinstance(payee, str) or any(ord(c) < 32 for c in payee)))
                or not postings
                or len(postings) < 2
            ):
                raise InvalidLedger("Invalid transaction header or postings")
            if tx_kind is not None and tx_kind not in {
                "expense",
                "income",
                "transfer",
                "reimburse_out",
                "reimburse_in",
                "refund",
                "adjustment",
                "opening",
                "split",
            }:
                raise InvalidLedger("Invalid tx_kind")
            clean_tags = sorted({check_slug(t) for t in tags})
            clean_links = sorted({check_slug(lk) for lk in links})
            clean_meta: dict[str, str] = {}
            if meta:
                for mk, mv in meta.items():
                    if (
                        not isinstance(mk, str)
                        or not mk
                        or mk in ("bm_id", "tx_kind")
                        or not mk[0].islower()
                        or not all(ch.isalnum() or ch in "_-" for ch in mk)
                        or not isinstance(mv, str)
                        or any(ord(c) < 32 for c in mv)
                    ):
                        raise InvalidLedger("Invalid transaction metadata")
                    clean_meta[mk] = mv

            before = fingerprints(self.root)
            drift = self.projection.check()
            fast = drift["state"] == "READY"
            if not fast:
                self.projection.rebuild()

            has_price = False
            parsed_postings = []
            with self.engine.connect() as db:
                precisions = dict(
                    db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()
                )
                for p in postings:
                    acct = p.get("account", "")
                    amt = p.get("amount")
                    curr = p.get("currency", "")
                    total_price = p.get("total_price")
                    unit_price = p.get("unit_price")
                    price_currency = p.get("price_currency")
                    pflag = p.get("flag")
                    if (
                        not is_valid_account(acct)
                        or not isinstance(amt, Decimal)
                        or not amt.is_finite()
                        or amt == 0
                        or not isinstance(curr, str)
                        or curr not in precisions
                        or -amt.as_tuple().exponent > precisions[curr]
                        or pflag not in (None, "*", "!")
                    ):
                        raise InvalidLedger("Invalid posting")
                    if total_price is not None and unit_price is not None:
                        raise InvalidLedger("Ambiguous posting price")
                    if total_price is not None or unit_price is not None:
                        has_price = True
                        fast = False
                        pval = total_price if total_price is not None else unit_price
                        if (
                            not isinstance(pval, Decimal)
                            or not pval.is_finite()
                            or pval <= 0
                            or not isinstance(price_currency, str)
                            or price_currency not in precisions
                            or price_currency == curr
                            or (total_price is not None and -pval.as_tuple().exponent > precisions[price_currency])
                        ):
                            raise InvalidLedger("Invalid posting price")
                    elif price_currency is not None:
                        raise InvalidLedger("Price currency without price")

                    row = db.exec_driver_sql(
                        "SELECT open_date,close_date,currencies_json FROM proj_accounts WHERE name=?",
                        (acct,),
                    ).one_or_none()
                    if (
                        not row
                        or row[0] > day.isoformat()
                        or (row[1] and row[1] <= day.isoformat())
                    ):
                        raise InvalidLedger("Inactive account")
                    allowed = json.loads(row[2])
                    if allowed and curr not in allowed:
                        raise InvalidLedger("Currency not allowed for account")
                    if acct.partition(":")[0] not in ("Expenses", "Income", "Assets", "Liabilities"):
                        fast = False
                    if db.exec_driver_sql(
                        "SELECT 1 FROM proj_assertions WHERE assert_date>=? AND (account=? OR ? LIKE account||':%') LIMIT 1",
                        (day.isoformat(), acct, acct),
                    ).first():
                        fast = False
                    parsed_postings.append(
                        (acct, amt, curr, total_price, unit_price, price_currency, pflag)
                    )
                if (
                    db.exec_driver_sql(
                        "SELECT 1 FROM proj_assertions WHERE has_pad=1 LIMIT 1"
                    ).first()
                    or db.exec_driver_sql(
                        "SELECT 1 FROM proj_postings WHERE cost_dec IS NOT NULL LIMIT 1"
                    ).first()
                ):
                    fast = False

            def _fmt(val: Decimal, code: str) -> str:
                if has_price and precisions[code] > 0 and -val.as_tuple().exponent < precisions[code]:
                    return format(val.quantize(Decimal(10) ** -precisions[code]), "f")
                return format(val, "f")

            clean_payee = payee.strip() if payee and payee.strip() else None
            header = f"{day} {flag} "
            if clean_payee is not None:
                header += f"{json.dumps(clean_payee, ensure_ascii=False)} {json.dumps(narration, ensure_ascii=False)}"
            else:
                header += json.dumps(narration, ensure_ascii=False)
            for tag in clean_tags:
                header += f" #{tag}"
            for lk in clean_links:
                header += f" ^{lk}"

            identifier = str(uuid7())
            lines = [header, f'  bm_id: "{identifier}"']
            if tx_kind:
                lines.append(f'  tx_kind: "{tx_kind}"')
            for mk, mv in clean_meta.items():
                lines.append(f"  {mk}: {json.dumps(mv, ensure_ascii=False)}")
            for acct, amt, curr, total_price, unit_price, price_currency, pflag in parsed_postings:
                prefix = f"  {pflag} " if pflag else "  "
                line = f"{prefix}{acct} {_fmt(amt, curr)} {curr}"
                if total_price is not None:
                    line += f" @@ {_fmt(total_price, price_currency)} {price_currency}"
                elif unit_price is not None:
                    line += f" @ {unit_price:f} {price_currency}"
                lines.append(line)
            tx = "\n".join(lines) + "\n"

            name = month_path(day)
            old = (self.root / name).read_text(encoding="utf-8") if name in before else ""
            changes = {name: old + ("\n" if old else "") + tx}
            if name not in before:
                base, paths = read_manifest(self.root)
                changes[MAIN] = main_text(base, (*paths, name))
            try:
                return self._commit(key, op_type, identifier, changes, before, fast)
            except InvalidLedger:
                if not fast:
                    raise
                return self._commit(key, op_type, identifier, changes, before, False)

    def _commit(self, key, op_type, result_id, changes, before, fast):
        candidate = self.stage / "candidate"
        self.stage.mkdir(mode=0o700)
        try:
            _write(self.stage / "owner", b"BeanMind v5")
            scope = (
                ({ACCOUNTS, COMMODITIES} | set(changes)) - {MAIN}
                if fast
                else (set(before) | set(changes)) - {MAIN}
            )
            manifest = {"id": key, "changes": {}}
            for name in sorted(scope) + [MAIN]:
                if name in changes:
                    if name not in before and (self.root / name).exists():
                        raise WriteConflict("Untracked file")
                    content = changes[name].encode()
                    manifest["changes"][name] = [
                        before[name][2] if name in before else None,
                        sha256(content).hexdigest(),
                    ]
                else:
                    content = (self.root / name).read_bytes()
                if name == MAIN and fast:
                    base, _ = read_manifest(self.root)
                    content = main_text(base, scope).encode()
                _write(candidate / name, content)
            snapshot = load(candidate)
            manifest["currency"] = snapshot.currency
            if not fast and set(snapshot.paths) != (set(before) | set(changes)):
                raise InvalidLedger("Manifest mismatch")
            ids = set()
            added = None
            for entry in snapshot.entries:
                if not isinstance(entry, data.Transaction) or entry.flag == flags.FLAG_PADDING:
                    continue
                identifier = entry.meta.get("bm_id") or entry.meta.get("id")
                if not isinstance(identifier, str) or not identifier or identifier in ids:
                    raise InvalidLedger("Duplicate or missing transaction ID")
                ids.add(identifier)
                if identifier == result_id:
                    added = entry
            if fast:
                if added is None or any(p.cost or p.price for p in added.postings):
                    raise InvalidLedger("Not a simple transaction")
                with self.engine.connect() as db:
                    if db.exec_driver_sql(
                        "SELECT 1 FROM proj_transactions WHERE id=?", (result_id,)
                    ).first():
                        raise InvalidLedger("Duplicate transaction ID")
                if MAIN in changes:
                    (candidate / MAIN).unlink()
                    _write(candidate / MAIN, changes[MAIN].encode())
            for directory in candidate.rglob("*"):
                if directory.is_dir():
                    _sync(directory)
            _sync(candidate)
            _write(self.stage / "manifest.json", json.dumps(manifest).encode())
            _sync(self.root.parent)
            if before and fingerprints(self.root) != before:
                raise WriteConflict("Ledger changed during validation")
            now = _now()
            with self.engine.begin() as db:
                db.exec_driver_sql(
                    "INSERT INTO app_write_operations(operation_id,op_type,state,result_id,created_at,updated_at) VALUES (?,?,'PREPARED',?,?,?)",
                    (key, op_type, result_id, now, now),
                )
        except Exception:
            self._clear()
            raise
        try:
            self._state(key, "FILES_COMMITTED")
            self._publish(manifest)
            if fast:
                # Only the new directive is projected. It now lives under the real root.
                name = month_path(added.date)
                added = added._replace(
                    meta={**added.meta, "filename": str(self.root.resolve() / name)}
                )
                self.projection.append(self.root, added, list(changes))
            else:
                self.projection.rebuild()
            self._state(key, "PROJECTION_READY")
            self._state(key, "COMPLETED")
            self._clear()
        except Exception as exc:
            raise Unconfirmed(key) from exc
        return self.operation(key)
