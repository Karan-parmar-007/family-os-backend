from datetime import datetime
from typing import ClassVar, Optional
from uuid import UUID

import uuid6
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String
from sqlalchemy.sql import func
from sqlmodel import Field, SQLModel


class FosAccessToken(SQLModel, table=True):
    __tablename__: ClassVar[str] = "fos_access_tokens"

    id: UUID = Field(default_factory=uuid6.uuid7, primary_key=True)
    profile_id: UUID = Field(sa_column=Column(ForeignKey("fos_profiles.id", ondelete="CASCADE"), nullable=False, index=True))
    name: str = Field(sa_column=Column(String(100), nullable=False))
    token_hash: str = Field(sa_column=Column(String(64), nullable=False, unique=True))
    token_prefix: str = Field(sa_column=Column(String(16), nullable=False))
    read_only: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default="false"))
    last_used_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    expires_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    revoked_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False))
