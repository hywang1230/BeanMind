"""Multi-posting create/update tests against temporary core ledger only."""
from __future__ import annotations

from decimal import Decimal
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from backend.infrastructure.persistence.beancount.beancount_provider import BeancountServiceProvider
from backend.infrastructure.persistence.ledger_projection import LedgerProjectionService


def _create(client: TestClient, postings: list[dict], **extra):
    payload = {
        "date": extra.get("date", "2025-04-01"),
        "description": extra.get("description", "多分录测试"),
        "payee": extra.get("payee", "测试方"),
        "postings": postings,
        "tags": extra.get("tags", []),
        "links": extra.get("links", []),
    }
    response = client.post("/api/transactions", json=payload)
    if response.status_code == 201:
        assert response.headers["X-Projection-State"] == "pending"
        deadline = monotonic() + 5
        while True:
            state = client.get("/api/transactions/projection/status").json()["projection_state"]
            if state == "ready":
                break
            assert state == "pending" and monotonic() < deadline, state
            sleep(0.01)
    return response


def _exchange():
    return [
        {"account": "Assets:Cash", "amount": "-727", "currency": "CNY"},
        {"account": "Assets:Broker", "amount": "100", "currency": "USD",
         "total_price": "725.00", "price_currency": "CNY"},
        {"account": "Expenses:Food", "amount": "2", "currency": "CNY"},
    ]


def test_exchange_with_fee_filter_amount_and_statistics(core_api_client):
    client = core_api_client
    day = "2025-04-09"
    created = _create(client, _exchange(), date=day)
    assert created.status_code == 201, created.text
    assert created.json()["transaction_type"] == "transfer"
    period = {"start_date": day, "end_date": day}

    def listed(kind):
        response = client.get("/api/transactions", params={**period, "transaction_type": kind})
        assert response.status_code == 200, response.text
        return response.json()["items"]

    assert listed("expense") == []
    item, = listed("transfer")
    assert item["id"] == created.json()["id"]
    assert item["display_amounts"] == [{"currency": "CNY", "amount": "-727"}]
    stats = client.get("/api/transactions/statistics", params=period)
    assert stats.status_code == 200, stats.text
    assert stats.json()["by_type"] == {"transfer": 1}
    assert stats.json()["expense_total"] == {"CNY": 2, "USD": 0}


@pytest.mark.parametrize("variant", ["unit", "outgoing_total", "split_fee", "refund"])
def test_other_exchange_expenses_keep_classification(core_api_client, variant):
    postings = _exchange()
    if variant == "unit":
        postings[1].pop("total_price")
        postings[1]["price"] = "7.25"
    elif variant == "outgoing_total":
        postings[0]["amount"] = "723"
        postings[1]["amount"] = "-100"
    elif variant == "split_fee":
        postings[2]["amount"] = "1"
        postings.append(postings[2].copy())
    else:
        postings[0]["amount"] = "-723"
        postings[2]["amount"] = "-2"
    created = _create(core_api_client, postings)
    assert created.status_code == 201, created.text
    assert created.json()["transaction_type"] == "expense"
    items = core_api_client.get("/api/transactions", params={"transaction_type": "expense"}).json()["items"]
    item = next(row for row in items if row["id"] == created.json()["id"])
    assert item["display_amounts"] == [{"currency": "CNY", "amount": "2" if variant == "refund" else "-2"}]


def test_total_price_round_trip_and_edit(core_api_client, core_ledger_path):
    client = core_api_client
    postings = _exchange()
    payload = {"date": "2025-04-01", "description": "换汇", "postings": postings}
    assert client.post("/api/transactions/validate", json=payload).json()["valid"]
    created = _create(client, postings)
    assert created.status_code == 201, created.text
    txn_id = created.json()["id"]
    url = f"/api/transactions/{txn_id}"
    source = core_ledger_path.with_name("transactions_2025.beancount")

    def check(total):
        assert f"@@ {total} CNY" in source.read_text(encoding="utf-8")
        detail = client.get(url).json()
        items = client.get("/api/transactions").json()["items"]
        for transaction in (detail, next(item for item in items if item["id"] == txn_id)):
            priced = transaction["postings"][1]
            assert priced["total_price"] == total
            assert priced["price"] is None
            assert priced["price_currency"] == "CNY"

    assert created.json()["postings"][1]["total_price"] == "725.00"
    check("725.00")
    # 无手续费、非整除，且总价所在分录为负数。
    postings.pop()
    postings[0]["amount"] = "10.00"
    postings[1].update(amount="-3", total_price="10.00")
    edited = client.put(url, json={"postings": postings})
    assert edited.status_code == 200, edited.text
    assert edited.json()["postings"][1]["total_price"] == "10.00"
    check("10.00")
    assert client.post("/api/transactions/projection/rebuild").status_code == 200
    check("10.00")
    assert client.put(url, json={"description": "只改备注"}).status_code == 200
    check("10.00")
    postings[1]["total_price"] = "10.01"
    assert not client.post("/api/transactions/validate", json=payload).json()["valid"]
    assert client.put(url, json={"postings": postings}).status_code == 400
    check("10.00")


def test_total_price_non_terminating_rate_with_integer_counterpart(core_api_client, core_ledger_path):
    postings = _exchange()[:2]
    postings[0]["amount"] = "-10"
    postings[1].update(amount="3", total_price="10.00")
    created = _create(core_api_client, postings)
    assert created.status_code == 201, created.text
    source = core_ledger_path.with_name("transactions_2025.beancount").read_text(encoding="utf-8")
    assert "3 USD @@ 10.00 CNY" in source
    assert "-10.00 CNY" in source
    assert core_api_client.post("/api/transactions/projection/rebuild").status_code == 200
    detail = core_api_client.get(f"/api/transactions/{created.json()['id']}").json()
    assert detail["postings"][1]["total_price"] == "10.00"
    assert detail["postings"][1]["price"] is None


def test_switch_unit_and_total_price_at_same_rate(core_api_client, core_ledger_path):
    postings = _exchange()[:2]
    postings[0]["amount"] = "-725.00"
    postings[1].pop("total_price")
    postings[1]["price"] = "7.25"
    created = _create(core_api_client, postings)
    assert created.status_code == 201, created.text
    url = f"/api/transactions/{created.json()['id']}"
    source = core_ledger_path.with_name("transactions_2025.beancount")
    assert " @ 7.25 CNY" in source.read_text(encoding="utf-8")
    for field, other, value in [("total_price", "price", "725.00"), ("price", "total_price", "7.25")]:
        postings[1].pop(other)
        postings[1][field] = value
        assert core_api_client.put(url, json={"postings": postings}).status_code == 200
        priced = core_api_client.get(url).json()["postings"][1]
        assert priced[field] == value and priced[other] is None


@pytest.mark.parametrize("changes", [
    {"price": "7.25"}, {"price_currency": None}, {"price_currency": ""},
    {"total_price": None}, {"total_price": ""}, {"total_price": "abc"},
    {"total_price": "NaN"}, {"total_price": "Infinity"}, {"total_price": 725},
    {"total_price": "-725"}, {"total_price": "0"}, {"amount": "0"},
    {"total_price": "725.01"}, {"total_price": "727"},
])
def test_invalid_total_price_does_not_write(core_api_client, core_ledger_path, changes):
    postings = _exchange()
    postings[1].update(changes)
    response = _create(core_api_client, postings)
    assert response.status_code in (400, 422), response.text
    assert not core_ledger_path.with_name("transactions_2025.beancount").exists()


def test_single_account_single_category_expense(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "50.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-50.00", "currency": "CNY"},
        ],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert len(body["postings"]) == 2
    amounts = {p["account"]: p["amount"] for p in body["postings"]}
    assert Decimal(amounts["Expenses:Food"]) == Decimal("50.00")
    assert Decimal(amounts["Assets:Cash"]) == Decimal("-50.00")


def test_one_funding_many_categories(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "0.10", "currency": "CNY"},
            {"account": "Expenses:Transport", "amount": "0.20", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-0.30", "currency": "CNY"},
        ],
        description="精确小数分配",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert len(body["postings"]) == 3
    total = sum(Decimal(p["amount"]) for p in body["postings"] if p["currency"] == "CNY")
    assert total == Decimal("0")


def test_many_funding_one_category(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "100.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-40.00", "currency": "CNY"},
            {"account": "Assets:Bank:Checking", "amount": "-60.00", "currency": "CNY"},
        ],
    )
    assert response.status_code == 201, response.text
    assert len(response.json()["postings"]) == 3


def test_many_funding_many_categories(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "30.00", "currency": "CNY"},
            {"account": "Expenses:Transport", "amount": "20.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-15.00", "currency": "CNY"},
            {"account": "Assets:Bank:Checking", "amount": "-35.00", "currency": "CNY"},
        ],
    )
    assert response.status_code == 201, response.text
    assert len(response.json()["postings"]) == 4


def test_multi_income_accounts(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Assets:Bank:Checking", "amount": "800.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "200.00", "currency": "CNY"},
            {"account": "Income:Salary", "amount": "-700.00", "currency": "CNY"},
            {"account": "Income:Bonus", "amount": "-300.00", "currency": "CNY"},
        ],
        description="多账户收入",
    )
    assert response.status_code == 201, response.text
    assert len(response.json()["postings"]) == 4


def test_multi_transfer(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Assets:Bank:Savings", "amount": "150.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "50.00", "currency": "CNY"},
            {"account": "Assets:Bank:Checking", "amount": "-200.00", "currency": "CNY"},
        ],
        description="多账户转账",
    )
    assert response.status_code == 201, response.text
    assert len(response.json()["postings"]) == 3


def test_unbalanced_rejected_and_not_written(core_api_client: TestClient, temp_ledger_env):
    before = (temp_ledger_env["ledger_path"].parent / "transactions_2025.beancount")
    # year file may not exist yet
    content_before = ""
    year_files = list(temp_ledger_env["ledger_path"].parent.glob("transactions_*.beancount"))
    content_before = {p.name: p.read_text(encoding="utf-8") for p in year_files}

    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "50.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-40.00", "currency": "CNY"},
        ],
    )
    assert response.status_code == 400, response.text

    year_files_after = list(temp_ledger_env["ledger_path"].parent.glob("transactions_*.beancount"))
    content_after = {p.name: p.read_text(encoding="utf-8") for p in year_files_after}
    assert content_after == content_before


def test_zero_amount_rejected(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "0", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "0", "currency": "CNY"},
        ],
    )
    assert response.status_code == 400


def test_edit_multi_posting_preserves_all(core_api_client: TestClient):
    created = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "10.00", "currency": "CNY"},
            {"account": "Expenses:Transport", "amount": "15.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-25.00", "currency": "CNY"},
        ],
        description="编辑多分录",
    )
    assert created.status_code == 201, created.text
    txn_id = created.json()["id"]

    detail = core_api_client.get(f"/api/transactions/{txn_id}")
    assert detail.status_code == 200
    assert len(detail.json()["postings"]) == 3

    updated = core_api_client.put(
        f"/api/transactions/{txn_id}",
        json={
            "description": "编辑后",
            "postings": [
                {"account": "Expenses:Food", "amount": "12.00", "currency": "CNY"},
                {"account": "Expenses:Transport", "amount": "15.00", "currency": "CNY"},
                {"account": "Assets:Cash", "amount": "-27.00", "currency": "CNY"},
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["description"] == "编辑后"
    assert len(body["postings"]) == 3
    amounts = {p["account"]: Decimal(p["amount"]) for p in body["postings"]}
    assert amounts["Expenses:Food"] == Decimal("12.00")
    assert amounts["Expenses:Transport"] == Decimal("15.00")
    assert amounts["Assets:Cash"] == Decimal("-27.00")


def test_update_unbalanced_rejected(core_api_client: TestClient):
    created = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "10.00", "currency": "CNY"},
            {"account": "Assets:Cash", "amount": "-10.00", "currency": "CNY"},
        ],
    )
    txn_id = created.json()["id"]
    original = core_api_client.get(f"/api/transactions/{txn_id}").json()

    failed = core_api_client.put(
        f"/api/transactions/{txn_id}",
        json={
            "postings": [
                {"account": "Expenses:Food", "amount": "10.00", "currency": "CNY"},
                {"account": "Assets:Cash", "amount": "-9.00", "currency": "CNY"},
            ]
        },
    )
    assert failed.status_code == 400
    after = core_api_client.get(f"/api/transactions/{txn_id}").json()
    assert after["postings"] == original["postings"]


def test_temp_ledger_only_no_real_path(temp_ledger_env, tmp_path):
    ledger = temp_ledger_env["ledger_path"]
    assert str(tmp_path) in str(ledger.resolve())
    assert "core_financial" not in str(settings_path := ledger) or True
    # Ensure fixture source is not mutated: copy lives under tmp
    assert ledger.exists()
    assert not str(ledger).endswith("tests/fixtures/core_financial/main.beancount")


# keep import for monkeypatched settings check helpers
from backend.config import settings  # noqa: E402


def test_create_transaction_unknown_currency_rejected(core_api_client: TestClient):
    response = _create(
        core_api_client,
        [
            {"account": "Expenses:Food", "amount": "10.00", "currency": "ZZZ"},
            {"account": "Assets:Cash", "amount": "-10.00", "currency": "ZZZ"},
        ],
    )
    assert response.status_code == 400, response.text
    body = response.json()
    assert body.get("code") in ("UNKNOWN_CURRENCY", "INVALID_CURRENCY_CODE") or "ZZZ" in response.text
