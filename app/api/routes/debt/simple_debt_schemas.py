from datetime import date, datetime
from uuid import UUID
from typing import Optional
from pydantic import BaseModel, Field, ConfigDict
from pydantic.alias_generators import to_camel

from app.api.schemas.pagination import CamelPaginatedResponse


_camel = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class DebtCreateRequest(BaseModel):
    scope: str = Field(default="FAMILY")
    family_id: Optional[UUID] = None
    owner_type: str = Field(default="FAMILY")
    owner_user_id: Optional[UUID] = None
    name: str = Field(..., min_length=1, max_length=255)
    counterparty: Optional[str] = Field(default=None, max_length=255)
    due_date: Optional[date] = None
    started_on: Optional[date] = None
    interest_rate: Optional[float] = Field(default=None, ge=0, le=100)
    notes: Optional[str] = None
    amount: float = Field(..., gt=0)
    amount_paid: float = Field(default=0.0, ge=0)
    record_principal: bool = False
    has_emi: bool = False
    emi_amount: Optional[float] = Field(default=None, gt=0)
    frequency: Optional[str] = Field(default="MONTHLY")
    every_n: int = Field(default=1, ge=1, le=365)
    next_emi_date: Optional[datetime] = None
    add_emi_to_paid: bool = True
    category_id: Optional[UUID] = None
    document_id: Optional[UUID] = None
    let_everyone_edit: bool = True

    model_config = _camel


class DebtUpdateRequest(BaseModel):
    name: Optional[str] = None
    amount: Optional[float] = Field(default=None, gt=0)
    counterparty: Optional[str] = Field(default=None, max_length=255)
    due_date: Optional[date] = None
    started_on: Optional[date] = None
    interest_rate: Optional[float] = Field(default=None, ge=0, le=100)
    notes: Optional[str] = None
    add_emi_to_paid: Optional[bool] = None
    category_id: Optional[UUID] = None
    document_id: Optional[UUID] = None
    let_everyone_edit: Optional[bool] = None

    model_config = _camel


class DebtPaymentCreateRequest(BaseModel):
    amount: float = Field(..., gt=0)
    paid_at: Optional[datetime] = None
    note: Optional[str] = None
    affects_balance: bool = True

    model_config = _camel


class DebtPaymentUpdateRequest(BaseModel):
    amount: Optional[float] = Field(default=None, gt=0)
    paid_at: Optional[datetime] = None
    note: Optional[str] = None

    model_config = _camel


class DebtChangeResponse(BaseModel):
    id: UUID
    kind: str
    payment_id: Optional[UUID] = None
    amount_before: Optional[float] = None
    amount_after: Optional[float] = None
    paid_before: Optional[float] = None
    paid_after: Optional[float] = None
    note: Optional[str] = None
    created_by_name: Optional[str] = None
    created_at: datetime

    model_config = _camel


class DebtEmiRequest(BaseModel):
    emi_amount: float = Field(..., gt=0)
    frequency: str = "MONTHLY"
    every_n: int = Field(default=1, ge=1, le=365)
    next_emi_date: Optional[datetime] = None
    add_emi_to_paid: bool = True

    model_config = _camel


class DebtEmiResponse(BaseModel):
    rule_id: UUID
    amount: float
    frequency: str
    every_n: int
    next_run_at: datetime
    status: str

    model_config = _camel


class DebtPaymentResponse(BaseModel):
    id: UUID
    amount: float
    paid_at: datetime
    note: Optional[str] = None
    source: str
    affects_balance: bool
    created_by: UUID
    created_by_name: Optional[str] = None
    remaining_after: float = 0
    moved_savings: bool = False

    model_config = _camel


class DebtResponse(BaseModel):
    id: UUID
    scope: str
    family_id: Optional[UUID] = None
    owner_type: str
    owner_user_id: Optional[UUID] = None
    name: str
    counterparty: Optional[str] = None
    due_date: Optional[date] = None
    started_on: Optional[date] = None
    interest_rate: Optional[float] = None
    notes: Optional[str] = None
    amount: float
    amount_paid: float
    remaining_amount: float
    has_emi: bool
    add_emi_to_paid: bool
    category_id: Optional[UUID] = None
    linked_rule_id: Optional[UUID] = None
    document_id: Optional[UUID] = None
    let_everyone_edit: bool
    can_edit: bool = False
    created_by: UUID
    status: str
    is_overdue: bool = False
    progress_pct: float = 0
    last_payment_at: Optional[datetime] = None
    emi: Optional[DebtEmiResponse] = None
    created_at: datetime
    updated_at: datetime

    model_config = _camel


class DebtDetailResponse(DebtResponse):
    payments: list[DebtPaymentResponse] = []
    changes: list[DebtChangeResponse] = []


class DebtSideSummary(BaseModel):
    total: float
    paid: float
    remaining: float
    open_count: int

    model_config = _camel


class DebtNextDue(BaseModel):
    id: UUID
    name: str
    due_date: date
    remaining_amount: float

    model_config = _camel


class DebtSummaryResponse(BaseModel):
    borrowed: DebtSideSummary
    overdue_count: int
    next_due: Optional[DebtNextDue] = None

    model_config = _camel


class DebtListResponse(CamelPaginatedResponse[DebtResponse]):
    pass
