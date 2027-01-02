"""Earlier readable copies of sealed files in the backup place, removed only after a yes.

It needs both the vault and the backups, so it lives with the entry points.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog
from app.db.models_vault import VaultBackend, VaultItem, VaultItemStatus
from app.db.session import get_db
from app.modules.backups import runner, sealed_copies
from app.modules.vault import personal_vault
from app.services.storage_places import get_backup_target

router = APIRouter(prefix="/api/vault/backup-copies", tags=["vault"])

REMOVE_STARTED = "SEALED_BACKUP_COPY_REMOVE_STARTED"
REMOVE_FAILED = "SEALED_BACKUP_COPY_REMOVE_FAILED"
REMOVED = "SEALED_BACKUP_COPY_REMOVED"


class BackupCopy(BaseModel):
    at: str
    kind: str
    sha256: str
    size_bytes: int
    same_content: bool


class SealedFileCopies(BaseModel):
    vault_item_id: str
    filename: str
    copies: list[BackupCopy]
    also_under: list[str]


class BackupCopies(BaseModel):
    problem: str | None
    files: list[SealedFileCopies]
    left_out: list[str]  # what was not looked for or is not offered, so "none" is not claimed


class ChosenCopy(BaseModel):
    vault_item_id: uuid.UUID
    at: str
    sha256: str


class RemoveCopies(BaseModel):
    copies: list[ChosenCopy] = Field(min_length=1, max_length=5000)


class KeptCopy(BaseModel):
    filename: str
    reason: str


class RemovedCopies(BaseModel):
    removed: int
    freed_bytes: int
    kept: list[KeptCopy]


def _unlocked() -> None:
    if not personal_vault.vault_session.is_unlocked():
        raise HTTPException(status_code=409, detail="Unlock the vault first.")


async def _place(db: AsyncSession) -> tuple[Path | None, str | None]:
    """This install's folder at the chosen place, or why nothing there can be touched."""
    target = await get_backup_target(db)
    if not target:
        return None, "No backup place is chosen."
    if runner.is_rclone_remote(target):
        return None, None  # no readable copy is ever sent to a cloud place
    install = await runner.get_install(db)
    if why := await runner.place_problem(db, target, install):
        return None, why
    return Path(runner.own_target(target, install)), None


def _sealed(item: VaultItem) -> sealed_copies.Sealed:
    return sealed_copies.Sealed(
        str(item.id),
        Path(item.original_path),
        Path(item.vault_path),
        item.plaintext_sha256,
        item.ciphertext_sha256,
    )


async def _items(db: AsyncSession) -> list[VaultItem]:
    query = select(VaultItem).where(VaultItem.status != VaultItemStatus.ERROR)
    return list(await db.scalars(query.order_by(VaultItem.sealed_at)))


def _left_out(
    folders: list[dict[str, Any]], item: VaultItem, sealed: sealed_copies.Sealed
) -> str | None:
    if item.backend == VaultBackend.AGE_CLI:
        return "sealed with an age key, which cannot be tried here, so no copy is offered."
    if not sealed_copies.covered(folders, sealed):
        return "its folder is not backed up now, so older copies of it were not looked for."
    if sealed_copies.there_again(sealed):
        return (
            "a file is at its old place again, so the copy at that place in the backup, and "
            "earlier versions with other content, are left alone."
        )
    return None


async def _same_content_elsewhere(db: AsyncSession, item: VaultItem) -> list[str]:
    query = select(Asset.filename).where(
        Asset.sha256 == item.plaintext_sha256,
        Asset.status.not_in((AssetStatus.ARCHIVED, AssetStatus.MISSING)),
        Asset.full_path != item.original_path,
    )
    return sorted(set(await db.scalars(query.limit(5))))


@router.get("", response_model=BackupCopies, dependencies=[Depends(_unlocked)])
async def list_backup_copies(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    own, problem = await _place(db)
    if own is None:
        return {"problem": problem, "files": [], "left_out": []}
    folders = await runner.collect_backup_folders(db)
    files = []
    left_out = []
    for item in await _items(db):
        sealed = _sealed(item)
        if why := await asyncio.to_thread(_left_out, folders, item, sealed):
            left_out.append(f"{item.original_filename}: {why}")
        if item.backend == VaultBackend.AGE_CLI:
            continue
        copies = await asyncio.to_thread(sealed_copies.find, own, folders, sealed)
        if not copies:
            continue
        files.append(
            {
                "vault_item_id": str(item.id),
                "filename": item.original_filename,
                "copies": [
                    {
                        "at": c.at,
                        "kind": c.kind,
                        "sha256": c.sha256,
                        "size_bytes": c.size,
                        "same_content": c.same_content(sealed),
                    }
                    for c in copies
                ],
                "also_under": await _same_content_elsewhere(db, item),
            }
        )
    return {"problem": None, "files": files, "left_out": left_out}


async def _why_kept(
    own: Path, folders: list[dict[str, Any]], item: VaultItem, passphrase: str
) -> str | None:
    """Why no readable copy of this file may go now; None when the sealed copy is safe."""
    try:
        await asyncio.to_thread(personal_vault.open_sealed_copy, item, passphrase)
    except (personal_vault.VaultError, personal_vault.VaultLockedError, OSError) as exc:
        return str(exc)
    if not await asyncio.to_thread(sealed_copies.sealed_copy_is_there, own, folders, _sealed(item)):
        return "The backup does not hold its sealed copy yet. Run a backup first."
    return None


def _entry(action: str, path: Path, item: VaultItem, copy: sealed_copies.Copy) -> AuditLog:
    return AuditLog(
        action_type=action,
        source_path=str(path),
        sha256_before=copy.sha256,
        details={
            "vault_item_id": str(item.id),
            "filename": item.original_filename,
            "freed_bytes": copy.size,
            "requested_by_owner": True,
        },
        reversible=False,
    )


@router.post("/remove", response_model=RemovedCopies, dependencies=[Depends(_unlocked)])
async def remove_backup_copies(
    payload: RemoveCopies, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """Permanently delete the chosen copies. Everything is looked up and checked again first, and
    each delete is recorded before it happens and after."""
    try:
        passphrase = personal_vault.vault_session.get_passphrase()
    except personal_vault.VaultLockedError as exc:
        raise HTTPException(status_code=409, detail="Unlock the vault first.") from exc
    wanted: dict[uuid.UUID, set[tuple[str, str]]] = {}
    for chosen in payload.copies:
        wanted.setdefault(chosen.vault_item_id, set()).add((chosen.at, chosen.sha256))
    removed, freed, kept = 0, 0, []
    try:
        async with (
            runner.backup_run_slot()
        ):  # no backup and no restore test reads the place meanwhile
            items = {item.id: item for item in await _items(db)}
            folders = await runner.collect_backup_folders(db)
            for item_id, chosen_here in wanted.items():
                item = items.get(item_id)
                if item is None:
                    kept.append({"filename": str(item_id), "reason": "It is not sealed."})
                    continue
                name = item.original_filename
                own, problem = await _place(db)
                why: str | None = problem or "There is nothing to remove at this place."
                if own is not None:
                    why = await _why_kept(own, folders, item, passphrase)
                if own is None or why:
                    kept.append({"filename": name, "reason": why or ""})
                    continue
                found = await asyncio.to_thread(sealed_copies.find, own, folders, _sealed(item))
                matching = [c for c in found if (c.at, c.sha256) in chosen_here]
                if len(matching) < len(chosen_here):
                    reason = "A copy changed or is not offered any more. Look at the list again."
                    kept.append({"filename": name, "reason": reason})
                for copy in matching:
                    path = own / copy.at
                    db.add(_entry(REMOVE_STARTED, path, item, copy))
                    await db.commit()
                    try:
                        await asyncio.to_thread(sealed_copies.remove, own, copy)
                    except OSError:
                        db.add(_entry(REMOVE_FAILED, path, item, copy))
                        await db.commit()
                        reason = "A copy could not be deleted; it may be open in another program."
                        kept.append({"filename": name, "reason": reason})
                        continue
                    db.add(_entry(REMOVED, path, item, copy))
                    await db.commit()
                    removed, freed = removed + 1, freed + copy.size
    except runner.BackupBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"removed": removed, "freed_bytes": freed, "kept": kept}
