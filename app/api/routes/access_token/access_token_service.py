import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.access_token.model import FosAccessToken

PREFIX = "fos_pat_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AccessTokenService:
    def __init__(self, pg_session: AsyncSession):
        self.pg_session = pg_session

    async def list_tokens(self, profile_id: UUID) -> list[FosAccessToken]:
        rows = (
            await self.pg_session.execute(
                select(FosAccessToken)
                .where(FosAccessToken.profile_id == profile_id, FosAccessToken.revoked_at.is_(None))
                .order_by(FosAccessToken.created_at.desc())
            )
        ).scalars().all()
        return list(rows)

    async def create_token(self, profile_id: UUID, name: str, read_only: bool, expires_in_days: int | None) -> tuple[FosAccessToken, str]:
        active = (
            await self.pg_session.execute(
                select(func.count()).select_from(FosAccessToken).where(
                    FosAccessToken.profile_id == profile_id, FosAccessToken.revoked_at.is_(None)
                )
            )
        ).scalar_one()
        if active >= 20:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="You already have 20 active tokens")
        secret = PREFIX + secrets.token_urlsafe(32)
        expires = None
        if expires_in_days is not None:
            expires = datetime.now(timezone.utc) + timedelta(days=expires_in_days)
        row = FosAccessToken(
            profile_id=profile_id,
            name=name.strip(),
            token_hash=hash_token(secret),
            token_prefix=secret[:12],
            read_only=read_only,
            expires_at=expires,
        )
        self.pg_session.add(row)
        await self.pg_session.commit()
        await self.pg_session.refresh(row)
        return row, secret

    async def revoke(self, profile_id: UUID, token_id: UUID) -> None:
        row = await self.pg_session.get(FosAccessToken, token_id)
        if row is None or row.profile_id != profile_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")
        row.revoked_at = datetime.now(timezone.utc)
        await self.pg_session.commit()
