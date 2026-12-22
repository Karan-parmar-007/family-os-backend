"""Vault folders, item notes and usernames.

Existing secrets saved as "Username: x\\nPassword: y" are split: the username moves
to username_ciphertext and the password stays in ciphertext. Rows that cannot be
decrypted are left as they are.

Revision ID: fos021_vault_folders
Revises: fos020_vault_pin_resets
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "fos021_vault_folders"
down_revision: Union[str, None] = "fos020_vault_pin_resets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "fos_vault_folders",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("family_id", uuid, sa.ForeignKey("families.id", ondelete="CASCADE"), nullable=True),
        sa.Column("owner_user_id", uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("color", sa.String(16), nullable=False, server_default="slate"),
        sa.Column("for_party_type", sa.String(16), nullable=False, server_default="FAMILY"),
        sa.Column("for_user_id", uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.execute("CREATE INDEX ix_fos_vault_folders_family ON fos_vault_folders (family_id) WHERE scope = 'FAMILY'")
    op.execute("CREATE INDEX ix_fos_vault_folders_owner ON fos_vault_folders (owner_user_id) WHERE scope = 'PERSONAL'")
    op.execute(
        "CREATE UNIQUE INDEX uq_fos_vault_folders_family_name ON fos_vault_folders (family_id, lower(name)) "
        "WHERE scope = 'FAMILY'"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_fos_vault_folders_personal_name ON fos_vault_folders (owner_user_id, lower(name)) "
        "WHERE scope = 'PERSONAL'"
    )

    op.add_column(
        "fos_vault_items",
        sa.Column("folder_id", uuid, sa.ForeignKey("fos_vault_folders.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("fos_vault_items", sa.Column("username_ciphertext", sa.Text(), nullable=True))
    op.add_column("fos_vault_items", sa.Column("notes_ciphertext", sa.Text(), nullable=True))
    op.execute("CREATE INDEX ix_fos_vault_items_folder_id ON fos_vault_items (folder_id)")

    from app.api.routes.vault.vault_service import _decrypt_secret, _encrypt_secret, split_combined

    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, ciphertext FROM fos_vault_items WHERE kind = 'PASSWORD' AND ciphertext IS NOT NULL")
    ).all()
    for item_id, ciphertext in rows:
        try:
            plain = _decrypt_secret(ciphertext)
        except Exception:
            continue
        split = split_combined(plain)
        if not split:
            continue
        username, password = split
        bind.execute(
            sa.text("UPDATE fos_vault_items SET username_ciphertext = :u, ciphertext = :p WHERE id = :i"),
            {"u": _encrypt_secret(username) if username else None, "p": _encrypt_secret(password), "i": item_id},
        )


def downgrade() -> None:
    from app.api.routes.vault.vault_service import _decrypt_secret, _encrypt_secret

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, ciphertext, username_ciphertext FROM fos_vault_items "
            "WHERE username_ciphertext IS NOT NULL AND ciphertext IS NOT NULL"
        )
    ).all()
    for item_id, ciphertext, username_ct in rows:
        try:
            combined = f"Username: {_decrypt_secret(username_ct)}\nPassword: {_decrypt_secret(ciphertext)}"
        except Exception:
            continue
        bind.execute(
            sa.text("UPDATE fos_vault_items SET ciphertext = :c WHERE id = :i"),
            {"c": _encrypt_secret(combined), "i": item_id},
        )
    op.execute("DROP INDEX IF EXISTS ix_fos_vault_items_folder_id")
    op.drop_column("fos_vault_items", "notes_ciphertext")
    op.drop_column("fos_vault_items", "username_ciphertext")
    op.drop_column("fos_vault_items", "folder_id")
    op.execute("DROP INDEX IF EXISTS uq_fos_vault_folders_personal_name")
    op.execute("DROP INDEX IF EXISTS uq_fos_vault_folders_family_name")
    op.execute("DROP INDEX IF EXISTS ix_fos_vault_folders_owner")
    op.execute("DROP INDEX IF EXISTS ix_fos_vault_folders_family")
    op.drop_table("fos_vault_folders")
