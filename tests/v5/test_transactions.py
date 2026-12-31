"""P1-02 backend tests: rich transactions, @@ cross-currency + fee, splits, suggestions, templates."""

from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.loader_adapter import load
from backend.persistence.database import open_database
from backend.persistence.projection import Projection


def _setup_client(tmp_path):
    root = tmp_path / "ledger"
    db = tmp_path / "v5.db"
    proj = Projection(root, open_database(db))
    client = TestClient(create_app(root, proj))
    r = client.post(
        "/api/v1/system/bootstrap",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2020-01-01",
            "currency": "CNY",
            "accounts": [
                {"key": "bank", "alias": "工资卡", "balance": "5000.00"},
                {"key": "alipay", "alias": "支付宝", "balance": "800.00"},
                {"key": "credit", "alias": "信用卡", "balance": "200.00"},
                {"key": "food", "alias": "餐饮"},
                {"key": "transport", "alias": "交通"},
                {"key": "salary", "alias": "工资"},
            ],
        },
    )
    assert r.status_code == 200
    # Add USD commodity + USD bank account + CNY-only fee account for cross-currency tests
    comm_file = root / "meta" / "commodities.bean"
    comm_file.write_text(
        comm_file.read_text(encoding="utf-8") + "\n2000-01-01 commodity USD\n  precision: 2\n",
        encoding="utf-8",
    )
    acc_file = root / "meta" / "accounts.bean"
    acc_file.write_text(
        acc_file.read_text(encoding="utf-8")
        + '\n2020-01-01 open Assets:Bank:USD USD\n  alias: "美元账户"\n  kind: "bank"\n'
        + '\n2020-01-01 open Expenses:Fees:Wire CNY\n  alias: "汇款手续费"\n  kind: "expense"\n'
        + '\n2020-01-01 open Expenses:Fees:USDOnly USD\n  alias: "美元手续费"\n  kind: "expense"\n'
        + '\n2025-06-01 open Assets:Temp CNY\n  alias: "临时账户"\n  kind: "cash"\n'
        + "2025-12-01 close Assets:Temp\n",
        encoding="utf-8",
    )
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200
    return client, root, proj


def test_signed_expense_income_and_transfer_guard(tmp_path):
    client, _, _ = _setup_client(tmp_path)
    url = "/api/v1/transactions"
    wallet = "Assets:Wallet:Alipay"
    for kind, debit, credit in (
        ("expense", "Expenses:Food", wallet),
        ("income", wallet, "Income:Salary"),
    ):
        body = dict(day="2026-12-10", tx_kind=kind, debit=debit, credit=credit,
                    amount="-12.34", currency="CNY")
        created = client.post(url, headers={"X-Operation-Id": str(uuid4())}, json=body)
        assert created.status_code == 200
        path = f"{url}/{created.json()['result_id']}"
        detail = client.get(path).json()
        assert detail["tx_kind"] == kind
        assert {p["account"]: p["amount"] for p in detail["postings"]} == {
            debit: "-12.34", credit: "12.34",
        }
        headers = {"X-Operation-Id": str(uuid4()), "If-Match": detail["content_hash"]}
        assert client.put(path, headers=headers, json={**body, "amount": "-1.25"}).status_code == 200
        assert client.get(path).json()["postings"][0]["amount"] == "-1.25"
    for changes in ({"amount": "-0.00"}, {"tx_kind": "transfer"},
                    {"credit": "Assets:Bank:Savings", "tx_kind": "transfer"}):
        rejected = client.post(url, headers={"X-Operation-Id": str(uuid4())}, json={**body, **changes})
        assert rejected.status_code in (400, 422)


def test_simple_and_split_transactions_and_idempotency(tmp_path):
    client, root, proj = _setup_client(tmp_path)
    op = str(uuid4())
    r = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": op},
        json={
            "day": "2026-12-10",
            "debit": "Expenses:Food",
            "credit": "Assets:Wallet:Alipay",
            "amount": "32.50",
            "currency": "CNY",
            "payee": "星巴克",
            "narration": "美式咖啡",
            "tags": ["daily"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "COMPLETED"
    assert body["result_id"]

    # Idempotent replay returns same result without duplicating ledger entry
    replay = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": op},
        json={
            "day": "2026-12-10",
            "debit": "Expenses:Food",
            "credit": "Assets:Wallet:Alipay",
            "amount": "32.50",
            "currency": "CNY",
            "payee": "星巴克",
            "narration": "美式咖啡",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["result_id"] == body["result_id"]

    # Inline multi-leg split expense
    split = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-11",
            "payee": "盒马鲜生",
            "narration": "采购拆分",
            "tx_kind": "split",
            "postings": [
                {"account": "Expenses:Food", "amount": "68.40", "currency": "CNY"},
                {"account": "Expenses:Transport", "amount": "11.60", "currency": "CNY"},
                {"account": "Assets:Wallet:Alipay", "amount": "-80.00", "currency": "CNY"},
            ],
        },
    )
    assert split.status_code == 200
    assert split.json()["state"] == "COMPLETED"

    # Unbalanced split rejected with 422
    bad = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-11",
            "narration": "不平衡",
            "postings": [
                {"account": "Expenses:Food", "amount": "50.00", "currency": "CNY"},
                {"account": "Assets:Wallet:Alipay", "amount": "-40.00", "currency": "CNY"},
            ],
        },
    )
    assert bad.status_code == 422

    # Inactive account (before open_date or on/after close_date) rejected
    for bad_day in ("2025-05-31", "2025-12-01"):
        res = client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": bad_day,
                "debit": "Expenses:Food",
                "credit": "Assets:Temp",
                "amount": "10",
                "currency": "CNY",
                "narration": "inactive",
            },
        )
        assert res.status_code == 422

    assert proj.check()["drift"] == 0
    assert load(root).currency == "CNY"


def test_cross_currency_total_price_and_separate_fee(tmp_path):
    client, root, proj = _setup_client(tmp_path)

    # Repeating decimal 20 / 3 with @@ TotalPrice + separate fee leg in source currency CNY
    r = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-15",
            "narration": "购汇并扣手续费",
            "tx_kind": "transfer",
            "postings": [
                {
                    "account": "Assets:Bank:USD",
                    "amount": "3",
                    "currency": "USD",
                    "total_price": "20",
                    "price_currency": "CNY",
                },
                {"account": "Expenses:Fees:Wire", "amount": "5.50", "currency": "CNY"},
                {"account": "Assets:Bank:Savings", "amount": "-25.50", "currency": "CNY"},
            ],
        },
    )
    assert r.status_code == 200
    tx_id = r.json()["result_id"]

    # Must preserve @@ in canonical Beancount source (never downgrade to @)
    shard = (root / "transactions" / "2026" / "12.bean").read_text(encoding="utf-8")
    assert "@@ 20.00 CNY" in shard
    assert " @ " not in shard

    # Projection preserves total_price_dec and keeps price_dec NULL
    with proj.engine.connect() as db:
        row = db.exec_driver_sql(
            "SELECT amount_dec,currency,price_dec,total_price_dec,price_currency FROM proj_postings WHERE transaction_id=? AND account='Assets:Bank:USD'",
            (tx_id,),
        ).mappings().one()
        assert row["amount_dec"] == "3"
        assert row["currency"] == "USD"
        assert row["price_dec"] is None
        assert row["total_price_dec"] == "20"
        assert row["price_currency"] == "CNY"

    # Fee account restricted to USD cannot accept CNY fee posting
    bad_fee = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-15",
            "narration": "错误币种手续费",
            "postings": [
                {
                    "account": "Assets:Bank:USD",
                    "amount": "10",
                    "currency": "USD",
                    "total_price": "72",
                    "price_currency": "CNY",
                },
                {"account": "Expenses:Fees:USDOnly", "amount": "5", "currency": "CNY"},
                {"account": "Assets:Bank:Savings", "amount": "-77", "currency": "CNY"},
            ],
        },
    )
    assert bad_fee.status_code == 422
    assert proj.check()["drift"] == 0
    load(root)


def test_suggestions_and_templates_and_dirty_guard(tmp_path):
    client, root, proj = _setup_client(tmp_path)

    # Create pinned fixed-amount template and blank-amount template
    t1 = client.post(
        "/api/v1/templates",
        json={
            "name": "早安咖啡",
            "icon": "☕",
            "tx_kind": "expense",
            "is_pinned": True,
            "sort_order": 1,
            "payload": {
                "category": "Expenses:Food",
                "account": "Assets:Wallet:Alipay",
                "amount": "32.00",
                "currency": "CNY",
                "payee": "星巴克",
                "narration": "美式咖啡",
            },
        },
    )
    assert t1.status_code == 200
    tpl_id = t1.json()["id"]

    t2 = client.post(
        "/api/v1/templates",
        json={
            "name": "打车",
            "tx_kind": "expense",
            "is_pinned": False,
            "sort_order": 5,
            "payload": {
                "category": "Expenses:Transport",
                "account": "Assets:Wallet:Alipay",
                "currency": "CNY",
            },
        },
    )
    assert t2.status_code == 200
    assert "amount" not in t2.json()["payload"]

    # Record transaction using template_id; verify use_count increments once even on idempotent replay
    op = str(uuid4())
    for _ in range(2):
        res = client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": op},
            json={
                "day": "2026-12-16",
                "debit": "Expenses:Food",
                "credit": "Assets:Wallet:Alipay",
                "amount": "32.00",
                "currency": "CNY",
                "payee": "星巴克",
                "narration": "美式咖啡",
                "template_id": tpl_id,
            },
        )
        assert res.status_code == 200

    templates = client.get("/api/v1/templates").json()
    assert templates[0]["id"] == tpl_id
    assert templates[0]["use_count"] == 1

    # Update & delete template
    upd = client.put(
        f"/api/v1/templates/{tpl_id}",
        json={
            "name": "冰美式",
            "icon": "☕",
            "tx_kind": "expense",
            "is_pinned": True,
            "sort_order": 1,
            "payload": {"category": "Expenses:Food", "account": "Assets:Wallet:Alipay", "amount": "28"},
        },
    )
    assert upd.status_code == 200
    assert upd.json()["name"] == "冰美式"

    # Templates survive projection rebuild
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200
    assert len(client.get("/api/v1/templates").json()) == 2

    # Suggestions reflect recent accounts & payee autocomplete
    sug = client.get("/api/v1/transactions/suggestions")
    assert sug.status_code == 200
    sdata = sug.json()
    assert sdata["operating_currency"] == "CNY"
    assert {c["code"] for c in sdata["commodities"]} == {"CNY", "USD"}
    assert sdata["recent_accounts"]["expense"]["categories"][0] == "Expenses:Food"
    assert sdata["recent_accounts"]["expense"]["funding"][0] == "Assets:Wallet:Alipay"
    assert sdata["recent_payees"][0]["payee"] == "星巴克"
    assert sdata["recent_payees"][0]["last_category"] == "Expenses:Food"

    # Delete second template
    assert client.delete(f"/api/v1/templates/{t2.json()['id']}").status_code == 200
    assert len(client.get("/api/v1/templates").json()) == 1

    # DIRTY blocks suggestions with 503
    proj.dirty()
    assert client.get("/api/v1/transactions/suggestions").status_code == 503
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200
