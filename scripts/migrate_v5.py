"""Offline 4.0.8 -> v5 migration. No implicit paths; publish and clean old data only after verification."""

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from beancount import loader
from beancount.core import data, flags
from beancount.ops import validation
from beancount.parser import parser
from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.ledger.format import (
    ACCOUNTS,
    COMMODITIES,
    MAIN,
    main_text,
    month_path,
    skeleton,
    uuid7,
)
from backend.ledger.loader_adapter import InvalidLedger, load, read_manifest
from backend.ledger.total_price import SourcePrices, TotalPrice
from backend.persistence.database import decimal_text, open_database
from backend.persistence.projection import Projection


def _content_hash(entry: data.Transaction) -> str:
    postings = []
    for posting in entry.postings:
        cost, price = posting.cost, posting.price
        postings.append(
            {
                "account": posting.account,
                "amount": decimal_text(posting.units.number),
                "currency": posting.units.currency,
                "cost": decimal_text(cost.number) if cost else None,
                "cost_currency": cost.currency if cost else None,
                ("total_price" if isinstance(price, TotalPrice) else "price"): decimal_text(price.number)
                if price
                else None,
                "price_currency": price.currency if price else None,
                "flag": posting.flag,
            }
        )
    payload = json.dumps(
        {
            "date": entry.date.isoformat(),
            "flag": entry.flag,
            "payee": entry.payee,
            "narration": entry.narration,
            "tags": sorted(entry.tags or []),
            "links": sorted(entry.links or []),
            "postings": postings,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def _transaction_id(entry: data.Transaction, content_hash: str, source_path: Path | None = None) -> str:
    explicit_id = entry.meta.get("id") if entry.meta else None
    if explicit_id:
        return str(explicit_id)
    fname = source_path or Path(entry.meta.get("filename", "")).resolve()
    return uuid5(NAMESPACE_URL, f"{fname}:{entry.meta.get('lineno', 0)}:{content_hash}").hex


LEGACY_DATABASE_TABLES = frozenset(
    {"currencies", "monthly_budgets", "monthly_budget_items", "recurring_rules", "recurring_executions"}
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _ledger_kind(main):
    if not main.exists() and not main.is_symlink():
        return "missing"
    if main.is_symlink() or not main.is_file():
        return "unknown"
    try:
        read_manifest(main.parent)
    except InvalidLedger:
        return "legacy"
    return "v5"


def _database_kind(database):
    if not database.exists() and not database.is_symlink():
        return "missing"
    if database.is_symlink() or not database.is_file():
        return "unknown"
    if database.stat().st_size == 0:
        return "empty"
    try:
        with closing(
            sqlite3.connect(database.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "proj_meta" in tables:
                row = db.execute(
                    "SELECT value FROM proj_meta WHERE key='schema_version'"
                ).fetchone()
                return "v5" if row and row[0] == "5" else "unknown"
            if not tables:
                return "empty"
            if LEGACY_DATABASE_TABLES <= tables:
                return "legacy"
    except sqlite3.Error:
        return "unknown"
    return "unknown"


def classify_legacy_data(main, database):
    """Return 'none', 'v5' or 'legacy'; reject mixed or incomplete data layouts."""
    ledger = _ledger_kind(main)
    db = _database_kind(database)
    if ledger == "missing" and db in ("missing", "empty"):
        return "none"
    if ledger == "missing" and db == "v5":
        return "v5"
    if ledger == "v5" and db in ("missing", "empty", "v5"):
        return "v5"
    if ledger == "legacy" and db == "legacy":
        return "legacy"
    if ledger == "legacy" and db in ("missing", "empty"):
        raise ValueError("legacy ledger present without legacy database")
    if ledger == "missing" and db == "legacy":
        raise ValueError("legacy database present without legacy ledger")
    if {ledger, db} == {"legacy", "v5"}:
        raise ValueError("mixed legacy and v5 data detected")
    raise ValueError(f"unrecognized data state: ledger={ledger} database={db}")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def source_files(main):
    """Discover includes without executing plugins or trusting ledger-provided paths."""
    root = main.parent
    pending = [main]
    sources = {}
    while pending:
        path = pending.pop()
        require(
            path.resolve().is_relative_to(root) and path.is_file() and path not in sources,
            "invalid include",
        )
        text = path.read_text(encoding="utf-8")
        _, errors, options = parser.parse_string(text)
        require(not errors and not options["plugin"], "invalid source or unsupported plugin")
        sources[path] = text
        for pattern in options["include"]:
            require(
                not Path(pattern).is_absolute() and ".." not in Path(pattern).parts,
                "external include",
            )
            matches = list(path.parent.glob(pattern))
            require(matches, "empty include")
            pending.extend(matches)
    return sources


def legacy(main, sources):
    # load_string has no cache side effects. Resolve the main file's includes as
    # absolute paths; the public loader resolves nested ones from their own files.
    root = str(main.parent)
    require(not any(c in root for c in '*?["\\\r\n'), "unsafe path")
    source = re.sub(r'(?m)^(\s*include\s+")', lambda m: m[1] + root + "/", sources[main])
    entries, errors, opts = loader.load_string(
        source, extra_validations=validation.HARDCORE_VALIDATIONS
    )
    require(not errors and len(opts["operating_currency"]) == 1, "invalid old ledger")
    for entry in entries:
        if entry.meta["filename"] == "<string>":
            entry.meta["filename"] = str(main)
            if isinstance(entry, data.Transaction):
                for p in entry.postings:
                    if p.meta:
                        p.meta["filename"] = str(main)
    return entries, opts["operating_currency"][0]


def metadata(meta):
    return tuple(
        sorted(
            (k, type(v).__name__, str(v))
            for k, v in (meta or {}).items()
            if k not in ("filename", "lineno", "bm_id") and not k.startswith("__")
        )
    )


def evidence(entries, old_ids=None):
    prices = SourcePrices()
    details = {}
    legs = {}
    flows = defaultdict(Decimal)
    balances = defaultdict(Decimal)
    directives = Counter()
    pads = Counter()
    for entry in entries:
        if not isinstance(entry, data.Transaction):
            if not isinstance(entry, data.Commodity):
                directives[
                    (
                        (type(entry).__name__, entry[1:], metadata(entry.meta))
                        if not isinstance(entry, data.Open)
                        else (
                            "Open",
                            entry.date,
                            entry.account,
                            tuple(entry.currencies or ()),
                            entry.booking,
                            metadata(entry.meta),
                        )
                    )
                ] += 1
            continue
        entry = prices.restore(entry)
        padding = entry.flag == flags.FLAG_PADDING
        month = entry.date.strftime("%Y-%m")
        postings = []
        for p in entry.postings:
            currency = p.units.currency
            amount = p.units.number
            root = p.account.partition(":")[0]
            if root in ("Expenses", "Income"):
                flows[month, root, currency] += amount
            balances[month, p.account, currency] += amount
            postings.append(
                (
                    p.account,
                    currency,
                    amount,
                    p.flag,
                    p.cost,
                    p.price,
                    isinstance(p.price, TotalPrice),
                    metadata(p.meta),
                )
            )
        if padding:
            pads[(entry.date, tuple(postings))] += 1
            continue
        key = entry.meta.get("bm_id") or entry.meta.get("id")
        if old_ids is not None:
            key = old_ids[_transaction_id(entry, _content_hash(entry))]
        require(key and key not in details, "transaction identity mismatch")
        details[key] = (
            entry.date,
            entry.flag,
            entry.payee,
            entry.narration,
            entry.tags,
            entry.links,
            metadata(entry.meta),
            tuple(postings),
        )
        legs[key] = Counter(p[:3] for p in postings)
    running = defaultdict(Decimal)
    closing_balances = {}
    for month, account, currency in sorted(balances):
        running[account, currency] += balances[month, account, currency]
        closing_balances[month, account, currency] = running[account, currency]
    return details, legs, flows, closing_balances, directives, pads


def convert(entries, base, sources, extra_codes):
    prices = SourcePrices()
    lines = {p: text.splitlines(keepends=True) for p, text in sources.items()}
    parts = defaultdict(list)
    codes = set(extra_codes) | {base}
    commodities = set()
    ids = {}
    for entry in entries:
        if isinstance(entry, data.Transaction) and entry.flag == flags.FLAG_PADDING:
            continue
        source = lines[Path(entry.meta["filename"])]
        start = entry.meta["lineno"] - 1
        end = start + 1
        while end < len(source) and (source[end][0].isspace() or source[end].startswith(";")):
            end += 1
        block = source[start:end]
        if not block[0].endswith("\n"):
            block[0] += "\n"
        if isinstance(entry, data.Transaction):
            entry = prices.restore(entry)
            key = _transaction_id(entry, _content_hash(entry))
            require(key not in ids, "duplicate source ID")
            new = entry.meta.get("bm_id") or entry.meta.get("id") or str(uuid7())
            ids[key] = new
            if "bm_id" not in entry.meta:
                block.insert(1, f"  bm_id: {json.dumps(new,ensure_ascii=False)}\n")
            target = month_path(entry.date)
            for posting in entry.postings:
                codes.add(posting.units.currency)
                if posting.price:
                    codes.add(posting.price.currency)
                if posting.cost:
                    codes.add(posting.cost.currency)
        elif isinstance(entry, (data.Open, data.Close)):
            target = ACCOUNTS
            if isinstance(entry, data.Open):
                codes.update(entry.currencies or [])
        elif isinstance(entry, data.Commodity):
            commodities.add(entry.currency)
            target = COMMODITIES
            if "precision" not in entry.meta:
                block.insert(1, "  precision: " + ("0" if entry.currency == "JPY" else "2") + "\n")
        elif isinstance(entry, data.Price):
            codes.update((entry.currency, entry.amount.currency))
            target = f"prices/{entry.date.year:04d}.bean"
        elif isinstance(entry, (data.Pad, data.Balance)):
            target = f"assertions/{entry.date.year:04d}.bean"
            if isinstance(entry, data.Balance):
                codes.add(entry.amount.currency)
        else:
            raise ValueError("unsupported directive")
        parts[target].append("".join(block).rstrip() + "\n\n")
    for code in sorted(codes - commodities):
        parts[COMMODITIES].append(
            skeleton(date.today(), code, 0 if code == "JPY" else 2)[COMMODITIES]
        )
    files = skeleton(date.today(), base, 2)
    files.update({name: "".join(blocks) for name, blocks in parts.items()})
    files[MAIN] = main_text(base, set(files) - {MAIN})
    return files, ids


def _normalize_v4_payload(payload: dict, kind: str, base: str) -> dict:
    postings = payload.get("postings") or []
    out = dict(payload)
    if "narration" not in out and "description" in out:
        out["narration"] = str(out.get("description") or "")
    if len(postings) == 2:
        funding = [p for p in postings if p["account"].partition(":")[0] in ("Assets", "Liabilities")]
        cat = [p for p in postings if p["account"].partition(":")[0] in ("Expenses", "Income")]
        if kind in ("expense", "income") and len(funding) == 1 and len(cat) == 1:
            out["account"] = funding[0]["account"]
            out["category"] = cat[0]["account"]
            amt = abs(Decimal(str(cat[0]["amount"])))
            out["amount"] = decimal_text(amt)
            out["currency"] = (cat[0].get("currency") or base).upper()
        elif kind == "transfer" and len(funding) == 2:
            src = next((p for p in funding if Decimal(str(p["amount"])) < 0), funding[0])
            dst = next((p for p in funding if p is not src), funding[1])
            out["account"] = src["account"]
            out["to_account"] = dst["account"]
            out["amount"] = decimal_text(abs(Decimal(str(src["amount"]))))
            out["currency"] = (src.get("currency") or base).upper()
    return out


def copy_settings(old, db, base, ids, allow_unmatched_executions=False):
    budgets = {}
    rules = {}
    expected = defaultdict(list)
    for r in old.execute("SELECT * FROM currencies"):
        expected["currencies"].append(
            (
                r["code"],
                r["name"],
                r["symbol"] or "",
                r["enabled"],
                r["sort_order"],
                r["created_at"],
                r["updated_at"],
            )
        )
    for r in old.execute("SELECT * FROM monthly_budgets"):
        budgets[r["id"]] = r["month"]
        expected["monthly_budgets"].append(
            (r["month"], None, base, r["created_at"], r["updated_at"])
        )
    for r in old.execute("SELECT * FROM monthly_budget_items"):
        patterns = [
            p.strip().strip(":")
            for p in r["account_pattern"].replace("，", ",").split(",")
            if p.strip()
        ]
        require(patterns and Decimal(r["amount_text"]).is_finite(), "invalid budget")
        expected["monthly_budget_items"].append(
            (
                r["id"],
                budgets[r["budget_id"]],
                r["name"],
                json.dumps(patterns),
                r["amount_text"],
                r["display_order"],
            )
        )
    labels = {}
    for r in old.execute("SELECT * FROM recurring_rules"):
        rules[r["id"]] = r["name"]
        config = json.loads(r["frequency_config"] or "{}")
        payload = json.loads(r["transaction_template"])
        # v4 JSON templates may contain Unicode tags although native ledger tags cannot.
        tags = payload.get("tags") or []
        for index, tag in enumerate(tags):
            if not re.fullmatch(r"[A-Za-z0-9_./-]+", tag):
                code = "tag-" + sha256(tag.encode()).hexdigest()[:24]
                require(code not in labels or labels[code] == tag, "tag collision")
                labels[code] = tag
                tags[index] = code
        roots = {p["account"].partition(":")[0] for p in payload["postings"]}
        kind = "expense" if "Expenses" in roots else "income" if "Income" in roots else "transfer"
        norm_payload = _normalize_v4_payload(payload, kind, base)
        freq = (r["frequency"] or "monthly").strip().lower()
        days = config.get("month_days") or []
        weekdays = config.get("weekdays") or []
        # Preserve multi-day v4 schedules alongside the normalized fields.
        expected["preferences"].append(
            ("legacy_schedule:" + r["id"], r["frequency_config"] or "{}")
        )
        expected["recurring_rules"].append(
            (
                r["id"],
                r["name"],
                "auto",
                kind,
                json.dumps(norm_payload, ensure_ascii=False),
                freq,
                config.get("interval_days") or 1,
                days[0] if len(days) == 1 else None,
                weekdays[0] if len(weekdays) == 1 else None,
                json.dumps(sorted(set(days))) if days else None,
                json.dumps(sorted(set(weekdays))) if weekdays else None,
                r["start_date"],
                r["end_date"],
                None,
                r["is_active"],
                r["created_at"],
                r["updated_at"],
            )
        )
    for code, display in labels.items():
        expected["tag_labels"].append(("tag", code, display, None, date.today().isoformat()))
    active_keys = set()
    # v4 permitted multiple attempts per date. Link the successful attempt (or
    # latest failure) and retain other audit rows without violating the v5 key.
    for r in old.execute(
        "SELECT * FROM recurring_executions ORDER BY (upper(status)='SUCCESS') DESC,created_at DESC,id"
    ):
        key = r["transaction_id"]
        if key:
            if key in ids:
                mapped_tx = ids[key]
            elif allow_unmatched_executions:
                mapped_tx = None
                expected["preferences"].append(("legacy_run_tx:" + r["id"], key))
            else:
                raise KeyError(key)
        else:
            mapped_tx = None
        schedule = (r["rule_id"], r["executed_date"])
        linked_rule = r["rule_id"] if schedule not in active_keys else None
        active_keys.add(schedule)
        if linked_rule is None:
            expected["preferences"].append(("legacy_run_rule:" + r["id"], r["rule_id"]))
        state = {
            "SUCCESS": "executed",
            "FAILED": "failed",
            "PENDING": "pending_confirm",
            "SKIPPED": "skipped",
        }[r["status"].upper()]
        expected["recurring_runs"].append(
            (
                r["id"],
                linked_rule,
                rules[r["rule_id"]],
                r["executed_date"],
                state,
                mapped_tx,
                None,
                r["created_at"],
            )
        )
    for table, rows in expected.items():
        # SQLite DATETIME in v4 has numeric affinity; v5 dates/timestamps are TEXT.
        columns = db.exec_driver_sql(f"PRAGMA table_info(app_{table})").all()
        rows = [
            tuple(
                str(v) if v is not None and col[2] == "TEXT" else v
                for col, v in zip(columns, row, strict=True)
            )
            for row in rows
        ]
        params = ",".join("?" for _ in rows[0])
        db.exec_driver_sql(f"INSERT INTO app_{table} VALUES ({params})", rows)
        require(
            Counter(db.exec_driver_sql(f"SELECT * FROM app_{table}").all()) == Counter(rows),
            f"configuration mismatch: {table}",
        )


def _ensure_legacy_ledger(main):
    try:
        read_manifest(main.parent)
    except InvalidLedger:
        return
    raise ValueError("refusing to remove v5 ledger")


def _ensure_legacy_database(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    require("proj_meta" not in tables, "refusing to remove v5 database")
    require(LEGACY_DATABASE_TABLES <= tables, "not a legacy database")


def _validate_cleanup_targets(main, database, output, backup_dir):
    root = main.parent.resolve()
    require(not database.is_symlink() and database.is_file(), "invalid legacy database")
    require(not database.is_relative_to(output), "invalid cleanup target")
    require(not output.is_relative_to(root), "invalid cleanup target")
    if backup_dir is not None:
        backup_dir = backup_dir.resolve()
        require(
            not backup_dir.is_symlink() and not backup_dir.exists(),
            "backup directory must be new",
        )
        require(backup_dir.parent.is_dir(), "backup parent missing")
        require(
            not backup_dir.is_relative_to(root)
            and not backup_dir.is_relative_to(output)
            and not output.is_relative_to(backup_dir),
            "invalid backup location",
        )


def _backup_old(main, database, sources, backup_dir):
    root = main.parent.resolve()
    backup_dir.mkdir()
    try:
        copies = []
        for source in sorted(sources, key=lambda p: str(p)):
            require(not source.is_symlink() and source.is_file(), "invalid legacy source")
            relative = source.resolve().relative_to(root)
            dest = backup_dir / "ledger" / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest, follow_symlinks=False)
            copies.append((source, dest))
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(str(database) + suffix)
            if not path.exists():
                continue
            require(path.is_file() and not path.is_symlink(), "invalid legacy database file")
            dest = backup_dir / path.name
            shutil.copy2(path, dest, follow_symlinks=False)
            copies.append((path, dest))
        for source, dest in copies:
            require(digest(source) == digest(dest), "backup verification failed")
    except Exception:
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise


def _verify_published(output, base, ids):
    ledger = output / "ledger"
    db_path = output / "beanmind.db"
    id_map = output / "migration-id-map.json"
    require(
        output.is_dir()
        and not output.is_symlink()
        and ledger.is_dir()
        and not ledger.is_symlink()
        and db_path.is_file()
        and id_map.is_file(),
        "published output incomplete",
    )
    require(load(ledger).currency == base, "published currency mismatch")
    require(
        json.loads(id_map.read_text(encoding="utf-8")) == ids,
        "published id map mismatch",
    )
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        meta = dict(db.execute("SELECT key,value FROM proj_meta").fetchall())
        require(
            meta.get("schema_version") == "5" and meta.get("state") == "READY",
            "published database not ready",
        )
        count = db.execute("SELECT count(*) FROM proj_transactions WHERE flag!='P'").fetchone()[0]
        require(count == len(set(ids.values())), "published transaction mismatch")


def _remove_old_data(main, database, sources, old_hash):
    _ensure_legacy_ledger(main)
    _ensure_legacy_database(database)
    require(digest(database) == old_hash, "inputs changed")
    require(sources == source_files(main), "inputs changed")
    root = main.parent.resolve()
    ledger_targets = []
    for path in sorted(sources, key=lambda p: str(p)):
        require(not path.is_symlink() and path.is_file(), "invalid legacy source")
        require(path.resolve().is_relative_to(root), "invalid legacy source")
        ledger_targets.append(path)
    db_targets = []
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = Path(str(database) + suffix)
        if path.exists():
            require(path.is_file() and not path.is_symlink(), "invalid legacy database file")
            db_targets.append(path)
    targets = ledger_targets + db_targets
    token = uuid4().hex
    staged = []
    try:
        for path in targets:
            staged_path = path.with_name(f".{path.name}.beanmind-old-{token}")
            require(not staged_path.exists(), "staging collision")
            os.replace(path, staged_path)
            staged.append((path, staged_path))
    except Exception:
        for original, staged_path in reversed(staged):
            if staged_path.exists():
                os.replace(staged_path, original)
        raise
    for _, staged_path in staged:
        staged_path.unlink()
    for directory in sorted(
        {p.parent.resolve() for p in ledger_targets}, key=lambda p: len(p.parts), reverse=True
    ):
        current = directory
        while current.is_relative_to(root):
            try:
                current.rmdir()
            except OSError:
                break
            if current == root:
                break
            current = current.parent
    return len(targets)


def _validate_in_place_targets(main, database, output, backup_dir):
    root = main.parent.resolve()
    require(not database.is_symlink() and database.is_file(), "invalid legacy database")
    require(not database.is_relative_to(output), "invalid cleanup target")
    require(not output.is_relative_to(root), "invalid cleanup target")
    backup_dir = backup_dir.resolve()
    require(
        not backup_dir.is_symlink() and not backup_dir.exists(),
        "backup directory must be new",
    )
    require(backup_dir.parent.is_dir(), "backup parent missing")
    require(
        not backup_dir.is_relative_to(root)
        and not backup_dir.is_relative_to(output)
        and not output.is_relative_to(backup_dir),
        "invalid backup location",
    )


def _verify_installed(ledger_root, database, id_map_path, base, ids):
    require(
        ledger_root.is_dir()
        and not ledger_root.is_symlink()
        and database.is_file()
        and not database.is_symlink()
        and id_map_path.is_file()
        and not id_map_path.is_symlink(),
        "published output incomplete",
    )
    require(load(ledger_root).currency == base, "published currency mismatch")
    require(
        json.loads(id_map_path.read_text(encoding="utf-8")) == ids,
        "published id map mismatch",
    )
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        meta = dict(db.execute("SELECT key,value FROM proj_meta").fetchall())
        require(
            meta.get("schema_version") == "5"
            and meta.get("state") == "READY"
            and meta.get("operating_currency") == base,
            "published database not ready",
        )
        count = db.execute("SELECT count(*) FROM proj_transactions WHERE flag!='P'").fetchone()[0]
        require(count == len(set(ids.values())), "published transaction mismatch")


def _install_published(main, database, output, sources, base, ids):
    ledger_root = main.parent
    data_root = database.parent
    token = uuid4().hex
    old_ledger = ledger_root.with_name(f".{ledger_root.name}.beanmind-old-{token}")
    require(not old_ledger.exists() and not old_ledger.is_symlink(), "staging collision")
    id_map = data_root / "migration-id-map.json"
    require(not id_map.is_symlink() and (not id_map.exists() or id_map.is_file()), "invalid id map")
    old_idmap = (
        id_map.with_name(f".{id_map.name}.beanmind-old-{token}") if id_map.exists() else None
    )
    require(old_idmap is None or not old_idmap.exists(), "staging collision")
    source_paths = {source.resolve().relative_to(ledger_root.resolve()) for source in sources}
    old_moves = []
    new_moves = []
    preserved = []
    try:
        os.replace(ledger_root, old_ledger)
        old_moves.append((ledger_root, old_ledger))
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(str(database) + suffix)
            if not path.exists():
                continue
            require(path.is_file() and not path.is_symlink(), "invalid legacy database file")
            staged = path.with_name(f".{path.name}.beanmind-old-{token}")
            require(not staged.exists(), "staging collision")
            os.replace(path, staged)
            old_moves.append((path, staged))
        if old_idmap is not None:
            os.replace(id_map, old_idmap)
            old_moves.append((id_map, old_idmap))
        for src, dst in (
            (output / "ledger", ledger_root),
            (output / "beanmind.db", database),
            (output / "migration-id-map.json", id_map),
        ):
            require(not dst.exists() and not dst.is_symlink(), "publish target exists")
            os.replace(src, dst)
            new_moves.append((src, dst))
        _verify_installed(ledger_root, database, id_map, base, ids)
        for item in sorted(old_ledger.rglob("*"), key=lambda p: str(p)):
            if not (item.is_file() or item.is_symlink()):
                continue
            relative = item.relative_to(old_ledger)
            if relative in source_paths:
                continue
            destination = ledger_root / relative
            require(
                not destination.exists() and not destination.is_symlink(),
                "legacy file conflicts with v5 ledger",
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(item, destination)
            preserved.append((item, destination))
    except Exception:
        for item, destination in reversed(preserved):
            try:
                if destination.exists() or destination.is_symlink():
                    item.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(destination, item)
            except OSError:
                pass
        for _, dst in reversed(new_moves):
            try:
                if dst.is_dir() and not dst.is_symlink():
                    shutil.rmtree(dst)
                elif dst.exists() or dst.is_symlink():
                    dst.unlink()
            except OSError:
                pass
        for original, staged in reversed(old_moves):
            try:
                if staged.exists() or staged.is_symlink():
                    os.replace(staged, original)
            except OSError:
                pass
        raise
    removed = len(source_paths)
    if old_ledger.exists():
        shutil.rmtree(old_ledger)
    for original, staged in old_moves:
        if original == ledger_root:
            continue
        if staged.exists() or staged.is_symlink():
            staged.unlink()
            removed += 1
    shutil.rmtree(output, ignore_errors=True)
    return removed


def migrate_in_place(main, database, backup_dir, allow_unmatched_executions=False):
    """Migrate legacy data into the configured ledger/database paths with backup and rollback."""
    main = main.resolve(strict=True)
    database = database.resolve(strict=True)
    require(main.is_file() and database.is_file(), "missing inputs")
    ledger_root = main.parent
    output = database.parent / f".beanmind-v5-publish-{uuid4().hex}"
    require(not output.exists() and not output.is_symlink(), "staging collision")
    _validate_in_place_targets(main, database, output, backup_dir)
    _ensure_legacy_ledger(main)
    _ensure_legacy_database(database)
    old_hash = digest(database)
    sources = source_files(main)
    backup = backup_dir.resolve()
    _backup_old(main, database, sources, backup)
    try:
        result = migrate(
            main,
            database,
            output=output,
            apply=True,
            allow_unmatched_executions=allow_unmatched_executions,
            remove_old=False,
        )
        require(
            digest(database) == old_hash and sources == source_files(main),
            "inputs changed",
        )
        base = load(output / "ledger").currency
        ids = json.loads((output / "migration-id-map.json").read_text(encoding="utf-8"))
        removed = _install_published(main, database, output, sources, base, ids)
    except Exception:
        if output.exists() and not output.is_symlink():
            shutil.rmtree(output, ignore_errors=True)
        raise
    return dict(
        mode="auto-apply",
        transactions=result["transactions"],
        projection=result["projection"],
        drift=result["drift"],
        removed_old_files=removed,
        backup_dir=str(backup),
    )


def migrate(
    main,
    database,
    output=None,
    apply=False,
    allow_unmatched_executions=False,
    remove_old=False,
    backup_dir=None,
):
    main = main.resolve(strict=True)
    database = database.resolve(strict=True)
    require(main.is_file() and database.is_file(), "missing inputs")
    require(not apply or output is not None, "output required")
    parent = None
    if output is not None:
        require(not output.is_symlink() and not output.exists(), "output must be new")
        output = output.resolve()
        require(
            not output.is_relative_to(main.parent) and output.parent.is_dir(),
            "invalid output location",
        )
        if apply:
            parent = output.parent
    require(not backup_dir or remove_old, "backup-dir requires remove-old")
    require(not remove_old or apply, "remove-old requires apply")
    if remove_old:
        _validate_cleanup_targets(main, database, output, backup_dir)
        _ensure_legacy_ledger(main)
        _ensure_legacy_database(database)
    wal = Path(str(database) + "-wal")
    require(not wal.exists() or not wal.stat().st_size, "nonempty WAL")
    old_hash = digest(database)
    sources = source_files(main)
    entries, base = legacy(main, sources)
    with (
        closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as old,
        TemporaryDirectory(dir=parent) as tmp,
    ):
        old.row_factory = sqlite3.Row
        old.execute("PRAGMA query_only=ON")
        files, ids = convert(
            entries, base, sources, [r[0] for r in old.execute("SELECT code FROM currencies")]
        )
        target = Path(tmp) / "v5"
        target.mkdir()
        engine = open_database(target / "beanmind.db")
        try:
            projection = Projection(target / "ledger", engine)
            LedgerTransactionCoordinator(projection).initialize(uuid4(), files)
            snapshot = load(projection.root)
            require(snapshot.currency == base, "operating currency mismatch")
            definitions = {e.currency: e for e in snapshot.entries if isinstance(e, data.Commodity)}
            for e in entries:
                if isinstance(e, data.Commodity):
                    migrated = definitions[e.currency]
                    require(
                        e.date == migrated.date
                        and set(metadata(e.meta)) <= set(metadata(migrated.meta)),
                        "commodity mismatch",
                    )
            with localcontext() as ctx:
                ctx.prec = 128
                require(evidence(entries, ids) == evidence(snapshot.entries), "financial mismatch")
            with engine.begin() as db:
                copy_settings(
                    old, db, base, ids, allow_unmatched_executions=allow_unmatched_executions
                )
                projected = {
                    r[0]
                    for r in db.exec_driver_sql("SELECT id FROM proj_transactions WHERE flag!='P'")
                }
                require(projected == set(ids.values()), "ID mismatch")
            # Re-index display labels after copying application settings.
            projection.rebuild()
            status = projection.check()
            require(status["state"] == "READY" and not status["drift"], "projection drift")
            (target / "migration-id-map.json").write_text(
                json.dumps(ids, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        finally:
            engine.dispose()
        require(not wal.exists() or not wal.stat().st_size, "WAL appeared")
        require(old_hash == digest(database) and sources == source_files(main), "inputs changed")
        backup = None
        if apply:
            require(not output.exists() and not output.is_symlink(), "output changed")
            if remove_old and backup_dir is not None:
                backup = backup_dir.resolve()
                _backup_old(main, database, sources, backup)
            try:
                target.rename(output)
            except Exception:
                if backup is not None:
                    shutil.rmtree(backup, ignore_errors=True)
                raise
            _verify_published(output, base, ids)
        removed = _remove_old_data(main, database, sources, old_hash) if remove_old else 0
        return dict(
            mode="apply" if apply else "dry-run",
            transactions=len(ids),
            projection=status["state"],
            drift=status["drift"],
            removed_old_files=removed,
        )


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--database", type=Path, required=True)
    p.add_argument("--output-dir", type=Path)
    p.add_argument("--apply", action="store_true")
    p.add_argument(
        "--allow-unmatched-executions",
        action="store_true",
        help="Archive historical recurring_executions whose legacy transaction_id is absent from the ledger.",
    )
    p.add_argument(
        "--remove-old",
        action="store_true",
        help="Delete legacy ledger source files and legacy database only after the new output is published and verified.",
    )
    p.add_argument(
        "--backup-dir",
        type=Path,
        help="With --remove-old: copy legacy data into this new directory and verify it before deletion.",
    )
    args = p.parse_args()
    try:
        print(
            json.dumps(
                migrate(
                    args.ledger,
                    args.database,
                    args.output_dir,
                    args.apply,
                    allow_unmatched_executions=args.allow_unmatched_executions,
                    remove_old=args.remove_old,
                    backup_dir=args.backup_dir,
                )
            )
        )
    except Exception as exc:
        print("Migration rejected:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli())
