from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from backend.api.v5 import create_app
from backend.persistence.database import open_database
from backend.persistence.projection import Projection
from backend.ledger.format import skeleton
from .test_format import bean_check, write_fixture, DAY


@pytest.fixture
def setup(tmp_path):
    engine = open_database(tmp_path / "test.db")
    root = tmp_path / "ledger"
    with TestClient(create_app(root, Projection(root, engine))) as client:
        yield client, root
    engine.dispose()


def post(client, accounts, key=None, currency="USD"):
    return client.post(
        "/api/v1/system/bootstrap",
        headers={"X-Operation-Id": str(key or uuid4())},
        json={"day": "2026-12-01", "currency": currency, "accounts": accounts},
    )


def test_opening_balances_and_cannot_overwrite(setup):
    client, root = setup
    key = uuid4()
    items = [
        dict(key="bank", alias="工资卡", balance="1000.25"),
        dict(key="credit", alias="信用卡", balance="100.03"),
        dict(key="food", alias="餐饮"),
    ]
    first = post(client, items, key)
    assert first.status_code == 200 and first.json()["state"] == "COMPLETED"
    assert post(client, items, key).json() == first.json()
    assert post(client, items).status_code == 409
    assert client.get("/api/v1/system/bootstrap-status").json()["transaction_count"] == 1
    result = client.get("/api/v1/reports/summary?first=2026-12-01&last=2026-12-31").json()
    assert result["net_assets"] == "900.22" and result["income"] == result["expenses"] == "0"
    assert "工资卡" in (root / "meta/accounts.bean").read_text()
    bean_check(root)


@pytest.mark.parametrize(
    "items",
    [
        [dict(key="food", alias="餐饮")],
        [dict(key="bank", alias="现金", balance="1.2")],
        [dict(key="cash", alias="现金")] * 2,
        [dict(key="cash", alias="现金\n2026-01-01 close Assets:Cash")],
    ],
)
def test_fail_before_bootstrap(setup, items):
    client, root = setup
    assert post(client, items, currency="JPY").status_code == 422
    assert not root.exists()


def test_existing_empty_skeleton_can_skip_balance(setup):
    client, root = setup
    write_fixture(root, skeleton(DAY, "USD", 2))
    assert post(client, [dict(key="bank", alias="储蓄卡")]).status_code == 200
    assert client.get("/api/v1/system/bootstrap-status").json()["transaction_count"] == 0
    bean_check(root)


def test_bootstrap_status_fast_path_and_tamper_fallback(setup, monkeypatch):
    import backend.api.v5 as api_v5

    client, root = setup
    assert post(client, [dict(key="bank", alias="工资卡", balance="100.00")]).status_code == 200

    # READY projection + matching disk stat -> served without full Beancount load()
    with monkeypatch.context() as patch:
        patch.setattr(api_v5, "load", lambda *_a, **_kw: pytest.fail("should use projection fast path"))
        resp = client.get("/api/v1/system/bootstrap-status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["state"] == "active"
        assert body["operating_currency"] == "USD"
        assert body["account_count"] >= 2
        assert body["transaction_count"] == 1

    # Tampering with ledger on disk triggers fallback to full load() and fail-closed 409
    (root / "meta/accounts.bean").write_text("bad syntax !!!\n", encoding="utf-8")
    bad = client.get("/api/v1/system/bootstrap-status")
    assert bad.status_code == 409 and bad.json() == {"code": "LEDGER_INVALID"}
