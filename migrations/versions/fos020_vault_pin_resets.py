"""Vault PIN reset codes.

Revision ID: fos020_vault_pin_resets
Revises: fos019_insurance_category
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "fos020_vault_pin_resets"
down_revision: Union[str, None] = "fos019_insurance_category"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "fos_vault_pin_resets",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("family_id", uuid, sa.ForeignKey("families.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", uuid, sa.ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.execute("CREATE INDEX ix_fos_vault_pin_resets_user_time ON fos_vault_pin_resets (user_id, created_at DESC)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_fos_vault_pin_resets_user_time")
    op.drop_table("fos_vault_pin_resets")
