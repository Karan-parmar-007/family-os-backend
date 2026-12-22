from app.auth.fos_profile import FosProfileDep as CurrentUserDep
# app/api/dependencies.py

from typing import Annotated
from fastapi import Depends


from app.api.db_dependencies import GarageClientDep, MongoDBDep, PGSessionDep
from app.api.routes.assets.assets_service import AssetsService
from app.api.routes.document.document_service import DocumentService
from app.api.routes.family.family_service import FamilyService
from app.api.routes.health.health_service import HealthService
from app.api.routes.insurance.insurance_service import InsuranceService
from app.api.routes.notification.notification_service import NotificationService
from app.api.routes.upcoming.upcoming_service import UpcomingService


async def get_health_service(
    session: PGSessionDep,
    mongo: MongoDBDep,
    garage_client: GarageClientDep,
) -> HealthService:
    return HealthService(
        pg_session=session,
        mongo_db=mongo,
        garage_client=garage_client,
    )


async def get_family_service(session: PGSessionDep) -> FamilyService:
    return FamilyService(pg_session=session)


async def get_document_service(
    session: PGSessionDep,
    garage_client: GarageClientDep,
) -> DocumentService:
    return DocumentService(pg_session=session, garage_client=garage_client)


async def get_assets_service(session: PGSessionDep) -> AssetsService:
    return AssetsService(pg_session=session)


async def get_insurance_service(session: PGSessionDep) -> InsuranceService:
    return InsuranceService(pg_session=session)


async def get_notification_service(session: PGSessionDep) -> NotificationService:
    return NotificationService(pg_session=session)


async def get_upcoming_service(session: PGSessionDep) -> UpcomingService:
    return UpcomingService(pg_session=session)


type HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]
type FamilyServiceDep = Annotated[FamilyService, Depends(get_family_service)]
type DocumentServiceDep = Annotated[DocumentService, Depends(get_document_service)]
type AssetsServiceDep = Annotated[AssetsService, Depends(get_assets_service)]
type InsuranceServiceDep = Annotated[InsuranceService, Depends(get_insurance_service)]
type NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]
type UpcomingServiceDep = Annotated[UpcomingService, Depends(get_upcoming_service)]
