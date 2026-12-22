"""Debt payments: created_by points at fos_profiles, not the legacy users table.

fos013 created fos_debt_payments.created_by with a foreign key to users(id).
Identity moved to fos_profiles in fos006, so anyone whose profile has no
legacy users row could not record a payment (500, foreign key violation).

Revision ID: fos014_debt_payment_fk
Revises: fos013_debts_v2
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "fos014_debt_payment_fk"
down_revision: Union[str, None] = "fos013_debts_v2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE fos_debt_payments "
        "DROP CONSTRAINT IF EXISTS fos_debt_payments_created_by_fkey"
    )
    op.create_foreign_key(
        "fos_debt_payments_created_by_fkey",
        "fos_debt_payments",
        "fos_profiles",
        ["created_by"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    # The users foreign key was the bug; it is not restored.
    pass
