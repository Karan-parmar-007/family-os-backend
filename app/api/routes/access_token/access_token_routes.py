from datetime import datetime
from uuid import UUID
from typing import Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.api.dependencies import CurrentUserDep, PGSessionDep
from app.api.routes.access_token.access_token_service import AccessTokenService

router = APIRouter(prefix="/access-tokens", tags=["access-tokens"])
_camel = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class TokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    read_only: bool = False
    expires_in_days: Optional[int] = Field(default=None, ge=1, le=365)
    model_config = _camel


class TokenOut(BaseModel):
    id: UUID
    name: str
    token_prefix: str
    read_only: bool
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime
    model_config = _camel


class TokenCreated(TokenOut):
    token: str


def _out(row) -> TokenOut:
    return TokenOut(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        read_only=row.read_only,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
        created_at=row.created_at,
    )


def get_service(session: PGSessionDep) -> AccessTokenService:
    return AccessTokenService(session)


@router.get("", response_model=list[TokenOut])
async def list_tokens(current_user: CurrentUserDep, service: AccessTokenService = Depends(get_service)) -> list[TokenOut]:
    return [_out(row) for row in await service.list_tokens(current_user.id)]


@router.post("", response_model=TokenCreated, status_code=status.HTTP_201_CREATED)
async def create_token(
    body: TokenCreate,
    current_user: CurrentUserDep,
    service: AccessTokenService = Depends(get_service),
) -> TokenCreated:
    row, secret = await service.create_token(current_user.id, body.name, body.read_only, body.expires_in_days)
    base = _out(row)
    return TokenCreated(**base.model_dump(), token=secret)


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(
    token_id: UUID,
    current_user: CurrentUserDep,
    service: AccessTokenService = Depends(get_service),
):
    await service.revoke(current_user.id, token_id)
