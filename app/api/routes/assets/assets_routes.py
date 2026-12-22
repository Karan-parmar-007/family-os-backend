import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.api.all_dependencies.part_of_the_family import LoggedInFamilyMemberDep
from app.api.dependencies import AssetsServiceDep
from app.api.routes.assets.assets_schemas import (
    AssetCreateRequest,
    AssetListResponse,
    AssetResponse,
    AssetUpdateRequest,
)
from app.api.routes.family.model import Family
from app.api.routes.profile.model import FosProfile
from app.api.schemas.pagination import PaginationDep
from app.core.scope import (
    ScopeContext,
    entity_can_edit,
    load_scope_context,
    require_entity_editable,
    require_entity_visible,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/families/{family_id}/assets", tags=["assets"])


def _resp(asset, is_personal: bool, *, can_edit: bool, currency: str) -> AssetResponse:
    data = asset.model_dump()
    data["is_personal"] = is_personal
    data["can_edit"] = can_edit
    data["currency"] = currency
    return AssetResponse.model_validate(data)


async def _currencies(session, family_id: UUID | None, rows: list[tuple]) -> dict:
    """Currency of each asset: the family ledger, or the owner's personal ledger."""
    family_currency = None
    if family_id is not None:
        family = await session.get(Family, family_id)
        family_currency = family.currency if family is not None else "USD"
    owner_ids = {asset.user_id for asset, personal in rows if personal and getattr(asset, "user_id", None)}
    owners: dict = {}
    if owner_ids:
        found = await session.execute(
            select(FosProfile.id, FosProfile.personal_currency).where(FosProfile.id.in_(owner_ids))
        )
        owners = {row.id: row.personal_currency for row in found}
    out = {}
    for asset, personal in rows:
        if personal:
            out[asset.id] = owners.get(asset.user_id) or family_currency or "USD"
        else:
            out[asset.id] = family_currency or "USD"
    return out


async def _ctx(assets_service, user_id: UUID, family_id: UUID) -> ScopeContext:
    ctx = await load_scope_context(assets_service.pg_session, user_id, family_id)
    if ctx is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this family")
    return ctx


@router.get("", response_model=AssetListResponse)
async def list_assets(
    family_member: LoggedInFamilyMemberDep,
    assets_service: AssetsServiceDep,
    pagination: PaginationDep,
    family_id: UUID,
    category_id: UUID | None = Query(default=None),
) -> AssetListResponse:
    ctx = await _ctx(assets_service, family_member.id, family_id)
    items, total, total_value = await assets_service.list_assets(
        family_id, pagination, scope_ctx=ctx, category_id=category_id
    )
    currencies = await _currencies(assets_service.pg_session, family_id, items)
    return AssetListResponse.from_page(
        [
            _resp(a, p, can_edit=entity_can_edit(ctx, a, is_personal=p), currency=currencies[a.id])
            for a, p in items
        ],
        total=total,
        pagination=pagination,
    ).model_copy(update={"total_value": total_value})


@router.post("", response_model=AssetResponse, status_code=status.HTTP_201_CREATED)
async def create_asset(
    family_member: LoggedInFamilyMemberDep,
    assets_service: AssetsServiceDep,
    request: AssetCreateRequest,
    family_id: UUID,
) -> AssetResponse:
    asset, is_personal = await assets_service.create_asset(family_id, family_member.id, request)
    currencies = await _currencies(assets_service.pg_session, family_id, [(asset, is_personal)])
    return _resp(asset, is_personal, can_edit=True, currency=currencies[asset.id])


@router.get("/{asset_id}", response_model=AssetResponse)
async def get_asset(
    family_member: LoggedInFamilyMemberDep,
    assets_service: AssetsServiceDep,
    family_id: UUID,
    asset_id: UUID,
) -> AssetResponse:
    found = await assets_service.get_asset(asset_id, family_id)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    asset, is_personal = found
    try:
        ctx = await require_entity_visible(
            assets_service.pg_session, family_member.id, family_id, asset, is_personal=is_personal
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    currencies = await _currencies(assets_service.pg_session, family_id, [(asset, is_personal)])
    return _resp(
        asset,
        is_personal,
        can_edit=entity_can_edit(ctx, asset, is_personal=is_personal),
        currency=currencies[asset.id],
    )


@router.patch("/{asset_id}", response_model=AssetResponse)
async def update_asset(
    family_member: LoggedInFamilyMemberDep,
    assets_service: AssetsServiceDep,
    request: AssetUpdateRequest,
    family_id: UUID,
    asset_id: UUID,
) -> AssetResponse:
    found = await assets_service.get_asset(asset_id, family_id)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    asset, is_personal = found
    try:
        ctx = await require_entity_editable(
            assets_service.pg_session, family_member.id, family_id, asset, is_personal=is_personal
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    updated = await assets_service.update_asset(
        asset, request, actor_id=family_member.id, is_head=bool(ctx and ctx.is_family_manager)
    )
    currencies = await _currencies(assets_service.pg_session, family_id, [(updated, is_personal)])
    return _resp(updated, is_personal, can_edit=True, currency=currencies[updated.id])


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(
    family_member: LoggedInFamilyMemberDep,
    assets_service: AssetsServiceDep,
    family_id: UUID,
    asset_id: UUID,
) -> None:
    found = await assets_service.get_asset(asset_id, family_id)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    asset, is_personal = found
    try:
        await require_entity_editable(
            assets_service.pg_session, family_member.id, family_id, asset, is_personal=is_personal
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    await assets_service.delete_asset(asset)
