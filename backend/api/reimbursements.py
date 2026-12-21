"""v5 reimbursement / AA endpoints."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.loader_adapter import InvalidLedger
from backend.persistence.projection import RebuildFailed
from backend.services.v5_reimbursements import (
    ReimbursementNotFound,
    create_advance,
    list_reimbursements,
    settle_reimbursement,
)
from backend.services.v5_summary import ProjectionDirty


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]
PositiveAmount = Annotated[str, Field(pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")]


class AdvanceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Day
    receivable_account: str = Field(min_length=1, max_length=512)
    funding_account: str = Field(min_length=1, max_length=512)
    reimbursable_amount: PositiveAmount
    currency: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,23}$")
    narration: str = Field(default="", max_length=500)
    payee: str | None = Field(default=None, max_length=200)
    self_amount: PositiveAmount | None = None
    self_category: str | None = Field(default=None, max_length=512)
    tags: list[str] = Field(default_factory=list, max_length=20)


class SettleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link: str = Field(min_length=1, max_length=120)
    day: Day
    received_account: str | None = Field(default=None, max_length=512)
    recovered_amount: PositiveAmount | None = None
    expense_account: str | None = Field(default=None, max_length=512)
    absorbed_amount: PositiveAmount | None = None
    narration: str = Field(default="", max_length=500)
    payee: str | None = Field(default=None, max_length=200)


def register_reimbursements(app: FastAPI, writer: LedgerTransactionCoordinator):
    from backend.api.v5 import Operation

    @app.get("/api/v1/reimbursements")
    def get_reimbursements(status: str | None = None):
        try:
            return list_reimbursements(writer.projection, status_filter=status)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.post("/api/v1/reimbursements/advance", response_model=Operation)
    def post_advance(payload: AdvanceCreate, x_operation_id: UUID = Header()):
        try:
            return create_advance(
                writer,
                x_operation_id,
                day=payload.day,
                receivable_account=payload.receivable_account,
                funding_account=payload.funding_account,
                reimbursable_amount=payload.reimbursable_amount,
                currency=payload.currency,
                narration=payload.narration,
                payee=payload.payee,
                self_amount=payload.self_amount,
                self_category=payload.self_category,
                tags=payload.tags,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_REIMBURSEMENT"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.post("/api/v1/reimbursements/settle", response_model=Operation)
    def post_settle(payload: SettleRequest, x_operation_id: UUID = Header()):
        try:
            return settle_reimbursement(
                writer,
                x_operation_id,
                link=payload.link,
                day=payload.day,
                received_account=payload.received_account,
                recovered_amount=payload.recovered_amount,
                expense_account=payload.expense_account,
                absorbed_amount=payload.absorbed_amount,
                narration=payload.narration,
                payee=payload.payee,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ReimbursementNotFound:
            return JSONResponse({"code": "REIMBURSEMENT_NOT_FOUND"}, status_code=404)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_SETTLEMENT"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)
