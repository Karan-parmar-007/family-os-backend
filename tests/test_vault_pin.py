import re
import secrets
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.routes.family.model import Family
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserBase, UserFamilyLink
from app.api.routes.vault.model import FosVaultPinReset
from main import app
from tests.sso_fakes import make_token


def _person(uid, name):
    email = f"{name.lower()}-{uid.hex[:6]}@example.com"
    now = datetime.now(timezone.utc)
    return (
        email,
        UserBase(id=uid, email=email, name=name, password="x"),
        FosProfile(
            id=uid,
            sso_user_id=str(uid),
            email=email,
            display_name=name,
            personal_currency="USD",
            max_family_memberships=2,
            setup_completed_at=now,
        ),
    )


@pytest.mark.asyncio
async def test_vault_pin_change_and_reset(db_session, monkeypatch):
    sent = {}

    def fake_send(message):
        sent["body"] = message.get_payload()[0].get_payload(decode=True).decode()

    monkeypatch.setattr("app.utils.email_service.email_service._send", fake_send)

    head_id, member_id = uuid4(), uuid4()
    head_email, head_user, head_profile = _person(head_id, "Head")
    member_email, member_user, member_profile = _person(member_id, "Member")
    fam_id = uuid4()
    db_session.add_all([head_user, head_profile, member_user, member_profile])
    db_session.add(
        Family(
            id=fam_id,
            name="Pin Family",
            currency="USD",
            timezone="Asia/Kolkata",
            membership_code=f"{secrets.randbelow(100000000):08d}",
        )
    )
    await db_session.flush()
    db_session.add_all(
        [
            UserFamilyLink(user_id=head_id, family_id=fam_id, is_family_manager=True),
            UserFamilyLink(user_id=member_id, family_id=fam_id, is_family_manager=False),
        ]
    )
    await db_session.commit()

    csrf = "csrf-vault-pin"
    head = {"Authorization": f"Bearer {make_token(str(head_id), head_email)}", "X-CSRF-Token": csrf}
    member = {"Authorization": f"Bearer {make_token(str(member_id), member_email)}", "X-CSRF-Token": csrf}
    scope = {"scope": "FAMILY", "familyId": str(fam_id)}

    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        setup = client.post("/api/familyos/vault/setup-pin", json={**scope, "pin": "1111"}, headers=head)
        assert setup.status_code == 200, setup.text
        again = client.post("/api/familyos/vault/setup-pin", json={**scope, "pin": "2222"}, headers=head)
        assert again.status_code == 409

        wrong = client.post(
            "/api/familyos/vault/change-pin",
            json={**scope, "currentPin": "0000", "newPin": "3333"},
            headers=head,
        )
        assert wrong.status_code == 401
        changed = client.post(
            "/api/familyos/vault/change-pin",
            json={**scope, "currentPin": "1111", "newPin": "3333"},
            headers=head,
        )
        assert changed.status_code == 200, changed.text
        unlocked = client.post("/api/familyos/vault/unlock", json={**scope, "pin": "3333"}, headers=head)
        assert unlocked.status_code == 200, unlocked.text
        head_token = unlocked.json()["token"]

        assert client.post("/api/familyos/vault/change-pin", json={**scope, "currentPin": "3333", "newPin": "4444"}, headers=member).status_code == 403
        assert client.post("/api/familyos/vault/pin-reset/request", json=scope, headers=member).status_code == 403
        member_unlock = client.post("/api/familyos/vault/unlock", json={**scope, "pin": "3333"}, headers=member)
        assert member_unlock.status_code == 200, member_unlock.text

        listed = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id)},
            headers={**member, "X-Vault-Token": head_token},
        )
        assert listed.status_code == 200
        assert listed.json()["isUnlocked"] is False

        asked = client.post("/api/familyos/vault/pin-reset/request", json=scope, headers=head)
        assert asked.status_code == 200, asked.text
        assert asked.json()["emailHint"]
        code = re.search(r"\b(\d{8})\b", sent["body"]).group(1)

        bad = client.post(
            "/api/familyos/vault/pin-reset/confirm",
            json={**scope, "code": "00000000", "newPin": "5555"},
            headers=head,
        )
        assert bad.status_code == 400
        row = (await db_session.execute(select(FosVaultPinReset).where(FosVaultPinReset.user_id == head_id))).scalars().first()
        await db_session.refresh(row)
        assert row.attempts == 1

        for _ in range(4):
            client.post(
                "/api/familyos/vault/pin-reset/confirm",
                json={**scope, "code": "00000000", "newPin": "5555"},
                headers=head,
            )
        burned = client.post(
            "/api/familyos/vault/pin-reset/confirm",
            json={**scope, "code": code, "newPin": "5555"},
            headers=head,
        )
        assert burned.status_code == 429

        asked = client.post("/api/familyos/vault/pin-reset/request", json=scope, headers=head)
        assert asked.status_code == 200, asked.text
        code = re.search(r"\b(\d{8})\b", sent["body"]).group(1)
        reset = client.post(
            "/api/familyos/vault/pin-reset/confirm",
            json={**scope, "code": code, "newPin": "5555"},
            headers=head,
        )
        assert reset.status_code == 200, reset.text
        assert client.post("/api/familyos/vault/unlock", json={**scope, "pin": "5555"}, headers=head).status_code == 200
        assert client.post("/api/familyos/vault/unlock", json={**scope, "pin": "3333"}, headers=head).status_code == 401

        third = client.post("/api/familyos/vault/pin-reset/request", json=scope, headers=head)
        assert third.status_code == 200, third.text
        fourth = client.post("/api/familyos/vault/pin-reset/request", json=scope, headers=head)
        assert fourth.status_code == 429

        personal = {"scope": "PERSONAL"}
        assert client.post("/api/familyos/vault/setup-pin", json={**personal, "pin": "1212"}, headers=head).status_code == 200
        assert (
            client.post(
                "/api/familyos/vault/change-pin",
                json={**personal, "currentPin": "1212", "newPin": "3434"},
                headers=head,
            ).status_code
            == 200
        )
        asked = client.post("/api/familyos/vault/pin-reset/request", json=personal, headers=head)
        assert asked.status_code == 200, asked.text
        code = re.search(r"\b(\d{8})\b", sent["body"]).group(1)
        assert (
            client.post(
                "/api/familyos/vault/pin-reset/confirm",
                json={**personal, "code": code, "newPin": "5656"},
                headers=head,
            ).status_code
            == 200
        )
        assert client.post("/api/familyos/vault/unlock", json={**personal, "pin": "5656"}, headers=head).status_code == 200
