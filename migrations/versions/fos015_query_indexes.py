"""Indexes for hot read paths and unindexed foreign keys.

Money event lists page by (scope owner, occurred_at DESC, id DESC) without a
kind filter, which the existing (owner, kind, time) indexes cannot serve in
order. The unread badge counts notifications per user. The rest are foreign
keys with ON DELETE actions (or lookup columns) that had no index, so deleting
a parent row scanned the whole child table.

Every statement is IF [NOT] EXISTS so the migration is safe to re-run.

Revision ID: fos015_query_indexes
Revises: fos014_debt_payment_fk
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op

revision: str = "fos015_query_indexes"
down_revision: Union[str, None] = "fos014_debt_payment_fk"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (index name, table, definition after the table name)
_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("ix_fos_money_events_family_time", "fos_money_events", "(family_id, occurred_at DESC, id DESC)"),
    ("ix_fos_money_events_owner_time", "fos_money_events", "(owner_user_id, occurred_at DESC, id DESC)"),
    (
        "ix_fos_insurance_installments_paid_event_id",
        "fos_insurance_installments",
        "(paid_event_id) WHERE paid_event_id IS NOT NULL",
    ),
    ("ix_notifications_user_unread", "notifications", "(user_id) WHERE status = 'UNREAD'"),
    (
        "ix_fos_debt_payments_money_event_id",
        "fos_debt_payments",
        "(money_event_id) WHERE money_event_id IS NOT NULL",
    ),
    ("ix_fos_debt_payments_created_by", "fos_debt_payments", "(created_by)"),
    ("ix_fos_debts_linked_rule_id", "fos_debts", "(linked_rule_id) WHERE linked_rule_id IS NOT NULL"),
    ("ix_fos_debts_created_by", "fos_debts", "(created_by)"),
    ("ix_fos_money_rules_created_by", "fos_money_rules", "(created_by)"),
    ("ix_notifications_family_id", "notifications", "(family_id)"),
    (
        "ix_notifications_related_job_id",
        "notifications",
        "(related_job_id) WHERE related_job_id IS NOT NULL",
    ),
    (
        "ix_family_relationships_initiated_by_family_id",
        "family_relationships",
        "(initiated_by_family_id)",
    ),
    ("ix_exclude_from_family_assets_asset_id", "exclude_from_family_assets", "(asset_id)"),
    ("ix_exclude_from_family_insurances_insurance_id", "exclude_from_family_insurances", "(insurance_id)"),
    ("ix_scheduled_jobs_source", "scheduled_jobs", "(source_type, source_id)"),
    (
        "ix_currency_rates_pair_final",
        "currency_rates",
        "(base_currency, quote_currency, finalized_at DESC) WHERE status = 'FINAL'",
    ),
)


def upgrade() -> None:
    for name, table, definition in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {definition}")


def downgrade() -> None:
    for name, _table, _definition in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
