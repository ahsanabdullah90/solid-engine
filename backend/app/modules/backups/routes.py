from __future__ import annotations

import asyncio
import shutil
import sys

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.config import settings
from app.db.models import AuditLog
from app.db.models_system import BackupJobKind
from app.db.session import get_db
from app.modules.backups.alerts import backup_health
from app.modules.backups.answers import (
    BackupStatus,
    KeptCopies,
    Place,
    PlaceSuggestions,
    ResticSetup,
)
from app.modules.backups.mark import PLACE_GONE, SAME_DISK_NOTE, read_mark, same_disk
from app.modules.backups.place import (
    BackupPlaceError,
    suggest_backup_places,
    validate_backup_target,
)
from app.modules.backups.places import folder_copies
from app.modules.backups.runner import (
    BUSY_MESSAGE,
    MAX_KEEP,
    MIN_KEEP,
    BackupBusy,
    BackupSettingError,
    backup_profile,
    backup_progress,
    backup_running,
    backup_sizes,
    choose_backup_method,
    cloud_warning,
    detect_backup_tools,
    effective_restic_repository,
    get_install,
    get_keep_db_copies,
    is_cloud_target,
    is_rclone_remote,
    place_problem,
    repository_is_offsite,
    repository_made_here,
    run_full_backup_cycle,
    set_backup_target,
    set_keep_db_copies,
    setup_restic,
)
from app.modules.backups.schedules import (
    copy_places,
    last_backup,
    last_restore_test,
    run_restic_step,
)
from app.services.local_runtime import data_root
from app.services.storage_places import detect_cloud_sync_folders, get_backup_target
from app.services.tool_output import hide_logins

router = APIRouter(prefix="/api/backup", tags=["automated-backup"])


class BackupRunRequest(BaseModel):
    backup_target: str | None = None
    include_db: bool = True
    include_projects: bool = True
    # default: the "Database copies to keep" setting
    keep_latest_dumps: int | None = Field(default=None, ge=MIN_KEEP, le=MAX_KEEP)


class BackupSettingsRequest(BaseModel):
    keep_db_copies: int


class BackupTargetRequest(BaseModel):
    path: str = Field(default="", max_length=1000)


class ResticSnapshotRequest(BaseModel):
    repository: str | None = None
    paths: list[str] | None = None
    tags: list[str] = Field(default_factory=lambda: ["solid-engine"])


class ResticCheckRequest(BaseModel):
    repository: str | None = None
    read_data_subset: str = "5%"


async def _place_summary(db: AsyncSession) -> dict:
    """The chosen place and how backups will run there, in plain words."""
    target = await get_backup_target(db)
    method = choose_backup_method(backup_profile(target), target)
    if (
        sys.platform != "win32"
        and target
        and not is_rclone_remote(target)
        and same_disk(target, data_root())
    ):
        method = {**method, "reason": f"{method['reason']} {SAME_DISK_NOTE}"}
    return {
        "configured_target": target,
        "method": method,
        "restic_set_up": await repository_made_here(db, target),
        "cloud_target": bool(target) and is_cloud_target(target),
        "cloud_folders": detect_cloud_sync_folders(),
    }


class RunningBackup(Answer):
    since: str | None
    percent: float | None  # None: restic has not said yet, or a plain copy, which cannot
    files_done: int | None
    total_files: int | None


class Running(Answer):
    running: RunningBackup | None


@router.get("/running", response_model=Running)
async def get_running_backup() -> dict:
    """Whether a backup runs now, since when and how far it is."""
    found = await backup_progress()
    if found is None:
        return {"running": None}
    keys = ("since", "percent", "files_done", "total_files")
    return {"running": {key: found.get(key) for key in keys}}


class Health(Answer):
    overdue: bool
    damaged: bool
    drill_stuck: bool
    last_verified_at: str | None


@router.get("/health", response_model=Health)
async def get_backup_health(db: AsyncSession = Depends(get_db)) -> dict:
    """Whether to warn that no backup was verified for seven days."""
    return await backup_health(db)


class FolderCopy(Answer):
    kind: str
    made_at: str
    complete: bool
    old: bool
    damaged: bool
    gone: bool


class FolderPlaces(Answer):
    name: str
    copies: list[FolderCopy]
    verdict: str
    note: str | None


@router.get("/folders", response_model=list[FolderPlaces])
async def get_folder_copies(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """Each watched folder's copies: what kind of place and how old."""
    return await folder_copies(db)


@router.get("/status", response_model=BackupStatus, response_model_exclude_unset=True)
async def get_backup_status(db: AsyncSession = Depends(get_db)) -> dict:
    """Backup place, how backups run, available tools, and recent snapshot history."""
    recent = list(
        (
            await db.scalars(
                select(AuditLog)
                .where(AuditLog.action_type == "BACKUP_SNAPSHOT")
                .order_by(AuditLog.created_at.desc())
                .limit(10)
            )
        ).all()
    )
    place = await _place_summary(db)
    latest = (recent[0].details or {}) if recent else {}
    target = place["configured_target"]
    install = await get_install(db)
    repo = effective_restic_repository(target, install)
    sizes = (
        await backup_sizes(target, place["method"]["method"], repo, install)
        if target
        else {
            "database": {"count": 0, "bytes": 0},
            "files": {"bytes": None, "reason": "No backup place."},
        }
    )
    return {
        **place,
        "cloud_warning": cloud_warning(target, place["method"]["method"], latest)
        if target
        else None,
        "keep_db_copies": await get_keep_db_copies(db),
        "sizes": sizes,
        "restic_repository_configured": repo is not None,
        "restic_repository": hide_logins(repo) if repo else None,
        # A repository on a local drive is another copy, but not one off-site.
        "restic_offsite": repo is not None and repository_is_offsite(repo),
        **await copy_places(db),
        "available_tools": detect_backup_tools(),
        "plain_copies_in_cloud": latest.get("plain_copies_in_cloud") or [],
        "last_backup": await last_backup(db),
        "last_restore_test": await last_restore_test(db),
        "recent_snapshots": [
            {
                "id": str(r.id),
                "dest_path": r.dest_path,
                "sha256": r.sha256_after,
                "created_at": r.created_at.isoformat(),
                "details": r.details,
            }
            for r in recent
        ],
    }


@router.patch("/target", response_model=Place)
async def set_target(payload: BackupTargetRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """Choose (or clear) the backup place. An empty path switches backups off."""
    try:
        cleaned = await validate_backup_target(db, payload.path)
    except BackupPlaceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        await set_backup_target(db, cleaned)
    except BackupSettingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _place_summary(db)


@router.patch("/settings", response_model=KeptCopies)
async def set_backup_settings(
    payload: BackupSettingsRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """How many database copies to keep (1-365)."""
    try:
        keep = await set_keep_db_copies(db, payload.keep_db_copies)
    except BackupSettingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"keep_db_copies": keep}


@router.get("/target/suggestions", response_model=PlaceSuggestions)
async def target_suggestions() -> dict:
    """Other drives with free space and cloud-drive folders (detection only)."""
    return await asyncio.to_thread(suggest_backup_places)


@router.post("/restic/setup", response_model=ResticSetup)
async def restic_setup(
    x_solid_confirm: str = Header(pattern="^setup$"), db: AsyncSession = Depends(get_db)
) -> dict:
    """Create the versioned-backup repository at the chosen place.

    The first one comes with a new recovery key, returned this once only. Asking again is safe:
    a repository that the stored key opens is left as it is.
    """
    if settings.restic_repository:
        raise HTTPException(
            status_code=409, detail="Versioned backups are set up by RESTIC_REPOSITORY in `.env`."
        )
    target = await get_backup_target(db)
    if not target:
        raise HTTPException(
            status_code=400, detail="Choose a backup folder first, then set up versioned backups."
        )
    if shutil.which("restic") is None:
        raise HTTPException(status_code=400, detail="Install restic first (the Install button).")
    install = await get_install(db)
    if why := await place_problem(db, target, install):
        raise HTTPException(status_code=400, detail=why)
    result = await asyncio.to_thread(setup_restic, target, install)
    if result.get("status") != "ok":
        raise HTTPException(status_code=400, detail=result.get("error") or "Setup failed.")
    db.add(
        AuditLog(
            action_type="RESTIC_SETUP",
            source_path=None,
            dest_path=result["repository"],
            details={"repository": result["repository"]},  # never the key
            reversible=False,
        )
    )
    await db.commit()
    return {
        "repository": result["repository"],
        "recovery_key": result["recovery_key"],
        "message": "Write the recovery key down. It is shown only once."
        if result["recovery_key"]
        else "Versioned backups are set up here. The recovery key you already have opens them.",
    }


@router.post("/run")
async def trigger_backup_now(payload: BackupRunRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """Run an on-demand database dump + folder backup with the best available tool."""
    if await backup_running():
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE)
    # A folder named for this run only must have been chosen as a backup place before.
    named = payload.backup_target
    if (
        named
        and named != await get_backup_target(db)
        and not is_rclone_remote(named)
        and not await asyncio.to_thread(read_mark, named)
    ):
        raise HTTPException(status_code=400, detail=PLACE_GONE)
    result = await run_full_backup_cycle(
        db,
        backup_target=payload.backup_target,
        include_db=payload.include_db,
        include_projects=payload.include_projects,
        keep_latest_dumps=payload.keep_latest_dumps,
    )
    if result.get("status") == "busy":  # the other process started one meanwhile
        raise HTTPException(status_code=409, detail=result.get("error"))
    if result.get("status") == "failed":
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/restic/snapshot")
async def trigger_restic_snapshot(
    payload: ResticSnapshotRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Create an encrypted restic snapshot of the backed-up folders (optional CLI)."""
    repository = payload.repository or effective_restic_repository(
        await get_backup_target(db), await get_install(db)
    )
    try:
        return await run_restic_step(
            db,
            BackupJobKind.RESTIC_SNAPSHOT,
            repository,
            paths=payload.paths,
            tags=payload.tags,
        )
    except BackupBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/restic/check")
async def trigger_restic_check(
    payload: ResticCheckRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Run `restic check --read-data-subset=...` integrity verification."""
    repository = payload.repository or effective_restic_repository(
        await get_backup_target(db), await get_install(db)
    )
    try:
        return await run_restic_step(
            db,
            BackupJobKind.RESTIC_CHECK,
            repository,
            read_data_subset=payload.read_data_subset,
        )
    except BackupBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
