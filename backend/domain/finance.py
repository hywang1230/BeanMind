"""Deterministic rules shared by v5 reports and financial commands."""

from bisect import bisect_right
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal


class Rates:
    def __init__(self, operating: str, prices):
        self.operating = operating
        by_currency = {}
        for day, base, quote, rate in prices:
            if rate <= 0:
                raise ValueError("Invalid exchange rate")
            if quote == operating:
                by_currency.setdefault(base, {})[day] = rate
            elif base == operating:
                by_currency.setdefault(quote, {})[day] = Decimal(1) / rate
        self.history = {code: sorted(items.items()) for code, items in by_currency.items()}

    def stock(self, amount: Decimal, currency: str, as_of: date):
        if not amount or currency == self.operating:
            return amount
        series = self.history.get(currency, [])
        i = bisect_right(series, as_of, key=lambda row: row[0])
        if not i:
            return None
        return amount * series[i - 1][1]

    def flow(
        self, amount: Decimal, currency: str, day: date, *, price=None, total=None, quote=None
    ):
        if currency != self.operating and quote and (price is not None or total is not None):
            if price is not None and total is not None:
                raise ValueError("Ambiguous price")
            amount = total.copy_sign(amount) if total is not None else amount * price
            currency = quote
        return self.stock(amount, currency, day)


@dataclass(frozen=True)
class Refund:
    expense: str
    received: str
    amount: Decimal
    link: str
    over_limit: bool

    @property
    def postings(self):
        return ((self.received, self.amount), (self.expense, self.amount.copy_negate()))


def refund(original_id, expense, received, original, already, amount):
    if not expense.startswith("Expenses:") or not received.startswith(("Assets:", "Liabilities:")):
        raise ValueError("Invalid refund accounts")
    if amount <= 0 or original <= 0 or already < 0:
        raise ValueError("Invalid refund amount")
    return Refund(expense, received, amount, "refund-" + original_id, already + amount > original)


def reconcile(book, actual, assert_date, strategy="assert_only"):
    diff = actual - book
    if not diff:
        return ("balance", assert_date, Decimal(0))
    if strategy == "assert_only":
        return ("investigate", assert_date, diff)
    if strategy not in ("explicit_adjustment", "pad_advanced"):
        raise ValueError("Invalid reconciliation strategy")
    return (strategy, assert_date - timedelta(days=1), diff)


def settlement(original, recovered, absorbed):
    remaining = original - recovered - absorbed
    if original <= 0 or min(recovered, absorbed, remaining) < 0:
        raise ValueError("Invalid settlement")
    status = "open" if remaining == original else "partial" if remaining else "settled"
    return remaining, status


def monthly_date(year, month, day):
    if not 1 <= day <= 31:
        raise ValueError("Invalid day of month")
    return date(year, month, min(day, monthrange(year, month)[1]))


def recurring_action(mode, today, scheduled, *, ledger_id=None, run_status=None):
    if ledger_id:
        return "already_posted"
    if run_status in ("executed", "skipped", "pending_confirm", "failed"):
        return "preserve_history"
    if today < scheduled:
        return "not_due"
    if mode == "auto" and (today - scheduled).days <= 7:
        return "execute"
    return "pending_confirm"
