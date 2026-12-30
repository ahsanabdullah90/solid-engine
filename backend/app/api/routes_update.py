"""The update card: a package file the person has, its fingerprint, and what it would change.

Nothing is fetched and nothing looks for updates. The file is the one chosen in this app's own file
window. The API only leaves a request and asks the app to stop; the supervisor runs the update, never a child of the API.
"""

from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import move_state, paths, update_run, updater
from app.answer import Answer
from app.db.models import MoveSet
from app.db.session import get_db
from app.modules.backups.runner import backup_running
from app.services import folder_picker, move_sets
from app.services.app_control import can_stop_app, request_app_stop
from app.version import about_package, running_version

router = APIRouter(prefix="/api/system/update", tags=["system"])

_picker_open = asyncio.Lock()
# The file chosen in the window this app opened, and no other: a request names no path, so no
# program or other account can have a file installed that nobody at this screen chose. A restart
# forgets it.
_chosen: list[Path] = []


class UpdateResult(Answer):
    ok: bool
    text: str


class UpdateStatus(Answer):
    available: bool  # only the installed app, started by its own launcher, updates this way
    version: str
    chosen: str | None
    last: UpdateResult | None


class ChosenPackage(Answer):
    path: str | None


class ReleaseNotes(Answer):
    version: str
    date: str
    lines: list[str]


class PackageAbout(Answer):
    old: str
    new: str
    size_mb: int
    releases: list[ReleaseNotes]
    database_changes: bool


class UpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^\s*[0-9a-fA-F]{64}\s*$")


class UpdateStarted(Answer):
    status: str


def _available() -> bool:
    return paths.BUNDLED_DIR is not None and can_stop_app()


@router.get("", response_model=UpdateStatus)
async def update_status() -> dict:
    last = await asyncio.to_thread(update_run.last_result)
    return {
        "available": _available(),
        "version": running_version(),
        "chosen": str(_chosen[0]) if _chosen else None,
        "last": {"ok": last[0], "text": last[1]} if last else None,
    }


@router.post("/pick", response_model=ChosenPackage)
async def pick_update_file() -> dict:
    """Open the file window on this computer. One at a time."""
    if _picker_open.locked():
        raise HTTPException(status_code=409, detail="The file window is already open.")
    async with _picker_open:
        try:
            path = await asyncio.to_thread(folder_picker.pick_package)
        except folder_picker.PickerUnavailable as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if path:  # a closed window keeps the earlier choice
            _chosen[:] = [Path(path)]
        return {"path": path}


def _package() -> Path:
    if not _chosen:
        raise HTTPException(status_code=409, detail="Choose the update file first.")
    return _chosen[0]


async def _about(package: Path, request: UpdateRequest) -> dict:
    """Every check, changing nothing."""
    if not _available():
        raise HTTPException(status_code=409, detail="Only the installed app is updated this way.")

    def look() -> dict:
        old, new, _ = update_run.ready(package, request.sha256)
        about = about_package(package, old)
        return {
            "old": old,
            "new": new,
            "size_mb": package.stat().st_size // 1024**2,
            "releases": [
                {"version": r.version, "date": r.date, "lines": list(r.lines)}
                for r in about.releases
            ],
            "database_changes": about.database_changes,
        }

    try:
        return await asyncio.to_thread(look)
    except (update_run.Refused, updater.UpdaterError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, zipfile.BadZipFile) as exc:  # the text of these holds full paths
        raise HTTPException(status_code=409, detail="The file could not be read.") from exc


@router.post("/check", response_model=PackageAbout)
async def check_update(request: UpdateRequest) -> dict:
    return await _about(_package(), request)


async def _busy(db: AsyncSession) -> str | None:
    """What an update must not cut off."""
    if await backup_running():
        return "A backup is running. Update when it has finished."
    moving = select(MoveSet.id).where(MoveSet.status.in_((move_sets.RUNNING, move_sets.UNDOING)))
    if await db.scalar(moving.limit(1)):
        return "Files are being moved. Update when that has finished."
    return move_state.unfinished_move(paths.DATA_HOME)


@router.post("", status_code=202, response_model=UpdateStarted)
async def start_update(
    request: UpdateRequest,
    x_solid_confirm: str = Header(pattern="^update$"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """A custom header is required, so another website cannot send this for the user."""
    package = _package()
    await _about(package, request)
    if busy := await _busy(db):
        raise HTTPException(status_code=409, detail=busy)
    update_run.ask(package, request.sha256.strip().lower())
    if not request_app_stop():
        update_run.take_request()
        raise HTTPException(status_code=409, detail="The app was not started by the launcher.")
    return {"status": "stopping"}
