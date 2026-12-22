"""Totals of expenses or income for a workspace, a member, a category and a date range.

Rules:
- PERSONAL: events with scope PERSONAL and owner_user_id = the caller. member is ignored.
- FAMILY: the caller must be a member of the family. Events with scope FAMILY and that family_id.
  member empty or all/everyone/family/household: whole family.
  member me/i/my/mine/myself: the caller.
  otherwise a member UUID or a name, matched case-insensitively against display_name
  (exact, then first word, then names that start with the text).
  A member filter keeps events that have a party row MEMBER with that user_id.
  Household (party FAMILY) entries belong to no single member.
- kind: EXPENSE (default) or INCOME.
- category: name matched against fos_categories of the same scope and category_type = kind.
  none / uncategorised / uncategorized means category_id IS NULL.
- Dates: from_date and to_date as YYYY-MM-DD. Default is the first of this month through today
  in the family timezone (FAMILY) or the profile timezone (PERSONAL).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.category.category_model import FosCategory
from app.api.routes.family.model import Family
from app.api.routes.money.model import FosMoneyEvent, FosMoneyEventParty
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserFamilyLink

WHOLE_FAMILY = {"all", "everyone", "family", "household"}
SELF = {"me", "i", "my", "mine", "myself"}
NO_CATEGORY = {"none", "uncategorised", "uncategorized"}


def _money(value) -> float:
    return round(float(value or 0), 2)


def _parse_day(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


async def _members(session: AsyncSession, family_id: UUID) -> list[tuple[UUID, str]]:
    rows = (
        await session.execute(
            select(FosProfile.id, FosProfile.display_name)
            .join(UserFamilyLink, UserFamilyLink.user_id == FosProfile.id)
            .where(UserFamilyLink.family_id == family_id)
            .order_by(FosProfile.display_name)
        )
    ).all()
    return [(uid, name) for uid, name in rows]


def _match_member(text: str, members: list[tuple[UUID, str]]) -> tuple[UUID, str] | dict:
    needle = text.strip()
    try:
        wanted = UUID(needle)
    except ValueError:
        wanted = None
    if wanted is not None:
        for uid, name in members:
            if uid == wanted:
                return uid, name
        names = ", ".join(name for _, name in members)
        return {"error": f"No member called {text}. Members: {names}"}

    lower = needle.lower()
    exact = [(uid, name) for uid, name in members if name.lower() == lower]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        names = ", ".join(name for _, name in exact)
        return {"error": f"More than one member matches {text}: {names}. Which one?"}

    first = [(uid, name) for uid, name in members if name.split()[0].lower() == lower]
    if len(first) == 1:
        return first[0]
    if len(first) > 1:
        names = ", ".join(name for _, name in first)
        return {"error": f"More than one member matches {text}: {names}. Which one?"}

    prefix = [(uid, name) for uid, name in members if name.lower().startswith(lower)]
    if len(prefix) == 1:
        return prefix[0]
    if len(prefix) > 1:
        names = ", ".join(name for _, name in prefix)
        return {"error": f"More than one member matches {text}: {names}. Which one?"}

    names = ", ".join(name for _, name in members)
    return {"error": f"No member called {text}. Members: {names}"}


async def _match_category(
    session: AsyncSession,
    *,
    scope: str,
    family_id: UUID | None,
    user_id: UUID,
    kind: str,
    text: str,
) -> tuple[UUID | None, str] | dict:
    needle = text.strip()
    if needle.lower() in NO_CATEGORY:
        return None, "Uncategorised"

    filters = [FosCategory.scope == scope, FosCategory.category_type == kind]
    if scope == "FAMILY":
        filters.append(FosCategory.family_id == family_id)
    else:
        filters.append(FosCategory.owner_user_id == user_id)

    rows = (
        await session.execute(select(FosCategory.id, FosCategory.name).where(*filters).order_by(FosCategory.name))
    ).all()
    lower = needle.lower()
    exact = [(cid, name) for cid, name in rows if name.lower() == lower]
    if len(exact) == 1:
        return exact[0]
    contains = [(cid, name) for cid, name in rows if lower in name.lower()]
    if len(contains) == 1:
        return contains[0]
    names = ", ".join(name for _, name in rows[:30]) or "none"
    return {"error": f"No category called {text}. Categories: {names}"}


async def spending_summary(
    session: AsyncSession,
    *,
    user_id: UUID,
    scope: str,
    family_id: UUID | None,
    kind: str = "EXPENSE",
    member: str | None = None,
    category: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict:
    kind = (kind or "EXPENSE").upper()
    if kind not in {"EXPENSE", "INCOME"}:
        kind = "EXPENSE"
    scope = (scope or "PERSONAL").upper()

    family_name = None
    currency = "USD"
    tz_name = "Asia/Kolkata"
    profile = await session.get(FosProfile, user_id)
    if profile is not None:
        currency = profile.personal_currency
        tz_name = profile.timezone or tz_name

    if scope == "FAMILY":
        if family_id is None:
            raise HTTPException(status_code=400, detail="Say which family: call list_workspaces for the familyId")
        link = (
            await session.execute(
                select(UserFamilyLink).where(
                    UserFamilyLink.user_id == user_id, UserFamilyLink.family_id == family_id
                )
            )
        ).scalars().first()
        if link is None:
            raise HTTPException(status_code=403, detail="You are not a member of this family")
        family = await session.get(Family, family_id)
        if family is None:
            raise HTTPException(status_code=404, detail="Family not found")
        family_name = family.name
        currency = family.currency
        tz_name = family.timezone or tz_name
    else:
        scope = "PERSONAL"
        family_id = None

    tz = ZoneInfo(tz_name)
    today = datetime.now(tz).date()
    if from_date and _parse_day(from_date) is None:
        return {"error": "Dates look like 2026-12-01"}
    if to_date and _parse_day(to_date) is None:
        return {"error": "Dates look like 2026-12-01"}
    start_day = _parse_day(from_date) or today.replace(day=1)
    end_day = _parse_day(to_date) or today
    start = datetime.combine(start_day, time.min, tzinfo=tz)
    end = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=tz)

    filters = [
        FosMoneyEvent.scope == scope,
        FosMoneyEvent.kind == kind,
        FosMoneyEvent.occurred_at >= start,
        FosMoneyEvent.occurred_at < end,
    ]
    if scope == "FAMILY":
        filters.append(FosMoneyEvent.family_id == family_id)
    else:
        filters.append(FosMoneyEvent.owner_user_id == user_id)

    who = "you"
    member_id: UUID | None = None
    if scope == "FAMILY":
        members = await _members(session, family_id)
        raw_member = (member or "").strip()
        if not raw_member or raw_member.lower() in WHOLE_FAMILY:
            who = "the whole family"
        elif raw_member.lower() in SELF:
            member_id = user_id
            who = profile.display_name if profile else "you"
        else:
            matched = _match_member(raw_member, members)
            if isinstance(matched, dict):
                return matched
            member_id, who = matched

    category_name = None
    category_id: UUID | None | object = object()
    if category and category.strip():
        matched_cat = await _match_category(
            session, scope=scope, family_id=family_id, user_id=user_id, kind=kind, text=category
        )
        if isinstance(matched_cat, dict):
            return matched_cat
        category_id, category_name = matched_cat

    event_query = select(FosMoneyEvent).where(*filters)
    if member_id is not None:
        event_query = event_query.join(
            FosMoneyEventParty, FosMoneyEventParty.event_id == FosMoneyEvent.id
        ).where(
            FosMoneyEventParty.party_type == "MEMBER",
            FosMoneyEventParty.user_id == member_id,
        )
    if category is not None and category.strip():
        if category_id is None:
            event_query = event_query.where(FosMoneyEvent.category_id.is_(None))
        else:
            event_query = event_query.where(FosMoneyEvent.category_id == category_id)

    events = (await session.execute(event_query)).scalars().unique().all()
    total = _money(sum(float(event.amount) for event in events))
    count = len(events)

    cat_ids = {event.category_id for event in events if event.category_id}
    cat_names: dict[UUID, str] = {}
    if cat_ids:
        for cid, name in (
            await session.execute(select(FosCategory.id, FosCategory.name).where(FosCategory.id.in_(cat_ids)))
        ).all():
            cat_names[cid] = name

    by_cat: dict[str, float] = {}
    for event in events:
        label = cat_names.get(event.category_id, "Uncategorised") if event.category_id else "Uncategorised"
        by_cat[label] = by_cat.get(label, 0.0) + float(event.amount)
    by_category = [
        {"name": name, "total": _money(amount)}
        for name, amount in sorted(by_cat.items(), key=lambda item: item[1], reverse=True)[:8]
    ]

    by_member: list[dict] = []
    if scope == "FAMILY" and member_id is None and events:
        event_ids = [event.id for event in events]
        party_rows = (
            await session.execute(
                select(
                    FosMoneyEventParty.party_type,
                    FosMoneyEventParty.user_id,
                    FosProfile.display_name,
                    FosMoneyEvent.amount,
                )
                .join(FosMoneyEvent, FosMoneyEvent.id == FosMoneyEventParty.event_id)
                .outerjoin(FosProfile, FosProfile.id == FosMoneyEventParty.user_id)
                .where(FosMoneyEventParty.event_id.in_(event_ids))
            )
        ).all()
        people: dict[str, float] = {}
        for party_type, uid, name, amount in party_rows:
            label = "Household" if party_type == "FAMILY" or uid is None else (name or "Member")
            people[label] = people.get(label, 0.0) + float(amount)
        by_member = [
            {"name": name, "total": _money(amount)}
            for name, amount in sorted(people.items(), key=lambda item: item[1], reverse=True)
        ]

    largest_events = sorted(events, key=lambda event: float(event.amount), reverse=True)[:5]
    largest = [
        {
            "name": event.name,
            "amount": _money(event.amount),
            "date": event.occurred_at.astimezone(tz).date().isoformat(),
            "category": cat_names.get(event.category_id) if event.category_id else "Uncategorised",
        }
        for event in largest_events
    ]

    return {
        "scope": scope,
        "family": family_name,
        "currency": currency,
        "kind": kind,
        "who": who,
        "category": category_name,
        "from": start_day.isoformat(),
        "to": end_day.isoformat(),
        "total": total,
        "count": count,
        "byCategory": by_category,
        "byMember": by_member,
        "largest": largest,
    }
