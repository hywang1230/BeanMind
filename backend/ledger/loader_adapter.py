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


def _load_entries(currency: str, paths: tuple[str, ...], resolve_file) -> Snapshot:
    include_lines: list[str] = []
    for name in paths:
        path = resolve_file(name)
        if not path.is_file():
            raise InvalidLedger("Missing or redirected shard")
        if re.search(r"^\s*(include|plugin|option)\b", path.read_text(encoding="utf-8"), re.M):
            raise InvalidLedger("Unexpected directive in shard")
        resolved = str(path.resolve())
        if any(char in resolved for char in '*?["\\\r\n'):
            raise InvalidLedger("Unsafe root")
        include_lines.append(f'include "{resolved}"')

    source = f'option "operating_currency" "{currency}"\n' + "".join(
        f"{line}\n" for line in include_lines
    )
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


def load(root: Path) -> Snapshot:
    root = root.absolute()
    currency, paths = read_manifest(root)
    resolved_root = root.resolve()

    def _resolve(name: str) -> Path:
        path = root / name
        if path.resolve() != resolved_root / name:
            raise InvalidLedger("Missing or redirected shard")
        return path

    return _load_entries(currency, paths, _resolve)


def load_overlay(
    root: Path,
    overlay_root: Path | None,
    overlay_files: set[str],
    *,
    currency: str | None = None,
    paths: tuple[str, ...] | None = None,
    overlay_map: dict[str, Path] | None = None,
) -> Snapshot:
    """Validate a candidate ledger by overlaying only changed files onto the live root."""
    root = root.absolute()
    if root.is_symlink():
        raise InvalidLedger("Invalid root")
    if overlay_root is not None:
        overlay_root = overlay_root.absolute()
        if overlay_root.is_symlink():
            raise InvalidLedger("Invalid root")
    if currency is None or paths is None:
        if overlay_map and MAIN in overlay_map:
            raise InvalidLedger("Manifest override requires overlay_root")
        manifest_root = overlay_root if (overlay_root is not None and MAIN in overlay_files) else root
        currency, paths = read_manifest(manifest_root)
    else:
        try:
            main_text(currency, paths)
        except ValueError as exc:
            raise InvalidLedger("Invalid manifest") from exc
        paths = tuple(sorted(set(paths)))

    resolved_root = root.resolve()
    resolved_overlay = overlay_root.resolve() if overlay_root is not None else None

    def _resolve(name: str) -> Path:
        if overlay_map is not None and name in overlay_map:
            path = overlay_map[name]
            if path.is_symlink() or not path.is_file():
                raise InvalidLedger("Missing or redirected shard")
            return path
        if resolved_overlay is not None and overlay_root is not None and name in overlay_files:
            path = overlay_root / name
            if path.is_symlink() or path.resolve() != resolved_overlay / name:
                raise InvalidLedger("Missing or redirected shard")
            return path
        path = root / name
        if path.is_symlink() or path.resolve() != resolved_root / name:
            raise InvalidLedger("Missing or redirected shard")
        return path

    return _load_entries(currency, paths, _resolve)


def _remap_entry_with_fn(entry, remap_filename):
    def _remap_meta(meta: dict | None):
        if not meta:
            return meta
        filename = meta.get("filename")
        if not filename:
            return meta
        mapped = remap_filename(filename)
        if mapped == filename:
            return meta
        return {**meta, "filename": mapped}

    changed = False
    new_meta = _remap_meta(entry.meta)
    if new_meta is not entry.meta:
        changed = True

    if isinstance(entry, data.Transaction):
        new_postings = None
        for idx, posting in enumerate(entry.postings):
            p_meta = _remap_meta(posting.meta)
            if p_meta is not posting.meta:
                if new_postings is None:
                    new_postings = list(entry.postings)
                new_postings[idx] = posting._replace(meta=p_meta)
        if new_postings is not None:
            return entry._replace(meta=new_meta, postings=new_postings)

    return entry._replace(meta=new_meta) if changed else entry


def _remap_entry_resolved(entry, src_resolved: Path, dst_resolved: Path):
    def _remap(filename: str) -> str:
        try:
            rel = Path(filename).relative_to(src_resolved)
        except ValueError:
            return filename
        return str(dst_resolved / rel)

    return _remap_entry_with_fn(entry, _remap)


def remap_entry_root(entry, source_root: Path, target_root: Path):
    """Rewrite entry (and posting) filenames from staging overlay_root to the published root."""
    return _remap_entry_resolved(entry, source_root.resolve(), target_root.resolve())


def remap_snapshot(snapshot: Snapshot, source_root: Path, target_root: Path) -> Snapshot:
    src_resolved = source_root.resolve()
    dst_resolved = target_root.resolve()
    return Snapshot(
        snapshot.currency,
        snapshot.paths,
        [_remap_entry_resolved(entry, src_resolved, dst_resolved) for entry in snapshot.entries],
    )


def remap_entry_paths(entry, path_map: dict[str, str]):
    """Rewrite exact temporary filenames to their published target paths."""
    return _remap_entry_with_fn(entry, lambda fn: path_map.get(fn, fn))


def remap_snapshot_paths(snapshot: Snapshot, path_map: dict[str, str]) -> Snapshot:
    return Snapshot(
        snapshot.currency,
        snapshot.paths,
        [remap_entry_paths(entry, path_map) for entry in snapshot.entries],
    )
