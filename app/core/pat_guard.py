"""Personal access tokens. A fos_pat_ bearer is the caller; cookies are ignored."""

from __future__ import annotations

import hmac
from datetime import datetime, timezone

from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.access_token.access_token_service import hash_token
from app.api.routes.access_token.model import FosAccessToken
from app.api.routes.profile.model import FosProfile

# A read-only token may POST these paths. The assistant and MCP speak by POST
# but only act as the signed-in person, so they are listed here.
READONLY_POST_PREFIXES = (
    "/api/familyos/mcp",
    "/api/familyos/assistant",
)

VAULT_BLOCKED = ("/vault/setup-pin", "/vault/unlock", "/vault/change-pin", "/vault/pin-reset")


def _path(request: Request) -> str:
    return request.url.path


def enforce_pat(request: Request) -> None:
    if getattr(request.state, "auth_kind", None) != "pat":
        return
    path = _path(request)
    if path.startswith("/api/familyos/access-tokens") or "/admin" in path:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This token cannot be used here")
    if any(piece in path for piece in VAULT_BLOCKED):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This token cannot open the vault")
    if path.startswith("/api/familyos/vault") and request.headers.get("x-vault-token"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This token cannot reveal vault secrets")
    if request.state.pat_read_only and request.method not in {"GET", "HEAD", "OPTIONS"}:
        if not any(path == prefix or path.startswith(prefix + "/") for prefix in READONLY_POST_PREFIXES):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This token is read-only")


async def resolve_pat(request: Request, session: AsyncSession) -> FosProfile | None:
    """Return the profile when the request carries a fos_pat_ bearer. None if it does not."""
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer fos_pat_"):
        return None
    token = header.split(" ", 1)[1].strip()
    row = (
        await session.execute(select(FosAccessToken).where(FosAccessToken.token_hash == hash_token(token)))
    ).scalars().first()
    now = datetime.now(timezone.utc)
    if (
        row is None
        or row.revoked_at is not None
        or (row.expires_at is not None and row.expires_at <= now)
        or not hmac.compare_digest(row.token_hash, hash_token(token))
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access token is not valid")
    profile = await session.get(FosProfile, row.profile_id)
    if profile is None or not profile.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access token is not valid")
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() > 60:
        row.last_used_at = now
        await session.commit()
    request.state.auth_kind = "pat"
    request.state.pat_read_only = bool(row.read_only)
    request.state.pat_profile_id = profile.id
    return profile
