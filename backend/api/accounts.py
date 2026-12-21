"""v5 account and category endpoints, mounted only with an explicit writer."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.services.v5_accounts import list_accounts, write_account
from backend.services.v5_summary import ProjectionDirty


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]
CardDay = Annotated[int, Field(strict=True, ge=1, le=31)]


class Account(BaseModel):
    name: str
    alias: str
    kind: str
    open_date: date
    close_date: date | None
    active: bool
    sort_order: int
    currencies: list[str]
    balances: dict[str, str]
    credit_limit: str | None
    credit_limit_currency: str | None
    statement_day: int | None
    due_day: int | None
    last_reconciled_date: date | None = None


class Accounts(BaseModel):
    version: str
    currency: str
    accounts: list[Account]


class AccountChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1)
    action: Literal["create", "update", "close", "reopen"]
    name: str = Field(min_length=1, max_length=512)
    day: Day = Field(default_factory=date.today)
    alias: str | None = Field(default=None, min_length=1, max_length=60)
    kind: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    sort_order: int | None = Field(default=None, strict=True, ge=-(2**31), lt=2**31)
    currencies: list[str] | None = None
    credit_limit: str | None = Field(default=None, pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")
    credit_limit_currency: str | None = None
    statement_day: CardDay | None = None
    due_day: CardDay | None = None
    confirm_remove_close: StrictBool = False


def register_accounts(app: FastAPI, writer: LedgerTransactionCoordinator):
    from backend.api.v5 import Operation

    @app.get("/api/v1/accounts", response_model=Accounts)
    def accounts(day: Day | None = None, include_balances: bool = True):
        try:
            return list_accounts(
                writer.projection,
                day or date.today(),
                include_balances=include_balances,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.post("/api/v1/accounts", response_model=Operation)
    def change_account(payload: AccountChange, x_operation_id: UUID = Header()):
        try:
            return write_account(writer, x_operation_id, **payload.model_dump(exclude_unset=True))
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except ValueError:
            return JSONResponse({"code": "INVALID_ACCOUNT"}, status_code=422)
        except (Unconfirmed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)
