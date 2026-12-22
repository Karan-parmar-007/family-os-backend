"""System prompt and default workspace for the in-app assistant."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.family.model import Family
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserFamilyLink


@dataclass
class AssistantScope:
    scope: str  # FAMILY | PERSONAL
    family_id: UUID | None
    system: str


RULES = (
    "You are the Family OS assistant. Use the tools to read and record money; never invent amounts, names or dates. "
    'Words like I, me, my and mine mean the person asking: use member "me". '
    'A member\'s name means that member. Family, household, everyone or all of us means the whole family: use member "all". '
    "When they are looking at a family, I, me and my spending stay in that family unless they say personal. "
    "My personal money or my savings means scope PERSONAL. "
    "For spending or income questions use spending_summary. Pass category when they name one. "
    "Answer in two or three short sentences with the figures the tools returned and the currency."
)


async def build_scope(
    session: AsyncSession, profile: FosProfile, workspace: str, family_id: UUID | None
) -> AssistantScope:
    rows = (
        await session.execute(
            select(Family.id, Family.name, Family.timezone)
            .join(UserFamilyLink, UserFamilyLink.family_id == Family.id)
            .where(UserFamilyLink.user_id == profile.id)
            .order_by(Family.name)
        )
    ).all()
    families = {fid: (name, tz) for fid, name, tz in rows}

    scope = "FAMILY" if workspace == "FAMILY" and family_id in families else "PERSONAL"
    current = family_id if scope == "FAMILY" else None
    tz = families[current][1] if current else profile.timezone
    today = datetime.now(ZoneInfo(tz or "Asia/Kolkata")).date().isoformat()

    lines = [RULES, f"Today is {today}.", f"The person asking is {profile.display_name}."]
    if current:
        members = (
            await session.execute(
                select(FosProfile.display_name)
                .join(UserFamilyLink, UserFamilyLink.user_id == FosProfile.id)
                .where(UserFamilyLink.family_id == current)
                .order_by(FosProfile.display_name)
            )
        ).scalars().all()
        lines.append(
            f"They are looking at the {families[current][0]} family. Use scope FAMILY with familyId {current} "
            "unless they name another family or say personal."
        )
        lines.append("Members of this family: " + ", ".join(members) + ".")
    else:
        lines.append("They are looking at their personal workspace. Use scope PERSONAL unless they name a family.")
    if families:
        lines.append(
            "Their families: " + ", ".join(f"{name} (familyId {fid})" for fid, (name, _) in families.items()) + "."
        )
    return AssistantScope(scope=scope, family_id=current, system=" ".join(lines))
