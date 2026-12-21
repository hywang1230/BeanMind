"""v5 currencies and exchange rate endpoints."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool

from backend.infrastructure.fx.safe_fx_client import SafeFxClient
from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.loader_adapter import InvalidLedger
from backend.persistence.projection import RebuildFailed
from backend.services.v5_currencies import (
    CurrencyInUse,
    CurrencyNotFound,
    RateNotFound,
    SafeFxUnavailable,
    create_currency,
    delete_currency,
    delete_exchange_rate,
    list_currencies,
    list_exchange_rates,
    sync_safe_monthly_rates,
    update_currency_display,
    upsert_exchange_rate,
)
from backend.services.v5_summary import ProjectionDirty


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]


class CurrencyView(BaseModel):
    code: str
    precision: int
    display_name: str
    symbol: str
    is_enabled: bool
    sort_order: int
    is_operating: bool
    in_use: bool


class CurrenciesResponse(BaseModel):
    operating_currency: str
    currencies: list[CurrencyView]


class CurrencyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,23}$")
    precision: int = Field(default=2, strict=True, ge=0, le=8)
    display_name: str = Field(min_length=1, max_length=40)
    symbol: str = Field(min_length=1, max_length=12)
    sort_order: int = Field(default=100, strict=True, ge=0, le=10000)


class CurrencyDisplayPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=40)
    symbol: str | None = Field(default=None, min_length=1, max_length=12)
    is_enabled: StrictBool | None = None
    sort_order: int | None = Field(default=None, strict=True, ge=0, le=10000)


class ExchangeRateView(BaseModel):
    id: int
    price_date: str
    base_currency: str
    quote_currency: str
    rate: str
    source_file: str


class ExchangeRatesResponse(BaseModel):
    operating_currency: str
    rates: list[ExchangeRateView]


class ExchangeRateUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price_date: Day
    base_currency: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,23}$")
    quote_currency: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,23}$")
    rate: str = Field(pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")


class SafeSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year_month: str = Field(pattern=r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")


def register_currencies(
    app: FastAPI,
    writer: LedgerTransactionCoordinator,
    fx_client: SafeFxClient | None = None,
):
    from backend.api.v5 import Operation

    @app.get("/api/v1/currencies", response_model=CurrenciesResponse)
    def get_currencies():
        try:
            return list_currencies(writer.projection)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.post("/api/v1/currencies", response_model=Operation)
    def post_currency(payload: CurrencyCreate, x_operation_id: UUID = Header()):
        try:
            return create_currency(
                writer,
                x_operation_id,
                code=payload.code,
                precision=payload.precision,
                display_name=payload.display_name,
                symbol=payload.symbol,
                sort_order=payload.sort_order,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_CURRENCY"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.patch("/api/v1/currencies/{code}", response_model=CurrencyView)
    def patch_currency(code: str, payload: CurrencyDisplayPatch):
        try:
            return update_currency_display(
                writer.projection,
                code,
                **payload.model_dump(exclude_unset=True),
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except CurrencyNotFound:
            return JSONResponse({"code": "CURRENCY_NOT_FOUND"}, status_code=404)
        except CurrencyInUse:
            return JSONResponse({"code": "CURRENCY_IN_USE"}, status_code=422)
        except ValueError:
            return JSONResponse({"code": "INVALID_CURRENCY"}, status_code=422)

    @app.delete("/api/v1/currencies/{code}", response_model=Operation)
    def remove_currency(code: str, x_operation_id: UUID = Header()):
        try:
            return delete_currency(writer, x_operation_id, code)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except CurrencyNotFound:
            return JSONResponse({"code": "CURRENCY_NOT_FOUND"}, status_code=404)
        except CurrencyInUse:
            return JSONResponse({"code": "CURRENCY_IN_USE"}, status_code=422)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_CURRENCY"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.get("/api/v1/exchange-rates", response_model=ExchangeRatesResponse)
    def get_rates(
        base_currency: str | None = None,
        quote_currency: str | None = None,
        year: int | None = None,
    ):
        try:
            return list_exchange_rates(
                writer.projection,
                base_currency=base_currency,
                quote_currency=quote_currency,
                year=year,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.post("/api/v1/exchange-rates", response_model=Operation)
    def post_rate(payload: ExchangeRateUpsert, x_operation_id: UUID = Header()):
        try:
            return upsert_exchange_rate(
                writer,
                x_operation_id,
                price_date=payload.price_date,
                base_currency=payload.base_currency,
                quote_currency=payload.quote_currency,
                rate=payload.rate,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RATE"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.delete("/api/v1/exchange-rates/{rate_id}", response_model=Operation)
    def remove_rate(rate_id: int, x_operation_id: UUID = Header()):
        try:
            return delete_exchange_rate(writer, x_operation_id, rate_id)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except RateNotFound:
            return JSONResponse({"code": "RATE_NOT_FOUND"}, status_code=404)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RATE"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.post("/api/v1/exchange-rates/safe-sync")
    def post_safe_sync(payload: SafeSyncRequest, x_operation_id: UUID = Header()):
        try:
            return sync_safe_monthly_rates(
                writer,
                x_operation_id,
                year_month=payload.year_month,
                fx_client=fx_client,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except SafeFxUnavailable:
            return JSONResponse({"code": "SAFE_FX_UNAVAILABLE"}, status_code=503)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_RATE"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)
