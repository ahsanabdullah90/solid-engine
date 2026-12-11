from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AuditLog, Project, ProjectStatus
from app.db.session import get_db
from app.services.backup_runner import (
    detect_backup_tools,
    run_full_backup_cycle,
    run_restic_backup,
    run_restic_check,
)

router = APIRouter(prefix="/api/backup", tags=["automated-backup"])


class BackupRunRequest(BaseModel):
    backup_target: str | None = None
    include_db: bool = True
    include_projects: bool = True
    keep_latest_dumps: int = 14


class ResticSnapshotRequest(BaseModel):
    repository: str | None = None
    paths: list[str] | None = None
    tags: list[str] = Field(default_factory=lambda: ["solid-engine"])


class ResticCheckRequest(BaseModel):
    repository: str | None = None
    read_data_subset: str = "5%"


@router.get("/status")
async def get_backup_status(db: AsyncSession = Depends(get_db)) -> dict:
    """Inspect available backup tools, default target, and recent snapshot history."""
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
    return {
        "configured_target": settings.backup_target_dir,
        "restic_repository_configured": bool(settings.restic_repository),
        "available_tools": detect_backup_tools(),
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


@router.post("/run")
async def trigger_backup_now(
    payload: BackupRunRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Run an on-demand PostgreSQL pg_dump + non-destructive project mirror."""
    result = await run_full_backup_cycle(
        db,
        backup_target=payload.backup_target,
        include_db=payload.include_db,
        include_projects=payload.include_projects,
        keep_latest_dumps=payload.keep_latest_dumps,
    )
    if result.get("status") == "failed":
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/restic/snapshot")
async def trigger_restic_snapshot(
    payload: ResticSnapshotRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Create an encrypted restic snapshot of active Project folders (optional CLI)."""
    target_paths = payload.paths
    if not target_paths:
        projects = list(
            (await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))).all()
        )
        target_paths = [p.canonical_folder for p in projects if p.canonical_folder]

    result = await asyncio.to_thread(
        run_restic_backup,
        target_paths,
        repository=payload.repository,
        tags=payload.tags,
    )
    if result.get("status") == "ok":
        db.add(
            AuditLog(
                action_type="RESTIC_SNAPSHOT",
                source_path=",".join(result.get("paths", [])),
                dest_path=result.get("repository"),
                details=result,
                reversible=False,
            )
        )
        await db.commit()
    return result


@router.post("/restic/check")
async def trigger_restic_check(
    payload: ResticCheckRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Run `restic check --read-data-subset=...` integrity verification."""
    result = await asyncio.to_thread(
        run_restic_check,
        repository=payload.repository,
        read_data_subset=payload.read_data_subset,
    )
    if result.get("status") == "ok":
        db.add(
            AuditLog(
                action_type="RESTIC_CHECK",
                source_path=result.get("repository"),
                dest_path=result.get("repository"),
                details=result,
                reversible=False,
            )
        )
        await db.commit()
    return result
