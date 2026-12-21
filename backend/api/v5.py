"""Isolated app factory. No implicit data directory or environment startup."""

from contextlib import asynccontextmanager
from datetime import date
from uuid import UUID
from pathlib import Path
from typing import Literal

from beancount.core import data
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.api.accounts import register_accounts
from backend.api.budgets import register_budgets
from backend.api.currencies import register_currencies
from backend.api.reconcile import register_reconcile
from backend.api.recurring import register_recurring
from backend.api.reimbursements import register_reimbursements
from backend.api.reports import register_reports
from backend.api.tags import register_tags
from backend.api.transactions import register_transactions
from backend.api.workbench import register_workbench
from backend.infrastructure.fx.safe_fx_client import SafeFxClient
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict

from backend.ledger.loader_adapter import InvalidLedger, load
from backend.persistence.projection import Projection, RebuildFailed
from backend.services.v5_bootstrap import bootstrap, templates
from backend.services.v5_summary import ProjectionDirty, summary
from backend.version import APP_VERSION


class ApiRootResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str
    version: str
    status: Literal["healthy"]


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ok"]


class PublicConfigResponse(BaseModel):
    """仅公开前端展示需要的非敏感单机状态，禁止泄露密钥、本地路径或 AI 字段。"""

    model_config = ConfigDict(extra="forbid")
    single_machine: Literal[True] = True
    backup_managed_externally: Literal[True] = True
    recurring_enabled: bool
    version: str = APP_VERSION


class Template(BaseModel):
    key: str
    alias: str
    kind: str


class SelectedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    alias: str = Field(min_length=1, max_length=60)
    balance: str = Field(default="0", pattern=r"^[0-9]{1,20}(\.[0-9]{1,2})?$")


class Bootstrap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    currency: Literal["CNY", "USD", "HKD", "JPY"]
    accounts: list[SelectedAccount] = Field(min_length=1, max_length=30)


class BootstrapStatus(BaseModel):
    state: Literal["empty", "initialized", "active"]
    operating_currency: str | None = None
    files: tuple[str, ...] = ()
    account_count: int = 0
    transaction_count: int = 0


class ProjectionStatus(BaseModel):
    state: Literal["READY", "DIRTY"]
    projection_version: int
    operating_currency: str | None
    drift: int | None = None


class MissingRate(BaseModel):
    kind: str
    date: date
    currency: str
    amount: str


class Summary(BaseModel):
    operating_currency: str
    income: str | None
    expenses: str | None
    net_assets: str | None
    missing_exchange_rates: list[MissingRate]


class Operation(BaseModel):
    operation_id: UUID
    op_type: str
    state: Literal[
        "PREPARED",
        "FILES_COMMITTED",
        "PROJECTION_PENDING",
        "PROJECTION_READY",
        "COMPLETED",
        "FAILED",
    ]
    result_id: str | None
    error_code: str | None


def create_app(
    root: Path,
    projection: Projection | None = None,
    *,
    fx_client: SafeFxClient | None = None,
    recurring_enabled: bool = False,
) -> FastAPI:
    writer = LedgerTransactionCoordinator(projection) if projection else None

    @asynccontextmanager
    async def lifespan(_app):
        if writer:
            writer.recover()
        yield

    app = FastAPI(title="BeanMind API", version=APP_VERSION, lifespan=lifespan)

    @app.get("/api", response_model=ApiRootResponse)
    def api_root() -> ApiRootResponse:
        return ApiRootResponse(
            message="Welcome to BeanMind API",
            version=APP_VERSION,
            status="healthy",
        )

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/api/config", response_model=PublicConfigResponse)
    def public_config() -> PublicConfigResponse:
        return PublicConfigResponse(
            single_machine=True,
            backup_managed_externally=True,
            recurring_enabled=recurring_enabled,
            version=APP_VERSION,
        )

    @app.get("/api/v1/system/bootstrap-status", response_model=BootstrapStatus)
    def bootstrap_status():
        try:
            if not root.is_symlink() and (not root.exists() or not any(root.iterdir())):
                return BootstrapStatus(state="empty")
            if projection is not None and not root.is_symlink():
                fast_status = projection.fast_bootstrap_status()
                if fast_status is not None:
                    return BootstrapStatus(**fast_status)
            snapshot = load(root)
        except (InvalidLedger, OSError, UnicodeError):
            return JSONResponse({"code": "LEDGER_INVALID"}, status_code=409)
        accounts = sum(isinstance(e, data.Open) for e in snapshot.entries)
        transactions = sum(isinstance(e, data.Transaction) for e in snapshot.entries)
        return BootstrapStatus(
            state="active" if accounts or transactions else "initialized",
            operating_currency=snapshot.currency,
            files=snapshot.paths,
            account_count=accounts,
            transaction_count=transactions,
        )

    if projection is not None and writer is not None:

        register_accounts(app, writer)
        register_transactions(app, writer)
        register_budgets(app, writer)
        register_currencies(app, writer, fx_client=fx_client)
        register_recurring(app, writer)
        register_reconcile(app, writer)
        register_reports(app, writer)
        register_reimbursements(app, writer)
        register_tags(app, writer)
        register_workbench(app, writer)
        app.get("/api/v1/system/bootstrap-templates", response_model=list[Template])(templates)

        @app.post("/api/v1/system/bootstrap", response_model=Operation)
        def initialize(payload: Bootstrap, x_operation_id: UUID = Header()):
            try:
                return bootstrap(
                    writer,
                    x_operation_id,
                    payload.day,
                    payload.currency,
                    [a.model_dump() for a in payload.accounts],
                )
            except WriteConflict:
                return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
            except ValueError:
                return JSONResponse({"code": "INVALID_BOOTSTRAP"}, status_code=422)
            except (Unconfirmed, OSError, RebuildFailed):
                return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

        @app.get("/api/v1/reports/summary", response_model=Summary)
        def financial_summary(first: date, last: date):
            try:
                return summary(projection, first, last)
            except ProjectionDirty:
                return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
            except ValueError:
                return JSONResponse({"code": "INVALID_REPORT_INPUT"}, status_code=422)

        @app.get("/api/v1/system/operations/{operation_id}", response_model=Operation)
        def operation(operation_id: UUID):
            result = writer.operation(operation_id)
            if result is None:
                return JSONResponse({"code": "OPERATION_NOT_FOUND"}, status_code=404)
            return result

        if projection.root.resolve() != root.resolve():
            raise ValueError("Projection root mismatch")
        prefix = "/api/v1/system/projection"
        app.get(prefix + "/status", response_model=ProjectionStatus)(projection.status)
        app.get(prefix + "/check", response_model=ProjectionStatus)(projection.check)

        @app.post(prefix + "/rebuild", response_model=ProjectionStatus)
        def rebuild():
            try:
                writer.recover()
                return projection.rebuild()
            except (WriteConflict, OSError, RebuildFailed):
                return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    return app
