"""Folder names are unique inside one vault only. People here have no legacy users row."""
import secrets
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.routes.family.model import Family
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserFamilyLink
from main import app
from tests.sso_fakes import make_token

URL = "/api/familyos/vault/folders"
CSRF = "csrf-folder-names"


def _profile(name):
    uid = uuid4()
    return FosProfile(
        id=uid,
        sso_user_id=str(uid),
        email=f"{name.lower()}-{uid.hex[:6]}@example.com",
        display_name=name,
        personal_currency="USD",
        max_family_memberships=2,
        setup_completed_at=datetime.now(timezone.utc),
    )


def _family(fid, name):
    return Family(
        id=fid,
        name=name,
        currency="USD",
        timezone="Asia/Kolkata",
        membership_code=f"{secrets.randbelow(100000000):08d}",
    )


def _headers(profile):
    return {"Authorization": f"Bearer {make_token(str(profile.id), profile.email)}", "X-CSRF-Token": CSRF}


@pytest.mark.asyncio
async def test_folder_names_are_unique_per_vault_only(db_session):
    ann, ben = _profile("Ann"), _profile("Ben")
    fam_1, fam_2 = uuid4(), uuid4()
    db_session.add_all([ann, ben, _family(fam_1, "First"), _family(fam_2, "Second")])
    await db_session.flush()
    db_session.add_all(
        [
            UserFamilyLink(user_id=ann.id, family_id=fam_1, is_family_manager=True),
            UserFamilyLink(user_id=ann.id, family_id=fam_2, is_family_manager=True),
            UserFamilyLink(user_id=ben.id, family_id=fam_1, is_family_manager=False),
        ]
    )
    await db_session.commit()
    ann_h, ben_h = _headers(ann), _headers(ben)

    def in_family(fid, name, **extra):
        return {"scope": "FAMILY", "familyId": str(fid), "name": name, **extra}

    with TestClient(app) as client:
        client.cookies.set("csrf_token", CSRF)

        def create(body, headers):
            return client.post(URL, json=body, headers=headers)

        # The same name works in every separate vault.
        first = create(in_family(fam_1, "test"), ann_h)
        assert first.status_code == 201, first.text
        assert create(in_family(fam_2, "test"), ann_h).status_code == 201
        assert create({"scope": "PERSONAL", "name": "test"}, ann_h).status_code == 201
        assert create({"scope": "PERSONAL", "name": "test"}, ben_h).status_code == 201

        # The same name twice in one vault does not, whoever adds it.
        dup = create(in_family(fam_1, " TEST "), ben_h)
        assert dup.status_code == 409
        assert dup.json()["detail"] == 'This family already has a folder named "TEST".'
        dup = create({"scope": "PERSONAL", "name": "Test"}, ann_h)
        assert dup.status_code == 409
        assert dup.json()["detail"] == 'Your personal vault already has a folder named "Test".'

        # A folder can be for a member who has no legacy users row.
        for_ben = create(in_family(fam_1, "Bank", forPartyType="MEMBER", forUserId=str(ben.id)), ann_h)
        assert for_ben.status_code == 201, for_ben.text

        # Renaming follows the same rule.
        bank = f"{URL}/{for_ben.json()['id']}"
        assert client.patch(bank, json={"name": "test"}, headers=ann_h).status_code == 409
        assert client.patch(bank, json={"name": "BANK"}, headers=ann_h).status_code == 200

        # A deleted folder frees its name.
        assert client.delete(f"{URL}/{first.json()['id']}", headers=ann_h).status_code == 204
        assert create(in_family(fam_1, "test"), ann_h).status_code == 201
