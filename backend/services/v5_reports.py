"""v5 deterministic analytics, daily net spending, trends, monthly review, three statements & account ledger."""

from calendar import monthrange
from collections import Counter, OrderedDict, defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from threading import Lock

from backend.domain.finance import Rates
from backend.persistence.database import decimal_text, quantize_decimal, quantize_text
from backend.persistence.projection import Projection
from backend.services.v5_summary import ProjectionDirty

_YM_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")

_CACHE_LOCK = Lock()
_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_CACHE_MAX = 256


def _cached(key: tuple, compute):
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
            return hit
    value = compute()
    with _CACHE_LOCK:
        _CACHE[key] = value
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return value


def _snapshot(db):
    db.exec_driver_sql("BEGIN")
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return int(meta["projection_version"]), meta["operating_currency"]


def _parse_ym(ym: str) -> tuple[int, int, date, date]:
    if not _YM_RE.fullmatch(ym):
        raise ValueError("Invalid year_month")
    y, m = int(ym[:4]), int(ym[5:7])
    return y, m, date(y, m, 1), date(y, m, monthrange(y, m)[1])


def _shift_ym(y: int, m: int, delta: int) -> tuple[int, int, str]:
    total = (y * 12 + (m - 1)) + delta
    ny, nm0 = divmod(total, 12)
    return ny, nm0 + 1, f"{ny:04d}-{nm0 + 1:02d}"


def _load_precisions(db) -> dict[str, int]:
    return {c: int(p) for c, p in db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()}


def _load_rates(db, operating: str) -> Rates:
    return Rates(
        operating,
        (
            (date.fromisoformat(d), b, q, Decimal(v))
            for d, b, q, v in db.exec_driver_sql(
                "SELECT price_date,base_currency,quote_currency,rate_dec FROM proj_prices ORDER BY price_date,id"
            )
        ),
    )


def daily_net_spending(projection: Projection, year_month: str) -> dict:
    y, m, first, last = _parse_ym(year_month)
    with projection.engine.connect() as db:
        ver, operating = _snapshot(db)
    cache_key = (id(projection.engine), "daily_net", year_month, ver)

    def _compute():
        with projection.engine.connect() as db, localcontext() as ctx:
            ctx.prec = 96
            _, op = _snapshot(db)
            precisions = _load_precisions(db)
            op_prec = precisions.get(op, 2)
            rates = _load_rates(db, op)
            rows = db.exec_driver_sql(
                """SELECT t.tx_date,p.root_type,p.currency,p.amount_dec,p.price_dec,p.total_price_dec,p.price_currency
                   FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                   WHERE t.tx_date BETWEEN ? AND ? AND p.root_type IN ('Expenses','Income')
                   ORDER BY t.tx_date,t.id,p.seq""",
                (first.isoformat(), last.isoformat()),
            ).all()

        by_day: dict[str, dict] = {}
        missing: list[dict] = []
        missing_seen: set[tuple[str, str]] = set()
        for day_num in range(1, monthrange(y, m)[1] + 1):
            d_str = f"{y:04d}-{m:02d}-{day_num:02d}"
            by_day[d_str] = {"income": Decimal(0), "expenses": Decimal(0), "incomplete": False}

        with localcontext() as ctx:
            ctx.prec = 96
            for d_str, root, code, raw_amt, unit_p, total_p, quote in rows:
                amt = Decimal(raw_amt)
                is_inc = root == "Income"
                signed_amt = amt.copy_negate() if is_inc else amt
                conv = rates.flow(
                    signed_amt,
                    code,
                    date.fromisoformat(d_str),
                    price=Decimal(unit_p) if unit_p else None,
                    total=Decimal(total_p) if total_p else None,
                    quote=quote,
                )
                bucket = by_day[d_str]
                if conv is None:
                    bucket["incomplete"] = True
                    mk = (d_str, code)
                    if mk not in missing_seen:
                        missing_seen.add(mk)
                        missing.append({"date": d_str, "currency": code, "amount": decimal_text(signed_amt)})
                elif is_inc:
                    bucket["income"] += conv
                else:
                    bucket["expenses"] += conv

        days_out = []
        for d_str in sorted(by_day):
            b = by_day[d_str]
            if b["incomplete"]:
                days_out.append({"date": d_str, "income": None, "expenses": None, "net": None})
            else:
                inc_q = quantize_decimal(b["income"], op_prec)
                exp_q = quantize_decimal(b["expenses"], op_prec)
                days_out.append(
                    {
                        "date": d_str,
                        "income": decimal_text(inc_q),
                        "expenses": decimal_text(exp_q),
                        "net": decimal_text(inc_q - exp_q),
                    }
                )
        return {
            "year_month": year_month,
            "operating_currency": operating,
            "days": days_out,
            "missing_exchange_rates": missing,
        }

    return _cached(cache_key, _compute)


def cashflow_trend(projection: Projection, *, end_month: str, months: int = 12) -> dict:
    if not 1 <= months <= 24:
        raise ValueError("Invalid months")
    end_y, end_m, _, end_last = _parse_ym(end_month)
    start_y, start_m, _ = _shift_ym(end_y, end_m, -(months - 1))
    start_first = date(start_y, start_m, 1)

    with projection.engine.connect() as db:
        ver, operating = _snapshot(db)
    cache_key = (id(projection.engine), "trend", end_month, months, ver)

    def _compute():
        with projection.engine.connect() as db, localcontext() as ctx:
            ctx.prec = 96
            _, op = _snapshot(db)
            precisions = _load_precisions(db)
            op_prec = precisions.get(op, 2)
            rates = _load_rates(db, op)
            flow_rows = db.exec_driver_sql(
                """SELECT t.tx_date,p.root_type,p.currency,p.amount_dec,p.price_dec,p.total_price_dec,p.price_currency
                   FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                   WHERE t.tx_date BETWEEN ? AND ? AND p.root_type IN ('Expenses','Income')
                   ORDER BY t.tx_date,t.id,p.seq""",
                (start_first.isoformat(), end_last.isoformat()),
            ).all()
            stock_rows = db.exec_driver_sql(
                """SELECT t.tx_date,p.currency,p.amount_dec
                   FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                   WHERE t.tx_date<=? AND p.root_type IN ('Assets','Liabilities')
                   ORDER BY t.tx_date,t.id,p.seq""",
                (end_last.isoformat(),),
            ).all()

        month_list = [_shift_ym(start_y, start_m, i) for i in range(months)]
        flow_map = {ym: {"income": Decimal(0), "expenses": Decimal(0), "inc_miss": False, "exp_miss": False} for _, _, ym in month_list}
        missing: list[dict] = []
        missing_seen: set[tuple[str, str]] = set()

        with localcontext() as ctx:
            ctx.prec = 96
            for d_str, root, code, raw_amt, unit_p, total_p, quote in flow_rows:
                ym = d_str[:7]
                if ym not in flow_map:
                    continue
                amt = Decimal(raw_amt)
                is_inc = root == "Income"
                signed = amt.copy_negate() if is_inc else amt
                conv = rates.flow(
                    signed,
                    code,
                    date.fromisoformat(d_str),
                    price=Decimal(unit_p) if unit_p else None,
                    total=Decimal(total_p) if total_p else None,
                    quote=quote,
                )
                if conv is None:
                    flow_map[ym]["inc_miss" if is_inc else "exp_miss"] = True
                    mk = (d_str, code)
                    if mk not in missing_seen:
                        missing_seen.add(mk)
                        missing.append({"date": d_str, "currency": code, "amount": decimal_text(signed)})
                elif is_inc:
                    flow_map[ym]["income"] += conv
                else:
                    flow_map[ym]["expenses"] += conv

            # Cumulative stock by currency up to each month end
            cum_by_curr: dict[str, Decimal] = defaultdict(Decimal)
            s_idx = 0
            series = []
            for y, m, ym in month_list:
                as_of = date(y, m, monthrange(y, m)[1])
                as_of_str = as_of.isoformat()
                while s_idx < len(stock_rows) and stock_rows[s_idx][0] <= as_of_str:
                    _, code, raw_amt = stock_rows[s_idx]
                    cum_by_curr[code] += Decimal(raw_amt)
                    s_idx += 1
                net_assets = Decimal(0)
                stock_miss = False
                for code, bal in cum_by_curr.items():
                    if not bal:
                        continue
                    v = rates.stock(bal, code, as_of)
                    if v is None:
                        stock_miss = True
                        mk = (as_of_str, code)
                        if mk not in missing_seen:
                            missing_seen.add(mk)
                            missing.append({"date": as_of_str, "currency": code, "amount": decimal_text(bal)})
                    else:
                        net_assets += v
                fm = flow_map[ym]
                inc_q = None if fm["inc_miss"] else quantize_decimal(fm["income"], op_prec)
                exp_q = None if fm["exp_miss"] else quantize_decimal(fm["expenses"], op_prec)
                inc_out = None if inc_q is None else decimal_text(inc_q)
                exp_out = None if exp_q is None else decimal_text(exp_q)
                sav_out = None if (inc_q is None or exp_q is None) else decimal_text(inc_q - exp_q)
                series.append(
                    {
                        "year_month": ym,
                        "income": inc_out,
                        "expenses": exp_out,
                        "savings": sav_out,
                        "net_assets": None if stock_miss else quantize_text(net_assets, op_prec),
                    }
                )
        return {
            "operating_currency": operating,
            "series": series,
            "missing_exchange_rates": missing,
        }

    return _cached(cache_key, _compute)


def monthly_review(projection: Projection, year_month: str) -> dict:
    """100% deterministic monthly review (zero AI/LLM): MoM rates, savings rate, top 5 categories & payees."""
    y, m, first, last = _parse_ym(year_month)
    py, pm, prev_ym = _shift_ym(y, m, -1)
    prev_first = date(py, pm, 1)
    prev_last = date(py, pm, monthrange(py, pm)[1])

    with projection.engine.connect() as db:
        ver, operating = _snapshot(db)
    cache_key = (id(projection.engine), "monthly_review", year_month, ver)

    def _compute():
        with projection.engine.connect() as db, localcontext() as ctx:
            ctx.prec = 96
            _, op = _snapshot(db)
            precisions = _load_precisions(db)
            op_prec = precisions.get(op, 2)
            rates = _load_rates(db, op)
            aliases = dict(db.exec_driver_sql("SELECT name,alias FROM proj_accounts").all())
            rows = db.exec_driver_sql(
                """SELECT t.id,t.tx_date,t.payee,p.account,p.root_type,p.currency,p.amount_dec,
                          p.price_dec,p.total_price_dec,p.price_currency
                   FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                   WHERE t.tx_date BETWEEN ? AND ? AND p.root_type IN ('Expenses','Income')
                   ORDER BY t.tx_date,t.id,p.seq""",
                (prev_first.isoformat(), last.isoformat()),
            ).all()

        cur_inc, cur_exp = Decimal(0), Decimal(0)
        prev_inc, prev_exp = Decimal(0), Decimal(0)
        cur_inc_miss = cur_exp_miss = prev_inc_miss = prev_exp_miss = False
        cat_totals: dict[str, Decimal] = defaultdict(Decimal)
        payee_counts: Counter[str] = Counter()
        payee_totals: dict[str, Decimal] = defaultdict(Decimal)
        payee_tx_seen: set[tuple[str, str]] = set()
        missing: list[dict] = []
        missing_seen: set[tuple[str, str]] = set()

        first_str = first.isoformat()
        with localcontext() as ctx:
            ctx.prec = 96
            for tid, d_str, payee, acct, root, code, raw_amt, unit_p, total_p, quote in rows:
                is_cur = d_str >= first_str
                is_inc = root == "Income"
                amt = Decimal(raw_amt)
                signed = amt.copy_negate() if is_inc else amt
                conv = rates.flow(
                    signed,
                    code,
                    date.fromisoformat(d_str),
                    price=Decimal(unit_p) if unit_p else None,
                    total=Decimal(total_p) if total_p else None,
                    quote=quote,
                )
                if conv is None:
                    if is_cur:
                        if is_inc:
                            cur_inc_miss = True
                        else:
                            cur_exp_miss = True
                    else:
                        if is_inc:
                            prev_inc_miss = True
                        else:
                            prev_exp_miss = True
                    mk = (d_str, code)
                    if mk not in missing_seen:
                        missing_seen.add(mk)
                        missing.append({"date": d_str, "currency": code, "amount": decimal_text(signed)})
                    continue
                if is_cur:
                    if is_inc:
                        cur_inc += conv
                    else:
                        cur_exp += conv
                        cat_totals[acct] += conv
                        if payee and payee.strip():
                            p_name = payee.strip()
                            payee_totals[p_name] += conv
                            if (tid, p_name) not in payee_tx_seen:
                                payee_tx_seen.add((tid, p_name))
                                payee_counts[p_name] += 1
                else:
                    if is_inc:
                        prev_inc += conv
                    else:
                        prev_exp += conv

            cur_inc_q = None if cur_inc_miss else quantize_decimal(cur_inc, op_prec)
            cur_exp_q = None if cur_exp_miss else quantize_decimal(cur_exp, op_prec)
            savings = None if (cur_inc_q is None or cur_exp_q is None) else cur_inc_q - cur_exp_q
            savings_rate = None
            if savings is not None and cur_inc > 0:
                savings_rate = decimal_text(((cur_inc - cur_exp) / cur_inc).quantize(_Q4, rounding=ROUND_HALF_UP))

            def mom(cur_v: Decimal, prev_v: Decimal, miss: bool) -> str | None:
                if miss or prev_v <= 0:
                    return None
                return decimal_text(((cur_v - prev_v) / prev_v).quantize(_Q4, rounding=ROUND_HALF_UP))

            top_cats = []
            for acct, val in sorted(cat_totals.items(), key=lambda x: (-x[1], x[0]))[:5]:
                if val <= 0:
                    continue
                share = (
                    decimal_text((val / cur_exp).quantize(_Q4, rounding=ROUND_HALF_UP))
                    if not cur_exp_miss and cur_exp > 0
                    else None
                )
                top_cats.append(
                    {
                        "account": acct,
                        "alias": aliases.get(acct) or acct.rpartition(":")[2],
                        "amount": quantize_text(val, op_prec),
                        "share": share,
                    }
                )

            top_payees = [
                {
                    "payee": p_name,
                    "count": cnt,
                    "amount": quantize_text(payee_totals[p_name], op_prec),
                }
                for p_name, cnt in sorted(payee_counts.items(), key=lambda x: (-x[1], -payee_totals[x[0]], x[0]))[:5]
            ]

        return {
            "year_month": year_month,
            "previous_month": prev_ym,
            "operating_currency": operating,
            "income": None if cur_inc_q is None else decimal_text(cur_inc_q),
            "expenses": None if cur_exp_q is None else decimal_text(cur_exp_q),
            "savings": None if savings is None else decimal_text(savings),
            "savings_rate": savings_rate,
            "expense_mom_rate": mom(cur_exp, prev_exp, cur_exp_miss or prev_exp_miss),
            "income_mom_rate": mom(cur_inc, prev_inc, cur_inc_miss or prev_inc_miss),
            "top_categories": top_cats,
            "top_payees": top_payees,
            "missing_exchange_rates": missing,
        }

    return _cached(cache_key, _compute)


def financial_statement(
    projection: Projection,
    *,
    kind: str,
    first: date,
    last: date,
    view: str = "converted",
) -> dict:
    """Three financial statements strictly from SQLite projection with unified flow/stock FX."""
    if kind not in ("balance_sheet", "income_statement", "trial_balance"):
        raise ValueError("Invalid statement kind")
    if view not in ("converted", "original"):
        raise ValueError("Invalid view")
    if first > last:
        raise ValueError("Invalid date range")

    with projection.engine.connect() as db:
        ver, operating = _snapshot(db)
    cache_key = (id(projection.engine), "statement", kind, first.isoformat(), last.isoformat(), view, ver)

    def _compute():
        with projection.engine.connect() as db, localcontext() as ctx:
            ctx.prec = 96
            _, op = _snapshot(db)
            precisions = _load_precisions(db)
            op_prec = precisions.get(op, 2)
            rates = _load_rates(db, op)
            aliases = dict(db.exec_driver_sql("SELECT name,alias FROM proj_accounts").all())

            if kind == "income_statement":
                rows = db.exec_driver_sql(
                    """SELECT t.tx_date,p.account,p.root_type,p.currency,p.amount_dec,
                              p.price_dec,p.total_price_dec,p.price_currency
                       FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                       WHERE t.tx_date BETWEEN ? AND ? AND p.root_type IN ('Income','Expenses')
                       ORDER BY t.tx_date,t.id,p.seq""",
                    (first.isoformat(), last.isoformat()),
                ).all()
            else:
                rows = db.exec_driver_sql(
                    """SELECT t.tx_date,p.account,p.root_type,p.currency,p.amount_dec,
                              p.price_dec,p.total_price_dec,p.price_currency
                       FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                       WHERE t.tx_date <= ?
                       ORDER BY t.tx_date,t.id,p.seq""",
                    (last.isoformat(),),
                ).all()

        orig_by_acct: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
        conv_by_acct: dict[str, Decimal] = defaultdict(Decimal)
        acct_root: dict[str, str] = {}
        acct_incomplete: set[str] = set()
        missing: list[dict] = []
        missing_seen: set[tuple[str, str]] = set()

        with localcontext() as ctx:
            ctx.prec = 96
            # First accumulate original currency balances and flow conversions
            for d_str, acct, root, code, raw_amt, unit_p, total_p, quote in rows:
                amt = Decimal(raw_amt)
                acct_root[acct] = root
                orig_by_acct[acct][code] += amt
                if view == "converted" and root in ("Income", "Expenses"):
                    conv = rates.flow(
                        amt,
                        code,
                        date.fromisoformat(d_str),
                        price=Decimal(unit_p) if unit_p else None,
                        total=Decimal(total_p) if total_p else None,
                        quote=quote,
                    )
                    if conv is None:
                        acct_incomplete.add(acct)
                        mk = (d_str, code)
                        if mk not in missing_seen:
                            missing_seen.add(mk)
                            missing.append({"date": d_str, "currency": code, "amount": decimal_text(amt)})
                    else:
                        conv_by_acct[acct] += conv

            # Convert stock accounts (Assets, Liabilities, Equity) at valuation date `last`
            if view == "converted":
                for acct, by_curr in orig_by_acct.items():
                    root = acct_root[acct]
                    if root in ("Assets", "Liabilities", "Equity"):
                        for code, bal in by_curr.items():
                            if not bal:
                                continue
                            conv = rates.stock(bal, code, last)
                            if conv is None:
                                acct_incomplete.add(acct)
                                mk = (last.isoformat(), code)
                                if mk not in missing_seen:
                                    missing_seen.add(mk)
                                    missing.append({"date": last.isoformat(), "currency": code, "amount": decimal_text(bal)})
                            else:
                                conv_by_acct[acct] += conv

            def make_row(acct: str, negate_display: bool = False) -> dict:
                by_curr = {
                    c: quantize_text(v.copy_negate() if negate_display else v, precisions.get(c, 2))
                    for c, v in sorted(orig_by_acct[acct].items())
                    if v
                }
                conv_val = None
                if view == "converted" and acct not in acct_incomplete:
                    raw = conv_by_acct[acct]
                    conv_val = quantize_text(raw.copy_negate() if negate_display else raw, op_prec)
                return {
                    "account": acct,
                    "alias": aliases.get(acct) or acct.rpartition(":")[2],
                    "root_type": acct_root[acct],
                    "converted": conv_val,
                    "balances": by_curr,
                }

            sections: list[dict] = []
            totals: dict[str, str | None] = {}
            fx_translation_diff: str | None = None

            if kind == "income_statement":
                for root_name, label, neg in [("Income", "收入", True), ("Expenses", "支出", False)]:
                    accts = sorted(a for a, r in acct_root.items() if r == root_name)
                    sec_rows = [make_row(a, neg) for a in accts if any(orig_by_acct[a].values())]
                    sec_miss = any(a in acct_incomplete for a in accts)
                    sec_sum = sum((conv_by_acct[a].copy_negate() if neg else conv_by_acct[a] for a in accts), Decimal(0))
                    sec_orig: dict[str, Decimal] = defaultdict(Decimal)
                    for a in accts:
                        for c, v in orig_by_acct[a].items():
                            sec_orig[c] += v.copy_negate() if neg else v
                    sections.append(
                        {
                            "key": root_name.lower(),
                            "label": label,
                            "rows": sec_rows,
                            "converted_total": None if (view != "converted" or sec_miss) else quantize_text(sec_sum, op_prec),
                            "original_totals": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(sec_orig.items()) if v},
                        }
                    )
                    totals[root_name.lower()] = sections[-1]["converted_total"]
                if view == "converted" and totals.get("income") is not None and totals.get("expenses") is not None:
                    totals["net_income"] = decimal_text(Decimal(totals["income"]) - Decimal(totals["expenses"]))
                else:
                    totals["net_income"] = None

            elif kind == "balance_sheet":
                for root_name, label, neg in [
                    ("Assets", "资产", False),
                    ("Liabilities", "负债", True),
                    ("Equity", "权益", True),
                ]:
                    accts = sorted(a for a, r in acct_root.items() if r == root_name)
                    sec_rows = [make_row(a, neg) for a in accts if any(orig_by_acct[a].values())]
                    sec_miss = any(a in acct_incomplete for a in accts)
                    sec_sum = sum((conv_by_acct[a].copy_negate() if neg else conv_by_acct[a] for a in accts), Decimal(0))
                    sec_orig: dict[str, Decimal] = defaultdict(Decimal)
                    for a in accts:
                        for c, v in orig_by_acct[a].items():
                            sec_orig[c] += v.copy_negate() if neg else v
                    sections.append(
                        {
                            "key": root_name.lower(),
                            "label": label,
                            "rows": sec_rows,
                            "converted_total": None if (view != "converted" or sec_miss) else quantize_text(sec_sum, op_prec),
                            "original_totals": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(sec_orig.items()) if v},
                        }
                    )
                    totals[root_name.lower()] = sections[-1]["converted_total"]
                if view == "converted" and totals.get("assets") is not None and totals.get("liabilities") is not None:
                    totals["net_assets"] = decimal_text(Decimal(totals["assets"]) - Decimal(totals["liabilities"]))
                else:
                    totals["net_assets"] = None

            else:  # trial_balance
                all_sum_q = Decimal(0)
                any_miss = False
                for root_name, label in [
                    ("Assets", "资产"),
                    ("Liabilities", "负债"),
                    ("Equity", "权益"),
                    ("Income", "收入"),
                    ("Expenses", "支出"),
                ]:
                    accts = sorted(a for a, r in acct_root.items() if r == root_name)
                    sec_rows = [make_row(a, False) for a in accts if any(orig_by_acct[a].values())]
                    sec_miss = any(a in acct_incomplete for a in accts)
                    if sec_miss:
                        any_miss = True
                    sec_sum_q = quantize_decimal(sum((conv_by_acct[a] for a in accts), Decimal(0)), op_prec)
                    all_sum_q += sec_sum_q
                    sec_orig: dict[str, Decimal] = defaultdict(Decimal)
                    for a in accts:
                        for c, v in orig_by_acct[a].items():
                            sec_orig[c] += v
                    sections.append(
                        {
                            "key": root_name.lower(),
                            "label": label,
                            "rows": sec_rows,
                            "converted_total": None if (view != "converted" or sec_miss) else decimal_text(sec_sum_q),
                            "original_totals": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(sec_orig.items()) if v},
                        }
                    )
                if view == "converted" and not any_miss:
                    # Explicit FX translation difference row when multi-currency timing rates cause non-zero sum
                    fx_translation_diff = decimal_text(all_sum_q.copy_negate())
                totals["balance_check"] = "0" if (view == "converted" and not any_miss) else None

        return {
            "kind": kind,
            "view": view,
            "first": first.isoformat(),
            "last": last.isoformat(),
            "operating_currency": operating,
            "sections": sections,
            "totals": totals,
            "fx_translation_diff": fx_translation_diff,
            "missing_exchange_rates": missing,
        }

    return _cached(cache_key, _compute)


def account_period_ledger(
    projection: Projection,
    account_name: str,
    *,
    first: date,
    last: date,
) -> dict:
    if first > last:
        raise ValueError("Invalid range")
    with projection.engine.connect() as db, localcontext() as ctx:
        ctx.prec = 96
        _, operating = _snapshot(db)
        precisions = _load_precisions(db)
        acc = db.exec_driver_sql(
            "SELECT name,alias,root_type FROM proj_accounts WHERE name=?", (account_name,)
        ).mappings().first()
        if not acc:
            raise LookupError(account_name)

        opening: dict[str, Decimal] = defaultdict(Decimal)
        for code, total in db.exec_driver_sql(
            """SELECT p.currency,_DecimalSum(p.amount_dec)
               FROM proj_postings p JOIN proj_transactions t ON t.id=p.transaction_id
               WHERE (p.account=? OR p.account LIKE ?) AND t.tx_date<?
               GROUP BY p.currency""",
            (account_name, f"{account_name}:%", first.isoformat()),
        ):
            opening[code] = Decimal(total)

        period_rows = db.exec_driver_sql(
            """SELECT t.id,t.tx_date,t.flag,t.payee,t.narration,p.account,p.amount_dec,p.currency
               FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
               WHERE (p.account=? OR p.account LIKE ?) AND t.tx_date BETWEEN ? AND ?
               ORDER BY t.tx_date ASC, t.id ASC, p.seq ASC""",
            (account_name, f"{account_name}:%", first.isoformat(), last.isoformat()),
        ).mappings().all()

    running = defaultdict(Decimal, opening)
    debits: dict[str, Decimal] = defaultdict(Decimal)
    credits: dict[str, Decimal] = defaultdict(Decimal)
    entries = []
    with localcontext() as ctx:
        ctx.prec = 96
        for r in period_rows:
            amt = Decimal(r["amount_dec"])
            curr = r["currency"]
            if amt > 0:
                debits[curr] += amt
            else:
                credits[curr] += amt.copy_negate()
            running[curr] += amt
            entries.append(
                {
                    "transaction_id": r["id"],
                    "tx_date": r["tx_date"],
                    "flag": r["flag"],
                    "payee": r["payee"],
                    "narration": r["narration"] or "",
                    "account": r["account"],
                    "amount": quantize_text(amt, precisions.get(curr, 2)),
                    "currency": curr,
                    "running_balance": quantize_text(running[curr], precisions.get(curr, 2)),
                }
            )

    return {
        "account": account_name,
        "alias": acc["alias"] or account_name.rpartition(":")[2],
        "root_type": acc["root_type"],
        "first": first.isoformat(),
        "last": last.isoformat(),
        "operating_currency": operating,
        "opening_balances": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(opening.items()) if v},
        "period_debits": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(debits.items()) if v},
        "period_credits": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(credits.items()) if v},
        "closing_balances": {c: quantize_text(v, precisions.get(c, 2)) for c, v in sorted(running.items()) if v},
        "entries": entries,
    }
