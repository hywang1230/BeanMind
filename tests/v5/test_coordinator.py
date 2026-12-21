from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import skeleton, ACCOUNTS, MAIN, main_text, month_path
from backend.ledger.loader_adapter import InvalidLedger, load
from backend.persistence.database import open_database
from backend.persistence.projection import Projection, fingerprints
from .test_format import DAY, bean_check


def initial():
    files = skeleton(DAY, "CNY", 2)
    files[ACCOUNTS] = "2026-01-01 open Assets:Cash CNY\n2026-01-01 open Expenses:Food CNY\n"
    return files


@pytest.fixture
def writer(tmp_path):
    engine = open_database(tmp_path / "v5.db")
    try:
        yield LedgerTransactionCoordinator(Projection(tmp_path / "ledger", engine))
    finally:
        engine.dispose()


def append(writer, key, day=DAY):
    return writer.append_simple(
        key, day, "Expenses:Food", "Assets:Cash", Decimal("12.30"), "CNY", "咖啡"
    )


def test_fast_and_full_equivalence(writer, monkeypatch):
    writer.initialize(uuid4(), initial())
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "rebuild", lambda: pytest.fail("should be incremental"))
        key = uuid4()
        first = append(writer, key)
        assert append(writer, key) == first
        append(writer, uuid4(), date(2027, 1, 1))
        assert writer.projection.check()["drift"] == 0

    def rows():
        with writer.engine.connect() as db:
            return db.exec_driver_sql("SELECT * FROM proj_transactions ORDER BY id").all()

    before = rows()
    assert len(before) == 2
    writer.projection.rebuild()
    assert rows() == before
    bean_check(writer.root)


def test_assertion_and_stale_snapshot_protection(writer):
    files = initial()
    files["assertions/2026.bean"] = "2026-12-20 balance Assets:Cash 0 CNY\n"
    writer.initialize(uuid4(), files)
    before = fingerprints(writer.root)
    with pytest.raises(InvalidLedger):
        append(writer, uuid4())
    assert fingerprints(writer.root) == before
    writer.replace(
        uuid4(), "account", {ACCOUNTS: files[ACCOUNTS] + "2026-12-21 close Assets:Cash\n"}, before
    )
    with pytest.raises(WriteConflict):
        writer.replace(uuid4(), "account", {ACCOUNTS: files[ACCOUNTS]}, before)
    with pytest.raises(InvalidLedger):
        append(writer, uuid4(), date(2026, 12, 21))


def test_partial_publish_recovers_at_startup(writer, monkeypatch):
    import os

    key = uuid4()
    real = os.replace

    def fail_second(src, dest):
        if dest.name == "commodities.bean":
            raise OSError("interrupt")
        real(src, dest)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_second)
        with pytest.raises(Unconfirmed):
            writer.initialize(key, initial())
    assert writer.operation(key)["state"] == "FILES_COMMITTED"
    assert (writer.root / ACCOUNTS).exists()
    with TestClient(create_app(writer.root, writer.projection)) as client:
        assert client.get(f"/api/v1/system/operations/{key}").json()["state"] == "COMPLETED"
    assert writer.projection.check()["drift"] == 0
    assert not writer.stage.exists()
    bean_check(writer.root)


@pytest.mark.parametrize(
    "stop,state", [("FILES_COMMITTED", "PREPARED"), ("COMPLETED", "PROJECTION_READY")]
)
def test_crash_before_state(writer, monkeypatch, stop, state):
    key = uuid4()
    original = writer._state

    def interrupt(op, phase):
        if phase == stop:
            raise OSError("interrupt")
        original(op, phase)

    with monkeypatch.context() as patch:
        patch.setattr(writer, "_state", interrupt)
        with pytest.raises(Unconfirmed):
            writer.initialize(key, initial())
    assert writer.operation(key)["state"] == state
    writer.recover()
    assert writer.operation(key)["state"] == ("FAILED" if state == "PREPARED" else "COMPLETED")
    assert writer.root.exists() == (state != "PREPARED")
    assert not writer.stage.exists()


def test_projection_failure_query_then_retry_recovery(writer, monkeypatch):
    writer.initialize(uuid4(), initial())
    key = uuid4()
    client = TestClient(create_app(writer.root, writer.projection))
    payload = dict(
        day=DAY.isoformat(),
        debit="Expenses:Food",
        credit="Assets:Cash",
        amount="12.30",
        currency="CNY",
        narration="咖啡",
    )

    def fail(*args):
        raise OSError("projection unavailable")

    url = "/api/v1/transactions"
    assert client.post(url, json=payload).status_code == 422
    headers = {"X-Operation-Id": str(key)}
    assert client.post(url, json={**payload, "amount": 12}, headers=headers).status_code == 422
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "append", fail)
        assert client.post(url, json=payload, headers=headers).status_code == 503
    assert writer.projection.status()["state"] == "DIRTY"
    result = client.get(f"/api/v1/system/operations/{key}").json()
    assert result["state"] == "PROJECTION_PENDING"
    assert load(writer.root).entries[-1].meta["bm_id"] == result["result_id"]
    assert client.post("/api/v1/system/projection/rebuild").status_code == 200
    assert writer.operation(key)["state"] == "COMPLETED"
    assert (writer.root / month_path(DAY)).read_text().count("bm_id:") == 1


def test_external_modification_forces_full(writer, monkeypatch):
    writer.initialize(uuid4(), initial())
    (writer.root / ACCOUNTS).write_text(initial()[ACCOUNTS] + "; edited\n")
    monkeypatch.setattr(
        writer.projection, "append", lambda *_: pytest.fail("must not be incremental")
    )
    append(writer, uuid4())
    assert writer.projection.check()["drift"] == 0


def test_never_remove_unrelated_directory(writer):
    writer.stage.mkdir()
    (writer.stage / "keep").write_text("unrelated")
    with pytest.raises(WriteConflict):
        writer.recover()
    assert (writer.stage / "keep").read_text() == "unrelated"


def test_historical_pad_and_unrelated_cost_do_not_block_l1_fast_path(writer, monkeypatch):
    files = skeleton(date(2025, 1, 1), "CNY", 2)
    files["meta/commodities.bean"] += "2000-01-01 commodity USD\n  precision: 2\n"
    files[ACCOUNTS] = (
        "2025-01-01 open Assets:Cash CNY\n"
        "2025-01-01 open Assets:Stock USD\n"
        "2025-01-01 open Expenses:Food CNY\n"
        "2025-01-01 open Equity:Opening\n"
    )
    files["assertions/2025.bean"] = (
        "2025-06-01 pad Assets:Cash Equity:Opening\n"
        "2025-06-02 balance Assets:Cash 100.00 CNY\n"
    )
    files[month_path(date(2025, 7, 1))] = (
        '2025-07-01 * "买入"\n'
        '  bm_id: "lot-1"\n'
        "  Assets:Stock 2 USD {7.00 CNY}\n"
        "  Assets:Cash -14.00 CNY\n"
    )
    files[MAIN] = main_text("CNY", set(files) - {MAIN})
    writer.initialize(uuid4(), files)

    def snapshot_rows():
        with writer.engine.connect() as db:
            txs = db.exec_driver_sql("SELECT * FROM proj_transactions ORDER BY id").all()
            postings = db.exec_driver_sql(
                "SELECT transaction_id,seq,account,amount_dec,currency,cost_dec,price_dec,total_price_dec,price_currency "
                "FROM proj_postings ORDER BY transaction_id,seq"
            ).all()
            return txs, postings

    # 1. Ordinary transaction after historical pad & unrelated to cost-lot account -> L1 append
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "rebuild", lambda *a, **kw: pytest.fail("should use L1 append"))
        res = append(writer, uuid4(), DAY)
        assert res["state"] == "COMPLETED"
    l1_rows = snapshot_rows()
    writer.projection.rebuild()
    assert snapshot_rows() == l1_rows

    # 2. Backdated transaction BEFORE historical pad -> must fall back to full rebuild
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "append", lambda *a, **kw: pytest.fail("must not use L1 before pad"))
        res_back = append(writer, uuid4(), date(2025, 5, 1))
        assert res_back["state"] == "COMPLETED"

    # 3. Transaction touching the cost-lot account -> must fall back to full rebuild
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "append", lambda *a, **kw: pytest.fail("must not use L1 on cost account"))
        res_cost = writer.append_transaction(
            uuid4(),
            date(2026, 12, 20),
            [
                {"account": "Assets:Stock", "amount": Decimal("1"), "currency": "USD", "total_price": Decimal("7.20"), "price_currency": "CNY"},
                {"account": "Assets:Cash", "amount": Decimal("-7.20"), "currency": "CNY"},
            ],
            "加仓",
        )
        assert res_cost["state"] == "COMPLETED"
    assert writer.projection.check()["drift"] == 0
    bean_check(writer.root)


def test_cross_currency_and_split_use_l1_and_match_full_rebuild(writer, monkeypatch):
    files = initial()
    files["meta/commodities.bean"] += "2000-01-01 commodity USD\n  precision: 2\n"
    files[ACCOUNTS] += "2026-01-01 open Assets:BankUSD USD\n2026-01-01 open Expenses:Fees CNY\n"
    writer.initialize(uuid4(), files)

    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "rebuild", lambda *a, **kw: pytest.fail("should use L1 for @@ transfer"))
        res = writer.append_transaction(
            uuid4(),
            DAY,
            [
                {"account": "Assets:BankUSD", "amount": Decimal("100.00"), "currency": "USD", "total_price": Decimal("720.00"), "price_currency": "CNY"},
                {"account": "Expenses:Fees", "amount": Decimal("15.00"), "currency": "CNY"},
                {"account": "Assets:Cash", "amount": Decimal("-735.00"), "currency": "CNY"},
            ],
            "跨境汇款",
            tx_kind="transfer",
        )
        assert res["state"] == "COMPLETED"

    with writer.engine.connect() as db:
        l1_postings = db.exec_driver_sql(
            "SELECT transaction_id,seq,account,amount_dec,currency,price_dec,total_price_dec,price_currency "
            "FROM proj_postings ORDER BY transaction_id,seq"
        ).all()
    assert any(row[6] == "720" and row[7] == "CNY" for row in l1_postings)

    writer.projection.rebuild()
    with writer.engine.connect() as db:
        full_postings = db.exec_driver_sql(
            "SELECT transaction_id,seq,account,amount_dec,currency,price_dec,total_price_dec,price_currency "
            "FROM proj_postings ORDER BY transaction_id,seq"
        ).all()
    assert full_postings == l1_postings
    assert writer.projection.check()["drift"] == 0
    bean_check(writer.root)


def test_l2_shard_incremental_update_delete_flag_match_full_rebuild(writer, monkeypatch):
    files = initial()
    files["assertions/2025.bean"] = (
        "2025-06-01 pad Assets:Cash Equity:Opening\n"
        "2025-06-02 balance Assets:Cash 100.00 CNY\n"
    )
    files[ACCOUNTS] += "2025-01-01 open Equity:Opening\n"
    files[ACCOUNTS] = files[ACCOUNTS].replace("2026-01-01", "2025-01-01")
    files[MAIN] = main_text("CNY", set(files) - {MAIN})
    writer.initialize(uuid4(), files)

    client = TestClient(create_app(writer.root, writer.projection))
    created = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": "2026-12-19",
            "tx_kind": "expense",
            "debit": "Expenses:Food",
            "credit": "Assets:Cash",
            "amount": "25.00",
            "currency": "CNY",
            "narration": "午饭",
        },
    ).json()
    tx_id = created["result_id"]

    def snapshot_rows():
        with writer.engine.connect() as db:
            txs = db.exec_driver_sql("SELECT * FROM proj_transactions ORDER BY id").all()
            postings = db.exec_driver_sql(
                "SELECT transaction_id,seq,account,amount_dec,currency FROM proj_postings ORDER BY transaction_id,seq"
            ).all()
            return txs, postings

    # PUT same-month update + PATCH flag + PUT cross-month move + DELETE should all use L2 shard incremental
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "rebuild", lambda *a, **kw: pytest.fail("should use L2 shard incremental"))

        etag = client.get(f"/api/v1/transactions/{tx_id}").json()["content_hash"]
        res_put = client.put(
            f"/api/v1/transactions/{tx_id}",
            headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag}"'},
            json={
                "day": "2026-12-19",
                "tx_kind": "expense",
                "debit": "Expenses:Food",
                "credit": "Assets:Cash",
                "amount": "30.50",
                "currency": "CNY",
                "narration": "午饭改价",
            },
        )
        assert res_put.status_code == 200 and res_put.json()["state"] == "COMPLETED"

        etag2 = client.get(f"/api/v1/transactions/{tx_id}").json()["content_hash"]
        res_flag = client.patch(
            f"/api/v1/transactions/{tx_id}/flag",
            headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag2}"'},
            json={"flag": "!"},
        )
        assert res_flag.status_code == 200 and res_flag.json()["state"] == "COMPLETED"

        # Cross-month move (creates transactions/2027/01.bean and updates main.beancount)
        etag3 = client.get(f"/api/v1/transactions/{tx_id}").json()["content_hash"]
        res_move = client.put(
            f"/api/v1/transactions/{tx_id}",
            headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag3}"'},
            json={
                "day": "2027-01-05",
                "tx_kind": "expense",
                "debit": "Expenses:Food",
                "credit": "Assets:Cash",
                "amount": "30.50",
                "currency": "CNY",
                "narration": "跨月移动",
            },
        )
        assert res_move.status_code == 200 and res_move.json()["state"] == "COMPLETED"

    moved_rows = snapshot_rows()
    writer.projection.rebuild()
    assert snapshot_rows() == moved_rows

    # Delete the only transaction in 2027/01.bean via L2
    with monkeypatch.context() as patch:
        patch.setattr(writer.projection, "rebuild", lambda *a, **kw: pytest.fail("should use L2 on delete"))
        etag4 = client.get(f"/api/v1/transactions/{tx_id}").json()["content_hash"]
        res_del = client.delete(
            f"/api/v1/transactions/{tx_id}",
            headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag4}"'},
        )
        assert res_del.status_code == 200 and res_del.json()["state"] == "COMPLETED"

    deleted_rows = snapshot_rows()
    writer.projection.rebuild()
    assert snapshot_rows() == deleted_rows
    assert client.get(f"/api/v1/transactions/{tx_id}").status_code == 404
    assert writer.projection.check()["drift"] == 0
    bean_check(writer.root)


def test_committed_marker_recovers_if_sqlite_loses_wal_tail(writer, monkeypatch):
    writer.initialize(uuid4(), initial())
    key = uuid4()

    def interrupt_publish(_manifest):
        raise OSError("power loss after committed marker")

    with monkeypatch.context() as patch:
        patch.setattr(writer, "_publish", interrupt_publish)
        with pytest.raises(Unconfirmed):
            append(writer, key, date(2027, 1, 5))

    # Simulate SQLite WAL tail loss: remove the uncommitted operation row so DB shows no pending op
    with writer.engine.begin() as db:
        db.exec_driver_sql("DELETE FROM app_write_operations WHERE operation_id=?", (str(key),))
        db.exec_driver_sql("UPDATE proj_meta SET value='READY' WHERE key='state'")
    assert (writer.stage / "committed").is_file()

    # Recovery must roll forward using stage/committed + manifest.json
    writer.recover()
    op = writer.operation(key)
    assert op is not None and op["state"] == "COMPLETED"
    assert not writer.stage.exists()
    assert writer.projection.check()["drift"] == 0
    assert load(writer.root).entries[-1].meta["bm_id"] == op["result_id"]
    bean_check(writer.root)


def test_single_file_atomic_commit_uses_only_two_fsyncs(writer, monkeypatch):
    import os

    writer.initialize(uuid4(), initial())
    # First tx creates transactions/2026/12.bean (2 files: shard + main.beancount)
    first = append(writer, uuid4(), DAY)
    assert first["state"] == "COMPLETED"

    client = TestClient(create_app(writer.root, writer.projection))
    orig_fsync = os.fsync
    calls = 0

    def count_fsync(fd):
        nonlocal calls
        calls += 1
        return orig_fsync(fd)

    monkeypatch.setattr(os, "fsync", count_fsync)

    # Subsequent POST to existing monthly shard -> exactly 2 fsyncs (tmp file + parent dir)
    calls = 0
    r_post = client.post(
        "/api/v1/transactions",
        headers={"X-Operation-Id": str(uuid4())},
        json={
            "day": DAY.isoformat(),
            "tx_kind": "expense",
            "debit": "Expenses:Food",
            "credit": "Assets:Cash",
            "amount": "18.80",
            "currency": "CNY",
            "narration": "二笔快存",
        },
    )
    assert r_post.status_code == 200 and r_post.json()["state"] == "COMPLETED"
    assert calls == 2
    assert not writer.stage.exists()
    tx_id = r_post.json()["result_id"]

    # Same-month PUT -> exactly 2 fsyncs
    etag = client.get(f"/api/v1/transactions/{tx_id}").json()["content_hash"]
    calls = 0
    r_put = client.put(
        f"/api/v1/transactions/{tx_id}",
        headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag}"'},
        json={
            "day": DAY.isoformat(),
            "tx_kind": "expense",
            "debit": "Expenses:Food",
            "credit": "Assets:Cash",
            "amount": "19.90",
            "currency": "CNY",
            "narration": "二笔改价",
        },
    )
    assert r_put.status_code == 200 and r_put.json()["state"] == "COMPLETED"
    assert calls == 2

    # Same-month DELETE -> exactly 2 fsyncs
    etag2 = client.get(f"/api/v1/transactions/{tx_id}").json()["content_hash"]
    calls = 0
    r_del = client.delete(
        f"/api/v1/transactions/{tx_id}",
        headers={"X-Operation-Id": str(uuid4()), "If-Match": f'"{etag2}"'},
    )
    assert r_del.status_code == 200 and r_del.json()["state"] == "COMPLETED"
    assert calls == 2

    # Ensure zero orphan .tmp files remain
    assert list((writer.root / "transactions/2026").glob("*.tmp")) == []
    assert writer.projection.check()["drift"] == 0
    bean_check(writer.root)


def test_single_file_crash_before_and_after_replace_recovery(writer, monkeypatch):
    import os

    writer.initialize(uuid4(), initial())
    assert append(writer, uuid4(), DAY)["state"] == "COMPLETED"
    shard = writer.root / month_path(DAY)
    before_bytes = shard.read_bytes()

    # Case A: crash right before os.replace (after FILES_COMMITTED) -> rolls back to FAILED cleanly
    key_before = uuid4()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("crash before replace")))
        with pytest.raises(Unconfirmed):
            append(writer, key_before, DAY)
    assert writer.operation(key_before)["state"] == "FILES_COMMITTED"
    assert shard.read_bytes() == before_bytes
    writer.recover()
    assert writer.operation(key_before)["state"] == "FAILED"
    assert writer.projection.status()["state"] == "READY"
    assert list(shard.parent.glob("*.tmp")) == []

    # Case B: crash right after os.replace (before PROJECTION_PENDING) -> rolls forward to COMPLETED
    key_after = uuid4()
    orig_state = writer._state

    def fail_projection_pending(op, phase):
        if phase == "PROJECTION_PENDING":
            raise OSError("crash after replace")
        orig_state(op, phase)

    with monkeypatch.context() as patch:
        patch.setattr(writer, "_state", fail_projection_pending)
        with pytest.raises(Unconfirmed):
            append(writer, key_after, DAY)
    assert writer.operation(key_after)["state"] == "FILES_COMMITTED"
    assert shard.read_bytes() != before_bytes
    writer.recover()
    op_after = writer.operation(key_after)
    assert op_after["state"] == "COMPLETED"
    assert writer.projection.check()["drift"] == 0
    assert load(writer.root).entries[-1].meta["bm_id"] == op_after["result_id"]
    bean_check(writer.root)
