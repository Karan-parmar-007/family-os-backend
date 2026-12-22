"""Vault folders: owner_user_id and for_user_id point at fos_profiles.

fos021 created both columns with a foreign key to the legacy users table.
Identity moved to fos_profiles in fos006, so anyone without a users row could
not create a folder. The API reported that failure as a duplicate name.

Revision ID: fos023_vault_folder_fk
Revises: fos022_currency_conversions
"""
from typing import Sequence, Union

from alembic import op

revision: str = "fos023_vault_folder_fk"
down_revision: Union[str, None] = "fos022_currency_conversions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for column in ("owner_user_id", "for_user_id"):
        name = f"fos_vault_folders_{column}_fkey"
        op.execute(f"ALTER TABLE fos_vault_folders DROP CONSTRAINT IF EXISTS {name}")
        op.create_foreign_key(name, "fos_vault_folders", "fos_profiles", [column], ["id"], ondelete="CASCADE")


def downgrade() -> None:
    # The users foreign key was the bug; it is not restored.
    pass
