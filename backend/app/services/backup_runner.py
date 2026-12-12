from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AuditLog, Project, ProjectStatus
from app.services.hashing import compute_sha256
from app.services.local_runtime import db_params, pg_binary, pg_dump_command, uses_local_database

EXCLUDED_DIRS = [".git", "node_modules", "__pycache__", ".venv", "venv", ".solid_quarantine"]
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def is_rclone_remote(target: str) -> bool:
    """Distinguish rclone remotes (e.g., 'gdrive:Backups') from Windows drive paths ('D:\\Backups')."""
    if WINDOWS_DRIVE_RE.match(target):
        return False
    return ":" in target and not target.startswith("/")


def is_robocopy_success(returncode: int) -> bool:
    """Robocopy returns 0-7 for successful copies/skips and >= 8 for real errors."""
    return 0 <= returncode <= 7


def prune_old_snapshots(snapshot_dir: Path, keep_latest: int = 14) -> list[str]:
    """Delete oldest .dump snapshots (and companion .sha256) beyond keep_latest."""
    dumps = sorted(
        snapshot_dir.glob("solid_engine_*.dump"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    removed: list[str] = []
    for old_dump in dumps[keep_latest:]:
        old_dump.unlink(missing_ok=True)
        sha_file = old_dump.with_suffix(".dump.sha256")
        sha_file.unlink(missing_ok=True)
        removed.append(old_dump.name)
    return removed


def detect_backup_tools() -> dict[str, bool]:
    return {
        "docker": shutil.which("docker") is not None,
        "pg_dump": uses_local_database() and pg_binary("pg_dump") is not None,
        "rclone": shutil.which("rclone") is not None,
        "restic": shutil.which("restic") is not None,
        "robocopy": shutil.which("robocopy") is not None,
        "rsync": shutil.which("rsync") is not None,
    }


def build_restic_env(password_file: str | None = None) -> dict[str, str]:
    """Build subprocess env for restic, passing RESTIC_PASSWORD_FILE if configured."""
    env = dict(os.environ)
    pw_file = password_file or settings.restic_password_file
    if pw_file:
        env["RESTIC_PASSWORD_FILE"] = pw_file
    return env


def parse_restic_backup_json(stdout: str) -> dict[str, Any]:
    """Extract the final summary object from `restic backup --json` line-delimited output."""
    summary: dict[str, Any] = {}
    for line in stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("message_type") == "summary":
            summary = obj
    return summary


def run_restic_backup(
    paths: list[str | Path],
    *,
    repository: str | None = None,
    password_file: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Create an encrypted, content-deduplicated snapshot via optional `restic` CLI."""
    if shutil.which("restic") is None:
        return {
            "status": "unavailable",
            "available": False,
            "error": "restic is not installed on PATH.",
        }

    repo = repository or settings.restic_repository
    if not repo:
        return {
            "status": "failed",
            "available": True,
            "error": "RESTIC_REPOSITORY is not configured.",
        }

    existing_paths = [
        str(Path(p).expanduser().resolve()) for p in paths if Path(p).expanduser().exists()
    ]
    if not existing_paths:
        return {
            "status": "skipped",
            "available": True,
            "repository": repo,
            "reason": "No existing paths provided for restic backup.",
        }

    cmd = ["restic", "-r", repo, "backup", "--json"]
    for tag in tags or ["solid-engine"]:
        cmd.extend(["--tag", tag])
    for ex in EXCLUDED_DIRS:
        cmd.extend(["--exclude", ex])
    cmd.extend(existing_paths)

    proc = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=900,
        env=build_restic_env(password_file),
    )
    if proc.returncode != 0:
        return {
            "status": "failed",
            "available": True,
            "repository": repo,
            "error": proc.stderr.strip() or f"restic backup exited with code {proc.returncode}",
        }

    return {
        "status": "ok",
        "available": True,
        "repository": repo,
        "paths": existing_paths,
        "summary": parse_restic_backup_json(proc.stdout),
    }


def run_restic_check(
    *,
    repository: str | None = None,
    password_file: str | None = None,
    read_data_subset: str = "5%",
) -> dict[str, Any]:
    """Verify repository integrity using `restic check --read-data-subset=...`."""
    if shutil.which("restic") is None:
        return {
            "status": "unavailable",
            "available": False,
            "error": "restic is not installed on PATH.",
        }

    repo = repository or settings.restic_repository
    if not repo:
        return {
            "status": "failed",
            "available": True,
            "error": "RESTIC_REPOSITORY is not configured.",
        }

    cmd = ["restic", "-r", repo, "check", f"--read-data-subset={read_data_subset}"]
    proc = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=900,
        env=build_restic_env(password_file),
    )
    return {
        "status": "ok" if proc.returncode == 0 else "failed",
        "available": True,
        "repository": repo,
        "read_data_subset": read_data_subset,
        "output": (proc.stdout or "").strip()[-1000:],
        "error": None
        if proc.returncode == 0
        else (proc.stderr or "").strip() or f"exit {proc.returncode}",
    }


def backup_postgres_db(
    target_dir: str | Path,
    *,
    container_name: str = "solid_engine_db",
    pg_user: str | None = None,
    pg_db: str | None = None,
    keep_latest: int = 14,
) -> dict[str, Any]:
    """Create a verified PostgreSQL custom-format dump (local pg_dump, or inside the Docker container)."""
    # Default to the database the app is actually connected to (DATABASE_URL).
    params = db_params()
    user = pg_user or str(params["user"])
    dbname = pg_db or str(params["database"])
    snap_dir = Path(target_dir).expanduser().resolve() / "db_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    dump_path = snap_dir / f"solid_engine_{stamp}.dump"

    command = pg_dump_command(user, dbname, container_name)
    if command is None:
        return {"status": "failed", "error": "Neither a local pg_dump nor Docker is available."}
    cmd, env = command
    with dump_path.open("wb") as out_f:
        proc = subprocess.run(
            cmd, check=False, stdout=out_f, stderr=subprocess.PIPE, timeout=300, env=env
        )

    if proc.returncode != 0 or not dump_path.exists() or dump_path.stat().st_size == 0:
        dump_path.unlink(missing_ok=True)
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return {"status": "failed", "error": err or f"pg_dump exited with code {proc.returncode}"}

    sha = compute_sha256(dump_path)
    if sha:
        dump_path.with_suffix(".dump.sha256").write_text(
            f"{sha}  {dump_path.name}\n", encoding="utf-8"
        )

    pruned = prune_old_snapshots(snap_dir, keep_latest=keep_latest)
    return {
        "status": "ok",
        "dump_path": str(dump_path),
        "size_bytes": dump_path.stat().st_size,
        "sha256": sha,
        "pruned_old_dumps": pruned,
    }


def mirror_project_folder(
    source_folder: str | Path, backup_target: str, project_slug: str
) -> dict[str, Any]:
    """Non-destructively mirror a project folder using rclone (cloud), robocopy (Windows), or rsync (POSIX)."""
    src = Path(source_folder).expanduser().resolve()
    if not src.is_dir():
        return {"status": "skipped", "reason": f"Source folder missing: {src}"}

    # 1. Cloud remote via rclone copy (never rclone sync, so local accidents never wipe cloud backups)
    if is_rclone_remote(backup_target):
        if shutil.which("rclone") is None:
            return {"status": "failed", "error": "rclone is not installed on PATH."}
        dest = f"{backup_target.rstrip('/')}/projects/{project_slug}"
        cmd = ["rclone", "copy", str(src), dest]
        for ex in EXCLUDED_DIRS:
            cmd.extend(["--exclude", f"{ex}/**"])
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=600)
        return {
            "status": "ok" if proc.returncode == 0 else "failed",
            "tool": "rclone",
            "dest": dest,
            "error": proc.stderr.strip() if proc.returncode != 0 else None,
        }

    # 2. Local / external drive mirror
    dest_path = Path(backup_target).expanduser().resolve() / "projects" / project_slug
    dest_path.mkdir(parents=True, exist_ok=True)

    if platform.system() == "Windows" and shutil.which("robocopy"):
        cmd = [
            "robocopy",
            str(src),
            str(dest_path),
            "/E",
            "/R:2",
            "/W:2",
            "/NFL",
            "/NDL",
            "/XD",
            *EXCLUDED_DIRS,
        ]
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=600)
        ok = is_robocopy_success(proc.returncode)
        return {
            "status": "ok" if ok else "failed",
            "tool": "robocopy",
            "dest": str(dest_path),
            "exit_code": proc.returncode,
            "error": None if ok else proc.stderr.strip() or proc.stdout[-300:],
        }

    if shutil.which("rsync"):
        cmd = ["rsync", "-a", "--checksum"]
        for ex in EXCLUDED_DIRS:
            cmd.extend(["--exclude", ex])
        cmd.extend([f"{src}/", f"{dest_path}/"])
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=600)
        return {
            "status": "ok" if proc.returncode == 0 else "failed",
            "tool": "rsync",
            "dest": str(dest_path),
            "error": proc.stderr.strip() if proc.returncode != 0 else None,
        }

    return {
        "status": "failed",
        "error": "No supported mirror tool (rclone, robocopy, rsync) found.",
    }


async def run_full_backup_cycle(
    db: AsyncSession,
    *,
    backup_target: str | None = None,
    include_db: bool = True,
    include_projects: bool = True,
    keep_latest_dumps: int = 14,
) -> dict[str, Any]:
    """Run DB snapshot + active project mirrors and write an immutable AuditLog record."""
    target = backup_target or settings.backup_target_dir
    if not target:
        return {
            "status": "failed",
            "error": "No backup_target provided and BACKUP_TARGET_DIR is unset.",
        }

    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "backup_target": target,
        "database": None,
        "projects": {},
    }

    if include_db and not is_rclone_remote(target):
        report["database"] = await asyncio.to_thread(
            backup_postgres_db, target, keep_latest=keep_latest_dumps
        )
    elif include_db and is_rclone_remote(target):
        # Stage DB dump locally in .solid_cache/db_snapshots then upload via rclone
        local_stage = Path(".solid_cache/backup_stage")
        db_res = await asyncio.to_thread(
            backup_postgres_db, local_stage, keep_latest=keep_latest_dumps
        )
        if db_res.get("status") == "ok" and shutil.which("rclone"):
            proc = await asyncio.to_thread(
                subprocess.run,
                ["rclone", "copy", db_res["dump_path"], f"{target.rstrip('/')}/db_snapshots"],
                capture_output=True,
                text=True,
                timeout=300,
            )
            db_res["rclone_upload"] = "ok" if proc.returncode == 0 else proc.stderr.strip()
        report["database"] = db_res

    if include_projects:
        projects = list(
            (await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))).all()
        )
        for proj in projects:
            if not proj.canonical_folder:
                report["projects"][proj.name] = {
                    "status": "skipped",
                    "reason": "no_canonical_folder",
                }
                continue
            report["projects"][proj.name] = await asyncio.to_thread(
                mirror_project_folder, proj.canonical_folder, target, proj.slug
            )

    db_sha = (report.get("database") or {}).get("sha256")
    db.add(
        AuditLog(
            action_type="BACKUP_SNAPSHOT",
            source_path="solid_engine_db+projects",
            dest_path=target,
            sha256_before=db_sha,
            sha256_after=db_sha,
            details=report,
            reversible=False,
        )
    )
    await db.commit()
    return report
