import secrets
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.routes.family.model import Family, FamilyTotalSavings
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserBase, UserFamilyLink
from main import app
from tests.sso_fakes import make_token


@pytest.mark.asyncio
async def test_edit_debt_and_payments(db_session):
    now = datetime.now(timezone.utc)
    csrf = "csrf-debt-edit"
    u_id = uuid4()
    email = f"edit-{u_id.hex[:6]}@example.com"
    db_session.add_all(
        [
            UserBase(id=u_id, email=email, name="Edit User", password="x"),
            FosProfile(
                id=u_id,
                sso_user_id=str(u_id),
                email=email,
                display_name="Edit User",
                personal_currency="USD",
                max_family_memberships=2,
                setup_completed_at=now,
            ),
        ]
    )
    fam_id = uuid4()
    db_session.add(
        Family(
            id=fam_id,
            name="Edit Family",
            currency="USD",
            timezone="Asia/Kolkata",
            membership_code=f"{secrets.randbelow(100000000):08d}",
        )
    )
    await db_session.flush()
    db_session.add_all(
        [
            UserFamilyLink(user_id=u_id, family_id=fam_id, is_family_manager=True),
            FamilyTotalSavings(family_id=fam_id, origin_amount=1000, total_savings=1000),
        ]
    )
    await db_session.commit()

    headers = {"Authorization": f"Bearer {make_token(str(u_id), email)}", "X-CSRF-Token": csrf}
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        created = client.post(
            "/api/familyos/debts",
            json={
                "scope": "FAMILY",
                "familyId": str(fam_id),
                "ownerType": "FAMILY",
                "name": "Bike loan",
                "amount": 500,
                "counterparty": "Shop",
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text
        debt_id = created.json()["id"]

        paid = client.post(
            f"/api/familyos/debts/{debt_id}/payments",
            json={"amount": 100, "affectsBalance": True},
            headers=headers,
        )
        assert paid.status_code == 200, paid.text
        assert paid.json()["amountPaid"] == 100
        savings = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers)
        assert savings.json()["totalSavings"] == 900

        detail = client.get(f"/api/familyos/debts/{debt_id}", headers=headers)
        assert detail.status_code == 200, detail.text
        payment_id = detail.json()["payments"][0]["id"]
        event_id = None

        edited = client.patch(
            f"/api/familyos/debts/{debt_id}/payments/{payment_id}",
            json={"amount": 150},
            headers=headers,
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["amountPaid"] == 150
        savings = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers)
        assert savings.json()["totalSavings"] == 850

        detail = client.get(f"/api/familyos/debts/{debt_id}", headers=headers)
        body = detail.json()
        assert body["payments"][0]["remainingAfter"] == 350
        assert any(change["kind"] == "PAYMENT_EDITED" for change in body["changes"])

        too_much = client.patch(
            f"/api/familyos/debts/{debt_id}/payments/{payment_id}",
            json={"amount": 600},
            headers=headers,
        )
        assert too_much.status_code == 422

        too_small = client.patch(f"/api/familyos/debts/{debt_id}", json={"amount": 120}, headers=headers)
        assert too_small.status_code == 422
        raised = client.patch(f"/api/familyos/debts/{debt_id}", json={"amount": 800}, headers=headers)
        assert raised.status_code == 200, raised.text
        detail = client.get(f"/api/familyos/debts/{debt_id}", headers=headers)
        assert any(change["kind"] == "AMOUNT_CHANGED" for change in detail.json()["changes"])

        from sqlalchemy import text

        event_id = (
            await db_session.execute(
                text("SELECT money_event_id FROM fos_debt_payments WHERE id = :id"),
                {"id": payment_id},
            )
        ).scalar_one()
        blocked = client.patch(
            f"/api/familyos/money/events/{event_id}",
            json={"amount": 10},
            headers=headers,
        )
        assert blocked.status_code == 400
        assert "debt payment" in blocked.json()["detail"].lower()

        deleted = client.delete(f"/api/familyos/debts/{debt_id}/payments/{payment_id}", headers=headers)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["amountPaid"] == 0
        savings = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers)
        assert savings.json()["totalSavings"] == 1000
        detail = client.get(f"/api/familyos/debts/{debt_id}", headers=headers)
        assert any(change["kind"] == "PAYMENT_DELETED" for change in detail.json()["changes"])

        quiet = client.post(
            f"/api/familyos/debts/{debt_id}/payments",
            json={"amount": 40, "affectsBalance": False},
            headers=headers,
        )
        assert quiet.status_code == 200, quiet.text
        quiet_id = client.get(f"/api/familyos/debts/{debt_id}", headers=headers).json()["payments"][0]["id"]
        before = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers).json()["totalSavings"]
        edited_quiet = client.patch(
            f"/api/familyos/debts/{debt_id}/payments/{quiet_id}",
            json={"amount": 55},
            headers=headers,
        )
        assert edited_quiet.status_code == 200, edited_quiet.text
        after = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers).json()["totalSavings"]
        assert after == before
