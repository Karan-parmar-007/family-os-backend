"""Record of ledger currency changes.

Revision ID: fos022_currency_conversions
Revises: fos021_vault_folders
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "fos022_currency_conversions"
down_revision: Union[str, None] = "fos021_vault_folders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "fos_currency_conversions",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("family_id", uuid, sa.ForeignKey("families.id", ondelete="CASCADE"), nullable=True),
        sa.Column("owner_user_id", uuid, sa.ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=True),
        sa.Column("from_currency", sa.String(3), nullable=False),
        sa.Column("to_currency", sa.String(3), nullable=False),
        sa.Column("rate", sa.Numeric(24, 12), nullable=True),
        sa.Column("amounts_converted", sa.Boolean(), nullable=False),
        sa.Column("created_by", uuid, sa.ForeignKey("fos_profiles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_fos_currency_conversions_family_id", "fos_currency_conversions", ["family_id"])
    op.create_index("ix_fos_currency_conversions_owner_user_id", "fos_currency_conversions", ["owner_user_id"])


def downgrade() -> None:
    op.drop_table("fos_currency_conversions")
