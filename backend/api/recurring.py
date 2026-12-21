"""v5 recurring bookkeeping API endpoints."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.loader_adapter import InvalidLedger
from backend.persistence.projection import RebuildFailed
from backend.services.v5_recurring import (
    RecurringNotFound,
    confirm_pending_run,
    create_rule,
    delete_rule,
    execute_rule_now,
    list_rules,
    list_runs,
    scan_due_rules,
    skip_pending_run,
    update_rule,
)
from backend.services.v5_summary import ProjectionDirty


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]
PositiveAmount = Annotated[str, Field(pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")]


class RecurringPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str = Field(min_length=1, max_length=512)
    category: str | None = Field(default=None, max_length=512)
    to_account: str | None = Field(default=None, max_length=512)
    amount: PositiveAmount
    currency: str = Field(default="CNY", pattern=r"^[A-Z][A-Z0-9]{1,23}$")
    payee: str | None = Field(default=None, max_length=200)
    narration: str = Field(default="", max_length=200)


class RecurringRuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    mode: Literal["auto", "confirm"] = "auto"
    tx_kind: Literal["expense", "income", "transfer"] = "expense"
    payload: RecurringPayload
    frequency: Literal["daily", "weekly", "monthly", "yearly"] = "monthly"
    interval_val: int = Field(default=1, strict=True, ge=1, le=365)
    day_of_month: int | None = Field(default=None, strict=True, ge=1, le=31)
    day_of_week: int | None = Field(default=None, strict=True, ge=0, le=6)
    days_of_month: list[Annotated[int, Field(strict=True, ge=1, le=31)]] | None = Field(default=None, max_length=31)
    days_of_week: list[Annotated[int, Field(strict=True, ge=0, le=6)]] | None = Field(default=None, max_length=7)
    start_date: Day
    end_date: Day | None = None
    is_active: StrictBool = True


class RecurringExecuteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Day | None = None
    as_scheduled: StrictBool = True
    amount_override: PositiveAmount | None = None


class RecurringConfirmInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Day | None = None
    amount_override: PositiveAmount | None = None


class RecurringScanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: Day | None = None


def register_recurring(app: FastAPI, writer: LedgerTransactionCoordinator):
    from backend.api.v5 import Operation

    @app.get("/api/v1/recurring/rules")
    def get_rules():
        return {"rules": list_rules(writer.projection)}

    @app.post("/api/v1/recurring/rules")
    def post_rule(payload: RecurringRuleInput):
        try:
            return create_rule(
                writer.projection,
                name=payload.name,
                mode=payload.mode,
                tx_kind=payload.tx_kind,
                payload=payload.payload.model_dump(exclude_none=True),
                frequency=payload.frequency,
                interval_val=payload.interval_val,
                day_of_month=payload.day_of_month,
                day_of_week=payload.day_of_week,
                days_of_month=payload.days_of_month,
                days_of_week=payload.days_of_week,
                start_date=payload.start_date,
                end_date=payload.end_date,
                is_active=payload.is_active,
            )
        except ValueError:
            return JSONResponse({"code": "INVALID_RECURRING_RULE"}, status_code=422)

    @app.put("/api/v1/recurring/rules/{rule_id}")
    def put_rule(rule_id: str, payload: RecurringRuleInput):
        try:
            return update_rule(
                writer.projection,
                rule_id,
                name=payload.name,
                mode=payload.mode,
                tx_kind=payload.tx_kind,
                payload=payload.payload.model_dump(exclude_none=True),
                frequency=payload.frequency,
                interval_val=payload.interval_val,
                day_of_month=payload.day_of_month,
                day_of_week=payload.day_of_week,
                days_of_month=payload.days_of_month,
                days_of_week=payload.days_of_week,
                start_date=payload.start_date,
                end_date=payload.end_date,
                is_active=payload.is_active,
            )
        except RecurringNotFound:
            return JSONResponse({"code": "RECURRING_RULE_NOT_FOUND"}, status_code=404)
        except ValueError:
            return JSONResponse({"code": "INVALID_RECURRING_RULE"}, status_code=422)

    @app.delete("/api/v1/recurring/rules/{rule_id}")
    def remove_rule(rule_id: str):
        if not delete_rule(writer.projection, rule_id):
            return JSONResponse({"code": "RECURRING_RULE_NOT_FOUND"}, status_code=404)
        return {"deleted": True, "id": rule_id}

    @app.get("/api/v1/recurring/runs")
    def get_runs(status: str | None = None):
        return {"runs": list_runs(writer.projection, status=status)}

    @app.post("/api/v1/recurring/scan")
    def post_scan(payload: RecurringScanInput | None = None):
        try:
            return scan_due_rules(writer, as_of=payload.as_of if payload else None)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RECURRING_RUN"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.post("/api/v1/recurring/rules/{rule_id}/execute", response_model=Operation)
    def post_execute(
        rule_id: str,
        payload: RecurringExecuteInput,
        x_operation_id: UUID = Header(),
    ):
        try:
            return execute_rule_now(
                writer,
                x_operation_id,
                rule_id,
                day=payload.day,
                as_scheduled=payload.as_scheduled,
                amount_override=payload.amount_override,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except RecurringNotFound:
            return JSONResponse({"code": "RECURRING_RULE_NOT_FOUND"}, status_code=404)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RECURRING_RUN"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.post("/api/v1/recurring/runs/{run_id}/confirm", response_model=Operation)
    def post_confirm_run(
        run_id: str,
        payload: RecurringConfirmInput,
        x_operation_id: UUID = Header(),
    ):
        try:
            return confirm_pending_run(
                writer,
                x_operation_id,
                run_id,
                day=payload.day,
                amount_override=payload.amount_override,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except RecurringNotFound:
            return JSONResponse({"code": "RECURRING_RUN_NOT_FOUND"}, status_code=404)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RECURRING_RUN"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.post("/api/v1/recurring/runs/{run_id}/skip")
    def post_skip_run(run_id: str):
        try:
            return skip_pending_run(writer.projection, run_id)
        except RecurringNotFound:
            return JSONResponse({"code": "RECURRING_RUN_NOT_FOUND"}, status_code=404)
        except ValueError:
            return JSONResponse({"code": "INVALID_RECURRING_RUN"}, status_code=422)
