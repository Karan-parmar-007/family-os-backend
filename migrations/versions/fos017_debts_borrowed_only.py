"""Debts are only money borrowed: delete lent debts and drop fos_debts.direction.

Lent debts (and their payments, by cascade) are deleted. Their savings_ledger rows
stay, so balances do not change. Downgrade restores the column with BORROWED;
deleted rows come back from the CSV backup only.

Revision ID: fos017_debts_borrowed_only
Revises: fos016_remove_transfers
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "fos017_debts_borrowed_only"
down_revision: Union[str, None] = "fos016_remove_transfers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE fos_money_rules SET status = 'CANCELLED', debt_id = NULL
        WHERE debt_id IN (SELECT id FROM fos_debts WHERE direction = 'LENT')
        """
    )
    op.execute(
        """
        DELETE FROM notifications
        WHERE related_entity_id IN (SELECT id FROM fos_debts WHERE direction = 'LENT')
        """
    )
    op.execute("DELETE FROM fos_debts WHERE direction = 'LENT'")
    op.drop_column("fos_debts", "direction")


def downgrade() -> None:
    op.add_column(
        "fos_debts",
        sa.Column("direction", sa.String(16), nullable=False, server_default="BORROWED"),
    )
