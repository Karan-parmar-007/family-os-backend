"""Resolve the Family OS profile for an authenticated SSO identity."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.api.db_dependencies import PGSessionDep
from app.api.routes.profile.model import FosProfile
from app.api.routes.profile.profile_service import ProfileService
from app.core.pat_guard import enforce_pat, resolve_pat
from karan_sso.fastapi import get_sso


async def get_required_fos_profile(
    request: Request,
    session: PGSessionDep,
) -> FosProfile:
    """SSO JWT user_id is a Mongo ObjectId string, not fos_profiles.id.

    A bearer token starting with fos_pat_ is a personal access token and is
    resolved here. It does not fall through to SSO.
    """
    profile = await resolve_pat(request, session)
    if profile is not None:
        enforce_pat(request)
        return profile
    identity = await get_sso().identity(request)
    request.state.auth_kind = "sso"
    profile = await ProfileService(session).get_by_sso_id(identity.user_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Profile not found. Complete /me/setup first.",
        )
    if not profile.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Profile is inactive",
        )
    return profile


FosProfileDep = Annotated[FosProfile, Depends(get_required_fos_profile)]
