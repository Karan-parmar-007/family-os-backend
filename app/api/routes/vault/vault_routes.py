import logging
from typing import Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Header, Query, status

from app.api.dependencies import CurrentUserDep, PGSessionDep
from app.api.routes.vault.model import FosVaultItem
from app.api.routes.vault.model import FosVaultFolder
from app.api.routes.vault.vault_schemas import (
    VaultFolderCreateRequest,
    VaultFolderResponse,
    VaultFolderUpdateRequest,
    VaultPinChangeRequest,
    VaultPinResetConfirmRequest,
    VaultPinResetRequestResponse,
    VaultPinSetupRequest,
    VaultScopeRequest,
    VaultUnlockRequest,
    VaultUnlockResponse,
    VaultItemCreateRequest,
    VaultItemResponse,
    VaultItemListResponse,
    VaultItemUpdateRequest,
)
from app.api.routes.vault.vault_service import VaultService, _decrypt_secret
from app.api.schemas.pagination import PaginationDep

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/vault", tags=["vault"])


def get_vault_service(session: PGSessionDep) -> VaultService:
    return VaultService(session)


def _reveal(ciphertext: str | None, item_id) -> str | None:
    if not ciphertext:
        return None
    try:
        return _decrypt_secret(ciphertext)
    except Exception:
        logger.warning("Vault item %s could not be decrypted", item_id)
        return "[Decryption Error]"


def _format(item: FosVaultItem, *, can_edit: bool, reveal: bool) -> VaultItemResponse:
    show = reveal or not item.is_protected
    secret = _reveal(item.ciphertext, item.id) if show else None
    username = _reveal(item.username_ciphertext, item.id) if show else None
    notes = _reveal(item.notes_ciphertext, item.id) if show else None
    return VaultItemResponse(
        id=item.id,
        scope=item.scope,
        family_id=item.family_id,
        owner_user_id=item.owner_user_id,
        kind=item.kind,
        title=item.title,
        category=item.category,
        category_id=item.category_id,
        for_party_type=item.for_party_type,
        for_user_id=item.for_user_id,
        document_id=item.document_id,
        is_protected=item.is_protected,
        let_everyone_edit=item.let_everyone_edit,
        can_edit=can_edit,
        secret=secret,
        username=username,
        notes=notes,
        folder_id=item.folder_id,
        file_key=item.file_key,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.post("/setup-pin", status_code=status.HTTP_200_OK)
async def setup_vault_pin(
    request: VaultPinSetupRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
):
    await service.setup_pin(current_user.id, request.scope, request.family_id, request.pin)
    return {"message": "Vault PIN configured successfully"}


@router.post("/change-pin", status_code=status.HTTP_200_OK)
async def change_vault_pin(
    request: VaultPinChangeRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
):
    await service.change_pin(current_user.id, request.scope, request.family_id, request.current_pin, request.new_pin)
    return {"message": "Vault PIN changed"}


@router.post("/pin-reset/request", response_model=VaultPinResetRequestResponse)
async def request_vault_pin_reset(
    request: VaultScopeRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
) -> VaultPinResetRequestResponse:
    hint = await service.request_pin_reset(current_user.id, request.scope, request.family_id, current_user.email)
    return VaultPinResetRequestResponse(
        message=f"We sent an 8-digit code to {hint}",
        email_hint=hint,
        expires_in_seconds=900,
    )


@router.post("/pin-reset/confirm", status_code=status.HTTP_200_OK)
async def confirm_vault_pin_reset(
    request: VaultPinResetConfirmRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
):
    await service.confirm_pin_reset(current_user.id, request.scope, request.family_id, request.code, request.new_pin)
    return {"message": "Vault PIN reset"}


@router.post("/unlock", response_model=VaultUnlockResponse)
async def unlock_vault(
    request: VaultUnlockRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
) -> VaultUnlockResponse:
    token = await service.unlock(current_user.id, request.scope, request.family_id, request.pin)
    return VaultUnlockResponse(token=token, expires_in_seconds=1200)


@router.get("/items", response_model=VaultItemListResponse)
async def list_vault_items(
    current_user: CurrentUserDep,
    pagination: PaginationDep,
    scope: str = Query(default="FAMILY"),
    family_id: Optional[UUID] = Query(default=None),
    kind: Optional[str] = Query(default=None, description="PASSWORD | FILE"),
    category_id: Optional[UUID] = Query(default=None),
    q: Optional[str] = Query(default=None, max_length=100),
    folder: Optional[str] = Query(default=None, max_length=40),
    person: Optional[str] = Query(default=None, max_length=40),
    sort: str = Query(default="category"),
    x_vault_token: Optional[str] = Header(default=None, alias="X-Vault-Token"),
    service: VaultService = Depends(get_vault_service),
) -> VaultItemListResponse:
    is_unlocked = service.verify_unlock_token(x_vault_token, scope, family_id, current_user.id)
    items, total, pin_configured, is_head, password_count, document_count = await service.list_items(
        current_user.id,
        scope,
        family_id,
        pagination=pagination,
        kind=kind,
        category_id=category_id,
        q=q,
        folder=folder,
        person=person,
        sort=sort if sort in {"category", "recent"} else "category",
    )
    formatted = [
        _format(
            item,
            can_edit=await service.can_edit(current_user.id, item, is_head=is_head),
            reveal=is_unlocked,
        )
        for item in items
    ]
    return VaultItemListResponse.from_page(
        formatted,
        total=total,
        pagination=pagination,
        pin_configured=pin_configured,
        is_unlocked=is_unlocked,
        password_count=password_count,
        document_count=document_count,
        can_manage_pin=is_head if scope.upper() == "FAMILY" else True,
    )


@router.post("/items", response_model=VaultItemResponse, status_code=status.HTTP_201_CREATED)
async def create_vault_item(
    request: VaultItemCreateRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
) -> VaultItemResponse:
    item = await service.create_item(current_user.id, request)
    return _format(item, can_edit=True, reveal=True)


@router.patch("/items/{item_id}", response_model=VaultItemResponse)
async def update_vault_item(
    item_id: UUID,
    request: VaultItemUpdateRequest,
    current_user: CurrentUserDep,
    x_vault_token: Optional[str] = Header(default=None, alias="X-Vault-Token"),
    service: VaultService = Depends(get_vault_service),
) -> VaultItemResponse:
    item, _is_head = await service._get_editable(current_user.id, item_id)
    if not service.verify_unlock_token(x_vault_token, item.scope, item.family_id, current_user.id):
        from fastapi import HTTPException

        raise HTTPException(status_code=403, detail="Unlock the vault first")
    item = await service.update_item(current_user.id, item_id, request)
    return _format(item, can_edit=True, reveal=True)


def _folder_resp(folder: FosVaultFolder, passwords: int, documents: int, can_edit: bool) -> VaultFolderResponse:
    return VaultFolderResponse(
        id=folder.id,
        scope=folder.scope,
        family_id=folder.family_id,
        owner_user_id=folder.owner_user_id,
        name=folder.name,
        color=folder.color,
        for_party_type=folder.for_party_type,
        for_user_id=folder.for_user_id,
        password_count=passwords,
        document_count=documents,
        can_edit=can_edit,
        created_at=folder.created_at,
    )


@router.get("/folders", response_model=list[VaultFolderResponse])
async def list_vault_folders(
    current_user: CurrentUserDep,
    scope: str = Query(default="FAMILY"),
    family_id: Optional[UUID] = Query(default=None),
    service: VaultService = Depends(get_vault_service),
) -> list[VaultFolderResponse]:
    rows = await service.list_folders(current_user.id, scope, family_id)
    return [_folder_resp(folder, passwords, documents, can_edit) for folder, passwords, documents, can_edit in rows]


@router.post("/folders", response_model=VaultFolderResponse, status_code=status.HTTP_201_CREATED)
async def create_vault_folder(
    request: VaultFolderCreateRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
) -> VaultFolderResponse:
    folder = await service.create_folder(current_user.id, request)
    return _folder_resp(folder, 0, 0, True)


@router.patch("/folders/{folder_id}", response_model=VaultFolderResponse)
async def update_vault_folder(
    folder_id: UUID,
    request: VaultFolderUpdateRequest,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
) -> VaultFolderResponse:
    folder = await service.update_folder(current_user.id, folder_id, request)
    rows = await service.list_folders(current_user.id, folder.scope, folder.family_id)
    for item, passwords, documents, can_edit in rows:
        if item.id == folder.id:
            return _folder_resp(item, passwords, documents, can_edit)
    return _folder_resp(folder, 0, 0, True)


@router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vault_folder(
    folder_id: UUID,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
):
    await service.delete_folder(current_user.id, folder_id)


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vault_item(
    item_id: UUID,
    current_user: CurrentUserDep,
    service: VaultService = Depends(get_vault_service),
):
    await service.delete_item(current_user.id, item_id)
