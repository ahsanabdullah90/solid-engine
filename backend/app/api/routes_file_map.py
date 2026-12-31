"""Where files live: searching this computer's records, and writing them as a map."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import WatchedRoot
from app.db.models_map import FileMap
from app.db.session import get_db
from app.services import file_map, file_map_import, settings_file

router = APIRouter(prefix="/api/file-map", tags=["file map"])


class MapHit(Answer):
    pc: str | None  # None: this computer
    as_of: datetime | None  # when the other computer's map was written
    name: str
    folder: str
    inside: str
    size_bytes: int
    drive: str | None
    drive_connected: bool | None
    drive_seen_at: datetime | None
    seen_at: datetime | None
    missing_since: datetime | None
    private: bool


class MapHits(Answer):
    hits: list[MapHit]
    more: bool


class MapExportRequest(BaseModel):
    folder: str = Field(min_length=1, max_length=1000)
    private_folder_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    private_files: bool = False


class MapLeftOut(Answer):
    private_folder: int = 0
    private_file: int = 0
    unsafe_name: int = 0
    over_limit: int = 0


class MapWritten(Answer):
    path: str
    files: int
    left_out: MapLeftOut


@router.get("/search", response_model=MapHits)
async def search_file_map(
    q: str = Query(min_length=2, max_length=200), db: AsyncSession = Depends(get_db)
) -> dict:
    """Which drive and folder a file was last seen in. No drive is asked."""
    return await file_map.search(db, q)


@router.post("/export", response_model=MapWritten)
async def export_file_map(payload: MapExportRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """Write one new map file into the folder. Refused where something uploads or watches it."""
    watched = list((await db.scalars(select(WatchedRoot))).all())
    try:
        folder = await asyncio.to_thread(settings_file.check_place, payload.folder, watched)
        return await file_map.export(
            db, folder, set(payload.private_folder_ids), payload.private_files
        )
    except settings_file.CannotWrite as exc:
        raise HTTPException(400, str(exc)) from exc


class ImportedMap(Answer):
    id: uuid.UUID
    pc: str
    written_at: datetime
    imported_at: datetime
    entries: int


class MapReading(Answer):
    state: str  # reading, done or failed
    pc: str
    message: str


class ImportedMaps(Answer):
    maps: list[ImportedMap]
    reading: MapReading | None


class MapUpload(Answer):
    started: bool
    ask: str | None = None  # "own_pc" or "replace": say yes and send it again
    question: str | None = None


@router.get("/maps", response_model=ImportedMaps)
async def list_maps(db: AsyncSession = Depends(get_db)) -> dict:
    reading = file_map_import.state()  # first: "done" means the commit is before the query
    maps = (await db.scalars(select(FileMap).order_by(FileMap.pc))).all()
    return {"maps": maps, "reading": reading}


@router.post("/maps", response_model=MapUpload)
async def read_map(
    file: UploadFile = File(...),
    replace: bool = Form(False),
    own_pc: bool = Form(False),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Read another computer's map, behind this request. Asks first where it has to."""
    if file_map_import.busy():
        raise HTTPException(409, "A map is being read. Wait until it is done.")
    if file.size is not None and file.size > file_map.MAX_UNPACKED:
        raise HTTPException(413, file_map_import.TOO_BIG)
    try:
        pc, written = await asyncio.to_thread(file_map_import.read_head, file.file)
        if ask := await file_map_import.question(db, pc, written, replace, own_pc):
            return {"started": False, "ask": ask[0], "question": ask[1]}
        await file_map_import.start(file.file, pc)
    except file_map_import.NotAMap as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"started": True}


@router.delete("/maps/{map_id}", status_code=204)
async def forget_map(map_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    """Removes the rows of one imported map. No file is touched."""
    kept = await db.get(FileMap, map_id)
    if kept is None:
        raise HTTPException(404, "That map is not here.")
    await db.delete(kept)
    await db.commit()
