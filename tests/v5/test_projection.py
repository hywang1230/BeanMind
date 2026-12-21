from decimal import Decimal
import os
import sqlite3

from fastapi.testclient import TestClient
import pytest

from backend.api.v5 import create_app
from backend.ledger.format import skeleton, month_path, COMMODITIES, ACCOUNTS
from backend.persistence.database import open_database, scaled
from backend.persistence.projection import Projection, RebuildFailed
from .test_format import DAY, write_fixture

PREFIX = "/api/v1/system/projection/"


@pytest.fixture
def projection(tmp_path):
    root = tmp_path / "ledger"
    files = skeleton(DAY, "CNY", 2)
    files[COMMODITIES] += "2000-01-01 commodity USD\n  precision: 2\n"
    files[ACCOUNTS] = """2026-01-01 open Assets:Cash CNY
  alias: "现金"
2026-01-01 open Assets:Bank USD
2026-01-01 open Expenses:Food CNY
2026-12-25 close Expenses:Food
"""
    files[month_path(DAY)] = """2026-12-19 ! "SHOP" "午餐" #daily ^trip
  bm_id: "one"
  bm_recurring_rule: "rent"
  bm_scheduled_date: "2026-12-19"
  Assets:Cash -10.20 CNY
  Expenses:Food 10.20 CNY

2026-12-20 * "换汇"
  id: "two"
  Assets:Cash -30.00 CNY @@ 4.00 USD
  Assets:Bank 4.00 USD
"""
    files["prices/2026.bean"] = "2026-12-19 price USD 7.5 CNY\n"
    files["assertions/2026.bean"] = "2026-12-21 balance Assets:Bank 4 USD\n"
    write_fixture(root, files)
    engine = open_database(tmp_path / "test.db")
    try:
        yield Projection(root, engine)
    finally:
        engine.dispose()


def test_schema_and_exact_aggregation(projection):
    with projection.engine.begin() as db:
        sql = db.exec_driver_sql
        assert sql("PRAGMA journal_mode").scalar() == "wal"
        assert sql("PRAGMA foreign_keys").scalar() == 1
        assert (
            sql(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name GLOB 'proj_*'"
            ).scalar()
            == 10
        )
        assert (
            sql(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name GLOB 'app_*'"
            ).scalar()
            == 9
        )
        sql("CREATE TEMP TABLE amounts(a TEXT)")
        big = "999999999999999999999999999999999999"
        sql(
            "INSERT INTO amounts VALUES (?)",
            [(big,), ("0.000000001",), ("-" + big,), ("10",), ("2",)],
        )
        assert sql("SELECT _DecimalSum(a) FROM amounts").scalar() == "12.000000001"
        assert sql("SELECT a FROM amounts ORDER BY a COLLATE decimal_order").scalars().all() == [
            "-" + big,
            "0.000000001",
            "2",
            "10",
            big,
        ]
        sql(
            "INSERT INTO app_recurring_rules(id,name,mode,tx_kind,payload_json,frequency,start_date,created_at,updated_at) VALUES ('r','test','auto','income','{}','monthly','2026-01-01','','')"
        )
        sql(
            "INSERT INTO app_recurring_runs(id,rule_id,rule_name_snap,scheduled_date,status) VALUES ('1','r','test','2026-01-01','executed')"
        )
        sql("DELETE FROM app_recurring_rules")
        assert sql("SELECT rule_id,rule_name_snap FROM app_recurring_runs").one() == (None, "test")


@pytest.mark.parametrize(
    "value,expected",
    [
        ("0.1", 10000000),
        ("0.000000001", None),
        ("0.0000000100", 1),
        ("92233720368.54775807", 2**63 - 1),
        ("92233720368.54775808", None),
        ("-92233720368.54775808", -(2**63)),
        ("1.000000000000000000000000000000000001", None),
    ],
)
def test_exact_sort_key(value, expected):
    assert scaled(Decimal(value)) == expected


def test_projection_full_rebuild(projection):
    with projection.engine.begin() as db:
        db.exec_driver_sql("INSERT INTO app_tag_labels VALUES ('tag','daily','日常',NULL,'')")
    assert projection.rebuild() == dict(
        state="READY", projection_version=1, operating_currency="CNY"
    )
    projection.rebuild()
    assert projection.check()["drift"] == 0
    with projection.engine.connect() as db:
        sql = db.exec_driver_sql
        assert sql("SELECT count(*) FROM proj_files").scalar() == 6
        assert sql("SELECT count(*) FROM proj_postings").scalar() == 4
        assert (
            sql(
                "SELECT count(*) FROM proj_transactions WHERE search_text LIKE '%日常%' AND search_text LIKE '%现金%' AND search_text LIKE '%shop%'"
            ).scalar()
            == 1
        )
        assert sql(
            "SELECT flag,tx_kind,source_lineno,source_endline,recurring_rule_id,scheduled_date FROM proj_transactions WHERE id='one'"
        ).one() == ("!", "expense", 1, 6, "rent", "2026-12-19")
        assert sql(
            "SELECT price_dec,total_price_dec,price_currency FROM proj_postings WHERE transaction_id='two' AND seq=0"
        ).one() == (None, "4", "USD")
        assert sql("SELECT rate_dec FROM proj_prices").scalar() == "7.5"
        assert sql("SELECT amount_dec FROM proj_assertions").scalar() == "4"
        assert (
            sql("SELECT close_date FROM proj_accounts WHERE name='Expenses:Food'").scalar()
            == "2026-12-25"
        )
        assert sql("SELECT * FROM proj_links").one() == ("one", "trip")
        assert sql("SELECT * FROM proj_tags").one() == ("one", "daily")


def test_sha_drift_and_atomic_failure(projection):
    client = TestClient(create_app(projection.root, projection))
    assert client.post(PREFIX + "rebuild").status_code == 200
    tx = projection.root / month_path(DAY)
    original = tx.read_text()
    stat = tx.stat()
    tx.write_text(original.replace('"two"', '"one"'))
    os.utime(tx, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert client.get(PREFIX + "check").json()["drift"] == 1
    assert client.post(PREFIX + "rebuild").status_code == 503
    assert client.get(PREFIX + "status").json()["state"] == "DIRTY"
    with projection.engine.connect() as db:
        assert db.exec_driver_sql(
            "SELECT id FROM proj_transactions ORDER BY id"
        ).scalars().all() == ["one", "two"]
    assert projection.status()["projection_version"] == 1
    tx.write_text(original)
    assert projection.rebuild()["projection_version"] == 2
    assert projection.check()["drift"] == 0


def test_missing_id_blocks_rebuild(projection):
    tx = projection.root / month_path(DAY)
    tx.write_text(tx.read_text().replace('  id: "two"\n', ""))
    with pytest.raises(RebuildFailed):
        projection.rebuild()
    assert projection.status()["state"] == "DIRTY"


def test_existing_database_untouched(tmp_path):
    path = tmp_path / "existing.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE unrelated(id TEXT)")
    db.close()
    before = path.read_bytes()
    with pytest.raises(ValueError):
        open_database(path)
    assert path.read_bytes() == before


def test_cost_lot_and_pad_are_readonly(projection):
    root = projection.root
    (root / ACCOUNTS).write_text(
        "2026-01-01 open Assets:Cash CNY\n2026-01-01 open Assets:Stock USD\n2026-01-01 open Equity:Opening CNY\n"
    )
    (root / "assertions/2026.bean").write_text(
        "2026-12-01 pad Assets:Cash Equity:Opening\n2026-12-02 balance Assets:Cash 20 CNY\n"
    )
    (root / month_path(DAY)).write_text(
        '2026-12-19 * "买入"\n  bm_id: "buy"\n  Assets:Stock 2 USD {5 CNY}\n  Assets:Cash -10 CNY\n'
    )
    projection.rebuild()
    with projection.engine.connect() as db:
        assert db.exec_driver_sql("SELECT sum(is_complex) FROM proj_transactions").scalar() == 2
        assert db.exec_driver_sql("SELECT has_pad FROM proj_assertions").scalar() == 1
        assert db.exec_driver_sql(
            "SELECT cost_dec,cost_currency FROM proj_postings WHERE cost_dec IS NOT NULL"
        ).one() == ("5", "CNY")
