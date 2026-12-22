import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.agent.assistant_routes import _context
from app.agent.tools import ToolRunner
from app.api.routes.category.category_model import FosCategory
from app.api.routes.family.model import Family, FamilyTotalSavings
from app.api.routes.money.model import FosMoneyEvent, FosMoneyEventParty
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserBase, UserFamilyLink


def test_context_parses_legacy_and_junk():
    family_id = uuid4()
    parsed = _context(f"Family workspace {family_id}")
    assert parsed.workspace == "FAMILY"
    assert parsed.family_id == family_id
    junk = _context("junk")
    assert junk.workspace == "PERSONAL"
    assert junk.family_id is None


@pytest.mark.asyncio
async def test_spending_summary_filters(db_session):
    now = datetime.now(timezone.utc)
    tz = ZoneInfo("Asia/Kolkata")
    local_now = datetime.now(tz)
    this_month = local_now.replace(day=min(local_now.day, 15), hour=12, minute=0, second=0, microsecond=0)
    last_month = (this_month.replace(day=1) - timedelta(days=1)).replace(hour=12)

    a_id, b_id, outsider_id = uuid4(), uuid4(), uuid4()
    fam_id = uuid4()
    emails = {
        a_id: f"spend-a-{a_id.hex[:6]}@example.com",
        b_id: f"spend-b-{b_id.hex[:6]}@example.com",
        outsider_id: f"spend-c-{outsider_id.hex[:6]}@example.com",
    }
    names = {a_id: "Karan", b_id: "Asha Mehta", outsider_id: "Outsider"}
    db_session.add_all(
        [
            UserBase(id=uid, email=emails[uid], name=names[uid], password="x")
            for uid in (a_id, b_id, outsider_id)
        ]
        + [
            FosProfile(
                id=uid,
                sso_user_id=str(uid),
                email=emails[uid],
                display_name=names[uid],
                personal_currency="INR",
                max_family_memberships=2,
                setup_completed_at=now,
            )
            for uid in (a_id, b_id, outsider_id)
        ]
    )
    db_session.add(
        Family(
            id=fam_id,
            name="Spend Family",
            currency="INR",
            timezone="Asia/Kolkata",
            membership_code=f"{secrets.randbelow(100000000):08d}",
        )
    )
    await db_session.flush()
    db_session.add_all(
        [
            UserFamilyLink(user_id=a_id, family_id=fam_id, is_family_manager=True),
            UserFamilyLink(user_id=b_id, family_id=fam_id, is_family_manager=False),
            FamilyTotalSavings(family_id=fam_id, origin_amount=1000, total_savings=1000),
        ]
    )
    groceries = FosCategory(
        scope="FAMILY", family_id=fam_id, owner_user_id=a_id, category_type="EXPENSE", name="Groceries"
    )
    fuel = FosCategory(scope="FAMILY", family_id=fam_id, owner_user_id=a_id, category_type="EXPENSE", name="Fuel")
    db_session.add_all([groceries, fuel])
    await db_session.flush()

    def event(*, amount, name, category_id, occurred, owner, scope="FAMILY"):
        row = FosMoneyEvent(
            scope=scope,
            family_id=fam_id if scope == "FAMILY" else None,
            owner_user_id=owner if scope == "PERSONAL" else None,
            kind="EXPENSE",
            name=name,
            amount=Decimal(str(amount)),
            category_id=category_id,
            occurred_at=occurred,
            created_by=owner,
        )
        db_session.add(row)
        return row

    e1 = event(amount=100, name="Veg", category_id=groceries.id, occurred=this_month, owner=a_id)
    e2 = event(amount=50, name="Petrol", category_id=fuel.id, occurred=this_month, owner=a_id)
    e3 = event(amount=200, name="Rice", category_id=groceries.id, occurred=this_month, owner=b_id)
    e4 = event(amount=30, name="Soap", category_id=None, occurred=this_month, owner=a_id)
    e5 = event(amount=999, name="Old rice", category_id=groceries.id, occurred=last_month, owner=a_id)
    personal = event(amount=70, name="Coffee", category_id=None, occurred=this_month, owner=a_id, scope="PERSONAL")
    await db_session.flush()
    db_session.add_all(
        [
            FosMoneyEventParty(event_id=e1.id, party_type="MEMBER", user_id=a_id),
            FosMoneyEventParty(event_id=e2.id, party_type="MEMBER", user_id=a_id),
            FosMoneyEventParty(event_id=e3.id, party_type="MEMBER", user_id=b_id),
            FosMoneyEventParty(event_id=e4.id, party_type="FAMILY"),
            FosMoneyEventParty(event_id=e5.id, party_type="MEMBER", user_id=a_id),
        ]
    )
    await db_session.commit()

    runner = ToolRunner(db_session, a_id, read_only=True, default_scope="FAMILY", default_family_id=fam_id)

    whole = await runner.call("spending_summary", {})
    assert whole["total"] == 380
    by_name = {row["name"]: row["total"] for row in whole["byMember"]}
    assert by_name["Karan"] == 150
    assert by_name["Asha Mehta"] == 200
    assert by_name["Household"] == 30

    mine = await runner.call("spending_summary", {"member": "me"})
    assert mine["total"] == 150
    asha = await runner.call("spending_summary", {"member": "asha"})
    assert asha["total"] == 200
    missing = await runner.call("spending_summary", {"member": "Zed"})
    assert "error" in missing

    groceries_total = await runner.call("spending_summary", {"category": "groceries"})
    assert groceries_total["total"] == 300
    none_total = await runner.call("spending_summary", {"category": "none"})
    assert none_total["total"] == 30
    travel = await runner.call("spending_summary", {"category": "Travel"})
    assert "error" in travel
    assert "Groceries" in travel["error"] and "Fuel" in travel["error"]

    personal_total = await runner.call("spending_summary", {"scope": "PERSONAL"})
    assert personal_total["total"] == 70

    last_from = last_month.date().replace(day=1).isoformat()
    last_to = last_month.date().isoformat()
    last = await runner.call("spending_summary", {"fromDate": last_from, "toDate": last_to})
    assert last["total"] == 999

    outsider = ToolRunner(db_session, outsider_id, read_only=True, default_scope="FAMILY", default_family_id=fam_id)
    with pytest.raises(HTTPException) as denied:
        await outsider.call("spending_summary", {"familyId": str(fam_id)})
    assert denied.value.status_code == 403
    assert personal.id
