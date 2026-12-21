from datetime import date
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from backend.api.v5 import create_app
from backend.ledger.format import (
    ACCOUNTS,
    COMMODITIES,
    MAIN,
    main_text,
    month_path,
    skeleton,
    slug,
    uuid7,
)
from backend.ledger.loader_adapter import InvalidLedger, load

DAY = date(2026, 12, 19)
URL = "/api/v1/system/bootstrap-status"


def write_fixture(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def bean_check(root):
    subprocess.run(
        [str(Path(sys.executable).with_name("bean-check")), "-C", str(root / MAIN)], check=True
    )


def test_bootstrap_states_and_native_check(tmp_path):
    root = tmp_path / "ledger"
    client = TestClient(create_app(root))
    assert client.get(URL).json()["state"] == "empty"
    assert not root.exists()
    files = skeleton(DAY, "JPY", 0)
    write_fixture(root, files)
    bean_check(root)
    assert client.get(URL).json() == dict(
        state="initialized",
        operating_currency="JPY",
        files=list(files),
        account_count=0,
        transaction_count=0,
    )
    files[ACCOUNTS] = "2026-01-01 open Assets:Cash JPY\n2026-01-01 open Expenses:Travel JPY\n"
    key = uuid7()
    assert key.int >> 76 & 15 == 7 and key.int >> 62 & 3 == 2
    files[month_path(DAY)] = (
        f'2026-12-19 * "交通" #{slug("business-trip")} ^{slug("japan-2026")}\n'
        f'  bm_id: "{key}"\n  Assets:Cash -120 JPY\n  Expenses:Travel 120 JPY\n'
    )
    write_fixture(root, files)
    (root / "prices/backup.bean").write_text("invalid")
    bean_check(root)
    assert load(root).entries[-1].meta["bm_id"] == str(key)
    assert client.get(URL).json() == dict(
        state="active",
        operating_currency="JPY",
        files=list(files),
        account_count=2,
        transaction_count=1,
    )


@pytest.mark.parametrize(
    "name", ["../test.bean", "prices/*.bean", "transactions/2025/13.bean", ACCOUNTS]
)
def test_reject_invalid_includes(name):
    with pytest.raises(ValueError):
        main_text("CNY", [COMMODITIES, ACCOUNTS, name])


def test_sort_and_injection():
    files = [ACCOUNTS, "prices/2027.bean", "prices/2025.bean", COMMODITIES]
    assert main_text("USD", files) == main_text("USD", reversed(files))
    with pytest.raises(ValueError):
        slug("出差")
    with pytest.raises(ValueError):
        skeleton(DAY, 'CNY"\n', 2)
    with pytest.raises(ValueError):
        skeleton(DAY, "CNY", -1)


@pytest.mark.parametrize(
    "name,text",
    [
        (MAIN, 'include "../other.bean"'),
        (ACCOUNTS, 'plugin "unexpected"'),
        (COMMODITIES, "2000-01-01 commodity CNY\n  precision: -2"),
        (ACCOUNTS, 'include "*.bean"'),
        (ACCOUNTS, "bad syntax"),
    ],
)
def test_fail_closed_and_no_path_leak(tmp_path, name, text):
    files = skeleton(DAY, "CNY", 2)
    files[name] = text
    write_fixture(tmp_path, files)
    with pytest.raises(InvalidLedger):
        load(tmp_path)
    response = TestClient(create_app(tmp_path)).get(URL)
    assert response.status_code == 409 and response.json() == {"code": "LEDGER_INVALID"}


def test_symlink_and_partial_root(tmp_path):
    root = tmp_path / "ledger"
    write_fixture(root, skeleton(DAY, "USD", 2))
    (root / ACCOUNTS).rename(tmp_path / "external")
    (root / ACCOUNTS).symlink_to(tmp_path / "external")
    with pytest.raises(InvalidLedger):
        load(root)
    (root / MAIN).unlink()
    assert TestClient(create_app(root)).get(URL).status_code == 409
