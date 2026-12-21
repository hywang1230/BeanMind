"""P2-01 backend tests: multi-account budgets, overlap guard, FX parity, currency ref protection, SAFE FX."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.loader_adapter import load
from backend.persistence.database import open_database
from backend.persistence.projection import Projection


class FakeSafeFxClient:
    def __init__(self, rows, *, lock_to_check=None):
        self.rows = rows
        self.lock_to_check = lock_to_check
        self.called = False

    def fetch_first_quote_day(self, start_date: date, *, max_lookback_days: int = 10):
        self.called = True
        if self.lock_to_check is not None:
            # Verify writer/projection lock is NOT held during external HTTP fetch!
            acquired = self.lock_to_check.acquire(blocking=False)
            assert acquired, "SAFE FX fetch must execute outside projection/writer lock"
            self.lock_to_check.release()
        return date(start_date.year, start_date.month, 2), self.rows


def _setup(tmp_path, *, fx_rows=None):
    root = tmp_path / "ledger"
    db = tmp_path / "v5.db"
    proj = Projection(root, open_database(db))
    fx = FakeSafeFxClient(fx_rows, lock_to_check=proj.lock) if fx_rows is not None else None
    client = TestClient(create_app(root, proj, fx_client=fx))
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
    return client, root, proj, fx


def test_budgets_overlap_fx_parity_and_copy_previous(tmp_path):
    client, root, proj, _ = _setup(tmp_path)

    # Create USD currency via v5 API
    assert (
        client.post(
            "/api/v1/currencies",
            headers={"X-Operation-Id": str(uuid4())},
            json={"code": "USD", "precision": 2, "display_name": "美元", "symbol": "$"},
        ).status_code
        == 200
    )

    # Overlap validation: parent + child pattern rejected with 422 OVERLAPPING_BUDGET_PATTERN
    overlap = client.put(
        "/api/v1/budgets/2026-11",
        json={
            "total_amount": "3000",
            "items": [
                {"name": "餐饮", "account_patterns": ["Expenses:Food"], "amount": "1200"},
                {"name": "咖啡", "account_patterns": ["Expenses:Food:Coffee"], "amount": "300"},
            ],
        },
    )
    assert overlap.status_code == 422
    assert overlap.json()["code"] == "OVERLAPPING_BUDGET_PATTERN"

    # Valid multi-account combination budget in 2026-11
    b11 = client.put(
        "/api/v1/budgets/2026-11",
        json={
            "total_amount": "3000",
            "items": [
                {
                    "name": "吃行组合",
                    "account_patterns": ["Expenses:Food", "Expenses:Transport"],
                    "amount": "1500",
                },
                {"name": "购物", "account_patterns": ["Expenses:Shopping"], "amount": "800"},
            ],
        },
    )
    assert b11.status_code == 200
    etag = b11.json()["updated_at"]

    # Optimistic lock conflict on stale If-Match
    stale = client.put(
        "/api/v1/budgets/2026-11",
        headers={"If-Match": '"stale-timestamp"'},
        json={"total_amount": "3500", "items": []},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "OPTIMISTIC_LOCK_CONFLICT"

    # Valid update with matching If-Match
    assert (
        client.put(
            "/api/v1/budgets/2026-11",
            headers={"If-Match": f'"{etag}"'},
            json={
                "total_amount": "3200",
                "items": [
                    {
                        "name": "吃行组合",
                        "account_patterns": ["Expenses:Food", "Expenses:Transport"],
                        "amount": "1500",
                    }
                ],
            },
        ).status_code
        == 200
    )

    # Copy 2026-11 -> 2026-12
    c1 = client.post("/api/v1/budgets/2026-12/copy-previous", json={"overwrite": False})
    assert c1.status_code == 200
    assert c1.json()["total_amount"] == "3200"
    assert len(c1.json()["items"]) == 1

    # Copying again without overwrite returns 409 BUDGET_ALREADY_EXISTS
    c2 = client.post("/api/v1/budgets/2026-12/copy-previous", json={"overwrite": False})
    assert c2.status_code == 409
    assert c2.json()["code"] == "BUDGET_ALREADY_EXISTS"
    assert client.post("/api/v1/budgets/2026-12/copy-previous", json={"overwrite": True}).status_code == 200

    # Record CNY expense (500) + USD expense (100) in 2026-12 without rate -> incomplete & missing_exchange_rates
    assert (
        client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": "2026-12-05",
                "debit": "Expenses:Food",
                "credit": "Assets:Bank:Savings",
                "amount": "500.00",
                "currency": "CNY",
                "narration": "餐饮",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": "2026-12-06",
                "debit": "Expenses:Transport",
                "credit": "Assets:Bank:Savings",
                "amount": "100.00",
                "currency": "USD",
                "narration": "境外打车",
            },
        ).status_code
        == 200
    )

    missing_b = client.get("/api/v1/budgets/2026-12").json()
    assert missing_b["status"] == "incomplete"
    assert missing_b["spent"] is None
    assert missing_b["missing_exchange_rates"][0]["currency"] == "USD"

    # Add exact rate 1 USD = 7.25 CNY on 2026-12-06 -> budget spent = 500 + 725 = 1225 == summary expenses!
    assert (
        client.post(
            "/api/v1/exchange-rates",
            headers={"X-Operation-Id": str(uuid4())},
            json={"price_date": "2026-12-06", "base_currency": "USD", "quote_currency": "CNY", "rate": "7.25"},
        ).status_code
        == 200
    )
    ready_b = client.get("/api/v1/budgets/2026-12").json()
    summ = client.get("/api/v1/reports/summary", params={"first": "2026-12-01", "last": "2026-12-31"}).json()
    assert ready_b["spent"] == "1225"
    assert summ["expenses"] == "1225"
    assert ready_b["items"][0]["spent"] == "1225"
    assert ready_b["items"][0]["status"] == "warning"  # 1225 / 1500 = 81.67%
    assert proj.check()["drift"] == 0
    load(root)


def test_currency_reference_protection_and_safe_fx_sync(tmp_path):
    safe_rows = [
        [Decimal("100"), "美元", Decimal("718.50"), "人民币"],
        [Decimal("100"), "日元", Decimal("4.75"), "人民币"],
    ]
    client, root, proj, fx = _setup(tmp_path, fx_rows=safe_rows)

    for code, prec, name, sym in [("USD", 2, "美元", "$"), ("JPY", 0, "日元", "¥")]:
        assert (
            client.post(
                "/api/v1/currencies",
                headers={"X-Operation-Id": str(uuid4())},
                json={"code": code, "precision": prec, "display_name": name, "symbol": sym},
            ).status_code
            == 200
        )

    # Operating currency CNY cannot be disabled or deleted
    assert client.patch("/api/v1/currencies/CNY", json={"is_enabled": False}).status_code == 422
    assert (
        client.delete("/api/v1/currencies/CNY", headers={"X-Operation-Id": str(uuid4())}).status_code
        == 422
    )

    # Unused currency JPY can be disabled and deleted cleanly
    assert client.patch("/api/v1/currencies/JPY", json={"display_name": "日本元", "is_enabled": False}).status_code == 200
    assert (
        client.delete("/api/v1/currencies/JPY", headers={"X-Operation-Id": str(uuid4())}).status_code
        == 200
    )

    # SAFE FX sync executes outside lock and writes USD -> CNY = 7.185 to prices/2026.bean
    sync = client.post(
        "/api/v1/exchange-rates/safe-sync",
        headers={"X-Operation-Id": str(uuid4())},
        json={"year_month": "2026-12"},
    )
    assert sync.status_code == 200
    assert fx.called is True
    assert sync.json()["updated_count"] == 1

    rates = client.get("/api/v1/exchange-rates").json()["rates"]
    assert len(rates) == 1
    assert rates[0]["base_currency"] == "USD"
    assert rates[0]["quote_currency"] == "CNY"
    assert rates[0]["rate"] == "7.185"

    # Now USD is referenced by price directive -> assert_not_in_use blocks disable & delete with 422 CURRENCY_IN_USE!
    dis = client.patch("/api/v1/currencies/USD", json={"is_enabled": False})
    assert dis.status_code == 422
    assert dis.json()["code"] == "CURRENCY_IN_USE"
    rem = client.delete("/api/v1/currencies/USD", headers={"X-Operation-Id": str(uuid4())})
    assert rem.status_code == 422
    assert rem.json()["code"] == "CURRENCY_IN_USE"

    # Delete price, then USD becomes unused and deletable
    assert (
        client.delete(
            f"/api/v1/exchange-rates/{rates[0]['id']}",
            headers={"X-Operation-Id": str(uuid4())},
        ).status_code
        == 200
    )
    assert (
        client.delete("/api/v1/currencies/USD", headers={"X-Operation-Id": str(uuid4())}).status_code
        == 200
    )
    assert proj.check()["drift"] == 0
    load(root)
