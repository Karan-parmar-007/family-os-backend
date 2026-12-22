"""Change a ledger's currency, converting its stored amounts when asked.

Derived totals (balances, debts) are converted before the rows they are built
from, because their statements read the old row amounts. The caller commits.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import uuid6
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.currency_service import get_rate
from app.core.errors import ConflictError, ValidationError

_TABLES = (
    "family_total_savings, user_global_personal_savings, savings_ledger, "
    "fos_money_events, fos_money_rules, fos_debts, fos_debt_payments, fos_debt_changes, "
    "family_insurances, personal_insurances, fos_insurance_installments, "
    "family_assets, personal_assets"
)
_INSURANCE_COLUMNS = (
    "coverage_amount", "premium_amount", "annual_premium", "maturity_amount", "bounce_fine_amount",
)
_BUSY = {"55P03", "40P01"}  # lock timeout, deadlock
_TOO_LARGE = "22003"


def _scaled(column: str) -> str:
    """Rounded to cents. An amount above zero never becomes zero; NULL stays NULL."""
    value = f"ROUND({column} * CAST(:rate AS numeric), 2)"
    return f"CASE WHEN {column} > 0 THEN GREATEST({value}, 0.01) ELSE {value} END"


def _statements(scope: str) -> list[str]:
    family = scope == "FAMILY"
    owner = "scope = 'FAMILY' AND family_id = :id" if family else "scope = 'PERSONAL' AND owner_user_id = :id"
    pool = "pool_type = 'FAMILY' AND family_id = :id" if family else "pool_type = 'PERSONAL' AND user_id = :id"
    totals = "family_total_savings" if family else "user_global_personal_savings"
    insurances = "family_insurances" if family else "personal_insurances"
    assets = "family_assets" if family else "personal_assets"
    key = "family_id" if family else "user_id"
    debts = f"SELECT id FROM fos_debts WHERE {owner}"
    signed_old = "CASE direction WHEN 'IN' THEN amount ELSE -amount END"
    signed_new = f"CASE direction WHEN 'IN' THEN {_scaled('amount')} ELSE -({_scaled('amount')}) END"

    def scale(table: str, columns: tuple[str, ...], where: str) -> str:
        sets = ", ".join(f"{c} = {_scaled(c)}" for c in columns)
        return f"UPDATE {table} SET {sets} WHERE {where}"

    return [
        # Balance: new row total, plus any old difference between balance and rows.
        f"""
        WITH l AS (
            SELECT COALESCE(SUM({signed_old}), 0) AS old_sum, COALESCE(SUM({signed_new}), 0) AS new_sum
            FROM savings_ledger WHERE {pool}
        )
        UPDATE {totals} t
        SET origin_amount = {_scaled('t.origin_amount')},
            total_savings = ROUND((t.total_savings - l.old_sum) * CAST(:rate AS numeric), 2) + l.new_sum
        FROM l WHERE t.{key} = :id
        """,
        # Debts: paid keeps matching its payments; a settled debt stays exactly settled.
        f"""
        WITH p AS (
            SELECT debt_id, SUM(amount) AS old_sum, SUM({_scaled('amount')}) AS new_sum
            FROM fos_debt_payments WHERE debt_id IN ({debts}) GROUP BY debt_id
        ), n AS (
            SELECT d.id, d.amount_paid >= d.amount AS settled, {_scaled('d.amount')} AS amount,
                   GREATEST(ROUND((d.amount_paid - COALESCE(p.old_sum, 0)) * CAST(:rate AS numeric), 2)
                            + COALESCE(p.new_sum, 0), 0) AS paid
            FROM fos_debts d LEFT JOIN p ON p.debt_id = d.id
            WHERE d.id IN ({debts})
        )
        UPDATE fos_debts d
        SET amount = CASE WHEN n.settled THEN GREATEST(n.paid, 0.01) ELSE n.amount END,
            amount_paid = CASE WHEN n.settled THEN GREATEST(n.paid, 0.01) ELSE LEAST(n.paid, n.amount) END
        FROM n WHERE d.id = n.id
        """,
        scale("savings_ledger", ("amount",), pool),
        scale("fos_money_events", ("amount",), owner),
        scale("fos_money_rules", ("amount",), owner),
        scale("fos_debt_payments", ("amount",), f"debt_id IN ({debts})"),
        scale(
            "fos_debt_changes",
            ("amount_before", "amount_after", "paid_before", "paid_after"),
            f"debt_id IN ({debts})",
        ),
        scale(
            "fos_insurance_installments",
            ("amount",),
            f"is_personal = {'false' if family else 'true'} "
            f"AND insurance_id IN (SELECT id FROM {insurances} WHERE {key} = :id)",
        ),
        scale(insurances, _INSURANCE_COLUMNS, f"{key} = :id"),
        scale(assets, ("value",), f"{key} = :id"),
    ]


async def change_ledger_currency(
    session: AsyncSession,
    *,
    scope: str,
    ledger_id: UUID,
    to_currency: str,
    convert_amounts: bool,
    changed_by: UUID,
) -> Decimal | None:
    """Set the ledger's currency. Returns the rate used, or None when no amount changed.

    `ledger_id` is the family id for FAMILY and the profile id for PERSONAL.
    """
    if scope not in ("FAMILY", "PERSONAL"):
        raise ValueError(f"Unknown scope: {scope}")
    table, column = (
        ("families", "currency") if scope == "FAMILY" else ("fos_profiles", "personal_currency")
    )
    to_currency = to_currency.strip().upper()

    active = (
        await session.execute(
            text("SELECT 1 FROM fos_currencies WHERE code = :code AND is_active"), {"code": to_currency}
        )
    ).first()
    if active is None:
        raise ValidationError(f"Unsupported currency: {to_currency}")

    try:
        if convert_amounts:
            # Wait for writes in progress and hold new ones, so no amount is missed.
            await session.execute(text("SET LOCAL lock_timeout = '5s'"))
            await session.execute(text(f"LOCK TABLE {_TABLES} IN SHARE ROW EXCLUSIVE MODE"))
        # Read the current code after locking: another request may have just changed it.
        from_currency = (
            await session.execute(
                text(f"SELECT {column} FROM {table} WHERE id = :id FOR UPDATE"), {"id": ledger_id}
            )
        ).scalar_one().upper()
        if from_currency == to_currency:
            return None

        rate: Decimal | None = None
        if convert_amounts:
            rate = await get_rate(session, from_currency, to_currency)
            if rate is None or rate <= 0:
                raise ValidationError(f"There is no exchange rate from {from_currency} to {to_currency}")
            for statement in _statements(scope):
                await session.execute(text(statement), {"id": ledger_id, "rate": rate})

        await session.execute(
            text(f"UPDATE {table} SET {column} = :code WHERE id = :id"),
            {"code": to_currency, "id": ledger_id},
        )
        await session.execute(
            text(
                "INSERT INTO fos_currency_conversions (id, scope, family_id, owner_user_id, "
                "from_currency, to_currency, rate, amounts_converted, created_by) "
                "VALUES (:id, :scope, :family_id, :owner_id, :from_c, :to_c, :rate, :converted, :by)"
            ),
            {
                "id": uuid6.uuid7(),
                "scope": scope,
                "family_id": ledger_id if scope == "FAMILY" else None,
                "owner_id": ledger_id if scope == "PERSONAL" else None,
                "from_c": from_currency,
                "to_c": to_currency,
                "rate": rate,
                "converted": convert_amounts,
                "by": changed_by,
            },
        )
        return rate
    except DBAPIError as exc:
        code = getattr(exc.orig, "sqlstate", None)
        if code in _BUSY:
            raise ConflictError("The ledger is busy. Try again in a moment.") from exc
        if code == _TOO_LARGE:
            raise ValidationError(f"An amount is too large to store in {to_currency}") from exc
        raise
