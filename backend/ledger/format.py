"""Pure v5 ledger layout. Only the coordinator may publish files."""

import json
import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from functools import lru_cache
from secrets import randbits
from time import time_ns
from uuid import UUID

from beancount.core import data
from beancount.parser import parser

MAIN = "main.beancount"
COMMODITIES = "meta/commodities.bean"
ACCOUNTS = "meta/accounts.bean"
_ROOTS = frozenset({"Assets", "Liabilities", "Equity", "Expenses", "Income"})
_GROUPS = (COMMODITIES, ACCOUNTS, "prices/", "assertions/", "transactions/")
_SHARD = re.compile(
    r"(?:(?:prices|assertions)/[0-9]{4}|transactions/[0-9]{4}/(?:0[1-9]|1[0-2]))\.bean"
)


@lru_cache(maxsize=4096)
def is_valid_account(name: str) -> bool:
    """Validate account name against Beancount 3.x's actual parser (supports Unicode leaf segments)."""
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 256
        or ":" not in name
        or name.partition(":")[0] not in _ROOTS
        or any(ch.isspace() or ord(ch) < 32 or ch in '";#' for ch in name)
    ):
        return False
    entries, errors, _ = parser.parse_string(f"2000-01-01 open {name}\n")
    return (
        not errors
        and len(entries) == 1
        and isinstance(entries[0], data.Open)
        and entries[0].account == name
    )


def uuid7() -> UUID:
    """RFC 9562: 48-bit Unix milliseconds, version 7, variant 10, 74 random bits."""
    return UUID(
        int=((time_ns() // 1_000_000) << 80)
        | (7 << 76)
        | (randbits(12) << 64)
        | (2 << 62)
        | randbits(62)
    )


def slug(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", value):
        raise ValueError("Invalid tag or link")
    return value


def month_path(day: date) -> str:
    return f"transactions/{day.year:04d}/{day.month:02d}.bean"


def main_text(currency: str, paths: Iterable[str]) -> str:
    if not re.fullmatch(r"[A-Z][A-Z0-9]{1,23}", currency):
        raise ValueError("Invalid currency")
    files = list(paths)
    if len(set(files)) != len(files) or not {COMMODITIES, ACCOUNTS} <= set(files):
        raise ValueError("Duplicate or missing shard")
    if any(name not in (COMMODITIES, ACCOUNTS) and not _SHARD.fullmatch(name) for name in files):
        raise ValueError("Invalid shard path")
    files.sort(
        key=lambda name: (next(i for i, p in enumerate(_GROUPS) if name.startswith(p)), name)
    )
    return (
        'option "title" "BeanMind Personal Ledger"\n'
        f'option "operating_currency" "{currency}"\n'
        'option "inferred_tolerance_default" "*:0.005"\n\n'
        + "".join(f'include "{name}"\n' for name in files)
    )


def skeleton(day: date, currency: str, precision: int) -> dict[str, str]:
    if type(precision) is not int or precision < 0:
        raise ValueError("Invalid precision")
    files = {
        COMMODITIES: f"2000-01-01 commodity {currency}\n  precision: {precision}\n",
        ACCOUNTS: "",
        f"prices/{day.year:04d}.bean": "",
        f"assertions/{day.year:04d}.bean": "",
        month_path(day): "",
    }
    return {MAIN: main_text(currency, files), **files}


def render_transaction(
    day: date,
    identifier: str,
    postings: list[tuple[str, Decimal, str, Decimal | None, Decimal | None, str | None, str | None]],
    narration: str = "",
    *,
    payee: str | None = None,
    flag: str = "*",
    tags: Iterable[str] = (),
    links: Iterable[str] = (),
    tx_kind: str | None = None,
    meta: dict[str, str] | None = None,
    precisions: dict[str, int] | None = None,
) -> str:
    """Render canonical Beancount v5 transaction preserving @@ total prices."""
    has_price = any(tp is not None or up is not None for _, _, _, tp, up, _, _ in postings)
    prec = precisions or {}

    def _fmt(val: Decimal, code: str) -> str:
        p = prec.get(code, 0)
        if has_price and p > 0 and -val.as_tuple().exponent < p:
            return format(val.quantize(Decimal(10) ** -p), "f")
        return format(val, "f")

    clean_payee = payee.strip() if payee and payee.strip() else None
    header = f"{day} {flag} "
    if clean_payee is not None:
        header += f"{json.dumps(clean_payee, ensure_ascii=False)} {json.dumps(narration, ensure_ascii=False)}"
    else:
        header += json.dumps(narration, ensure_ascii=False)
    for tag in sorted({slug(t) for t in tags}):
        header += f" #{tag}"
    for lk in sorted({slug(v) for v in links}):
        header += f" ^{lk}"

    lines = [header, f'  bm_id: "{identifier}"']
    if tx_kind:
        lines.append(f'  tx_kind: "{tx_kind}"')
    if meta:
        for mk, mv in meta.items():
            lines.append(f"  {mk}: {json.dumps(mv, ensure_ascii=False)}")
    for acct, amt, curr, total_price, unit_price, price_currency, pflag in postings:
        prefix = f"  {pflag} " if pflag else "  "
        line = f"{prefix}{acct} {_fmt(amt, curr)} {curr}"
        if total_price is not None and price_currency is not None:
            line += f" @@ {_fmt(total_price, price_currency)} {price_currency}"
        elif unit_price is not None and price_currency is not None:
            line += f" @ {unit_price:f} {price_currency}"
        lines.append(line)
    return "\n".join(lines) + "\n"
