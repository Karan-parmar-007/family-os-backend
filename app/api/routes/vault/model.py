from typing import ClassVar, Optional
from datetime import datetime
from uuid import UUID
import uuid6
from sqlmodel import Field, SQLModel, func
from sqlalchemy import Column, DateTime, Integer, String, Boolean, Text, ForeignKey


class FosVaultFolder(SQLModel, table=True):
    __tablename__: ClassVar[str] = "fos_vault_folders"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    scope: str = Field(sa_column=Column(String(16), nullable=False))
    family_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("families.id", ondelete="CASCADE"), nullable=True))
    owner_user_id: UUID = Field(sa_column=Column(ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=False))
    name: str = Field(sa_column=Column(String(64), nullable=False))
    color: str = Field(default="slate", sa_column=Column(String(16), nullable=False, server_default="slate"))
    for_party_type: str = Field(default="FAMILY", sa_column=Column(String(16), nullable=False, server_default="FAMILY"))
    for_user_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=True))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False))


class FosVaultItem(SQLModel, table=True):
    __tablename__: ClassVar[str] = "fos_vault_items"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    scope: str = Field(sa_column=Column(String(16), nullable=False)) # FAMILY | PERSONAL
    family_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("families.id", ondelete="CASCADE"), nullable=True, index=True))
    owner_user_id: UUID = Field(sa_column=Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True))
    kind: str = Field(sa_column=Column(String(16), nullable=False)) # PASSWORD | FILE
    title: str = Field(sa_column=Column(String(255), nullable=False))
    category: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    category_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("fos_categories.id", ondelete="SET NULL"), nullable=True, index=True))
    let_everyone_edit: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default="false"))
    for_party_type: str = Field(sa_column=Column(String(16), nullable=False)) # MEMBER | FAMILY | SELF
    for_user_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True))
    document_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("documents.id", ondelete="SET NULL"), nullable=True))
    is_protected: bool = Field(default=True, sa_column=Column(Boolean, nullable=False, server_default="true"))
    ciphertext: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    username_ciphertext: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    notes_ciphertext: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    folder_id: Optional[UUID] = Field(
        default=None, sa_column=Column(ForeignKey("fos_vault_folders.id", ondelete="SET NULL"), nullable=True, index=True)
    )
    nonce: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    file_key: Optional[str] = Field(default=None, sa_column=Column(String(512), nullable=True))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False))


class FosVaultPinReset(SQLModel, table=True):
    __tablename__: ClassVar[str] = "fos_vault_pin_resets"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    scope: str = Field(sa_column=Column(String(16), nullable=False))
    family_id: Optional[UUID] = Field(default=None, sa_column=Column(ForeignKey("families.id", ondelete="CASCADE"), nullable=True))
    user_id: UUID = Field(sa_column=Column(ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=False))
    code_hash: str = Field(sa_column=Column(Text, nullable=False))
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    attempts: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    used_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))
