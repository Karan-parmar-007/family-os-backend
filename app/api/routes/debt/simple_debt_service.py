import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional, Tuple
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, func

from app.api.routes.category.category_service import CategoryService
from app.api.routes.debt.simple_debt_models import FosDebt, FosDebtChange, FosDebtPayment
from app.api.routes.debt.simple_debt_schemas import (
    DebtCreateRequest,
    DebtEmiRequest,
    DebtPaymentCreateRequest,
    DebtPaymentUpdateRequest,
    DebtUpdateRequest,
)
from app.api.routes.family.model import Family
from app.api.routes.money.model import FosMoneyEvent, FosMoneyEventParty, FosMoneyRule, FosMoneyRuleParty
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserFamilyLink
from app.api.schemas.pagination import PaginationParams
from app.core.constants import (
    LEDGER_IN,
    LEDGER_OUT,
    LEDGER_SOURCE_ADJUSTMENT,
    LEDGER_SOURCE_DEBT_PART_PAYMENT,
    LEDGER_SOURCE_DEBT_PRINCIPAL,
)
from app.core.date_advance import normalize_frequency
from app.core.savings_ledger_service import SavingsLedgerService
from app.core.scope import can_edit_shared
from app.core.tz_eighteen import at_eighteen_utc, local_date
from app.scheduler.money_rule_cron import pool_for

logger = logging.getLogger(__name__)


class SimpleDebtService:
    def __init__(self, pg_session: AsyncSession):
        self.pg_session = pg_session
        self.extras: dict = {}

    async def _check_family_membership(self, user_id: UUID, family_id: UUID) -> Tuple[bool, bool]:
        stmt = select(UserFamilyLink).where(
            UserFamilyLink.user_id == user_id,
            UserFamilyLink.family_id == family_id,
        )
        link = (await self.pg_session.execute(stmt)).scalars().first()
        if not link:
            return False, False
        return True, link.is_family_manager

    async def _tz(self, scope: str, family_id: UUID | None, user_id: UUID) -> str:
        if scope == "FAMILY" and family_id:
            fam = await self.pg_session.get(Family, family_id)
            if fam is not None and fam.timezone:
                return fam.timezone
        profile = await self.pg_session.get(FosProfile, user_id)
        return profile.timezone if profile is not None else "Asia/Kolkata"

    async def can_edit(self, user_id: UUID, debt: FosDebt, *, is_head: bool | None = None) -> bool:
        if debt.scope == "PERSONAL":
            return debt.created_by == user_id
        if is_head is None:
            is_member, is_head = await self._check_family_membership(user_id, debt.family_id)
            if not is_member:
                return False
        return can_edit_shared(
            actor_id=user_id,
            creator_id=debt.created_by,
            is_head=is_head,
            let_everyone_edit=debt.let_everyone_edit,
        )

    async def _check_category(self, category_id: UUID | None, *, user_id: UUID, scope: str, family_id: UUID | None) -> None:
        await CategoryService(self.pg_session).require_usable(
            category_id, user_id=user_id, scope=scope, family_id=family_id, category_type="DEBT"
        )

    async def create_debt(self, user_id: UUID, req: DebtCreateRequest) -> FosDebt:
        scope = (req.scope or "FAMILY").upper()
        if scope == "FAMILY":
            if not req.family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required for FAMILY scope")
            is_member, _ = await self._check_family_membership(user_id, req.family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this family")
        else:
            scope = "PERSONAL"
            req.family_id = None
            req.owner_type = "SELF"
            req.owner_user_id = user_id
        await self._check_category(req.category_id, user_id=user_id, scope=scope, family_id=req.family_id)

        amt = Decimal(str(req.amount)).quantize(Decimal("0.01"))
        paid = min(amt, Decimal(str(req.amount_paid or 0)).quantize(Decimal("0.01")))
        debt_status = "SETTLED" if paid >= amt else "OPEN"

        debt = FosDebt(
            scope=scope,
            family_id=req.family_id,
            owner_type=req.owner_type,
            owner_user_id=req.owner_user_id,
            name=req.name.strip(),
            counterparty=(req.counterparty or "").strip() or None,
            due_date=req.due_date,
            started_on=req.started_on,
            interest_rate=Decimal(str(req.interest_rate)).quantize(Decimal("0.01")) if req.interest_rate is not None else None,
            notes=req.notes,
            amount=amt,
            amount_paid=paid,
            has_emi=req.has_emi,
            add_emi_to_paid=req.add_emi_to_paid,
            category_id=req.category_id,
            document_id=req.document_id,
            let_everyone_edit=req.let_everyone_edit if scope == "FAMILY" else False,
            created_by=user_id,
            status=debt_status,
        )
        self.pg_session.add(debt)
        await self.pg_session.flush()
        if paid > 0:
            self.pg_session.add(
                FosDebtPayment(
                    debt_id=debt.id,
                    amount=paid,
                    paid_at=datetime.now(timezone.utc),
                    source="OPENING",
                    affects_balance=False,
                    created_by=user_id,
                )
            )
        if req.record_principal:
            await SavingsLedgerService(self.pg_session).apply_movement(
                pool_for(scope, req.family_id, user_id if scope == "PERSONAL" else None),
                amt,
                LEDGER_IN,
                LEDGER_SOURCE_DEBT_PRINCIPAL,
                source_id=debt.id,
                description=f"Debt principal: {debt.name}",
            )

        if req.has_emi and req.emi_amount and req.emi_amount > 0 and debt_status == "OPEN":
            try:
                frequency = normalize_frequency(req.frequency)
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
            tz = await self._tz(scope, req.family_id, user_id)
            first = at_eighteen_utc(req.next_emi_date or datetime.now(timezone.utc), tz)
            emi_rule = FosMoneyRule(
                scope=scope,
                family_id=req.family_id,
                owner_user_id=user_id if scope == "PERSONAL" else None,
                kind="EXPENSE",
                name=f"{debt.name} EMI",
                amount=Decimal(str(req.emi_amount)).quantize(Decimal("0.01")),
                frequency=frequency,
                every_n=req.every_n,
                anchor_day=local_date(first, tz).day,
                next_run_at=first,
                let_everyone_edit=debt.let_everyone_edit,
                created_by=user_id,
                debt_id=debt.id,
                status="ACTIVE",
            )
            self.pg_session.add(emi_rule)
            await self.pg_session.flush()
            self.pg_session.add(
                FosMoneyRuleParty(
                    rule_id=emi_rule.id,
                    party_type="MEMBER" if req.owner_type in ("MEMBER", "SELF") else "FAMILY",
                    user_id=req.owner_user_id if req.owner_type in ("MEMBER", "SELF") else None,
                )
            )
            debt.linked_rule_id = emi_rule.id

        self._log(debt, user_id, "CREATED", amount_after=amt, paid_after=paid)
        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt

    def _log(self, debt: FosDebt, user_id: UUID | None, kind: str, **values) -> None:
        self.pg_session.add(FosDebtChange(debt_id=debt.id, kind=kind, created_by=user_id, **values))

    async def _resync_paid(self, debt: FosDebt) -> None:
        await self.pg_session.flush()
        paid = (
            await self.pg_session.execute(
                select(func.coalesce(func.sum(FosDebtPayment.amount), 0)).where(FosDebtPayment.debt_id == debt.id)
            )
        ).scalar_one()
        debt.amount_paid = min(self._q(debt.amount), self._q(paid))
        debt.status = "SETTLED" if debt.amount_paid >= debt.amount else "OPEN"
        rule = await self._linked_rule(debt)
        if rule is not None and debt.status == "SETTLED" and rule.status in {"ACTIVE", "PAUSED"}:
            rule.status = "COMPLETED"

    async def list_debts(
        self,
        user_id: UUID,
        scope: str,
        family_id: Optional[UUID] = None,
        status_filter: Optional[str] = None,
        *,
        pagination: PaginationParams,
        category_id: Optional[UUID] = None,
        q: Optional[str] = None,
        overdue: bool = False,
        sort: str = "created",
    ) -> Tuple[List[FosDebt], int, bool]:
        """Returns (items, total, is_head)."""
        scope = (scope or "FAMILY").upper()
        is_head = False
        filters = [FosDebt.scope == scope]
        if scope == "FAMILY":
            if not family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, is_head = await self._check_family_membership(user_id, family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this family")
            filters.append(FosDebt.family_id == family_id)
        else:
            filters.append(FosDebt.owner_user_id == user_id)

        if status_filter:
            filters.append(FosDebt.status == status_filter.upper())
        if category_id:
            filters.append(FosDebt.category_id == category_id)
        if q and q.strip():
            filters.append(func.lower(FosDebt.name).contains(q.strip().lower(), autoescape=True))
        if overdue:
            from datetime import date
            from zoneinfo import ZoneInfo

            tz = await self._tz(scope, family_id, user_id)
            filters.append(FosDebt.status == "OPEN")
            filters.append(FosDebt.due_date.is_not(None))
            filters.append(FosDebt.due_date < datetime.now(ZoneInfo(tz)).date())

        order = FosDebt.created_at.desc()
        if sort == "due":
            order = FosDebt.due_date.asc().nulls_last()
        elif sort == "remaining":
            order = (FosDebt.amount - FosDebt.amount_paid).desc()

        total = (
            await self.pg_session.execute(select(func.count()).select_from(FosDebt).where(*filters))
        ).scalar_one()
        items = (
            await self.pg_session.execute(
                select(FosDebt)
                .where(*filters)
                .order_by(order, FosDebt.id.desc())
                .offset(pagination.offset)
                .limit(pagination.page_size)
            )
        ).scalars().all()
        rows = list(items)
        await self._attach_list_extras(rows, scope, family_id, user_id)
        return rows, total, is_head

    async def _get_editable(self, user_id: UUID, debt_id: UUID) -> Tuple[FosDebt, bool]:
        debt = await self.pg_session.get(FosDebt, debt_id, with_for_update=True)
        if not debt:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Debt not found")
        is_head = False
        if debt.scope == "FAMILY":
            is_member, is_head = await self._check_family_membership(user_id, debt.family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this family")
        if not await self.can_edit(user_id, debt, is_head=is_head):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the creator or a family head can change this debt",
            )
        return debt, is_head

    async def _linked_rule(self, debt: FosDebt) -> FosMoneyRule | None:
        if not debt.linked_rule_id:
            return None
        return await self.pg_session.get(FosMoneyRule, debt.linked_rule_id)

    async def update_debt(self, user_id: UUID, debt_id: UUID, req: DebtUpdateRequest) -> FosDebt:
        debt, is_head = await self._get_editable(user_id, debt_id)
        sent = req.model_fields_set
        before_amount = self._q(debt.amount)
        before = {
            "name": debt.name,
            "counterparty": debt.counterparty,
            "due_date": debt.due_date,
            "started_on": debt.started_on,
            "interest_rate": debt.interest_rate,
            "notes": debt.notes,
            "category_id": debt.category_id,
            "document_id": debt.document_id,
            "let_everyone_edit": debt.let_everyone_edit,
        }

        if req.name is not None:
            debt.name = req.name.strip()
        if "counterparty" in sent:
            debt.counterparty = (req.counterparty or "").strip() or None
        if "due_date" in sent:
            debt.due_date = req.due_date
        if "started_on" in sent:
            debt.started_on = req.started_on
        if "interest_rate" in sent:
            debt.interest_rate = (
                Decimal(str(req.interest_rate)).quantize(Decimal("0.01")) if req.interest_rate is not None else None
            )
        if "notes" in sent:
            debt.notes = req.notes
        if req.amount is not None:
            new_amount = Decimal(str(req.amount)).quantize(Decimal("0.01"))
            if new_amount < debt.amount_paid:
                paid = self._q(debt.amount_paid)
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "message": f"The total cannot be less than what is already paid ({paid}). Edit or delete a payment first.",
                        "errors": {"amount": "Less than what is already paid"},
                    },
                )
            debt.amount = new_amount
        if "category_id" in sent:
            await self._check_category(req.category_id, user_id=user_id, scope=debt.scope, family_id=debt.family_id)
            debt.category_id = req.category_id
        if req.add_emi_to_paid is not None:
            debt.add_emi_to_paid = req.add_emi_to_paid
        if "document_id" in sent:
            debt.document_id = req.document_id
        if (
            req.let_everyone_edit is not None
            and debt.scope == "FAMILY"
            and req.let_everyone_edit != debt.let_everyone_edit
        ):
            if user_id != debt.created_by and not is_head:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only the creator or a family head can change who may edit",
                )
            debt.let_everyone_edit = req.let_everyone_edit
            rule = await self._linked_rule(debt)
            if rule is not None:
                rule.let_everyone_edit = req.let_everyone_edit

        debt.status = "SETTLED" if debt.amount_paid >= debt.amount else "OPEN"
        rule = await self._linked_rule(debt)
        if rule is not None and debt.status == "SETTLED" and rule.status in {"ACTIVE", "PAUSED"}:
            rule.status = "COMPLETED"

        if self._q(debt.amount) != before_amount:
            self._log(
                debt,
                user_id,
                "AMOUNT_CHANGED",
                amount_before=before_amount,
                amount_after=debt.amount,
                paid_before=debt.amount_paid,
                paid_after=debt.amount_paid,
            )
        labels = []
        if debt.name != before["name"]:
            labels.append("name")
        if debt.counterparty != before["counterparty"]:
            labels.append("lender")
        if debt.due_date != before["due_date"]:
            labels.append("due date")
        if debt.started_on != before["started_on"]:
            labels.append("start date")
        if debt.interest_rate != before["interest_rate"]:
            labels.append("interest rate")
        if debt.notes != before["notes"]:
            labels.append("notes")
        if debt.category_id != before["category_id"]:
            labels.append("category")
        if debt.document_id != before["document_id"]:
            labels.append("document")
        if debt.let_everyone_edit != before["let_everyone_edit"]:
            labels.append("who can edit")
        if labels:
            self._log(debt, user_id, "DETAILS_EDITED", note="Changed: " + ", ".join(labels))

        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt

    async def delete_debt(self, user_id: UUID, debt_id: UUID) -> None:
        """Stops the EMI schedule; EMI entries already posted stay in history."""
        debt, _ = await self._get_editable(user_id, debt_id)
        rule = await self._linked_rule(debt)
        if rule is not None:
            rule.status = "CANCELLED"
            rule.debt_id = None
        await self.pg_session.delete(debt)
        await self.pg_session.commit()

    def _q(self, value) -> Decimal:
        return Decimal(str(value)).quantize(Decimal("0.01"))

    async def _insert_payment(
        self,
        debt: FosDebt,
        user_id: UUID,
        amount: Decimal,
        paid_at: datetime,
        note: str | None,
        source: str,
        affects_balance: bool,
        money_event_id: UUID | None,
    ) -> FosDebtPayment:
        payment = FosDebtPayment(
            debt_id=debt.id,
            amount=amount,
            paid_at=paid_at,
            note=note,
            source=source,
            affects_balance=affects_balance,
            money_event_id=money_event_id,
            created_by=user_id,
        )
        self.pg_session.add(payment)
        debt.amount_paid = min(self._q(debt.amount), self._q(debt.amount_paid) + amount)
        if debt.amount_paid >= debt.amount:
            debt.amount_paid = debt.amount
            debt.status = "SETTLED"
            rule = await self._linked_rule(debt)
            if rule is not None and rule.status in {"ACTIVE", "PAUSED"}:
                rule.status = "COMPLETED"
        else:
            debt.status = "OPEN"
        await self.pg_session.flush()
        return payment

    async def _money_event_for_payment(self, debt: FosDebt, user_id: UUID, amount: Decimal, when: datetime) -> FosMoneyEvent:
        owner = user_id if debt.scope == "PERSONAL" else None
        event = FosMoneyEvent(
            scope=debt.scope,
            family_id=debt.family_id,
            owner_user_id=owner,
            kind="EXPENSE",
            name=f"{debt.name} payment",
            amount=amount,
            category_id=debt.category_id,
            occurred_at=when,
            let_everyone_edit=debt.let_everyone_edit,
            created_by=user_id,
        )
        self.pg_session.add(event)
        await self.pg_session.flush()
        party_type = "MEMBER" if debt.owner_type in {"MEMBER", "SELF"} else "FAMILY"
        self.pg_session.add(
            FosMoneyEventParty(
                event_id=event.id,
                party_type=party_type,
                user_id=debt.owner_user_id if party_type == "MEMBER" else None,
            )
        )
        pool_owner = debt.owner_user_id if debt.scope == "PERSONAL" else None
        balance = await SavingsLedgerService(self.pg_session).apply_movement(
            pool_for(debt.scope, debt.family_id, pool_owner or user_id if debt.scope == "PERSONAL" else None),
            amount,
            LEDGER_OUT,
            LEDGER_SOURCE_DEBT_PART_PAYMENT,
            source_id=event.id,
            description=event.name,
            occurred_at=when,
        )
        event.is_overdrawn = False
        after = await SavingsLedgerService(self.pg_session).balance(
            pool_for(debt.scope, debt.family_id, user_id if debt.scope == "PERSONAL" else None)
        )
        event.is_overdrawn = after < 0
        _ = balance
        return event

    async def record_payment(self, user_id: UUID, debt_id: UUID, req: DebtPaymentCreateRequest) -> FosDebt:
        debt, _ = await self._get_editable(user_id, debt_id)
        amount = self._q(req.amount)
        remaining = self._q(debt.amount) - self._q(debt.amount_paid)
        if amount > remaining:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"message": "Payment is more than the remaining amount", "errors": {"amount": "More than what is left"}},
            )
        when = req.paid_at or datetime.now(timezone.utc)
        event_id = None
        paid_before = self._q(debt.amount_paid)
        if req.affects_balance:
            event = await self._money_event_for_payment(debt, user_id, amount, when)
            event_id = event.id
        payment = await self._insert_payment(debt, user_id, amount, when, req.note, "MANUAL", req.affects_balance, event_id)
        self._log(
            debt,
            user_id,
            "PAYMENT_ADDED",
            payment_id=payment.id,
            amount_after=amount,
            paid_before=paid_before,
            paid_after=debt.amount_paid,
        )
        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt

    async def update_payment(
        self, user_id: UUID, debt_id: UUID, payment_id: UUID, req: DebtPaymentUpdateRequest
    ) -> FosDebt:
        from app.api.routes.money.money_service import MoneyService

        debt, _ = await self._get_editable(user_id, debt_id)
        payment = await self.pg_session.get(FosDebtPayment, payment_id, with_for_update=True)
        if payment is None or payment.debt_id != debt.id:
            raise HTTPException(status_code=404, detail="Payment not found")
        paid_before = self._q(debt.amount_paid)
        old_amount = self._q(payment.amount)
        new_amount = self._q(req.amount) if req.amount is not None else old_amount
        others = paid_before - old_amount
        if others + new_amount > self._q(debt.amount):
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "That is more than the debt total",
                    "errors": {"amount": "More than the total. Raise the total first."},
                },
            )
        event = await self.pg_session.get(FosMoneyEvent, payment.money_event_id) if payment.money_event_id else None
        if event is not None:
            delta = new_amount - self._q(event.amount)
            await MoneyService(self.pg_session)._adjust_balance(event, delta, "Edited debt payment")
            event.amount = new_amount
            if req.paid_at is not None:
                event.occurred_at = req.paid_at
        elif payment.affects_balance and payment.source != "OPENING" and new_amount != old_amount:
            delta = new_amount - old_amount
            await SavingsLedgerService(self.pg_session).apply_movement(
                pool_for(debt.scope, debt.family_id, user_id if debt.scope == "PERSONAL" else None),
                abs(delta),
                LEDGER_OUT if delta > 0 else LEDGER_IN,
                LEDGER_SOURCE_ADJUSTMENT,
                source_id=debt.id,
                description=f"Edited payment: {debt.name}",
            )
        payment.amount = new_amount
        if req.paid_at is not None:
            payment.paid_at = req.paid_at
        if "note" in req.model_fields_set:
            payment.note = req.note
        await self._resync_paid(debt)
        self._log(
            debt,
            user_id,
            "PAYMENT_EDITED",
            payment_id=payment.id,
            amount_before=old_amount,
            amount_after=new_amount,
            paid_before=paid_before,
            paid_after=debt.amount_paid,
        )
        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt

    async def delete_payment(self, user_id: UUID, debt_id: UUID, payment_id: UUID) -> FosDebt:
        debt, _ = await self._get_editable(user_id, debt_id)
        payment = await self.pg_session.get(FosDebtPayment, payment_id, with_for_update=True)
        if payment is None or payment.debt_id != debt.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found")
        amount = self._q(payment.amount)
        paid_before = self._q(debt.amount_paid)
        if payment.money_event_id:
            event = await self.pg_session.get(FosMoneyEvent, payment.money_event_id)
            if event is not None:
                await SavingsLedgerService(self.pg_session).apply_movement(
                    pool_for(event.scope, event.family_id, event.owner_user_id or user_id),
                    self._q(event.amount),
                    LEDGER_IN if event.kind == "EXPENSE" else LEDGER_OUT,
                    LEDGER_SOURCE_ADJUSTMENT,
                    source_id=event.id,
                    description=f"Deleted: {event.name}",
                )
                await self.pg_session.delete(event)
        elif payment.affects_balance and payment.source != "OPENING":
            await SavingsLedgerService(self.pg_session).apply_movement(
                pool_for(debt.scope, debt.family_id, user_id if debt.scope == "PERSONAL" else None),
                amount,
                LEDGER_IN,
                LEDGER_SOURCE_ADJUSTMENT,
                source_id=debt.id,
                description=f"Deleted payment: {debt.name}",
            )
        await self.pg_session.delete(payment)
        await self._resync_paid(debt)
        self._log(
            debt,
            user_id,
            "PAYMENT_DELETED",
            amount_before=amount,
            paid_before=paid_before,
            paid_after=debt.amount_paid,
        )
        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt

    async def payments_for(self, debt: FosDebt) -> list[tuple[FosDebtPayment, str | None, float, bool]]:
        rows = (
            await self.pg_session.execute(
                select(FosDebtPayment, FosProfile.display_name)
                .outerjoin(FosProfile, FosProfile.id == FosDebtPayment.created_by)
                .where(FosDebtPayment.debt_id == debt.id)
                .order_by(FosDebtPayment.paid_at.asc(), FosDebtPayment.id.asc())
            )
        ).all()
        running = Decimal("0")
        computed: list[tuple[FosDebtPayment, str | None, float, bool]] = []
        for payment, name in rows:
            running += self._q(payment.amount)
            remaining_after = float(self._q(debt.amount) - running)
            moved = payment.money_event_id is not None or (payment.affects_balance and payment.source != "OPENING")
            computed.append((payment, name, remaining_after, moved))
        computed.reverse()
        return computed

    async def changes_for(self, debt_id: UUID) -> list[tuple[FosDebtChange, str | None]]:
        rows = (
            await self.pg_session.execute(
                select(FosDebtChange, FosProfile.display_name)
                .outerjoin(FosProfile, FosProfile.id == FosDebtChange.created_by)
                .where(FosDebtChange.debt_id == debt_id)
                .order_by(FosDebtChange.created_at.desc(), FosDebtChange.id.desc())
                .limit(100)
            )
        ).all()
        return [(change, name) for change, name in rows]

    async def get_debt(self, user_id: UUID, debt_id: UUID) -> tuple[FosDebt, bool]:
        debt = await self.pg_session.get(FosDebt, debt_id)
        if debt is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Debt not found")
        is_head = False
        if debt.scope == "FAMILY":
            is_member, is_head = await self._check_family_membership(user_id, debt.family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this family")
        elif debt.owner_user_id != user_id and debt.created_by != user_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Debt not found")
        await self._attach_list_extras([debt], debt.scope, debt.family_id, user_id)
        return debt, is_head

    async def _attach_list_extras(self, debts: list[FosDebt], scope: str, family_id: UUID | None, user_id: UUID) -> None:
        if not debts:
            return
        from datetime import date
        from zoneinfo import ZoneInfo

        tz = await self._tz(scope, family_id, user_id)
        today = datetime.now(ZoneInfo(tz)).date()
        ids = [debt.id for debt in debts]
        last_rows = (
            await self.pg_session.execute(
                select(FosDebtPayment.debt_id, func.max(FosDebtPayment.paid_at))
                .where(FosDebtPayment.debt_id.in_(ids))
                .group_by(FosDebtPayment.debt_id)
            )
        ).all()
        last = {debt_id: paid_at for debt_id, paid_at in last_rows}
        rule_ids = [debt.linked_rule_id for debt in debts if debt.linked_rule_id]
        rules = {}
        if rule_ids:
            found = (
                await self.pg_session.execute(select(FosMoneyRule).where(FosMoneyRule.id.in_(rule_ids)))
            ).scalars().all()
            rules = {rule.id: rule for rule in found}
        for debt in debts:
            rule = rules.get(debt.linked_rule_id) if debt.linked_rule_id else None
            self.extras[debt.id] = {
                "last_payment_at": last.get(debt.id),
                "is_overdue": bool(debt.status == "OPEN" and debt.due_date is not None and debt.due_date < today),
                "emi_rule": rule if rule is not None and rule.status != "CANCELLED" else None,
            }
        _ = date

    async def summary(self, user_id: UUID, scope: str, family_id: UUID | None) -> dict:
        scope = (scope or "FAMILY").upper()
        filters = [FosDebt.scope == scope]
        if scope == "FAMILY":
            if not family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, _ = await self._check_family_membership(user_id, family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this family")
            filters.append(FosDebt.family_id == family_id)
        else:
            filters.append(FosDebt.owner_user_id == user_id)
        row = (
            await self.pg_session.execute(
                select(
                    func.coalesce(func.sum(FosDebt.amount), 0),
                    func.coalesce(func.sum(FosDebt.amount_paid), 0),
                    func.count().filter(FosDebt.status == "OPEN"),
                ).where(*filters)
            )
        ).one()
        total_f = float(row[0])
        paid_f = float(row[1])
        borrowed = {
            "total": total_f,
            "paid": paid_f,
            "remaining": max(0.0, total_f - paid_f),
            "open_count": int(row[2]),
        }
        from zoneinfo import ZoneInfo

        tz = await self._tz(scope, family_id, user_id)
        today = datetime.now(ZoneInfo(tz)).date()
        overdue = (
            await self.pg_session.execute(
                select(func.count())
                .select_from(FosDebt)
                .where(*filters, FosDebt.status == "OPEN", FosDebt.due_date.is_not(None), FosDebt.due_date < today)
            )
        ).scalar_one()
        nxt = (
            await self.pg_session.execute(
                select(FosDebt)
                .where(*filters, FosDebt.status == "OPEN", FosDebt.due_date.is_not(None), FosDebt.due_date >= today)
                .order_by(FosDebt.due_date.asc(), FosDebt.id.asc())
                .limit(1)
            )
        ).scalars().first()
        next_due = None
        if nxt is not None:
            next_due = {
                "id": nxt.id,
                "name": nxt.name,
                "due_date": nxt.due_date,
                "remaining_amount": float(self._q(nxt.amount) - self._q(nxt.amount_paid)),
            }
        return {"borrowed": borrowed, "overdue_count": int(overdue), "next_due": next_due}

    async def set_emi(self, user_id: UUID, debt_id: UUID, req: DebtEmiRequest) -> FosDebt:
        debt, _ = await self._get_editable(user_id, debt_id)
        if debt.status != "OPEN":
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="This debt is already settled")
        try:
            frequency = normalize_frequency(req.frequency)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
        tz = await self._tz(debt.scope, debt.family_id, user_id)
        first = at_eighteen_utc(req.next_emi_date or datetime.now(timezone.utc), tz)
        amount = self._q(req.emi_amount)
        rule = await self._linked_rule(debt)
        if rule is None or rule.status == "CANCELLED":
            rule = FosMoneyRule(
                scope=debt.scope,
                family_id=debt.family_id,
                owner_user_id=user_id if debt.scope == "PERSONAL" else None,
                kind="EXPENSE",
                name=f"{debt.name} EMI",
                amount=amount,
                frequency=frequency,
                every_n=req.every_n,
                anchor_day=local_date(first, tz).day,
                next_run_at=first,
                let_everyone_edit=debt.let_everyone_edit,
                created_by=user_id,
                debt_id=debt.id,
                status="ACTIVE",
            )
            self.pg_session.add(rule)
            await self.pg_session.flush()
            self.pg_session.add(
                FosMoneyRuleParty(
                    rule_id=rule.id,
                    party_type="MEMBER" if debt.owner_type in {"MEMBER", "SELF"} else "FAMILY",
                    user_id=debt.owner_user_id if debt.owner_type in {"MEMBER", "SELF"} else None,
                )
            )
            debt.linked_rule_id = rule.id
        else:
            rule.amount = amount
            rule.frequency = frequency
            rule.every_n = req.every_n
            rule.anchor_day = local_date(first, tz).day
            rule.next_run_at = first
            rule.status = "ACTIVE"
            rule.name = f"{debt.name} EMI"
        debt.has_emi = True
        debt.add_emi_to_paid = req.add_emi_to_paid
        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt

    async def clear_emi(self, user_id: UUID, debt_id: UUID) -> FosDebt:
        debt, _ = await self._get_editable(user_id, debt_id)
        rule = await self._linked_rule(debt)
        if rule is not None:
            rule.status = "CANCELLED"
            rule.debt_id = None
        debt.has_emi = False
        debt.linked_rule_id = None
        await self.pg_session.commit()
        await self.pg_session.refresh(debt)
        return debt
