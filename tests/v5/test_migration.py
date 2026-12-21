import json
import os
from pathlib import Path
import shutil
import sqlite3
from contextlib import closing

import pytest

from backend.ledger.loader_adapter import load
from scripts.migrate_v5 import migrate
from .test_format import bean_check

LEGACY_4X_DDL = """
CREATE TABLE currencies (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    symbol TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE monthly_budgets (
    id TEXT PRIMARY KEY,
    month TEXT NOT NULL,
    total_amount_text TEXT,
    currency TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE monthly_budget_items (
    id TEXT PRIMARY KEY,
    budget_id TEXT NOT NULL,
    name TEXT NOT NULL,
    account_pattern TEXT NOT NULL,
    amount_text TEXT NOT NULL,
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE recurring_rules (
    name TEXT NOT NULL,
    frequency TEXT NOT NULL,
    frequency_config TEXT NOT NULL,
    transaction_template TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE recurring_executions (
    rule_id TEXT NOT NULL,
    executed_date TEXT NOT NULL,
    transaction_id TEXT,
    status TEXT NOT NULL,
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


@pytest.fixture
def old(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(LEGACY_4X_DDL)
        db.executescript("""
            INSERT INTO currencies VALUES ('CNY','人民币','¥',1,0,'2025','2025');
            INSERT INTO monthly_budgets (id,month,created_at,updated_at) VALUES ('b','2025-01','2025','2025');
            INSERT INTO monthly_budget_items(id,budget_id,name,account_pattern,amount_text,display_order,created_at,updated_at) VALUES ('i','b','生活','Expenses:Food，Expenses:Travel','999.99',0,'2025','2025');
            INSERT INTO recurring_rules VALUES ('午餐','monthly','{"month_days":[1,15]}','{"postings":[]}','2025-01-01',NULL,1,'r','2025','2025');
            INSERT INTO recurring_executions VALUES ('r','2025-01-15','fixed-lunch-2025-01-15','SUCCESS','e','2025','2025');
        """)
    root = tmp_path / "old"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "ledger_projection", root)
    return root / "main.beancount", path, tmp_path / "new"


def test_dry_then_apply_and_verify_config(old):
    main, db, target = old
    before = {p: p.read_bytes() for p in main.parent.parent.rglob("*") if p.is_file()}
    assert migrate(*old)["mode"] == "dry-run"
    assert not target.exists()
    assert migrate(*old, apply=True)["transactions"] == 6
    assert all(p.read_bytes() == b for p, b in before.items())
    bean_check(target / "ledger")
    ids = json.loads((target / "migration-id-map.json").read_text())
    assert ids["fixed-lunch-2025-01-15"] == "fixed-lunch-2025-01-15"
    with closing(sqlite3.connect(target / "beanmind.db")) as new:
        assert (
            new.execute("SELECT transaction_id FROM app_recurring_runs").fetchone()[0]
            in ids.values()
        )
        assert json.loads(
            new.execute("SELECT account_patterns_json FROM app_monthly_budget_items").fetchone()[0]
        ) == ["Expenses:Food", "Expenses:Travel"]
        assert json.loads(new.execute("SELECT value FROM app_preferences").fetchone()[0]) == {
            "month_days": [1, 15]
        }
        assert new.execute("SELECT display_name FROM app_currencies").fetchone()[0] == "人民币"
    with pytest.raises(ValueError):
        migrate(*old, apply=True)


def test_wal_bad_source_and_in_place_rejected(old):
    main, db, target = old
    wal = Path(str(db) + "-wal")
    wal.write_bytes(b"not checkpointed")
    with pytest.raises(ValueError, match="WAL"):
        migrate(*old, apply=True)
    wal.unlink()
    with pytest.raises(ValueError):
        migrate(main, db, main.parent / "out", True)
    main.write_text('include "../outside.bean"')
    with pytest.raises(ValueError):
        migrate(*old, apply=True)
    assert not target.exists()


def test_preserve_at_total_cost_balance_and_pad(old):
    main, db, target = old
    with main.open("a") as f:
        f.write("""
2020-01-01 open Equity:Opening CNY
2020-01-01 open Assets:Stock USD
2023-01-01 pad Assets:Cash Equity:Opening
2023-01-02 balance Assets:Cash 20 CNY
2025-05-01 * "换汇"
  Assets:Broker 2 USD @@ 14.13 CNY
  Assets:Cash -14.13 CNY
2025-05-02 * "成交"
  Assets:Broker 1 USD @ 7.01 CNY
  Assets:Cash -7.01 CNY
2025-05-03 * "证券"
  Assets:Stock 1 USD {8 CNY, 2025-05-03, "lot"}
  Assets:Cash -8 CNY
""")
    migrate(*old, apply=True)
    text = (target / "ledger/transactions/2025/05.bean").read_text()
    assert "@@ 14.13 CNY" in text and "@ 7.01 CNY" in text and '"lot"' in text
    assert load(target / "ledger").currency == "CNY"


def test_template_tag_mapping_and_missing_transaction_rejected(old):
    main, db, target = old
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "UPDATE recurring_rules SET transaction_template=?",
            (json.dumps({"postings": [], "tags": ["出差", "daily"]}),),
        )
        conn.commit()
    migrate(*old, apply=True)
    with closing(sqlite3.connect(target / "beanmind.db")) as new:
        slug, label = new.execute("SELECT slug,display_name FROM app_tag_labels").fetchone()
        assert label == "出差" and slug.isascii()
        assert json.loads(
            new.execute("SELECT payload_json FROM app_recurring_rules").fetchone()[0]
        )["tags"] == [slug, "daily"]
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE recurring_executions SET transaction_id='missing'")
        conn.commit()
    with pytest.raises(KeyError):
        migrate(main, db, target.parent / "orphan", True)
    assert not (target.parent / "orphan").exists()
    res = migrate(main, db, target.parent / "orphan", True, allow_unmatched_executions=True)
    assert res["drift"] == 0 and res["projection"] == "READY"
    with closing(sqlite3.connect(target.parent / "orphan" / "beanmind.db")) as new:
        assert new.execute("SELECT transaction_id FROM app_recurring_runs").fetchone()[0] is None
        assert new.execute(
            "SELECT value FROM app_preferences WHERE key='legacy_run_tx:e'"
        ).fetchone() == ("missing",)


def test_imbalance_or_subcent_change_never_publishes(old, monkeypatch):
    import scripts.migrate_v5 as script

    base = script.convert

    def corrupt(*args):
        files, ids = base(*args)
        key = "transactions/2025/01.bean"
        files[key] = files[key].replace("50 CNY", "50.00001 CNY")
        return files, ids

    monkeypatch.setattr(script, "convert", corrupt)
    with pytest.raises(ValueError, match="financial mismatch"):
        migrate(*old, apply=True)
    assert not old[2].exists()


def test_repeated_attempts_retain_audit_and_success(old):
    _, db, target = old
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO recurring_executions VALUES ('r','2025-01-15',NULL,'FAILED','retry','2026','2026')"
        )
        conn.commit()
    migrate(*old, apply=True)
    with closing(sqlite3.connect(target / "beanmind.db")) as new:
        assert new.execute(
            "SELECT rule_id,status FROM app_recurring_runs ORDER BY id"
        ).fetchall() == [("r", "executed"), (None, "failed")]
        assert new.execute(
            "SELECT value FROM app_preferences WHERE key='legacy_run_rule:retry'"
        ).fetchone() == ("r",)


def test_bad_native_tag_rejected_before_migration(old):
    main, _, target = old
    path = main.parent / "transactions_2024.beancount"
    path.write_text(path.read_text().replace("#food", "#出差"))
    with pytest.raises(ValueError, match="invalid source"):
        migrate(*old, apply=True)
    assert not target.exists()


def test_remove_old_requires_apply_and_valid_backup(old):
    main, db, target = old
    with pytest.raises(ValueError, match="remove-old requires apply"):
        migrate(*old, remove_old=True)
    with pytest.raises(ValueError, match="backup-dir requires remove-old"):
        migrate(*old, apply=True, backup_dir=target.parent / "unused-backup")
    with pytest.raises(ValueError, match="invalid backup location"):
        migrate(
            *old,
            apply=True,
            remove_old=True,
            backup_dir=main.parent / "backup-inside-ledger",
        )
    assert main.exists() and db.exists() and not target.exists()


def test_remove_old_after_publish_keeps_unrelated_and_backup(old, tmp_path):
    main, db, target = old
    ledger_root = main.parent
    unrelated = ledger_root / "notes.txt"
    unrelated.write_text("keep-me", encoding="utf-8")
    relative_bytes = {
        p.relative_to(ledger_root): p.read_bytes()
        for p in ledger_root.rglob("*")
        if p.is_file() and p != unrelated
    }
    db_bytes = db.read_bytes()
    backup = tmp_path / "backup-old"
    result = migrate(main, db, target, apply=True, remove_old=True, backup_dir=backup)
    assert result["removed_old_files"] >= 4
    assert not main.exists() and not db.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep-me"
    bean_check(target / "ledger")
    for relative, content in relative_bytes.items():
        assert (backup / "ledger" / relative).read_bytes() == content
    assert (backup / db.name).read_bytes() == db_bytes


def test_remove_old_failure_keeps_old_and_retry_succeeds(old, monkeypatch):
    import scripts.migrate_v5 as script

    main, db, target = old
    original = script.convert

    def corrupt(*args):
        files, ids = original(*args)
        key = "transactions/2025/01.bean"
        files[key] = files[key].replace("50 CNY", "50.00001 CNY")
        return files, ids

    monkeypatch.setattr(script, "convert", corrupt)
    backup = target.parent / "retry-backup"
    with pytest.raises(ValueError, match="financial mismatch"):
        migrate(main, db, target, apply=True, remove_old=True, backup_dir=backup)
    assert main.exists() and db.exists() and not target.exists()
    assert not backup.exists()
    monkeypatch.setattr(script, "convert", original)
    result = migrate(main, db, target, apply=True, remove_old=True, backup_dir=backup)
    assert result["removed_old_files"] >= 4
    assert not main.exists() and not db.exists()
    assert target.exists() and backup.exists()


def test_remove_old_rename_failure_restores_old_data(old, monkeypatch):
    import scripts.migrate_v5 as script

    main, db, target = old
    real_replace = os.replace
    cleanup_calls = 0

    def flaky(src, dst):
        nonlocal cleanup_calls
        if ".beanmind-old-" in Path(dst).name:
            cleanup_calls += 1
            if cleanup_calls == 2:
                raise OSError("disk error")
        return real_replace(src, dst)

    monkeypatch.setattr(script.os, "replace", flaky)
    with pytest.raises(OSError, match="disk error"):
        migrate(main, db, target, apply=True, remove_old=True)
    assert main.exists() and db.exists()
    assert not list(main.parent.rglob(".*.beanmind-old-*"))
    assert not list(db.parent.glob(".*beanmind-old-*"))
    assert target.exists()
