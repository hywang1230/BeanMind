"""v5 dynamic reimbursement / AA tracking & partial/multi settlement (never edits historical advances)."""

from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from backend.domain.finance import settlement
from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.ledger.format import is_valid_account, slug, uuid7
from backend.persistence.database import decimal_text
from backend.persistence.projection import Projection
from backend.services.v5_summary import ProjectionDirty


class ReimbursementNotFound(LookupError):
    pass


def _check_ready(db):
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["operating_currency"]


def list_reimbursements(projection: Projection, *, status_filter: str | None = None) -> dict:
    with projection.engine.connect() as db:
        operating = _check_ready(db)
        aliases = dict(db.exec_driver_sql("SELECT name,alias FROM proj_accounts").all())
        rows = db.exec_driver_sql(
            """SELECT l.link,t.id,t.tx_date,t.payee,t.narration,t.tx_kind,p.account,p.root_type,p.amount_dec,p.currency
               FROM proj_links l
               JOIN proj_transactions t ON t.id=l.transaction_id
               JOIN proj_postings p ON p.transaction_id=t.id
               WHERE l.link LIKE 'reimb-%'
               ORDER BY t.tx_date ASC, t.id ASC, p.seq ASC"""
        ).mappings().all()

    by_link: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        lk = r["link"]
        tid = r["id"]
        tx = by_link[lk].setdefault(
            tid,
            {
                "id": tid,
                "tx_date": r["tx_date"],
                "payee": r["payee"],
                "narration": r["narration"] or "",
                "tx_kind": r["tx_kind"],
                "postings": [],
            },
        )
        tx["postings"].append(
            {
                "account": r["account"],
                "alias": aliases.get(r["account"]) or r["account"].rpartition(":")[2],
                "root_type": r["root_type"],
                "amount": Decimal(r["amount_dec"]),
                "currency": r["currency"],
            }
        )

    items = []
    for lk, tx_map in by_link.items():
        txs = list(tx_map.values())
        advance_tx = None
        receivable_account = None
        currency = operating
        original = Decimal(0)
        recovered = Decimal(0)
        absorbed = Decimal(0)
        settlements = []

        for tx in txs:
            if advance_tx is None:
                recv_legs = [p for p in tx["postings"] if p["account"].startswith("Assets:Receivables:") and p["amount"] > 0]
                if not recv_legs:
                    recv_legs = [p for p in tx["postings"] if p["root_type"] == "Assets" and p["amount"] > 0]
                if recv_legs:
                    advance_tx = tx
                    receivable_account = recv_legs[0]["account"]
                    currency = recv_legs[0]["currency"]
                    original = sum((p["amount"] for p in recv_legs if p["account"] == receivable_account and p["currency"] == currency), Decimal(0))
                continue

            neg_recv = [p for p in tx["postings"] if p["account"] == receivable_account and p["amount"] < 0]
            if neg_recv:
                reduced = sum((p["amount"].copy_negate() for p in neg_recv if p["currency"] == currency), Decimal(0))
                exp_abs = sum(
                    (p["amount"] for p in tx["postings"] if p["root_type"] == "Expenses" and p["amount"] > 0 and p["currency"] == currency),
                    Decimal(0),
                )
                rec_part = reduced - exp_abs if reduced >= exp_abs else Decimal(0)
                abs_part = min(reduced, exp_abs)
                recovered += rec_part
                absorbed += abs_part
                settlements.append(
                    {
                        "transaction_id": tx["id"],
                        "tx_date": tx["tx_date"],
                        "payee": tx["payee"],
                        "narration": tx["narration"],
                        "recovered_amount": decimal_text(rec_part),
                        "absorbed_amount": decimal_text(abs_part),
                        "currency": currency,
                    }
                )

        if advance_tx is None or original <= 0:
            continue
        try:
            remaining, st = settlement(original, recovered, absorbed)
        except ValueError:
            remaining = max(Decimal(0), original - recovered - absorbed)
            st = "settled" if remaining == 0 else "partial"

        if status_filter and st != status_filter:
            continue
        items.append(
            {
                "link": lk,
                "advance_tx_id": advance_tx["id"],
                "tx_date": advance_tx["tx_date"],
                "payee": advance_tx["payee"],
                "narration": advance_tx["narration"],
                "receivable_account": receivable_account,
                "receivable_alias": aliases.get(receivable_account or "") or (receivable_account or "").rpartition(":")[2],
                "currency": currency,
                "original_amount": decimal_text(original),
                "recovered_amount": decimal_text(recovered),
                "absorbed_amount": decimal_text(absorbed),
                "remaining_amount": decimal_text(remaining),
                "status": st,
                "settlements": settlements,
            }
        )

    items.sort(key=lambda i: (i["status"] == "settled", i["tx_date"]), reverse=False)
    # Sort open/partial first, newest date first within each group
    order = {"open": 0, "partial": 1, "settled": 2}
    items.sort(key=lambda i: i["tx_date"], reverse=True)
    items.sort(key=lambda i: order[i["status"]])

    open_totals: dict[str, Decimal] = defaultdict(Decimal)
    for item in items:
        if item["status"] != "settled":
            open_totals[item["currency"]] += Decimal(item["remaining_amount"])

    return {
        "operating_currency": operating,
        "open_totals": {c: decimal_text(v) for c, v in sorted(open_totals.items())},
        "items": items,
    }


def create_advance(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    day: date,
    receivable_account: str,
    funding_account: str,
    reimbursable_amount: str,
    currency: str,
    narration: str = "",
    payee: str | None = None,
    self_amount: str | None = None,
    self_category: str | None = None,
    tags: list[str] = (),
) -> dict:
    if not receivable_account.startswith("Assets:") or not is_valid_account(receivable_account):
        raise ValueError("Receivable account must be a valid Assets account")
    if not funding_account.startswith(("Assets:", "Liabilities:")) or not is_valid_account(funding_account):
        raise ValueError("Invalid funding account")
    if receivable_account == funding_account:
        raise ValueError("Receivable and funding account cannot be the same")
    try:
        reimb_dec = Decimal(reimbursable_amount)
        self_dec = Decimal(self_amount) if self_amount else Decimal(0)
    except InvalidOperation as exc:
        raise ValueError("Invalid amount") from exc
    if not reimb_dec.is_finite() or reimb_dec <= 0 or not self_dec.is_finite() or self_dec < 0:
        raise ValueError("Invalid advance amount")

    postings = [{"account": receivable_account, "amount": reimb_dec, "currency": currency}]
    total = reimb_dec
    if self_dec > 0:
        if not self_category or not self_category.startswith("Expenses:") or not is_valid_account(self_category):
            raise ValueError("AA self expense category required")
        postings.append({"account": self_category, "amount": self_dec, "currency": currency})
        total += self_dec
    postings.append({"account": funding_account, "amount": total.copy_negate(), "currency": currency})

    link = slug(f"reimb-{day.strftime('%Y%m')}-{str(uuid7())[-8:]}")
    return writer.append_transaction(
        operation_id,
        day,
        postings,
        narration.strip() or "垫付待报销",
        payee=payee,
        tags=tags,
        links=[link],
        tx_kind="reimburse_out",
        op_type="reimb_advance",
    )


def settle_reimbursement(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    link: str,
    day: date,
    received_account: str | None = None,
    recovered_amount: str | None = None,
    expense_account: str | None = None,
    absorbed_amount: str | None = None,
    narration: str = "",
    payee: str | None = None,
) -> dict:
    link = slug(link)
    if not link.startswith("reimb-"):
        raise ValueError("Invalid reimbursement link")
    try:
        rec_dec = Decimal(recovered_amount) if recovered_amount else Decimal(0)
        abs_dec = Decimal(absorbed_amount) if absorbed_amount else Decimal(0)
    except InvalidOperation as exc:
        raise ValueError("Invalid settlement amount") from exc
    if not rec_dec.is_finite() or not abs_dec.is_finite() or rec_dec < 0 or abs_dec < 0 or (rec_dec + abs_dec) <= 0:
        raise ValueError("Settlement requires positive recovered or absorbed amount")

    all_reimbs = list_reimbursements(writer.projection)["items"]
    item = next((i for i in all_reimbs if i["link"] == link), None)
    if not item:
        raise ReimbursementNotFound(link)

    orig = Decimal(item["original_amount"])
    already_rec = Decimal(item["recovered_amount"])
    already_abs = Decimal(item["absorbed_amount"])
    # Validate remaining >= 0 via domain rule
    settlement(orig, already_rec + rec_dec, already_abs + abs_dec)

    curr = item["currency"]
    recv_acct = item["receivable_account"]
    postings = []
    if rec_dec > 0:
        if not received_account or not received_account.startswith(("Assets:", "Liabilities:")) or not is_valid_account(received_account):
            raise ValueError("Valid received account required")
        postings.append({"account": received_account, "amount": rec_dec, "currency": curr})
    if abs_dec > 0:
        if not expense_account or not expense_account.startswith("Expenses:") or not is_valid_account(expense_account):
            raise ValueError("Valid personal expense account required")
        postings.append({"account": expense_account, "amount": abs_dec, "currency": curr})
    postings.append({"account": recv_acct, "amount": (rec_dec + abs_dec).copy_negate(), "currency": curr})

    default_narr = "报销核销" if rec_dec > 0 and abs_dec == 0 else ("转个人承担" if rec_dec == 0 else "报销回款并核销余额")
    return writer.append_transaction(
        operation_id,
        day,
        postings,
        narration.strip() or default_narr,
        payee=payee,
        links=[link],
        tx_kind="reimburse_in",
        op_type="reimb_settle",
    )
