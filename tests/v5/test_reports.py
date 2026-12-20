"""P2-03 backend tests: daily net spending, trends, deterministic review, three statements, account ledger & cache."""

from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.persistence.database import open_database
from backend.persistence.projection import Projection


def _setup(tmp_path, currency="CNY"):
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
                "currency": currency,
                "accounts": [
                    {"key": "bank", "alias": "工资卡", "balance": "10000.00"},
                    {"key": "cash", "alias": "现金", "balance": "500.00"},
                    {"key": "food", "alias": "餐饮"},
                    {"key": "transport", "alias": "交通"},
                    {"key": "salary", "alias": "工资"},
                ],
            },
        ).status_code
        == 200
    )
    return client, root, proj


def test_daily_net_trend_review_and_cache_invalidation(tmp_path):
    client, _, proj = _setup(tmp_path)

    # Nov 2026: income 10000, expense 2000
    for day, d, c, amt, payee in [
        ("2026-11-05", "Assets:Bank:Savings", "Income:Salary", "10000", "公司"),
        ("2026-11-10", "Expenses:Food", "Assets:Bank:Savings", "2000", "餐厅"),
        # Dec 2026: income 12000, expense 3000 + transfer 500 (must NOT affect daily net!)
        ("2026-12-05", "Assets:Bank:Savings", "Income:Salary", "12000", "公司"),
        ("2026-12-05", "Expenses:Food", "Assets:Bank:Savings", "2400", "星巴克"),
        ("2026-12-06", "Expenses:Transport", "Assets:Bank:Savings", "600", "滴滴"),
        ("2026-12-06", "Assets:Cash", "Assets:Bank:Savings", "500", "ATM"),
    ]:
        assert (
            client.post(
                "/api/v1/transactions",
                headers={"X-Operation-Id": str(uuid4())},
                json={"day": day, "debit": d, "credit": c, "amount": amt, "currency": "CNY", "payee": payee, "narration": payee},
            ).status_code
            == 200
        )

    # Daily net spending: 2026-12-05 = +12000 - 2400 = +9600; 2026-12-06 = -600 (500 transfer excluded!)
    daily = client.get("/api/v1/reports/daily-net", params={"year_month": "2026-12"}).json()
    by_day = {d["date"]: d for d in daily["days"]}
    assert by_day["2026-12-05"]["net"] == "9600"
    assert by_day["2026-12-06"]["net"] == "-600"

    # Cache invalidates automatically when new transaction bumps projection_version
    assert (
        client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={"day": "2026-12-06", "debit": "Expenses:Food", "credit": "Assets:Cash", "amount": "100", "currency": "CNY", "payee": "星巴克", "narration": "加餐"},
        ).status_code
        == 200
    )
    daily2 = client.get("/api/v1/reports/daily-net", params={"year_month": "2026-12"}).json()
    assert {d["date"]: d for d in daily2["days"]}["2026-12-06"]["net"] == "-700"

    # Deterministic monthly review: Dec income 12000, expenses 3100, savings 8900, MoM exp = (3100-2000)/2000 = 0.55
    rev = client.get("/api/v1/reports/monthly-review", params={"year_month": "2026-12"}).json()
    assert rev["income"] == "12000"
    assert rev["expenses"] == "3100"
    assert rev["savings"] == "8900"
    assert rev["expense_mom_rate"] == "0.55"
    assert rev["income_mom_rate"] == "0.2"
    assert rev["top_categories"][0]["account"] == "Expenses:Food"
    assert rev["top_payees"][0]["payee"] == "星巴克"
    assert rev["top_payees"][0]["count"] == 2

    # 6-month trend
    trend = client.get("/api/v1/reports/trend", params={"end_month": "2026-12", "months": 6}).json()
    assert len(trend["series"]) == 6
    assert trend["series"][-1]["year_month"] == "2026-12"
    assert trend["series"][-1]["net_assets"] == "27400"  # 10500 + 8000 + 8900

    # Account period ledger
    ledger = client.get(
        "/api/v1/reports/account-ledger",
        params={"account": "Assets:Cash", "first": "2026-12-01", "last": "2026-12-31"},
    ).json()
    assert ledger["opening_balances"] == {"CNY": "500"}
    assert ledger["period_debits"] == {"CNY": "500"}
    assert ledger["period_credits"] == {"CNY": "100"}
    assert ledger["closing_balances"] == {"CNY": "900"}
    assert [e["running_balance"] for e in ledger["entries"]] == ["1000", "900"]


def test_three_statements_multicurrency_fx_diff_and_dirty_guard(tmp_path):
    client, _, proj = _setup(tmp_path, currency="USD")
    assert (
        client.post(
            "/api/v1/currencies",
            headers={"X-Operation-Id": str(uuid4())},
            json={"code": "EUR", "precision": 2, "display_name": "欧元", "symbol": "€"},
        ).status_code
        == 200
    )
    # 1 EUR = 1.10 USD on Dec 1 (tx day); 1 EUR = 1.20 USD on Dec 31 (valuation day)
    for d, r in [("2026-12-01", "1.10"), ("2026-12-31", "1.20")]:
        assert (
            client.post(
                "/api/v1/exchange-rates",
                headers={"X-Operation-Id": str(uuid4())},
                json={"price_date": d, "base_currency": "EUR", "quote_currency": "USD", "rate": r},
            ).status_code
            == 200
        )
    assert (
        client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": "2026-12-01",
                "debit": "Expenses:Food",
                "credit": "Assets:Bank:Savings",
                "amount": "100",
                "currency": "EUR",
                "narration": "欧洲餐饮",
            },
        ).status_code
        == 200
    )

    # Income statement uses tx_date rate: 100 EUR * 1.10 = 110 USD
    inc = client.get(
        "/api/v1/reports/statements",
        params={"kind": "income_statement", "first": "2026-12-01", "last": "2026-12-31", "view": "converted"},
    ).json()
    assert inc["operating_currency"] == "USD"
    assert inc["totals"]["expenses"] == "110"

    # Trial balance converted view explicitly lists fx_translation_diff:
    # Assets:Bank:Savings has -100 EUR valued at 1.20 = -120 USD; Expenses:Food valued at tx_date 1.10 = +110 USD
    # Sum = -10 USD -> explicit fx_translation_diff = +10 USD!
    tb = client.get(
        "/api/v1/reports/statements",
        params={"kind": "trial_balance", "first": "2026-12-01", "last": "2026-12-31", "view": "converted"},
    ).json()
    assert tb["fx_translation_diff"] == "10"

    # Original view preserves native currencies separately
    tb_orig = client.get(
        "/api/v1/reports/statements",
        params={"kind": "trial_balance", "first": "2026-12-01", "last": "2026-12-31", "view": "original"},
    ).json()
    assert tb_orig["fx_translation_diff"] is None

    # DIRTY blocks statements (unlike 4.x!)
    proj.dirty()
    assert (
        client.get(
            "/api/v1/reports/statements",
            params={"kind": "balance_sheet", "first": "2026-12-01", "last": "2026-12-31"},
        ).status_code
        == 503
    )
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200


def test_fx_conversion_and_legacy_subcent_postings_quantized_to_currency_precision(tmp_path):
    client, root, _ = _setup(tmp_path, currency="CNY")
    assert (
        client.post(
            "/api/v1/currencies",
            headers={"X-Operation-Id": str(uuid4())},
            json={"code": "USD", "precision": 2, "display_name": "美元", "symbol": "$"},
        ).status_code
        == 200
    )
    # 4-decimal FX rate + inverse rate + legacy 14-decimal historical posting must serialize cleanly to <=2 decimals
    assert (
        client.post(
            "/api/v1/exchange-rates",
            headers={"X-Operation-Id": str(uuid4())},
            json={"price_date": "2026-12-01", "base_currency": "USD", "quote_currency": "CNY", "rate": "7.2453"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": "2026-12-02",
                "debit": "Expenses:Food",
                "credit": "Assets:Bank:Savings",
                "amount": "12.34",
                "currency": "USD",
                "narration": "外币折算精度验证",
            },
        ).status_code
        == 200
    )
    # Simulate a legacy 4.x 14-decimal posting already sitting in the ledger file
    shard = root / "transactions" / "2026" / "12.bean"
    shard.write_text(
        shard.read_text(encoding="utf-8")
        + '\n2026-12-03 * "历史遗留"\n  bm_id: "01947c1a-8b20-7000-8000-000000000099"\n  Expenses:Food 100.70300000000001 CNY\n  Assets:Bank:Savings -100.70300000000001 CNY\n',
        encoding="utf-8",
    )
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200

    # Exact sum: 12.34 * 7.2453 (= 89.407002) + 100.70300000000001 = 190.11000200000001 -> quantized "190.11"
    summ = client.get("/api/v1/reports/summary", params={"first": "2026-12-01", "last": "2026-12-31"}).json()
    assert summ["expenses"] == "190.11"
    assert "." not in summ["net_assets"] or len(summ["net_assets"].split(".")[1]) <= 2

    daily = client.get("/api/v1/reports/daily-net", params={"year_month": "2026-12"}).json()
    by_day = {d["date"]: d for d in daily["days"]}
    assert by_day["2026-12-02"]["expenses"] == "89.41"
    assert by_day["2026-12-03"]["expenses"] == "100.7"

    rev = client.get("/api/v1/reports/monthly-review", params={"year_month": "2026-12"}).json()
    assert rev["expenses"] == "190.11"

    stmt = client.get(
        "/api/v1/reports/statements",
        params={"kind": "balance_sheet", "first": "2026-12-01", "last": "2026-12-31", "view": "converted"},
    ).json()
    for sec in stmt["sections"]:
        if sec["converted_total"] and "." in sec["converted_total"]:
            assert len(sec["converted_total"].split(".")[1]) <= 2

    accts = client.get("/api/v1/accounts", params={"day": "2026-12-31"}).json()["accounts"]
    for a in accts:
        for val in a["balances"].values():
            if "." in val:
                assert len(val.split(".")[1]) <= 2
