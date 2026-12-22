import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.routes.family.model import Family, FamilyTotalSavings, SavingsLedger, UserGlobalPersonalSavings
from app.api.routes.insurance.model import FosInsuranceInstallment
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserBase, UserFamilyLink
from app.core.currency_service import get_rate
from main import app
from tests.sso_fakes import make_token


def _q(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _headers(user_id, email, csrf):
    return {"Authorization": f"Bearer {make_token(str(user_id), email)}", "X-CSRF-Token": csrf}


async def _person(db, *, currency="USD", name="Head"):
    now = datetime.now(timezone.utc)
    user_id = uuid4()
    email = f"{name.lower()}-{user_id.hex[:6]}@example.com"
    db.add_all(
        [
            UserBase(id=user_id, email=email, name=name, password="x"),
            FosProfile(
                id=user_id,
                sso_user_id=str(user_id),
                email=email,
                display_name=name,
                personal_currency=currency,
                max_family_memberships=4,
                setup_completed_at=now,
            ),
        ]
    )
    await db.commit()
    return user_id, email


async def _family(db, head_id, *, currency="USD", balance="7000.00", origin=None):
    fam_id = uuid4()
    amount = Decimal(balance)
    start = Decimal(origin if origin is not None else balance)
    db.add(
        Family(
            id=fam_id,
            name="Currency Family",
            currency=currency,
            timezone="Asia/Kolkata",
            membership_code=f"{secrets.randbelow(100000000):08d}",
        )
    )
    await db.flush()
    db.add_all(
        [
            UserFamilyLink(user_id=head_id, family_id=fam_id, is_family_manager=True),
            FamilyTotalSavings(family_id=fam_id, origin_amount=start, total_savings=amount),
            SavingsLedger(
                pool_type="FAMILY",
                family_id=fam_id,
                user_id=head_id,
                amount=start,
                direction="IN",
                source_type="ORIGIN",
                occurred_at=datetime.now(timezone.utc),
            ),
        ]
    )
    await db.commit()
    return fam_id


async def _rate(db, base="USD", quote="INR"):
    rate = await get_rate(db, base, quote)
    assert rate is not None and rate > 0
    return rate


async def _one(db, sql, **params):
    return (await db.execute(text(sql), params)).first()


@pytest.mark.asyncio
async def test_family_currency_converts_stored_amounts(db_session):
    csrf = "csrf-fx-on"
    head_id, email = await _person(db_session)
    fam_id = await _family(db_session, head_id)
    other_id, _ = await _person(db_session, name="Other")
    other_fam = await _family(db_session, other_id, balance="500.00")
    db_session.add(
        UserGlobalPersonalSavings(user_id=head_id, origin_amount=Decimal("200.00"), total_savings=Decimal("200.00"))
    )
    await db_session.commit()
    rate = await _rate(db_session)
    headers = _headers(head_id, email, csrf)

    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        event = client.post(
            "/api/familyos/money/events",
            json={"scope": "FAMILY", "familyId": str(fam_id), "kind": "EXPENSE", "name": "Rice", "amount": 100},
            headers=headers,
        )
        assert event.status_code == 201, event.text
        event_id = event.json()["id"]
        rule = client.post(
            "/api/familyos/money/rules",
            json={
                "scope": "FAMILY",
                "familyId": str(fam_id),
                "kind": "EXPENSE",
                "name": "Rent",
                "amount": 50,
                "frequency": "MONTHLY",
                "nextRunAt": (datetime.now(timezone.utc) + timedelta(days=20)).isoformat(),
            },
            headers=headers,
        )
        assert rule.status_code == 201, rule.text
        asset = client.post(
            f"/api/familyos/families/{fam_id}/assets",
            json={"assetName": "Car", "value": 1000, "quantity": 2.5},
            headers=headers,
        )
        assert asset.status_code == 201, asset.text
        category = client.post(
            "/api/familyos/categories",
            json={
                "scope": "FAMILY",
                "familyId": str(fam_id),
                "categoryType": "INSURANCE",
                "name": "Health",
            },
            headers=headers,
        )
        assert category.status_code == 201, category.text
        policy = client.post(
            f"/api/familyos/families/{fam_id}/insurance",
            json={
                "insuranceName": "Health",
                "categoryId": category.json()["id"],
                "coverageAmount": 10000,
                "premiumAmount": 120,
                "scheduleMode": "NONE",
            },
            headers=headers,
        )
        assert policy.status_code == 201, policy.text
        db_session.add(
            FosInsuranceInstallment(
                insurance_id=policy.json()["id"],
                is_personal=False,
                due_at=datetime.now(timezone.utc) + timedelta(days=10),
                amount=Decimal("100.00"),
            )
        )
        await db_session.commit()
        settled = client.post(
            "/api/familyos/debts",
            json={
                "scope": "FAMILY",
                "familyId": str(fam_id),
                "ownerType": "FAMILY",
                "name": "Settled",
                "amount": 100,
                "interestRate": 5.5,
            },
            headers=headers,
        )
        assert settled.status_code == 201, settled.text
        settled_id = settled.json()["id"]
        for amount in (33.33, 33.33, 33.34):
            paid = client.post(
                f"/api/familyos/debts/{settled_id}/payments",
                json={"amount": amount, "affectsBalance": False},
                headers=headers,
            )
            assert paid.status_code == 200, paid.text
        opened = client.post(
            "/api/familyos/debts",
            json={
                "scope": "FAMILY",
                "familyId": str(fam_id),
                "ownerType": "FAMILY",
                "name": "Open",
                "amount": 100,
            },
            headers=headers,
        )
        assert opened.status_code == 201, opened.text
        open_id = opened.json()["id"]
        paid = client.post(
            f"/api/familyos/debts/{open_id}/payments",
            json={"amount": 40, "affectsBalance": False},
            headers=headers,
        )
        assert paid.status_code == 200, paid.text

        before_balance = Decimal(str((await _one(db_session, "SELECT total_savings FROM family_total_savings WHERE family_id=:id", id=fam_id))[0]))
        changed = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "INR", "convertAmounts": True},
            headers=headers,
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["currency"] == "INR"
        assert Decimal(str(changed.json()["conversionRate"])) == rate

    await db_session.commit()
    balance = (await _one(db_session, "SELECT total_savings, origin_amount FROM family_total_savings WHERE family_id=:id", id=fam_id))
    assert _q(balance[0]) == _q(before_balance * rate)
    origin = (await _one(db_session, "SELECT amount FROM savings_ledger WHERE family_id=:id AND source_type='ORIGIN'", id=fam_id))[0]
    assert _q(origin) == _q(Decimal("7000") * rate)
    event_amount = (await _one(db_session, "SELECT amount FROM fos_money_events WHERE id=:id", id=event_id))[0]
    ledger_amount = (await _one(db_session, "SELECT amount FROM savings_ledger WHERE source_id=:id", id=event_id))[0]
    assert _q(event_amount) == _q(ledger_amount) == _q(Decimal("100") * rate)
    assert _q((await _one(db_session, "SELECT amount FROM fos_money_rules WHERE family_id=:id", id=fam_id))[0]) == _q(Decimal("50") * rate)
    asset_row = await _one(db_session, "SELECT value, quantity FROM family_assets WHERE family_id=:id", id=fam_id)
    assert _q(asset_row[0]) == _q(Decimal("1000") * rate)
    assert Decimal(str(asset_row[1])) == Decimal("2.5000")
    cover = (await _one(db_session, "SELECT coverage_amount FROM family_insurances WHERE family_id=:id", id=fam_id))[0]
    assert _q(cover) == _q(Decimal("10000") * rate)
    installment = (await _one(
        db_session,
        "SELECT amount FROM fos_insurance_installments WHERE insurance_id=:id ORDER BY due_at LIMIT 1",
        id=policy.json()["id"],
    ))[0]
    assert _q(installment) == _q(Decimal("100") * rate)

    settled_row = await _one(db_session, "SELECT amount, amount_paid, status, interest_rate FROM fos_debts WHERE id=:id", id=settled_id)
    paid_sum = (await _one(db_session, "SELECT COALESCE(SUM(amount),0) FROM fos_debt_payments WHERE debt_id=:id", id=settled_id))[0]
    assert settled_row[2] == "SETTLED"
    assert _q(settled_row[0]) == _q(settled_row[1]) == _q(paid_sum)
    assert Decimal(str(settled_row[3])) == Decimal("5.50")
    open_row = await _one(db_session, "SELECT amount, amount_paid, status FROM fos_debts WHERE id=:id", id=open_id)
    open_paid = (await _one(db_session, "SELECT amount FROM fos_debt_payments WHERE debt_id=:id", id=open_id))[0]
    assert open_row[2] == "OPEN"
    assert _q(open_row[1]) == _q(open_paid) == _q(Decimal("40") * rate)
    history = await _one(
        db_session,
        "SELECT amount_after FROM fos_debt_changes WHERE debt_id=:id AND kind='CREATED'",
        id=open_id,
    )
    assert _q(history[0]) == _q(Decimal("100") * rate)

    conversion = await _one(
        db_session,
        "SELECT rate, amounts_converted, from_currency, to_currency FROM fos_currency_conversions WHERE family_id=:id",
        id=fam_id,
    )
    assert conversion[1] is True
    assert conversion[2] == "USD" and conversion[3] == "INR"
    assert Decimal(str(conversion[0])) == rate.quantize(Decimal("0.000000000001"))
    assert (await _one(db_session, "SELECT currency FROM families WHERE id=:id", id=other_fam))[0] == "USD"
    assert _q((await _one(db_session, "SELECT total_savings FROM family_total_savings WHERE family_id=:id", id=other_fam))[0]) == Decimal("500.00")
    assert _q((await _one(db_session, "SELECT total_savings FROM user_global_personal_savings WHERE user_id=:id", id=head_id))[0]) == Decimal("200.00")
    assert (await _one(db_session, "SELECT personal_currency FROM fos_profiles WHERE id=:id", id=head_id))[0] == "USD"


@pytest.mark.asyncio
async def test_family_currency_label_only_and_repeat(db_session):
    csrf = "csrf-fx-off"
    head_id, email = await _person(db_session)
    fam_id = await _family(db_session, head_id)
    headers = _headers(head_id, email, csrf)
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        changed = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "INR", "convertAmounts": False},
            headers=headers,
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["conversionRate"] is None
        again = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "INR", "convertAmounts": True},
            headers=headers,
        )
        assert again.status_code == 200, again.text
        assert again.json()["conversionRate"] is None
    await db_session.commit()
    assert (await _one(db_session, "SELECT currency FROM families WHERE id=:id", id=fam_id))[0] == "INR"
    assert _q((await _one(db_session, "SELECT total_savings FROM family_total_savings WHERE family_id=:id", id=fam_id))[0]) == Decimal("7000.00")
    rows = (await db_session.execute(
        text("SELECT amounts_converted, rate FROM fos_currency_conversions WHERE family_id=:id"),
        {"id": fam_id},
    )).all()
    assert len(rows) == 1
    assert rows[0][0] is False
    assert rows[0][1] is None


@pytest.mark.asyncio
async def test_drifted_balance_keeps_its_difference(db_session):
    csrf = "csrf-fx-drift"
    head_id, email = await _person(db_session)
    fam_id = await _family(db_session, head_id, balance="8000.00", origin="7000.00")
    rate = await _rate(db_session)
    headers = _headers(head_id, email, csrf)
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        changed = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "INR"},
            headers=headers,
        )
        assert changed.status_code == 200, changed.text
    await db_session.commit()
    balance = (await _one(db_session, "SELECT total_savings FROM family_total_savings WHERE family_id=:id", id=fam_id))[0]
    rows = (await _one(
        db_session,
        "SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount ELSE -amount END),0) FROM savings_ledger WHERE family_id=:id",
        id=fam_id,
    ))[0]
    # The 1000 gap is converted on its own, so the balance is not always round(8000 * rate).
    assert _q(Decimal(str(balance)) - Decimal(str(rows))) == _q(Decimal("1000") * rate)
    assert _q(rows) == _q(Decimal("7000") * rate)


@pytest.mark.asyncio
async def test_personal_currency_converts_only_personal_rows(db_session):
    csrf = "csrf-fx-me"
    head_id, email = await _person(db_session)
    fam_id = await _family(db_session, head_id)
    db_session.add(
        UserGlobalPersonalSavings(user_id=head_id, origin_amount=Decimal("300.00"), total_savings=Decimal("300.00"))
    )
    db_session.add(
        SavingsLedger(
            pool_type="PERSONAL",
            user_id=head_id,
            amount=Decimal("300.00"),
            direction="IN",
            source_type="ORIGIN",
            occurred_at=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()
    rate = await _rate(db_session)
    headers = _headers(head_id, email, csrf)
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        changed = client.patch(
            "/api/familyos/me",
            json={"currencyCode": "INR", "convertAmounts": True},
            headers=headers,
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["personalCurrency"] == "INR"
        assert Decimal(str(changed.json()["conversionRate"])) == rate
    await db_session.commit()
    assert _q((await _one(db_session, "SELECT total_savings FROM user_global_personal_savings WHERE user_id=:id", id=head_id))[0]) == _q(Decimal("300") * rate)
    assert _q((await _one(db_session, "SELECT total_savings FROM family_total_savings WHERE family_id=:id", id=fam_id))[0]) == Decimal("7000.00")
    assert (await _one(db_session, "SELECT currency FROM families WHERE id=:id", id=fam_id))[0] == "USD"


@pytest.mark.asyncio
async def test_currency_change_rejects_bad_input_and_overflow(db_session):
    csrf = "csrf-fx-bad"
    head_id, email = await _person(db_session)
    member_id, member_email = await _person(db_session, name="Member")
    fam_id = await _family(db_session, head_id)
    db_session.add(UserFamilyLink(user_id=member_id, family_id=fam_id, is_family_manager=False))
    await db_session.commit()
    headers = _headers(head_id, email, csrf)
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        unknown = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "ZZZ"},
            headers=headers,
        )
        assert unknown.status_code == 422, unknown.text
        asset = client.post(
            f"/api/familyos/families/{fam_id}/assets",
            json={"assetName": "Huge", "value": "9999999999.00"},
            headers=headers,
        )
        assert asset.status_code == 201, asset.text
        overflow = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "INR", "convertAmounts": True},
            headers=headers,
        )
        assert overflow.status_code == 422, overflow.text
        denied = client.put(
            f"/api/familyos/families/{fam_id}",
            json={"currency": "INR"},
            headers=_headers(member_id, member_email, csrf),
        )
        assert denied.status_code == 403, denied.text
    await db_session.commit()
    assert (await _one(db_session, "SELECT currency FROM families WHERE id=:id", id=fam_id))[0] == "USD"
    assert _q((await _one(db_session, "SELECT total_savings FROM family_total_savings WHERE family_id=:id", id=fam_id))[0]) == Decimal("7000.00")
    assert _q((await _one(db_session, "SELECT value FROM family_assets WHERE family_id=:id", id=fam_id))[0]) == Decimal("9999999999.00")
    assert (await _one(db_session, "SELECT count(*) FROM fos_currency_conversions WHERE family_id=:id", id=fam_id))[0] == 0


@pytest.mark.asyncio
async def test_family_opening_balance_stays_in_family_currency(db_session):
    csrf = "csrf-fx-create"
    head_id, email = await _person(db_session, currency="INR")
    headers = _headers(head_id, email, csrf)
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        created = client.post(
            "/api/familyos/families",
            json={"name": "Dollar House", "currency": "USD", "timezone": "Asia/Kolkata", "originAmount": 100},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        fam_id = created.json()["id"]
        savings = client.get(f"/api/familyos/families/{fam_id}/total-savings", headers=headers)
        assert savings.status_code == 200, savings.text
        assert Decimal(str(savings.json()["totalSavings"])) == Decimal("100")


@pytest.mark.asyncio
async def test_shared_personal_asset_keeps_owner_currency(db_session):
    csrf = "csrf-fx-share"
    head_id, head_email = await _person(db_session, currency="USD")
    member_id, member_email = await _person(db_session, currency="INR", name="Member")
    fam_id = await _family(db_session, head_id)
    db_session.add(UserFamilyLink(user_id=member_id, family_id=fam_id, is_family_manager=False))
    await db_session.commit()
    rate = await _rate(db_session, "INR", "USD")
    with TestClient(app) as client:
        client.cookies.set("csrf_token", csrf)
        created = client.post(
            f"/api/familyos/personal/assets?family_id={fam_id}",
            json={"assetName": "Gold", "value": 10000, "accessLevel": "FAMILY", "isPersonal": True},
            headers=_headers(member_id, member_email, csrf),
        )
        assert created.status_code == 201, created.text
        assert created.json()["currency"] == "INR"
        listed = client.get(
            f"/api/familyos/families/{fam_id}/assets",
            headers=_headers(head_id, head_email, csrf),
        )
        assert listed.status_code == 200, listed.text
        row = next(item for item in listed.json()["items"] if item["assetName"] == "Gold")
        assert row["currency"] == "INR"
        assert row["isPersonal"] is True
        assert _q(listed.json()["totalValue"]) == _q(Decimal("10000") * rate)
