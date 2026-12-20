"""v5 transaction creation, suggestions, and quick template endpoints."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool

from backend.ledger.coordinator import LedgerTransactionCoordinator, Unconfirmed, WriteConflict
from backend.ledger.loader_adapter import InvalidLedger
from backend.persistence.projection import RebuildFailed
from backend.services.v5_summary import ProjectionDirty
from backend.services.v5_transactions import (
    ComplexTransactionReadonly,
    OptimisticLockConflict,
    RefundOverLimit,
    TransactionNotFound,
    create_refund,
    create_template,
    create_transaction,
    delete_template,
    delete_transaction,
    get_transaction_detail,
    list_templates,
    list_transactions,
    suggestions,
    update_template,
    update_transaction,
)


def _iso_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


Day = Annotated[date, BeforeValidator(_iso_day)]
SignedAmount = Annotated[str, Field(pattern=r"^-?[0-9]{1,24}(\.[0-9]{1,18})?$")]
PositiveAmount = Annotated[str, Field(pattern=r"^[0-9]{1,24}(\.[0-9]{1,18})?$")]


class PostingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str = Field(min_length=1, max_length=512)
    amount: SignedAmount
    currency: str = Field(pattern=r"^[A-Z][A-Z0-9]{0,23}$")
    total_price: PositiveAmount | None = None
    unit_price: PositiveAmount | None = None
    price_currency: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9]{0,23}$")
    flag: Literal["*", "!"] | None = None


class TransactionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Day
    narration: str = Field(default="", max_length=500)
    payee: str | None = Field(default=None, max_length=200)
    flag: Literal["*", "!"] = "*"
    tags: list[str] = Field(default_factory=list, max_length=20)
    links: list[str] = Field(default_factory=list, max_length=20)
    tx_kind: (
        Literal[
            "expense",
            "income",
            "transfer",
            "reimburse_out",
            "reimburse_in",
            "refund",
            "adjustment",
            "opening",
            "split",
        ]
        | None
    ) = None
    debit: str | None = None
    credit: str | None = None
    amount: PositiveAmount | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9]{0,23}$")
    postings: list[PostingInput] | None = Field(default=None, min_length=2, max_length=50)
    template_id: str | None = Field(default=None, max_length=64)


class CommodityInfo(BaseModel):
    code: str
    precision: int


class PayeeSuggestion(BaseModel):
    payee: str
    count: int
    last_date: str
    last_tx_kind: str
    last_category: str | None
    last_account: str | None
    last_currency: str
    last_narration: str


class SuggestionsResponse(BaseModel):
    operating_currency: str
    commodities: list[CommodityInfo]
    recent_accounts: dict[str, dict[str, list[str]]]
    recent_payees: list[PayeeSuggestion]


class TemplatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str | None = None
    category: str | None = None
    to_account: str | None = None
    amount: PositiveAmount | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9]{0,23}$")
    payee: str | None = Field(default=None, max_length=200)
    narration: str | None = Field(default=None, max_length=200)
    tags: list[str] | None = Field(default=None, max_length=20)


class TemplateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=40)
    icon: str | None = Field(default=None, max_length=16)
    tx_kind: Literal["expense", "income", "transfer"]
    payload: TemplatePayload = Field(default_factory=TemplatePayload)
    is_pinned: StrictBool = False
    sort_order: int = Field(default=100, strict=True, ge=-(2**31), lt=2**31)


class TemplateRecord(BaseModel):
    id: str
    name: str
    icon: str | None
    tx_kind: Literal["expense", "income", "transfer"]
    payload: dict
    is_pinned: bool
    use_count: int
    sort_order: int
    created_at: str


class PostingView(BaseModel):
    account: str
    account_alias: str
    root_type: str
    amount: str
    currency: str
    cost: str | None
    cost_currency: str | None
    price: str | None
    total_price: str | None
    price_currency: str | None
    flag: str | None


class RefundSummary(BaseModel):
    currency: str
    original_amount: str
    refunded_amount: str
    net_amount: str
    refund_ids: list[str]


class TransactionView(BaseModel):
    id: str
    tx_date: str
    flag: str
    tx_kind: str
    is_complex: bool
    payee: str | None
    narration: str
    tags: list[str]
    links: list[str]
    content_hash: str
    postings: list[PostingView]
    refund_summary: RefundSummary | None = None


class TransactionListResponse(BaseModel):
    operating_currency: str
    items: list[TransactionView]
    next_cursor: str | None
    has_more: bool


class TransactionDetailResponse(TransactionView):
    refunds: list[TransactionView] = Field(default_factory=list)
    original_transaction: TransactionView | None = None


class RefundCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Day
    amount: PositiveAmount
    received_account: str | None = Field(default=None, max_length=512)
    expense_account: str | None = Field(default=None, max_length=512)
    narration: str = Field(default="", max_length=500)
    payee: str | None = Field(default=None, max_length=200)
    confirm_over_limit: StrictBool = False


def register_transactions(app: FastAPI, writer: LedgerTransactionCoordinator):
    from backend.api.v5 import Operation

    @app.get("/api/v1/transactions", response_model=TransactionListResponse)
    def get_transactions(
        cursor: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        q: str | None = None,
        tx_kind: str | None = None,
        flag: str | None = None,
        account: str | None = None,
        start_date: Day | None = None,
        end_date: Day | None = None,
        min_amount: PositiveAmount | None = None,
        max_amount: PositiveAmount | None = None,
        currency: str | None = None,
    ):
        try:
            return list_transactions(
                writer.projection,
                cursor=cursor,
                limit=limit,
                q=q,
                tx_kind=tx_kind,
                flag=flag,
                account_name=account,
                start_date=start_date,
                end_date=end_date,
                min_amount=min_amount,
                max_amount=max_amount,
                currency=currency,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except ValueError:
            return JSONResponse({"code": "INVALID_QUERY"}, status_code=422)

    @app.get("/api/v1/transactions/suggestions", response_model=SuggestionsResponse)
    def get_suggestions():
        try:
            return suggestions(writer.projection)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)

    @app.get("/api/v1/transactions/{tx_id}", response_model=TransactionDetailResponse)
    def get_transaction(tx_id: str):
        try:
            return get_transaction_detail(writer.projection, tx_id)
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except TransactionNotFound:
            return JSONResponse({"code": "TRANSACTION_NOT_FOUND"}, status_code=404)

    @app.post("/api/v1/transactions", response_model=Operation)
    def post_transaction(payload: TransactionCreate, x_operation_id: UUID = Header()):
        try:
            return create_transaction(
                writer,
                x_operation_id,
                day=payload.day,
                narration=payload.narration,
                payee=payload.payee,
                flag=payload.flag,
                tags=payload.tags,
                links=payload.links,
                tx_kind=payload.tx_kind,
                debit=payload.debit,
                credit=payload.credit,
                amount=payload.amount,
                currency=payload.currency,
                postings=[p.model_dump() for p in payload.postings]
                if payload.postings is not None
                else None,
                template_id=payload.template_id,
            )
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_TRANSACTION"}, status_code=422)
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.put("/api/v1/transactions/{tx_id}", response_model=Operation)
    def put_transaction(
        tx_id: str,
        payload: TransactionCreate,
        x_operation_id: UUID = Header(),
        if_match: str | None = Header(default=None),
    ):
        try:
            return update_transaction(
                writer,
                x_operation_id,
                tx_id,
                if_match,
                day=payload.day,
                narration=payload.narration,
                payee=payload.payee,
                flag=payload.flag,
                tags=payload.tags,
                links=payload.links,
                tx_kind=payload.tx_kind,
                debit=payload.debit,
                credit=payload.credit,
                amount=payload.amount,
                currency=payload.currency,
                postings=[p.model_dump() for p in payload.postings]
                if payload.postings is not None
                else None,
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

    @app.delete("/api/v1/transactions/{tx_id}", response_model=Operation)
    def remove_transaction(
        tx_id: str,
        x_operation_id: UUID = Header(),
        if_match: str | None = Header(default=None),
    ):
        try:
            return delete_transaction(writer, x_operation_id, tx_id, if_match)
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

    @app.post("/api/v1/transactions/{tx_id}/refund", response_model=Operation)
    def post_refund(tx_id: str, payload: RefundCreate, x_operation_id: UUID = Header()):
        try:
            return create_refund(
                writer,
                x_operation_id,
                tx_id,
                day=payload.day,
                amount=payload.amount,
                received_account=payload.received_account,
                expense_account=payload.expense_account,
                narration=payload.narration,
                payee=payload.payee,
                confirm_over_limit=payload.confirm_over_limit,
            )
        except ProjectionDirty:
            return JSONResponse({"code": "PROJECTION_DIRTY"}, status_code=503)
        except TransactionNotFound:
            return JSONResponse({"code": "TRANSACTION_NOT_FOUND"}, status_code=404)
        except RefundOverLimit as exc:
            return JSONResponse(
                {"code": "REFUND_EXCEEDS_ORIGINAL", "details": exc.details},
                status_code=422,
            )
        except WriteConflict:
            return JSONResponse({"code": "LEDGER_WRITE_CONFLICT"}, status_code=409)
        except (InvalidLedger, ValueError):
            return JSONResponse({"code": "INVALID_REFUND"}, status_code=422)
        except (Unconfirmed, RebuildFailed, OSError):
            return JSONResponse({"code": "TRANSACTION_RESULT_UNCONFIRMED"}, status_code=503)

    @app.get("/api/v1/templates", response_model=list[TemplateRecord])
    def get_templates():
        return list_templates(writer.projection)

    @app.post("/api/v1/templates", response_model=TemplateRecord)
    def post_template(payload: TemplateInput):
        try:
            return create_template(
                writer.projection,
                name=payload.name,
                tx_kind=payload.tx_kind,
                payload=payload.payload.model_dump(exclude_none=True),
                icon=payload.icon,
                is_pinned=payload.is_pinned,
                sort_order=payload.sort_order,
            )
        except ValueError:
            return JSONResponse({"code": "INVALID_TEMPLATE"}, status_code=422)

    @app.put("/api/v1/templates/{template_id}", response_model=TemplateRecord)
    def put_template(template_id: str, payload: TemplateInput):
        try:
            updated = update_template(
                writer.projection,
                template_id,
                name=payload.name,
                tx_kind=payload.tx_kind,
                payload=payload.payload.model_dump(exclude_none=True),
                icon=payload.icon,
                is_pinned=payload.is_pinned,
                sort_order=payload.sort_order,
            )
        except ValueError:
            return JSONResponse({"code": "INVALID_TEMPLATE"}, status_code=422)
        if updated is None:
            return JSONResponse({"code": "TEMPLATE_NOT_FOUND"}, status_code=404)
        return updated

    @app.delete("/api/v1/templates/{template_id}")
    def remove_template(template_id: str):
        if not delete_template(writer.projection, template_id):
            return JSONResponse({"code": "TEMPLATE_NOT_FOUND"}, status_code=404)
        return {"deleted": True, "id": template_id}
