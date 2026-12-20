"""Regression tests for Beancount 3.x Unicode (Chinese) account segments across all v5 write paths."""

from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.format import is_valid_account
from backend.persistence.database import open_database
from backend.persistence.projection import Projection
from .test_format import bean_check


def test_is_valid_account_matches_beancount_parser():
    # Valid Unicode accounts (including Chinese leaf segments that beancount.core.account.is_valid wrongly rejects)
    assert is_valid_account("Expenses:CY-餐饮") is True
    assert is_valid_account("Expenses:CY-餐饮:外卖") is True
    assert is_valid_account("Assets:ZJ-资金:活期存款") is True
    assert is_valid_account("Assets:ZJ-资金:现金") is True
    assert is_valid_account("Assets:ZJ-资金:应收") is True
    assert is_valid_account("Income:SR-收入:工资") is True
    assert is_valid_account("Liabilities:XYK-信用卡:招行") is True
    assert is_valid_account("Equity:Opening-Balances") is True

    # Invalid accounts rejected by Beancount 3.x parser or structural guard
    assert is_valid_account("Assets:银行") is False
    assert is_valid_account("Invalid:Account") is False
    assert is_valid_account("Assets:bad_underscore") is False
    assert is_valid_account("Assets:Bad Space") is False
    assert is_valid_account("Assets:ZJ-资金:活期存款\n2026-01-01 close Assets:Cash") is False
    assert is_valid_account("") is False


def test_all_eight_write_flows_with_chinese_segment_accounts(tmp_path):
    root = tmp_path / "ledger"
    db = tmp_path / "v5.db"
    proj = Projection(root, open_database(db))
    client = TestClient(create_app(root, proj))

    assert (
        client.post(
            "/api/v1/system/bootstrap",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": "2020-01-01",
                "currency": "CNY",
                "accounts": [{"key": "cash", "alias": "默认现金", "balance": "0"}],
            },
        ).status_code
        == 200
    )

    acc_file = root / "meta" / "accounts.bean"
    acc_file.write_text(
        acc_file.read_text(encoding="utf-8")
        + "\n"
        + "\n".join(
            [
                '2020-01-01 open Assets:ZJ-资金:活期存款 CNY\n  alias: "活期存款"\n  kind: "bank"',
                '2020-01-01 open Assets:ZJ-资金:现金 CNY\n  alias: "现金"\n  kind: "cash"',
                '2020-01-01 open Assets:ZJ-资金:应收 CNY\n  alias: "公司报销"\n  kind: "receivable"',
                '2020-01-01 open Expenses:CY-餐饮 CNY\n  alias: "餐饮"\n  kind: "expense"',
                '2020-01-01 open Expenses:JT-交通:地铁 CNY\n  alias: "地铁"\n  kind: "expense"',
                '2020-01-01 open Income:SR-收入:工资 CNY\n  alias: "工资"\n  kind: "income"',
                '2020-01-01 open Equity:Adjustments CNY\n  alias: "余额调整"\n  kind: "equity"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200

    # 1. Income
    r_inc = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-01",
            "tx_kind": "income",
            "debit": "Assets:ZJ-资金:活期存款",
            "credit": "Income:SR-收入:工资",
            "amount": "10000.00",
            "currency": "CNY",
            "narration": "月度工资",
        },
    )
    assert r_inc.status_code == 200

    # 2. Normal expense
    r_exp = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-02",
            "tx_kind": "expense",
            "debit": "Expenses:CY-餐饮",
            "credit": "Assets:ZJ-资金:活期存款",
            "amount": "120.00",
            "currency": "CNY",
            "narration": "工作餐",
        },
    )
    assert r_exp.status_code == 200
    exp_id = r_exp.json()["result_id"]

    # 3. Transfer
    r_tr = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-03",
            "tx_kind": "transfer",
            "debit": "Assets:ZJ-资金:现金",
            "credit": "Assets:ZJ-资金:活期存款",
            "amount": "500.00",
            "currency": "CNY",
            "narration": "取现",
        },
    )
    assert r_tr.status_code == 200

    # 4. Multi-leg split
    r_split = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-04",
            "tx_kind": "split",
            "narration": "出行拆分",
            "postings": [
                {"account": "Expenses:CY-餐饮", "amount": "60.00", "currency": "CNY"},
                {"account": "Expenses:JT-交通:地铁", "amount": "15.00", "currency": "CNY"},
                {"account": "Assets:ZJ-资金:现金", "amount": "-75.00", "currency": "CNY"},
            ],
        },
    )
    assert r_split.status_code == 200

    # 5. Partial refund
    r_ref = client.post(
        f"/api/v1/transactions/{exp_id}/refund",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-05",
            "amount": "20.00",
            "received_account": "Assets:ZJ-资金:活期存款",
            "narration": "餐费部分退款",
        },
    )
    assert r_ref.status_code == 200

    # 6. Recurring rule creation & execution
    r_rule = client.post(
        "/api/v1/recurring/rules",
        json={
            "name": "每月通勤",
            "mode": "auto",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 6,
            "start_date": "2026-12-06",
            "payload": {
                "account": "Assets:ZJ-资金:现金",
                "category": "Expenses:JT-交通:地铁",
                "amount": "100.00",
                "currency": "CNY",
                "narration": "通勤充值",
            },
        },
    )
    assert r_rule.status_code == 200
    r_scan = client.post("/api/v1/recurring/scan", json={"as_of": "2026-12-06"})
    assert r_scan.status_code == 200
    assert len(r_scan.json()["executed"]) == 1

    # 7. Reimbursement advance & partial/full settlement
    r_adv = client.post(
        "/api/v1/reimbursements/advance",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-07",
            "receivable_account": "Assets:ZJ-资金:应收",
            "funding_account": "Assets:ZJ-资金:活期存款",
            "reimbursable_amount": "300.00",
            "currency": "CNY",
            "self_amount": "50.00",
            "self_category": "Expenses:CY-餐饮",
            "narration": "团建垫付",
        },
    )
    assert r_adv.status_code == 200
    reimbs = client.get("/api/v1/reimbursements").json()["items"]
    assert len(reimbs) == 1
    r_set = client.post(
        "/api/v1/reimbursements/settle",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "link": reimbs[0]["link"],
            "day": "2026-12-08",
            "received_account": "Assets:ZJ-资金:活期存款",
            "recovered_amount": "250.00",
            "expense_account": "Expenses:CY-餐饮",
            "absorbed_amount": "50.00",
            "narration": "报销到账并结清",
        },
    )
    assert r_set.status_code == 200
    assert client.get("/api/v1/reimbursements").json()["items"][0]["status"] == "settled"

    # 8. Balance reconciliation explicit adjustment on Chinese-leaf account
    r_rec = client.post(
        "/api/v1/accounts/Assets:ZJ-资金:现金/reconcile",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "assert_date": "2026-12-10",
            "currency": "CNY",
            "actual_balance": "330.00",
            "strategy": "explicit_adjustment",
            "adjustment_account": "Equity:Adjustments",
            "narration": "现金盘点调整",
        },
    )
    assert r_rec.status_code == 200

    # Bonus: Budget pattern & Batch replace_category on Chinese accounts
    r_bud = client.put(
        "/api/v1/budgets/2026-12",
        json={
            "total_amount": "2000.00",
            "items": [
                {"name": "餐交组合", "account_patterns": ["Expenses:CY-餐饮", "Expenses:JT-交通:地铁"], "amount": "1000.00"}
            ],
        },
    )
    assert r_bud.status_code == 200

    r_batch = client.post(
        "/api/v1/transactions/batch",
        headers={"X-Operation-Id": str(uuid4())},
        json={"ids": [exp_id], "action": "replace_category", "to_account": "Expenses:JT-交通:地铁"},
    )
    assert r_batch.status_code == 200

    chk = client.get("/api/v1/system/projection/check").json()
    assert chk["state"] == "READY" and chk["drift"] == 0
    bean_check(root)
