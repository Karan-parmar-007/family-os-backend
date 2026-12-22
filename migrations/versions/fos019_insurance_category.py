"""Insurance policies use categories only: back-fill category_id from type, drop type.

Revision ID: fos019_insurance_category
Revises: fos018_debt_changes
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
import uuid6
from alembic import op

revision: str = "fos019_insurance_category"
down_revision: Union[str, None] = "fos018_debt_changes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PRETTY = {
    "HEALTH": "Health", "LIFE": "Life", "TERM": "Term", "VEHICLE": "Vehicle", "MOTOR": "Motor",
    "HOME": "Home", "TRAVEL": "Travel", "CRITICAL_ILLNESS": "Critical illness",
}
SKIP = {"", "OTHER", "UNCATEGORIZED", "UNCATEGORISED"}


def _category_id(bind, scope: str, owner_key: str, owner_id, name: str):
    found = bind.execute(
        sa.text(
            f"SELECT id FROM fos_categories WHERE scope = :scope AND {owner_key} = :owner "
            "AND category_type = 'INSURANCE' AND lower(name) = lower(:name) LIMIT 1"
        ),
        {"scope": scope, "owner": owner_id, "name": name},
    ).scalar()
    if found:
        return found
    new_id = uuid6.uuid7()
    bind.execute(
        sa.text(
            f"INSERT INTO fos_categories (id, scope, {owner_key}, category_type, name, created_at, updated_at) "
            "VALUES (:id, :scope, :owner, 'INSURANCE', :name, now(), now())"
        ),
        {"id": new_id, "scope": scope, "owner": owner_id, "name": name},
    )
    return new_id


def upgrade() -> None:
    bind = op.get_bind()
    sources = (
        ("family_insurances", "family_id", "FAMILY", "family_id"),
        ("personal_insurances", "user_id", "PERSONAL", "owner_user_id"),
    )
    for table, owner_col, scope, owner_key in sources:
        rows = bind.execute(
            sa.text(f"SELECT id, {owner_col}, type FROM {table} WHERE category_id IS NULL AND type IS NOT NULL")
        ).all()
        for policy_id, owner_id, raw in rows:
            text_value = (raw or "").strip()
            if text_value.upper() in SKIP or owner_id is None:
                continue
            name = PRETTY.get(text_value.upper(), text_value)[:64]
            cat_id = _category_id(bind, scope, owner_key, owner_id, name)
            bind.execute(sa.text(f"UPDATE {table} SET category_id = :c WHERE id = :i"), {"c": cat_id, "i": policy_id})
        op.drop_column(table, "type")


def downgrade() -> None:
    for table in ("family_insurances", "personal_insurances"):
        op.add_column(table, sa.Column("type", sa.String(), nullable=True))
        op.execute(
            f"""
            UPDATE {table} t SET type = COALESCE(
                (SELECT c.name FROM fos_categories c WHERE c.id = t.category_id), 'Uncategorized')
            """
        )
        op.alter_column(table, "type", nullable=False)
