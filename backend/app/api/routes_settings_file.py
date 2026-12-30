"""Write this computer's setup to a file (services/settings_file.py)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import WatchedRoot
from app.db.session import get_db
from app.modules.rules import files
from app.services import settings_file

router = APIRouter(prefix="/api/settings-file", tags=["settings file"])


class SettingsFileRequest(BaseModel):
    folder: str = Field(min_length=1, max_length=1000)


class SettingsNote(Answer):
    name: str
    reason: str


class SettingsFileWritten(Answer):
    path: str
    left_out: list[SettingsNote]


@router.post("", response_model=SettingsFileWritten)
async def write_settings_file(
    payload: SettingsFileRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Write one new file into the folder. Refused where something uploads or watches it."""
    watched = list((await db.scalars(select(WatchedRoot))).all())
    try:
        folder = await asyncio.to_thread(settings_file.check_place, payload.folder, watched)
        rules = await files.export_rules(db)
        content, left_out = await settings_file.build(db, rules["file"]["rules"])
        path = await asyncio.to_thread(settings_file.write, folder, content)
    except settings_file.CannotWrite as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"path": str(path), "left_out": rules["left_out"] + left_out}
