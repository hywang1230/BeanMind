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


def test_recurring_rule_update_for_active_and_ended_rules(tmp_path):
    client, root, proj = _setup(tmp_path)

    # Create a monthly rule that runs once on 2026-01-15 and ends on 2026-01-31
    created = client.post(
        "/api/v1/recurring/rules",
        json={
            "name": "宽带费",
            "mode": "auto",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 15,
            "start_date": "2026-01-01",
            "end_date": "2026-01-31",
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "100.00",
                "currency": "CNY",
                "narration": "旧宽带",
            },
        },
    )
    assert created.status_code == 200
    rule_id = created.json()["id"]
    assert created.json()["next_run_date"] == "2026-01-15"

    # Scan so it executes 2026-01-15 and becomes ended (next_run_date=None)
    scan = client.post("/api/v1/recurring/scan", json={"as_of": "2026-01-16"})
    assert scan.status_code == 200
    assert len(scan.json()["executed"]) == 1
    ended_rule = client.get("/api/v1/recurring/rules").json()["rules"][0]
    assert ended_rule["next_run_date"] is None

    # 1. Edit ended rule metadata/amount without changing end_date -> stays ended (next_run_date=None)
    upd1 = client.put(
        f"/api/v1/recurring/rules/{rule_id}",
        json={
            "name": "宽带费（已归档）",
            "mode": "confirm",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 15,
            "start_date": "2026-01-01",
            "end_date": "2026-01-31",
            "is_active": True,
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "120.00",
                "currency": "CNY",
                "narration": "更新备注",
            },
        },
    )
    assert upd1.status_code == 200
    assert upd1.json()["name"] == "宽带费（已归档）"
    assert upd1.json()["payload"]["amount"] == "120"
    assert upd1.json()["next_run_date"] is None

    # 2. Edit ended rule and extend end_date -> reactivates cleanly at next period (2026-02-15), not 2026-01-15
    upd2 = client.put(
        f"/api/v1/recurring/rules/{rule_id}",
        json={
            "name": "宽带费（续期）",
            "mode": "confirm",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 15,
            "start_date": "2026-01-01",
            "end_date": "2026-04-30",
            "is_active": True,
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "129.00",
                "currency": "CNY",
                "narration": "续期宽带",
            },
        },
    )
    assert upd2.status_code == 200
    assert upd2.json()["next_run_date"] == "2026-02-15"

    # 3. Edit active rule schedule (day_of_month 15 -> 20) -> recalculates next_run_date to 2026-02-20
    upd3 = client.put(
        f"/api/v1/recurring/rules/{rule_id}",
        json={
            "name": "宽带费（续期）",
            "mode": "confirm",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 20,
            "start_date": "2026-01-01",
            "end_date": "2026-04-30",
            "is_active": True,
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "129.00",
                "currency": "CNY",
                "narration": "续期宽带",
            },
        },
    )
    assert upd3.status_code == 200
    assert upd3.json()["next_run_date"] == "2026-02-20"

    # 4. Shorten end_date before next_run_date -> marks ended again (next_run_date=None)
    upd4 = client.put(
        f"/api/v1/recurring/rules/{rule_id}",
        json={
            "name": "宽带费（提前结束）",
            "mode": "confirm",
            "tx_kind": "expense",
            "frequency": "monthly",
            "day_of_month": 20,
            "start_date": "2026-01-01",
            "end_date": "2026-02-10",
            "is_active": False,
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "129.00",
                "currency": "CNY",
                "narration": "提前结束",
            },
        },
    )
    assert upd4.status_code == 200
    assert upd4.json()["next_run_date"] is None
    assert upd4.json()["is_active"] is False
    assert proj.check()["drift"] == 0
    load(root)


def test_recurring_multi_day_weekly_and_monthly_schedules(tmp_path):
    client, root, proj = _setup(tmp_path)

    # 1. Weekly Mon/Tue/Wed ([0, 1, 2]) starting on Tue 2026-01-06 with interval_val=2
    w = client.post(
        "/api/v1/recurring/rules",
        json={
            "name": "健身课",
            "mode": "auto",
            "tx_kind": "expense",
            "frequency": "weekly",
            "interval_val": 2,
            "days_of_week": [2, 0, 1, 1],
            "start_date": "2026-01-06",  # Tuesday
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Cash",
                "amount": "50",
                "currency": "CNY",
                "narration": "健身",
            },
        },
    )
    assert w.status_code == 200
    w_rule = w.json()
    assert w_rule["days_of_week"] == [0, 1, 2]
    assert w_rule["day_of_week"] == 0
    assert w_rule["next_run_date"] == "2026-01-06"

    # Scan on 2026-01-08 -> runs Tue 01-06 and Wed 01-07, then advances +2 weeks to Mon 2026-01-19
    scan_w1 = client.post("/api/v1/recurring/scan", json={"as_of": "2026-01-08"})
    assert scan_w1.status_code == 200
    assert [r["scheduled_date"] for r in scan_w1.json()["executed"]] == ["2026-01-06", "2026-01-07"]
    w_after = [r for r in client.get("/api/v1/recurring/rules").json()["rules"] if r["id"] == w_rule["id"]][0]
    assert w_after["next_run_date"] == "2026-01-19"

    # 2. Monthly multi-day [15, 30, 31] starting 2026-02-01 -> Feb clamps 30 & 31 into single 2026-02-28
    m = client.post(
        "/api/v1/recurring/rules",
        json={
            "name": "分期扣款",
            "mode": "auto",
            "tx_kind": "expense",
            "frequency": "monthly",
            "days_of_month": [31, 15, 30],
            "start_date": "2026-02-01",
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "80",
                "currency": "CNY",
                "narration": "分期",
            },
        },
    )
    assert m.status_code == 200
    m_rule = m.json()
    assert m_rule["days_of_month"] == [15, 30, 31]
    assert m_rule["next_run_date"] == "2026-02-15"

    # Scan on 2026-02-20 -> executes 02-15, next is 02-28
    scan_m1 = client.post("/api/v1/recurring/scan", json={"as_of": "2026-02-20"})
    assert scan_m1.status_code == 200
    assert [r["scheduled_date"] for r in scan_m1.json()["executed"] if r["rule_id"] == m_rule["id"]] == ["2026-02-15"]
    m_after1 = [r for r in client.get("/api/v1/recurring/rules").json()["rules"] if r["id"] == m_rule["id"]][0]
    assert m_after1["next_run_date"] == "2026-02-28"

    # Scan on 2026-03-02 -> executes 02-28 once (deduplicated!), next is 03-15
    scan_m2 = client.post("/api/v1/recurring/scan", json={"as_of": "2026-03-02"})
    assert scan_m2.status_code == 200
    assert [r["scheduled_date"] for r in scan_m2.json()["executed"] if r["rule_id"] == m_rule["id"]] == ["2026-02-28"]
    m_after2 = [r for r in client.get("/api/v1/recurring/rules").json()["rules"] if r["id"] == m_rule["id"]][0]
    assert m_after2["next_run_date"] == "2026-03-15"

    # Edit monthly rule days_of_month to [10, 25] -> recalculates next_run_date from last run (02-28) to 03-10
    upd_m = client.put(
        f"/api/v1/recurring/rules/{m_rule['id']}",
        json={
            "name": "分期扣款",
            "mode": "auto",
            "tx_kind": "expense",
            "frequency": "monthly",
            "days_of_month": [10, 25],
            "start_date": "2026-02-01",
            "is_active": True,
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Bank:Savings",
                "amount": "80",
                "currency": "CNY",
                "narration": "分期",
            },
        },
    )
    assert upd_m.status_code == 200
    assert upd_m.json()["days_of_month"] == [10, 25]
    assert upd_m.json()["next_run_date"] == "2026-03-10"
    assert proj.check()["drift"] == 0
    load(root)
