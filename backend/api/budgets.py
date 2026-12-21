"""v5 multi-account monthly budget endpoints."""

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.services.v5_budgets import (
    BudgetAlreadyExists,
    BudgetConflict,
    OverlappingBudgetPattern,
    copy_previous_budget,
    get_monthly_budget,
    save_monthly_budget,
)
from backend.services.v5_summary import ProjectionDirty


class BudgetItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=60)
    account_patterns: list[str] = Field(min_length=1, max_length=30)
    amount: str = Field(pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")
    display_order: int = Field(default=0, strict=True, ge=0, le=10000)


class BudgetPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total_amount: str | None = Field(default=None, pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")
    items: list[BudgetItemInput] = Field(default_factory=list, max_length=100)


class BudgetCopyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    overwrite: StrictBool = False


class BudgetMissingRate(BaseModel):
    date: str
    currency: str
    amount: str


class BudgetItemView(BaseModel):
    id: str
    name: str
    account_patterns: list[str]
    amount: str
    display_order: int
    spent: str | None
    remaining: str | None
    percent: str | None
    daily_available: str | None
    status: str


class MonthlyBudgetView(BaseModel):
    year_month: str
    currency: str
    updated_at: str | None
    total_amount: str | None
    spent: str | None
    remaining: str | None
    percent: str | None
    daily_available: str | None
    status: str
    items: list[BudgetItemView]
    missing_exchange_rates: list[BudgetMissingRate]


def register_budgets(app: FastAPI, writer: LedgerTransactionCoordinator):
    @app.get("/api/v1/budgets/{year_month}", response_model=MonthlyBudgetView)
    def get_budget(year_month: str):
        try:
            return get_monthly_budget(writer.projection, year_month)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_BUDGET_MONTH"}, status_code=422)

    @app.put("/api/v1/budgets/{year_month}", response_model=MonthlyBudgetView)
    def put_budget(
        year_month: str,
        payload: BudgetPut,
        if_match: str | None = Header(default=None),
    ):
        try:
            return save_monthly_budget(
                writer.projection,
                year_month,
                total_amount=payload.total_amount,
                items=[i.model_dump() for i in payload.items],
                if_match=if_match,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except BudgetConflict:
            return JSONResponse({"code": "OPTIMISTIC_LOCK_CONFLICT"}, status_code=409)
        except OverlappingBudgetPattern as exc:
            return JSONResponse(
                {
                    "code": "OVERLAPPING_BUDGET_PATTERN",
                    "details": {"first": exc.first, "second": exc.second},
                },
                status_code=422,
            )
        except ValueError:
            return JSONResponse({"code": "INVALID_BUDGET"}, status_code=422)

    @app.post("/api/v1/budgets/{year_month}/copy-previous", response_model=MonthlyBudgetView)
    def post_copy_previous(year_month: str, payload: BudgetCopyRequest):
        try:
            return copy_previous_budget(
                writer.projection, year_month, overwrite=payload.overwrite
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except BudgetAlreadyExists:
            return JSONResponse({"code": "BUDGET_ALREADY_EXISTS"}, status_code=409)
        except ValueError:
            return JSONResponse({"code": "PREVIOUS_BUDGET_EMPTY"}, status_code=422)
