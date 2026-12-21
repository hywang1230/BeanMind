"""Build a single balanced, auditable opening transaction from selected templates."""

from datetime import date
from decimal import Decimal, localcontext
import json
from uuid import UUID

from backend.ledger.coordinator import LedgerTransactionCoordinator, WriteConflict
from backend.ledger.format import ACCOUNTS, month_path, skeleton, uuid7
from backend.ledger.loader_adapter import load
from backend.persistence.projection import fingerprints

TEMPLATES = {
    "bank": ("Assets:Bank:Savings", "储蓄卡", "bank"),
    "alipay": ("Assets:Wallet:Alipay", "支付宝", "wallet"),
    "wechat": ("Assets:Wallet:Wechat", "微信", "wallet"),
    "credit": ("Liabilities:CreditCard", "信用卡", "credit"),
    "cash": ("Assets:Cash", "现金", "cash"),
    "food": ("Expenses:Food", "餐饮", "expense"),
    "transport": ("Expenses:Transport", "交通", "expense"),
    "home": ("Expenses:Housing", "居家", "expense"),
    "shopping": ("Expenses:Shopping", "购物", "expense"),
    "salary": ("Income:Salary", "工资", "income"),
    "bonus": ("Income:Bonus", "奖金", "income"),
}


def templates():
    return [dict(key=k, alias=a, kind=t) for k, (_, a, t) in TEMPLATES.items()]


def bootstrap(
    writer: LedgerTransactionCoordinator, key: UUID, day: date, currency: str, selections
):
    precision = 0 if currency == "JPY" else 2
    files = skeleton(day, currency, precision)
    accounts = []
    postings = []
    seen = set()
    with localcontext() as ctx:
        ctx.prec = 64
        total = Decimal(0)
        for item in selections:
            name = item["key"]
            alias = item["alias"].strip()
            if (
                name not in TEMPLATES
                or name in seen
                or not alias
                or any(ord(c) < 32 for c in alias)
            ):
                raise ValueError("Invalid account")
            seen.add(name)
            path, _, kind = TEMPLATES[name]
            accounts.append(
                f'{day} open {path}\n  alias: {json.dumps(alias,ensure_ascii=False)}\n  kind: "{kind}"\n'
            )
            amount = Decimal(item["balance"])
            if amount < 0 or -amount.as_tuple().exponent > precision:
                raise ValueError("Invalid balance")
            if amount:
                if kind in ("expense", "income"):
                    raise ValueError("Categories have no opening balance")
                if kind == "credit":
                    amount = amount.copy_negate()
                postings.append(f"  {path} {amount:f} {currency}\n")
                total += amount
        if not seen.intersection({"bank", "alipay", "wechat", "cash", "credit"}):
            raise ValueError("A funding account is required")
        accounts.append(f"{day} open Equity:Opening-Balances\n")
        files[ACCOUNTS] = "\n".join(accounts)
        if postings:
            postings.append(f"  Equity:Opening-Balances {total.copy_negate():f} {currency}\n")
            files[month_path(day)] = (
                f'{day} * "期初余额"\n  bm_id: "{uuid7()}"\n  tx_kind: "opening"\n'
                + "".join(postings)
            )
    prior = writer.operation(key)
    if prior and prior["op_type"] == "bootstrap" and prior["state"] == "COMPLETED":
        return prior
    if writer.root.exists() and any(writer.root.iterdir()):
        expected = fingerprints(writer.root)
        snap = load(writer.root)
        if (
            snap.currency != currency
            or len(snap.entries) != 1
            or any(
                (writer.root / p).read_text().strip()
                for p in snap.paths
                if p not in ("main.beancount", "meta/commodities.bean")
            )
        ):
            raise WriteConflict("Cannot overwrite an existing ledger")
        return writer.replace(
            key,
            "bootstrap",
            {ACCOUNTS: files[ACCOUNTS], month_path(day): files[month_path(day)]},
            expected,
        )
    return writer.initialize(key, files)
