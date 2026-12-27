from __future__ import annotations

import asyncio
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    LinkTargetType,
    Project,
    ProjectStatus,
    WatchedRoot,
)

CLOUD_SYNC_HINTS = (
    "onedrive",
    "google drive",
    "googledrive",
    "dropbox",
    "icloud",
    "syncthing",
    "nextcloud",
)


@dataclass
class HealthAlert:
    severity: str  # "CRITICAL" | "WARNING" | "INFO"
    code: str
    target_type: str  # "PROJECT" | "ROOT" | "ASSET"
    target_id: str
    title: str
    detail: str


@dataclass
class ProjectHealthItem:
    project_id: str
    name: str
    canonical_folder: str | None
    backup_status: str  # "GIT_SYNCED" | "GIT_DIRTY" | "GIT_NO_REMOTE" | "CLOUD_SYNCED" | "UNBACKED_UP" | "FOLDER_MISSING"
    is_stale: bool
    days_since_activity: int | None
    linked_assets: int
    missing_assets: int
    notes: list[str] = field(default_factory=list)


def _run_git(cwd: Path, args: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            check=False,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def inspect_folder_backup_status(
    folder_path: str | None, backup_mirror_root: str | None = None
) -> tuple[str, list[str]]:
    """Inspect a project folder for Git remote/sync health, cloud-sync path hints, or local mirror."""
    if not folder_path:
        return "UNBACKED_UP", ["No canonical_folder configured for this project."]

    path = Path(folder_path).expanduser()
    if not path.exists():
        return "FOLDER_MISSING", [f"Project folder does not exist on disk: {path}"]

    notes: list[str] = []

    # 1. Check Git repository health
    if (path / ".git").exists():
        rc_rem, remotes = _run_git(path, ["remote"])
        if rc_rem != 0 or not remotes:
            notes.append("Git repository has no remote configured (local-only commits).")
            return "GIT_NO_REMOTE", notes

        _, dirty = _run_git(path, ["status", "--porcelain"])
        rc_ahead, ahead = _run_git(path, ["rev-list", "--count", "@{u}..HEAD"])
        ahead_count = int(ahead) if rc_ahead == 0 and ahead.isdigit() else 0

        if dirty or ahead_count > 0:
            if dirty:
                notes.append(f"{len(dirty.splitlines())} uncommitted change(s) in working tree.")
            if ahead_count > 0:
                notes.append(f"{ahead_count} unpushed commit(s) ahead of upstream.")
            return "GIT_DIRTY", notes

        notes.append(f"Clean Git working tree synced with remote ({remotes.splitlines()[0]}).")
        return "GIT_SYNCED", notes

    # 2. Check cloud-synced directory hint or explicit backup mirror
    lowered = str(path).lower()
    if any(hint in lowered for hint in CLOUD_SYNC_HINTS):
        notes.append("Located inside a cloud-synced directory.")
        return "CLOUD_SYNCED", notes

    if backup_mirror_root:
        mirror = Path(backup_mirror_root).expanduser() / path.name
        if mirror.exists():
            notes.append(f"Backup mirror detected at {mirror}.")
            return "CLOUD_SYNCED", notes

    notes.append("No Git remote, cloud-sync folder, or backup mirror detected.")
    return "UNBACKED_UP", notes


async def evaluate_system_health(
    db: AsyncSession,
    *,
    stale_project_days: int = 30,
    stale_root_hours: int = 48,
    backup_mirror_root: str | None = None,
) -> dict[str, Any]:
    """Run full Project backup/staleness, WatchedRoot freshness, and MISSING-file health checks."""
    now = datetime.now(UTC)
    alerts: list[HealthAlert] = []
    project_items: list[ProjectHealthItem] = []

    # 1. WatchedRoot offline & reconciliation staleness checks
    roots = list((await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all())
    stale_root_cutoff = now - timedelta(hours=stale_root_hours)
    for root in roots:
        if not Path(root.root_path).exists():
            alerts.append(
                HealthAlert(
                    severity="CRITICAL",
                    code="ROOT_OFFLINE",
                    target_type="ROOT",
                    target_id=str(root.id),
                    title=f"Watched folder offline: {root.name}",
                    detail=f"Path not found on disk: {root.root_path}",
                )
            )
        elif root.last_reconciled_at is None or root.last_reconciled_at < stale_root_cutoff:
            alerts.append(
                HealthAlert(
                    severity="WARNING",
                    code="STALE_WATCHED_ROOT",
                    target_type="ROOT",
                    target_id=str(root.id),
                    title=f"Stale folder scan: {root.name}",
                    detail=f"Last reconciled: {root.last_reconciled_at.isoformat() if root.last_reconciled_at else 'Never'}",
                )
            )

    # 2. Active Project backup, staleness, and linked missing-file checks
    projects = list(
        (await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))).all()
    )
    for proj in projects:
        backup_status, notes = await asyncio.to_thread(
            inspect_folder_backup_status, proj.canonical_folder, backup_mirror_root
        )

        linked_ids = list(
            (
                await db.scalars(
                    select(AssetLink.asset_id).where(
                        AssetLink.target_type == LinkTargetType.PROJECT,
                        AssetLink.target_id == proj.id,
                    )
                )
            ).all()
        )

        missing_count = 0
        latest_mod: datetime | None = None
        if linked_ids:
            missing_count = int(
                await db.scalar(
                    select(func.count(Asset.id)).where(
                        Asset.id.in_(linked_ids),
                        Asset.status == AssetStatus.MISSING,
                    )
                )
                or 0
            )
            latest_mod = await db.scalar(
                select(func.max(Asset.file_modified_at)).where(Asset.id.in_(linked_ids))
            )

        ref_time = latest_mod or proj.updated_at
        days_idle = max(0, (now - ref_time).days) if ref_time else None
        is_stale = days_idle is not None and days_idle >= stale_project_days

        if backup_status in ("FOLDER_MISSING", "UNBACKED_UP", "GIT_NO_REMOTE"):
            alerts.append(
                HealthAlert(
                    severity="CRITICAL" if backup_status == "FOLDER_MISSING" else "WARNING",
                    code=backup_status,
                    target_type="PROJECT",
                    target_id=str(proj.id),
                    title=f"Backup risk on project '{proj.name}'",
                    detail=" ".join(notes),
                )
            )
        elif backup_status == "GIT_DIRTY":
            alerts.append(
                HealthAlert(
                    severity="WARNING",
                    code="GIT_DIRTY",
                    target_type="PROJECT",
                    target_id=str(proj.id),
                    title=f"Uncommitted/unpushed work in '{proj.name}'",
                    detail=" ".join(notes),
                )
            )

        if is_stale:
            alerts.append(
                HealthAlert(
                    severity="INFO",
                    code="STALE_PROJECT",
                    target_type="PROJECT",
                    target_id=str(proj.id),
                    title=f"Stale active project: '{proj.name}'",
                    detail=f"No file activity for {days_idle} days. Consider pausing or archiving.",
                )
            )

        if missing_count > 0:
            alerts.append(
                HealthAlert(
                    severity="CRITICAL",
                    code="PROJECT_MISSING_FILES",
                    target_type="PROJECT",
                    target_id=str(proj.id),
                    title=f"{missing_count} missing file(s) in '{proj.name}'",
                    detail="Tracked project files vanished from disk without a quarantine or move log.",
                )
            )

        project_items.append(
            ProjectHealthItem(
                project_id=str(proj.id),
                name=proj.name,
                canonical_folder=proj.canonical_folder,
                backup_status=backup_status,
                is_stale=is_stale,
                days_since_activity=days_idle,
                linked_assets=len(linked_ids),
                missing_assets=missing_count,
                notes=notes,
            )
        )

    # 3. Global MISSING files list
    missing_assets = list(
        (
            await db.scalars(
                select(Asset)
                .where(Asset.status == AssetStatus.MISSING)
                .order_by(Asset.missing_since.desc())
                .limit(100)
            )
        ).all()
    )

    overall = "HEALTHY"
    if any(a.severity == "CRITICAL" for a in alerts) or missing_assets:
        overall = "CRITICAL"
    elif any(a.severity == "WARNING" for a in alerts):
        overall = "WARNING"

    return {
        "overall_status": overall,
        "generated_at": now.isoformat(),
        "alert_counts": {
            "critical": sum(1 for a in alerts if a.severity == "CRITICAL"),
            "warning": sum(1 for a in alerts if a.severity == "WARNING"),
            "info": sum(1 for a in alerts if a.severity == "INFO"),
        },
        "alerts": [asdict(a) for a in alerts],
        "projects": [asdict(p) for p in project_items],
        "missing_files": [
            {
                "asset_id": str(m.id),
                "filename": m.filename,
                "full_path": m.full_path,
                "missing_since": m.missing_since.isoformat() if m.missing_since else None,
            }
            for m in missing_assets
        ],
    }
