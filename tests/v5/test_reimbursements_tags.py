"""P3-01 backend tests: dynamic link-derived reimbursements/AA & ASCII slug + Chinese label tags/projects."""

from hashlib import sha256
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
                    {"key": "bank", "alias": "工资卡", "balance": "10000.00"},
                    {"key": "credit", "alias": "信用卡", "balance": "0.00"},
                    {"key": "food", "alias": "餐饮"},
                    {"key": "transport", "alias": "交通"},
                ],
            },
        ).status_code
        == 200
    )
    acc = root / "meta" / "accounts.bean"
    acc.write_text(
        acc.read_text(encoding="utf-8")
        + '\n2020-01-01 open Assets:Receivables:Company\n  alias: "公司报销"\n  kind: "receivable"\n',
        encoding="utf-8",
    )
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200
    return client, root, proj


def test_reimbursement_aa_partial_settlement_and_immutable_history(tmp_path):
    client, root, proj = _setup(tmp_path)

    # 1. AA Advance in Nov 2026: 1000 company reimbursable + 200 self food = 1200 credit card
    adv = client.post(
        "/api/v1/reimbursements/advance",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-11-15",
            "receivable_account": "Assets:Receivables:Company",
            "funding_account": "Liabilities:CreditCard",
            "reimbursable_amount": "1000",
            "currency": "CNY",
            "self_amount": "200",
            "self_category": "Expenses:Food",
            "payee": "携程",
            "narration": "杭州出差",
        },
    )
    assert adv.status_code == 200
    nov_file = root / "transactions" / "2026" / "11.bean"
    nov_hash_before = sha256(nov_file.read_bytes()).hexdigest()

    reimbs = client.get("/api/v1/reimbursements").json()["items"]
    assert len(reimbs) == 1
    link = reimbs[0]["link"]
    assert reimbs[0]["status"] == "open"
    assert reimbs[0]["remaining_amount"] == "1000"

    # 2. Partial recovery (600) in Dec 2026 -> status=partial, remaining=400, Nov file UNTOUCHED!
    s1 = client.post(
        "/api/v1/reimbursements/settle",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "link": link,
            "day": "2026-12-05",
            "received_account": "Assets:Bank:Savings",
            "recovered_amount": "600",
            "narration": "首笔回款",
        },
    )
    assert s1.status_code == 200
    assert sha256(nov_file.read_bytes()).hexdigest() == nov_hash_before

    item = client.get("/api/v1/reimbursements").json()["items"][0]
    assert item["status"] == "partial"
    assert item["recovered_amount"] == "600"
    assert item["remaining_amount"] == "400"

    # 3. Over-settlement rejected (500 > 400)
    over = client.post(
        "/api/v1/reimbursements/settle",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "link": link,
            "day": "2026-12-10",
            "received_account": "Assets:Bank:Savings",
            "recovered_amount": "500",
        },
    )
    assert over.status_code == 422

    # 4. Final settlement: 200 recovered + 200 absorbed as personal expense -> status=settled, remaining=0
    s2 = client.post(
        "/api/v1/reimbursements/settle",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "link": link,
            "day": "2026-12-12",
            "received_account": "Assets:Bank:Savings",
            "recovered_amount": "200",
            "expense_account": "Expenses:Food",
            "absorbed_amount": "200",
            "narration": "尾款与超标自付",
        },
    )
    assert s2.status_code == 200
    s2_id = s2.json()["result_id"]
    item2 = client.get("/api/v1/reimbursements").json()["items"][0]
    assert item2["status"] == "settled"
    assert item2["recovered_amount"] == "800"
    assert item2["absorbed_amount"] == "200"
    assert item2["remaining_amount"] == "0"
    assert sha256(nov_file.read_bytes()).hexdigest() == nov_hash_before

    # 5. Deleting settlement #2 automatically restores status=partial & remaining=400!
    s2_detail = client.get(f"/api/v1/transactions/{s2_id}").json()
    assert (
        client.delete(
            f"/api/v1/transactions/{s2_id}",
            headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{s2_detail["content_hash"]}"'},
        ).status_code
        == 200
    )
    item3 = client.get("/api/v1/reimbursements").json()["items"][0]
    assert item3["status"] == "partial"
    assert item3["remaining_amount"] == "400"
    assert proj.check()["drift"] == 0
    load(root)


def test_tags_and_projects_chinese_mapping_and_ascii_compliance(tmp_path):
    client, root, proj = _setup(tmp_path)

    t1 = client.post("/api/v1/tags", json={"kind": "tag", "display_name": "出差"})
    assert t1.status_code == 200
    tag_slug = t1.json()["slug"]
    assert tag_slug.isascii()

    p1 = client.post("/api/v1/tags", json={"kind": "link", "display_name": "日本旅行"})
    assert p1.status_code == 200
    proj_slug = p1.json()["slug"]
    assert proj_slug.isascii()

    # Record transactions using generated ASCII slugs
    for amt, narr in [("320", "机票"), ("180", "拉面")]:
        assert (
            client.post(
                "/api/v1/transactions",
                headers={"X-Operation-Id": str(uuid4())},
                json={
                    "day": "2026-12-10",
                    "debit": "Expenses:Food",
                    "credit": "Assets:Bank:Savings",
                    "amount": amt,
                    "currency": "CNY",
                    "narration": narr,
                    "tags": [tag_slug],
                    "links": [proj_slug],
                },
            ).status_code
            == 200
        )

    # Native Beancount loader passes with 0 syntax errors
    load(root)

    tags_list = client.get("/api/v1/tags", params={"kind": "tag"}).json()["items"]
    found_tag = next(i for i in tags_list if i["slug"] == tag_slug)
    assert found_tag["display_name"] == "出差"
    assert found_tag["tx_count"] == 2
    assert found_tag["expenses"] == "500"

    proj_sum = client.get(f"/api/v1/tags/link/{proj_slug}/summary").json()
    assert proj_sum["display_name"] == "日本旅行"
    assert proj_sum["expenses"] == "500"
    assert len(proj_sum["transactions"]) == 2
    assert proj.check()["drift"] == 0
