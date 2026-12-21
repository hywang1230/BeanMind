from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.format import ACCOUNTS, COMMODITIES, month_path, skeleton
from backend.persistence.database import open_database
from backend.persistence.projection import Projection
from .test_format import DAY, bean_check, write_fixture

URL = "/api/v1/accounts"


@pytest.fixture
def ledger(tmp_path):
    root = tmp_path / "ledger"
    files = skeleton(DAY, "CNY", 2)
    files[COMMODITIES] += "2000-01-01 commodity JPY\n  precision: 0\n"
    files[ACCOUNTS] = '''2026-01-01 open Expenses:Food
  alias: "餐饮"
  kind: "expense"
  sort_order: 10
2026-01-01 open Assets:Wallet CNY,JPY "STRICT" ; keep
  kind: "wallet"
  custom_label: "自定义;保留"
  alias: "钱包"
2026-01-01 open Expenses:Travel
  sort_order: 50
2026-02-01 close Expenses:Travel
  reason: "归档"
'''
    files[month_path(DAY)] = '''2026-12-18 * "午餐"
  bm_id: "one"
  Assets:Wallet -10.10 CNY
  Expenses:Food 10.10 CNY
2026-12-19 * "咖啡"
  bm_id: "two"
  Assets:Wallet -0.20 CNY
  Expenses:Food 0.20 CNY
2026-12-19 * "甜品"
  bm_id: "three"
  Assets:Wallet -500 JPY
  Expenses:Food 500 JPY
'''
    write_fixture(root, files)
    engine = open_database(tmp_path / "db.sqlite")
    try:
        projection = Projection(root, engine)
        projection.rebuild()
        with TestClient(create_app(root, projection)) as client:
            yield client, projection
    finally:
        engine.dispose()


def change(client, action, name, key=None, version=None, **fields):
    if version is None:
        version = client.get(URL).json()["version"]
    return client.post(
        URL,
        headers={"X-Operation-Id": str(key or uuid4())},
        json=dict(version=version, action=action, name=name, **fields),
    )


def by_name(client, day=DAY):
    result = client.get(URL, params={"day": str(day)}).json()
    assert isinstance(result["version"], str) and result["currency"] == "CNY"
    return {a["name"]: a for a in result["accounts"]}


def test_dates_and_exact_native_balances(ledger):
    client, _ = ledger
    accounts = by_name(client)
    assert list(accounts) == ["Assets:Wallet", "Expenses:Food", "Expenses:Travel"]
    assert accounts["Assets:Wallet"]["balances"] == {"CNY": "-10.3", "JPY": "-500"}
    assert accounts["Expenses:Food"]["balances"] == {"CNY": "10.3", "JPY": "500"}
    light = {
        a["name"]: a
        for a in client.get(URL, params={"day": str(DAY), "include_balances": "false"}).json()["accounts"]
    }
    assert list(light) == list(accounts)
    assert light["Assets:Wallet"]["balances"] == {}
    assert light["Assets:Wallet"]["active"] is True
    assert light["Expenses:Travel"]["active"] is False
    assert by_name(client, "2026-12-18")["Assets:Wallet"]["balances"] == {"CNY": "-10.1"}
    assert not by_name(client, "2025-12-31")["Expenses:Food"]["active"]
    assert by_name(client, "2026-01-01")["Expenses:Travel"]["active"]
    archived = by_name(client, "2026-02-01")["Expenses:Travel"]
    assert not archived["active"] and isinstance(archived["alias"], str)
    today = {a["name"]: a for a in client.get(URL).json()["accounts"]}
    assert by_name(client, date.today()) == today
    for day in ("20260201", "2026-02-30", "2026-02-01T00:00:00"):
        assert client.get(URL, params={"day": day}).status_code == 422


def test_generated_paths_tree_order_and_idempotency(ledger):
    client, projection = ledger
    key = uuid4()
    version = client.get(URL).json()["version"]
    fields = dict(version=version, alias="早餐", sort_order=600, key=key)
    first = change(client, "create", "Expenses:Food.", **fields)
    assert first.status_code == 200 and first.json()["state"] == "COMPLETED"
    assert change(client, "create", "Expenses:Food.", **fields).json() == first.json()
    assert client.get(f"/api/v1/system/operations/{key}").json() == first.json()
    assert change(client, "close", "Expenses:Food", key=key).status_code == 409
    assert change(client, "create", "Expenses.", version=version).status_code == 409
    a = first.json()["result_id"]
    b = change(client, "create", "Expenses:Food.", alias="晚餐").json()["result_id"]
    c = change(client, "create", "Expenses.", alias="通勤", sort_order=1).json()["result_id"]
    assert a != b and all(n.startswith("Expenses:Food:") and n.isascii() for n in (a, b))
    assert c.startswith("Expenses:") and c.count(":") == 1
    accounts = by_name(client)
    assert list(accounts) == ["Assets:Wallet", c, "Expenses:Food", b, a, "Expenses:Travel"]
    assert accounts[a]["alias"] == "早餐" and accounts[a]["open_date"] == date.today().isoformat()
    assert change(client, "create", a).status_code == 409
    bean_check(projection.root)


def test_edit_preserves_other_metadata_and_history(ledger):
    client, projection = ledger
    path = projection.root / ACCOUNTS
    alias = '我的"钱包"'
    fields = dict(alias=alias, sort_order=3, currencies=["JPY", "CNY"])
    assert change(client, "update", "Assets:Wallet", **fields).status_code == 200
    wallet = by_name(client)["Assets:Wallet"]
    assert all(wallet[key] == value for key, value in fields.items())
    assert wallet["kind"] == "wallet" and wallet["open_date"] == "2026-01-01"
    source = path.read_text()
    assert 'custom_label: "自定义;保留"' in source and '"STRICT" ; keep' in source
    assert change(client, "update", "Assets:Wallet", currencies=["JPY"]).status_code == 422
    assert change(client, "close", "Assets:Wallet", day=str(DAY)).status_code == 422
    assert path.read_text() == source
    bean_check(projection.root)


def test_close_and_confirmed_reopen_remove_exact_close(ledger):
    client, projection = ledger
    name = "Expenses:Food"
    assert change(client, "close", name, day="2026-12-20").status_code == 200
    assert by_name(client)[name]["active"]
    assert not by_name(client, "2026-12-20")[name]["active"]
    assert change(client, "close", name, day="2026-12-21").status_code == 409
    assert change(client, "reopen", name).status_code == 422
    assert change(client, "reopen", name, confirm_remove_close="true").status_code == 422
    assert change(client, "reopen", name, confirm_remove_close=True).status_code == 200
    accounts = by_name(client, "2026-12-20")
    assert accounts[name]["active"] and accounts[name]["close_date"] is None
    assert not accounts["Expenses:Travel"]["active"]
    reopened = change(client, "reopen", "Expenses:Travel", confirm_remove_close=True)
    assert reopened.status_code == 200
    assert "reason:" not in (projection.root / ACCOUNTS).read_text()
    bean_check(projection.root)


def test_card_patch_and_clear(ledger):
    client, projection = ledger
    name = "Liabilities:Card"
    fields = dict(
        kind="credit",
        alias="信用卡",
        currencies=["CNY"],
        credit_limit="10000.25",
        credit_limit_currency="CNY",
        statement_day=31,
        due_day=1,
    )
    assert change(client, "create", name, day=str(DAY), **fields).status_code == 200
    card = by_name(client)[name]
    assert all(card[k] == v for k, v in fields.items())
    assert change(client, "update", name, due_day=7).status_code == 200
    assert by_name(client)[name]["credit_limit"] == "10000.25"
    clear = change(client, "update", name, credit_limit=None, statement_day=None)
    assert clear.status_code == 200
    card = by_name(client)[name]
    assert card["credit_limit"] is card["credit_limit_currency"] is None
    assert card["statement_day"] is None
    assert card["due_day"] == 7
    bean_check(projection.root)


@pytest.mark.parametrize(
    "fields",
    [
        dict(credit_limit="-1", credit_limit_currency="CNY"),
        dict(credit_limit=1, credit_limit_currency="CNY"),
        dict(credit_limit="1.001", credit_limit_currency="CNY"),
        dict(credit_limit="1.1", credit_limit_currency="JPY"),
        dict(credit_limit="100", credit_limit_currency="USD"),
        dict(credit_limit="100", credit_limit_currency="JPY", currencies=["CNY"]),
        dict(credit_limit="100"),
        dict(credit_limit_currency="CNY"),
        dict(currencies=["CNY", "CNY"]),
        dict(currencies=["USD"]),
        dict(statement_day=32),
        dict(due_day=0),
        dict(alias=" "),
        dict(alias="卡\n2026-12-22 close Assets:Wallet"),
        dict(day="20261221"),
    ],
)
def test_invalid_values_do_not_publish(ledger, fields):
    client, projection = ledger
    before = (projection.root / ACCOUNTS).read_bytes()
    response = change(client, "create", "Liabilities:Card", kind="credit", **fields)
    assert response.status_code == 422
    assert (projection.root / ACCOUNTS).read_bytes() == before


def test_invalid_root_kind_and_dirty_guard(ledger):
    client, projection = ledger
    assert change(client, "create", "Other:Bank").status_code == 422
    assert change(client, "create", "Assets:Card", kind="credit").status_code == 422
    assert change(client, "update", "Assets:Wallet", due_day=1).status_code == 422
    version = client.get(URL).json()["version"]
    path = projection.root / ACCOUNTS
    source = path.read_text() + "\n; external edit\n"
    path.write_text(source)
    assert change(client, "create", "Income:Salary", version=version).status_code == 409
    assert path.read_text() == source
    projection.check()
    post = change(client, "create", "Income:Salary", version=version)
    for response in (client.get(URL), post):
        assert response.status_code == 503 and response.json() == {"code": "PROJECTION_DIRTY"}
