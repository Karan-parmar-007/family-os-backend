from datetime import date, datetime
from uuid import UUID
from typing import Optional

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import CurrentUserDep, PGSessionDep
from app.api.routes.analytics.analytics_service import AnalyticsService

router = APIRouter(prefix="/analytics", tags=["analytics"])


def get_service(session: PGSessionDep) -> AnalyticsService:
    return AnalyticsService(session)


def _camel(key: str) -> str:
    parts = key.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _json(value):
    if isinstance(value, dict):
        return {_camel(key): _json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


@router.get("/overview")
async def overview(
    current_user: CurrentUserDep,
    scope: str = Query(default="FAMILY"),
    family_id: Optional[UUID] = Query(default=None),
    months: int = Query(default=6, ge=1, le=24),
    service: AnalyticsService = Depends(get_service),
) -> dict:
    return _json(await service.overview(current_user.id, scope, family_id, months))


@router.get("/categories")
async def categories(
    current_user: CurrentUserDep,
    kind: str = Query(...),
    scope: str = Query(default="FAMILY"),
    family_id: Optional[UUID] = Query(default=None),
    from_date: datetime = Query(..., alias="from"),
    to_date: datetime = Query(..., alias="to"),
    service: AnalyticsService = Depends(get_service),
) -> list[dict]:
    return _json(await service.categories(current_user.id, scope, family_id, kind, from_date, to_date))
