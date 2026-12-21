"""v5 account projection and guarded edits of the canonical accounts shard."""

from datetime import date
from decimal import Decimal, InvalidOperation
import json
from uuid import UUID

from beancount.core import account, data
from beancount.parser import lexer, parser

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import ACCOUNTS, is_valid_account
from backend.persistence.database import quantize_text
from backend.persistence.projection import Projection, RebuildFailed, fingerprint
from backend.services.v5_summary import ProjectionDirty

KINDS = {
    "Assets": ("asset", "bank", "cash", "wallet", "ewallet", "investment", "receivable"),
    "Liabilities": ("liability", "credit", "credit_card", "loan"),
    "Equity": ("equity",),
    "Expenses": ("expense",),
    "Income": ("income",),
}
ROOTS = tuple(KINDS)


def _snapshot(db):
    db.exec_driver_sql("BEGIN")
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["projection_version"], meta["operating_currency"]


def list_accounts(projection: Projection, day: date, *, include_balances: bool = True):
    as_of = day.isoformat()
    with projection.engine.connect() as db:
        version, currency = _snapshot(db)
        precisions = (
            {
                c: int(p)
                for c, p in db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()
            }
            if include_balances
            else {}
        )
        accounts = {}
        for row in db.exec_driver_sql(
            """SELECT name,alias,kind,root_type,open_date,close_date,sort_order,currencies_json,
                      credit_limit_dec,credit_limit_currency,statement_day,due_day
               FROM proj_accounts"""
        ).mappings():
            name = row["name"]
            closed = row["close_date"]
            accounts[name] = dict(
                name=name,
                alias=row["alias"] or name.rpartition(":")[2],
                kind=row["kind"] or KINDS[row["root_type"]][0],
                open_date=row["open_date"],
                close_date=closed,
                active=row["open_date"] <= as_of and (closed is None or as_of < closed),
                sort_order=row["sort_order"],
                currencies=json.loads(row["currencies_json"]),
                balances={},
                credit_limit=row["credit_limit_dec"],
                credit_limit_currency=row["credit_limit_currency"],
                statement_day=row["statement_day"],
                due_day=row["due_day"],
                last_reconciled_date=None,
            )
        if include_balances:
            for name, code, total in db.exec_driver_sql(
                """SELECT p.account,p.currency,_DecimalSum(p.amount_dec)
                   FROM proj_postings p JOIN proj_transactions t ON t.id=p.transaction_id
                   WHERE t.tx_date<=? GROUP BY p.account,p.currency""",
                (as_of,),
            ):
                accounts[name]["balances"][code] = quantize_text(
                    Decimal(total), precisions.get(code, 2)
                )
            for name, latest_assert in db.exec_driver_sql(
                "SELECT account, MAX(assert_date) FROM proj_assertions GROUP BY account"
            ):
                if name in accounts:
                    accounts[name]["last_reconciled_date"] = latest_assert

    # Sort by every ancestor, including virtual parents without their own open.
    def tree_key(name):
        parts = name.split(":")
        key = [(ROOTS.index(parts[0]), parts[0])]
        for i in range(1, len(parts)):
            parent = accounts.get(":".join(parts[: i + 1]))
            key.append((parent["sort_order"] if parent else 100, parts[i]))
        return key

    return dict(
        version=version,
        currency=currency,
        accounts=[accounts[name] for name in sorted(accounts, key=tree_key)],
    )


def _metadata(root, previous, fields, currencies, precision):
    if any(fields.get(k, "") is None for k in ("alias", "kind", "sort_order")):
        raise ValueError("Unexpected null")
    if "alias" in fields:
        alias = fields["alias"]
        if not alias.strip() or not alias.isprintable():
            raise ValueError("Invalid alias")
        fields["alias"] = alias.strip()
    if (
        currencies is None
        or len(currencies) != len(set(currencies))
        or set(currencies) - precision.keys()
    ):
        raise ValueError("Invalid currencies")

    kind = fields.get("kind", previous.get("kind"))
    if kind != previous.get("kind") and kind not in KINDS[root]:
        raise ValueError("Invalid kind for account root")
    card = kind in ("credit", "credit_card") and root == "Liabilities"
    old_limit = previous.get("credit_limit")
    limit = fields.get("credit_limit", getattr(old_limit, "number", old_limit))
    old_code = getattr(old_limit, "currency", previous.get("credit_limit_currency"))
    code = fields.get("credit_limit_currency", old_code)
    if "credit_limit" in fields and limit is None and "credit_limit_currency" not in fields:
        code = None
    if (limit is None) != (code is None):
        raise ValueError("Incomplete credit limit")
    days = (fields.get(k, previous.get(k)) for k in ("statement_day", "due_day"))
    if not card and (limit is not None or any(d is not None for d in days)):
        raise ValueError("Credit fields on a non-card account")
    formatted = None
    if limit is not None:
        if code not in precision or (currencies and code not in currencies):
            raise ValueError("Invalid credit currency")
        try:
            amount = Decimal(str(limit))
        except InvalidOperation as exc:
            raise ValueError("Invalid credit amount") from exc
        if (
            not amount.is_finite()
            or amount <= 0
            or -amount.as_tuple().exponent > precision[code]
        ):
            raise ValueError("Invalid credit amount")
        formatted = f"{amount:f} {code}"
    # Persist one Amount metadata value; the API keeps limit and currency as separate fields.
    if "credit_limit" in fields or "credit_limit_currency" in fields:
        fields["credit_limit"] = formatted
        fields["credit_limit_currency"] = None
    return {
        key: json.dumps(value, ensure_ascii=False) if key in ("alias", "kind") else value
        for key, value in fields.items()
    }


def _edit_directive(source, entry, changes, currencies):
    """Only replace requested metadata lines. Preserve booking, comments and opaque keys."""
    lines = source.split("\n")
    start = entry.meta["lineno"] - 1
    removing = isinstance(entry, data.Close)
    # Key tokens distinguish metadata from lookalike text in multiline strings.
    key = None
    for token, line, _, value in lexer.lex_iter_string("\n".join(lines[start + 1 :]) + "\n"):
        if token == "KEY":
            key, first = value, start + line
        elif token == "EOL":
            # EOL reports the following line number, i.e. the exclusive end.
            if key is not None and (removing or key in changes):
                for index in range(first, start + line):
                    lines[index] = None
            key = None
        elif token != "INDENT" and key is None:
            break
    if removing:
        lines[start] = None
    else:
        if currencies is not None:
            _, sep, comment = lines[start].partition(";")
            booking = f' "{entry.booking.name}"' if entry.booking else ""
            codes = " " + ",".join(currencies) if currencies else ""
            suffix = " " + sep + comment if sep else ""
            lines[start] = f"{entry.date} open {entry.account}{codes}{booking}{suffix}"
        lines[start + 1 : start + 1] = changes.values()
    return "\n".join(line for line in lines if line is not None)


def _change(source, action, name, day, confirm, fields, precision):
    entries, errors, _ = parser.parse_string(source)
    if errors:
        raise WriteConflict("Invalid account source")
    opened = {e.account: e for e in entries if isinstance(e, data.Open)}
    closed = {e.account: e for e in entries if isinstance(e, data.Close)}
    if action == "create" and name.endswith("."):
        prefix = name[:-1] + ":"
        children = {
            path[len(prefix) :].partition(":")[0] for path in opened if path.startswith(prefix)
        }
        n = 1
        while f"Item{n}" in children:
            n += 1
        name = f"{prefix}Item{n}"
    root = name.partition(":")[0]
    if root not in ROOTS or not is_valid_account(name):
        raise ValueError("Invalid account path")
    if action == "create" and name in opened:
        raise WriteConflict("Account already exists")
    if action != "create" and name not in opened:
        raise WriteConflict("Account not found")
    if action in ("close", "reopen") and fields:
        raise ValueError("Account metadata must be changed separately")
    if action == "close":
        if name in closed:
            raise WriteConflict("Already closed")
        if day < opened[name].date:
            raise ValueError("Close precedes open")
        return name, source + f"\n{day} close {name}\n"
    if action == "reopen":
        if not confirm:
            raise ValueError("Confirmation required")
        if name not in closed:
            raise WriteConflict("Not closed")
        return name, _edit_directive(source, closed[name], {}, None)

    entry = opened.get(name)
    previous = entry.meta if entry else {}
    existing = entry.currencies if entry and entry.currencies else []
    currencies = fields.pop("currencies", existing)
    if not entry:
        fields.setdefault("kind", KINDS[root][0])
    meta = _metadata(root, previous, fields, currencies, precision)
    changes = {
        key: f"  {key}: {value}" if value is not None else None for key, value in meta.items()
    }
    if entry:
        updated = currencies if currencies != existing else None
        return name, _edit_directive(source, entry, changes, updated)
    header = f"{day} open {name}" + (" " + ",".join(currencies) if currencies else "")
    body = "".join(v + "\n" for v in changes.values() if v)
    return name, source + "\n" + header + "\n" + body


def write_account(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    version: str,
    action: str,
    name: str,
    day: date | None = None,
    confirm_remove_close: bool = False,
    **fields,
):
    day = day or date.today()
    op_type = "account_" + action
    with writer.projection.lock:
        with writer.engine.connect() as db:
            current, _ = _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == op_type and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")
            if version != current:
                raise WriteConflict("Stale account view")
            sql = db.exec_driver_sql
            expected = {
                path: (mtime, size, digest)
                for path, mtime, size, digest in sql(
                    "SELECT rel_path,mtime_ns,size_bytes,sha256 FROM proj_files"
                )
            }
            precision = dict(sql("SELECT code,precision FROM proj_commodities").all())
            if action == "close" and sql(
                """SELECT 1 FROM proj_postings p
                   JOIN proj_transactions t ON t.id=p.transaction_id
                   WHERE p.account=? AND t.tx_date>=? LIMIT 1""",
                (name, day.isoformat()),
            ).first():
                raise ValueError("Posting on or after close date")
        if fingerprint(writer.root, ACCOUNTS) != expected[ACCOUNTS]:
            raise WriteConflict("Stale account source")
        source = (writer.root / ACCOUNTS).read_text(encoding="utf-8")
        name, text = _change(source, action, name, day, confirm_remove_close, fields, precision)
        try:
            return writer.replace(operation_id, op_type, {ACCOUNTS: text}, expected, name)
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc
