"""Read one consistent projection snapshot; never substitute a rate of one."""

from datetime import date
from decimal import Decimal, localcontext

from backend.domain.finance import Rates
from backend.persistence.database import decimal_text, quantize_text
from backend.persistence.projection import Projection


class ProjectionDirty(RuntimeError):
    pass


def summary(projection: Projection, first: date, last: date):
    if first > last:
        raise ValueError("Invalid range")
    with projection.engine.connect() as db, localcontext() as ctx:
        ctx.prec = 96
        sql = db.exec_driver_sql
        sql("BEGIN")
        meta = dict(sql("SELECT key,value FROM proj_meta").all())
        if meta["state"] != "READY":
            raise ProjectionDirty()
        base = meta["operating_currency"]
        precisions = dict(sql("SELECT code,precision FROM proj_commodities").all())
        op_prec = int(precisions.get(base, 2))
        rates = Rates(
            base,
            (
                (date.fromisoformat(d), b, q, Decimal(v))
                for d, b, q, v in sql(
                    "SELECT price_date,base_currency,quote_currency,rate_dec FROM proj_prices ORDER BY price_date,id"
                )
            ),
        )
        totals = {"income": Decimal(0), "expenses": Decimal(0), "net_assets": Decimal(0)}
        missing = []
        incomplete = set()

        def add(kind, amount, code, day, value):
            if value is None:
                incomplete.add(kind)
                missing.append(
                    dict(kind=kind, date=day, currency=code, amount=decimal_text(amount))
                )
            else:
                totals[kind] += value

        for root, code, raw, day, unit, total, quote in sql(
            """
            SELECT p.root_type,p.currency,p.amount_dec,t.tx_date,p.price_dec,p.total_price_dec,p.price_currency
            FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
            WHERE t.tx_date BETWEEN ? AND ? AND p.root_type IN ('Expenses','Income')
            ORDER BY t.tx_date,t.id,p.seq""",
            (first.isoformat(), last.isoformat()),
        ):
            amount = Decimal(raw)
            kind = "expenses" if root == "Expenses" else "income"
            if kind == "income":
                amount = amount.copy_negate()
            day = date.fromisoformat(day)
            value = rates.flow(
                amount,
                code,
                day,
                price=Decimal(unit) if unit else None,
                total=Decimal(total) if total else None,
                quote=quote,
            )
            add(kind, amount, code, day, value)
        for code, raw in sql(
            """
            SELECT p.currency,_DecimalSum(p.amount_dec)
            FROM proj_postings p JOIN proj_transactions t ON t.id=p.transaction_id
            WHERE t.tx_date<=? AND p.root_type IN ('Assets','Liabilities') GROUP BY p.currency""",
            (last.isoformat(),),
        ):
            amount = Decimal(raw)
            add("net_assets", amount, code, last, rates.stock(amount, code, last))
        return {
            "operating_currency": base,
            "missing_exchange_rates": missing,
            **{k: None if k in incomplete else quantize_text(v, op_prec) for k, v in totals.items()},
        }
