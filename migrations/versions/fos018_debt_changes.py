"""Change history for debts.

Revision ID: fos018_debt_changes
Revises: fos017_debts_borrowed_only
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "fos018_debt_changes"
down_revision: Union[str, None] = "fos017_debts_borrowed_only"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "fos_debt_changes",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("debt_id", uuid, sa.ForeignKey("fos_debts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("payment_id", uuid, nullable=True),
        sa.Column("amount_before", sa.Numeric(12, 2), nullable=True),
        sa.Column("amount_after", sa.Numeric(12, 2), nullable=True),
        sa.Column("paid_before", sa.Numeric(12, 2), nullable=True),
        sa.Column("paid_after", sa.Numeric(12, 2), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", uuid, sa.ForeignKey("fos_profiles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.execute("CREATE INDEX ix_fos_debt_changes_debt_time ON fos_debt_changes (debt_id, created_at DESC)")
    op.execute(
        """
        INSERT INTO fos_debt_changes (id, debt_id, kind, amount_after, paid_after, note, created_by, created_at)
        SELECT gen_random_uuid(), d.id, 'CREATED', d.amount, d.amount_paid,
               'Added before change history was kept', p.id, d.created_at
        FROM fos_debts d LEFT JOIN fos_profiles p ON p.id = d.created_by
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_fos_debt_changes_debt_time")
    op.drop_table("fos_debt_changes")
