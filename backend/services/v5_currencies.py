"""v5 currencies (Beancount authoritative + SQLite UI display) and exchange rates (manual + SAFE FX)."""

from calendar import monthrange
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import re
from uuid import UUID

from beancount.core import data
from beancount.parser import lexer, parser

from backend.infrastructure.fx.safe_fx_client import SafeFxClient
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import COMMODITIES
from backend.persistence.database import decimal_text
from backend.persistence.projection import Projection, RebuildFailed, fingerprint
from backend.services.v5_summary import ProjectionDirty

_CODE_RE = re.compile(r"^[A-Z][A-Z0-9]{1,23}$")
_YM_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")
_PRICE_SCALE = Decimal("0.00000001")

DEFAULT_META: dict[str, tuple[str, str]] = {
    "CNY": ("人民币", "¥"),
    "USD": ("美元", "$"),
    "HKD": ("港元", "HK$"),
    "JPY": ("日元", "¥"),
    "EUR": ("欧元", "€"),
    "GBP": ("英镑", "£"),
    "AUD": ("澳元", "A$"),
    "CAD": ("加元", "C$"),
    "SGD": ("新加坡元", "S$"),
    "CHF": ("瑞士法郎", "CHF"),
    "KRW": ("韩元", "₩"),
    "THB": ("泰铢", "฿"),
}

SAFE_CURRENCY_NAMES: dict[str, str] = {
    "美元": "USD",
    "欧元": "EUR",
    "日元": "JPY",
    "港元": "HKD",
    "英镑": "GBP",
    "澳元": "AUD",
    "新西兰元": "NZD",
    "新加坡元": "SGD",
    "瑞士法郎": "CHF",
    "加元": "CAD",
    "瑞典克朗": "SEK",
    "里拉": "TRY",
    "泰铢": "THB",
    "澳门元": "MOP",
    "林吉特": "MYR",
    "卢布": "RUB",
    "兰特": "ZAR",
    "韩元": "KRW",
    "迪拉姆": "AED",
    "里亚尔": "SAR",
    "福林": "HUF",
    "兹罗提": "PLN",
    "丹麦克朗": "DKK",
    "挪威克朗": "NOK",
    "比索": "MXN",
    "人民币": "CNY",
}


class CurrencyInUse(ValueError):
    pass


class CurrencyNotFound(LookupError):
    pass


class RateNotFound(LookupError):
    pass


class SafeFxUnavailable(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_ready(db):
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["projection_version"], meta["operating_currency"]


def _snapshot(db):
    db.exec_driver_sql("BEGIN")
    return _check_ready(db)


def _in_use_currencies(db, operating: str) -> set[str]:
    used = {operating}
    for (code,) in db.exec_driver_sql("SELECT DISTINCT currency FROM proj_postings"):
        used.add(code)
    for (code,) in db.exec_driver_sql("SELECT DISTINCT price_currency FROM proj_postings WHERE price_currency IS NOT NULL"):
        used.add(code)
    for (code,) in db.exec_driver_sql("SELECT DISTINCT cost_currency FROM proj_postings WHERE cost_currency IS NOT NULL"):
        used.add(code)
    for (code,) in db.exec_driver_sql("SELECT DISTINCT currency FROM proj_assertions"):
        used.add(code)
    for base, quote in db.exec_driver_sql("SELECT DISTINCT base_currency,quote_currency FROM proj_prices"):
        used.add(base)
        used.add(quote)
    for cjson, climit in db.exec_driver_sql("SELECT currencies_json,credit_limit_currency FROM proj_accounts"):
        for code in json.loads(cjson or "[]"):
            used.add(code)
        if climit:
            used.add(climit)
    return used


def list_currencies(projection: Projection) -> dict:
    with projection.engine.connect() as db:
        _, operating = _snapshot(db)
        used = _in_use_currencies(db, operating)
        ui_rows = {
            r["code"]: dict(r)
            for r in db.exec_driver_sql(
                "SELECT code,display_name,symbol,is_enabled,sort_order FROM app_currencies"
            ).mappings()
        }
        commodities = db.exec_driver_sql(
            "SELECT code,precision FROM proj_commodities ORDER BY code"
        ).all()

    items = []
    for code, prec in commodities:
        ui = ui_rows.get(code)
        default_name, default_sym = DEFAULT_META.get(code, (code, code))
        items.append(
            {
                "code": code,
                "precision": int(prec),
                "display_name": ui["display_name"] if ui else default_name,
                "symbol": ui["symbol"] if ui else default_sym,
                "is_enabled": bool(ui["is_enabled"]) if ui else True,
                "sort_order": int(ui["sort_order"]) if ui else (0 if code == operating else 100),
                "is_operating": code == operating,
                "in_use": code in used,
            }
        )
    items.sort(key=lambda c: (not c["is_operating"], c["sort_order"], c["code"]))
    return {"operating_currency": operating, "currencies": items}


def create_currency(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    code: str,
    precision: int,
    display_name: str,
    symbol: str,
    sort_order: int = 100,
) -> dict:
    code = code.strip().upper()
    display_name = display_name.strip()
    symbol = symbol.strip()
    if (
        not _CODE_RE.fullmatch(code)
        or type(precision) is not int
        or not 0 <= precision <= 8
        or not display_name
        or len(display_name) > 40
        or any(ord(c) < 32 for c in display_name)
        or not symbol
        or len(symbol) > 12
        or any(ord(c) < 32 for c in symbol)
    ):
        raise ValueError("Invalid currency definition")

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "currency_create" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            exists = db.exec_driver_sql(
                "SELECT 1 FROM proj_commodities WHERE code=?", (code,)
            ).first()
            if exists:
                raise WriteConflict("Currency already exists")
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        if fingerprint(writer.root, COMMODITIES) != expected[COMMODITIES]:
            raise WriteConflict("Commodities shard changed externally")
        source = (writer.root / COMMODITIES).read_text(encoding="utf-8")
        addition = f"2000-01-01 commodity {code}\n  precision: {precision}\n"
        new_source = source + ("\n" if source and not source.endswith("\n\n") else "") + addition
        try:
            op = writer.replace(operation_id, "currency_create", {COMMODITIES: new_source}, expected, code)
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc

    now = _now()
    with writer.engine.begin() as db:
        db.exec_driver_sql(
            """INSERT OR REPLACE INTO app_currencies
               (code,display_name,symbol,is_enabled,sort_order,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (code, display_name, symbol, 1, int(sort_order), now, now),
        )
    return op


def update_currency_display(
    projection: Projection,
    code: str,
    *,
    display_name: str | None = None,
    symbol: str | None = None,
    is_enabled: bool | None = None,
    sort_order: int | None = None,
) -> dict:
    code = code.strip().upper()
    with projection.engine.begin() as db:
        _, operating = _check_ready(db)
        row = db.exec_driver_sql(
            "SELECT code,precision FROM proj_commodities WHERE code=?", (code,)
        ).first()
        if not row:
            raise CurrencyNotFound(code)
        used = _in_use_currencies(db, operating)
        if is_enabled is False and code in used:
            raise CurrencyInUse(f"Currency {code} is in use")

        existing = db.exec_driver_sql(
            "SELECT display_name,symbol,is_enabled,sort_order,created_at FROM app_currencies WHERE code=?",
            (code,),
        ).mappings().first()
        default_name, default_sym = DEFAULT_META.get(code, (code, code))
        final_name = (display_name.strip() if display_name is not None else (existing["display_name"] if existing else default_name))
        final_sym = (symbol.strip() if symbol is not None else (existing["symbol"] if existing else default_sym))
        final_enabled = bool(is_enabled) if is_enabled is not None else (bool(existing["is_enabled"]) if existing else True)
        final_order = int(sort_order) if sort_order is not None else (int(existing["sort_order"]) if existing else 100)
        if (
            not final_name
            or len(final_name) > 40
            or any(ord(c) < 32 for c in final_name)
            or not final_sym
            or len(final_sym) > 12
            or any(ord(c) < 32 for c in final_sym)
        ):
            raise ValueError("Invalid currency display metadata")
        now = _now()
        created = existing["created_at"] if existing else now
        db.exec_driver_sql(
            """INSERT OR REPLACE INTO app_currencies
               (code,display_name,symbol,is_enabled,sort_order,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (code, final_name, final_sym, int(final_enabled), final_order, created, now),
        )
    return {
        "code": code,
        "precision": int(row[1]),
        "display_name": final_name,
        "symbol": final_sym,
        "is_enabled": final_enabled,
        "sort_order": final_order,
        "is_operating": code == operating,
        "in_use": code in used,
    }


def _remove_commodity_directive(source: str, code: str) -> str:
    entries, errors, _ = parser.parse_string(source)
    if errors:
        raise WriteConflict("Invalid commodities source")
    target = next((e for e in entries if isinstance(e, data.Commodity) and e.currency == code), None)
    if target is None:
        raise CurrencyNotFound(code)
    lines = source.split("\n")
    start = target.meta["lineno"] - 1
    key = None
    for token, line, _, value in lexer.lex_iter_string("\n".join(lines[start + 1 :]) + "\n"):
        if token == "KEY":
            key, first = value, start + line
        elif token == "EOL":
            if key is not None:
                for idx in range(first, start + line):
                    lines[idx] = None
            key = None
        elif token != "INDENT" and key is None:
            break
    lines[start] = None
    return "\n".join(line for line in lines if line is not None)


def delete_currency(writer: LedgerTransactionCoordinator, operation_id: UUID, code: str) -> dict:
    code = code.strip().upper()
    with writer.projection.lock:
        with writer.engine.connect() as db:
            _, operating = _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "currency_delete" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            if not db.exec_driver_sql("SELECT 1 FROM proj_commodities WHERE code=?", (code,)).first():
                raise CurrencyNotFound(code)
            if code in _in_use_currencies(db, operating):
                raise CurrencyInUse(f"Currency {code} is in use")
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        if fingerprint(writer.root, COMMODITIES) != expected[COMMODITIES]:
            raise WriteConflict("Commodities shard changed externally")
        source = (writer.root / COMMODITIES).read_text(encoding="utf-8")
        new_source = _remove_commodity_directive(source, code)
        try:
            op = writer.replace(operation_id, "currency_delete", {COMMODITIES: new_source}, expected, code)
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc

    with writer.engine.begin() as db:
        db.exec_driver_sql("DELETE FROM app_currencies WHERE code=?", (code,))
    return op


def list_exchange_rates(
    projection: Projection,
    *,
    base_currency: str | None = None,
    quote_currency: str | None = None,
    year: int | None = None,
) -> dict:
    clauses = []
    params: list = []
    if base_currency:
        clauses.append("base_currency = ?")
        params.append(base_currency.strip().upper())
    if quote_currency:
        clauses.append("quote_currency = ?")
        params.append(quote_currency.strip().upper())
    if year is not None:
        clauses.append("price_date LIKE ?")
        params.append(f"{year:04d}-%")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with projection.engine.connect() as db:
        _, operating = _snapshot(db)
        rows = db.exec_driver_sql(
            f"""SELECT id,price_date,base_currency,quote_currency,rate_dec,source_file,source_lineno
                FROM proj_prices {where}
                ORDER BY price_date DESC, id DESC""",
            tuple(params),
        ).mappings().all()
    return {
        "operating_currency": operating,
        "rates": [
            {
                "id": int(r["id"]),
                "price_date": r["price_date"],
                "base_currency": r["base_currency"],
                "quote_currency": r["quote_currency"],
                "rate": r["rate_dec"],
                "source_file": r["source_file"],
            }
            for r in rows
        ],
    }


def _price_shard(day: date) -> str:
    return f"prices/{day.year:04d}.bean"


def _upsert_prices_in_text(source: str, updates: list[tuple[date, str, str, Decimal]]) -> str:
    lines = source.splitlines(keepends=True) if source else []
    by_key = {(d.isoformat(), b, q): decimal_text(r) for d, b, q, r in updates}
    replaced: set[tuple[str, str, str]] = set()
    new_lines = []
    price_re = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})\s+price\s+([A-Z0-9]+)\s+[0-9.]+\s+([A-Z0-9]+)\b")
    for line in lines:
        m = price_re.match(line.strip())
        if m:
            key = (m.group(1), m.group(2), m.group(3))
            if key in by_key:
                new_lines.append(f"{key[0]} price {key[1]} {by_key[key]} {key[2]}\n")
                replaced.add(key)
                continue
        new_lines.append(line)
    for d, b, q, r in updates:
        key = (d.isoformat(), b, q)
        if key not in replaced:
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            new_lines.append(f"{key[0]} price {b} {decimal_text(r)} {q}\n")
    return "".join(new_lines)


def upsert_exchange_rate(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    price_date: date,
    base_currency: str,
    quote_currency: str,
    rate: str,
) -> dict:
    base = base_currency.strip().upper()
    quote = quote_currency.strip().upper()
    try:
        rate_dec = Decimal(str(rate).strip())
    except InvalidOperation as exc:
        raise ValueError("Invalid exchange rate") from exc
    if base == quote or not rate_dec.is_finite() or rate_dec <= 0:
        raise ValueError("Invalid exchange rate")

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "price_upsert" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            known = {c for (c,) in db.exec_driver_sql("SELECT code FROM proj_commodities")}
            if base not in known or quote not in known:
                raise ValueError("Unknown currency")
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        shard = _price_shard(price_date)
        if shard in expected:
            if fingerprint(writer.root, shard) != expected[shard]:
                raise WriteConflict("Prices shard changed externally")
            old_text = (writer.root / shard).read_text(encoding="utf-8")
        else:
            old_text = ""
        new_text = _upsert_prices_in_text(old_text, [(price_date, base, quote, rate_dec)])
        try:
            return writer.replace(
                operation_id,
                "price_upsert",
                {shard: new_text},
                expected,
                f"{price_date.isoformat()}:{base}:{quote}",
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc


def delete_exchange_rate(writer: LedgerTransactionCoordinator, operation_id: UUID, rate_id: int) -> dict:
    with writer.projection.lock:
        with writer.engine.connect() as db:
            _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "price_delete" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            row = db.exec_driver_sql(
                "SELECT id,source_file,source_lineno FROM proj_prices WHERE id=?", (rate_id,)
            ).mappings().first()
            if not row:
                raise RateNotFound(str(rate_id))
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        src_file = row["source_file"]
        if src_file not in expected or fingerprint(writer.root, src_file) != expected[src_file]:
            raise WriteConflict("Prices shard changed externally")
        lines = (writer.root / src_file).read_text(encoding="utf-8").splitlines(keepends=True)
        lineno = int(row["source_lineno"])
        if lineno < 1 or lineno > len(lines):
            raise WriteConflict("Price line out of range")
        del lines[lineno - 1]
        try:
            return writer.replace(
                operation_id, "price_delete", {src_file: "".join(lines)}, expected, str(rate_id)
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc


def _parse_safe_cny_rates(rows) -> dict[str, Decimal]:
    rates: dict[str, Decimal] = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            continue
        base_qty, base_name, quote_qty, quote_name = row
        if not isinstance(base_name, str) or not isinstance(quote_name, str):
            continue
        base_code = SAFE_CURRENCY_NAMES.get(base_name)
        quote_code = SAFE_CURRENCY_NAMES.get(quote_name)
        if not base_code or not quote_code:
            continue
        try:
            b_dec = Decimal(str(base_qty))
            q_dec = Decimal(str(quote_qty))
        except InvalidOperation:
            continue
        if b_dec <= 0 or q_dec <= 0:
            continue
        if quote_code == "CNY" and base_code != "CNY":
            rates[base_code] = q_dec / b_dec
        elif base_code == "CNY" and quote_code != "CNY":
            rates[quote_code] = b_dec / q_dec
    return rates


def sync_safe_monthly_rates(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    year_month: str,
    fx_client: SafeFxClient | None = None,
) -> dict:
    """Fetch SAFE FX rates OUTSIDE any write lock, then commit prices shard under short lock."""
    if not _YM_RE.fullmatch(year_month):
        raise ValueError("Invalid year_month")
    y, m = int(year_month[:4]), int(year_month[5:7])
    today = date.today()
    last_dom = monthrange(y, m)[1]
    query_day = min(today, date(y, m, last_dom)) if (y, m) == (today.year, today.month) else date(y, m, 1)

    # Step 1: Read-only snapshot OUTSIDE writer_slot
    with writer.engine.connect() as db:
        _, operating = _snapshot(db)
        prior = writer.operation(operation_id)
        if prior:
            if prior["op_type"] == "price_safe_sync" and prior["state"] == "COMPLETED":
                return {**prior, "quote_date": None, "updated_count": 0}
            raise WriteConflict("Operation ID already used")
        commodities = [c for (c,) in db.exec_driver_sql("SELECT code FROM proj_commodities") if c != operating]
        disabled = {
            c
            for (c,) in db.exec_driver_sql("SELECT code FROM app_currencies WHERE is_enabled=0")
        }
        target_codes = [c for c in commodities if c not in disabled]

    if not target_codes:
        raise ValueError("No enabled foreign currencies to sync")

    # Step 2: External HTTP fetch strictly OUTSIDE writer lock!
    client = fx_client or SafeFxClient()
    fetched = client.fetch_first_quote_day(query_day)
    if fetched is None:
        raise SafeFxUnavailable("SAFE FX quote unavailable")
    quote_day, rows = fetched
    cny_rates = _parse_safe_cny_rates(rows)
    cny_rates.setdefault("CNY", Decimal(1))

    op_cny = Decimal(1) if operating == "CNY" else cny_rates.get(operating)
    if op_cny is None or op_cny <= 0:
        raise SafeFxUnavailable(f"Operating currency {operating} not quoted by SAFE")

    updates: list[tuple[date, str, str, Decimal]] = []
    for code in sorted(target_codes):
        foreign_cny = cny_rates.get(code)
        if foreign_cny is None or foreign_cny <= 0:
            continue
        converted = (foreign_cny / op_cny).quantize(_PRICE_SCALE, rounding=ROUND_HALF_UP)
        if converted > 0:
            updates.append((quote_day, code, operating, converted))

    if not updates:
        raise SafeFxUnavailable("No matching foreign currencies in SAFE quote")

    # Step 3: Short write lock commit via single coordinator
    with writer.projection.lock:
        with writer.engine.connect() as db:
            _snapshot(db)
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }
        shard = _price_shard(quote_day)
        old_text = (writer.root / shard).read_text(encoding="utf-8") if shard in expected else ""
        new_text = _upsert_prices_in_text(old_text, updates)
        try:
            op = writer.replace(
                operation_id, "price_safe_sync", {shard: new_text}, expected, quote_day.isoformat()
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc
    return {**op, "quote_date": quote_day.isoformat(), "updated_count": len(updates)}
