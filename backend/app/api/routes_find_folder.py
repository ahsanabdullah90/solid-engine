"""Find a watched folder of another computer on this one. Looking changes nothing."""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.session import get_db
from app.services import find_folder
from app.services.folder_guard import protected_places, unsafe_folder_reason
from app.services.storage_places import full_path

router = APIRouter(prefix="/api/roots", tags=["find folder"])


class FolderToFind(Answer):
    root_id: str
    name: str
    old_path: str


class Looked(BaseModel):
    path: str = Field(min_length=1, max_length=1024)


class Seen(Looked):
    """The numbers the person was shown and said yes to."""

    matched: int = Field(ge=0)
    changed: int = Field(ge=0)
    missing: int = Field(ge=0)
    new: int = Field(ge=0)
    checked: int = Field(ge=0)
    checked_same: int = Field(ge=0)
    online: int = Field(ge=0)
    other_marker: bool


class FolderMatch(Answer):
    path: str
    matched: int
    changed: int
    missing: int
    new: int
    checked: int
    checked_same: int
    online: int
    other_marker: bool
    enough: bool


class FoundAgain(Answer):
    root_id: str
    new_path: str
    files_updated: int


async def _safe(db: AsyncSession, path: str) -> Path:
    folder = full_path(path)
    if folder is None:
        raise HTTPException(status_code=422, detail="Give the folder's full path.")
    reason = unsafe_folder_reason(folder, await protected_places(db))
    if reason:
        raise HTTPException(status_code=422, detail=f"Choose another folder: {reason}.")
    return folder


@router.get("/to-find", response_model=list[FolderToFind])
async def to_find(db: AsyncSession = Depends(get_db)) -> list[dict]:
    return [
        {"root_id": str(root.id), "name": root.name, "old_path": root.root_path}
        for root in await find_folder.folders_to_find(db)
    ]


@router.post("/{root_id}/find/look", response_model=FolderMatch)
async def look(root_id: uuid.UUID, payload: Looked, db: AsyncSession = Depends(get_db)) -> dict:
    folder = await _safe(db, payload.path)
    try:
        match = await find_folder.look(db, root_id, folder)
    except find_folder.FindFolderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"path": str(folder), **vars(match), "enough": match.enough}


@router.post("/{root_id}/find", response_model=FoundAgain)
async def take_up(root_id: uuid.UUID, payload: Seen, db: AsyncSession = Depends(get_db)) -> dict:
    folder = await _safe(db, payload.path)
    seen = find_folder.Match(**payload.model_dump(exclude={"path"}))
    try:
        return await find_folder.take_up(db, root_id, folder, seen)
    except find_folder.FindFolderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
