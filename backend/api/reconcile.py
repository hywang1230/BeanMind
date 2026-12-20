"""v5 balance reconciliation and assertion endpoints."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.loader_adapter import InvalidLedger
from backend.persistence.projection import RebuildFailed
from backend.services.v5_reconcile import (
    AccountNotFound,
    BalanceDiffExists,
    commit_reconciliation,
    list_assertions,
    reconcile_preview,
)
from backend.services.v5_summary import ProjectionDirty


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]
SignedAmount = Annotated[str, Field(pattern=r"^-?[0-9]{1,24}(\.[0-9]{1,18})?$")]


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assert_date: Day
    currency: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,23}$")
    actual_balance: SignedAmount
    strategy: Literal["assert_only", "explicit_adjustment", "pad_advanced"] = "assert_only"
    adjustment_account: str | None = Field(default=None, max_length=512)
    narration: str = Field(default="余额对账调整", max_length=500)
    confirm_pad: StrictBool = False


def register_reconcile(app: FastAPI, writer: LedgerTransactionCoordinator):
    from backend.api.v5 import Operation

    @app.get("/api/v1/assertions")
    def get_assertions(account: str | None = None):
        try:
            return {"assertions": list_assertions(writer.projection, account_name=account)}
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.get("/api/v1/accounts/{name}/reconcile-preview")
    def get_reconcile_preview(
        name: str,
        assert_date: Day,
        currency: str,
        actual_balance: str | None = None,
    ):
        try:
            return reconcile_preview(
                writer.projection,
                name,
                assert_date=assert_date,
                currency=currency,
                actual_balance=actual_balance,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except AccountNotFound:
            return JSONResponse({"code": "ACCOUNT_NOT_FOUND"}, status_code=404)
        except ValueError:
            return JSONResponse({"code": "INVALID_RECONCILE_INPUT"}, status_code=422)

    @app.post("/api/v1/accounts/{name}/reconcile", response_model=Operation)
    def post_reconcile(
        name: str,
        payload: ReconcileRequest,
        x_operation_id: UUID = Header(),
    ):
        try:
            return commit_reconciliation(
                writer,
                x_operation_id,
                name,
                assert_date=payload.assert_date,
                currency=payload.currency,
                actual_balance=payload.actual_balance,
                strategy=payload.strategy,
                adjustment_account=payload.adjustment_account,
                narration=payload.narration,
                confirm_pad=payload.confirm_pad,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except AccountNotFound:
            return JSONResponse({"code": "ACCOUNT_NOT_FOUND"}, status_code=404)
        except BalanceDiffExists as exc:
            return JSONResponse(
                {"code": "BALANCE_DIFF_EXISTS", "details": exc.details},
                status_code=422,
            )
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RECONCILE_INPUT"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)
