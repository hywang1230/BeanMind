"""v5 recurring bookkeeping rules, cross-storage idempotent execution, and history preservation."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from uuid import UUID, uuid4

from backend.domain.finance import monthly_date, recurring_action
from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.ledger.format import is_valid_account, uuid7
from backend.persistence.database import decimal_text
from backend.persistence.projection import Projection
from backend.services.v5_summary import ProjectionDirty

FREQUENCIES = ("daily", "weekly", "monthly", "yearly")
MODES = ("auto", "confirm")
KINDS = ("expense", "income", "transfer")


class RecurringNotFound(LookupError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_ready(db):
    meta = dict(db.exec_driver_sql("SELECT key,value FROM proj_meta").all())
    if meta["state"] != "READY":
        raise ProjectionDirty()
    return meta["operating_currency"]


def _normalize_days(values: list[int] | None, fallback: int | None, low: int, high: int) -> list[int]:
    if values is not None:
        cleaned: set[int] = set()
        for v in values:
            if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
                raise ValueError("Invalid schedule day")
            cleaned.add(v)
        return sorted(cleaned)
    if fallback is not None:
        if isinstance(fallback, bool) or not isinstance(fallback, int) or not low <= fallback <= high:
            raise ValueError("Invalid schedule day")
        return [fallback]
    return []


def _parse_days_json(raw: str | None, fallback: int | None) -> list[int]:
    if raw:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return sorted({int(v) for v in parsed})
    return [int(fallback)] if fallback is not None else []


def next_occurrence(
    current: date,
    frequency: str,
    interval_val: int,
    day_of_month: int | None = None,
    days_of_month: list[int] | None = None,
    days_of_week: list[int] | None = None,
) -> date:
    if interval_val < 1:
        raise ValueError("Invalid interval")
    if frequency == "daily":
        return current + timedelta(days=interval_val)
    if frequency == "weekly":
        weekdays = sorted(set(days_of_week)) if days_of_week else [current.weekday()]
        curr_monday = current - timedelta(days=current.weekday())
        if len(weekdays) > 1:
            for wd in weekdays:
                if wd > current.weekday():
                    return curr_monday + timedelta(days=wd)
        return curr_monday + timedelta(weeks=interval_val, days=weekdays[0])
    if frequency == "monthly":
        month_days = (
            sorted(set(days_of_month))
            if days_of_month
            else [day_of_month if day_of_month is not None else current.day]
        )
        if len(month_days) > 1:
            curr_candidates = sorted({monthly_date(current.year, current.month, d) for d in month_days})
            for cand in curr_candidates:
                if cand > current:
                    return cand
        total_months = (current.year * 12 + (current.month - 1)) + interval_val
        y, m = divmod(total_months, 12)
        return min(monthly_date(y, m + 1, d) for d in month_days)
    if frequency == "yearly":
        y = current.year + interval_val
        return monthly_date(y, current.month, day_of_month or current.day)
    raise ValueError("Invalid frequency")


def _validate_rule_payload(tx_kind: str, payload: dict) -> dict:
    if tx_kind not in KINDS:
        raise ValueError("Invalid tx_kind")
    if not isinstance(payload, dict):
        raise ValueError("Invalid payload")
    acct = payload.get("account", "")
    if not isinstance(acct, str) or not is_valid_account(acct):
        raise ValueError("Invalid funding account")
    if tx_kind == "transfer":
        target = payload.get("to_account", "")
        if not isinstance(target, str) or not is_valid_account(target) or target == acct:
            raise ValueError("Invalid transfer target account")
    else:
        cat = payload.get("category", "")
        expected_prefix = "Income:" if tx_kind == "income" else "Expenses:"
        if not isinstance(cat, str) or not cat.startswith(expected_prefix) or not is_valid_account(cat):
            raise ValueError("Invalid category account")
    try:
        dec = Decimal(str(payload.get("amount", "")))
    except InvalidOperation as exc:
        raise ValueError("Invalid amount") from exc
    if not dec.is_finite() or dec <= 0:
        raise ValueError("Amount must be positive")
    currency = (payload.get("currency") or "CNY").strip().upper()
    if not currency.isascii() or not currency.isalnum():
        raise ValueError("Invalid currency")
    payee = (payload.get("payee") or "").strip() or None
    narration = (payload.get("narration") or "").strip()
    if any(ord(c) < 32 for c in narration) or (payee and any(ord(c) < 32 for c in payee)):
        raise ValueError("Invalid text")
    clean = {
        "account": acct,
        "amount": decimal_text(dec),
        "currency": currency,
        "narration": narration,
        **({"payee": payee} if payee else {}),
        **({"to_account": payload["to_account"]} if tx_kind == "transfer" else {"category": payload["category"]}),
    }
    return clean


def _rule_row(row) -> dict:
    freq = row["frequency"]
    days_of_month = _parse_days_json(row["days_of_month_json"], row["day_of_month"]) if freq == "monthly" else []
    days_of_week = _parse_days_json(row["days_of_week_json"], row["day_of_week"]) if freq == "weekly" else []
    return {
        "id": row["id"],
        "name": row["name"],
        "mode": row["mode"],
        "tx_kind": row["tx_kind"],
        "payload": json.loads(row["payload_json"]),
        "frequency": freq,
        "interval_val": int(row["interval_val"]),
        "day_of_month": row["day_of_month"],
        "day_of_week": row["day_of_week"],
        "days_of_month": days_of_month,
        "days_of_week": days_of_week,
        "start_date": row["start_date"],
        "end_date": row["end_date"],
        "next_run_date": row["next_run_date"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _run_row(row) -> dict:
    return {
        "id": row["id"],
        "rule_id": row["rule_id"],
        "rule_name_snap": row["rule_name_snap"],
        "scheduled_date": row["scheduled_date"],
        "status": row["status"],
        "transaction_id": row["transaction_id"],
        "error_message": row["error_message"],
        "executed_at": row["executed_at"],
    }


def list_rules(projection: Projection) -> list[dict]:
    with projection.engine.connect() as db:
        rows = db.exec_driver_sql(
            "SELECT * FROM app_recurring_rules ORDER BY is_active DESC, next_run_date ASC, created_at DESC"
        ).mappings().all()
    return [_rule_row(r) for r in rows]


def list_runs(projection: Projection, *, status: str | None = None, limit: int = 100) -> list[dict]:
    with projection.engine.connect() as db:
        if status:
            rows = db.exec_driver_sql(
                "SELECT * FROM app_recurring_runs WHERE status=? ORDER BY scheduled_date DESC, id DESC LIMIT ?",
                (status, limit),
            ).mappings().all()
        else:
            rows = db.exec_driver_sql(
                "SELECT * FROM app_recurring_runs ORDER BY scheduled_date DESC, id DESC LIMIT ?",
                (limit,),
            ).mappings().all()
    return [_run_row(r) for r in rows]


def _first_run_date(
    start_date: date,
    frequency: str,
    interval_val: int,
    day_of_month: int | None = None,
    days_of_month: list[int] | None = None,
    days_of_week: list[int] | None = None,
) -> date:
    if frequency == "weekly" and days_of_week:
        weekdays = sorted(set(days_of_week))
        week_monday = start_date - timedelta(days=start_date.weekday())
        for wd in weekdays:
            cand = week_monday + timedelta(days=wd)
            if cand >= start_date:
                return cand
        return week_monday + timedelta(weeks=interval_val, days=weekdays[0])
    if frequency == "monthly" and (days_of_month or day_of_month is not None):
        month_days = sorted(set(days_of_month)) if days_of_month else [day_of_month]
        candidates = sorted({monthly_date(start_date.year, start_date.month, d) for d in month_days})
        for cand in candidates:
            if cand >= start_date:
                return cand
        total_months = (start_date.year * 12 + (start_date.month - 1)) + interval_val
        y, m = divmod(total_months, 12)
        return min(monthly_date(y, m + 1, d) for d in month_days)
    return start_date


def _resolve_schedule_days(
    frequency: str,
    day_of_month: int | None,
    day_of_week: int | None,
    days_of_month: list[int] | None,
    days_of_week: list[int] | None,
) -> tuple[int | None, int | None, list[int], list[int]]:
    if frequency == "monthly":
        norm_months = _normalize_days(days_of_month, day_of_month, 1, 31)
        return (norm_months[0] if norm_months else None), None, norm_months, []
    if frequency == "weekly":
        norm_weeks = _normalize_days(days_of_week, day_of_week, 0, 6)
        return None, (norm_weeks[0] if norm_weeks else None), [], norm_weeks
    if frequency == "yearly":
        norm_months = _normalize_days(None, day_of_month, 1, 31)
        return (norm_months[0] if norm_months else None), None, [], []
    return None, None, [], []


def create_rule(
    projection: Projection,
    *,
    name: str,
    mode: str,
    tx_kind: str,
    payload: dict,
    frequency: str,
    interval_val: int = 1,
    day_of_month: int | None = None,
    day_of_week: int | None = None,
    days_of_month: list[int] | None = None,
    days_of_week: list[int] | None = None,
    start_date: date,
    end_date: date | None = None,
    is_active: bool = True,
) -> dict:
    clean_name = name.strip()
    if (
        not clean_name
        or len(clean_name) > 60
        or any(ord(c) < 32 for c in clean_name)
        or mode not in MODES
        or frequency not in FREQUENCIES
        or interval_val < 1
        or (day_of_month is not None and not 1 <= day_of_month <= 31)
        or (day_of_week is not None and not 0 <= day_of_week <= 6)
        or (end_date is not None and end_date < start_date)
    ):
        raise ValueError("Invalid recurring rule")
    clean_payload = _validate_rule_payload(tx_kind, payload)
    dom_col, dow_col, norm_months, norm_weeks = _resolve_schedule_days(
        frequency, day_of_month, day_of_week, days_of_month, days_of_week
    )
    first_run = _first_run_date(
        start_date,
        frequency,
        interval_val,
        dom_col,
        days_of_month=norm_months or None,
        days_of_week=norm_weeks or None,
    )
    next_run_str = None if (end_date and first_run > end_date) else first_run.isoformat()
    rid = str(uuid7())
    now = _now()
    with projection.engine.begin() as db:
        db.exec_driver_sql(
            """INSERT INTO app_recurring_rules
               (id,name,mode,tx_kind,payload_json,frequency,interval_val,day_of_month,day_of_week,
                days_of_month_json,days_of_week_json,start_date,end_date,next_run_date,is_active,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                rid,
                clean_name,
                mode,
                tx_kind,
                json.dumps(clean_payload, ensure_ascii=False, sort_keys=True),
                frequency,
                int(interval_val),
                dom_col,
                dow_col,
                json.dumps(norm_months) if norm_months else None,
                json.dumps(norm_weeks) if norm_weeks else None,
                start_date.isoformat(),
                end_date.isoformat() if end_date else None,
                next_run_str,
                int(bool(is_active)),
                now,
                now,
            ),
        )
        row = db.exec_driver_sql("SELECT * FROM app_recurring_rules WHERE id=?", (rid,)).mappings().one()
    return _rule_row(row)


def update_rule(
    projection: Projection,
    rule_id: str,
    *,
    name: str,
    mode: str,
    tx_kind: str,
    payload: dict,
    frequency: str,
    interval_val: int = 1,
    day_of_month: int | None = None,
    day_of_week: int | None = None,
    days_of_month: list[int] | None = None,
    days_of_week: list[int] | None = None,
    start_date: date,
    end_date: date | None = None,
    is_active: bool = True,
) -> dict:
    clean_name = name.strip()
    if (
        not clean_name
        or len(clean_name) > 60
        or any(ord(c) < 32 for c in clean_name)
        or mode not in MODES
        or frequency not in FREQUENCIES
        or interval_val < 1
        or (day_of_month is not None and not 1 <= day_of_month <= 31)
        or (day_of_week is not None and not 0 <= day_of_week <= 6)
        or (end_date is not None and end_date < start_date)
    ):
        raise ValueError("Invalid recurring rule")
    clean_payload = _validate_rule_payload(tx_kind, payload)
    dom_col, dow_col, norm_months, norm_weeks = _resolve_schedule_days(
        frequency, day_of_month, day_of_week, days_of_month, days_of_week
    )
    now = _now()
    with projection.engine.begin() as db:
        existing = db.exec_driver_sql(
            """SELECT frequency,interval_val,day_of_month,day_of_week,
                      days_of_month_json,days_of_week_json,start_date,end_date,next_run_date
               FROM app_recurring_rules WHERE id=?""",
            (rule_id,),
        ).mappings().first()
        if not existing:
            raise RecurringNotFound(rule_id)
        prev_months = _parse_days_json(existing["days_of_month_json"], existing["day_of_month"]) if existing["frequency"] == "monthly" else []
        prev_weeks = _parse_days_json(existing["days_of_week_json"], existing["day_of_week"]) if existing["frequency"] == "weekly" else []
        schedule_changed = (
            existing["frequency"] != frequency
            or int(existing["interval_val"]) != int(interval_val)
            or existing["day_of_month"] != dom_col
            or existing["day_of_week"] != dow_col
            or prev_months != norm_months
            or prev_weeks != norm_weeks
            or existing["start_date"] != start_date.isoformat()
        )
        if existing["next_run_date"] and not schedule_changed:
            candidate = date.fromisoformat(existing["next_run_date"])
        else:
            first_run = _first_run_date(
                start_date,
                frequency,
                interval_val,
                dom_col,
                days_of_month=norm_months or None,
                days_of_week=norm_weeks or None,
            )
            last_run_str = db.exec_driver_sql(
                "SELECT MAX(scheduled_date) FROM app_recurring_runs WHERE rule_id=?",
                (rule_id,),
            ).scalar()
            last_tx_str = db.exec_driver_sql(
                "SELECT MAX(scheduled_date) FROM proj_transactions WHERE recurring_rule_id=?",
                (rule_id,),
            ).scalar()
            last_sched_str = max((s for s in (last_run_str, last_tx_str) if s), default=None)
            if last_sched_str:
                after_last = next_occurrence(
                    date.fromisoformat(last_sched_str),
                    frequency,
                    interval_val,
                    dom_col,
                    days_of_month=norm_months or None,
                    days_of_week=norm_weeks or None,
                )
                candidate = max(first_run, after_last)
            else:
                candidate = first_run
        next_run_str = None if (end_date is not None and candidate > end_date) else candidate.isoformat()
        db.exec_driver_sql(
            """UPDATE app_recurring_rules
               SET name=?,mode=?,tx_kind=?,payload_json=?,frequency=?,interval_val=?,
                   day_of_month=?,day_of_week=?,days_of_month_json=?,days_of_week_json=?,
                   start_date=?,end_date=?,next_run_date=?,is_active=?,updated_at=?
               WHERE id=?""",
            (
                clean_name,
                mode,
                tx_kind,
                json.dumps(clean_payload, ensure_ascii=False, sort_keys=True),
                frequency,
                int(interval_val),
                dom_col,
                dow_col,
                json.dumps(norm_months) if norm_months else None,
                json.dumps(norm_weeks) if norm_weeks else None,
                start_date.isoformat(),
                end_date.isoformat() if end_date else None,
                next_run_str,
                int(bool(is_active)),
                now,
                rule_id,
            ),
        )
        row = db.exec_driver_sql("SELECT * FROM app_recurring_rules WHERE id=?", (rule_id,)).mappings().one()
    return _rule_row(row)


def delete_rule(projection: Projection, rule_id: str) -> bool:
    """Delete rule while preserving app_recurring_runs via ON DELETE SET NULL + rule_name_snap."""
    with projection.engine.begin() as db:
        res = db.exec_driver_sql("DELETE FROM app_recurring_rules WHERE id=?", (rule_id,))
        return res.rowcount > 0


def _post_recurring_tx(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    rule: dict,
    *,
    post_day: date,
    scheduled_day: date | None,
    amount_override: str | None = None,
) -> dict:
    p = rule["payload"]
    amt = Decimal(amount_override) if amount_override else Decimal(p["amount"])
    if not amt.is_finite() or amt <= 0:
        raise ValueError("Invalid recurring amount")
    curr = p["currency"]
    if rule["tx_kind"] == "expense":
        debit, credit = p["category"], p["account"]
    elif rule["tx_kind"] == "income":
        debit, credit = p["account"], p["category"]
    else:
        debit, credit = p["to_account"], p["account"]

    meta = {}
    if scheduled_day is not None:
        meta["bm_recurring_rule"] = rule["id"]
        meta["bm_scheduled_date"] = scheduled_day.isoformat()

    return writer.append_transaction(
        operation_id,
        post_day,
        [
            {"account": debit, "amount": amt, "currency": curr},
            {"account": credit, "amount": amt.copy_negate(), "currency": curr},
        ],
        p.get("narration") or rule["name"],
        payee=p.get("payee"),
        tags=["recurring"],
        tx_kind=rule["tx_kind"],
        meta=meta or None,
        op_type="recurring_post",
    )


def _advance_next_run(db, rule: dict, from_day: date):
    nxt = next_occurrence(
        from_day,
        rule["frequency"],
        rule["interval_val"],
        rule["day_of_month"],
        days_of_month=rule.get("days_of_month") or None,
        days_of_week=rule.get("days_of_week") or None,
    )
    end_d = date.fromisoformat(rule["end_date"]) if rule["end_date"] else None
    nxt_str = None if (end_d and nxt > end_d) else nxt.isoformat()
    db.exec_driver_sql(
        "UPDATE app_recurring_rules SET next_run_date=?,updated_at=? WHERE id=?",
        (nxt_str, _now(), rule["id"]),
    )


def scan_due_rules(writer: LedgerTransactionCoordinator, *, as_of: date | None = None) -> dict:
    """Deterministic due scan with Beancount cross-storage idempotency & >7d pending_confirm guard."""
    today = as_of or date.today()
    executed: list[dict] = []
    pending: list[dict] = []
    reconciled_existing: list[str] = []

    with writer.engine.connect() as db:
        _check_ready(db)
        rules = [
            _rule_row(r)
            for r in db.exec_driver_sql(
                "SELECT * FROM app_recurring_rules WHERE is_active=1 AND next_run_date IS NOT NULL ORDER BY next_run_date ASC"
            ).mappings().all()
        ]

    for rule in rules:
        cursor_str = rule["next_run_date"]
        steps = 0
        while cursor_str and steps < 60:
            steps += 1
            sched = date.fromisoformat(cursor_str)
            if sched > today:
                break

            with writer.engine.connect() as db:
                ledger_id = db.exec_driver_sql(
                    "SELECT id FROM proj_transactions WHERE recurring_rule_id=? AND scheduled_date=? LIMIT 1",
                    (rule["id"], cursor_str),
                ).scalar()
                existing_run = db.exec_driver_sql(
                    "SELECT id,status,transaction_id FROM app_recurring_runs WHERE rule_id=? AND scheduled_date=?",
                    (rule["id"], cursor_str),
                ).mappings().first()

            decision = recurring_action(
                rule["mode"],
                today,
                sched,
                ledger_id=ledger_id,
                run_status=existing_run["status"] if existing_run else None,
            )

            if decision == "already_posted":
                with writer.engine.begin() as db:
                    if existing_run:
                        db.exec_driver_sql(
                            "UPDATE app_recurring_runs SET status='executed',transaction_id=?,executed_at=COALESCE(executed_at,?) WHERE id=?",
                            (ledger_id, _now(), existing_run["id"]),
                        )
                    else:
                        db.exec_driver_sql(
                            """INSERT INTO app_recurring_runs
                               (id,rule_id,rule_name_snap,scheduled_date,status,transaction_id,error_message,executed_at)
                               VALUES (?,?,?,?, 'executed',?,NULL,?)""",
                            (str(uuid7()), rule["id"], rule["name"], cursor_str, ledger_id, _now()),
                        )
                    _advance_next_run(db, rule, sched)
                reconciled_existing.append(f"{rule['id']}@{cursor_str}")
            elif decision == "preserve_history":
                with writer.engine.begin() as db:
                    _advance_next_run(db, rule, sched)
            elif decision == "execute":
                op = _post_recurring_tx(writer, uuid4(), rule, post_day=sched, scheduled_day=sched)
                run_id = str(uuid7())
                with writer.engine.begin() as db:
                    db.exec_driver_sql(
                        """INSERT INTO app_recurring_runs
                           (id,rule_id,rule_name_snap,scheduled_date,status,transaction_id,error_message,executed_at)
                           VALUES (?,?,?,?, 'executed',?,NULL,?)""",
                        (run_id, rule["id"], rule["name"], cursor_str, op["result_id"], _now()),
                    )
                    _advance_next_run(db, rule, sched)
                    row = db.exec_driver_sql("SELECT * FROM app_recurring_runs WHERE id=?", (run_id,)).mappings().one()
                executed.append(_run_row(row))
            elif decision == "pending_confirm":
                run_id = str(uuid7())
                with writer.engine.begin() as db:
                    db.exec_driver_sql(
                        """INSERT INTO app_recurring_runs
                           (id,rule_id,rule_name_snap,scheduled_date,status,transaction_id,error_message,executed_at)
                           VALUES (?,?,?,?, 'pending_confirm',NULL,NULL,NULL)""",
                        (run_id, rule["id"], rule["name"], cursor_str),
                    )
                    _advance_next_run(db, rule, sched)
                    row = db.exec_driver_sql("SELECT * FROM app_recurring_runs WHERE id=?", (run_id,)).mappings().one()
                pending.append(_run_row(row))
            else:
                break

            with writer.engine.connect() as db:
                cursor_str = db.exec_driver_sql(
                    "SELECT next_run_date FROM app_recurring_rules WHERE id=?", (rule["id"],)
                ).scalar()

    return {
        "executed": executed,
        "pending_confirm": pending,
        "reconciled_existing": reconciled_existing,
    }


def execute_rule_now(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    rule_id: str,
    *,
    day: date | None = None,
    as_scheduled: bool = True,
    amount_override: str | None = None,
) -> dict:
    post_day = day or date.today()
    with writer.engine.connect() as db:
        _check_ready(db)
        row = db.exec_driver_sql("SELECT * FROM app_recurring_rules WHERE id=?", (rule_id,)).mappings().first()
        if not row:
            raise RecurringNotFound(rule_id)
        rule = _rule_row(row)
        sched_day = date.fromisoformat(rule["next_run_date"]) if (as_scheduled and rule["next_run_date"]) else None
        if sched_day is not None:
            ledger_id = db.exec_driver_sql(
                "SELECT id FROM proj_transactions WHERE recurring_rule_id=? AND scheduled_date=? LIMIT 1",
                (rule_id, sched_day.isoformat()),
            ).scalar()
            if ledger_id:
                raise ValueError("Scheduled period already posted in ledger")

    op = _post_recurring_tx(
        writer,
        operation_id,
        rule,
        post_day=post_day,
        scheduled_day=sched_day,
        amount_override=amount_override,
    )
    run_id = str(uuid7())
    with writer.engine.begin() as db:
        if sched_day is not None:
            existing = db.exec_driver_sql(
                "SELECT id FROM app_recurring_runs WHERE rule_id=? AND scheduled_date=?",
                (rule_id, sched_day.isoformat()),
            ).scalar()
            if existing:
                db.exec_driver_sql(
                    "UPDATE app_recurring_runs SET status='executed',transaction_id=?,executed_at=? WHERE id=?",
                    (op["result_id"], _now(), existing),
                )
            else:
                db.exec_driver_sql(
                    """INSERT INTO app_recurring_runs
                       (id,rule_id,rule_name_snap,scheduled_date,status,transaction_id,error_message,executed_at)
                       VALUES (?,?,?,?, 'executed',?,NULL,?)""",
                    (run_id, rule_id, rule["name"], sched_day.isoformat(), op["result_id"], _now()),
                )
            _advance_next_run(db, rule, sched_day)
        else:
            # Extra execution outside scheduled period -> record without rule_id uniqueness collision or skip collision
            db.exec_driver_sql(
                """INSERT INTO app_recurring_runs
                   (id,rule_id,rule_name_snap,scheduled_date,status,transaction_id,error_message,executed_at)
                   VALUES (?,NULL,?,?, 'executed',?,NULL,?)""",
                (run_id, f"{rule['name']}（额外执行）", post_day.isoformat(), op["result_id"], _now()),
            )
    return op


def confirm_pending_run(
    writer: LedgerTransactionCoordinator,
    operation_id: UUID,
    run_id: str,
    *,
    day: date | None = None,
    amount_override: str | None = None,
) -> dict:
    with writer.engine.connect() as db:
        _check_ready(db)
        run = db.exec_driver_sql("SELECT * FROM app_recurring_runs WHERE id=?", (run_id,)).mappings().first()
        if not run:
            raise RecurringNotFound(run_id)
        if run["status"] != "pending_confirm":
            raise ValueError("Run is not pending_confirm")
        if not run["rule_id"]:
            raise ValueError("Rule deleted")
        rule_row = db.exec_driver_sql("SELECT * FROM app_recurring_rules WHERE id=?", (run["rule_id"],)).mappings().first()
        if not rule_row:
            raise RecurringNotFound(run["rule_id"])
        rule = _rule_row(rule_row)
        sched = date.fromisoformat(run["scheduled_date"])
        existing_ledger = db.exec_driver_sql(
            "SELECT id FROM proj_transactions WHERE recurring_rule_id=? AND scheduled_date=? LIMIT 1",
            (rule["id"], run["scheduled_date"]),
        ).scalar()

    if existing_ledger:
        with writer.engine.begin() as db:
            db.exec_driver_sql(
                "UPDATE app_recurring_runs SET status='executed',transaction_id=?,executed_at=? WHERE id=?",
                (existing_ledger, _now(), run_id),
            )
        return {
            "operation_id": operation_id,
            "op_type": "recurring_post",
            "state": "COMPLETED",
            "result_id": existing_ledger,
            "error_code": None,
        }

    op = _post_recurring_tx(
        writer,
        operation_id,
        rule,
        post_day=day or sched,
        scheduled_day=sched,
        amount_override=amount_override,
    )
    with writer.engine.begin() as db:
        db.exec_driver_sql(
            "UPDATE app_recurring_runs SET status='executed',transaction_id=?,executed_at=? WHERE id=?",
            (op["result_id"], _now(), run_id),
        )
    return op


def skip_pending_run(projection: Projection, run_id: str) -> dict:
    with projection.engine.begin() as db:
        run = db.exec_driver_sql("SELECT * FROM app_recurring_runs WHERE id=?", (run_id,)).mappings().first()
        if not run:
            raise RecurringNotFound(run_id)
        if run["status"] != "pending_confirm":
            raise ValueError("Run is not pending_confirm")
        db.exec_driver_sql(
            "UPDATE app_recurring_runs SET status='skipped',executed_at=? WHERE id=?",
            (_now(), run_id),
        )
        updated = db.exec_driver_sql("SELECT * FROM app_recurring_runs WHERE id=?", (run_id,)).mappings().one()
    return _run_row(updated)
