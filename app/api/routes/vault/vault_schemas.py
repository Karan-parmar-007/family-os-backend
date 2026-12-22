from datetime import datetime
from uuid import UUID
from typing import Literal, Optional
from pydantic import BaseModel, Field, ConfigDict
from pydantic.alias_generators import to_camel

from app.api.schemas.pagination import CamelPaginatedResponse

_camel = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class VaultPinSetupRequest(BaseModel):
    scope: str = Field(default="FAMILY") # FAMILY | PERSONAL
    family_id: Optional[UUID] = None
    pin: str = Field(..., min_length=4, max_length=32)

    model_config = _camel


class VaultUnlockRequest(BaseModel):
    scope: str = Field(default="FAMILY") # FAMILY | PERSONAL
    family_id: Optional[UUID] = None
    pin: str

    model_config = _camel


class VaultUnlockResponse(BaseModel):
    token: str
    expires_in_seconds: int

    model_config = _camel


class VaultScopeRequest(BaseModel):
    scope: str = Field(default="FAMILY")
    family_id: Optional[UUID] = None
    model_config = _camel


class VaultPinChangeRequest(VaultScopeRequest):
    current_pin: str = Field(..., min_length=1, max_length=32)
    new_pin: str = Field(..., min_length=4, max_length=32)


class VaultPinResetConfirmRequest(VaultScopeRequest):
    code: str = Field(..., pattern=r"^\d{8}$")
    new_pin: str = Field(..., min_length=4, max_length=32)


class VaultPinResetRequestResponse(BaseModel):
    message: str
    email_hint: str
    expires_in_seconds: int
    model_config = _camel


class VaultItemCreateRequest(BaseModel):
    scope: str = Field(default="FAMILY") # FAMILY | PERSONAL
    family_id: Optional[UUID] = None
    kind: str = Field(default="PASSWORD") # PASSWORD | FILE
    title: str = Field(..., min_length=1, max_length=255)
    category_id: Optional[UUID] = None
    for_party_type: str = Field(default="FAMILY") # MEMBER | FAMILY | SELF
    for_user_id: Optional[UUID] = None
    document_id: Optional[UUID] = None
    is_protected: bool = True
    let_everyone_edit: bool = False
    secret: Optional[str] = Field(default=None, max_length=10000) # Plaintext to encrypt
    username: Optional[str] = Field(default=None, max_length=512)
    notes: Optional[str] = Field(default=None, max_length=5000)
    folder_id: Optional[UUID] = None
    file_key: Optional[str] = None

    model_config = _camel


class VaultItemUpdateRequest(BaseModel):
    """Omitted fields are unchanged; categoryId may be sent as null to clear."""

    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    category_id: Optional[UUID] = None
    for_party_type: Optional[str] = None
    for_user_id: Optional[UUID] = None
    document_id: Optional[UUID] = None
    is_protected: Optional[bool] = None
    let_everyone_edit: Optional[bool] = None
    secret: Optional[str] = Field(default=None, max_length=10000)
    username: Optional[str] = Field(default=None, max_length=512)
    notes: Optional[str] = Field(default=None, max_length=5000)
    folder_id: Optional[UUID] = None

    model_config = _camel


class VaultItemResponse(BaseModel):
    id: UUID
    scope: str
    family_id: Optional[UUID] = None
    owner_user_id: UUID
    kind: str
    title: str
    category: Optional[str] = None
    category_id: Optional[UUID] = None
    for_party_type: str
    for_user_id: Optional[UUID] = None
    document_id: Optional[UUID] = None
    is_protected: bool
    let_everyone_edit: bool = False
    can_edit: bool = False
    secret: Optional[str] = None # populated only if unlocked
    username: Optional[str] = None
    notes: Optional[str] = None
    folder_id: Optional[UUID] = None
    file_key: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = _camel


TagColor = Literal["coral", "teal", "blue", "amber", "violet", "green", "rose", "slate"]


class VaultFolderCreateRequest(BaseModel):
    scope: str = Field(default="FAMILY")
    family_id: Optional[UUID] = None
    name: str = Field(..., min_length=1, max_length=64)
    color: TagColor = "slate"
    for_party_type: str = Field(default="FAMILY")
    for_user_id: Optional[UUID] = None
    model_config = _camel


class VaultFolderUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    color: Optional[TagColor] = None
    for_party_type: Optional[str] = None
    for_user_id: Optional[UUID] = None
    model_config = _camel


class VaultFolderResponse(BaseModel):
    id: UUID
    scope: str
    family_id: Optional[UUID] = None
    owner_user_id: UUID
    name: str
    color: str
    for_party_type: str
    for_user_id: Optional[UUID] = None
    password_count: int = 0
    document_count: int = 0
    can_edit: bool = False
    created_at: datetime
    model_config = _camel


class VaultItemListResponse(CamelPaginatedResponse[VaultItemResponse]):
    pin_configured: bool
    is_unlocked: bool
    password_count: int = 0
    document_count: int = 0
    can_manage_pin: bool = False
