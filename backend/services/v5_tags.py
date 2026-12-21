"""v5 tags & projects with legal ASCII slug generation + SQLite Chinese display name mapping."""

from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import re

from backend.domain.finance import Rates
from backend.ledger.format import slug as validate_slug
from backend.persistence.database import decimal_text, quantize_decimal
from backend.persistence.projection import Projection
from backend.services.v5_summary import ProjectionDirty
from backend.services.v5_transactions import _hydrate_transactions

KINDS = ("tag", "link")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_ready(db):
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["operating_currency"]


def generate_ascii_slug(display_name: str, kind: str) -> str:
    """Generate a 100% Beancount-legal ASCII slug from Chinese or mixed display name."""
    clean = display_name.strip()
    if not clean:
        raise ValueError("Empty display name")
    ascii_part = re.sub(r"[^A-Za-z0-9]+", "-", clean).strip("-").lower()
    if ascii_part and len(ascii_part) >= 2 and clean.isascii():
        candidate = ascii_part[:36]
    else:
        digest = sha256(clean.encode("utf-8")).hexdigest()[:8]
        prefix = "proj" if kind == "link" else "tag"
        candidate = f"{prefix}-{ascii_part[:12]}-{digest}" if ascii_part else f"{prefix}-{digest}"
    return validate_slug(candidate)


def _load_rates(db, operating: str) -> Rates:
    return Rates(
        operating,
        (
            (date.fromisoformat(d), b, q, Decimal(v))
            for d, b, q, v in db.exec_driver_sql(
                "SELECT price_date,base_currency,quote_currency,rate_dec FROM proj_prices ORDER BY price_date,id"
            )
        ),
    )


def list_tags(projection: Projection, *, kind: str | None = None) -> dict:
    if kind is not None and kind not in KINDS:
        raise ValueError("Invalid tag kind")
    with projection.engine.connect() as db, localcontext() as ctx:
        ctx.prec = 96
        operating = _check_ready(db)
        op_prec = int(
            dict(db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()).get(operating, 2)
        )
        rates = _load_rates(db, operating)

        labels = {}
        for r in db.exec_driver_sql(
            "SELECT kind,slug,display_name,color,created_at FROM app_tag_labels"
        ).mappings():
            if kind and r["kind"] != kind:
                continue
            labels[(r["kind"], r["slug"])] = dict(r)

        stats: dict[tuple[str, str], dict] = {}

        def ensure(k: str, s: str):
            if (k, s) not in stats:
                lbl = labels.get((k, s))
                stats[(k, s)] = {
                    "kind": k,
                    "slug": s,
                    "display_name": lbl["display_name"] if lbl else s,
                    "color": lbl["color"] if lbl else None,
                    "tx_ids": set(),
                    "expenses": Decimal(0),
                    "income": Decimal(0),
                    "incomplete": False,
                }
            return stats[(k, s)]

        for k, s in labels:
            ensure(k, s)

        def aggregate(k: str, table: str, col: str):
            rows = db.exec_driver_sql(
                f"""SELECT x.{col},t.id,t.tx_date,p.root_type,p.currency,p.amount_dec,
                           p.price_dec,p.total_price_dec,p.price_currency
                    FROM {table} x
                    JOIN proj_transactions t ON t.id=x.transaction_id
                    JOIN proj_postings p ON p.transaction_id=t.id"""
            ).all()
            for s, tid, d_str, root, code, raw_amt, unit_p, total_p, quote in rows:
                if k == "link" and (s.startswith("refund-") or s.startswith("reimb-")):
                    continue
                bucket = ensure(k, s)
                bucket["tx_ids"].add(tid)
                if root not in ("Expenses", "Income"):
                    continue
                amt = Decimal(raw_amt)
                is_inc = root == "Income"
                signed = amt.copy_negate() if is_inc else amt
                conv = rates.flow(
                    signed,
                    code,
                    date.fromisoformat(d_str),
                    price=Decimal(unit_p) if unit_p else None,
                    total=Decimal(total_p) if total_p else None,
                    quote=quote,
                )
                if conv is None:
                    bucket["incomplete"] = True
                elif is_inc:
                    bucket["income"] += conv
                else:
                    bucket["expenses"] += conv

        if kind in (None, "tag"):
            aggregate("tag", "proj_tags", "tag")
        if kind in (None, "link"):
            aggregate("link", "proj_links", "link")

    items = []
    for bucket in stats.values():
        inc_q = quantize_decimal(bucket["income"], op_prec)
        exp_q = quantize_decimal(bucket["expenses"], op_prec)
        items.append(
            {
                "kind": bucket["kind"],
                "slug": bucket["slug"],
                "display_name": bucket["display_name"],
                "color": bucket["color"],
                "tx_count": len(bucket["tx_ids"]),
                "expenses": None if bucket["incomplete"] else decimal_text(exp_q),
                "income": None if bucket["incomplete"] else decimal_text(inc_q),
                "net": None if bucket["incomplete"] else decimal_text(inc_q - exp_q),
            }
        )
    items.sort(key=lambda x: (-x["tx_count"], x["display_name"], x["slug"]))
    return {"operating_currency": operating, "items": items}


def create_tag_label(
    projection: Projection,
    *,
    kind: str,
    display_name: str,
    custom_slug: str | None = None,
    color: str | None = None,
) -> dict:
    if kind not in KINDS:
        raise ValueError("Invalid kind")
    clean_name = display_name.strip()
    if not clean_name or len(clean_name) > 40 or any(ord(c) < 32 for c in clean_name):
        raise ValueError("Invalid display_name")
    final_slug = validate_slug(custom_slug.strip()) if custom_slug and custom_slug.strip() else generate_ascii_slug(clean_name, kind)
    if kind == "link" and (final_slug.startswith("refund-") or final_slug.startswith("reimb-")):
        raise ValueError("Reserved link prefix")
    clean_color = color.strip() if isinstance(color, str) and color.strip() else None
    now = _now()
    with projection.engine.begin() as db:
        db.exec_driver_sql(
            """INSERT OR REPLACE INTO app_tag_labels (kind,slug,display_name,color,created_at)
               VALUES (?,?,?,?,?)""",
            (kind, final_slug, clean_name, clean_color, now),
        )
    return {
        "kind": kind,
        "slug": final_slug,
        "display_name": clean_name,
        "color": clean_color,
    }


def update_tag_label(
    projection: Projection,
    kind: str,
    slug_val: str,
    *,
    display_name: str,
    color: str | None = None,
) -> dict:
    return create_tag_label(
        projection,
        kind=kind,
        display_name=display_name,
        custom_slug=slug_val,
        color=color,
    )


def tag_timeline(projection: Projection, kind: str, slug_val: str) -> dict:
    if kind not in KINDS:
        raise ValueError("Invalid kind")
    slug_val = validate_slug(slug_val)
    table = "proj_tags" if kind == "tag" else "proj_links"
    col = "tag" if kind == "tag" else "link"

    with projection.engine.connect() as db, localcontext() as ctx:
        ctx.prec = 96
        operating = _check_ready(db)
        op_prec = int(
            dict(db.exec_driver_sql("SELECT code,precision FROM proj_commodities").all()).get(operating, 2)
        )
        rates = _load_rates(db, operating)
        lbl = db.exec_driver_sql(
            "SELECT display_name,color FROM app_tag_labels WHERE kind=? AND slug=?",
            (kind, slug_val),
        ).mappings().first()

        tx_rows = db.exec_driver_sql(
            f"""SELECT t.id,t.tx_date,t.flag,t.tx_kind,t.is_complex,t.payee,t.narration,t.content_hash
                FROM {table} x JOIN proj_transactions t ON t.id=x.transaction_id
                WHERE x.{col}=?
                ORDER BY t.tx_date DESC, t.id DESC""",
            (slug_val,),
        ).mappings().all()
        items = _hydrate_transactions(db, [dict(r) for r in tx_rows])

        exp_total = Decimal(0)
        inc_total = Decimal(0)
        incomplete = False
        for tx in items:
            day = date.fromisoformat(tx["tx_date"])
            for p in tx["postings"]:
                if p["root_type"] not in ("Expenses", "Income"):
                    continue
                is_inc = p["root_type"] == "Income"
                amt = Decimal(p["amount"])
                signed = amt.copy_negate() if is_inc else amt
                conv = rates.flow(
                    signed,
                    p["currency"],
                    day,
                    price=Decimal(p["price"]) if p["price"] else None,
                    total=Decimal(p["total_price"]) if p["total_price"] else None,
                    quote=p["price_currency"],
                )
                if conv is None:
                    incomplete = True
                elif is_inc:
                    inc_total += conv
                else:
                    exp_total += conv

    inc_q = quantize_decimal(inc_total, op_prec)
    exp_q = quantize_decimal(exp_total, op_prec)
    return {
        "kind": kind,
        "slug": slug_val,
        "display_name": lbl["display_name"] if lbl else slug_val,
        "color": lbl["color"] if lbl else None,
        "operating_currency": operating,
        "tx_count": len(items),
        "expenses": None if incomplete else decimal_text(exp_q),
        "income": None if incomplete else decimal_text(inc_q),
        "net": None if incomplete else decimal_text(inc_q - exp_q),
        "transactions": items,
    }
