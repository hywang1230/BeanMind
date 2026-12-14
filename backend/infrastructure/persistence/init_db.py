"""创建当前版本需要的 SQLite 表；不创建默认用户。"""

from pathlib import Path

from sqlalchemy import create_engine, inspect

from backend.infrastructure.persistence.db.models import Base


def init_database(db_path: str = "data/beanmind.db") -> None:
    database = Path(db_path)
    database.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{database}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            columns = inspect(connection).get_columns("ledger_postings")
            if not any(column["name"] == "total_price_text" for column in columns):
                connection.exec_driver_sql("ALTER TABLE ledger_postings ADD COLUMN total_price_text TEXT")
                # 旧投影中的单价无法区分 @ 和 @@，由启动时的 ensure_current 从账本重建。
                connection.exec_driver_sql("UPDATE ledger_index_files SET status = 'DIRTY'")
    finally:
        engine.dispose()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Initialize BeanMind database")
    parser.add_argument("--db-path", default="data/beanmind.db")
    init_database(parser.parse_args().db_path)
