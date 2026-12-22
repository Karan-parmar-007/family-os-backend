"""Read-only totals for the dashboard. No table of its own."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.category.category_model import FosCategory
from app.api.routes.debt.simple_debt_models import FosDebt
from app.api.routes.family.model import Family, SavingsLedger
from app.api.routes.money.model import FosMoneyEvent, FosMoneyEventParty, FosMoneyRule
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserFamilyLink
from app.core.constants import LEDGER_IN, POOL_FAMILY, POOL_PERSONAL
from app.core.savings_ledger_service import SavingsLedgerService
from app.scheduler.money_rule_cron import pool_for


def _month_shift(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _money(value) -> float:
    return float(Decimal(str(value or 0)).quantize(Decimal("0.01")))


class AnalyticsService:
    def __init__(self, pg_session: AsyncSession):
        self.pg_session = pg_session

    async def _scope(self, user_id: UUID, scope: str, family_id: UUID | None) -> tuple[str, str, str | None]:
        scope = (scope or "FAMILY").upper()
        if scope == "FAMILY":
            if family_id is None:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            # Membership and the family's settings in one round trip.
            row = (
                await self.pg_session.execute(
                    select(Family.id, Family.timezone, Family.currency)
                    .select_from(UserFamilyLink)
                    .outerjoin(Family, Family.id == UserFamilyLink.family_id)
                    .where(UserFamilyLink.user_id == user_id, UserFamilyLink.family_id == family_id)
                )
            ).first()
            if row is None:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this family")
            found_family_id, family_tz, family_currency = row
            tz = family_tz if found_family_id is not None and family_tz else "Asia/Kolkata"
            currency = family_currency if found_family_id is not None else None
            return scope, tz, currency
        profile = await self.pg_session.get(FosProfile, user_id)
        tz = profile.timezone if profile and profile.timezone else "Asia/Kolkata"
        currency = profile.personal_currency if profile else None
        return "PERSONAL", tz, currency

    def _filters(self, scope: str, family_id: UUID | None, user_id: UUID) -> list:
        filters = [FosMoneyEvent.scope == scope]
        if scope == "FAMILY":
            filters.append(FosMoneyEvent.family_id == family_id)
        else:
            filters.append(FosMoneyEvent.owner_user_id == user_id)
        return filters

    async def _sums(self, filters: list, start: datetime, end: datetime) -> dict[str, float]:
        rows = (
            await self.pg_session.execute(
                select(FosMoneyEvent.kind, func.coalesce(func.sum(FosMoneyEvent.amount), 0))
                .where(*filters, FosMoneyEvent.occurred_at >= start, FosMoneyEvent.occurred_at < end)
                .group_by(FosMoneyEvent.kind)
            )
        ).all()
        out = {"INCOME": 0.0, "EXPENSE": 0.0}
        for kind, total in rows:
            if kind in out:
                out[kind] = _money(total)
        return out

    async def overview(self, user_id: UUID, scope: str, family_id: UUID | None, months: int) -> dict:
        months = min(24, max(1, months))
        scope, tz_name, currency = await self._scope(user_id, scope, family_id)
        tz = ZoneInfo(tz_name)
        now = datetime.now(tz)
        filters = self._filters(scope, family_id, user_id)
        this_start = datetime(now.year, now.month, 1, tzinfo=tz)
        next_y, next_m = _month_shift(now.year, now.month, 1)
        this_end = datetime(next_y, next_m, 1, tzinfo=tz)
        prev_y, prev_m = _month_shift(now.year, now.month, -1)
        last_start = datetime(prev_y, prev_m, 1, tzinfo=tz)
        # One grouped query gives both category lists; this month's income and
        # expense are the per-kind sums of the same rows, so they come from it too.
        category_rows = (
            await self.pg_session.execute(
                select(
                    FosMoneyEvent.kind,
                    FosMoneyEvent.category_id,
                    FosCategory.name,
                    func.coalesce(func.sum(FosMoneyEvent.amount), 0),
                )
                .outerjoin(FosCategory, FosCategory.id == FosMoneyEvent.category_id)
                .where(
                    *filters,
                    FosMoneyEvent.kind.in_(("INCOME", "EXPENSE")),
                    FosMoneyEvent.occurred_at >= this_start,
                    FosMoneyEvent.occurred_at < this_end,
                )
                .group_by(FosMoneyEvent.kind, FosMoneyEvent.category_id, FosCategory.name)
                .order_by(func.sum(FosMoneyEvent.amount).desc())
            )
        ).all()
        by_category: dict[str, list[dict]] = {"INCOME": [], "EXPENSE": []}
        this_totals = {"INCOME": Decimal("0"), "EXPENSE": Decimal("0")}
        for kind, cat_id, name, total in category_rows:
            by_category[kind].append(
                {"category_id": cat_id, "name": name or "Uncategorised", "total": _money(total)}
            )
            this_totals[kind] += Decimal(str(total or 0))
        this = {kind: _money(total) for kind, total in this_totals.items()}
        last = await self._sums(filters, last_start, this_start)

        first_y, first_m = _month_shift(now.year, now.month, -(months - 1))
        range_start = datetime(first_y, first_m, 1, tzinfo=tz)
        local = func.timezone(tz_name, FosMoneyEvent.occurred_at)
        month_key = func.to_char(func.date_trunc("month", local), "YYYY-MM")
        grouped = (
            await self.pg_session.execute(
                select(month_key, FosMoneyEvent.kind, func.coalesce(func.sum(FosMoneyEvent.amount), 0))
                .where(*filters, FosMoneyEvent.occurred_at >= range_start, FosMoneyEvent.occurred_at < this_end)
                .group_by(month_key, FosMoneyEvent.kind)
            )
        ).all()
        by_month: dict[str, dict[str, float]] = {}
        for key, kind, total in grouped:
            by_month.setdefault(key, {"INCOME": 0.0, "EXPENSE": 0.0})
            if kind in ("INCOME", "EXPENSE"):
                by_month[key][kind] = _money(total)
        monthly = []
        year, month = first_y, first_m
        for _ in range(months):
            key = f"{year:04d}-{month:02d}"
            income = by_month.get(key, {}).get("INCOME", 0.0)
            expense = by_month.get(key, {}).get("EXPENSE", 0.0)
            monthly.append({"month": key, "income": income, "expense": expense, "net": round(income - expense, 2)})
            year, month = _month_shift(year, month, 1)

        pool = pool_for(scope, family_id, user_id if scope == "PERSONAL" else None)
        balance = _money(await SavingsLedgerService(self.pg_session).read_balance(pool))
        trend = await self._balance_trend(scope, family_id, user_id, tz, balance)

        by_member: list[dict] = []
        if scope == "FAMILY":
            member_rows = (
                await self.pg_session.execute(
                    select(
                        FosMoneyEventParty.user_id,
                        FosProfile.display_name,
                        FosMoneyEvent.kind,
                        func.coalesce(func.sum(FosMoneyEvent.amount), 0),
                    )
                    .join(FosMoneyEvent, FosMoneyEvent.id == FosMoneyEventParty.event_id)
                    .outerjoin(FosProfile, FosProfile.id == FosMoneyEventParty.user_id)
                    .where(
                        *filters,
                        FosMoneyEventParty.user_id.is_not(None),
                        FosMoneyEvent.occurred_at >= this_start,
                        FosMoneyEvent.occurred_at < this_end,
                    )
                    .group_by(FosMoneyEventParty.user_id, FosProfile.display_name, FosMoneyEvent.kind)
                )
            ).all()
            people: dict[UUID, dict] = {}
            for uid, name, kind, total in member_rows:
                row = people.setdefault(uid, {"user_id": uid, "name": name or "Member", "income": 0.0, "expense": 0.0})
                if kind == "INCOME":
                    row["income"] = _money(total)
                elif kind == "EXPENSE":
                    row["expense"] = _money(total)
            by_member = list(people.values())

        debt_filters = [FosDebt.scope == scope, FosDebt.status == "OPEN"]
        if scope == "FAMILY":
            debt_filters.append(FosDebt.family_id == family_id)
        else:
            debt_filters.append(FosDebt.owner_user_id == user_id)
        today = now.date()
        debt_row = (
            await self.pg_session.execute(
                select(
                    func.coalesce(func.sum(FosDebt.amount - FosDebt.amount_paid), 0),
                    func.count(),
                    func.count().filter(FosDebt.due_date.is_not(None), FosDebt.due_date < today),
                ).where(*debt_filters)
            )
        ).one()
        borrowed = _money(debt_row[0])
        open_count = int(debt_row[1])
        overdue = int(debt_row[2])

        rule_filters = [FosMoneyRule.scope == scope, FosMoneyRule.status == "ACTIVE"]
        if scope == "FAMILY":
            rule_filters.append(FosMoneyRule.family_id == family_id)
        else:
            rule_filters.append(FosMoneyRule.owner_user_id == user_id)
        soon = now.astimezone(timezone.utc) + timedelta(days=30)
        # Columns only for the two short lists: loading the entities would also
        # pull each row's parties with a second query that nothing here reads.
        rules = (
            await self.pg_session.execute(
                select(
                    FosMoneyRule.id,
                    FosMoneyRule.name,
                    FosMoneyRule.kind,
                    FosMoneyRule.amount,
                    FosMoneyRule.next_run_at,
                )
                .where(*rule_filters, FosMoneyRule.next_run_at.is_not(None))
                .order_by(FosMoneyRule.next_run_at.asc())
                .limit(6)
            )
        ).all()
        upcoming30 = (
            await self.pg_session.execute(
                select(FosMoneyRule.kind, func.coalesce(func.sum(FosMoneyRule.amount), 0))
                .where(*rule_filters, FosMoneyRule.next_run_at <= soon)
                .group_by(FosMoneyRule.kind)
            )
        ).all()
        upcoming_sums = {"INCOME": 0.0, "EXPENSE": 0.0}
        for kind, total in upcoming30:
            if kind in upcoming_sums:
                upcoming_sums[kind] = _money(total)

        recent_rows = (
            await self.pg_session.execute(
                select(
                    FosMoneyEvent.id,
                    FosMoneyEvent.kind,
                    FosMoneyEvent.name,
                    FosMoneyEvent.amount,
                    FosMoneyEvent.occurred_at,
                    FosCategory.name,
                )
                .outerjoin(FosCategory, FosCategory.id == FosMoneyEvent.category_id)
                .where(*filters)
                .order_by(FosMoneyEvent.occurred_at.desc(), FosMoneyEvent.id.desc())
                .limit(8)
            )
        ).all()

        return {
            "scope": scope,
            "family_id": family_id if scope == "FAMILY" else None,
            "currency": currency,
            "balance": balance,
            "this_month": {"income": this["INCOME"], "expense": this["EXPENSE"], "net": round(this["INCOME"] - this["EXPENSE"], 2)},
            "last_month": {"income": last["INCOME"], "expense": last["EXPENSE"], "net": round(last["INCOME"] - last["EXPENSE"], 2)},
            "monthly": monthly,
            "expense_by_category": by_category["EXPENSE"],
            "income_by_category": by_category["INCOME"],
            "balance_trend": trend,
            "by_member": by_member,
            "debts": {
                "borrowed_remaining": borrowed,
                "open_count": open_count,
                "overdue_count": overdue,
            },
            "upcoming": [
                {
                    "rule_id": rule_id,
                    "name": name,
                    "kind": kind,
                    "amount": _money(amount),
                    "next_run_at": next_run_at,
                }
                for rule_id, name, kind, amount, next_run_at in rules
            ],
            "upcoming_30d": {"income": upcoming_sums["INCOME"], "expense": upcoming_sums["EXPENSE"]},
            "recent": [
                {
                    "id": event_id,
                    "kind": kind,
                    "title": title,
                    "amount": _money(amount),
                    "occurred_at": occurred_at,
                    "category_name": cat_name,
                }
                for event_id, kind, title, amount, occurred_at, cat_name in recent_rows
            ],
        }

    async def _balance_trend(self, scope: str, family_id, user_id, tz: ZoneInfo, current: float) -> list[dict]:
        today = datetime.now(tz).date()
        start_day = today - timedelta(days=89)
        start = datetime(start_day.year, start_day.month, start_day.day, tzinfo=tz)
        pool_type = POOL_PERSONAL if scope == "PERSONAL" else POOL_FAMILY
        filters = [SavingsLedger.pool_type == pool_type, SavingsLedger.occurred_at >= start]
        if scope == "FAMILY":
            filters.append(SavingsLedger.family_id == family_id)
        else:
            filters.append(SavingsLedger.user_id == user_id)
        local_day = func.date(func.timezone(tz.key, SavingsLedger.occurred_at))
        signed = case((SavingsLedger.direction == LEDGER_IN, SavingsLedger.amount), else_=-SavingsLedger.amount)
        rows = (
            await self.pg_session.execute(
                select(local_day, func.coalesce(func.sum(signed), 0)).where(*filters).group_by(local_day)
            )
        ).all()
        by_day = {day: _money(total) for day, total in rows}
        window_sum = round(sum(by_day.values()), 2)
        running = round(current - window_sum, 2)
        points = []
        day = start_day
        while day <= today:
            running = round(running + by_day.get(day, 0.0), 2)
            points.append({"date": day.isoformat(), "balance": running})
            day += timedelta(days=1)
        return points

    async def categories(
        self, user_id: UUID, scope: str, family_id: UUID | None, kind: str, start: datetime, end: datetime
    ) -> list[dict]:
        scope, _, _ = await self._scope(user_id, scope, family_id)
        kind = kind.upper()
        if kind not in {"INCOME", "EXPENSE"}:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="kind must be INCOME or EXPENSE")
        filters = self._filters(scope, family_id, user_id)
        rows = (
            await self.pg_session.execute(
                select(FosMoneyEvent.category_id, FosCategory.name, func.coalesce(func.sum(FosMoneyEvent.amount), 0))
                .outerjoin(FosCategory, FosCategory.id == FosMoneyEvent.category_id)
                .where(*filters, FosMoneyEvent.kind == kind, FosMoneyEvent.occurred_at >= start, FosMoneyEvent.occurred_at < end)
                .group_by(FosMoneyEvent.category_id, FosCategory.name)
                .order_by(func.sum(FosMoneyEvent.amount).desc())
            )
        ).all()
        return [
            {"category_id": cat_id, "name": name or "Uncategorised", "total": _money(total)}
            for cat_id, name, total in rows
        ]
