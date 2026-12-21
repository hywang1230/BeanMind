"""Build v5 read models from the ledger. Never modify source files."""

import json
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import RLock

from beancount.core import data, flags
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.ledger.format import MAIN
from backend.ledger.loader_adapter import InvalidLedger, load, read_manifest
from backend.ledger.total_price import SourcePrices, TotalPrice
from .database import decimal_text, scaled


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _meta(entry):
    return {
        k: v
        for k, v in entry.meta.items()
        if k not in ("filename", "lineno") and not k.startswith("__")
    }


def _kind(entry):
    if entry.flag == flags.FLAG_PADDING:
        return "adjustment"
    if any(link.startswith("refund-") for link in entry.links):
        return "refund"
    if any(link.startswith("reimb-") for link in entry.links):
        for p in entry.postings:
            if p.account.startswith("Assets:Receivables:"):
                return "reimburse_out" if p.units.number > 0 else "reimburse_in"
    if entry.meta.get("tx_kind") in {"opening", "adjustment", "split", "transfer"}:
        return entry.meta["tx_kind"]
    roots = [p.account.split(":")[0] for p in entry.postings]
    if "Equity" in roots:
        return (
            "opening"
            if any(p.account.startswith("Equity:Opening") for p in entry.postings)
            else "adjustment"
        )
    if roots.count("Expenses") and roots.count("Income"):
        return "split"
    if "Income" in roots:
        return "income"
    if "Expenses" in roots:
        if (
            any(p.price for p in entry.postings)
            and sum(r in ("Assets", "Liabilities") for r in roots) >= 2
        ):
            return "transfer"
        return "expense"
    return "transfer"


def fingerprint(root: Path, name: str):
    path = root / name
    if path.resolve() != root.resolve() / name or not path.is_file():
        raise InvalidLedger("Missing or redirected file")
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size, sha256(path.read_bytes()).hexdigest())


def fingerprints(root: Path):
    _, paths = read_manifest(root)
    return {name: fingerprint(root, name) for name in (MAIN, *paths)}


def _set(db, key, value):
    db.exec_driver_sql("INSERT OR REPLACE INTO proj_meta VALUES (?,?)", (key, str(value)))


def _source(lines, start):
    end = start
    while end < len(lines) and (not lines[end].strip() or lines[end][0].isspace()):
        end += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return end, sha256("".join(lines[start - 1 : end]).encode()).hexdigest()


class Rows:
    """Buffer inserts per table, retaining the original @@ total and source boundaries."""

    def __init__(self, db, root):
        self.root = root.resolve()
        self.aliases = dict(db.exec_driver_sql("SELECT name,alias FROM proj_accounts").all())
        self.labels = {
            (k, s): n
            for k, s, n in db.exec_driver_sql("SELECT kind,slug,display_name FROM app_tag_labels")
        }
        self.prices = SourcePrices()
        self.lines = {}
        self.batches = defaultdict(list)
        self.pads = set()

    def add(self, entry):
        filename = entry.meta["filename"]
        name = str(Path(filename).relative_to(self.root))
        line = entry.meta["lineno"]
        date = entry.date.isoformat()
        meta = _meta(entry)
        rows = self.batches
        if isinstance(entry, data.Commodity):
            rows["commodities"].append((entry.currency, int(meta["precision"]), name, line))
        elif isinstance(entry, data.Open):
            a = entry.account
            self.aliases[a] = meta.get("alias")
            limit = meta.get("credit_limit")
            rows["accounts"].append(
                (
                    a,
                    a.split(":")[0],
                    a.rpartition(":")[0] or None,
                    a.count(":") + 1,
                    meta.get("alias"),
                    meta.get("kind"),
                    _json(entry.currencies or []),
                    date,
                    None,
                    str(getattr(limit, "number", limit)) if limit is not None else None,
                    getattr(limit, "currency", meta.get("credit_limit_currency")),
                    int(meta["statement_day"]) if "statement_day" in meta else None,
                    int(meta["due_day"]) if "due_day" in meta else None,
                    int(meta.get("sort_order", 100)),
                    _json(meta),
                    name,
                    line,
                )
            )
        elif isinstance(entry, data.Close):
            rows["close"].append((date, entry.account))
        elif isinstance(entry, data.Price):
            rows["prices"].append(
                (
                    None,
                    date,
                    entry.currency,
                    entry.amount.currency,
                    decimal_text(entry.amount.number),
                    name,
                    line,
                )
            )
        elif isinstance(entry, data.Pad):
            self.pads.add(entry.account)
        elif isinstance(entry, data.Balance):
            rows["assertions"].append(
                (
                    None,
                    date,
                    entry.account,
                    decimal_text(entry.amount.number),
                    entry.amount.currency,
                    int(entry.account in self.pads),
                    name,
                    line,
                )
            )
            self.pads.discard(entry.account)
        elif isinstance(entry, data.Transaction):
            if name not in self.lines:
                text = (self.root / name).read_text(encoding="utf-8")
                self.lines[name] = text.splitlines(keepends=True)
                self.prices.index(filename, text)
            self.transaction(self.prices.restore(entry), name, line, date, meta)

    def transaction(self, entry, name, line, date, meta):
        end, digest = _source(self.lines[name], line)
        padding = entry.flag == flags.FLAG_PADDING
        key = meta.get("bm_id") or meta.get("id")
        if padding:
            key = f"pad:{name}:{line}:{entry.postings[0].units.currency}"
        if not isinstance(key, str) or not key:
            raise InvalidLedger("Missing transaction ID")
        rows = self.batches
        search = [entry.payee, entry.narration]
        for kind, values in [("tag", entry.tags), ("link", entry.links)]:
            for value in sorted(values):
                rows[kind + "s"].append((key, value))
                search.extend([value, self.labels.get((kind, value))])
        for i, p in enumerate(entry.postings):
            search.extend([p.account, self.aliases.get(p.account)])
            cost, price = p.cost, p.price
            total = isinstance(price, TotalPrice)
            rows["postings"].append(
                (
                    None,
                    key,
                    i,
                    p.account,
                    p.account.partition(":")[0],
                    decimal_text(p.units.number),
                    scaled(p.units.number),
                    p.units.currency,
                    decimal_text(cost.number) if cost else None,
                    cost.currency if cost else None,
                    decimal_text(price.number) if price and not total else None,
                    decimal_text(price.number) if total else None,
                    price.currency if price else None,
                    p.flag,
                )
            )
        rows["transactions"].append(
            (
                key,
                date,
                entry.flag,
                _kind(entry),
                int(padding or any(p.cost for p in entry.postings)),
                entry.payee,
                entry.narration,
                meta.get("bm_recurring_rule"),
                str(meta["bm_scheduled_date"]) if "bm_scheduled_date" in meta else None,
                " ".join(filter(None, search)).casefold(),
                _json(meta),
                name,
                line,
                end,
                digest,
            )
        )

    def flush(self, db):
        for table in (
            "commodities",
            "accounts",
            "close",
            "transactions",
            "postings",
            "tags",
            "links",
            "prices",
            "assertions",
        ):
            batch = self.batches[table]
            if not batch:
                continue
            params = ",".join("?" for _ in batch[0])
            sql = (
                "UPDATE proj_accounts SET close_date=? WHERE name=?"
                if table == "close"
                else f"INSERT INTO proj_{table} VALUES ({params})"
            )
            db.exec_driver_sql(sql, batch)
        self.batches.clear()


class RebuildFailed(RuntimeError):
    pass


class Projection:
    def __init__(self, root: Path, engine: Engine):
        self.root = root.resolve() if not root.is_symlink() else root.absolute()
        self.engine = engine
        self.lock = RLock()

    def status(self):
        with self.engine.connect() as db:
            meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
            return dict(
                state=meta["state"],
                projection_version=int(meta["projection_version"]),
                operating_currency=meta.get("operating_currency"),
            )

    def dirty(self):
        with self.engine.begin() as db:
            _set(db, "state", "DIRTY")

    def check(self):
        with self.lock:
            with self.engine.connect() as db:
                saved = {
                    r[0]: tuple(r[1:])
                    for r in db.exec_driver_sql(
                        "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                    )
                }
            try:
                current = fingerprints(self.root)
                drift = sum(current.get(k) != saved.get(k) for k in current.keys() | saved.keys())
            except (OSError, ValueError):
                drift = 1
            if drift:
                self.dirty()
            return {**self.status(), "drift": drift}

    def rebuild(self):
        try:
            return self._rebuild()
        except (ValueError, OSError, SQLAlchemyError, ArithmeticError, TypeError) as exc:
            raise RebuildFailed("Projection rebuild failed") from exc

    def _rebuild(self):
        with self.lock:
            self.dirty()
            before = fingerprints(self.root)
            snapshot = load(self.root)
            with self.engine.begin() as db:
                for table in (
                    "transactions",
                    "accounts",
                    "prices",
                    "commodities",
                    "assertions",
                    "files",
                ):
                    db.exec_driver_sql(f"DELETE FROM proj_{table}")
                rows = Rows(db, self.root)
                for entry in snapshot.entries:
                    rows.add(entry)
                    if len(rows.batches["transactions"]) >= 1000:
                        rows.flush(db)
                rows.flush(db)
                if fingerprints(self.root) != before:
                    raise InvalidLedger("Source changed during rebuild")
                now = _now()
                db.exec_driver_sql(
                    "INSERT INTO proj_files VALUES (?,?,?,?,?)",
                    [(k, *v, now) for k, v in before.items()],
                )
                _set(db, "operating_currency", snapshot.currency)
                _set(db, "last_rebuilt_at", now)
                db.exec_driver_sql(
                    "UPDATE proj_meta SET value=value+1 WHERE key='projection_version'"
                )
                _set(db, "state", "READY")
            return self.status()

    def append(self, candidate: Path, entry, changed: list[str]):
        """The coordinator only calls this for a validated, append-only L1 change."""
        with self.lock, self.engine.begin() as db:
            rows = Rows(db, candidate)
            rows.add(entry)
            rows.flush(db)
            for name in changed:
                db.exec_driver_sql(
                    "INSERT OR REPLACE INTO proj_files VALUES (?,?,?,?,?)",
                    (name, *fingerprint(self.root, name), _now()),
                )
            db.exec_driver_sql("UPDATE proj_meta SET value=value+1 WHERE key='projection_version'")
            _set(db, "state", "READY")
