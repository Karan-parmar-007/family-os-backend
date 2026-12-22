"""Debt payments, debt details, and personal access tokens.

Revision ID: fos013_debts_v2
Revises: fos012_vault_aes_idx
Create Date: 2026-11-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "fos013_debts_v2"
down_revision: Union[str, None] = "fos012_vault_aes_idx"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("fos_debts", sa.Column("direction", sa.String(16), nullable=False, server_default="BORROWED"))
    op.add_column("fos_debts", sa.Column("counterparty", sa.String(255), nullable=True))
    op.add_column("fos_debts", sa.Column("due_date", sa.Date(), nullable=True))
    op.add_column("fos_debts", sa.Column("started_on", sa.Date(), nullable=True))
    op.add_column("fos_debts", sa.Column("interest_rate", sa.Numeric(5, 2), nullable=True))
    op.add_column("fos_debts", sa.Column("notes", sa.Text(), nullable=True))

    op.create_table(
        "fos_debt_payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("debt_id", sa.Uuid(), sa.ForeignKey("fos_debts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("source", sa.String(16), nullable=False, server_default="MANUAL"),
        sa.Column("affects_balance", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("money_event_id", sa.Uuid(), sa.ForeignKey("fos_money_events.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_fos_debt_payments_debt_id", "fos_debt_payments", ["debt_id"])
    op.execute(
        """
        INSERT INTO fos_debt_payments (id, debt_id, amount, paid_at, source, affects_balance, created_by, created_at)
        SELECT gen_random_uuid(), id, amount_paid, created_at, 'OPENING', false, created_by, created_at
        FROM fos_debts
        WHERE amount_paid > 0
        """
    )

    op.create_table(
        "fos_access_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Uuid(), sa.ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("token_hash", sa.CHAR(64), nullable=False),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("read_only", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_fos_access_tokens_profile_id", "fos_access_tokens", ["profile_id"])
    op.create_index("uq_fos_access_tokens_hash", "fos_access_tokens", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_table("fos_access_tokens")
    op.drop_table("fos_debt_payments")
    for column in ("notes", "interest_rate", "started_on", "due_date", "counterparty", "direction"):
        op.drop_column("fos_debts", column)
