"""Exact v5 SQLite primitives. A database must be explicitly selected."""

from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, URL

from .schema import SCHEMA


def decimal_text(value: Decimal) -> str:
    if not value.is_finite():
        raise ValueError("Non-finite amount")
    if not value:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def quantize_decimal(value: Decimal, precision: int = 2) -> Decimal:
    if not value.is_finite():
        raise ValueError("Non-finite amount")
    step = Decimal(1) if precision <= 0 else Decimal(10) ** -precision
    with localcontext() as ctx:
        ctx.prec = max(96, len(value.as_tuple().digits) + abs(precision) + 8)
        return value.quantize(step, rounding=ROUND_HALF_UP)


def quantize_text(value: Decimal, precision: int = 2) -> str:
    return decimal_text(quantize_decimal(value, precision))


def scaled(value: Decimal) -> int | None:
    if not value.is_finite():
        raise ValueError("Non-finite amount")
    if not value:
        return 0
    if not -8 <= value.adjusted() <= 10:
        return None
    sign, digits, exponent = value.as_tuple()
    exact = Decimal((sign, digits, exponent + 8))
    integer = int(exact)
    if exact == integer and -(1 << 63) <= integer < (1 << 63):
        return integer
    return None


class _DecimalSum:
    def __init__(self):
        self.total = Decimal(0)

    def step(self, text):
        if text is None:
            return
        value = Decimal(text)
        with localcontext() as ctx:
            ctx.prec = (
                max(self.total.adjusted(), value.adjusted())
                - min(self.total.as_tuple().exponent, value.as_tuple().exponent)
                + 2
            )
            self.total += value

    def finalize(self):
        return decimal_text(self.total)


def _compare(left, right):
    a, b = Decimal(left), Decimal(right)
    return (a > b) - (a < b)


def open_database(path: Path) -> Engine:
    engine = create_engine(URL.create("sqlite", database=str(path.absolute())))

    @event.listens_for(engine, "connect")
    def configure(connection, _record):
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA temp_store = MEMORY")
        connection.execute("PRAGMA cache_size = -16000")
        connection.create_aggregate("_DecimalSum", 1, _DecimalSum)
        connection.create_collation("decimal_order", _compare)

    with engine.connect() as connection:
        db = connection.connection.driver_connection
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables and (
            "proj_meta" not in tables
            or db.execute("SELECT value FROM proj_meta WHERE key='schema_version'").fetchone()
            != ("5",)
        ):
            raise ValueError("Not a v5 database")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + """
            INSERT OR IGNORE INTO proj_meta VALUES ('schema_version','5'),('state','DIRTY'),('projection_version','0');
            COMMIT;
        """)
        rec_cols = {r[1] for r in db.execute("PRAGMA table_info(app_recurring_rules)").fetchall()}
        if "days_of_month_json" not in rec_cols:
            db.execute("ALTER TABLE app_recurring_rules ADD COLUMN days_of_month_json TEXT")
        if "days_of_week_json" not in rec_cols:
            db.execute("ALTER TABLE app_recurring_rules ADD COLUMN days_of_week_json TEXT")
    return engine
