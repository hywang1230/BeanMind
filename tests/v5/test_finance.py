from datetime import date, timedelta
from decimal import Decimal as D

from fastapi.testclient import TestClient
import pytest

from backend.api.v5 import create_app
from backend.domain.finance import (
    Rates,
    monthly_date,
    reconcile,
    recurring_action,
    refund,
    settlement,
)
from backend.ledger.format import skeleton, COMMODITIES, ACCOUNTS, month_path
from backend.persistence.database import open_database
from backend.persistence.projection import Projection
from .test_format import DAY, write_fixture


def test_rates_do_not_look_ahead_and_actual_trade_wins():
    later = DAY + timedelta(days=1)
    rates = Rates("HKD", [(DAY, "USD", "HKD", D("7.80")), (later, "USD", "HKD", D(8))])
    assert rates.stock(D(10), "USD", later) == 80
    assert rates.flow(D(10), "USD", DAY) == 78
    assert rates.flow(D(10), "USD", DAY, price=D("7.7"), quote="HKD") == 77
    assert rates.flow(D(-10), "USD", DAY, total=D("76.11"), quote="HKD") == D("-76.11")
    assert rates.flow(D(10), "USD", DAY - timedelta(days=1)) is None
    assert rates.stock(D(1), "JPY", later) is None


def test_refund_and_reimbursement():
    first = refund("one", "Expenses:Food", "Assets:Wallet", D(100), D(0), D(40))
    assert first.postings == (("Assets:Wallet", 40), ("Expenses:Food", -40))
    assert first.link == "refund-one" and not first.over_limit
    assert refund("one", "Expenses:Food", "Assets:Cash", D(100), D(40), D(61)).over_limit
    with pytest.raises(ValueError):
        refund("one", "Income:Salary", "Assets:Cash", D(100), D(40), D(61))
    assert settlement(D(1000), D(0), D(0)) == (1000, "open")
    assert settlement(D(1000), D(600), D(0)) == (400, "partial")
    assert settlement(D(1000), D(800), D(200)) == (0, "settled")
    with pytest.raises(ValueError):
        settlement(D(1000), D(800), D(201))


def test_reconciliation_never_pads_implicitly():
    assert reconcile(D(20), D(20), DAY) == ("balance", DAY, 0)
    assert reconcile(D(20), D(18), DAY) == ("investigate", DAY, -2)
    assert reconcile(D(20), D(18), DAY, "explicit_adjustment") == (
        "explicit_adjustment",
        DAY - timedelta(days=1),
        -2,
    )


def test_recurring_boundaries_and_ledger_precedence():
    assert monthly_date(2024, 2, 31) == date(2024, 2, 29)
    assert monthly_date(2025, 2, 29) == date(2025, 2, 28)
    assert recurring_action("auto", DAY, DAY - timedelta(days=7)) == "execute"
    assert recurring_action("auto", DAY, DAY - timedelta(days=8)) == "pending_confirm"
    assert recurring_action("confirm", DAY, DAY) == "pending_confirm"
    assert (
        recurring_action("auto", DAY, DAY, ledger_id="tx", run_status="failed") == "already_posted"
    )
    assert recurring_action("auto", DAY, DAY, run_status="executed") == "preserve_history"


def test_summary_uses_only_ready_projection_and_handles_cross_month_refund(tmp_path):
    root = tmp_path / "ledger"
    files = skeleton(DAY, "CNY", 2)
    files[COMMODITIES] += "2000-01-01 commodity USD\n  precision: 2\n"
    files[ACCOUNTS] = "2026-01-01 open Assets:Cash USD\n2026-01-01 open Expenses:Food USD\n"
    files[month_path(DAY)] = """2026-12-19 * "支出"
  bm_id: "one"
  Expenses:Food 10 USD
  Assets:Cash -10 USD

2027-01-01 * "退款" ^refund-one
  bm_id: "two"
  Expenses:Food -4 USD
  Assets:Cash 4 USD
"""
    from backend.ledger.format import MAIN, main_text

    files[month_path(DAY)], rest = files[month_path(DAY)].split("\n\n")
    files["transactions/2027/01.bean"] = rest
    files[MAIN] = main_text("CNY", set(files) - {MAIN})
    write_fixture(root, files)
    engine = open_database(tmp_path / "v5.db")
    projection = Projection(root, engine)
    client = TestClient(create_app(root, projection))
    dec = "/api/v1/reports/summary?first=2026-12-01&last=2026-12-31"
    assert client.get(dec).status_code == 503
    projection.rebuild()
    result = client.get(dec).json()
    assert result["expenses"] is None and result["net_assets"] is None
    assert result["missing_exchange_rates"][0] == dict(
        kind="expenses", currency="USD", date="2026-12-19", amount="10"
    )
    (root / "prices/2026.bean").write_text(
        "2026-12-01 price USD 7 CNY\n2026-12-31 price USD 8 CNY\n"
    )
    projection.rebuild()
    assert client.get(dec).json() == dict(
        income="0",
        expenses="70",
        net_assets="-80",
        operating_currency="CNY",
        missing_exchange_rates=[],
    )
    jan = client.get("/api/v1/reports/summary?first=2027-01-01&last=2027-01-31").json()
    assert jan["income"] == "0" and jan["expenses"] == "-32" and jan["net_assets"] == "-48"
    engine.dispose()
