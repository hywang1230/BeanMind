"""Validate an explicit, confined v5 snapshot with the public Beancount loader."""

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import data
from beancount.ops import validation

from .format import MAIN, main_text


class InvalidLedger(ValueError):
    pass


@dataclass(frozen=True)
class Snapshot:
    currency: str
    paths: tuple[str, ...]
    entries: data.Directives


def read_manifest(root: Path) -> tuple[str, tuple[str, ...]]:
    main = root / MAIN
    if root.is_symlink() or main.is_symlink() or not main.is_file():
        raise InvalidLedger("Invalid root")
    text = main.read_text(encoding="utf-8")
    match = re.search(r'^option "operating_currency" "([A-Z0-9]+)"$', text, re.M)
    paths = tuple(re.findall(r'^include "([^"\n]+)"$', text, re.M))
    try:
        if not match or text != main_text(match[1], paths):
            raise InvalidLedger("Noncanonical manifest")
    except ValueError as exc:
        raise InvalidLedger("Invalid manifest") from exc
    return match[1], paths


def load(root: Path) -> Snapshot:
    root = root.absolute()
    currency, paths = read_manifest(root)
    # Never let the recursive loader resolve extra includes, plugins or globs.
    # Use load_string to avoid reading/writing pickle files beside the ledger.
    for name in paths:
        path = root / name
        if path.resolve() != root.resolve() / name or not path.is_file():
            raise InvalidLedger("Missing or redirected shard")
        if re.search(r"^\s*(include|plugin|option)\b", path.read_text(encoding="utf-8"), re.M):
            raise InvalidLedger("Unexpected directive in shard")
    base = str(root.resolve())
    if any(char in base for char in '*?["\\\r\n'):
        raise InvalidLedger("Unsafe root")
    source = main_text(currency, paths).replace('include "', f'include "{base}/')
    entries, errors, opts = loader.load_string(
        source, extra_validations=validation.HARDCORE_VALIDATIONS
    )
    if errors or opts["operating_currency"] != [currency]:
        raise InvalidLedger("Beancount validation failed")
    commodities = {}
    for entry in entries:
        if isinstance(entry, data.Commodity):
            precision = entry.meta.get("precision")
            if (
                entry.currency in commodities
                or not isinstance(precision, Decimal)
                or precision < 0
                or precision != precision.to_integral_value()
            ):
                raise InvalidLedger("Invalid commodity definition")
            commodities[entry.currency] = precision
    if currency not in commodities:
        raise InvalidLedger("Undefined operating currency")
    return Snapshot(currency, (MAIN, *paths), entries)
