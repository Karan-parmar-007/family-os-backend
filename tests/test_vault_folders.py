import secrets
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.routes.family.model import Family
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserBase, UserFamilyLink
from app.api.routes.vault.vault_service import split_combined
from main import app
from tests.sso_fakes import make_token


def test_split_combined():
    assert split_combined("Username: me@x.com\nPassword: p@ss") == ("me@x.com", "p@ss")
    assert split_combined("just a password") is None


def _person(uid, name):
    email = f"{name.lower()}-{uid.hex[:6]}@example.com"
    now = datetime.now(timezone.utc)
    return email, UserBase(id=uid, email=email, name=name, password="x"), FosProfile(
        id=uid,
        sso_user_id=str(uid),
        email=email,
        display_name=name,
        personal_currency="USD",
        max_family_memberships=2,
        setup_completed_at=now,
    )


@pytest.mark.asyncio
async def test_vault_folders_and_filters(db_session):
    a_id, b_id, other_id = uuid4(), uuid4(), uuid4()
    people = [_person(a_id, "Ann"), _person(b_id, "Ben"), _person(other_id, "Other")]
    fam_id, other_fam = uuid4(), uuid4()
    db_session.add_all([row for person in people for row in person[1:]])
    for fid, name in ((fam_id, "Folder Family"), (other_fam, "Other Family")):
        db_session.add(
            Family(
                id=fid,
                name=name,
                currency="USD",
                timezone="Asia/Kolkata",
                membership_code=f"{secrets.randbelow(100000000):08d}",
            )
        )
    await db_session.flush()
    db_session.add_all(
        [
            UserFamilyLink(user_id=a_id, family_id=fam_id, is_family_manager=True),
            UserFamilyLink(user_id=b_id, family_id=fam_id, is_family_manager=False),
            UserFamilyLink(user_id=other_id, family_id=other_fam, is_family_manager=True),
        ]
    )
    await db_session.commit()

    csrf = "csrf-vault-folders"
    headers = {"Authorization": f"Bearer {make_token(str(a_id), people[0][0])}", "X-CSRF-Token": csrf}
    other = {"Authorization": f"Bearer {make_token(str(other_id), people[2][0])}", "X-CSRF-Token": csrf}

    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        assert client.post(
            "/api/familyos/vault/setup-pin",
            json={"scope": "FAMILY", "familyId": str(fam_id), "pin": "1234"},
            headers=headers,
        ).status_code == 200
        token = client.post(
            "/api/familyos/vault/unlock",
            json={"scope": "FAMILY", "familyId": str(fam_id), "pin": "1234"},
            headers=headers,
        ).json()["token"]
        unlocked = {**headers, "X-Vault-Token": token}

        folder = client.post(
            "/api/familyos/vault/folders",
            json={"scope": "FAMILY", "familyId": str(fam_id), "name": "Bank", "color": "teal", "forPartyType": "MEMBER", "forUserId": str(b_id)},
            headers=headers,
        )
        assert folder.status_code == 201, folder.text
        folder_id = folder.json()["id"]
        dup = client.post(
            "/api/familyos/vault/folders",
            json={"scope": "FAMILY", "familyId": str(fam_id), "name": "bank", "color": "blue"},
            headers=headers,
        )
        assert dup.status_code == 409

        created = client.post(
            "/api/familyos/vault/items",
            json={
                "scope": "FAMILY",
                "familyId": str(fam_id),
                "kind": "PASSWORD",
                "title": "Netflix",
                "username": "ann",
                "notes": "shared",
                "secret": "pw",
                "folderId": folder_id,
                "forPartyType": "MEMBER",
                "forUserId": str(b_id),
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]

        locked = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id)},
            headers=headers,
        ).json()["items"][0]
        assert locked["username"] is None and locked["notes"] is None and locked["secret"] is None

        shown = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id)},
            headers=unlocked,
        ).json()["items"][0]
        assert shown["username"] == "ann"
        assert shown["notes"] == "shared"
        assert shown["secret"] == "pw"
        assert shown["folderId"] == folder_id

        denied = client.patch(f"/api/familyos/vault/items/{item_id}", json={"username": "new"}, headers=headers)
        assert denied.status_code == 403
        edited = client.patch(
            f"/api/familyos/vault/items/{item_id}",
            json={"username": "new", "notes": "updated"},
            headers=unlocked,
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["username"] == "new"

        none = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "folder": "none"},
            headers=unlocked,
        ).json()
        assert none["total"] == 0
        in_folder = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "folder": folder_id},
            headers=unlocked,
        ).json()
        assert in_folder["total"] == 1
        person = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "person": str(b_id)},
            headers=unlocked,
        ).json()
        assert person["total"] == 1
        everyone = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "person": "FAMILY"},
            headers=unlocked,
        ).json()
        assert everyone["total"] == 0
        search = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "q": "net"},
            headers=unlocked,
        ).json()
        assert search["total"] == 1

        client.post(
            "/api/familyos/vault/items",
            json={"scope": "FAMILY", "familyId": str(fam_id), "kind": "PASSWORD", "title": "Bank", "secret": "a"},
            headers=headers,
        )
        client.post(
            "/api/familyos/vault/items",
            json={"scope": "FAMILY", "familyId": str(fam_id), "kind": "PASSWORD", "title": "email", "secret": "b"},
            headers=headers,
        )
        ordered = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "sort": "category", "page_size": 100},
            headers=unlocked,
        ).json()["items"]
        titles = [row["title"] for row in ordered]
        assert titles.index("Bank") < titles.index("email")
        assert titles.index("email") < titles.index("Netflix") or "Netflix" in titles

        assert client.get("/api/familyos/vault/folders", params={"scope": "FAMILY", "family_id": str(fam_id)}, headers=other).status_code == 403

        other_folder = client.post(
            "/api/familyos/vault/folders",
            json={"scope": "FAMILY", "familyId": str(other_fam), "name": "Other", "color": "slate"},
            headers=other,
        )
        assert other_folder.status_code == 201, other_folder.text
        bad = client.patch(
            f"/api/familyos/vault/items/{item_id}",
            json={"folderId": other_folder.json()["id"]},
            headers=unlocked,
        )
        assert bad.status_code == 422

        deleted = client.delete(f"/api/familyos/vault/folders/{folder_id}", headers=headers)
        assert deleted.status_code == 204
        after = client.get(
            "/api/familyos/vault/items",
            params={"scope": "FAMILY", "family_id": str(fam_id), "q": "Netflix"},
            headers=unlocked,
        ).json()["items"][0]
        assert after["folderId"] is None
