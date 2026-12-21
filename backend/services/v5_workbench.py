"""v5 per-transaction flag toggle, batch operations, anti-drift source slice, and health diagnostics."""

from collections import defaultdict
from hashlib import sha256
import re
from uuid import UUID

from beancount.core import data

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import is_valid_account, slug as validate_slug
from backend.ledger.loader_adapter import InvalidLedger, load
from backend.persistence.projection import Projection, RebuildFailed, fingerprint
from backend.services.v5_summary import ProjectionDirty
from backend.services.v5_transactions import (
    ComplexTransactionReadonly,
    OptimisticLockConflict,
    TransactionNotFound,
    _clean_etag,
)

_HEADER_FLAG_RE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2}\s+)([*!])(\s+.*)$")
_POSTING_LINE_RE = re.compile(r"^(\s+(?:[*!]\s+)?)(\S+)(\s+.*)$")


class SourceDriftDetected(RuntimeError):
    pass


def _check_ready(db):
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["operating_currency"]


def get_transaction_source(projection: Projection, tx_id: str) -> dict:
    """Return read-only Beancount source slice after strict sha256 anti-drift verification."""
    with projection.engine.connect() as db:
        _check_ready(db)
        row = db.exec_driver_sql(
            """SELECT id,source_file,source_lineno,source_endline,content_hash
               FROM proj_transactions WHERE id=?""",
            (tx_id,),
        ).mappings().first()
        if not row:
            raise TransactionNotFound(tx_id)
        file_row = db.exec_driver_sql(
            "SELECT sha256 FROM proj_files WHERE rel_path=?", (row["source_file"],)
        ).first()
        if not file_row:
            raise SourceDriftDetected("File not tracked in projection")
        expected_file_sha = file_row[0]

    path = projection.root / row["source_file"]
    if not path.is_file() or path.resolve() != projection.root.resolve() / row["source_file"]:
        raise SourceDriftDetected("Source file missing or redirected")
    raw_bytes = path.read_bytes()
    actual_file_sha = sha256(raw_bytes).hexdigest()
    if actual_file_sha != expected_file_sha:
        raise SourceDriftDetected("Source file changed since last projection")

    lines = raw_bytes.decode("utf-8").splitlines(keepends=True)
    start, end = int(row["source_lineno"]), int(row["source_endline"])
    if start < 1 or end > len(lines) or start > end:
        raise SourceDriftDetected("Line bounds invalid")
    snippet = "".join(lines[start - 1 : end])
    if sha256(snippet.encode()).hexdigest() != row["content_hash"]:
        raise SourceDriftDetected("Snippet hash mismatch")

    return {
        "transaction_id": tx_id,
        "source_file": row["source_file"],
        "source_lineno": start,
        "source_endline": end,
        "sha256": row["content_hash"],
        "content": snippet,
    }


def _rewrite_block_flag(block_lines: list[str], new_flag: str) -> list[str]:
    if not block_lines:
        raise ValueError("Empty block")
    line0 = block_lines[0].rstrip("\r\n")
    eol = block_lines[0][len(line0) :]
    m = _HEADER_FLAG_RE.match(line0)
    if not m:
        raise ValueError("Cannot parse transaction header")
    return [f"{m.group(1)}{new_flag}{m.group(3)}{eol}", *block_lines[1:]]


def _rewrite_block_add_tag(block_lines: list[str], tag_slug: str) -> list[str]:
    if not block_lines:
        raise ValueError("Empty block")
    line0 = block_lines[0].rstrip("\r\n")
    eol = block_lines[0][len(line0) :]
    token = f"#{tag_slug}"
    if token in line0.split():
        return block_lines
    return [f"{line0} {token}{eol}", *block_lines[1:]]


def _rewrite_block_category(block_lines: list[str], to_account: str, from_account: str | None) -> list[str]:
    target_root = to_account.partition(":")[0]
    if target_root not in ("Expenses", "Income"):
        raise ValueError("Target account must be Expenses:* or Income:*")
    out = [block_lines[0]]
    changed = False
    for line in block_lines[1:]:
        stripped = line.rstrip("\r\n")
        eol = line[len(stripped) :]
        m = _POSTING_LINE_RE.match(stripped)
        if m:
            acct = m.group(2)
            if (from_account and acct == from_account) or (not from_account and acct.startswith(target_root + ":")):
                out.append(f"{m.group(1)}{to_account}{m.group(3)}{eol}")
                changed = True
                continue
        out.append(line)
    return out if changed else block_lines


def patch_transaction_flag(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    tx_id: str,
    new_flag: str,
    *,
    if_match: str | None = None,
) -> dict:
    if new_flag not in ("*", "!"):
        raise ValueError("Invalid flag")
    etag = _clean_etag(if_match)

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _check_ready(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "tx_flag" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            row = db.exec_driver_sql(
                """SELECT id,tx_date,flag,source_file,source_lineno,source_endline,content_hash
                   FROM proj_transactions WHERE id=?""",
                (tx_id,),
            ).mappings().first()
            if not row:
                raise TransactionNotFound(tx_id)
            if tx_id.startswith("pad:"):
                raise ComplexTransactionReadonly("Pad entry flag cannot be changed")
            if etag and row["content_hash"] != etag:
                raise OptimisticLockConflict("Transaction modified concurrently")
            old_accounts = {
                r[0]
                for r in db.exec_driver_sql(
                    "SELECT account FROM proj_postings WHERE transaction_id=?", (tx_id,)
                ).all()
            }
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        src_file = row["source_file"]
        if src_file not in expected or fingerprint(writer.root, src_file) != expected[src_file]:
            raise WriteConflict("Source file changed externally")
        lines = (writer.root / src_file).read_text(encoding="utf-8").splitlines(keepends=True)
        start, end = int(row["source_lineno"]), int(row["source_endline"])
        if sha256("".join(lines[start - 1 : end]).encode()).hexdigest() != row["content_hash"]:
            raise OptimisticLockConflict("Source hash mismatch")

        updated_block = _rewrite_block_flag(lines[start - 1 : end], new_flag)
        new_text = "".join(lines[: start - 1] + updated_block + lines[end:])
        try:
            return writer.replace(
                operation_id,
                "tx_flag",
                {src_file: new_text},
                expected,
                tx_id,
                local_check={
                    "affected_accounts": old_accounts,
                    "min_day": row["tx_date"],
                },
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc


def batch_update_transactions(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    ids: list[str],
    action: str,
    flag: str | None = None,
    tag: str | None = None,
    to_account: str | None = None,
    from_account: str | None = None,
) -> dict:
    clean_ids = list(dict.fromkeys(ids))
    if not clean_ids or len(clean_ids) > 100:
        raise ValueError("Invalid batch size")
    if action == "set_flag":
        if flag not in ("*", "!"):
            raise ValueError("Invalid flag")
    elif action == "add_tag":
        if not tag:
            raise ValueError("Tag required")
        tag = validate_slug(tag.strip())
    elif action == "replace_category":
        if not to_account or not is_valid_account(to_account) or not to_account.startswith(("Expenses:", "Income:")):
            raise ValueError("Invalid target category")
    else:
        raise ValueError("Invalid batch action")

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _check_ready(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "tx_batch" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            ph = ",".join("?" for _ in clean_ids)
            rows = db.exec_driver_sql(
                f"""SELECT id,tx_date,is_complex,source_file,source_lineno,source_endline,content_hash
                    FROM proj_transactions WHERE id IN ({ph})""",
                tuple(clean_ids),
            ).mappings().all()
            if len(rows) != len(clean_ids):
                raise TransactionNotFound("One or more transactions not found")
            if any(r["is_complex"] or r["id"].startswith("pad:") for r in rows):
                raise ComplexTransactionReadonly("Complex transaction in batch selection")
            affected_accounts = {
                r[0]
                for r in db.exec_driver_sql(
                    f"SELECT DISTINCT account FROM proj_postings WHERE transaction_id IN ({ph})",
                    tuple(clean_ids),
                ).all()
            }
            if action == "replace_category":
                exists = db.exec_driver_sql(
                    "SELECT 1 FROM proj_accounts WHERE name=?", (to_account,)
                ).first()
                if not exists:
                    raise ValueError("Target category does not exist")
                affected_accounts.add(to_account)
            min_day = min(r["tx_date"] for r in rows)
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in db.exec_driver_sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }

        by_file: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            by_file[r["source_file"]].append(dict(r))

        changes: dict[str, str] = {}
        for src_file, file_rows in by_file.items():
            if src_file not in expected or fingerprint(writer.root, src_file) != expected[src_file]:
                raise WriteConflict("Source file changed externally")
            lines = (writer.root / src_file).read_text(encoding="utf-8").splitlines(keepends=True)
            # Apply bottom-up by line number so line offsets stay exact
            file_rows.sort(key=lambda r: int(r["source_lineno"]), reverse=True)
            for r in file_rows:
                start, end = int(r["source_lineno"]), int(r["source_endline"])
                block = lines[start - 1 : end]
                if sha256("".join(block).encode()).hexdigest() != r["content_hash"]:
                    raise OptimisticLockConflict("Source hash mismatch")
                if action == "set_flag":
                    new_block = _rewrite_block_flag(block, flag)
                elif action == "add_tag":
                    new_block = _rewrite_block_add_tag(block, tag)
                else:
                    new_block = _rewrite_block_category(block, to_account, from_account)
                lines[start - 1 : end] = new_block
            changes[src_file] = "".join(lines)

        try:
            return writer.replace(
                operation_id,
                "tx_batch",
                changes,
                expected,
                f"batch:{len(clean_ids)}",
                local_check={"affected_accounts": affected_accounts, "min_day": min_day},
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc


def system_health(projection: Projection) -> dict:
    """Diagnostics & bean-check health report. Always available even when projection is DIRTY."""
    check = projection.check()
    ledger_valid = False
    ledger_error = None
    files: list[str] = []
    account_count = 0
    tx_count = 0
    try:
        snap = load(projection.root)
        ledger_valid = True
        files = list(snap.paths)
        account_count = sum(isinstance(e, data.Open) for e in snap.entries)
        tx_count = sum(isinstance(e, data.Transaction) for e in snap.entries)
    except (InvalidLedger, OSError, UnicodeError) as exc:
        ledger_error = str(exc)

    with projection.engine.connect() as db:
        meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
        recent_ops = [
            dict(r)
            for r in db.exec_driver_sql(
                """SELECT operation_id,op_type,state,result_id,error_code,updated_at
                   FROM app_write_operations
                   ORDER BY updated_at DESC LIMIT 20"""
            ).mappings()
        ]

    return {
        "ledger_valid": ledger_valid,
        "ledger_error": ledger_error,
        "operating_currency": check["operating_currency"],
        "projection_state": check["state"],
        "projection_version": check["projection_version"],
        "drift": check["drift"],
        "last_rebuilt_at": meta.get("last_rebuilt_at"),
        "files": files,
        "account_count": account_count,
        "transaction_count": tx_count,
        "recent_operations": recent_ops,
    }
