"""Remove transfers, friends, family links and their codes.

Drops transfers, friendships and family_relationships, plus families.link_code,
families.join_code, fos_profiles.personal_code and the legacy users.friend_code.
savings_ledger rows with source_type 'TRANSFER' stay: balances already include
them. Downgrade restores structure only; rows come back from the backup.

Revision ID: fos016_remove_transfers
Revises: fos015_query_indexes
Create Date: 2026-12-21
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "fos016_remove_transfers"
down_revision: Union[str, None] = "fos015_query_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DELETE FROM notifications
        WHERE related_entity_type IN ('TRANSFER', 'FRIENDSHIP')
           OR type IN ('TRANSFER_OFFER', 'TRANSFER_RECEIVED', 'TRANSFER_FAILED',
                       'FRIEND_REQUEST', 'FRIEND_ACCEPTED')
           OR related_job_id IN (SELECT id FROM scheduled_jobs WHERE job_type = 'AUTO_TRANSFER')
        """
    )
    # scheduled_jobs rows are referenced by other tables, so cancel instead of delete.
    op.execute(
        """
        UPDATE scheduled_jobs SET status = 'CANCELLED'
        WHERE job_type = 'AUTO_TRANSFER' AND status IN ('SCHEDULED', 'AWAITING_CONFIRMATION')
        """
    )
    op.execute("DROP TABLE IF EXISTS transfers")
    op.execute("DROP TABLE IF EXISTS friendships")
    op.execute("DROP TABLE IF EXISTS family_relationships")
    op.execute("ALTER TABLE families DROP COLUMN IF EXISTS link_code")
    op.execute("ALTER TABLE families DROP COLUMN IF EXISTS join_code")
    op.execute("ALTER TABLE fos_profiles DROP COLUMN IF EXISTS personal_code")
    op.execute("ALTER TABLE IF EXISTS users DROP COLUMN IF EXISTS friend_code")


def _backfill_code(table: str, column: str) -> None:
    op.execute(
        f"""
        UPDATE {table} t SET {column} = lpad(s.rn::text, 8, '0')
        FROM (SELECT id, row_number() OVER (ORDER BY created_at, id) AS rn FROM {table}) s
        WHERE t.id = s.id
        """
    )


def downgrade() -> None:
    op.add_column("fos_profiles", sa.Column("personal_code", sa.String(8), nullable=True))
    _backfill_code("fos_profiles", "personal_code")
    op.alter_column("fos_profiles", "personal_code", nullable=False)
    op.create_index("ix_fos_profiles_personal_code", "fos_profiles", ["personal_code"], unique=True)

    op.add_column("families", sa.Column("link_code", sa.String(8), nullable=True))
    _backfill_code("families", "link_code")
    op.alter_column("families", "link_code", nullable=False)
    op.create_index("ix_families_link_code", "families", ["link_code"], unique=True)
    op.add_column("families", sa.Column("join_code", sa.String(8), nullable=True))
    op.create_index("ix_families_join_code", "families", ["join_code"], unique=True)

    uuid = postgresql.UUID(as_uuid=True)
    now = sa.text("now()")
    op.create_table(
        "family_relationships",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("family_a_id", uuid, sa.ForeignKey("families.id"), nullable=False, index=True),
        sa.Column("family_b_id", uuid, sa.ForeignKey("families.id"), nullable=False, index=True),
        sa.Column("relationship_type", sa.String(), nullable=True),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="PENDING"),
        sa.Column("initiated_by_family_id", uuid, sa.ForeignKey("families.id"), nullable=False),
        sa.Column("initiated_by_user_id", uuid, sa.ForeignKey("fos_profiles.id"), nullable=False),
        sa.Column("responded_by_user_id", uuid, sa.ForeignKey("fos_profiles.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    )
    op.create_table(
        "friendships",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("user_a_id", uuid, sa.ForeignKey("fos_profiles.id"), nullable=False, index=True),
        sa.Column("user_b_id", uuid, sa.ForeignKey("fos_profiles.id"), nullable=False, index=True),
        sa.Column("requested_by", uuid, sa.ForeignKey("fos_profiles.id"), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="PENDING", index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.UniqueConstraint("user_a_id", "user_b_id", name="uq_friendships_user_pair"),
    )
    op.create_table(
        "transfers",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("family_id", uuid, sa.ForeignKey("families.id"), nullable=True),
        sa.Column("to_family_id", uuid, sa.ForeignKey("families.id"), nullable=True),
        sa.Column("from_scope", sa.String(), nullable=False),
        sa.Column("from_user_id", uuid, sa.ForeignKey("fos_profiles.id"), nullable=True),
        sa.Column("to_scope", sa.String(), nullable=False),
        sa.Column("to_user_id", uuid, sa.ForeignKey("fos_profiles.id"), nullable=True),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("source_entity_id", uuid, nullable=True),
        sa.Column("total_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("remaining_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("transfer_logs", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("transfer_docs", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_recurring", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("recurring_every", sa.String(), nullable=True),
        sa.Column("next_run_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requires_confirmation", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("show_breakdown_to_receiver", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("via_code", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("idempotency_key", sa.String(64), nullable=True),
        sa.Column("parent_id", uuid, sa.ForeignKey("transfers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.String(255), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="PENDING"),
        sa.Column("document_id", uuid, sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("created_by", uuid, sa.ForeignKey("fos_profiles.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_transfers_idempotency ON transfers (created_by, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )
    op.execute("CREATE INDEX ix_transfers_family_time ON transfers (family_id, created_at DESC)")
    op.execute("CREATE INDEX ix_transfers_to_family_time ON transfers (to_family_id, created_at DESC)")
    op.execute("CREATE INDEX ix_transfers_from_user_time ON transfers (from_user_id, created_at DESC)")
    op.execute("CREATE INDEX ix_transfers_to_user_time ON transfers (to_user_id, created_at DESC)")
    op.execute("CREATE INDEX ix_transfers_created_by ON transfers (created_by)")
    op.execute("CREATE INDEX ix_transfers_parent_id ON transfers (parent_id)")
    op.execute(
        "CREATE INDEX ix_transfers_recurring_due ON transfers (next_run_date) "
        "WHERE is_recurring AND status = 'ACTIVE'"
    )
