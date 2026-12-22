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
async def test_payment_summary_overview_and_access_token(db_session):
    now = datetime.now(timezone.utc)
    csrf = "csrf-debts-v2"
    u_id = uuid4()
    email = f"debts-{u_id.hex[:6]}@example.com"
    db_session.add_all(
        [
            UserBase(id=u_id, email=email, name="Debt User", password="x"),
            FosProfile(
                id=u_id,
                sso_user_id=str(u_id),
                email=email,
                display_name="Debt User",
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
            name="Debt Family",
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
        assert paid.json()["remainingAmount"] == 400

        savings = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers)
        assert savings.status_code == 200
        assert savings.json()["totalSavings"] == 900

        summary = client.get(
            "/api/familyos/debts/summary",
            params={"scope": "FAMILY", "family_id": str(fam_id)},
            headers=headers,
        )
        assert summary.status_code == 200, summary.text
        assert summary.json()["borrowed"]["remaining"] == 400
        assert summary.json()["borrowed"]["openCount"] == 1

        overview = client.get(
            "/api/familyos/analytics/overview",
            params={"scope": "FAMILY", "family_id": str(fam_id), "months": 6},
            headers=headers,
        )
        assert overview.status_code == 200, overview.text
        body = overview.json()
        assert len(body["monthly"]) == 6
        assert body["thisMonth"]["expense"] == 100
        assert body["balance"] == 900

        token = client.post(
            "/api/familyos/access-tokens",
            json={"name": "agent", "readOnly": True},
            headers=headers,
        )
        assert token.status_code == 201, token.text
        secret = token.json()["token"]
        assert secret.startswith("fos_pat_")

        pat_headers = {"Authorization": f"Bearer {secret}"}
        again = client.get(
            "/api/familyos/analytics/overview",
            params={"scope": "FAMILY", "family_id": str(fam_id)},
            headers=pat_headers,
        )
        assert again.status_code == 200, again.text
        listed = client.post(
            "/api/familyos/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_debts", "arguments": {"scope": "FAMILY", "familyId": str(fam_id)}}},
            headers=pat_headers,
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["result"]["isError"] is False, listed.json()
        denied = client.post(
            "/api/familyos/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "create_debt", "arguments": {"scope": "FAMILY", "familyId": str(fam_id), "name": "Nope", "amount": 10}}},
            headers=pat_headers,
        )
        assert denied.status_code == 200, denied.text
        assert denied.json()["result"]["isError"] is True

        blocked = client.post(
            "/api/familyos/debts",
            json={"scope": "FAMILY", "familyId": str(fam_id), "name": "Nope", "amount": 10},
            headers=pat_headers,
        )
        assert blocked.status_code == 403
        revoked = client.delete(f"/api/familyos/access-tokens/{token.json()['id']}", headers=headers)
        assert revoked.status_code == 204
        dead = client.get("/api/familyos/debts", params={"scope": "FAMILY", "family_id": str(fam_id)}, headers=pat_headers)
        assert dead.status_code == 401
