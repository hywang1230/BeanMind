"""v5 transaction creation, recent recommendations, payee autocomplete, and quick templates."""

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from uuid import UUID

from backend.domain.finance import refund as build_refund
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.format import is_valid_account, month_path, render_transaction, slug, uuid7
from backend.persistence.database import decimal_text, scaled
from backend.persistence.projection import Projection, RebuildFailed, fingerprint
from backend.services.v5_summary import ProjectionDirty

TEMPLATE_KINDS = ("expense", "income", "transfer")


class TransactionNotFound(LookupError):
    pass


class OptimisticLockConflict(RuntimeError):
    pass


class ComplexTransactionReadonly(ValueError):
    pass


class RefundOverLimit(ValueError):
    def __init__(self, details: dict):
        super().__init__("Refund exceeds original amount")
        self.details = details


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _snapshot(db):
    db.exec_driver_sql("BEGIN")
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["projection_version"], meta["operating_currency"]


def _validate_simple_amount(amount: Decimal, debit: str, credit: str, kind: str | None) -> None:
    if not amount.is_finite() or not amount or debit == credit:
        raise ValueError("Invalid simple transaction")
    if amount > 0:
        return
    funding = ("Assets:", "Liabilities:")
    expense = debit.startswith("Expenses:") and credit.startswith(funding)
    income = debit.startswith(funding) and credit.startswith("Income:")
    if not ((expense and kind in (None, "expense")) or (income and kind in (None, "income"))):
        raise ValueError("Negative amount requires a simple expense or income")


def create_transaction(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    *,
    day: date,
    narration: str = "",
    payee: str | None = None,
    flag: str = "*",
    tags: list[str] = (),
    links: list[str] = (),
    tx_kind: str | None = None,
    debit: str | None = None,
    credit: str | None = None,
    amount: str | None = None,
    currency: str | None = None,
    postings: list[dict] | None = None,
    template_id: str | None = None,
):
    existed = writer.operation(operation_id)
    if postings is not None:
        if any(v is not None for v in (debit, credit, amount, currency)):
            raise ValueError("Cannot mix simple fields with postings")
        converted = []
        for item in postings:
            try:
                amt = Decimal(item["amount"])
                total_price = (
                    Decimal(item["total_price"]) if item.get("total_price") is not None else None
                )
                unit_price = (
                    Decimal(item["unit_price"]) if item.get("unit_price") is not None else None
                )
            except InvalidOperation as exc:
                raise ValueError("Invalid decimal amount") from exc
            converted.append(
                {
                    "account": item["account"],
                    "amount": amt,
                    "currency": item["currency"],
                    "total_price": total_price,
                    "unit_price": unit_price,
                    "price_currency": item.get("price_currency"),
                    "flag": item.get("flag"),
                }
            )
        result = writer.append_transaction(
            operation_id,
            day,
            converted,
            narration,
            payee=payee,
            flag=flag,
            tags=tags,
            links=links,
            tx_kind=tx_kind,
        )
    else:
        if not all(v is not None for v in (debit, credit, amount, currency)):
            raise ValueError("Missing simple transaction fields")
        try:
            amt = Decimal(amount)
        except InvalidOperation as exc:
            raise ValueError("Invalid decimal amount") from exc
        _validate_simple_amount(amt, debit, credit, tx_kind)
        result = writer.append_transaction(
            operation_id,
            day,
            [
                {"account": debit, "amount": amt, "currency": currency},
                {"account": credit, "amount": amt.copy_negate(), "currency": currency},
            ],
            narration,
            payee=payee,
            flag=flag,
            tags=tags,
            links=links,
            tx_kind=tx_kind,
        )

    if template_id and not existed and result and result["state"] == "COMPLETED":
        with writer.engine.begin() as db:
            db.exec_driver_sql(
                "UPDATE app_templates SET use_count=use_count+1 WHERE id=?", (template_id,)
            )
    return result


def suggestions(projection: Projection):
    with projection.engine.connect() as db:
        _, operating_currency = _snapshot(db)
        commodities = [
            {"code": code, "precision": int(prec)}
            for code, prec in db.exec_driver_sql(
                "SELECT code,precision FROM proj_commodities ORDER BY code"
            ).all()
        ]
        tx_rows = db.exec_driver_sql(
            """SELECT id,tx_date,tx_kind,payee,narration
               FROM proj_transactions
               WHERE tx_kind IN ('expense','income','transfer','split')
               ORDER BY tx_date DESC, id DESC
               LIMIT 300"""
        ).mappings().all()

        tx_ids = [row["id"] for row in tx_rows]
        postings_by_tx: dict[str, list[dict]] = defaultdict(list)
        if tx_ids:
            placeholders = ",".join("?" for _ in tx_ids)
            for p in db.exec_driver_sql(
                f"""SELECT transaction_id,account,root_type,amount_dec,currency
                    FROM proj_postings
                    WHERE transaction_id IN ({placeholders})
                    ORDER BY seq""",
                tuple(tx_ids),
            ).mappings():
                postings_by_tx[p["transaction_id"]].append(dict(p))

    counts = {
        "expense": {"categories": Counter(), "funding": Counter()},
        "income": {"categories": Counter(), "funding": Counter()},
        "transfer": {"from": Counter(), "to": Counter()},
    }
    latest: dict[tuple[str, str, str], str] = {}
    payee_counts: Counter[str] = Counter()
    payee_meta: dict[str, dict] = {}

    def record(kind: str, bucket: str, acct: str, tx_date: str):
        counts[kind][bucket][acct] += 1
        key = (kind, bucket, acct)
        if key not in latest or tx_date > latest[key]:
            latest[key] = tx_date

    for tx in tx_rows:
        kind = tx["tx_kind"]
        tx_date = tx["tx_date"]
        plist = postings_by_tx.get(tx["id"], [])
        first_category = None
        first_funding = None
        first_currency = plist[0]["currency"] if plist else operating_currency

        for p in plist:
            acct = p["account"]
            root = p["root_type"]
            amt = Decimal(p["amount_dec"])
            if kind in ("expense", "split"):
                if root == "Expenses" and amt > 0:
                    record("expense", "categories", acct, tx_date)
                    first_category = first_category or acct
                elif root in ("Assets", "Liabilities") and amt < 0:
                    record("expense", "funding", acct, tx_date)
                    first_funding = first_funding or acct
            if kind in ("income", "split"):
                if root == "Income" and amt < 0:
                    record("income", "categories", acct, tx_date)
                    if kind == "income":
                        first_category = first_category or acct
                elif root in ("Assets", "Liabilities") and amt > 0:
                    record("income", "funding", acct, tx_date)
                    if kind == "income":
                        first_funding = first_funding or acct
            if kind == "transfer" and root in ("Assets", "Liabilities"):
                if amt < 0:
                    record("transfer", "from", acct, tx_date)
                    first_funding = first_funding or acct
                elif amt > 0:
                    record("transfer", "to", acct, tx_date)
                    first_category = first_category or acct

        payee = (tx["payee"] or "").strip()
        if payee:
            payee_counts[payee] += 1
            if payee not in payee_meta:
                payee_meta[payee] = {
                    "payee": payee,
                    "last_date": tx_date,
                    "last_tx_kind": "expense" if kind == "split" else kind,
                    "last_category": first_category,
                    "last_account": first_funding,
                    "last_currency": first_currency,
                    "last_narration": tx["narration"] or "",
                }

    def top_accounts(kind: str, bucket: str, limit: int = 8) -> list[str]:
        items = list(counts[kind][bucket].items())
        items.sort(key=lambda pair: (-pair[1], latest.get((kind, bucket, pair[0]), ""), pair[0]))
        # Secondary sort: latest date descending (re-sort properly)
        items.sort(key=lambda pair: pair[0])
        items.sort(key=lambda pair: latest.get((kind, bucket, pair[0]), ""), reverse=True)
        items.sort(key=lambda pair: pair[1], reverse=True)
        return [acct for acct, _ in items[:limit]]

    recent_accounts = {
        "expense": {
            "categories": top_accounts("expense", "categories"),
            "funding": top_accounts("expense", "funding"),
        },
        "income": {
            "categories": top_accounts("income", "categories"),
            "funding": top_accounts("income", "funding"),
        },
        "transfer": {
            "from": top_accounts("transfer", "from"),
            "to": top_accounts("transfer", "to"),
        },
    }

    payees = []
    for name, cnt in payee_counts.items():
        info = payee_meta[name]
        payees.append({**info, "count": cnt})
    payees.sort(key=lambda item: item["payee"])
    payees.sort(key=lambda item: item["last_date"], reverse=True)
    payees.sort(key=lambda item: item["count"], reverse=True)

    return {
        "operating_currency": operating_currency,
        "commodities": commodities,
        "recent_accounts": recent_accounts,
        "recent_payees": payees[:30],
    }


def _validate_template_payload(tx_kind: str, payload: dict) -> dict:
    if tx_kind not in TEMPLATE_KINDS:
        raise ValueError("Invalid template tx_kind")
    if not isinstance(payload, dict):
        raise ValueError("Invalid template payload")
    clean: dict = {}
    for key in ("account", "category", "to_account"):
        val = payload.get(key)
        if val is not None and val != "":
            if not isinstance(val, str) or not is_valid_account(val):
                raise ValueError(f"Invalid template {key}")
            clean[key] = val
    amt = payload.get("amount")
    if amt is not None and amt != "":
        if not isinstance(amt, str):
            raise ValueError("Invalid template amount")
        try:
            dec = Decimal(amt)
        except InvalidOperation as exc:
            raise ValueError("Invalid template amount") from exc
        if not dec.is_finite() or dec <= 0:
            raise ValueError("Invalid template amount")
        clean["amount"] = format(dec, "f")
    curr = payload.get("currency")
    if curr is not None and curr != "":
        if not isinstance(curr, str) or not curr.isascii() or not curr.isalnum() or not curr.isupper():
            raise ValueError("Invalid template currency")
        clean["currency"] = curr
    for key in ("payee", "narration"):
        val = payload.get(key)
        if val is not None and val != "":
            if not isinstance(val, str) or any(ord(c) < 32 for c in val) or len(val) > 200:
                raise ValueError(f"Invalid template {key}")
            clean[key] = val.strip()
    tags = payload.get("tags")
    if tags is not None:
        if not isinstance(tags, list):
            raise ValueError("Invalid template tags")
        clean["tags"] = sorted({slug(t) for t in tags if t})
    return clean


def _row_to_template(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "icon": row["icon"],
        "tx_kind": row["tx_kind"],
        "payload": json.loads(row["payload_json"]),
        "is_pinned": bool(row["is_pinned"]),
        "use_count": int(row["use_count"]),
        "sort_order": int(row["sort_order"]),
        "created_at": row["created_at"],
    }


def list_templates(projection: Projection) -> list[dict]:
    with projection.engine.connect() as db:
        rows = db.exec_driver_sql(
            """SELECT id,name,icon,tx_kind,payload_json,is_pinned,use_count,sort_order,created_at
               FROM app_templates
               ORDER BY is_pinned DESC, sort_order ASC, use_count DESC, created_at DESC"""
        ).mappings().all()
    return [_row_to_template(r) for r in rows]


def create_template(
    projection: Projection,
    *,
    name: str,
    tx_kind: str,
    payload: dict,
    icon: str | None = None,
    is_pinned: bool = False,
    sort_order: int = 100,
) -> dict:
    clean_name = name.strip()
    if not clean_name or any(ord(c) < 32 for c in clean_name) or len(clean_name) > 40:
        raise ValueError("Invalid template name")
    clean_icon = icon.strip() if isinstance(icon, str) and icon.strip() else None
    if clean_icon and (any(ord(c) < 32 for c in clean_icon) or len(clean_icon) > 16):
        raise ValueError("Invalid template icon")
    clean_payload = _validate_template_payload(tx_kind, payload)
    tid = str(uuid7())
    now = _now()
    with projection.engine.begin() as db:
        db.exec_driver_sql(
            """INSERT INTO app_templates
               (id,name,icon,tx_kind,payload_json,is_pinned,use_count,sort_order,created_at)
               VALUES (?,?,?,?,?,?,0,?,?)""",
            (
                tid,
                clean_name,
                clean_icon,
                tx_kind,
                json.dumps(clean_payload, ensure_ascii=False, sort_keys=True),
                int(bool(is_pinned)),
                int(sort_order),
                now,
            ),
        )
        row = db.exec_driver_sql(
            "SELECT id,name,icon,tx_kind,payload_json,is_pinned,use_count,sort_order,created_at FROM app_templates WHERE id=?",
            (tid,),
        ).mappings().one()
    return _row_to_template(row)


def update_template(
    projection: Projection,
    template_id: str,
    *,
    name: str,
    tx_kind: str,
    payload: dict,
    icon: str | None = None,
    is_pinned: bool = False,
    sort_order: int = 100,
) -> dict | None:
    clean_name = name.strip()
    if not clean_name or any(ord(c) < 32 for c in clean_name) or len(clean_name) > 40:
        raise ValueError("Invalid template name")
    clean_icon = icon.strip() if isinstance(icon, str) and icon.strip() else None
    if clean_icon and (any(ord(c) < 32 for c in clean_icon) or len(clean_icon) > 16):
        raise ValueError("Invalid template icon")
    clean_payload = _validate_template_payload(tx_kind, payload)
    with projection.engine.begin() as db:
        res = db.exec_driver_sql(
            """UPDATE app_templates
               SET name=?,icon=?,tx_kind=?,payload_json=?,is_pinned=?,sort_order=?
               WHERE id=?""",
            (
                clean_name,
                clean_icon,
                tx_kind,
                json.dumps(clean_payload, ensure_ascii=False, sort_keys=True),
                int(bool(is_pinned)),
                int(sort_order),
                template_id,
            ),
        )
        if res.rowcount == 0:
            return None
        row = db.exec_driver_sql(
            "SELECT id,name,icon,tx_kind,payload_json,is_pinned,use_count,sort_order,created_at FROM app_templates WHERE id=?",
            (template_id,),
        ).mappings().one()
    return _row_to_template(row)


def delete_template(projection: Projection, template_id: str) -> bool:
    with projection.engine.begin() as db:
        res = db.exec_driver_sql("DELETE FROM app_templates WHERE id=?", (template_id,))
        return res.rowcount > 0


def _clean_etag(if_match: str | None) -> str:
    if not if_match:
        return ""
    value = if_match.strip()
    if value.startswith("W/"):
        value = value[2:].strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
    return value


def _hydrate_transactions(db, tx_rows: list[dict]) -> list[dict]:
    if not tx_rows:
        return []
    ids = tuple(row["id"] for row in tx_rows)
    ph = ",".join("?" for _ in ids)
    aliases = dict(db.exec_driver_sql("SELECT name,alias FROM proj_accounts").all())
    postings_by_tx: dict[str, list[dict]] = defaultdict(list)
    for p in db.exec_driver_sql(
        f"""SELECT transaction_id,seq,account,root_type,amount_dec,currency,
                   cost_dec,cost_currency,price_dec,total_price_dec,price_currency,flag
            FROM proj_postings WHERE transaction_id IN ({ph}) ORDER BY seq""",
        ids,
    ).mappings():
        postings_by_tx[p["transaction_id"]].append(
            {
                "account": p["account"],
                "account_alias": aliases.get(p["account"]) or p["account"].rpartition(":")[2],
                "root_type": p["root_type"],
                "amount": p["amount_dec"],
                "currency": p["currency"],
                "cost": p["cost_dec"],
                "cost_currency": p["cost_currency"],
                "price": p["price_dec"],
                "total_price": p["total_price_dec"],
                "price_currency": p["price_currency"],
                "flag": p["flag"],
            }
        )
    tags_by_tx: dict[str, list[str]] = defaultdict(list)
    for tid, t in db.exec_driver_sql(
        f"SELECT transaction_id,tag FROM proj_tags WHERE transaction_id IN ({ph}) ORDER BY tag",
        ids,
    ):
        tags_by_tx[tid].append(t)
    links_by_tx: dict[str, list[str]] = defaultdict(list)
    for tid, lk in db.exec_driver_sql(
        f"SELECT transaction_id,link FROM proj_links WHERE transaction_id IN ({ph}) ORDER BY link",
        ids,
    ):
        links_by_tx[tid].append(lk)

    # Batch fetch refund links pointing to any of these transactions
    refund_links = tuple(f"refund-{tid}" for tid in ids)
    rph = ",".join("?" for _ in refund_links)
    refund_tx_by_orig: dict[str, list[str]] = defaultdict(list)
    for lk, rtid in db.exec_driver_sql(
        f"SELECT link,transaction_id FROM proj_links WHERE link IN ({rph})",
        refund_links,
    ):
        orig_id = lk[len("refund-") :]
        refund_tx_by_orig[orig_id].append(rtid)

    refund_amounts: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    all_refund_ids = tuple({rtid for rlist in refund_tx_by_orig.values() for rtid in rlist})
    if all_refund_ids:
        rtph = ",".join("?" for _ in all_refund_ids)
        rev_map: dict[str, str] = {}
        for orig_id, rlist in refund_tx_by_orig.items():
            for rtid in rlist:
                rev_map[rtid] = orig_id
        for rtid, root_type, amt_dec, curr in db.exec_driver_sql(
            f"SELECT transaction_id,root_type,amount_dec,currency FROM proj_postings WHERE transaction_id IN ({rtph})",
            all_refund_ids,
        ):
            if root_type == "Expenses":
                amt = Decimal(amt_dec)
                if amt < 0:
                    refund_amounts[rev_map[rtid]][curr] += amt.copy_negate()

    result = []
    for row in tx_rows:
        tid = row["id"]
        plist = postings_by_tx.get(tid, [])
        refund_ids = sorted(set(refund_tx_by_orig.get(tid, ())))
        refund_summary = None
        exp_postings = [p for p in plist if p["root_type"] == "Expenses" and Decimal(p["amount"]) > 0]
        if exp_postings and (refund_ids or row["tx_kind"] in ("expense", "split")):
            exp_curr = exp_postings[0]["currency"]
            orig_total = sum(
                (Decimal(p["amount"]) for p in exp_postings if p["currency"] == exp_curr),
                Decimal(0),
            )
            refunded_total = refund_amounts[tid].get(exp_curr, Decimal(0))
            if refund_ids:
                refund_summary = {
                    "currency": exp_curr,
                    "original_amount": decimal_text(orig_total),
                    "refunded_amount": decimal_text(refunded_total),
                    "net_amount": decimal_text(orig_total - refunded_total),
                    "refund_ids": refund_ids,
                }
        result.append(
            {
                "id": tid,
                "tx_date": row["tx_date"],
                "flag": row["flag"],
                "tx_kind": row["tx_kind"],
                "is_complex": bool(row["is_complex"]),
                "payee": row["payee"],
                "narration": row["narration"] or "",
                "tags": tags_by_tx.get(tid, []),
                "links": links_by_tx.get(tid, []),
                "content_hash": row["content_hash"],
                "postings": plist,
                "refund_summary": refund_summary,
            }
        )
    return result


def list_transactions(
    projection: Projection,
    *,
    cursor: str | None = None,
    limit: int = 50,
    q: str | None = None,
    tx_kind: str | None = None,
    flag: str | None = None,
    account_name: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    min_amount: str | None = None,
    max_amount: str | None = None,
    currency: str | None = None,
) -> dict:
    if limit < 1 or limit > 200:
        raise ValueError("Invalid limit")
    clauses = []
    params: list = []

    if cursor:
        c_date, sep, c_id = cursor.partition("|")
        if not sep or not c_id:
            raise ValueError("Invalid cursor")
        date.fromisoformat(c_date)
        clauses.append("(t.tx_date < ? OR (t.tx_date = ? AND t.id < ?))")
        params.extend([c_date, c_date, c_id])
    if tx_kind:
        clauses.append("t.tx_kind = ?")
        params.append(tx_kind)
    if flag:
        if flag not in ("*", "!"):
            raise ValueError("Invalid flag")
        clauses.append("t.flag = ?")
        params.append(flag)
    if start_date:
        clauses.append("t.tx_date >= ?")
        params.append(start_date.isoformat())
    if end_date:
        clauses.append("t.tx_date <= ?")
        params.append(end_date.isoformat())
    if q and q.strip():
        needle = q.strip().casefold()
        clauses.append("instr(t.search_text, ?) > 0")
        params.append(needle)
    if account_name and account_name.strip():
        acct = account_name.strip()
        clauses.append(
            "EXISTS (SELECT 1 FROM proj_postings p WHERE p.transaction_id=t.id AND (p.account=? OR p.account LIKE ?))"
        )
        params.extend([acct, f"{acct}:%"])
    if currency and currency.strip():
        clauses.append(
            "EXISTS (SELECT 1 FROM proj_postings p WHERE p.transaction_id=t.id AND p.currency=?)"
        )
        params.append(currency.strip().upper())

    if min_amount is not None or max_amount is not None:
        lo_dec = Decimal(min_amount) if min_amount is not None else None
        hi_dec = Decimal(max_amount) if max_amount is not None else None
        if lo_dec is not None and hi_dec is not None and lo_dec > hi_dec:
            raise ValueError("Invalid amount range")
        sub_clauses = ["p.transaction_id = t.id"]
        sub_params: list = []
        if currency and currency.strip():
            sub_clauses.append("p.currency = ?")
            sub_params.append(currency.strip().upper())
        if lo_dec is not None:
            lo_sc = scaled(lo_dec)
            if lo_sc is not None:
                sub_clauses.append(
                    "((p.amount_scaled_int IS NOT NULL AND ABS(p.amount_scaled_int) >= ?) "
                    "OR (p.amount_scaled_int IS NULL AND (CASE WHEN p.amount_dec LIKE '-%' THEN substr(p.amount_dec,2) ELSE p.amount_dec END) COLLATE decimal_order >= ?))"
                )
                sub_params.extend([abs(lo_sc), decimal_text(lo_dec.copy_abs())])
            else:
                sub_clauses.append(
                    "(CASE WHEN p.amount_dec LIKE '-%' THEN substr(p.amount_dec,2) ELSE p.amount_dec END) COLLATE decimal_order >= ?"
                )
                sub_params.append(decimal_text(lo_dec.copy_abs()))
        if hi_dec is not None:
            hi_sc = scaled(hi_dec)
            if hi_sc is not None:
                sub_clauses.append(
                    "((p.amount_scaled_int IS NOT NULL AND ABS(p.amount_scaled_int) <= ?) "
                    "OR (p.amount_scaled_int IS NULL AND (CASE WHEN p.amount_dec LIKE '-%' THEN substr(p.amount_dec,2) ELSE p.amount_dec END) COLLATE decimal_order <= ?))"
                )
                sub_params.extend([abs(hi_sc), decimal_text(hi_dec.copy_abs())])
            else:
                sub_clauses.append(
                    "(CASE WHEN p.amount_dec LIKE '-%' THEN substr(p.amount_dec,2) ELSE p.amount_dec END) COLLATE decimal_order <= ?"
                )
                sub_params.append(decimal_text(hi_dec.copy_abs()))
        clauses.append(f"EXISTS (SELECT 1 FROM proj_postings p WHERE {' AND '.join(sub_clauses)})")
        params.extend(sub_params)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with projection.engine.connect() as db:
        _, operating_currency = _snapshot(db)
        rows = db.exec_driver_sql(
            f"""SELECT t.id,t.tx_date,t.flag,t.tx_kind,t.is_complex,t.payee,t.narration,t.content_hash
                FROM proj_transactions t
                {where_sql}
                ORDER BY t.tx_date DESC, t.id DESC
                LIMIT ?""",
            tuple([*params, limit + 1]),
        ).mappings().all()
        has_more = len(rows) > limit
        page_rows = [dict(r) for r in rows[:limit]]
        items = _hydrate_transactions(db, page_rows)

    next_cursor = f"{items[-1]['tx_date']}|{items[-1]['id']}" if has_more and items else None
    return {
        "operating_currency": operating_currency,
        "items": items,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


def get_transaction_detail(projection: Projection, tx_id: str) -> dict:
    with projection.engine.connect() as db:
        _snapshot(db)
        row = db.exec_driver_sql(
            """SELECT id,tx_date,flag,tx_kind,is_complex,payee,narration,content_hash
               FROM proj_transactions WHERE id=?""",
            (tx_id,),
        ).mappings().first()
        if not row:
            raise TransactionNotFound(tx_id)
        item = _hydrate_transactions(db, [dict(row)])[0]

        # Linked refunds if this transaction is an expense
        refunds = []
        r_rows = db.exec_driver_sql(
            """SELECT t.id,t.tx_date,t.flag,t.tx_kind,t.is_complex,t.payee,t.narration,t.content_hash
               FROM proj_transactions t
               JOIN proj_links l ON l.transaction_id = t.id
               WHERE l.link = ?
               ORDER BY t.tx_date DESC, t.id DESC""",
            (f"refund-{tx_id}",),
        ).mappings().all()
        if r_rows:
            refunds = _hydrate_transactions(db, [dict(r) for r in r_rows])

        # Original transaction if this transaction is a refund
        original_tx = None
        for lk in item["links"]:
            if lk.startswith("refund-"):
                orig_id = lk[len("refund-") :]
                orig_row = db.exec_driver_sql(
                    """SELECT id,tx_date,flag,tx_kind,is_complex,payee,narration,content_hash
                       FROM proj_transactions WHERE id=?""",
                    (orig_id,),
                ).mappings().first()
                if orig_row:
                    original_tx = _hydrate_transactions(db, [dict(orig_row)])[0]
                break

    return {**item, "refunds": refunds, "original_transaction": original_tx}


def _splice_remove(lines: list[str], start: int, end: int) -> str:
    # Remove [start-1 : end] and at most one adjacent blank separator line
    lo = start - 1
    hi = end
    if hi < len(lines) and not lines[hi].strip():
        hi += 1
    elif lo > 0 and not lines[lo - 1].strip():
        lo -= 1
    return "".join(lines[:lo] + lines[hi:])


def update_transaction(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    tx_id: str,
    if_match: str | None,
    *,
    day: date,
    narration: str = "",
    payee: str | None = None,
    flag: str = "*",
    tags: list[str] = (),
    links: list[str] = (),
    tx_kind: str | None = None,
    debit: str | None = None,
    credit: str | None = None,
    amount: str | None = None,
    currency: str | None = None,
    postings: list[dict] | None = None,
):
    etag = _clean_etag(if_match)
    if not etag:
        raise OptimisticLockConflict("Missing If-Match header")

    if flag not in ("*", "!") or any(ord(c) < 32 for c in narration):
        raise ValueError("Invalid transaction header")
    if payee is not None and any(ord(c) < 32 for c in payee):
        raise ValueError("Invalid payee")

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "tx_update" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")

            row = db.exec_driver_sql(
                """SELECT id,tx_date,is_complex,source_file,source_lineno,source_endline,content_hash,meta_json
                   FROM proj_transactions WHERE id=?""",
                (tx_id,),
            ).mappings().first()
            if not row:
                raise TransactionNotFound(tx_id)
            if row["is_complex"]:
                raise ComplexTransactionReadonly("Complex transaction cannot be edited")
            if row["content_hash"] != etag:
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
            precisions = dict(
                db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()
            )

            raw_postings: list[dict]
            if postings is not None:
                if any(v is not None for v in (debit, credit, amount, currency)):
                    raise ValueError("Cannot mix simple fields with postings")
                raw_postings = postings
            else:
                if not all(v is not None for v in (debit, credit, amount, currency)):
                    raise ValueError("Missing simple fields")
                dec = Decimal(amount)
                _validate_simple_amount(dec, debit, credit, tx_kind)
                raw_postings = [
                    {"account": debit, "amount": format(dec, "f"), "currency": currency},
                    {"account": credit, "amount": format(dec.copy_negate(), "f"), "currency": currency},
                ]

            parsed_postings = []
            for p in raw_postings:
                acct = p["account"]
                amt = Decimal(p["amount"])
                curr = p["currency"]
                tp = Decimal(p["total_price"]) if p.get("total_price") is not None else None
                up = Decimal(p["unit_price"]) if p.get("unit_price") is not None else None
                pcurr = p.get("price_currency")
                pflag = p.get("flag")
                if (
                    not is_valid_account(acct)
                    or not amt.is_finite()
                    or amt == 0
                    or curr not in precisions
                    or -amt.as_tuple().exponent > precisions[curr]
                    or pflag not in (None, "*", "!")
                ):
                    raise ValueError("Invalid posting")
                if tp is not None and up is not None:
                    raise ValueError("Ambiguous price")
                if tp is not None or up is not None:
                    pval = tp if tp is not None else up
                    if (
                        not pval.is_finite()
                        or pval <= 0
                        or not pcurr
                        or pcurr not in precisions
                        or pcurr == curr
                        or (tp is not None and -pval.as_tuple().exponent > precisions[pcurr])
                    ):
                        raise ValueError("Invalid posting price")
                elif pcurr is not None:
                    raise ValueError("Price currency without price")

                acc_row = db.exec_driver_sql(
                    "SELECT open_date,close_date,currencies_json FROM proj_accounts WHERE name=?",
                    (acct,),
                ).one_or_none()
                if not acc_row or acc_row[0] > day.isoformat() or (acc_row[1] and acc_row[1] <= day.isoformat()):
                    raise ValueError("Inactive account on transaction date")
                allowed = json.loads(acc_row[2])
                if allowed and curr not in allowed:
                    raise ValueError("Currency not allowed")
                parsed_postings.append((acct, amt, curr, tp, up, pcurr, pflag))

        src_file = row["source_file"]
        if src_file not in expected or fingerprint(writer.root, src_file) != expected[src_file]:
            raise WriteConflict("Ledger changed externally")
        old_text = (writer.root / src_file).read_text(encoding="utf-8")
        old_lines = old_text.splitlines(keepends=True)
        start, end = int(row["source_lineno"]), int(row["source_endline"])
        if sha256("".join(old_lines[start - 1 : end]).encode()).hexdigest() != row["content_hash"]:
            raise OptimisticLockConflict("Source hash mismatch")

        # Preserve system metadata (e.g. recurring keys) from existing transaction
        old_meta = json.loads(row["meta_json"] or "{}")
        preserved_meta = {
            k: str(v)
            for k, v in old_meta.items()
            if k in ("bm_recurring_rule", "bm_scheduled_date")
        }
        rendered = render_transaction(
            day,
            tx_id,
            parsed_postings,
            narration,
            payee=payee,
            flag=flag,
            tags=tags,
            links=links,
            tx_kind=tx_kind,
            meta=preserved_meta,
            precisions=precisions,
        )

        target_file = month_path(day)
        if target_file == src_file:
            new_text = "".join(old_lines[: start - 1]) + rendered + "".join(old_lines[end:])
            changes = {src_file: new_text}
        else:
            removed = _splice_remove(old_lines, start, end)
            if target_file in expected:
                if fingerprint(writer.root, target_file) != expected[target_file]:
                    raise WriteConflict("Target shard changed externally")
                target_old = (writer.root / target_file).read_text(encoding="utf-8")
            else:
                target_old = ""
            changes = {
                src_file: removed,
                target_file: target_old + ("\n" if target_old and not target_old.endswith("\n\n") else "") + rendered,
            }

        affected_accounts = old_accounts | {p[0] for p in parsed_postings}
        min_day = min(date.fromisoformat(row["tx_date"]), day)
        try:
            return writer.replace(
                operation_id,
                "tx_update",
                changes,
                expected,
                tx_id,
                local_check={"affected_accounts": affected_accounts, "min_day": min_day},
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc


def delete_transaction(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    tx_id: str,
    if_match: str | None,
):
    etag = _clean_etag(if_match)
    if not etag:
        raise OptimisticLockConflict("Missing If-Match header")

    with writer.projection.lock:
        with writer.engine.connect() as db:
            _snapshot(db)
            prior = writer.operation(operation_id)
            if prior:
                if prior["op_type"] == "tx_delete" and prior["state"] == "COMPLETED":
                    return prior
                raise WriteConflict("Operation ID already used")

            row = db.exec_driver_sql(
                """SELECT id,tx_date,is_complex,source_file,source_lineno,source_endline,content_hash
                   FROM proj_transactions WHERE id=?""",
                (tx_id,),
            ).mappings().first()
            if not row:
                raise TransactionNotFound(tx_id)
            if tx_id.startswith("pad:"):
                raise ComplexTransactionReadonly("Synthetic pad entry cannot be deleted directly")
            if row["content_hash"] != etag:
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
            raise WriteConflict("Ledger changed externally")
        old_lines = (writer.root / src_file).read_text(encoding="utf-8").splitlines(keepends=True)
        start, end = int(row["source_lineno"]), int(row["source_endline"])
        if sha256("".join(old_lines[start - 1 : end]).encode()).hexdigest() != row["content_hash"]:
            raise OptimisticLockConflict("Source hash mismatch")

        changes = {src_file: _splice_remove(old_lines, start, end)}
        try:
            return writer.replace(
                operation_id,
                "tx_delete",
                changes,
                expected,
                tx_id,
                local_check={
                    "affected_accounts": old_accounts,
                    "min_day": date.fromisoformat(row["tx_date"]),
                },
            )
        except RebuildFailed as exc:
            raise Unconfirmed(str(operation_id)) from exc


def create_refund(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    original_id: str,
    *,
    day: date,
    amount: str,
    received_account: str | None = None,
    expense_account: str | None = None,
    narration: str = "",
    payee: str | None = None,
    confirm_over_limit: bool = False,
):
    try:
        req_amount = Decimal(amount)
    except InvalidOperation as exc:
        raise ValueError("Invalid refund amount") from exc
    if not req_amount.is_finite() or req_amount <= 0:
        raise ValueError("Invalid refund amount")

    with writer.engine.connect() as db:
        _snapshot(db)
        orig = db.exec_driver_sql(
            "SELECT id,payee,narration FROM proj_transactions WHERE id=?", (original_id,)
        ).mappings().first()
        if not orig:
            raise TransactionNotFound(original_id)

        postings = db.exec_driver_sql(
            "SELECT account,root_type,amount_dec,currency FROM proj_postings WHERE transaction_id=? ORDER BY seq",
            (original_id,),
        ).mappings().all()

        exp_postings = [p for p in postings if p["root_type"] == "Expenses" and Decimal(p["amount_dec"]) > 0]
        if not exp_postings:
            raise ValueError("Original transaction has no expense posting to refund")

        chosen_exp = None
        if expense_account:
            chosen_exp = next((p for p in exp_postings if p["account"] == expense_account), None)
            if not chosen_exp:
                raise ValueError("Expense account not in original transaction")
        else:
            chosen_exp = exp_postings[0]

        exp_acc = chosen_exp["account"]
        curr = chosen_exp["currency"]
        orig_exp_amount = sum(
            (Decimal(p["amount_dec"]) for p in exp_postings if p["account"] == exp_acc and p["currency"] == curr),
            Decimal(0),
        )

        # Default received account: original funding account (Assets/Liabilities with negative posting in same currency)
        if received_account:
            recv_acc = received_account
        else:
            funding = next(
                (
                    p["account"]
                    for p in postings
                    if p["root_type"] in ("Assets", "Liabilities")
                    and Decimal(p["amount_dec"]) < 0
                    and p["currency"] == curr
                ),
                None,
            ) or next(
                (p["account"] for p in postings if p["root_type"] in ("Assets", "Liabilities")),
                None,
            )
            if not funding:
                raise ValueError("Cannot infer received account")
            recv_acc = funding

        # Compute already refunded amount for this (original_id, exp_acc, curr)
        already = Decimal(0)
        for amt_dec, in db.exec_driver_sql(
            """SELECT p.amount_dec
               FROM proj_postings p
               JOIN proj_links l ON l.transaction_id = p.transaction_id
               WHERE l.link = ? AND p.account = ? AND p.currency = ?""",
            (f"refund-{original_id}", exp_acc, curr),
        ):
            val = Decimal(amt_dec)
            if val < 0:
                already += val.copy_negate()

    plan = build_refund(original_id, exp_acc, recv_acc, orig_exp_amount, already, req_amount)
    if plan.over_limit and not confirm_over_limit:
        raise RefundOverLimit(
            {
                "currency": curr,
                "original_amount": decimal_text(orig_exp_amount),
                "already_refunded": decimal_text(already),
                "requested_amount": decimal_text(req_amount),
            }
        )

    final_narration = narration.strip() or f"退款：{orig['narration'] or original_id}"
    final_payee = payee if payee is not None else orig["payee"]
    return writer.append_transaction(
        operation_id,
        day,
        [
            {"account": acct, "amount": amt, "currency": curr}
            for acct, amt in plan.postings
        ],
        final_narration,
        payee=final_payee,
        links=[plan.link],
        tx_kind="refund",
        op_type="tx_refund",
    )
