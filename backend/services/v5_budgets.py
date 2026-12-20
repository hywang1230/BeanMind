"""v5 monthly multi-account budgets with strict overlap validation and transaction-date FX conversion."""

from calendar import monthrange
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import json
import re

from beancount.core import account

from backend.domain.finance import Rates
from backend.ledger.format import is_valid_account, uuid7
from backend.persistence.database import decimal_text, quantize_decimal
from backend.persistence.projection import Projection
from backend.services.v5_summary import ProjectionDirty

_YM_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")
_Q2 = Decimal("0.01")


class OverlappingBudgetPattern(ValueError):
    def __init__(self, first: str, second: str):
        super().__init__(f"Overlapping budget patterns: {first} and {second}")
        self.first = first
        self.second = second


class BudgetAlreadyExists(RuntimeError):
    pass


class BudgetConflict(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_ym(year_month: str) -> tuple[int, int, date, date]:
    if not _YM_RE.fullmatch(year_month):
        raise ValueError("Invalid year_month")
    y, m = int(year_month[:4]), int(year_month[5:7])
    last_day = monthrange(y, m)[1]
    return y, m, date(y, m, 1), date(y, m, last_day)


def _prev_ym(year_month: str) -> str:
    y, m, _, _ = _parse_ym(year_month)
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def _patterns_overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ":") or b.startswith(a + ":")


def _account_matches(acct: str, patterns: list[str]) -> bool:
    return any(acct == p or acct.startswith(p + ":") for p in patterns)


def validate_budget_items(items: list[dict]) -> list[dict]:
    seen_patterns: list[str] = []
    cleaned = []
    for idx, item in enumerate(items):
        name = (item.get("name") or "").strip()
        if not name or any(ord(c) < 32 for c in name) or len(name) > 60:
            raise ValueError("Invalid budget item name")
        raw_amount = item.get("amount")
        try:
            amount = Decimal(str(raw_amount))
        except InvalidOperation as exc:
            raise ValueError("Invalid budget item amount") from exc
        if not amount.is_finite() or amount <= 0:
            raise ValueError("Budget item amount must be positive")
        patterns = item.get("account_patterns") or []
        if not isinstance(patterns, list) or not patterns:
            raise ValueError("Budget item requires at least one account pattern")
        clean_patterns = []
        for p in patterns:
            if not isinstance(p, str) or not p.startswith("Expenses:") or not is_valid_account(p):
                raise ValueError(f"Invalid expense pattern: {p}")
            for existing in seen_patterns:
                if _patterns_overlap(p, existing):
                    raise OverlappingBudgetPattern(existing, p)
            seen_patterns.append(p)
            clean_patterns.append(p)
        cleaned.append(
            {
                "id": item.get("id") or str(uuid7()),
                "name": name,
                "account_patterns": clean_patterns,
                "amount": decimal_text(amount),
                "display_order": int(item.get("display_order", idx)),
            }
        )
    return cleaned


def _calc_metrics(
    budget: Decimal | None,
    spent: Decimal,
    incomplete: bool,
    *,
    remaining_days: int | None,
    precision: int = 2,
) -> dict:
    if incomplete:
        return {
            "spent": None,
            "remaining": None,
            "percent": None,
            "daily_available": None,
            "status": "incomplete",
        }
    spent_q = quantize_decimal(spent, precision)
    if budget is None:
        return {
            "spent": decimal_text(spent_q),
            "remaining": None,
            "percent": None,
            "daily_available": None,
            "status": "unset",
        }
    remaining = budget - spent_q
    percent = (spent * Decimal(100) / budget).quantize(_Q2, rounding=ROUND_HALF_UP)
    if percent > Decimal(100):
        status = "over"
    elif percent >= Decimal(80):
        status = "warning"
    else:
        status = "normal"
    daily = None
    if remaining_days is not None and remaining_days > 0:
        avail = remaining if remaining > 0 else Decimal(0)
        daily = decimal_text(quantize_decimal(avail / Decimal(remaining_days), precision))
    return {
        "spent": decimal_text(spent_q),
        "remaining": decimal_text(remaining),
        "percent": decimal_text(percent),
        "daily_available": daily,
        "status": status,
    }


def get_monthly_budget(projection: Projection, year_month: str, *, today: date | None = None) -> dict:
    y, m, first, last = _parse_ym(year_month)
    now_day = today or date.today()
    if now_day.year == y and now_day.month == m:
        remaining_days = (last - now_day).days + 1
    elif now_day < first:
        remaining_days = (last - first).days + 1
    else:
        remaining_days = None

    with projection.engine.connect() as db, localcontext() as ctx:
        ctx.prec = 96
        sql = db.exec_driver_sql
        sql("BEGIN")
        meta = dict(sql("SELECT key,value FROM proj_meta").all())
        if meta["state"] != "READY":
            raise ProjectionDirty()
        operating = meta["operating_currency"]
        op_prec = int(
            dict(db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()).get(operating, 2)
        )

        budget_row = sql(
            "SELECT year_month,total_amount_dec,currency,updated_at FROM app_monthly_budgets WHERE year_month=?",
            (year_month,),
        ).mappings().first()

        item_rows = sql(
            """SELECT id,name,account_patterns_json,amount_dec,display_order
               FROM app_monthly_budget_items
               WHERE year_month=?
               ORDER BY display_order ASC, id ASC""",
            (year_month,),
        ).mappings().all()

        rates = Rates(
            operating,
            (
                (date.fromisoformat(d), b, q, Decimal(v))
                for d, b, q, v in sql(
                    "SELECT price_date,base_currency,quote_currency,rate_dec FROM proj_prices ORDER BY price_date,id"
                )
            ),
        )

        expense_rows = sql(
            """SELECT p.account,p.currency,p.amount_dec,t.tx_date,p.price_dec,p.total_price_dec,p.price_currency
               FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
               WHERE t.tx_date BETWEEN ? AND ? AND p.root_type='Expenses'
               ORDER BY t.tx_date,t.id,p.seq""",
            (first.isoformat(), last.isoformat()),
        ).all()

    parsed_items = [
        {
            "id": r["id"],
            "name": r["name"],
            "account_patterns": json.loads(r["account_patterns_json"]),
            "amount": Decimal(r["amount_dec"]),
            "display_order": int(r["display_order"]),
            "spent": Decimal(0),
            "incomplete": False,
        }
        for r in item_rows
    ]

    total_spent = Decimal(0)
    total_incomplete = False
    missing_rates: list[dict] = []
    missing_seen: set[tuple[str, str]] = set()

    with localcontext() as ctx:
        ctx.prec = 96
        for acct, code, raw_amt, tx_day_str, unit_p, total_p, quote in expense_rows:
            amount = Decimal(raw_amt)
            tx_day = date.fromisoformat(tx_day_str)
            converted = rates.flow(
                amount,
                code,
                tx_day,
                price=Decimal(unit_p) if unit_p else None,
                total=Decimal(total_p) if total_p else None,
                quote=quote,
            )
            if converted is None:
                total_incomplete = True
                key = (tx_day_str, code)
                if key not in missing_seen:
                    missing_seen.add(key)
                    missing_rates.append(
                        {"date": tx_day_str, "currency": code, "amount": decimal_text(amount)}
                    )
                for item in parsed_items:
                    if _account_matches(acct, item["account_patterns"]):
                        item["incomplete"] = True
            else:
                total_spent += converted
                for item in parsed_items:
                    if _account_matches(acct, item["account_patterns"]):
                        item["spent"] += converted

    total_budget_dec = (
        Decimal(budget_row["total_amount_dec"])
        if budget_row and budget_row["total_amount_dec"] is not None
        else None
    )
    total_metrics = _calc_metrics(
        total_budget_dec, total_spent, total_incomplete, remaining_days=remaining_days, precision=op_prec
    )

    items_out = []
    for item in parsed_items:
        m_info = _calc_metrics(
            item["amount"], item["spent"], item["incomplete"], remaining_days=remaining_days, precision=op_prec
        )
        items_out.append(
            {
                "id": item["id"],
                "name": item["name"],
                "account_patterns": item["account_patterns"],
                "amount": decimal_text(item["amount"]),
                "display_order": item["display_order"],
                **m_info,
            }
        )

    return {
        "year_month": year_month,
        "currency": operating,
        "updated_at": budget_row["updated_at"] if budget_row else None,
        "total_amount": decimal_text(total_budget_dec) if total_budget_dec is not None else None,
        **total_metrics,
        "items": items_out,
        "missing_exchange_rates": missing_rates,
    }


def save_monthly_budget(
    projection: Projection,
    year_month: str,
    *,
    total_amount: str | None,
    items: list[dict],
    if_match: str | None = None,
) -> dict:
    _parse_ym(year_month)
    total_dec_str = None
    if total_amount is not None and str(total_amount).strip() != "":
        try:
            dec = Decimal(str(total_amount).strip())
        except InvalidOperation as exc:
            raise ValueError("Invalid total budget amount") from exc
        if not dec.is_finite() or dec <= 0:
            raise ValueError("Total budget must be positive")
        total_dec_str = decimal_text(dec)

    clean_items = validate_budget_items(items)
    etag = if_match.strip().strip('"') if if_match else None
    now = _now()

    with projection.engine.begin() as db:
        meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
        if meta["state"] != "READY":
            raise ProjectionDirty()
        operating = meta["operating_currency"]
        op_prec = int(
            dict(db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()).get(operating, 2)
        )

        existing = db.exec_driver_sql(
            "SELECT updated_at,created_at FROM app_monthly_budgets WHERE year_month=?",
            (year_month,),
        ).mappings().first()
        if etag and existing and existing["updated_at"] != etag:
            raise BudgetConflict("Budget modified concurrently")

        created_at = existing["created_at"] if existing else now
        db.exec_driver_sql(
            """INSERT OR REPLACE INTO app_monthly_budgets
               (year_month,total_amount_dec,currency,created_at,updated_at)
               VALUES (?,?,?,?,?)""",
            (year_month, total_dec_str, operating, created_at, now),
        )
        db.exec_driver_sql("DELETE FROM app_monthly_budget_items WHERE year_month=?", (year_month,))
        for item in clean_items:
            db.exec_driver_sql(
                """INSERT INTO app_monthly_budget_items
                   (id,year_month,name,account_patterns_json,amount_dec,display_order)
                   VALUES (?,?,?,?,?,?)""",
                (
                    item["id"],
                    year_month,
                    item["name"],
                    json.dumps(item["account_patterns"], ensure_ascii=False),
                    item["amount"],
                    item["display_order"],
                ),
            )
    return get_monthly_budget(projection, year_month)


def copy_previous_budget(projection: Projection, year_month: str, *, overwrite: bool = False) -> dict:
    _parse_ym(year_month)
    prev = _prev_ym(year_month)
    now = _now()
    with projection.engine.begin() as db:
        meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
        if meta["state"] != "READY":
            raise ProjectionDirty()
        operating = meta["operating_currency"]
        op_prec = int(
            dict(db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()).get(operating, 2)
        )

        src = db.exec_driver_sql(
            "SELECT total_amount_dec FROM app_monthly_budgets WHERE year_month=?", (prev,)
        ).mappings().first()
        src_items = db.exec_driver_sql(
            """SELECT name,account_patterns_json,amount_dec,display_order
               FROM app_monthly_budget_items WHERE year_month=?
               ORDER BY display_order ASC, id ASC""",
            (prev,),
        ).mappings().all()
        if not src and not src_items:
            raise ValueError("Previous month has no budget")

        target = db.exec_driver_sql(
            "SELECT year_month FROM app_monthly_budgets WHERE year_month=?", (year_month,)
        ).first()
        if target and not overwrite:
            raise BudgetAlreadyExists(year_month)

        db.exec_driver_sql(
            """INSERT OR REPLACE INTO app_monthly_budgets
               (year_month,total_amount_dec,currency,created_at,updated_at)
               VALUES (?,?,?,?,?)""",
            (year_month, src["total_amount_dec"] if src else None, operating, now, now),
        )
        db.exec_driver_sql("DELETE FROM app_monthly_budget_items WHERE year_month=?", (year_month,))
        for item in src_items:
            db.exec_driver_sql(
                """INSERT INTO app_monthly_budget_items
                   (id,year_month,name,account_patterns_json,amount_dec,display_order)
                   VALUES (?,?,?,?,?,?)""",
                (
                    str(uuid7()),
                    year_month,
                    item["name"],
                    item["account_patterns_json"],
                    item["amount_dec"],
                    item["display_order"],
                ),
            )
    return get_monthly_budget(projection, year_month)
