"""v5 reports, analytics, deterministic monthly review, three financial statements & account ledger API."""

from datetime import date
from typing import Annotated, Literal

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BeforeValidator

from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.services.v5_reports import (
    account_period_ledger,
    cashflow_trend,
    daily_net_spending,
    financial_statement,
    monthly_review,
)
from backend.services.v5_summary import ProjectionDirty


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]


def register_reports(app: FastAPI, writer: LedgerTransactionCoordinator):
    @app.get("/api/v1/reports/daily-net")
    def get_daily_net(year_month: str):
        try:
            return daily_net_spending(writer.projection, year_month)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_REPORT_INPUT"}, status_code=422)

    @app.get("/api/v1/reports/trend")
    def get_trend(end_month: str, months: int = Query(default=12, ge=1, le=24)):
        try:
            return cashflow_trend(writer.projection, end_month=end_month, months=months)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_REPORT_INPUT"}, status_code=422)

    @app.get("/api/v1/reports/monthly-review")
    def get_monthly_review(year_month: str):
        try:
            return monthly_review(writer.projection, year_month)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_REPORT_INPUT"}, status_code=422)

    @app.get("/api/v1/reports/statements")
    def get_statements(
        kind: Literal["balance_sheet", "income_statement", "trial_balance"],
        first: Day,
        last: Day,
        view: Literal["converted", "original"] = "converted",
    ):
        try:
            return financial_statement(
                writer.projection, kind=kind, first=first, last=last, view=view
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_REPORT_INPUT"}, status_code=422)

    @app.get("/api/v1/reports/account-ledger")
    def get_account_ledger(account: str, first: Day, last: Day):
        try:
            return account_period_ledger(writer.projection, account, first=first, last=last)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except LookupError:
            return JSONResponse({"code": "ACCOUNT_NOT_FOUND"}, status_code=404)
        except ValueError:
            return JSONResponse({"code": "INVALID_REPORT_INPUT"}, status_code=422)
