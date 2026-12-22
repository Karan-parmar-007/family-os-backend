from typing import ClassVar, Optional
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
import uuid6
from sqlmodel import Field, SQLModel, func
from sqlalchemy import Column, Date, DateTime, String, Boolean, Numeric, ForeignKey, Text


class FosDebt(SQLModel, table=True):
    __tablename__: ClassVar[str] = "fos_debts"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    scope: str = Field(sa_column=Column(String(16), nullable=False)) # FAMILY | PERSONAL
    family_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("families.id", ondelete="CASCADE"), nullable=True, index=True))
    owner_type: str = Field(default="FAMILY", sa_column=Column(String(16), nullable=False)) # MEMBER | FAMILY | SELF
    owner_user_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True))
    name: str = Field(sa_column=Column(String(255), nullable=False))
    counterparty: Optional[str] = Field(default=None, sa_column=Column(String(255), nullable=True))
    due_date: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    started_on: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    interest_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(5, 2), nullable=True))
    notes: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    amount_paid: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(12, 2), nullable=False, server_default="0.00"))
    has_emi: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default="false"))
    add_emi_to_paid: bool = Field(default=True, sa_column=Column(Boolean, nullable=False, server_default="true"))
    category_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey('fos_categories.id', ondelete='SET NULL'), nullable=True))
    linked_rule_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("fos_money_rules.id", ondelete="SET NULL"), nullable=True))
    document_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("documents.id", ondelete="SET NULL"), nullable=True))
    let_everyone_edit: bool = Field(default=True, sa_column=Column(Boolean, nullable=False, server_default="true"))
    created_by: UUID = Field(sa_column=Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False))
    status: str = Field(default="OPEN", sa_column=Column(String(16), nullable=False, server_default="OPEN")) # OPEN | SETTLED
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False))


class FosDebtPayment(SQLModel, table=True):
    __tablename__: ClassVar[str] = "fos_debt_payments"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    debt_id: UUID = Field(sa_column=Column(ForeignKey("fos_debts.id", ondelete="CASCADE"), nullable=False, index=True))
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    paid_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    source: str = Field(default="MANUAL", sa_column=Column(String(16), nullable=False, server_default="MANUAL"))
    affects_balance: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default="false"))
    money_event_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("fos_money_events.id", ondelete="SET NULL"), nullable=True))
    created_by: UUID = Field(sa_column=Column(ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=False))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))


class FosDebtChange(SQLModel, table=True):
    """One line of a debt's history.

    For CREATED and AMOUNT_CHANGED, amount_before/amount_after are the debt total.
    For PAYMENT_*, amount_before/amount_after are that payment's amount (None when it did not exist).
    paid_before/paid_after are always the debt's total paid.
    """

    __tablename__: ClassVar[str] = "fos_debt_changes"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    debt_id: UUID = Field(sa_column=Column(ForeignKey("fos_debts.id", ondelete="CASCADE"), nullable=False))
    kind: str = Field(sa_column=Column(String(24), nullable=False))
    payment_id: Optional[UUID] = Field(default=None)
    amount_before: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    amount_after: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    paid_before: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    paid_after: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by: Optional[UUID] = Field(
        default=None, sa_column=Column(ForeignKey("fos_profiles.id", ondelete="SET NULL"), nullable=True)
    )
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))
