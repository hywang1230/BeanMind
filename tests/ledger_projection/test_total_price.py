"""以临时账本核对历史 @@ 源分录和旧版投影升级。"""
from decimal import Decimal

from backend.infrastructure.persistence.db.models import LedgerPosting, LedgerTransaction
from backend.infrastructure.persistence.init_db import init_database
from backend.infrastructure.persistence.ledger_projection import LedgerProjectionService, _posting_weight


def test_refresh_misclassified_exchange_without_source_change(core_ledger_path, db_session):
    source = core_ledger_path.with_name("transactions.beancount")
    with source.open("a", encoding="utf-8") as ledger:
        ledger.write('''
2025-06-01 * "换汇"
  id: "exchange-fee"
  Expenses:Food   2 CNY
  Assets:Broker   3 USD @@ 10.00 CNY
  Assets:Cash   -12 CNY
''')
    original = source.read_bytes()
    projection = LedgerProjectionService(db_session, core_ledger_path)
    projection.full_rebuild()
    db_session.get(LedgerTransaction, "exchange-fee").transaction_type = "expense"
    db_session.commit()
    projection.ensure_current()
    assert db_session.get(LedgerTransaction, "exchange-fee").transaction_type == "transfer"
    assert source.read_bytes() == original


def test_total_price_upgrade_and_rebuild(core_ledger_path, db_session):
    source = core_ledger_path.with_name("transactions.beancount")
    with source.open("a", encoding="utf-8") as ledger:
        ledger.write('''
2025-06-01 * "手写总价"
  id: "historical-total"
  Assets:Broker  -3 USD @@ 10.0000 CNY ; 总价
  Assets:Cash    10.0000 CNY

2025-06-02 * "手写单价"
  id: "historical-unit"
  Assets:Broker   3 USD @ 7.25 CNY ; @@ 10.00 CNY
  Assets:Cash    -21.75 CNY
''')
    original = source.read_bytes()
    projection = LedgerProjectionService(db_session, core_ledger_path)
    projection.full_rebuild()
    engine = db_session.get_bind()
    db_session.commit()
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE ledger_postings DROP COLUMN total_price_text")
    init_database(engine.url.database)
    assert projection.status()["status"] == "DIRTY"
    projection.ensure_current()
    init_database(engine.url.database)
    assert projection.status()["status"] == "READY"
    rows = db_session.query(LedgerPosting).filter_by(sequence=0)
    total = rows.filter_by(transaction_id="historical-total").one()
    assert total.price_text is None and total.total_price_text == "10.0000"
    assert _posting_weight(total) == (Decimal("-10.0000"), "CNY")
    unit = rows.filter_by(transaction_id="historical-unit").one()
    assert unit.price_text == "7.25" and unit.total_price_text is None
    assert source.read_bytes() == original
