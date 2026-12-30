"""Where files live: searching this computer's records, and writing them as a map."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import WatchedRoot
from app.db.session import get_db
from app.services import file_map, settings_file

router = APIRouter(prefix="/api/file-map", tags=["file map"])


class MapHit(Answer):
    name: str
    folder: str
    inside: str
    size_bytes: int
    drive: str | None
    drive_connected: bool | None
    drive_seen_at: datetime | None
    seen_at: datetime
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
