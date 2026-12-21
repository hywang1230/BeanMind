"""v5 balance reconciliation: assert_only, explicit_adjustment (default on diff), and pad_advanced."""

from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from backend.domain.finance import reconcile as plan_reconcile
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import is_valid_account, month_path, render_transaction, uuid7
from backend.persistence.database import decimal_text
from backend.persistence.projection import Projection, RebuildFailed, fingerprint
from backend.services.v5_summary import ProjectionDirty


class AccountNotFound(LookupError):
    pass


class BalanceDiffExists(ValueError):
    def __init__(self, details: dict):
        super().__init__("Balance differs from book value")
        self.details = details


def _check_ready(db):
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["operating_currency"]


def _assertion_shard(day: date) -> str:
    return f"assertions/{day.year:04d}.bean"


def reconcile_preview(
    projection: Projection,
    account_name: str,
    *,
    assert_date: date,
    currency: str,
    actual_balance: str | None = None,
) -> dict:
    currency = currency.strip().upper()
    with projection.engine.connect() as db:
        _check_ready(db)
        acc = db.exec_driver_sql(
            "SELECT name,alias,root_type,open_date,close_date FROM proj_accounts WHERE name=?",
            (account_name,),
        ).mappings().first()
        if not acc:
            raise AccountNotFound(account_name)
        if acc["root_type"] not in ("Assets", "Liabilities"):
            raise ValueError("Only Asset/Liability accounts can be reconciled")

        # Beancount balance directive evaluates at 00:00 of assert_date (transactions strictly before assert_date)
        raw_book = db.exec_driver_sql(
            """SELECT _DecimalSum(p.amount_dec)
               FROM proj_postings p JOIN proj_transactions t ON t.id=p.transaction_id
               WHERE p.account=? AND p.currency=? AND t.tx_date<?""",
            (account_name, currency, assert_date.isoformat()),
        ).scalar()
        book = Decimal(raw_book) if raw_book is not None else Decimal(0)

        last_assert = db.exec_driver_sql(
            """SELECT assert_date,amount_dec,currency,has_pad
               FROM proj_assertions
               WHERE account=? AND currency=?
               ORDER BY assert_date DESC, id DESC LIMIT 1""",
            (account_name, currency),
        ).mappings().first()

        since = last_assert["assert_date"] if last_assert else "0001-01-01"
        recent_count = int(
            db.exec_driver_sql(
                """SELECT COUNT(DISTINCT t.id)
                   FROM proj_transactions t JOIN proj_postings p ON t.id=p.transaction_id
                   WHERE p.account=? AND p.currency=? AND t.tx_date>=? AND t.tx_date<?""",
                (account_name, currency, since, assert_date.isoformat()),
            ).scalar()
            or 0
        )

    diff = None
    actual_text = None
    if actual_balance is not None and actual_balance.strip() != "":
        try:
            actual_dec = Decimal(actual_balance.strip())
        except InvalidOperation as exc:
            raise ValueError("Invalid actual_balance") from exc
        if not actual_dec.is_finite():
            raise ValueError("Invalid actual_balance")
        actual_text = decimal_text(actual_dec)
        diff = decimal_text(actual_dec - book)

    return {
        "account": account_name,
        "alias": acc["alias"] or account_name.rpartition(":")[2],
        "assert_date": assert_date.isoformat(),
        "currency": currency,
        "book_balance": decimal_text(book),
        "actual_balance": actual_text,
        "diff": diff,
        "last_assertion": dict(last_assert) if last_assert else None,
        "recent_tx_count": recent_count,
    }


def list_assertions(projection: Projection, account_name: str | None = None) -> list[dict]:
    with projection.engine.connect() as db:
        _check_ready(db)
        if account_name:
            rows = db.exec_driver_sql(
                """SELECT id,assert_date,account,amount_dec,currency,has_pad,source_file
                   FROM proj_assertions WHERE account=? ORDER BY assert_date DESC, id DESC""",
                (account_name,),
            ).mappings().all()
        else:
            rows = db.exec_driver_sql(
                """SELECT id,assert_date,account,amount_dec,currency,has_pad,source_file
                   FROM proj_assertions ORDER BY assert_date DESC, id DESC LIMIT 200"""
            ).mappings().all()
    return [
        {
            "id": int(r["id"]),
            "assert_date": r["assert_date"],
            "account": r["account"],
            "amount": r["amount_dec"],
            "currency": r["currency"],
            "has_pad": bool(r["has_pad"]),
            "source_file": r["source_file"],
        }
        for r in rows
    ]


def commit_reconciliation(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    account_name: str,
    *,
    assert_date: date,
    currency: str,
    actual_balance: str,
    strategy: str = "assert_only",
    adjustment_account: str | None = None,
    narration: str = "余额对账调整",
    confirm_pad: bool = False,
) -> dict:
    currency = currency.strip().upper()
    try:
        actual = Decimal(actual_balance.strip())
    except InvalidOperation as exc:
        raise ValueError("Invalid actual_balance") from exc
    if not actual.is_finite():
        raise ValueError("Invalid actual_balance")
    if any(ord(c) < 32 for c in narration):
        raise ValueError("Invalid narration")

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _check_ready(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "reconcile" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")

            acc = db.exec_driver_sql(
                "SELECT root_type,open_date,close_date FROM proj_accounts WHERE name=?",
                (account_name,),
            ).mappings().first()
            if not acc:
                raise AccountNotFound(account_name)
            if acc["root_type"] not in ("Assets", "Liabilities"):
                raise ValueError("Only Asset/Liability accounts can be reconciled")

            precisions = dict(
                db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()
            )
            if currency not in precisions or -actual.as_tuple().exponent > precisions[currency]:
                raise ValueError("Invalid currency or precision")

            raw_book = db.exec_driver_sql(
                """SELECT _DecimalSum(p.amount_dec)
                   FROM proj_postings p JOIN proj_transactions t ON t.id=p.transaction_id
                   WHERE p.account=? AND p.currency=? AND t.tx_date<?""",
                (account_name, currency, assert_date.isoformat()),
            ).scalar()
            book = Decimal(raw_book) if raw_book is not None else Decimal(0)

            action, action_day, diff = plan_reconcile(book, actual, assert_date, strategy)
            if action == "investigate":
                raise BalanceDiffExists(
                    {
                        "book_balance": decimal_text(book),
                        "actual_balance": decimal_text(actual),
                        "diff": decimal_text(diff),
                        "currency": currency,
                    }
                )

            if action in ("explicit_adjustment", "pad_advanced"):
                if not adjustment_account or not is_valid_account(adjustment_account):
                    raise ValueError("Adjustment account required")
                if adjustment_account == account_name:
                    raise ValueError("Adjustment account cannot equal reconciled account")
                adj_row = db.exec_driver_sql(
                    "SELECT root_type,open_date,close_date FROM proj_accounts WHERE name=?",
                    (adjustment_account,),
                ).mappings().first()
                if not adj_row:
                    raise ValueError("Adjustment account not found")
                if action == "pad_advanced" and not confirm_pad:
                    raise ValueError("pad_advanced requires confirm_pad=true")
                if action == "pad_advanced" and adj_row["root_type"] not in ("Equity", "Expenses", "Income"):
                    raise ValueError("Invalid pad counter account")

            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        assert_shard = _assertion_shard(assert_date)
        if assert_shard in expected:
            if fingerprint(writer.root, assert_shard) != expected[assert_shard]:
                raise WriteConflict("Assertion shard changed externally")
            old_assert = (writer.root / assert_shard).read_text(encoding="utf-8")
        else:
            old_assert = ""

        balance_line = f"{assert_date.isoformat()} balance {account_name} {actual:f} {currency}\n"
        changes: dict[str, str] = {}

        if action == "balance":
            changes[assert_shard] = old_assert + ("\n" if old_assert and not old_assert.endswith("\n") else "") + balance_line
            result_id = f"{assert_date.isoformat()}:{account_name}"
        elif action == "pad_advanced":
            pad_line = f"{action_day.isoformat()} pad {account_name} {adjustment_account}\n"
            changes[assert_shard] = (
                old_assert
                + ("\n" if old_assert and not old_assert.endswith("\n") else "")
                + pad_line
                + balance_line
            )
            result_id = f"{assert_date.isoformat()}:{account_name}:pad"
        else:
            # Explicit fixed-amount adjustment transaction + balance assertion in one atomic replace!
            tx_id = str(uuid7())
            tx_shard = month_path(action_day)
            if tx_shard in expected:
                if fingerprint(writer.root, tx_shard) != expected[tx_shard]:
                    raise WriteConflict("Transaction shard changed externally")
                old_tx = (writer.root / tx_shard).read_text(encoding="utf-8")
            else:
                old_tx = ""
            tx_text = render_transaction(
                action_day,
                tx_id,
                [
                    (account_name, diff, currency, None, None, None, None),
                    (adjustment_account, diff.copy_negate(), currency, None, None, None, None),
                ],
                narration.strip() or "余额对账调整",
                tx_kind="adjustment",
                precisions=precisions,
            )
            changes[tx_shard] = old_tx + ("\n" if old_tx and not old_tx.endswith("\n\n") else "") + tx_text
            changes[assert_shard] = old_assert + ("\n" if old_assert and not old_assert.endswith("\n") else "") + balance_line
            result_id = tx_id

        try:
            return writer.replace(operation_id, "reconcile", changes, expected, result_id)
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc
