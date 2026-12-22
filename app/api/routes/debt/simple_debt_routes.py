import logging
from typing import Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Query, status

from app.api.dependencies import CurrentUserDep, PGSessionDep
from app.api.routes.debt.simple_debt_schemas import (
    DebtCreateRequest,
    DebtDetailResponse,
    DebtEmiRequest,
    DebtListResponse,
    DebtChangeResponse,
    DebtPaymentCreateRequest,
    DebtPaymentResponse,
    DebtPaymentUpdateRequest,
    DebtResponse,
    DebtSummaryResponse,
    DebtUpdateRequest,
    DebtEmiResponse,
)
from app.api.routes.debt.simple_debt_service import SimpleDebtService
from app.api.schemas.pagination import PaginationDep

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/debts", tags=["debts"])


def get_debt_service(session: PGSessionDep) -> SimpleDebtService:
    return SimpleDebtService(session)


def _emi(extra: dict) -> DebtEmiResponse | None:
    rule = extra.get("emi_rule")
    if rule is None:
        return None
    return DebtEmiResponse(
        rule_id=rule.id,
        amount=float(rule.amount),
        frequency=rule.frequency,
        every_n=rule.every_n or 1,
        next_run_at=rule.next_run_at,
        status=rule.status,
    )


def _format_debt(d, can_edit: bool = True, extra: dict | None = None) -> DebtResponse:
    extra = extra or {}
    amt = float(d.amount)
    paid = float(d.amount_paid)
    remaining = max(0.0, amt - paid)
    return DebtResponse(
        id=d.id,
        scope=d.scope,
        family_id=d.family_id,
        owner_type=d.owner_type,
        owner_user_id=d.owner_user_id,
        name=d.name,
        counterparty=d.counterparty,
        due_date=d.due_date,
        started_on=d.started_on,
        interest_rate=float(d.interest_rate) if d.interest_rate is not None else None,
        notes=d.notes,
        amount=amt,
        amount_paid=paid,
        remaining_amount=remaining,
        has_emi=d.has_emi,
        add_emi_to_paid=d.add_emi_to_paid,
        category_id=d.category_id,
        linked_rule_id=d.linked_rule_id,
        document_id=d.document_id,
        let_everyone_edit=d.let_everyone_edit,
        can_edit=can_edit,
        created_by=d.created_by,
        status=d.status,
        is_overdue=bool(extra.get("is_overdue")),
        progress_pct=round((paid / amt) * 100, 1) if amt else 0,
        last_payment_at=extra.get("last_payment_at"),
        emi=_emi(extra),
        created_at=d.created_at,
        updated_at=d.updated_at,
    )


async def _shown(service: SimpleDebtService, user_id, debt, is_head: bool | None = None) -> DebtResponse:
    await service._attach_list_extras([debt], debt.scope, debt.family_id, user_id)
    return _format_debt(debt, await service.can_edit(user_id, debt, is_head=is_head), service.extras.get(debt.id))


@router.post("", response_model=DebtResponse, status_code=status.HTTP_201_CREATED)
async def create_debt(
    request: DebtCreateRequest,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.create_debt(current_user.id, request)
    return await _shown(service, current_user.id, debt)


@router.get("/summary", response_model=DebtSummaryResponse)
async def debt_summary(
    current_user: CurrentUserDep,
    scope: str = Query(default="FAMILY"),
    family_id: Optional[UUID] = Query(default=None),
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtSummaryResponse:
    return DebtSummaryResponse.model_validate(await service.summary(current_user.id, scope, family_id))


@router.get("", response_model=DebtListResponse)
async def list_debts(
    current_user: CurrentUserDep,
    pagination: PaginationDep,
    scope: str = Query(default="FAMILY"),
    family_id: Optional[UUID] = Query(default=None),
    status: Optional[str] = Query(default=None),
    category_id: Optional[UUID] = Query(default=None),
    q: Optional[str] = Query(default=None, max_length=100),
    overdue: bool = Query(default=False),
    sort: str = Query(default="created"),
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtListResponse:
    items, total, is_head = await service.list_debts(
        current_user.id,
        scope=scope,
        family_id=family_id,
        status_filter=status,
        pagination=pagination,
        category_id=category_id,
        q=q,
        overdue=overdue,
        sort=sort,
    )
    return DebtListResponse.from_page(
        [_format_debt(d, await service.can_edit(current_user.id, d, is_head=is_head), service.extras.get(d.id)) for d in items],
        total=total,
        pagination=pagination,
    )


@router.get("/{debt_id}", response_model=DebtDetailResponse)
async def get_debt(
    debt_id: UUID,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtDetailResponse:
    debt, is_head = await service.get_debt(current_user.id, debt_id)
    base = _format_debt(debt, await service.can_edit(current_user.id, debt, is_head=is_head), service.extras.get(debt.id))
    payments = [
        DebtPaymentResponse(
            id=payment.id,
            amount=float(payment.amount),
            paid_at=payment.paid_at,
            note=payment.note,
            source=payment.source,
            affects_balance=payment.affects_balance,
            created_by=payment.created_by,
            created_by_name=name,
            remaining_after=remaining_after,
            moved_savings=moved,
        )
        for payment, name, remaining_after, moved in await service.payments_for(debt)
    ]
    changes = [
        DebtChangeResponse(
            id=change.id,
            kind=change.kind,
            payment_id=change.payment_id,
            amount_before=float(change.amount_before) if change.amount_before is not None else None,
            amount_after=float(change.amount_after) if change.amount_after is not None else None,
            paid_before=float(change.paid_before) if change.paid_before is not None else None,
            paid_after=float(change.paid_after) if change.paid_after is not None else None,
            note=change.note,
            created_by_name=name,
            created_at=change.created_at,
        )
        for change, name in await service.changes_for(debt.id)
    ]
    return DebtDetailResponse(**base.model_dump(), payments=payments, changes=changes)


@router.post("/{debt_id}/payments", response_model=DebtResponse)
async def record_payment(
    debt_id: UUID,
    request: DebtPaymentCreateRequest,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.record_payment(current_user.id, debt_id, request)
    return await _shown(service, current_user.id, debt)


@router.patch("/{debt_id}/payments/{payment_id}", response_model=DebtResponse)
async def update_payment(
    debt_id: UUID,
    payment_id: UUID,
    request: DebtPaymentUpdateRequest,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.update_payment(current_user.id, debt_id, payment_id, request)
    return await _shown(service, current_user.id, debt)


@router.delete("/{debt_id}/payments/{payment_id}", response_model=DebtResponse)
async def delete_payment(
    debt_id: UUID,
    payment_id: UUID,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.delete_payment(current_user.id, debt_id, payment_id)
    return await _shown(service, current_user.id, debt)


@router.put("/{debt_id}/emi", response_model=DebtResponse)
async def set_emi(
    debt_id: UUID,
    request: DebtEmiRequest,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.set_emi(current_user.id, debt_id, request)
    return await _shown(service, current_user.id, debt)


@router.delete("/{debt_id}/emi", response_model=DebtResponse)
async def clear_emi(
    debt_id: UUID,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.clear_emi(current_user.id, debt_id)
    return await _shown(service, current_user.id, debt)


@router.patch("/{debt_id}", response_model=DebtResponse)
async def update_debt(
    debt_id: UUID,
    request: DebtUpdateRequest,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
) -> DebtResponse:
    debt = await service.update_debt(current_user.id, debt_id, request)
    return await _shown(service, current_user.id, debt)


@router.delete("/{debt_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_debt(
    debt_id: UUID,
    current_user: CurrentUserDep,
    service: SimpleDebtService = Depends(get_debt_service),
):
    await service.delete_debt(current_user.id, debt_id)
