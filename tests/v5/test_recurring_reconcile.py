"""P2-02 backend tests: recurring cross-storage idempotency, downtime rules, and explicit-first reconciliation."""

from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.loader_adapter import load
from backend.persistence.database import open_database
from backend.persistence.projection import Projection


def _setup(tmp_path):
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
                "accounts": [
                    {"key": "bank", "alias": "工资卡", "balance": "5000.00"},
                    {"key": "cash", "alias": "现金", "balance": "300.00"},
                    {"key": "home", "alias": "房租"},
                    {"key": "food", "alias": "餐饮"},
                ],
            },
        ).status_code
        == 200
    )
    return client, root, proj


def test_recurring_idempotency_clamping_downtime_and_history_preservation(tmp_path):
    client, root, proj = _setup(tmp_path)

    # 1. Monthly day_of_month=31 starting 2026-02-01 -> clamps to 2026-02-28!
    r_clamp = client.post(
        "/api/v1/recurring/rules",
        json={
            "name": "月末房租",
            "mode": "auto",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 31,
            "start_date": "2026-02-01",
            "payload": {
                "category": "Expenses:Housing",
                "account": "Assets:Bank:Savings",
                "amount": "2000.00",
                "currency": "CNY",
                "narration": "二月房租",
            },
        },
    )
    assert r_clamp.status_code == 200
    rule_id = r_clamp.json()["id"]
    assert r_clamp.json()["next_run_date"] == "2026-02-28"

    # Scan within 7 days (2026-03-02) -> auto-executes on 2026-02-28 with cross-storage metadata
    scan1 = client.post("/api/v1/recurring/scan", json={"as_of": "2026-03-02"})
    assert scan1.status_code == 200
    assert len(scan1.json()["executed"]) == 1
    shard = (root / "transactions" / "2026" / "02.bean").read_text(encoding="utf-8")
    assert f'bm_recurring_rule: "{rule_id}"' in shard
    assert 'bm_scheduled_date: "2026-02-28"' in shard

    # Simulate crash where SQLite run row was lost & next_run_date not advanced:
    with proj.engine.begin() as db:
        db.exec_driver_sql("DELETE FROM app_recurring_runs WHERE rule_id=?", (rule_id,))
        db.exec_driver_sql("UPDATE app_recurring_rules SET next_run_date='2026-02-28' WHERE id=?", (rule_id,))

    # Re-scan detects Beancount metadata truth -> reconciles WITHOUT double-posting!
    scan2 = client.post("/api/v1/recurring/scan", json={"as_of": "2026-03-02"})
    assert scan2.status_code == 200
    assert len(scan2.json()["executed"]) == 0
    assert len(scan2.json()["reconciled_existing"]) == 1
    assert (root / "transactions" / "2026" / "02.bean").read_text(encoding="utf-8").count("bm_recurring_rule") == 1

    # 2. Downtime > 7 days: rule due 2026-03-31 scanned on 2026-04-20 -> pending_confirm (not silent auto!)
    scan3 = client.post("/api/v1/recurring/scan", json={"as_of": "2026-04-20"})
    assert scan3.status_code == 200
    pending = scan3.json()["pending_confirm"]
    assert len(pending) == 1
    assert pending[0]["scheduled_date"] == "2026-03-31"

    # Confirm pending run with actual amount override (2100.00)
    conf = client.post(
        f"/api/v1/recurring/runs/{pending[0]['id']}/confirm",
        headers={"X-Operation-Id": str(uuid4())},
        json={"day": "2026-04-01", "amount_override": "2100.00"},
    )
    assert conf.status_code == 200
    assert conf.json()["state"] == "COMPLETED"

    # 3. Delete rule -> runs history survives with rule_id=None and rule_name_snap preserved!
    assert client.delete(f"/api/v1/recurring/rules/{rule_id}").status_code == 200
    runs = client.get("/api/v1/recurring/runs").json()["runs"]
    assert len(runs) == 2
    assert all(r["rule_id"] is None and r["rule_name_snap"] == "月末房租" for r in runs)
    assert proj.check()["drift"] == 0
    load(root)


def test_reconcile_assert_explicit_adjustment_pad_and_history_guard(tmp_path):
    client, root, proj = _setup(tmp_path)

    # 1. Exact match (book=300) -> writes balance assertion cleanly
    prev = client.get(
        "/api/v1/accounts/Assets:Cash/reconcile-preview",
        params={"assert_date": "2026-12-10", "currency": "CNY", "actual_balance": "300"},
    )
    assert prev.status_code == 200
    assert prev.json()["book_balance"] == "300"
    assert prev.json()["diff"] == "0"

    r_ok = client.post(
        "/api/v1/accounts/Assets:Cash/reconcile",
        headers={"X-Operation-Id": str(uuid4())},
        json={"assert_date": "2026-12-10", "currency": "CNY", "actual_balance": "300", "strategy": "assert_only"},
    )
    assert r_ok.status_code == 200

    # 2. Difference exists with assert_only -> 422 BALANCE_DIFF_EXISTS
    r_diff = client.post(
        "/api/v1/accounts/Assets:Cash/reconcile",
        headers={"X-Operation-Id": str(uuid4())},
        json={"assert_date": "2026-12-15", "currency": "CNY", "actual_balance": "280", "strategy": "assert_only"},
    )
    assert r_diff.status_code == 422
    assert r_diff.json()["code"] == "BALANCE_DIFF_EXISTS"
    assert r_diff.json()["details"]["diff"] == "-20"

    # 3. Explicit fixed-amount adjustment + balance assertion (DEFAULT recommended on diff, no pad!)
    r_adj = client.post(
        "/api/v1/accounts/Assets:Cash/reconcile",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "assert_date": "2026-12-15",
            "currency": "CNY",
            "actual_balance": "280",
            "strategy": "explicit_adjustment",
            "adjustment_account": "Expenses:Food",
            "narration": "零钱盘点调整",
        },
    )
    assert r_adj.status_code == 200
    tx_id = r_adj.json()["result_id"]
    tx_detail = client.get(f"/api/v1/transactions/{tx_id}").json()
    assert tx_detail["tx_kind"] == "adjustment"
    assert tx_detail["tx_date"] == "2026-12-14"

    # Verify assertions file has NO pad directive
    assert_text = (root / "assertions" / "2026.bean").read_text(encoding="utf-8")
    assert " pad " not in assert_text
    assert "2026-12-15 balance Assets:Cash 280 CNY" in assert_text

    # Historical edit breaking balance assertion is rejected!
    bad_hist = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-12",
            "debit": "Expenses:Food",
            "credit": "Assets:Cash",
            "amount": "5",
            "currency": "CNY",
            "narration": "破坏断言的历史交易",
        },
    )
    assert bad_hist.status_code == 422

    # 4. Advanced pad requires confirm_pad=True
    r_pad_no = client.post(
        "/api/v1/accounts/Assets:Bank:Savings/reconcile",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "assert_date": "2026-12-20",
            "currency": "CNY",
            "actual_balance": "5100",
            "strategy": "pad_advanced",
            "adjustment_account": "Equity:Opening-Balances",
            "confirm_pad": False,
        },
    )
    assert r_pad_no.status_code == 422

    r_pad_ok = client.post(
        "/api/v1/accounts/Assets:Bank:Savings/reconcile",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "assert_date": "2026-12-20",
            "currency": "CNY",
            "actual_balance": "5100",
            "strategy": "pad_advanced",
            "adjustment_account": "Equity:Opening-Balances",
            "confirm_pad": True,
        },
    )
    assert r_pad_ok.status_code == 200
    assert proj.check()["drift"] == 0
    load(root)
