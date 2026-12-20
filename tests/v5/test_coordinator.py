from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import skeleton, ACCOUNTS, month_path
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
