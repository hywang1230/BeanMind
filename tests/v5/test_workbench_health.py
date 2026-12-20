"""P3-02 backend tests: flag toggle, batch operations, anti-drift source slice, and always-on health."""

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
                    {"key": "food", "alias": "餐饮"},
                    {"key": "transport", "alias": "交通"},
                    {"key": "shopping", "alias": "购物"},
                ],
            },
        ).status_code
        == 200
    )
    return client, root, proj


def test_flag_toggle_batch_ops_and_source_anti_drift(tmp_path):
    client, root, proj = _setup(tmp_path)

    tx1 = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-01",
            "debit": "Expenses:Food",
            "credit": "Assets:Bank:Savings",
            "amount": "25.00",
            "currency": "CNY",
            "payee": "咖啡馆",
            "narration": "拿铁",
            "flag": "!",
        },
    ).json()["result_id"]
    tx2 = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-02",
            "debit": "Expenses:Food",
            "credit": "Assets:Bank:Savings",
            "amount": "40.00",
            "currency": "CNY",
            "payee": "便利店",
            "narration": "便当",
            "flag": "!",
        },
    ).json()["result_id"]

    # 1. Per-transaction flag toggle ! -> *
    assert (
        client.patch(
            f"/api/v1/transactions/{tx1}/flag",
            headers={"X-Operation-Id": str(uuid4())},
            json={"flag": "*"},
        ).status_code
        == 200
    )
    assert client.get(f"/api/v1/transactions/{tx1}").json()["flag"] == "*"

    # 2. Batch operations: add_tag + replace_category + set_flag across both
    assert (
        client.post(
            "/api/v1/transactions/batch",
            headers={"X-Operation-Id": str(uuid4())},
            json={"ids": [tx1, tx2], "action": "add_tag", "tag": "verified-dec"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/transactions/batch",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "ids": [tx1, tx2],
                "action": "replace_category",
                "to_account": "Expenses:Shopping",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/transactions/batch",
            headers={"X-Operation-Id": str(uuid4())},
            json={"ids": [tx1, tx2], "action": "set_flag", "flag": "*"},
        ).status_code
        == 200
    )

    d2 = client.get(f"/api/v1/transactions/{tx2}").json()
    assert d2["flag"] == "*"
    assert "verified-dec" in d2["tags"]
    assert any(p["account"] == "Expenses:Shopping" for p in d2["postings"])

    # 3. Anti-drift source slice works cleanly when synced
    src = client.get(f"/api/v1/transactions/{tx1}/source")
    assert src.status_code == 200
    assert "Expenses:Shopping" in src.json()["content"]
    assert "#verified-dec" in src.json()["content"]

    # External file drift immediately blocks source slice with 409 SOURCE_DRIFT_DETECTED!
    shard = root / "transactions" / "2026" / "12.bean"
    original_shard = shard.read_text(encoding="utf-8")
    shard.write_text("; external edit\n" + original_shard, encoding="utf-8")
    drifted = client.get(f"/api/v1/transactions/{tx1}/source")
    assert drifted.status_code == 409
    assert drifted.json()["code"] == "SOURCE_DRIFT_DETECTED"

    # 4. System health stays available even when projection is DIRTY!
    proj.dirty()
    health = client.get("/api/v1/system/health")
    assert health.status_code == 200
    h = health.json()
    assert h["ledger_valid"] is True
    assert h["projection_state"] == "DIRTY"
    assert h["drift"] >= 1
    assert len(h["recent_operations"]) >= 4

    # Restore via rebuild -> READY & zero drift
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200
    h2 = client.get("/api/v1/system/health").json()
    assert h2["projection_state"] == "READY"
    assert h2["drift"] == 0
    load(root)
