"""Single writer. Publish validated files, then roll forward from a durable manifest."""

import fcntl
import json
import os
import shutil
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from beancount.core import data, flags

from backend.persistence.projection import (
    Projection,
    fast_fingerprints,
    fingerprint,
    fingerprints,
    stat_matches,
)
from .format import ACCOUNTS, COMMODITIES, MAIN, is_valid_account, main_text, month_path, uuid7
from .loader_adapter import (
    InvalidLedger,
    load_overlay,
    read_manifest,
    remap_entry_paths,
    remap_entry_root,
    remap_snapshot,
    remap_snapshot_paths,
)

_SINGLE_FILE_META_KEY = "pending_single_file"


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


def _write(path, content, *, sync_parent: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    if sync_parent:
        _sync(path.parent)


def _sync_dirs(directories):
    seen = set()
    ordered = sorted(
        (d for d in directories if d.is_dir()),
        key=lambda p: len(p.parts),
        reverse=True,
    )
    for directory in ordered:
        resolved = directory.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        _sync(directory)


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
            if state in ("COMPLETED", "FAILED"):
                db.exec_driver_sql(
                    "DELETE FROM proj_meta WHERE key=?", (_SINGLE_FILE_META_KEY,)
                )
            db.exec_driver_sql(
                "UPDATE app_write_operations SET state=?,updated_at=?,error_code=? WHERE operation_id=?",
                (state, _now(), "PREPARE_ABORTED" if state == "FAILED" else None, key),
            )

    def _saved_fingerprints(self, force_hash: set[str] | frozenset[str] = frozenset()) -> dict:
        with self.engine.connect() as db:
            state = db.exec_driver_sql(
                "SELECT value FROM proj_meta WHERE key='state'"
            ).scalar()
            if state != "READY":
                return fingerprints(self.root)
            saved = {
                r[0]: tuple(r[1:])
                for r in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }
        if not saved:
            return fingerprints(self.root)
        return fast_fingerprints(self.root, saved, force_hash=force_hash)

    def _load_single_file_meta(self) -> dict | None:
        with self.engine.connect() as db:
            raw = db.exec_driver_sql(
                "SELECT value FROM proj_meta WHERE key=?", (_SINGLE_FILE_META_KEY,)
            ).scalar()
        return json.loads(raw) if raw else None

    def _cleanup_single_file_tmp(self, meta: dict | None):
        if not meta or not meta.get("tmp"):
            return
        tmp_path = self.root / meta["tmp"]
        try:
            if (
                tmp_path.exists()
                and not tmp_path.is_symlink()
                and tmp_path.resolve() == self.root.resolve() / meta["tmp"]
            ):
                tmp_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _recover_single_file(self, key: str, state: str, meta: dict):
        if meta.get("id") != key:
            raise WriteConflict("Unexpected single-file recovery metadata")
        name = meta["path"]
        dest = self.root / name
        if dest.is_symlink() or dest.resolve() != self.root.resolve() / name:
            raise WriteConflict("Redirected file")
        self._cleanup_single_file_tmp(meta)
        current = _hash(dest)
        if state == "FILES_COMMITTED" and current == meta["old"]:
            self._state(key, "FAILED")
            if self.projection.check()["drift"] == 0:
                with self.engine.begin() as db:
                    db.exec_driver_sql("UPDATE proj_meta SET value='READY' WHERE key='state'")
            return
        if current != meta["new"]:
            raise WriteConflict("Published snapshot differs from single-file metadata")
        if state != "PROJECTION_READY" or self.projection.check()["state"] != "READY":
            self.projection.rebuild()
            self._state(key, "PROJECTION_READY")
        self._state(key, "COMPLETED")

    def _publish(self, manifest):
        dirs_to_sync = []
        root_resolved = self.root.resolve()
        stage_cand_resolved = (self.stage / "candidate").resolve()
        for name, (old, new) in manifest["changes"].items():
            dest = self.root / name
            source = self.stage / "candidate" / name
            if (
                dest.resolve() != root_resolved / name
                or source.resolve() != stage_cand_resolved / name
            ):
                raise WriteConflict("Redirected file")
            current = _hash(dest)
            if current == new:
                continue
            if current != old or _hash(source) != new:
                raise WriteConflict("Conflicting external change")
            missing_parents = []
            cur = dest.parent
            while not cur.exists():
                missing_parents.append(cur)
                if cur == self.root.parent:
                    break
                cur = cur.parent
            if missing_parents:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dirs_to_sync.extend(missing_parents)
                dirs_to_sync.append(cur)
            else:
                dirs_to_sync.append(dest.parent)
            os.replace(source, dest)
        if dirs_to_sync:
            _sync_dirs(dirs_to_sync)
        self._state(manifest["id"], "PROJECTION_PENDING")

    def recover(self):
        with self.writer_slot():
            self._recover()

    def _clear(self):
        if self.stage.exists():
            shutil.rmtree(self.stage)
            _sync(self.root.parent)

    def _roll_forward_manifest(self, key: str, state: str):
        manifest_path = self.stage / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        if manifest["id"] != key:
            raise WriteConflict("Unexpected manifest")
        main_text(
            manifest["currency"],
            {ACCOUNTS, COMMODITIES} | (set(manifest["changes"]) - {MAIN}),
        )
        if state == "FILES_COMMITTED":
            self._publish(manifest)
        if any(
            (self.root / name).resolve() != self.root.resolve() / name
            or _hash(self.root / name) != new
            for name, (_, new) in manifest["changes"].items()
        ):
            raise WriteConflict("Published snapshot differs from manifest")
        if state != "PROJECTION_READY" or self.projection.check()["state"] != "READY":
            self.projection.rebuild()
            self._state(key, "PROJECTION_READY")
        self._state(key, "COMPLETED")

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
                committed = self.stage / "committed"
                manifest_path = self.stage / "manifest.json"
                if committed.is_file() and manifest_path.is_file():
                    manifest = json.loads(manifest_path.read_text())
                    key = manifest["id"]
                    existing = self.operation(key)
                    if not existing or existing["state"] != "COMPLETED":
                        now = _now()
                        with self.engine.begin() as db:
                            db.exec_driver_sql("UPDATE proj_meta SET value='DIRTY' WHERE key='state'")
                            db.exec_driver_sql(
                                """INSERT OR REPLACE INTO app_write_operations
                                   (operation_id,op_type,state,result_id,error_code,created_at,updated_at)
                                   VALUES (?,?,'FILES_COMMITTED',?,NULL,?,?)""",
                                (
                                    key,
                                    manifest.get("op_type", "recovered"),
                                    manifest.get("result_id"),
                                    now,
                                    now,
                                ),
                            )
                        self._roll_forward_manifest(key, "FILES_COMMITTED")
                self._clear()
            return
        if len(pending) != 1:
            raise WriteConflict("Ambiguous pending operations")
        key, state = pending[0]
        single_meta = self._load_single_file_meta()
        if state == "PREPARED":
            self._cleanup_single_file_tmp(single_meta)
            self._state(key, "FAILED")
        elif single_meta is not None and not self.stage.exists():
            self._recover_single_file(key, state, single_meta)
        else:
            self._roll_forward_manifest(key, state)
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
            return self._commit(key, "bootstrap", None, files, {}, "full")

    def _can_use_shard_fast(self, changes: dict[str, str], local_check: dict | None) -> bool:
        if not local_check:
            return False
        tx_shards = set(changes) - {MAIN}
        if not tx_shards or not all(name.startswith("transactions/") for name in tx_shards):
            return False
        accounts = sorted(set(local_check.get("affected_accounts") or ()))
        min_day = local_check.get("min_day")
        if not accounts or min_day is None:
            return False
        if any(
            acct.partition(":")[0] not in ("Expenses", "Income", "Assets", "Liabilities")
            for acct in accounts
        ):
            return False
        if self.projection.status()["state"] != "READY":
            return False
        day_iso = min_day.isoformat() if isinstance(min_day, date) else str(min_day)
        with self.engine.connect() as db:
            if db.exec_driver_sql(
                "SELECT 1 FROM proj_assertions WHERE has_pad=1 AND assert_date>=? LIMIT 1",
                (day_iso,),
            ).first():
                return False
            for acct in accounts:
                if db.exec_driver_sql(
                    "SELECT 1 FROM proj_assertions WHERE assert_date>=? AND (account=? OR ? LIKE account||':%') LIMIT 1",
                    (day_iso, acct, acct),
                ).first():
                    return False
            for idx in range(0, len(accounts), 400):
                chunk = accounts[idx : idx + 400]
                ph = ",".join("?" for _ in chunk)
                if db.exec_driver_sql(
                    f"SELECT 1 FROM proj_postings WHERE cost_dec IS NOT NULL AND account IN ({ph}) LIMIT 1",
                    tuple(chunk),
                ).first():
                    return False
        return True

    def replace(
        self,
        operation_id: UUID,
        op_type: str,
        changes: dict[str, str],
        expected: dict,
        result_id=None,
        *,
        local_check: dict | None = None,
    ):
        """Guarded ledger replace. Uses L2 shard-local validation when safe, otherwise full L3."""
        with self.writer_slot():
            key = str(operation_id)
            previous = self._existing(key, op_type)
            if previous:
                return previous
            before = self._saved_fingerprints(force_hash={MAIN, *changes})
            if before != expected:
                raise WriteConflict("Stale snapshot")
            currency, paths = read_manifest(self.root)
            if MAIN in changes or not changes:
                raise InvalidLedger("Invalid change set")
            updated = main_text(currency, set(paths) | set(changes))
            if set(changes) - set(paths):
                changes = {**changes, MAIN: updated}
            mode = "shard" if self._can_use_shard_fast(changes, local_check) else "full"
            try:
                return self._commit(key, op_type, result_id, changes, before, mode)
            except InvalidLedger:
                if mode == "full":
                    raise
                return self._commit(key, op_type, result_id, changes, before, "full")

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

            before = self._saved_fingerprints(force_hash={MAIN, month_path(day)})
            drift = self.projection.check(current=before)
            fast = drift["state"] == "READY"
            if not fast:
                self.projection.rebuild(file_fingerprints=before)

            has_price = False
            parsed_postings = []
            involved_accounts: set[str] = set()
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
                    if fast and db.exec_driver_sql(
                        "SELECT 1 FROM proj_assertions WHERE assert_date>=? AND (account=? OR ? LIKE account||':%') LIMIT 1",
                        (day.isoformat(), acct, acct),
                    ).first():
                        fast = False
                    involved_accounts.add(acct)
                    parsed_postings.append(
                        (acct, amt, curr, total_price, unit_price, price_currency, pflag)
                    )
                if fast:
                    if db.exec_driver_sql(
                        "SELECT 1 FROM proj_assertions WHERE has_pad=1 AND assert_date>=? LIMIT 1",
                        (day.isoformat(),),
                    ).first():
                        fast = False
                    elif involved_accounts:
                        acct_list = sorted(involved_accounts)
                        ph = ",".join("?" for _ in acct_list)
                        if db.exec_driver_sql(
                            f"SELECT 1 FROM proj_postings WHERE cost_dec IS NOT NULL AND account IN ({ph}) LIMIT 1",
                            tuple(acct_list),
                        ).first():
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
            mode = "append" if fast else "full"
            try:
                return self._commit(key, op_type, identifier, changes, before, mode)
            except InvalidLedger:
                if mode == "full":
                    raise
                return self._commit(key, op_type, identifier, changes, before, "full")

    def _validate_snapshot_ids(
        self,
        snapshot,
        *,
        mode: str,
        result_id,
        tx_shards: list[str],
        overlay_files_resolved: set[str],
    ):
        ids = set()
        added = None
        shard_ids = set()
        for entry in snapshot.entries:
            if not isinstance(entry, data.Transaction) or entry.flag == flags.FLAG_PADDING:
                continue
            identifier = entry.meta.get("bm_id") or entry.meta.get("id")
            if not isinstance(identifier, str) or not identifier or identifier in ids:
                raise InvalidLedger("Duplicate or missing transaction ID")
            ids.add(identifier)
            if identifier == result_id:
                added = entry
            if mode == "shard":
                if any(p.cost for p in entry.postings):
                    raise InvalidLedger("Cost lot requires full validation")
                filename = entry.meta.get("filename")
                if filename and filename in overlay_files_resolved:
                    shard_ids.add(identifier)

        if mode == "append":
            if added is None or any(p.cost for p in added.postings):
                raise InvalidLedger("Not a fast-path transaction")
            with self.engine.connect() as db:
                if db.exec_driver_sql(
                    "SELECT 1 FROM proj_transactions WHERE id=?", (result_id,)
                ).first():
                    raise InvalidLedger("Duplicate transaction ID")
        elif mode == "shard" and shard_ids:
            shard_list = sorted(shard_ids)
            shard_ph = ",".join("?" for _ in tx_shards)
            with self.engine.connect() as db:
                for idx in range(0, len(shard_list), 400):
                    chunk = shard_list[idx : idx + 400]
                    id_ph = ",".join("?" for _ in chunk)
                    if db.exec_driver_sql(
                        f"SELECT 1 FROM proj_transactions WHERE id IN ({id_ph}) AND source_file NOT IN ({shard_ph}) LIMIT 1",
                        (*chunk, *tx_shards),
                    ).first():
                        raise InvalidLedger("Duplicate transaction ID")
        return added

    def _commit_single_file(self, key, op_type, result_id, name, content_str, before, mode):
        """Fast 2-fsync atomic replacement for modifying one existing non-manifest shard."""
        resolved_root = self.root.resolve()
        dest = self.root / name
        if dest.is_symlink() or dest.resolve() != resolved_root / name or not dest.is_file():
            raise WriteConflict("Redirected file")
        content = content_str.encode()
        old_sha = before[name][2]
        new_sha = sha256(content).hexdigest()
        tmp_path = dest.with_name(f".{dest.name}.{key}.tmp")
        tmp_rel = str(tmp_path.relative_to(self.root))
        single_meta = {
            "id": key,
            "path": name,
            "old": old_sha,
            "new": new_sha,
            "tmp": tmp_rel,
        }
        try:
            with tmp_path.open("xb") as stream:
                stream.write(content)
                stream.flush()
            tmp_resolved_str = str(tmp_path.resolve())
            local_mode = mode in ("append", "shard")
            if local_mode:
                base, _ = read_manifest(self.root)
                scope = tuple(sorted({ACCOUNTS, COMMODITIES, name}))
                snapshot = load_overlay(
                    self.root,
                    None,
                    set(),
                    currency=base,
                    paths=scope,
                    overlay_map={name: tmp_path},
                )
            else:
                snapshot = load_overlay(
                    self.root,
                    None,
                    set(),
                    overlay_map={name: tmp_path},
                )
            if not local_mode and set(snapshot.paths) != set(before):
                raise InvalidLedger("Manifest mismatch")
            added = self._validate_snapshot_ids(
                snapshot,
                mode=mode,
                result_id=result_id,
                tx_shards=[name],
                overlay_files_resolved={tmp_resolved_str},
            )
            if not stat_matches(self.root, before) and fingerprints(self.root) != before:
                raise WriteConflict("Ledger changed during validation")
            if _hash(dest) != old_sha:
                raise WriteConflict("Conflicting external change")
            # fsync #1: ensure new file contents are durable before atomic rename
            with tmp_path.open("r+b") as stream:
                os.fsync(stream.fileno())
            now = _now()
            with self.engine.begin() as db:
                db.exec_driver_sql(
                    "INSERT OR REPLACE INTO proj_meta VALUES (?,?)",
                    (_SINGLE_FILE_META_KEY, json.dumps(single_meta)),
                )
                db.exec_driver_sql(
                    "INSERT INTO app_write_operations(operation_id,op_type,state,result_id,created_at,updated_at) VALUES (?,?,'PREPARED',?,?,?)",
                    (key, op_type, result_id, now, now),
                )
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        try:
            self._state(key, "FILES_COMMITTED")
            os.replace(tmp_path, dest)
            # fsync #2: ensure atomic rename entry is durable in parent directory
            _sync(dest.parent)
            self._state(key, "PROJECTION_PENDING")
            updated_fp = {
                **before,
                name: fingerprint(self.root, name, resolved_root=resolved_root),
            }
            path_map = {tmp_resolved_str: str(resolved_root / name)}
            if mode == "append":
                added = remap_entry_paths(added, path_map)
                self.projection.append(self.root, added, [name], updated_fp)
            elif mode == "shard":
                remapped = remap_snapshot_paths(snapshot, path_map)
                self.projection.apply_shard_changes(
                    remapped,
                    [name],
                    file_fingerprints=updated_fp,
                )
            else:
                remapped = remap_snapshot_paths(snapshot, path_map)
                self.projection.rebuild(
                    snapshot=remapped,
                    file_fingerprints=updated_fp,
                    mark_dirty=False,
                )
            self._state(key, "PROJECTION_READY")
            self._state(key, "COMPLETED")
        except Exception as exc:
            raise Unconfirmed(key) from exc
        return self.operation(key)

    def _commit(self, key, op_type, result_id, changes, before, mode):
        if len(changes) == 1:
            (only_name,) = changes
            if only_name != MAIN and only_name in before:
                return self._commit_single_file(
                    key, op_type, result_id, only_name, changes[only_name], before, mode
                )
        candidate = self.stage / "candidate"
        self.stage.mkdir(mode=0o700)
        try:
            _write(self.stage / "owner", b"BeanMind v5", sync_parent=False)
            manifest = {
                "id": key,
                "op_type": op_type,
                "result_id": result_id,
                "changes": {},
            }
            candidate_dirs = set()
            for name in sorted(changes):
                if name not in before and (self.root / name).exists():
                    raise WriteConflict("Untracked file")
                content = changes[name].encode()
                manifest["changes"][name] = [
                    before[name][2] if name in before else None,
                    sha256(content).hexdigest(),
                ]
                dest = candidate / name
                _write(dest, content, sync_parent=False)
                cur = dest.parent
                while True:
                    candidate_dirs.add(cur)
                    if cur == candidate:
                        break
                    cur = cur.parent

            local_mode = mode in ("append", "shard")
            if local_mode:
                base, _ = read_manifest(self.root)
                scope = tuple(sorted(({ACCOUNTS, COMMODITIES} | set(changes)) - {MAIN}))
                snapshot = load_overlay(
                    self.root,
                    candidate,
                    set(changes),
                    currency=base,
                    paths=scope,
                )
            else:
                snapshot = load_overlay(self.root, candidate, set(changes))

            manifest["currency"] = snapshot.currency
            if not local_mode and set(snapshot.paths) != (set(before) | set(changes)):
                raise InvalidLedger("Manifest mismatch")

            tx_shards = sorted(set(changes) - {MAIN})
            cand_resolved = candidate.resolve()
            added = self._validate_snapshot_ids(
                snapshot,
                mode=mode,
                result_id=result_id,
                tx_shards=tx_shards,
                overlay_files_resolved={str(cand_resolved / name) for name in tx_shards},
            )

            _write(self.stage / "manifest.json", json.dumps(manifest).encode(), sync_parent=False)
            _sync_dirs([*candidate_dirs, self.stage, self.root.parent])
            if before and not stat_matches(self.root, before) and fingerprints(self.root) != before:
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
            _write(self.stage / "committed", key.encode(), sync_parent=True)
            self._publish(manifest)
            resolved_root = self.root.resolve()
            updated_fp = {
                **before,
                **{name: fingerprint(self.root, name, resolved_root=resolved_root) for name in changes},
            }
            if mode == "append":
                added = remap_entry_root(added, candidate, self.root)
                self.projection.append(self.root, added, list(changes), updated_fp)
            elif mode == "shard":
                remapped = remap_snapshot(snapshot, candidate, self.root)
                self.projection.apply_shard_changes(
                    remapped,
                    list(changes),
                    file_fingerprints=updated_fp,
                )
            else:
                remapped = remap_snapshot(snapshot, candidate, self.root)
                self.projection.rebuild(
                    snapshot=remapped,
                    file_fingerprints=updated_fp,
                    mark_dirty=False,
                )
            self._state(key, "PROJECTION_READY")
            self._state(key, "COMPLETED")
            self._clear()
        except Exception as exc:
            raise Unconfirmed(key) from exc
        return self.operation(key)
