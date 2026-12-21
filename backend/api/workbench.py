"""v5 workbench API: flag toggle, batch operations, anti-drift source slice, and always-on health diagnostics."""

from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.loader_adapter import InvalidLedger
from backend.persistence.projection import RebuildFailed
from backend.services.v5_summary import ProjectionDirty
from backend.services.v5_transactions import (
    ComplexTransactionReadonly,
    OptimisticLockConflict,
    TransactionNotFound,
)
from backend.services.v5_workbench import (
    SourceDriftDetected,
    batch_update_transactions,
    get_transaction_source,
    patch_transaction_flag,
    system_health,
)


class FlagPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    flag: Literal["*", "!"]


class BatchUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=100)
    action: Literal["set_flag", "add_tag", "replace_category"]
    flag: Literal["*", "!"] | None = None
    tag: str | None = Field(default=None, max_length=60)
    to_account: str | None = Field(default=None, max_length=512)
    from_account: str | None = Field(default=None, max_length=512)


def register_workbench(app: FastAPI, writer: LedgerTransactionCoordinator):
    from backend.api.v5 import Operation

    @app.get("/api/v1/transactions/{tx_id}/source")
    def get_source(tx_id: str):
        try:
            return get_transaction_source(writer.projection, tx_id)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except TransactionNotFound:
            return JSONResponse({"code": "TRANSACTION_NOT_FOUND"}, status_code=404)
        except SourceDriftDetected:
            return JSONResponse({"code": "SOURCE_DRIFT_DETECTED"}, status_code=409)

    @app.patch("/api/v1/transactions/{tx_id}/flag", response_model=Operation)
    def patch_flag(
        tx_id: str,
        payload: FlagPatch,
        x_operation_id: UUID = Header(),
        if_match: str | None = Header(default=None),
    ):
        try:
            return patch_transaction_flag(
                writer, x_operation_id, tx_id, payload.flag, if_match=if_match
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except TransactionNotFound:
            return JSONResponse({"code": "TRANSACTION_NOT_FOUND"}, status_code=404)
        except ComplexTransactionReadonly:
            return JSONResponse({"code": "COMPLEX_TRANSACTION_READONLY"}, status_code=422)
        except OptimisticLockConflict:
            return JSONResponse({"code": "OPTIMISTIC_LOCK_CONFLICT"}, status_code=409)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_TRANSACTION"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.post("/api/v1/transactions/batch", response_model=Operation)
    def post_batch(payload: BatchUpdateRequest, x_operation_id: UUID = Header()):
        try:
            return batch_update_transactions(
                writer,
                x_operation_id,
                ids=payload.ids,
                action=payload.action,
                flag=payload.flag,
                tag=payload.tag,
                to_account=payload.to_account,
                from_account=payload.from_account,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except TransactionNotFound:
            return JSONResponse({"code": "TRANSACTION_NOT_FOUND"}, status_code=404)
        except ComplexTransactionReadonly:
            return JSONResponse({"code": "COMPLEX_TRANSACTION_READONLY"}, status_code=422)
        except OptimisticLockConflict:
            return JSONResponse({"code": "OPTIMISTIC_LOCK_CONFLICT"}, status_code=409)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_BATCH_OPERATION"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.get("/api/v1/system/health")
    def get_health():
        return system_health(writer.projection)
