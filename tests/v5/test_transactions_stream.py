"""P1-03 backend tests: cursor stream, filters, edit/complex/optimistic lock protection, multi-refund offset."""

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
                    {"key": "alipay", "alias": "支付宝", "balance": "800.00"},
                    {"key": "credit", "alias": "信用卡", "balance": "200.00"},
                    {"key": "food", "alias": "餐饮"},
                    {"key": "shopping", "alias": "购物"},
                    {"key": "salary", "alias": "工资"},
                ],
            },
        ).status_code
        == 200
    )
    return client, root, proj


def test_cursor_pagination_and_multidimensional_search(tmp_path):
    client, root, proj = _setup(tmp_path)
    txs = [
        ("2026-12-01", "Expenses:Food", "Assets:Wallet:Alipay", "25.00", "瑞幸咖啡", "拿铁", "*"),
        ("2026-12-05", "Expenses:Shopping", "Liabilities:CreditCard", "299.00", "苹果官网", "保护壳", "!"),
        ("2026-12-10", "Assets:Bank:Savings", "Income:Salary", "15000.00", "科技公司", "十二月工资", "*"),
        ("2026-12-12", "Expenses:Food", "Assets:Wallet:Alipay", "42.50", "海底捞", "午饭", "*"),
    ]
    for day, d, c, amt, payee, narr, flg in txs:
        res = client.post(
            "/api/v1/transactions",
            headers={"X-Operation-Id": str(uuid4())},
            json={
                "day": day,
                "debit": d,
                "credit": c,
                "amount": amt,
                "currency": "CNY",
                "payee": payee,
                "narration": narr,
                "flag": flg,
            },
        )
        assert res.status_code == 200

    # Keyset cursor pagination (page size 2) covers all 5 transactions (4 + opening) without overlap
    seen = []
    cursor = None
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        resp = client.get("/api/v1/transactions", params=params)
        assert resp.status_code == 200
        data = resp.json()
        seen.extend(item["id"] for item in data["items"])
        if not data["has_more"]:
            assert data["next_cursor"] is None
            break
        cursor = data["next_cursor"]
    assert len(seen) == 5
    assert len(set(seen)) == 5

    # Short 2-char Chinese search + filters
    q_res = client.get("/api/v1/transactions", params={"q": "咖啡"}).json()
    assert len(q_res["items"]) == 1
    assert q_res["items"][0]["payee"] == "瑞幸咖啡"

    flag_res = client.get("/api/v1/transactions", params={"flag": "!"}).json()
    assert len(flag_res["items"]) == 1
    assert flag_res["items"][0]["payee"] == "苹果官网"

    amt_res = client.get(
        "/api/v1/transactions",
        params={"tx_kind": "expense", "min_amount": "40", "max_amount": "300"},
    ).json()
    assert {i["payee"] for i in amt_res["items"]} == {"海底捞", "苹果官网"}

    acc_res = client.get("/api/v1/transactions", params={"account": "Expenses:Food"}).json()
    assert len(acc_res["items"]) == 2

    # DIRTY blocks list & detail
    proj.dirty()
    assert client.get("/api/v1/transactions").status_code == 503
    assert client.get(f"/api/v1/transactions/{seen[0]}").status_code == 503
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200


def test_edit_delete_optimistic_lock_cross_month_and_complex_readonly(tmp_path):
    client, root, proj = _setup(tmp_path)

    # Create a normal transaction
    created = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-10",
            "debit": "Expenses:Food",
            "credit": "Assets:Wallet:Alipay",
            "amount": "50.00",
            "currency": "CNY",
            "payee": "麦当劳",
            "narration": "套餐",
        },
    ).json()
    tx_id = created["result_id"]
    detail = client.get(f"/api/v1/transactions/{tx_id}").json()
    etag = detail["content_hash"]

    # Missing or wrong If-Match -> 409 OPTIMISTIC_LOCK_CONFLICT
    stale = client.put(
        f"/api/v1/transactions/{tx_id}",
        headers={"X-Operation-Id": str(uuid4()), "If-Match": '"wrong-hash"'},
        json={
            "day": "2026-12-10",
            "debit": "Expenses:Food",
            "credit": "Assets:Wallet:Alipay",
            "amount": "55.00",
            "currency": "CNY",
            "narration": "套餐",
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "OPTIMISTIC_LOCK_CONFLICT"

    # Valid edit moving transaction across months (2026-12 -> 2026-11) preserves bm_id
    moved = client.put(
        f"/api/v1/transactions/{tx_id}",
        headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag}"'},
        json={
            "day": "2026-11-28",
            "debit": "Expenses:Shopping",
            "credit": "Assets:Wallet:Alipay",
            "amount": "66.00",
            "currency": "CNY",
            "payee": "麦当劳",
            "narration": "跨月修改",
        },
    )
    assert moved.status_code == 200
    assert moved.json()["result_id"] == tx_id
    updated = client.get(f"/api/v1/transactions/{tx_id}").json()
    assert updated["tx_date"] == "2026-11-28"
    assert updated["narration"] == "跨月修改"
    assert updated["content_hash"] != etag

    # Stale delete fails with 409; fresh delete succeeds
    assert (
        client.delete(
            f"/api/v1/transactions/{tx_id}",
            headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag}"'},
        ).status_code
        == 409
    )
    deleted = client.delete(
        f"/api/v1/transactions/{tx_id}",
        headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{updated["content_hash"]}"'},
    )
    assert deleted.status_code == 200
    assert client.get(f"/api/v1/transactions/{tx_id}").status_code == 404

    # Complex {cost} transaction must be marked is_complex=True and rejected on PUT with 422 COMPLEX_TRANSACTION_READONLY
    (root / "meta" / "commodities.bean").write_text(
        (root / "meta" / "commodities.bean").read_text(encoding="utf-8")
        + "\n2000-01-01 commodity AAPL\n  precision: 2\n",
        encoding="utf-8",
    )
    (root / "meta" / "accounts.bean").write_text(
        (root / "meta" / "accounts.bean").read_text(encoding="utf-8")
        + '\n2020-01-01 open Assets:Invest:Stock\n  alias: "股票"\n  kind: "investment"\n',
        encoding="utf-8",
    )
    complex_id = "01947c1a-8b20-7000-8000-00000000c057"
    shard = root / "transactions" / "2026" / "12.bean"
    shard.parent.mkdir(parents=True, exist_ok=True)
    prev = shard.read_text(encoding="utf-8") if shard.exists() else ""
    shard.write_text(
        prev
        + f'\n2026-12-18 * "券商" "买入股票"\n  bm_id: "{complex_id}"\n'
        + "  Assets:Invest:Stock  2 AAPL {100.00 CNY}\n"
        + "  Assets:Bank:Savings -200.00 CNY\n",
        encoding="utf-8",
    )
    # Ensure shard is in main.beancount
    main_file = root / "main.beancount"
    main_txt = main_file.read_text(encoding="utf-8")
    if 'include "transactions/2026/12.bean"' not in main_txt:
        main_file.write_text(main_txt + 'include "transactions/2026/12.bean"\n', encoding="utf-8")
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200

    c_detail = client.get(f"/api/v1/transactions/{complex_id}").json()
    assert c_detail["is_complex"] is True
    ro = client.put(
        f"/api/v1/transactions/{complex_id}",
        headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{c_detail["content_hash"]}"'},
        json={
            "day": "2026-12-18",
            "debit": "Expenses:Food",
            "credit": "Assets:Bank:Savings",
            "amount": "200.00",
            "currency": "CNY",
            "narration": "企图覆写",
        },
    )
    assert ro.status_code == 422
    assert ro.json()["code"] == "COMPLEX_TRANSACTION_READONLY"
    assert proj.check()["drift"] == 0
    load(root)


def test_partial_multiple_refunds_and_overlimit_guard(tmp_path):
    client, root, proj = _setup(tmp_path)

    orig = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-02",
            "debit": "Expenses:Shopping",
            "credit": "Liabilities:CreditCard",
            "amount": "300.00",
            "currency": "CNY",
            "payee": "电商平台",
            "narration": "数码配件三件",
        },
    ).json()
    orig_id = orig["result_id"]

    # Partial refund #1: defaults to original CreditCard, offsets Expenses:Shopping (NOT Income!)
    r1 = client.post(
        f"/api/v1/transactions/{orig_id}/refund",
        headers={"X-Operation-Id": str(uuid4())},
        json={"day": "2026-12-05", "amount": "100.00", "narration": "退回第一件"},
    )
    assert r1.status_code == 200
    r1_id = r1.json()["result_id"]

    # Partial refund #2: switch receiving account to Alipay
    r2 = client.post(
        f"/api/v1/transactions/{orig_id}/refund",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-08",
            "amount": "80.00",
            "received_account": "Assets:Wallet:Alipay",
            "narration": "退回第二件到支付宝",
        },
    )
    assert r2.status_code == 200
    r2_id = r2.json()["result_id"]

    # Over-limit refund #3 (100 + 80 + 150 = 330 > 300): blocked without confirm_over_limit
    over = client.post(
        f"/api/v1/transactions/{orig_id}/refund",
        headers={"X-Operation-Id": str(uuid4())},
        json={"day": "2026-12-09", "amount": "150.00"},
    )
    assert over.status_code == 422
    assert over.json()["code"] == "REFUND_EXCEEDS_ORIGINAL"
    assert over.json()["details"]["already_refunded"] == "180"

    # Check summary: expenses = 300 - 100 - 80 = 120, income = 0 (strictly offsets expense!)
    summ = client.get("/api/v1/reports/summary", params={"first": "2026-12-01", "last": "2026-12-31"}).json()
    assert summ["expenses"] == "120"
    assert summ["income"] == "0"

    # Bidirectional links in detail views
    orig_detail = client.get(f"/api/v1/transactions/{orig_id}").json()
    assert orig_detail["refund_summary"]["original_amount"] == "300"
    assert orig_detail["refund_summary"]["refunded_amount"] == "180"
    assert orig_detail["refund_summary"]["net_amount"] == "120"
    assert {r["id"] for r in orig_detail["refunds"]} == {r1_id, r2_id}

    r2_detail = client.get(f"/api/v1/transactions/{r2_id}").json()
    assert r2_detail["tx_kind"] == "refund"
    assert r2_detail["original_transaction"]["id"] == orig_id

    # Explicit confirmation allows over-limit refund
    over_ok = client.post(
        f"/api/v1/transactions/{orig_id}/refund",
        headers={"X-Operation-Id": str(uuid4())},
        json={"day": "2026-12-09", "amount": "150.00", "confirm_over_limit": True},
    )
    assert over_ok.status_code == 200
    assert proj.check()["drift"] == 0
    load(root)
