import base64
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Tuple
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException, status
import jwt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import func, select

from app.api.routes.family.model import Family
from app.api.routes.profile.model import FosProfile
from app.api.routes.user.model import UserFamilyLink
from app.api.routes.vault.model import FosVaultFolder, FosVaultItem, FosVaultPinReset
from app.api.routes.category.category_service import CategoryService
from app.api.routes.vault.vault_schemas import (
    VaultFolderCreateRequest,
    VaultFolderUpdateRequest,
    VaultItemCreateRequest,
    VaultItemUpdateRequest,
)
from sqlalchemy.exc import IntegrityError
from app.api.schemas.pagination import PaginationParams
from app.core.scope import can_edit_shared
from app.config import auth_settings

logger = logging.getLogger(__name__)


def hash_pin(pin: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode(), 100_000)
    return f"{salt}${dk.hex()}"


def verify_pin(pin: str, pin_hash: str) -> bool:
    try:
        salt, hex_dk = pin_hash.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode(), 100_000)
        return hmac.compare_digest(dk.hex(), hex_dk)
    except Exception:
        return False


_AES_PREFIX = "v2:"
_AAD = b"fos-vault-secret"


def _aes_key() -> bytes:
    return hashlib.sha256(("fos-vault|" + auth_settings.vault_secret).encode()).digest()


def _legacy_xor(ciphertext: str) -> str:
    key = auth_settings.vault_secret.encode()[:32].ljust(32, b"#")
    cipher_bytes = base64.b64decode(ciphertext.encode())
    return bytes([b ^ key[i % len(key)] for i, b in enumerate(cipher_bytes)]).decode()


def _encrypt_secret(plaintext: str) -> str:
    nonce = os.urandom(12)
    blob = nonce + AESGCM(_aes_key()).encrypt(nonce, plaintext.encode(), _AAD)
    return _AES_PREFIX + base64.b64encode(blob).decode()


def split_combined(plain: str) -> tuple[str, str] | None:
    import re

    match = re.match(r"^Username: (.*?)\nPassword: (.*)$", plain, re.DOTALL)
    if not match:
        return None
    return match.group(1).strip(), match.group(2)


def _decrypt_secret(ciphertext: str) -> str:
    if not ciphertext.startswith(_AES_PREFIX):
        return _legacy_xor(ciphertext)
    blob = base64.b64decode(ciphertext[len(_AES_PREFIX):])
    return AESGCM(_aes_key()).decrypt(blob[:12], blob[12:], _AAD).decode()


def _invalid(errors: dict[str, str]) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={"message": "Validation failed", "errors": errors},
    )


_FOLDER_NAME_INDEXES = ("uq_fos_vault_folders_family_name", "uq_fos_vault_folders_personal_name")


class VaultService:
    def __init__(self, pg_session: AsyncSession):
        self.pg_session = pg_session

    async def _check_family_membership(self, user_id: UUID, family_id: UUID) -> Tuple[bool, bool]:
        stmt = select(UserFamilyLink).where(
            UserFamilyLink.user_id == user_id,
            UserFamilyLink.family_id == family_id,
        )
        link = (await self.pg_session.execute(stmt)).scalars().first()
        if not link:
            return False, False
        return True, link.is_family_manager

    async def _pin_owner(self, user_id: UUID, scope: str, family_id: Optional[UUID], *, manage: bool):
        scope = (scope or "FAMILY").upper()
        if scope == "FAMILY":
            if not family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, is_head = await self._check_family_membership(user_id, family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
            if manage and not is_head:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a family head can change the vault PIN.")
            fam = await self.pg_session.get(Family, family_id)
            if not fam:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")
            return fam, fam.name
        prof = await self.pg_session.get(FosProfile, user_id)
        if not prof:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")
        return prof, "your personal vault"

    async def setup_pin(self, user_id: UUID, scope: str, family_id: Optional[UUID], pin: str) -> None:
        owner, _name = await self._pin_owner(user_id, scope, family_id, manage=True)
        if owner.vault_password_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A PIN is already set. Change it with your current PIN, or reset it.",
            )
        owner.vault_password_hash = hash_pin(pin)
        await self.pg_session.commit()

    async def change_pin(self, user_id: UUID, scope: str, family_id: Optional[UUID], current_pin: str, new_pin: str) -> None:
        owner, _name = await self._pin_owner(user_id, scope, family_id, manage=True)
        if not owner.vault_password_hash:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Vault PIN is not set.")
        if not verify_pin(current_pin, owner.vault_password_hash):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Your current PIN is not right.")
        owner.vault_password_hash = hash_pin(new_pin)
        await self.pg_session.commit()

    def _reset_filters(self, user_id: UUID, scope: str, family_id: Optional[UUID]):
        filters = [FosVaultPinReset.user_id == user_id, FosVaultPinReset.scope == (scope or "FAMILY").upper()]
        if (scope or "FAMILY").upper() == "FAMILY":
            filters.append(FosVaultPinReset.family_id == family_id)
        else:
            filters.append(FosVaultPinReset.family_id.is_(None))
        return filters

    async def request_pin_reset(self, user_id: UUID, scope: str, family_id: Optional[UUID], email: str) -> str:
        from app.utils.email_service import email_service

        _owner, vault_name = await self._pin_owner(user_id, scope, family_id, manage=True)
        scope = (scope or "FAMILY").upper()
        since = datetime.now(timezone.utc) - timedelta(minutes=15)
        recent = (
            await self.pg_session.execute(
                select(func.count()).select_from(FosVaultPinReset).where(*self._reset_filters(user_id, scope, family_id), FosVaultPinReset.created_at > since)
            )
        ).scalar_one()
        if int(recent) >= 3:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many codes asked for. Try again in 15 minutes.")
        unused = (
            await self.pg_session.execute(
                select(FosVaultPinReset).where(*self._reset_filters(user_id, scope, family_id), FosVaultPinReset.used_at.is_(None))
            )
        ).scalars().all()
        now = datetime.now(timezone.utc)
        for row in unused:
            row.used_at = now
        code = f"{secrets.randbelow(10**8):08d}"
        reset = FosVaultPinReset(
            scope=scope,
            family_id=family_id if scope == "FAMILY" else None,
            user_id=user_id,
            code_hash=hash_pin(code),
            expires_at=now + timedelta(minutes=15),
        )
        self.pg_session.add(reset)
        await self.pg_session.commit()
        try:
            await email_service.send_vault_pin_code(email, code, vault_name, 15)
        except Exception:
            await self.pg_session.delete(reset)
            await self.pg_session.commit()
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The email could not be sent. Try again later.")
        local, _, domain = email.partition("@")
        hint = f"{local[:1]}***@{domain}" if domain else "***"
        return hint

    async def confirm_pin_reset(self, user_id: UUID, scope: str, family_id: Optional[UUID], code: str, new_pin: str) -> None:
        owner, _name = await self._pin_owner(user_id, scope, family_id, manage=True)
        now = datetime.now(timezone.utc)
        row = (
            await self.pg_session.execute(
                select(FosVaultPinReset)
                .where(
                    *self._reset_filters(user_id, scope, family_id),
                    FosVaultPinReset.used_at.is_(None),
                    FosVaultPinReset.expires_at > now,
                )
                .order_by(FosVaultPinReset.created_at.desc())
            )
        ).scalars().first()
        if row is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="That code has expired. Ask for a new one.")
        if row.attempts >= 5:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many wrong codes. Ask for a new one.")
        if not verify_pin(code, row.code_hash):
            row.attempts += 1
            await self.pg_session.commit()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="That code is not right.")
        owner.vault_password_hash = hash_pin(new_pin)
        row.used_at = now
        await self.pg_session.commit()

    async def unlock(self, user_id: UUID, scope: str, family_id: Optional[UUID], pin: str) -> str:
        pin_hash = None
        if scope == "FAMILY":
            if not family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, _ = await self._check_family_membership(user_id, family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
            fam = (await self.pg_session.execute(select(Family).where(Family.id == family_id))).scalars().first()
            pin_hash = fam.vault_password_hash if fam else None
        else:
            prof = (await self.pg_session.execute(select(FosProfile).where(FosProfile.id == user_id))).scalars().first()
            pin_hash = prof.vault_password_hash if prof else None

        if not pin_hash:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Vault PIN is not set.")

        if not verify_pin(pin, pin_hash):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid vault PIN.")

        # Create short-lived unlock token (20 minutes)
        payload = {
            "sub": str(user_id),
            "scope": scope,
            "family_id": str(family_id) if family_id else None,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=20),
            "type": "vault_unlock",
        }
        secret = auth_settings.vault_secret
        token = jwt.encode(payload, secret, algorithm="HS256")
        return token

    def verify_unlock_token(self, token: Optional[str], scope: str, family_id: Optional[UUID], user_id: UUID) -> bool:
        if not token:
            return False
        try:
            secret = auth_settings.vault_secret
            payload = jwt.decode(token, secret, algorithms=["HS256"])
            if payload.get("type") != "vault_unlock":
                return False
            if payload.get("scope") != scope:
                return False
            if scope == "FAMILY" and payload.get("family_id") != str(family_id):
                return False
            if payload.get("sub") != str(user_id):
                return False
            return True
        except Exception:
            return False

    def _category_type(self, kind: str) -> str:
        return "VAULT_PASSWORD" if kind == "PASSWORD" else "VAULT_DOCUMENT"

    async def can_edit(self, user_id: UUID, item: FosVaultItem, *, is_head: bool | None = None) -> bool:
        if item.scope == "PERSONAL":
            return item.owner_user_id == user_id
        if is_head is None:
            is_member, is_head = await self._check_family_membership(user_id, item.family_id)
            if not is_member:
                return False
        return can_edit_shared(
            actor_id=user_id,
            creator_id=item.owner_user_id,
            is_head=is_head,
            let_everyone_edit=item.let_everyone_edit,
        )

    async def list_items(
        self,
        user_id: UUID,
        scope: str,
        family_id: Optional[UUID],
        *,
        pagination: PaginationParams,
        kind: Optional[str] = None,
        category_id: Optional[UUID] = None,
        q: Optional[str] = None,
        folder: Optional[str] = None,
        person: Optional[str] = None,
        sort: str = "category",
    ) -> Tuple[List[FosVaultItem], int, bool, bool, int, int]:
        """Returns (items, total, pin_configured, is_head, password_count, document_count)."""
        is_head = False
        scope = (scope or "FAMILY").upper()
        if scope == "FAMILY":
            if not family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, is_head = await self._check_family_membership(user_id, family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
            fam = await self.pg_session.get(Family, family_id)
            pin_configured = bool(fam and fam.vault_password_hash)
            filters = [FosVaultItem.scope == "FAMILY", FosVaultItem.family_id == family_id]
        else:
            prof = await self.pg_session.get(FosProfile, user_id)
            pin_configured = bool(prof and prof.vault_password_hash)
            filters = [FosVaultItem.scope == "PERSONAL", FosVaultItem.owner_user_id == user_id]

        # Same request as the list. FILE and older DOCUMENT rows are both documents.
        counted = (
            await self.pg_session.execute(
                select(FosVaultItem.kind, func.count())
                .where(*filters)
                .group_by(FosVaultItem.kind)
            )
        ).all()
        password_count = 0
        document_count = 0
        for kind_name, amount in counted:
            if kind_name == "PASSWORD":
                password_count = int(amount)
            else:
                document_count += int(amount)

        if kind:
            wanted = kind.upper()
            if wanted == "FILE":
                filters.append(FosVaultItem.kind.in_(("FILE", "DOCUMENT")))
            else:
                filters.append(FosVaultItem.kind == wanted)
        if category_id:
            filters.append(FosVaultItem.category_id == category_id)
        if q and q.strip():
            filters.append(func.lower(FosVaultItem.title).contains(q.strip().lower(), autoescape=True))
        if folder == "none":
            filters.append(FosVaultItem.folder_id.is_(None))
        elif folder:
            try:
                filters.append(FosVaultItem.folder_id == UUID(folder))
            except ValueError:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="folder must be an id or none")
        if scope == "FAMILY" and person:
            if person.upper() == "FAMILY":
                filters.append(FosVaultItem.for_party_type == "FAMILY")
            else:
                try:
                    filters.append(FosVaultItem.for_party_type == "MEMBER")
                    filters.append(FosVaultItem.for_user_id == UUID(person))
                except ValueError:
                    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="person must be a member id or FAMILY")

        total = (
            await self.pg_session.execute(select(func.count()).select_from(FosVaultItem).where(*filters))
        ).scalar_one()
        if sort == "recent":
            order = (FosVaultItem.created_at.desc(), FosVaultItem.id.desc())
        else:
            order = (
                FosVaultItem.category.is_(None),
                func.lower(FosVaultItem.category),
                func.lower(FosVaultItem.title),
                FosVaultItem.id,
            )
        rows = (
            await self.pg_session.execute(
                select(FosVaultItem)
                .where(*filters)
                .order_by(*order)
                .offset(pagination.offset)
                .limit(pagination.page_size)
            )
        ).scalars().all()
        return list(rows), total, pin_configured, is_head, password_count, document_count

    async def _category(self, category_id: UUID | None, *, user_id: UUID, item_scope: str, family_id: UUID | None, kind: str):
        return await CategoryService(self.pg_session).require_usable(
            category_id,
            user_id=user_id,
            scope=item_scope,
            family_id=family_id,
            category_type=self._category_type(kind),
        )

    async def create_item(self, user_id: UUID, req: VaultItemCreateRequest) -> FosVaultItem:
        errors = {}
        if not req.title or not req.title.strip():
            errors["title"] = "Title is required"

        kind_clean = (req.kind or "PASSWORD").upper().strip()
        if kind_clean not in {"PASSWORD", "FILE"}:
            errors["kind"] = "Kind must be 'PASSWORD' or 'FILE'"

        scope_clean = (req.scope or "FAMILY").upper().strip()
        if scope_clean not in {"FAMILY", "PERSONAL"}:
            errors["scope"] = "Scope must be 'FAMILY' or 'PERSONAL'"
        elif scope_clean == "FAMILY" and not req.family_id:
            errors["familyId"] = "family_id is required for FAMILY scope"

        if errors:
            raise _invalid(errors)

        if scope_clean == "FAMILY":
            is_member, _ = await self._check_family_membership(user_id, req.family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
            party_type = (req.for_party_type or "FAMILY").upper().strip()
            target_user_id = req.for_user_id if party_type == "MEMBER" else None
            family_id = req.family_id
        else:
            party_type = "SELF"
            target_user_id = user_id
            family_id = None

        cat = await self._category(
            req.category_id, user_id=user_id, item_scope=scope_clean, family_id=family_id, kind=kind_clean
        )
        await self._check_folder(req.folder_id, scope=scope_clean, family_id=family_id, user_id=user_id)

        item = FosVaultItem(
            scope=scope_clean,
            family_id=family_id,
            owner_user_id=user_id,
            kind=kind_clean,
            title=req.title.strip(),
            category=cat.name if cat else None,
            category_id=cat.id if cat else None,
            let_everyone_edit=req.let_everyone_edit if scope_clean == "FAMILY" else False,
            for_party_type=party_type,
            for_user_id=target_user_id,
            document_id=req.document_id,
            is_protected=req.is_protected,
            ciphertext=_encrypt_secret(req.secret) if req.secret else None,
            username_ciphertext=_encrypt_secret(req.username) if req.username else None,
            notes_ciphertext=_encrypt_secret(req.notes) if req.notes else None,
            folder_id=req.folder_id,
            file_key=req.file_key,
        )
        self.pg_session.add(item)
        await self.pg_session.commit()
        await self.pg_session.refresh(item)
        return item

    async def _get_editable(self, user_id: UUID, item_id: UUID) -> Tuple[FosVaultItem, bool]:
        """Returns (item, is_head)."""
        item = await self.pg_session.get(FosVaultItem, item_id)
        if not item:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
        is_head = False
        if item.scope == "FAMILY":
            is_member, is_head = await self._check_family_membership(user_id, item.family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
        if not await self.can_edit(user_id, item, is_head=is_head):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the person who added this or a family head can change it",
            )
        return item, is_head

    async def update_item(self, user_id: UUID, item_id: UUID, req: VaultItemUpdateRequest) -> FosVaultItem:
        item, is_head = await self._get_editable(user_id, item_id)
        sent = req.model_fields_set
        if req.title is not None:
            item.title = req.title.strip()
        if "category_id" in sent:
            cat = await self._category(
                req.category_id, user_id=user_id, item_scope=item.scope, family_id=item.family_id, kind=item.kind
            )
            item.category_id = cat.id if cat else None
            item.category = cat.name if cat else None
        if item.scope == "FAMILY" and req.for_party_type is not None:
            item.for_party_type = req.for_party_type.upper()
            item.for_user_id = req.for_user_id if item.for_party_type == "MEMBER" else None
        if req.document_id is not None:
            item.document_id = req.document_id
        if req.is_protected is not None:
            item.is_protected = req.is_protected
        if req.secret is not None:
            item.ciphertext = _encrypt_secret(req.secret) if req.secret else None
        if "username" in sent:
            item.username_ciphertext = _encrypt_secret(req.username) if req.username else None
        if "notes" in sent:
            item.notes_ciphertext = _encrypt_secret(req.notes) if req.notes else None
        if "folder_id" in sent:
            await self._check_folder(req.folder_id, scope=item.scope, family_id=item.family_id, user_id=user_id)
            item.folder_id = req.folder_id
        if (
            req.let_everyone_edit is not None
            and item.scope == "FAMILY"
            and req.let_everyone_edit != item.let_everyone_edit
        ):
            if user_id != item.owner_user_id and not is_head:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only the person who added this or a family head can change who may edit",
                )
            item.let_everyone_edit = req.let_everyone_edit
        await self.pg_session.commit()
        await self.pg_session.refresh(item)
        return item

    async def delete_item(self, user_id: UUID, item_id: UUID) -> None:
        item, _ = await self._get_editable(user_id, item_id)
        await self.pg_session.delete(item)
        await self.pg_session.commit()

    async def _check_folder(self, folder_id: UUID | None, *, scope: str, family_id: UUID | None, user_id: UUID) -> None:
        if folder_id is None:
            return
        folder = await self.pg_session.get(FosVaultFolder, folder_id)
        same = folder is not None and folder.scope == scope and (
            (scope == "FAMILY" and folder.family_id == family_id)
            or (scope == "PERSONAL" and folder.owner_user_id == user_id)
        )
        if not same:
            raise _invalid({"folderId": "That folder is not in this vault"})

    async def _folder_can_edit(self, user_id: UUID, folder: FosVaultFolder) -> bool:
        if folder.scope == "PERSONAL":
            return folder.owner_user_id == user_id
        is_member, is_head = await self._check_family_membership(user_id, folder.family_id)
        return bool(is_member and (folder.owner_user_id == user_id or is_head))

    async def list_folders(self, user_id: UUID, scope: str, family_id: Optional[UUID]) -> list[tuple[FosVaultFolder, int, int, bool]]:
        scope = (scope or "FAMILY").upper()
        if scope == "FAMILY":
            if not family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, is_head = await self._check_family_membership(user_id, family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
            filters = [FosVaultFolder.scope == "FAMILY", FosVaultFolder.family_id == family_id]
        else:
            is_head = False
            filters = [FosVaultFolder.scope == "PERSONAL", FosVaultFolder.owner_user_id == user_id]
        folders = (
            await self.pg_session.execute(select(FosVaultFolder).where(*filters).order_by(func.lower(FosVaultFolder.name)))
        ).scalars().all()
        ids = [folder.id for folder in folders]
        counts: dict = {}
        if ids:
            rows = (
                await self.pg_session.execute(
                    select(FosVaultItem.folder_id, FosVaultItem.kind, func.count())
                    .where(FosVaultItem.folder_id.in_(ids))
                    .group_by(FosVaultItem.folder_id, FosVaultItem.kind)
                )
            ).all()
            for folder_id, kind, amount in rows:
                bucket = counts.setdefault(folder_id, {"PASSWORD": 0, "FILE": 0})
                if kind == "PASSWORD":
                    bucket["PASSWORD"] += int(amount)
                else:
                    bucket["FILE"] += int(amount)
        result = []
        for folder in folders:
            bucket = counts.get(folder.id, {"PASSWORD": 0, "FILE": 0})
            can_edit = folder.owner_user_id == user_id or (scope == "FAMILY" and is_head) or scope == "PERSONAL"
            if scope == "PERSONAL":
                can_edit = folder.owner_user_id == user_id
            result.append((folder, bucket["PASSWORD"], bucket["FILE"], can_edit))
        return result

    async def _save_folder(self, folder: FosVaultFolder) -> FosVaultFolder:
        # Read these before the commit: after a rollback the folder can no longer be read.
        name, scope = folder.name, folder.scope
        try:
            await self.pg_session.commit()
        except IntegrityError as exc:
            await self.pg_session.rollback()
            reason = str(exc.orig)
            if any(index in reason for index in _FOLDER_NAME_INDEXES):
                where = "This family" if scope == "FAMILY" else "Your personal vault"
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f'{where} already has a folder named "{name}".',
                )
            logger.error("Vault folder save failed: %s", reason)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="The folder could not be saved. Please try again.",
            )
        await self.pg_session.refresh(folder)
        return folder

    async def create_folder(self, user_id: UUID, req: VaultFolderCreateRequest) -> FosVaultFolder:
        scope = (req.scope or "FAMILY").upper()
        name = req.name.strip()
        if scope == "FAMILY":
            if not req.family_id:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="family_id required")
            is_member, _ = await self._check_family_membership(user_id, req.family_id)
            if not is_member:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
            party = (req.for_party_type or "FAMILY").upper()
            target = req.for_user_id if party == "MEMBER" else None
            if party == "MEMBER":
                if not target:
                    raise _invalid({"forUserId": "Pick a member"})
                member, _ = await self._check_family_membership(target, req.family_id)
                if not member:
                    raise _invalid({"forUserId": "That person is not in this family"})
            family_id = req.family_id
        else:
            party, target, family_id = "SELF", user_id, None
        folder = FosVaultFolder(
            scope=scope,
            family_id=family_id,
            owner_user_id=user_id,
            name=name,
            color=req.color,
            for_party_type=party,
            for_user_id=target,
        )
        self.pg_session.add(folder)
        return await self._save_folder(folder)

    async def update_folder(self, user_id: UUID, folder_id: UUID, req: VaultFolderUpdateRequest) -> FosVaultFolder:
        folder = await self.pg_session.get(FosVaultFolder, folder_id)
        if folder is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")
        if not await self._folder_can_edit(user_id, folder):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the person who made this folder or a family head can change it")
        sent = req.model_fields_set
        if req.name is not None:
            folder.name = req.name.strip()
        if req.color is not None:
            folder.color = req.color
        if folder.scope == "FAMILY" and ("for_party_type" in sent or "for_user_id" in sent):
            party = (req.for_party_type or folder.for_party_type).upper()
            target = req.for_user_id if party == "MEMBER" else None
            if party == "MEMBER":
                if not target:
                    raise _invalid({"forUserId": "Pick a member"})
                member, _ = await self._check_family_membership(target, folder.family_id)
                if not member:
                    raise _invalid({"forUserId": "That person is not in this family"})
            folder.for_party_type = party
            folder.for_user_id = target
        return await self._save_folder(folder)

    async def delete_folder(self, user_id: UUID, folder_id: UUID) -> None:
        folder = await self.pg_session.get(FosVaultFolder, folder_id)
        if folder is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")
        if not await self._folder_can_edit(user_id, folder):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the person who made this folder or a family head can change it")
        await self.pg_session.delete(folder)
        await self.pg_session.commit()
