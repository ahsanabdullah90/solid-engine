"""Using the backup of another computer, for an empty installation.

No route takes a free path: the server keeps the backup place the folder window returned, and
a folder or copy is named only from what is found in it now. The recovery key is typed once,
over the connection to this computer only, and is then read from the secret store.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import load_state, paths
from app.answer import Answer
from app.db.models import Asset, Category, Project, WatchedRoot
from app.db.models_rules import SmartRule
from app.db.seed import DEFAULT_PERSONAL_CATEGORIES
from app.db.session import get_db
from app.modules.backups import other_computer
from app.services import folder_picker, new_pc_steps
from app.services.local_runtime import data_root
from app.services.secret_store import SecretStoreError, read_secret

router = APIRouter(prefix="/api/new-computer", tags=["new computer"])
_picked: dict[str, Path] = {}  # "place": the backup place the person picked, until a restart


class FoundCopy(Answer):
    name: str
    made: datetime


class FoundBackup(Answer):
    folder: str
    computer: str
    copies: list[FoundCopy]  # readable without the key
    encrypted: bool  # the recovery key shows what else it holds


class NewComputerListing(Answer):
    place: str | None  # None: the person closed the folder window
    backups: list[FoundBackup]
    unreadable: int


class OpenedBackup(Answer):
    copies: list[FoundCopy]


class LoadResult(Answer):
    state: Literal["loaded", "failed", "went_back"]
    copy_name: str
    message: str


class NewComputerStatus(Answer):
    empty: bool  # no watched folder and no file: a copy can be loaded
    projects: int  # made here already, and set aside with the empty database
    categories: int
    rules: int
    loading: bool
    result: LoadResult | None
    fetched_copy: bool  # a copy taken out of a backup is still kept on this computer


class Opening(BaseModel):
    # No rule on either: a refused request is answered with what was sent, which holds the key.
    backup: str = ""  # a FoundBackup's folder name
    key: SecretStr = SecretStr("")


class Loading(BaseModel):
    backup: str = Field(max_length=255)  # a FoundBackup's folder name
    copy_name: str = Field(max_length=255)


def _fetched() -> list[Path]:
    folder = data_root() / new_pc_steps.FETCHED
    return [*folder.glob("*.dump"), *folder.glob("*.dump.sha256")]


async def _empty(db: AsyncSession) -> bool:
    return not (await db.scalar(select(WatchedRoot.id).limit(1))) and not (
        await db.scalar(select(Asset.id).limit(1))
    )


async def _require_empty(db: AsyncSession) -> None:
    if not await _empty(db):
        raise HTTPException(
            409,
            "This computer already has folders or files. A copy from another computer is only "
            "loaded into an empty installation.",
        )


@router.get("", response_model=NewComputerStatus)
async def status(db: AsyncSession = Depends(get_db)) -> dict:
    seeded = [name for name, _, _ in DEFAULT_PERSONAL_CATEGORIES]
    own = (
        select(func.count())
        .select_from(Category)
        .where(Category.parent_id.is_not(None) | Category.name.not_in(seeded))
    )
    found = new_pc_steps.result()
    if found and found["state"] == "going_back":
        found = None  # still under way: "loading" says so
    return {
        "empty": await _empty(db),
        "projects": await db.scalar(select(func.count()).select_from(Project)),
        "categories": await db.scalar(own),
        "rules": await db.scalar(select(func.count()).select_from(SmartRule)),
        "loading": load_state.waiting(),
        "result": found
        and {
            "state": found["state"],
            "copy_name": found["copy"],
            "message": found.get("message", ""),
        },
        "fetched_copy": bool(_fetched()),
    }


async def _listing() -> other_computer.Listing:
    if "place" not in _picked:
        raise HTTPException(409, "Choose the backup folder first.")
    try:
        return await asyncio.to_thread(other_computer.find_backups, _picked["place"])
    except other_computer.OtherBackupError as exc:
        raise HTTPException(409, str(exc)) from exc


async def _backup(folder: str) -> other_computer.Backup:
    for backup in (await _listing()).backups:
        if backup.folder == folder:
            return backup
    raise HTTPException(404, "There is no such backup in the chosen place.")


def _shown(copies: list[other_computer.Copy]) -> list[dict]:
    return [{"name": c.name, "made": c.made} for c in copies]


@router.post("/place", response_model=NewComputerListing)
async def choose_place(db: AsyncSession = Depends(get_db)) -> dict:
    """Open the folder window on this computer and list what the picked place holds."""
    await _require_empty(db)
    try:
        picked = await asyncio.to_thread(folder_picker.pick_folder)
    except folder_picker.PickerUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    if not picked:
        return {"place": None, "backups": [], "unreadable": 0}
    _picked["place"] = Path(picked)
    listing = await _listing()
    return {
        "place": picked,
        "unreadable": listing.unreadable,
        "backups": [
            {
                "folder": b.folder,
                "computer": b.computer,
                "copies": _shown(b.copies),
                "encrypted": b.repository is not None,
            }
            for b in listing.backups
        ],
    }


@router.post("/open", response_model=OpenedBackup)
async def open_backup(payload: Opening, db: AsyncSession = Depends(get_db)) -> dict:
    await _require_empty(db)
    if len(payload.key.get_secret_value()) > 200:
        raise HTTPException(409, "That is not a recovery key.")
    backup = await _backup(payload.backup)
    if backup.repository is None:
        raise HTTPException(404, "That backup is not encrypted.")
    try:
        copies = await asyncio.to_thread(
            other_computer.open_backup, backup.repository, payload.key.get_secret_value()
        )
    except other_computer.OtherBackupError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"copies": _shown(copies)}


def _from_repository(repository: str, name: str) -> Path:
    """Fetch a copy with the key that opened the backup, kept in the secret store."""
    try:
        key = read_secret(other_computer.OTHER_KEY_SECRET)
    except (SecretStoreError, OSError) as exc:
        raise other_computer.OtherBackupError("Type the recovery key again.") from exc
    if not key:
        raise other_computer.OtherBackupError("Type the recovery key first.")
    for copy in other_computer.open_backup(repository, key):
        if copy.name == name:
            return other_computer.fetch_copy(repository, key, copy)
    raise HTTPException(404, "There is no such copy in that backup.")


@router.post("/load", status_code=202)
async def load(payload: Loading, db: AsyncSession = Depends(get_db)) -> None:
    """Ask for the copy to be loaded and the app to be started again."""
    await _require_empty(db)
    if not os.environ.get("SOLID_STOP_FILE"):  # no supervisor to stop and start the parts
        raise HTTPException(409, "Close the app and start it with SolidEngine.bat, then try again.")
    backup = await _backup(payload.backup)
    plain = next((c for c in backup.copies if c.name == payload.copy_name), None)
    try:
        if plain:
            dump = Path(plain.path)
        elif backup.repository:
            dump = await asyncio.to_thread(_from_repository, backup.repository, payload.copy_name)
        else:
            raise HTTPException(404, "There is no such copy in that backup.")
    except other_computer.OtherBackupError as exc:
        raise HTTPException(409, str(exc)) from exc
    new_pc_steps.ask(dump, _picked["place"])
    paths.RESTART_FILE.parent.mkdir(parents=True, exist_ok=True)
    paths.RESTART_FILE.write_text("restart", encoding="utf-8")


@router.post("/remove-copy", status_code=204)
async def remove_copy() -> None:
    """Remove the copy fetched out of a backup. It is this app's own duplicate of a database
    copy: the original stays in the backup."""
    for file in _fetched():
        file.unlink(missing_ok=True)


@router.post("/dismiss", status_code=204)
async def dismiss() -> None:
    new_pc_steps.dismiss()
