"""FastAPI router for the Encrypted Personal Vault drop-in module.

Endpoints:
- GET  /api/vault/status
- POST /api/vault/unlock
- POST /api/vault/lock
- GET  /api/vault/items
- GET  /api/vault/candidates
- POST /api/vault/seal
- POST /api/vault/unseal/{vault_item_id}
- GET  /api/vault/verify/{vault_item_id}
"""

from __future__ import annotations

import asyncio
import hmac
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.config import settings
from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    LinkTargetType,
    WatchedRoot,
)
from app.db.models_vault import VaultBackend, VaultItem, VaultItemStatus
from app.db.session import get_db
from app.modules.vault.personal_vault import (
    VaultError,
    VaultIntegrityError,
    VaultLockedError,
    check_sealed_copy,
    compute_file_sha256,
    opens_with,
    readable_original_status,
    readable_original_to_remove,
    readable_temp,
    remove_readable_original,
    replaced_file_place,
    resolve_non_clobber_path,
    seal_copy_on_disk,
    seal_temp,
    sealed_place,
    set_original_aside,
    set_replaced_aside,
    unseal_path_on_disk,
    vault_session,
)
from app.services import job_queue
from app.services.executor import (
    close_unmoved,
    record_replaced,
    record_seal,
    record_unseal,
    restate,
    write_down,
)
from app.services.folder_guard import in_own_folder, protected_places
from app.services.forget import bring_back
from app.services.hashing import openable_path
from app.services.privacy import private_folders, under_folders
from app.services.storage_places import cloud_folder_name, full_path, is_inside

router = APIRouter(prefix="/api/vault", tags=["Encrypted Personal Vault"])

# Each sealed file has its own key to derive, so only the newest are tried.
PASSPHRASE_TRIES = 5


# --- Request / Response Schemas ---


class UnlockRequest(BaseModel):
    passphrase: str = Field(..., min_length=8, description="RAM-only vault passphrase")
    ttl_seconds: int = Field(default=900, ge=60, le=7200)


class SealAssetRequest(BaseModel):
    asset_id: uuid.UUID
    backend: VaultBackend = VaultBackend.AES_256_GCM
    quarantine_original: bool = True  # kept for older clients; originals always go to quarantine
    shred_original: bool = False  # removed feature: any truthy value is rejected with 422
    # Asked for when the passphrase opens none of the sealed files.
    passphrase_again: str | None = None
    confirm_token: str | None = None  # removed feature: any value is rejected with 422


class UnsealRequest(BaseModel):
    target_path: str | None = None
    overwrite: bool = False
    confirm_synced: bool = False  # said yes to opening it into a folder a cloud drive uploads


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _vault_dir_name() -> str:
    return settings.vault_dir_name


# --- Answers ---


class VaultLocked(Answer):
    unlocked: bool
    seconds_remaining: int


class VaultUnlocked(VaultLocked):
    age_cli_available: bool


class VaultUnlockResult(VaultUnlocked):
    # Of the sealed files that could be looked at, how many this passphrase opens.
    opened: int
    tried: int
    # Only the newest ones were tried: there are more.
    newest_only: bool


class VaultStatus(VaultUnlocked):
    default_backend: str
    # A readable copy of a sealed file is, or may be, still on disk. Told only when asked, because
    # it looks at the disk. Said even while locked, without names.
    readable_copies: bool | None = None
    # How much is sealed is told only while the vault is unlocked.
    sealed_count: int | None = None
    protected_bytes: int | None = None


class VaultItemRow(Answer):
    id: str
    asset_id: str | None
    original_filename: str
    original_path: str
    vault_path: str
    quarantined_original_path: str | None
    original_size_bytes: int
    encrypted_size_bytes: int
    plaintext_sha256: str
    backend: str
    status: str
    sealed_at: str
    last_decrypted_at: str | None
    last_verified_at: str | None


class VaultCandidateRow(Answer):
    asset_id: str
    filename: str
    abs_path: str
    size_bytes: int
    mime_type: str | None
    root_label: str
    local_only: bool


class SealResult(Answer):
    vault_item_id: str
    vault_path: str
    quarantined_original_path: str
    plaintext_sha256: str
    encrypted_size_bytes: int
    backend: str


class UnsealResult(Answer):
    plaintext_sha256: str
    restored_size_bytes: int
    restored_path: str


class ReadableCopy(Answer):
    vault_item_id: str
    filename: str
    size_bytes: int
    exists: bool
    age_days: int
    hold_days: int
    days_left: int
    ready: bool
    note: str | None


class ReadableCopies(Answer):
    hold_days: int
    items: list[ReadableCopy]


class RemovedCopy(Answer):
    vault_item_id: str
    removed: bool
    freed_bytes: int


class VerifyResult(Answer):
    """A sealed file that is missing answers only `verified` and `reason`."""

    verified: bool
    reason: str | None = None
    vault_item_id: str | None = None
    expected_ciphertext_sha256: str | None = None
    actual_ciphertext_sha256: str | None = None


def _any_may_be_there(paths: list[str]) -> bool:
    """Whether one of these files is there, or cannot be looked at. A refused read must not stop
    the status, or the vault could not be unlocked."""
    for path in paths:
        try:
            if Path(path).is_file():
                return True
        except OSError:
            return True
    return False


async def _newest_sealed(db: AsyncSession) -> tuple[list[str], bool]:
    """The newest AES sealed files, and whether there are more than these."""
    rows = list(
        await db.scalars(
            select(VaultItem.vault_path)
            .where(VaultItem.backend == VaultBackend.AES_256_GCM)
            .order_by(VaultItem.sealed_at.desc())
            .limit(PASSPHRASE_TRIES + 1)
        )
    )
    return rows[:PASSPHRASE_TRIES], len(rows) > PASSPHRASE_TRIES


async def _opens(paths: list[str], passphrase: str) -> list[bool | None]:
    return await asyncio.to_thread(lambda: [opens_with(Path(p), passphrase) for p in paths])


async def _check_before_sealing(db: AsyncSession, passphrase: str, again: str | None) -> None:
    """Sealing needs a passphrase that opens a sealed file, or one typed the same twice."""
    if vault_session.is_proven(passphrase):
        return
    if again is not None:
        if not hmac.compare_digest(again.encode("utf-8"), passphrase.encode("utf-8")):
            raise HTTPException(
                status_code=409, detail="The two passphrases are not the same. Nothing was sealed."
            )
    else:
        paths, more = await _newest_sealed(db)
        found = await _opens(paths, passphrase)
        if not any(found):
            raise HTTPException(status_code=428, detail=_type_it_again(found, more))
    vault_session.mark_proven(passphrase)


def _type_it_again(found: list[bool | None], more: bool) -> str:
    tried = len(found) - found.count(None)
    if tried:
        which = f"the newest {tried}" if more else f"your {tried}"
        return (
            f"This passphrase opens none of {which} sealed file(s). "
            "If it is meant to be a new one, type it again."
        )
    nothing = "None of your sealed files can be looked at" if found else "Nothing is sealed yet"
    return f"{nothing}, so this passphrase cannot be checked. Type it again."


async def _unlocked() -> None:
    """Lists that name files are answered only while the vault is unlocked."""
    if not vault_session.is_unlocked():
        raise HTTPException(status_code=409, detail="Unlock the vault first.")


# --- Routes ---


@router.get("/status", response_model=VaultStatus, response_model_exclude_unset=True)
async def get_vault_status(
    readable_copies: bool = False, db: AsyncSession = Depends(get_db)
) -> dict:
    """`readable_copies=true` also looks for readable copies on disk. The sidebar asks often and
    leaves it out, so that it does not keep an external drive awake."""
    status = vault_session.status()
    answer = {
        "unlocked": status.unlocked,
        "seconds_remaining": status.seconds_remaining,
        "age_cli_available": status.age_cli_available,
        "default_backend": status.default_backend,
    }
    if readable_copies:
        copies = await db.scalars(
            select(VaultItem.quarantined_original_path).where(
                VaultItem.quarantined_original_path.is_not(None)
            )
        )
        paths = [p for p in copies if p]
        answer["readable_copies"] = await asyncio.to_thread(_any_may_be_there, paths)
    if status.unlocked:
        sealed = await db.execute(
            select(
                func.count(VaultItem.id),
                func.coalesce(func.sum(VaultItem.original_size_bytes), 0),
            ).where(VaultItem.status == VaultItemStatus.SEALED)
        )
        count, total_bytes = sealed.one()
        answer["sealed_count"] = int(count or 0)
        answer["protected_bytes"] = int(total_bytes or 0)
    return answer


@router.post("/unlock", response_model=VaultUnlockResult)
async def unlock_vault(payload: UnlockRequest, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        status = vault_session.unlock(payload.passphrase, payload.ttl_seconds)
    except VaultError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    paths, more = await _newest_sealed(db)
    found = await _opens(paths, payload.passphrase)
    if any(found):
        vault_session.mark_proven(payload.passphrase)
    return {
        "unlocked": status.unlocked,
        "seconds_remaining": status.seconds_remaining,
        "age_cli_available": status.age_cli_available,
        "opened": found.count(True),
        "tried": len(found) - found.count(None),
        "newest_only": more,
    }


@router.post("/lock", response_model=VaultLocked)
async def lock_vault() -> dict:
    status = vault_session.lock()
    return {"unlocked": status.unlocked, "seconds_remaining": 0}


@router.get("/items", response_model=list[VaultItemRow], dependencies=[Depends(_unlocked)])
async def list_vault_items(
    status: VaultItemStatus | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    stmt = select(VaultItem).order_by(VaultItem.sealed_at.desc()).limit(limit)
    if status is not None:
        stmt = stmt.where(VaultItem.status == status)
    rows = (await db.execute(stmt)).scalars().all()
    return [
        {
            "id": str(item.id),
            "asset_id": str(item.asset_id) if item.asset_id else None,
            "original_filename": item.original_filename,
            "original_path": item.original_path,
            "vault_path": item.vault_path,
            "quarantined_original_path": item.quarantined_original_path,
            "original_size_bytes": item.original_size_bytes,
            "encrypted_size_bytes": item.encrypted_size_bytes,
            "plaintext_sha256": item.plaintext_sha256,
            "backend": item.backend.value,
            "status": item.status.value,
            "sealed_at": item.sealed_at.isoformat(),
            "last_decrypted_at": item.last_decrypted_at.isoformat()
            if item.last_decrypted_at
            else None,
            "last_verified_at": item.last_verified_at.isoformat()
            if item.last_verified_at
            else None,
        }
        for item in rows
    ]


@router.get(
    "/candidates", response_model=list[VaultCandidateRow], dependencies=[Depends(_unlocked)]
)
async def list_vault_candidates(
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """Return sensitive Personal or `local_only` assets not yet sealed in the vault."""
    already_sealed = select(VaultItem.asset_id).where(
        VaultItem.asset_id.is_not(None),
        VaultItem.status == VaultItemStatus.SEALED,
    )

    sensitive_asset_ids = (
        select(AssetLink.asset_id)
        .join(Category, AssetLink.target_id == Category.id)
        .where(
            AssetLink.target_type == LinkTargetType.CATEGORY,
            Category.is_sensitive.is_(True),
        )
    )

    stmt = (
        select(Asset, WatchedRoot)
        .join(WatchedRoot, Asset.root_id == WatchedRoot.id)
        .where(
            Asset.status.in_([AssetStatus.INDEXED, AssetStatus.LINKED, AssetStatus.INBOX]),
            Asset.id.not_in(already_sealed),
            or_(
                WatchedRoot.local_only.is_(True),
                Asset.id.in_(sensitive_asset_ids),
                *under_folders(Asset.full_path, await private_folders(db)),
            ),
        )
        .order_by(Asset.size_bytes.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [
        {
            "asset_id": str(asset.id),
            "filename": asset.filename,
            "abs_path": asset.full_path,
            "size_bytes": asset.size_bytes,
            "mime_type": asset.mime_type,
            "root_label": root.name,
            "local_only": root.local_only,
        }
        for asset, root in rows
    ]


# One sealing at a time: a second click waits, then finds the file already sealed.
_seal_lock = asyncio.Lock()


@router.post("/seal", response_model=SealResult)
async def seal_asset(
    payload: SealAssetRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    async with _seal_lock:
        return await _seal(payload, db)


async def _seal(payload: SealAssetRequest, db: AsyncSession) -> dict:
    if payload.shred_original or payload.confirm_token:
        raise HTTPException(
            status_code=422, detail="Shredding was removed; originals go to quarantine."
        )
    asset = await db.get(Asset, payload.asset_id, populate_existing=True)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found.")
    # A file restored from the vault keeps ARCHIVED and is there again, so it can be sealed anew.
    if asset.status == AssetStatus.ARCHIVED and not openable_path(asset.full_path).is_file():
        raise HTTPException(status_code=409, detail="This file is already sealed in the vault.")

    root = await db.get(WatchedRoot, asset.root_id)
    if root is None:
        raise HTTPException(status_code=404, detail="WatchedRoot for asset not found.")

    source_path = Path(asset.full_path).resolve()
    root_path = Path(root.root_path).resolve()
    try:
        source_path.relative_to(root_path)
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail="Refusing to seal file outside its registered WatchedRoot.",
        ) from exc

    passphrase: str | None = None
    if payload.backend == VaultBackend.AES_256_GCM:
        try:
            passphrase = vault_session.get_passphrase()
        except VaultLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        await _check_before_sealing(db, passphrase, payload.passphrase_again)

    # Written down before the sealed copy is, so a cut's half-written one can be removed.
    item_id = uuid.uuid4()
    sealed = sealed_place(root_path, _vault_dir_name(), payload.backend.value, item_id)
    entry = await write_down(
        db,
        "VAULT_SEAL_COPY",
        source_path,
        sealed,
        None,
        {"asset_id": str(asset.id), "temp_path": str(seal_temp(sealed))},
    )
    try:
        result = seal_copy_on_disk(
            source_path=source_path,
            root_path=root_path,
            backend=payload.backend.value,
            passphrase=passphrase,
            age_recipient=settings.age_recipient,
            vault_dir_name=_vault_dir_name(),
            quarantine_dir_name=settings.quarantine_dir_name,
            item_id=item_id,
        )
    except VaultLockedError as exc:
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except (VaultError, VaultIntegrityError) as exc:
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Written down before the original moves, so a start after a cut knows about the sealed copy.
    quarantined = Path(result["quarantined_original_path"])
    await restate(
        db,
        entry,
        "VAULT_SEAL",
        result["vault_path"],
        result["plaintext_sha256"],
        {
            "asset_id": str(asset.id),
            "vault_item_id": str(result["vault_item_id"]),
            "quarantined_original_path": str(quarantined),
            "backend": payload.backend.value,
            "original_filename": asset.filename,
            "original_size_bytes": result["original_size_bytes"],
            "encrypted_size_bytes": result["encrypted_size_bytes"],
            "ciphertext_sha256": result["ciphertext_sha256"],
            "crypto_metadata": {
                "kdf": result.get("kdf"),
                "chunks": result.get("chunks"),
                "recipient_prefix": result.get("recipient_prefix"),
            },
        },
    )
    try:
        set_original_aside(source_path, quarantined, result["plaintext_sha256"])
    except (VaultError, VaultIntegrityError) as exc:
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    vault_item = await record_seal(db, entry)
    await db.commit()

    return {
        "vault_item_id": str(vault_item.id),
        "vault_path": vault_item.vault_path,
        "quarantined_original_path": vault_item.quarantined_original_path,
        "plaintext_sha256": vault_item.plaintext_sha256,
        "encrypted_size_bytes": vault_item.encrypted_size_bytes,
        "backend": vault_item.backend.value,
    }


async def _replace(db: AsyncSession, item: VaultItem, target: Path, written: Path) -> None:
    """Set the file in the way aside, written down first, and put the restored one in its place."""
    sha = compute_file_sha256(target)
    quarantined = replaced_file_place(target)
    entry = await write_down(
        db,
        "VAULT_REPLACE",
        target,
        quarantined,
        sha,
        {"vault_item_id": str(item.id), "restored_path": str(written)},
    )
    try:
        set_replaced_aside(target, quarantined, written)
    except VaultIntegrityError as exc:
        if quarantined.exists():  # the old file did move; the restored one is at `written`
            record_replaced(db, entry, item.plaintext_sha256)
            await db.commit()
        else:
            await close_unmoved(db, entry, str(exc))
        raise
    record_replaced(db, entry, item.plaintext_sha256)


async def _asked_target(db: AsyncSession, req: UnsealRequest) -> Path:
    """A place given for the opened file. It is plain text there: not inside the app, its data
    or the backup place, and a folder a cloud drive uploads only after a clear yes."""
    target = full_path(req.target_path or "")
    if target is None:
        raise HTTPException(status_code=422, detail="Give the full path for the opened file.")
    places = await protected_places(db)
    if in_own_folder(target.parent) or any(is_inside(target.parent, place) for place in places):
        raise HTTPException(
            status_code=422,
            detail="Choose another folder: not inside the app, its database, its models or the "
            "backup place.",
        )
    drive = await asyncio.to_thread(cloud_folder_name, target.parent)
    if drive and not req.confirm_synced:
        raise HTTPException(
            status_code=409,
            detail=f"That folder is uploaded by {drive}, so the opened file would be uploaded "
            "too. Confirm to open it there anyway.",
        )
    return target


async def _record_of_opened(
    db: AsyncSession, item: VaultItem, entry: AuditLog, dest: Path
) -> Asset | None:
    """Give the opened file a record of its own, owned by the sealed file's folder.

    The entry names the record that holds it. Returns the record if one was made here.
    """
    sealed = await db.get(Asset, item.asset_id) if item.asset_id else None
    full_path = str(dest.resolve())
    if sealed is not None and Path(full_path) == Path(sealed.full_path):
        return None  # back in its place: the record it has holds it
    there = await db.scalar(select(Asset).where(Asset.full_path == full_path))
    owner = sealed.root_id if sealed else await _folder_for(db, Path(item.original_path), dest)
    made = None
    if there is None and owner is not None:
        there = made = Asset(
            root_id=owner,
            full_path=full_path,
            filename=dest.name,
            ext=dest.suffix.lower(),
            size_bytes=item.original_size_bytes,
            sha256=item.plaintext_sha256,
            status=AssetStatus.NEW,
            private_found=True,
        )
        db.add(made)
        await db.flush()
    if there is not None:
        entry.details = {**entry.details, "opened_asset_id": str(there.id)}
    await db.commit()
    return made


async def _folder_for(db: AsyncSession, original: Path, dest: Path) -> uuid.UUID | None:
    """The watched folder for a sealed file whose own record is gone; a private one first."""
    roots = list(await db.scalars(select(WatchedRoot)))
    for path in (original, dest):
        holding = [r for r in roots if path.is_relative_to(r.root_path)]
        if holding:
            return max(holding, key=lambda r: (r.local_only, len(r.root_path))).id
    return None


async def _follow_opened(db: AsyncSession, entry: AuditLog, made: Asset, target: Path) -> None:
    """The opened file took the place of another: the record at that place holds it now."""
    full_path = str(target.resolve())
    there = await db.scalar(select(Asset).where(Asset.full_path == full_path))
    if there is None:
        made.full_path = full_path
        made.filename = target.name
    elif there.id != made.id:
        entry.details = {**entry.details, "opened_asset_id": str(there.id)}
        await db.delete(made)  # made a moment ago for a name the file no longer has
    await db.commit()


async def _forget_unwritten(db: AsyncSession, made: Asset | None) -> None:
    """Nothing was written, so the record made for it names no file."""
    if made is not None:
        await db.delete(made)
        await db.commit()


@router.post("/unseal/{vault_item_id}", response_model=UnsealResult)
async def unseal_vault_item(
    vault_item_id: uuid.UUID,
    payload: UnsealRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    item = await db.get(VaultItem, vault_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Vault item not found.")

    passphrase: str | None = None
    if item.backend == VaultBackend.AES_256_GCM:
        try:
            passphrase = vault_session.get_passphrase()
        except VaultLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc

    req = payload or UnsealRequest()
    if req.target_path:
        target = await _asked_target(db, req)
    else:
        target = Path(item.original_path)

    dest = resolve_non_clobber_path(target)
    temp = readable_temp(dest)
    # Written down first: a cut must not leave a readable part of the file lying there.
    entry = await write_down(
        db,
        "VAULT_UNSEAL",
        item.vault_path,
        dest,
        item.ciphertext_sha256,
        {
            "asset_id": str(item.asset_id) if item.asset_id else None,
            "vault_item_id": str(item.id),
            "plaintext_sha256": item.plaintext_sha256,
            "temp_path": str(temp),
        },
    )
    # Its record is there before the file is: held from the first moment it can be listed.
    opened = await _record_of_opened(db, item, entry, dest)
    try:
        restored = unseal_path_on_disk(
            vault_path=Path(item.vault_path),
            target_path=dest,
            backend=item.backend.value,
            passphrase=passphrase,
            age_identity_file=settings.age_identity_file,
            expected_plaintext_sha256=item.plaintext_sha256,
            temp=temp,
        )
        written = Path(restored["restored_path"])
        record_unseal(entry, item, written, restored["plaintext_sha256"])
        await db.commit()  # a readable copy is out: said at once, whatever happens next
        if req.overwrite and written != target:
            await _replace(db, item, target, written)
            restored["restored_path"] = str(target)
            entry.dest_path = str(target)
            if opened is not None:
                await _follow_opened(db, entry, opened, target)
    except VaultLockedError as exc:
        await _forget_unwritten(db, opened)
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    except VaultIntegrityError as exc:
        await _forget_unwritten(db, opened)
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except VaultError as exc:
        await _forget_unwritten(db, opened)
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await db.commit()
    asset = await db.get(Asset, item.asset_id) if item.asset_id else None
    if asset is not None and Path(restored["restored_path"]) == Path(asset.full_path):
        bring_back(asset)
        await db.commit()
        # As a file that has just arrived: its folder's level decides whether it is read.
        await job_queue.enqueue("ingest_file_job", str(asset.root_id), asset.full_path)
    return restored


@router.get("/readable-originals", response_model=ReadableCopies, dependencies=[Depends(_unlocked)])
async def readable_originals(db: AsyncSession = Depends(get_db)) -> dict:
    """Readable quarantine copies of sealed files, and whether the hold is over."""
    items = (
        await db.scalars(select(VaultItem).where(VaultItem.quarantined_original_path.is_not(None)))
    ).all()
    now, hold = _utcnow(), settings.vault_original_hold_days
    rows = [readable_original_status(i, now, hold) for i in items]
    return {"hold_days": hold, "items": [r for r in rows if r["exists"]]}


@router.post("/readable-originals/{vault_item_id}/remove", response_model=RemovedCopy)
async def remove_readable_original_route(
    vault_item_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    """Permanently remove the readable copy, only after the hold and only when the owner asks.

    The sealed copy is checked first. The delete is recorded before it happens and after.
    """
    item = await db.get(VaultItem, vault_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Vault item not found.")
    now, hold = _utcnow(), settings.vault_original_hold_days
    try:
        passphrase = vault_session.get_passphrase()
    except VaultLockedError:
        passphrase = None  # an age item needs none; check_sealed_copy refuses the others
    try:
        path, size = readable_original_to_remove(item, now, hold)
        await asyncio.to_thread(check_sealed_copy, item, passphrase)
    except (VaultError, VaultLockedError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    def record(action: str) -> AuditLog:
        return AuditLog(
            action_type=action,
            source_path=str(path),
            dest_path=None,
            sha256_before=item.plaintext_sha256,
            sha256_after=None,
            details={
                "vault_item_id": str(item.id),
                "filename": item.original_filename,
                "freed_bytes": size,
                "requested_by_owner": True,
            },
            reversible=False,
        )

    db.add(record("PURGE_STARTED"))
    await db.commit()
    try:
        remove_readable_original(item, now, hold)
    except (VaultError, OSError) as exc:
        db.add(record("PURGE_FAILED"))
        await db.commit()
        raise HTTPException(
            status_code=409,
            detail="The readable copy could not be removed; it may be open in another program.",
        ) from exc
    db.add(record("PERMANENT_PURGE"))
    item.quarantined_original_path = None
    await db.commit()
    return {"vault_item_id": str(item.id), "removed": True, "freed_bytes": size}


@router.get(
    "/verify/{vault_item_id}", response_model=VerifyResult, response_model_exclude_unset=True
)
async def verify_vault_item(
    vault_item_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Verify ciphertext SHA-256 on disk without decrypting plaintext."""
    item = await db.get(VaultItem, vault_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Vault item not found.")

    vault_path = Path(item.vault_path)
    if not vault_path.is_file():
        item.status = VaultItemStatus.ERROR
        await db.commit()
        return {"verified": False, "reason": "Vault file missing on disk."}

    actual_sha = compute_file_sha256(vault_path)
    ok = hmac.compare_digest(actual_sha, item.ciphertext_sha256)
    if ok:
        item.last_verified_at = _utcnow()
    else:
        item.status = VaultItemStatus.ERROR
    await db.commit()

    return {
        "verified": ok,
        "vault_item_id": str(item.id),
        "expected_ciphertext_sha256": item.ciphertext_sha256,
        "actual_ciphertext_sha256": actual_sha,
    }
