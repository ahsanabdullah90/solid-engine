from __future__ import annotations

import asyncio
import itertools
import json
import os
import platform
import random
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections import deque
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AuditLog, Project, ProjectStatus, WatchedRoot
from app.db.models_incidents import IncidentSeverity
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal
from app.modules.backups import earlier, mark
from app.modules.backups.verified import finds_damage
from app.paths import PROGRAM_ROOT
from app.services import long_run, rclone, restic, sent_log
from app.services.backup_folder import Install, this_install
from app.services.database_copy import DB_DUMP_PATTERN, backup_postgres_db
from app.services.folder_guard import (
    backup_place_refusal,
    protected_places,
    unsafe_folder_reason,
)
from app.services.hashing import compute_sha256
from app.services.incidents import record_incident
from app.services.local_runtime import data_root, pg_binary
from app.services.root_marker import check_marker
from app.services.secret_store import SecretStoreError, has_secret, read_secret, store_secret
from app.services.storage_places import (
    BACKUP_MARK_KEY,
    BACKUP_TARGET_KEY,
    cloud_folder_name,
    detect_cloud_sync_folders,
    forget_cloud_folders,
    get_backup_target,
    is_inside,
)
from app.services.workload import WorkLevel, as_level, is_system_path


def backup_excluded_dirs() -> list[str]:
    """Folder names left out of backups. The quarantine is included unless the owner turns that off."""
    dirs = [".git", "node_modules", "__pycache__", ".venv", "venv"]
    if not settings.backup_include_quarantine:
        dirs.append(settings.quarantine_dir_name)
    return dirs


WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")

APP_ROOT = PROGRAM_ROOT  # the whole install folder: uninstalling removes it
KEEP_DB_KEY = "backup_keep_db_copies"
DEFAULT_KEEP, MIN_KEEP, MAX_KEEP = 14, 1, 365
SIZE_CACHE_SECONDS = 600
RESTIC_SECRET = "restic_password"  # noqa: S105 - the name of the entry, not a password
RESTIC_REPO_NAME = "solid-engine-restic"
# restic's exit codes that need their own words
RESTIC_SOME_UNREAD = 3
RESTIC_NO_REPOSITORY = 10
RESTIC_ERRORS = {
    RESTIC_NO_REPOSITORY: "There is no restic repository at this place. Set it up on the Backups page.",
    11: "The restic repository is locked by another run.",
    12: "The recovery key does not open this restic repository.",
}
INCOMPLETE = "incomplete"  # never counted as a good or verified backup
UNREAD_LISTED = 10  # how many unread files a run's record names
NO_TARGET_MESSAGE = "No backup place is chosen. Choose a backup folder on the Backups page."
# Nothing reaches a cloud place unencrypted: without restic nothing is sent there at all.
CLOUD_NEEDS_RESTIC = (
    "Nothing was sent: this backup place is in the cloud and is not encrypted. "
    "Install restic (the Install button on the Backups page) and set up versioned backups."
)
# The database holds text read from private files, so it reaches a cloud place only inside restic.
DB_NOT_SENT_REASON = (
    "The database was not sent: this backup place is in the cloud and is not encrypted. "
    "A verified copy is kept on this computer. Set up versioned backups (restic) to include it."
)
DB_NOT_SENT_FAILED = (
    "The database was not sent: the encrypted backup did not succeed. "
    "A verified copy is kept on this computer."
)
RECOVERY_KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no look-alike characters

# One backup run at a time: this lock inside a process, and a Redis key across the app and the
# background worker (a run started by hand and a scheduled run never overlap).
backup_lock = asyncio.Lock()
BACKUP_RUNNING_KEY = "solid_engine:backup:running"
BACKUP_RUN_TTL_SECONDS = 10 * 60  # renewed while a run lasts; a crashed one frees the slot
BACKUP_PROGRESS_KEY = "solid_engine:backup:progress"
BEAT_SECONDS = 5.0
# Where the run in this process is, written by the thread that reads the tool.
_progress: dict[str, Any] = {}
BUSY_MESSAGE = (
    "A backup is already running. If the app was stopped in the middle of one, "
    f"this clears by itself within {BACKUP_RUN_TTL_SECONDS // 60} minutes."
)
_RELEASE_IF_OURS = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
)


class BackupBusy(RuntimeError):
    """Another backup run (here or in the other process) holds the slot."""


async def backup_running() -> bool:
    """True while a backup runs in this process or in the other one (app or worker)."""
    if backup_lock.locked():
        return True
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            return bool(await client.exists(BACKUP_RUNNING_KEY))
        finally:
            await client.aclose()
    except Exception:  # Redis down: only this process can be checked
        return False


def note_progress(said: Mapping[str, Any]) -> None:
    """A restic status line: how far it is. No file name is kept."""
    percent = said.get("percent_done")
    _progress.update(
        percent=None if percent is None else round(float(percent) * 100, 1),
        files_done=said.get("files_done"),
        total_files=said.get("total_files"),
    )


async def _keep_marked(client: Redis, token: str) -> None:
    """Renew the running mark and say how far the run is, until cancelled."""
    while True:
        try:
            if await client.get(BACKUP_RUNNING_KEY) == token:
                await client.expire(BACKUP_RUNNING_KEY, BACKUP_RUN_TTL_SECONDS)
                await client.set(
                    BACKUP_PROGRESS_KEY, json.dumps(_progress), ex=BACKUP_RUN_TTL_SECONDS
                )
        except Exception:
            pass
        await asyncio.sleep(BEAT_SECONDS)


async def backup_progress() -> dict[str, Any] | None:
    """Since when a backup runs and how far it is, from either process. None: none runs."""
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            if not await client.exists(BACKUP_RUNNING_KEY):
                return None
            found = await client.get(BACKUP_PROGRESS_KEY)
        finally:
            await client.aclose()
    except Exception:  # Redis down: only this process can be asked
        return dict(_progress) if backup_lock.locked() else None
    return json.loads(found) if found else {}


@asynccontextmanager
async def backup_run_slot() -> AsyncIterator[None]:
    """Hold the single backup slot for one run, or raise BackupBusy straight away."""
    if backup_lock.locked():
        raise BackupBusy(BUSY_MESSAGE)
    async with backup_lock:
        token = secrets.token_hex(16)
        client: Redis | None = None
        try:
            client = Redis.from_url(settings.redis_url, decode_responses=True)
            claimed = await client.set(
                BACKUP_RUNNING_KEY, token, nx=True, ex=BACKUP_RUN_TTL_SECONDS
            )
        except Exception:  # Redis down: the process lock alone keeps this process to one run
            if client is not None:
                await client.aclose()
            client, claimed = None, True
        if not claimed:
            if client is not None:
                await client.aclose()
            raise BackupBusy(BUSY_MESSAGE)
        _progress.clear()
        _progress["since"] = datetime.now(UTC).isoformat()
        beating = None
        if client is not None:
            beating = asyncio.create_task(_keep_marked(client, token))
        try:
            yield
        finally:
            _progress.clear()
            if client is not None and beating is not None:
                beating.cancel()
                try:
                    await client.eval(_RELEASE_IF_OURS, 1, BACKUP_RUNNING_KEY, token)
                    await client.delete(BACKUP_PROGRESS_KEY)
                except Exception:
                    pass  # the key expires on its own
                finally:
                    await client.aclose()


def is_rclone_remote(target: str) -> bool:
    """Distinguish rclone remotes (e.g., 'gdrive:Backups') from Windows drive paths ('D:\\Backups')."""
    if WINDOWS_DRIVE_RE.match(target):
        return False
    return ":" in target and not target.startswith("/")


def is_robocopy_success(returncode: int) -> bool:
    """Robocopy returns 0-7 for successful copies/skips and >= 8 for real errors."""
    return 0 <= returncode <= 7


def detect_backup_tools() -> dict[str, bool]:
    return {
        "pg_dump": pg_binary("pg_dump") is not None or shutil.which("pg_dump") is not None,
        "rclone": shutil.which("rclone") is not None,
        "restic": shutil.which("restic") is not None,
        "robocopy": shutil.which("robocopy") is not None,
        "rsync": shutil.which("rsync") is not None,
    }


# --------------------------------------------------------------------------- backup place


async def set_backup_target(db: AsyncSession, path: str) -> None:
    """Keep the chosen place. A folder gets its mark first, saved together with the place."""
    place_mark: dict[str, str] | None = None
    if path and not is_rclone_remote(path) and Path(path).expanduser().is_dir():
        try:
            place_mark = {"path": path, "id": await asyncio.to_thread(mark.ensure_mark, path)}
        except OSError as exc:
            raise BackupSettingError(
                f"Solid Engine cannot write to that folder ({exc.strerror})."
            ) from exc
    await _keep_setting(db, BACKUP_TARGET_KEY, path)
    await _keep_setting(db, BACKUP_MARK_KEY, place_mark)
    await db.commit()


async def _keep_setting(db: AsyncSession, key: str, value: Any) -> None:
    """Set or, for None, remove one setting. The caller commits."""
    row = await db.get(AppSetting, key)
    if value is None:
        if row is not None:
            await db.delete(row)
    elif row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value


async def place_problem(db: AsyncSession, target: str, install: Install) -> str | None:
    """Why nothing may be written into the folder place `target` now; None when it may.

    Asked before each step that writes. No folder that holds, or lies in, a watched folder or
    the app is written into, also one named for a single run. The mark is asked of the chosen
    place only: a named one is checked for it by the request that names it.
    """
    if is_rclone_remote(target):
        return None
    roots = (await db.scalars(select(WatchedRoot))).all()
    if why := await asyncio.to_thread(backup_place_refusal, Path(target).expanduser(), roots):
        return why
    if target != await get_backup_target(db):
        return None
    row = await db.get(AppSetting, BACKUP_MARK_KEY)
    kept = row.value if row is not None and isinstance(row.value, dict) else {}
    found = await asyncio.to_thread(mark.read_mark, target)
    if kept.get("path") == target:
        return None if found == kept.get("id") else mark.PLACE_GONE
    # Chosen before places were marked, or set in `.env`: taken only when this app's own backup
    # is in it, and on Linux and macOS not on the disk the data is on, where backups may have
    # gone into the empty folder of a drive that was away.
    if not await _made_a_backup_there(db, target, install):
        return mark.PLACE_GONE
    if sys.platform != "win32" and mark.same_disk(target, data_root()):
        return mark.PLACE_GONE
    try:
        new = {"path": target, "id": await asyncio.to_thread(mark.ensure_mark, target)}
    except OSError:
        return mark.PLACE_GONE
    await _keep_setting(db, BACKUP_MARK_KEY, new)
    await db.commit()
    return None


async def _made_a_backup_there(db: AsyncSession, target: str, install: Install) -> bool:
    """Whether a database copy, folder copy or repository this app recorded is in `target`."""
    base = Path(target).expanduser().resolve()
    recorded: list[str] = []
    for details in await db.scalars(
        select(AuditLog.details)
        .where(
            AuditLog.action_type == "BACKUP_SNAPSHOT",
            AuditLog.dest_path == target,
            # A place that was away for many nights: those runs copied nothing into it.
            func.coalesce(AuditLog.details["status"].astext, "") != "failed",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(50)
    ):
        report = details or {}
        dump = (report.get("database") or {}).get("dump_path")
        if dump and Path(dump).resolve().is_relative_to(base) and Path(dump).is_file():
            return True
        projects = (report.get("projects") or {}).values()
        recorded += [str(p["dest"]) for p in projects if p.get("dest")]
    if any(Path(d).resolve().is_relative_to(base) and _holds_a_file(Path(d)) for d in recorded):
        return True
    if not has_secret(RESTIC_SECRET):
        return False
    repository = restic_repo_for_target(target, install)
    if not (Path(repository) / "config").is_file():
        return False
    setup = await db.scalar(
        select(AuditLog.id)
        .where(AuditLog.action_type == "RESTIC_SETUP", AuditLog.dest_path == repository)
        .limit(1)
    )
    return setup is not None


async def _refused_run(db: AsyncSession, report: dict[str, Any], why: str) -> dict[str, Any]:
    """Record a run that wrote nothing, with the reason."""
    report.update(status="failed", error=why, reason=why)
    db.add(
        AuditLog(
            action_type="BACKUP_SNAPSHOT",
            source_path="solid_engine_db+projects",
            dest_path=report["backup_target"],
            details=report,
            reversible=False,
        )
    )
    await db.commit()
    return report


class BackupSettingError(ValueError):
    """A backup setting is outside its allowed range."""


async def get_keep_db_copies(db: AsyncSession) -> int:
    """How many database copies to keep (Backups page setting; default 14)."""
    row = await db.get(AppSetting, KEEP_DB_KEY)
    if row is not None and isinstance(row.value, int) and MIN_KEEP <= row.value <= MAX_KEEP:
        return int(row.value)
    return DEFAULT_KEEP


async def set_keep_db_copies(db: AsyncSession, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_KEEP <= value <= MAX_KEEP:
        raise BackupSettingError(f"Keep between {MIN_KEEP} and {MAX_KEEP} database copies.")
    row = await db.get(AppSetting, KEEP_DB_KEY)
    if row is None:
        db.add(AppSetting(key=KEEP_DB_KEY, value=value))
    else:
        row.value = value
    await db.commit()
    return value


# --------------------------------------------------------------------------- backup size
_SIZE_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


def _folder_bytes(folder: Path, pattern: str = "*") -> tuple[int, int]:
    """(file count, total bytes) of files below `folder` matching `pattern`."""
    count = total = 0
    if not folder.is_dir():
        return 0, 0
    for item in folder.rglob(pattern):
        try:
            if item.is_file():
                count += 1
                total += item.stat().st_size
        except OSError:
            continue
    return count, total


def _rclone_size(remote: str, *extra: str) -> tuple[int | None, int | None]:
    proc = rclone.size(remote, *extra)
    if proc.returncode != 0:
        return None, None
    try:
        data = json.loads(proc.stdout)
        return int(data.get("count", 0)), int(data.get("bytes", 0))
    except (ValueError, TypeError):
        return None, None


def plain_dumps_at(target: str) -> int | None:
    """Unencrypted database copies lying in the backup place. None when it cannot be listed."""
    if not is_rclone_remote(target):
        return _folder_bytes(Path(target).expanduser() / "db_snapshots", DB_DUMP_PATTERN)[0]
    if shutil.which("rclone") is None:
        return None
    try:
        proc = rclone.list_files(f"{target.rstrip('/')}/db_snapshots", "--include", DB_DUMP_PATTERN)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 3:  # rclone: folder not found, so there is nothing there
        return 0
    if proc.returncode != 0:
        return None
    return len([line for line in proc.stdout.splitlines() if line.strip()])


def _remote_has_files(folder: str) -> bool:
    if shutil.which("rclone") is None:
        return False
    try:
        proc = rclone.list_files(folder)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


def plain_dumps(target: str, install: Install) -> tuple[list[str], int | None]:
    """Unencrypted database copies at the top of the place and in this install's own folder.

    (the folders that hold some, how many; None when one of them cannot be listed). A drive
    folder can be turned into a cloud-synced one after copies were made in it.
    """
    folders: list[str] = []
    total = 0
    unknown = False
    for place in (target, own_target(target, install)):
        count = plain_dumps_at(place)
        if count is None:
            unknown = True
        elif count:
            total += count
            if is_rclone_remote(place):
                folders.append(f"{place.rstrip('/')}/db_snapshots")
            else:
                folders.append(str(Path(place).expanduser() / "db_snapshots"))
    return folders, None if unknown else total


def _holds_a_file(folder: Path) -> bool:
    """Stops at the first file: an old copy can be large and on a slow drive."""
    try:
        return any(item.is_file() for item in folder.rglob("*"))
    except OSError:
        return False


def plain_copies_at(target: str, written: list[str], dump_folders: list[str]) -> list[str]:
    """Where this app is known to have left unencrypted copies in the backup place.

    Only its own database dumps and folders that an earlier backup recorded writing to. A folder
    that merely looks like one (the owner's own "Projects") is never named.
    """
    remote = is_rclone_remote(target)
    base = target.rstrip("/") if remote else Path(target).expanduser()
    found = list(dump_folders)
    for dest in sorted(set(written)):
        if remote:
            if dest.startswith(f"{base}/") and _remote_has_files(dest):
                found.append(dest)
            continue
        folder = Path(dest)
        if is_rclone_remote(dest) or not is_inside(folder, Path(base)):
            continue
        if _holds_a_file(folder):
            found.append(dest)
    return found


async def recorded_copy_folders(db: AsyncSession) -> list[str]:
    """Every folder a plain copy was reported as written to by an earlier backup run."""
    rows = (
        await db.scalars(select(AuditLog.details).where(AuditLog.action_type == "BACKUP_SNAPSHOT"))
    ).all()
    return [
        str(result["dest"])
        for details in rows
        for result in ((details or {}).get("projects") or {}).values()
        if result.get("status") == "ok" and result.get("dest")
    ]


def cloud_warning(target: str, method: str, last_report: Mapping[str, Any]) -> str | None:
    """Why something is not at the cloud place, for the Backups page. None when all of it is."""
    if not is_cloud_target(target):
        return None
    if method != "restic":
        return CLOUD_NEEDS_RESTIC
    database = last_report.get("database") or {}
    return database.get("not_sent_reason") if database.get("sent") is False else None


def own_target(target: str, install: Install) -> str:
    """This install's folder inside the backup place; everything new is written below it."""
    if is_rclone_remote(target):
        base = target if target.endswith(":") else f"{target.rstrip('/')}/"
        return f"{base}{install.folder}"
    return str(Path(target).expanduser() / install.folder)


async def get_install(db: AsyncSession) -> Install:
    made_at = ""
    if has_secret(RESTIC_SECRET):  # where versioned backups were set up
        made_at = await db.scalar(
            select(AuditLog.dest_path)
            .where(AuditLog.action_type == "RESTIC_SETUP")
            .order_by(AuditLog.created_at.desc())
            .limit(1)
        )
        if not made_at and (target := await get_backup_target(db)):
            made_at = _repository_in(target)
    return await this_install(db, top_repository=made_at or "")


def old_copies(target: str, install: Install, recorded: list[str]) -> list[str]:
    """Folders with copies made before this install had its own folder.

    Only database dumps at the top of the place and folders that an earlier backup recorded
    writing to. They are left as they are. A cloud remote is not looked through.
    """
    if is_rclone_remote(target):
        return []
    base = Path(target).expanduser().resolve()
    found: list[str] = []
    if next((base / "db_snapshots").glob(DB_DUMP_PATTERN), None):
        found.append(str(base / "db_snapshots"))
    for dest in sorted(set(recorded)):
        folder = Path(dest)
        if is_rclone_remote(dest) or folder.parent.parent != base:  # <place>/<section>/<name>
            continue
        if _holds_a_file(folder):
            found.append(dest)
    return found


async def find_old_copies() -> list[str]:
    """`old_copies` for the chosen backup place, for System Check."""
    async with AsyncSessionLocal() as db:
        target = await get_backup_target(db)
        if not target:
            return []
        install = await get_install(db)
        recorded = await recorded_copy_folders(db)
    return await asyncio.to_thread(old_copies, target, install, recorded)


def measure_backup_size(
    target: str, method: str, repository: str | None, install: Install
) -> dict[str, Any]:
    """Size of this install's database copies and file backup at the backup place (not cached)."""
    own = own_target(target, install)
    remote = is_rclone_remote(target)
    have_rclone = shutil.which("rclone") is not None
    database: dict[str, Any]
    plain_in_cloud: int | None = None
    plain_folders: list[str] = []
    if is_cloud_target(target):  # the copies stay on this computer
        count, size = _folder_bytes(data_root() / "db_snapshots", DB_DUMP_PATTERN)
        database = {"count": count, "bytes": size, "on_this_computer": True}
        plain_folders, plain_in_cloud = plain_dumps(target, install)
    else:
        count, size = _folder_bytes(Path(own) / "db_snapshots", DB_DUMP_PATTERN)
        database = {"count": count, "bytes": size}

    files: dict[str, Any] = {"bytes": None, "reason": None}
    if method == "restic" and repository:
        proc = restic.stats(repository, env=build_restic_env())
        try:
            files["bytes"] = (
                int(json.loads(proc.stdout)["total_size"]) if proc.returncode == 0 else None
            )
        except (ValueError, KeyError, TypeError):
            files["bytes"] = None
        if files["bytes"] is None:
            files["reason"] = "restic could not report the size."
    elif method == "rclone_copy" or (remote and have_rclone):
        _, size = _rclone_size(own, "--exclude", "db_snapshots/**")
        files["bytes"] = size
        if size is None:
            files["reason"] = "rclone could not report the size."
    elif method in ("robocopy", "rsync") and not remote:
        base = Path(own)
        files["bytes"] = sum(_folder_bytes(base / sub)[1] for sub in ("projects", "roots"))
    else:
        files["reason"] = "Not measured: backups are off or the tool is missing."
    if not remote and (held := Path(own) / earlier.EARLIER).is_dir():
        files["earlier_bytes"] = _folder_bytes(held)[1]
        files["earlier_folder"] = str(held)
    return {
        "database": database,
        "files": files,
        "plain_dumps_in_cloud": plain_in_cloud,
        "plain_dump_folders": plain_folders,
    }


async def backup_sizes(
    target: str, method: str, repository: str | None, install: Install
) -> dict[str, Any]:
    """`measure_backup_size` in a thread, cached for 10 minutes per place and method."""
    key = (own_target(target, install), method)
    hit = _SIZE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < SIZE_CACHE_SECONDS:
        return hit[1]
    result = await asyncio.to_thread(measure_backup_size, target, method, repository, install)
    _SIZE_CACHE[key] = (time.monotonic(), result)
    return result


def repository_is_offsite(repository: str) -> bool:
    """True for a restic repository that is not on a drive on this side."""
    return is_cloud_target(repository.removeprefix("rclone:"))


def is_cloud_target(target: str, cloud_folders: list[dict[str, str]] | None = None) -> bool:
    """True for an rclone remote or a folder that a cloud drive uploads."""
    if is_rclone_remote(target):
        return True
    if cloud_folders is None:
        cloud_folders = detect_cloud_sync_folders()
    return cloud_folder_name(Path(target).expanduser(), cloud_folders) is not None


# --------------------------------------------------------------------------- restic
def _repository_in(place: str) -> str:
    if is_rclone_remote(place):
        return f"rclone:{place.rstrip('/')}/{RESTIC_REPO_NAME}"
    return str(Path(place).expanduser() / RESTIC_REPO_NAME)


def restic_repo_for_target(target: str, install: Install) -> str:
    """Repository location inside the chosen backup place.

    One made before installs had their own folders stays where it is, at the top of the
    place it was made at. Any other place gets this install's folder.
    """
    top = _repository_in(target)
    if install.top_repository and os.path.normcase(top) == os.path.normcase(install.top_repository):
        return top
    return _repository_in(own_target(target, install))


def effective_restic_repository(target: str | None, install: Install) -> str | None:
    """`.env` RESTIC_REPOSITORY wins; otherwise the app-made repository once set up."""
    if settings.restic_repository:
        return settings.restic_repository
    if target and has_secret(RESTIC_SECRET):
        return restic_repo_for_target(target, install)
    return None


def _has_restic_password() -> bool:
    return bool(
        settings.restic_password_file
        or os.environ.get("RESTIC_PASSWORD")
        or has_secret(RESTIC_SECRET)
    )


def restic_ready(target: str | None, tools: Mapping[str, bool] | None = None) -> bool:
    """restic is installed, a repository exists for this place and its password is available."""
    tools = tools or detect_backup_tools()
    if not tools.get("restic"):
        return False
    repo = settings.restic_repository or (target if has_secret(RESTIC_SECRET) else None)
    if not repo or not _has_restic_password():
        return False
    needs_rclone = repo.startswith("rclone:") or (bool(target) and is_rclone_remote(target or ""))
    return not (needs_rclone and not tools.get("rclone"))


def restic_is_set_up() -> bool:
    return bool(settings.restic_repository) or has_secret(RESTIC_SECRET)


async def repository_made_here(db: AsyncSession, target: str | None) -> bool:
    """A restic repository is known at the chosen place.

    A folder that is there is looked into. The record of its setup counts only for a folder
    that cannot be seen (an unplugged drive) and for a cloud remote, which is not looked into.
    """
    if settings.restic_repository:
        return True
    if not target or not has_secret(RESTIC_SECRET):
        return False
    repository = restic_repo_for_target(target, await get_install(db))
    remote = is_rclone_remote(target)
    if not remote:
        if (Path(repository) / "config").is_file():
            return True
        if Path(target).expanduser().is_dir():
            return False  # a new or emptied drive, or the folder was deleted
    made = await db.scalar(
        select(AuditLog.created_at)
        .where(AuditLog.action_type == "RESTIC_SETUP", AuditLog.dest_path == repository)
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    if made is None:
        return False
    return not (remote and await _found_none_since(db, repository, made))


async def _found_none_since(db: AsyncSession, repository: str, made: datetime) -> bool:
    """The latest restic run at `repository` after its setup ended with "no repository"."""
    runs = await db.scalars(
        select(AuditLog)
        .where(
            AuditLog.action_type.in_(("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT")),
            AuditLog.created_at > made,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(20)
    )
    for run in runs:
        details = run.details or {}
        part = details if run.action_type == "RESTIC_SNAPSHOT" else details.get("restic") or {}
        if part.get("repository") == repository:
            return part.get("exit_code") == RESTIC_NO_REPOSITORY
    return False


def generate_recovery_key() -> str:
    """Six groups of five easy-to-read characters, e.g. 'K7M2P-...'."""
    return "-".join(
        "".join(secrets.choice(RECOVERY_KEY_ALPHABET) for _ in range(5)) for _ in range(6)
    )


def setup_restic(target: str, install: Install) -> dict[str, Any]:
    """Create the restic repository at the chosen place and keep its recovery key protected.

    The first one gets a new key. One made after the backup place changed uses the same key, so
    that the earlier repository still opens, and `recovery_key` is then None.
    The password only travels in the subprocess environment, never on the command line or in a file.
    """
    if not restic.available():
        return {"status": "unavailable", "error": "restic is not installed on PATH."}
    repo = restic_repo_for_target(target, install)
    first = not has_secret(RESTIC_SECRET)
    if first:
        key = generate_recovery_key()
    else:
        try:
            key = read_secret(RESTIC_SECRET) or ""
        except (SecretStoreError, OSError):
            key = ""
        if not key:
            return {
                "status": "failed",
                "error": "The stored recovery key cannot be read on this computer. Nothing was "
                "changed, and earlier backups still open with the recovery key you wrote down.",
            }
    env = dict(os.environ)
    env.pop("RESTIC_PASSWORD_FILE", None)
    env["RESTIC_PASSWORD"] = key
    try:
        proc = restic.init(repo, env=env)
        # A repository that is there already and opens with this key is taken into use as it is.
        usable = proc.returncode == 0 or (
            not first and restic.cat_config(repo, env=env).returncode == 0
        )
    except subprocess.TimeoutExpired:
        return {"status": "failed", "error": "The backup place did not answer in time. Try again."}
    if not usable:
        return {
            "status": "failed",
            "error": (proc.stderr or proc.stdout or "").strip()[-300:]
            or f"restic init exited with code {proc.returncode}",
        }
    if not first:
        return {"status": "ok", "repository": repo, "recovery_key": None}
    try:
        store_secret(RESTIC_SECRET, key)
    except (SecretStoreError, OSError) as exc:
        return {"status": "failed", "error": f"Could not protect the recovery key: {exc}"}
    return {"status": "ok", "repository": repo, "recovery_key": key}


def build_restic_env(password_file: str | None = None) -> dict[str, str]:
    """Build subprocess env for restic: a password file if configured, else the stored secret."""
    env = dict(os.environ)
    pw_file = password_file or settings.restic_password_file
    if pw_file:
        env["RESTIC_PASSWORD_FILE"] = pw_file
    elif not env.get("RESTIC_PASSWORD"):
        try:
            stored = read_secret(RESTIC_SECRET)
        except (SecretStoreError, OSError):
            stored = None
        if stored:
            env["RESTIC_PASSWORD"] = stored
    return env


async def restic_backup_with_record(
    paths: list[str | Path], *, repository: str | None, **options: Any
) -> dict[str, Any]:
    """`run_restic_backup`, written in the record of what left when the place is not on this PC."""
    repo = repository or settings.restic_repository
    record = None
    if repo and repository_is_offsite(repo):
        record = await sent_log.start(service="cloud backup", purpose="backup")
    try:
        result = await asyncio.to_thread(run_restic_backup, paths, repository=repository, **options)
    except Exception:
        if record is not None:
            await sent_log.finish(record, "failed")
        raise
    if record is not None:
        status = result.get("status")
        outcome: sent_log.Outcome = "sent"
        if status == "failed":
            outcome = "failed"
        elif status in ("unavailable", "skipped"):
            outcome = "not_sent"
        summary = result.get("summary") or {}
        await sent_log.finish(record, outcome, size=summary.get("data_added"))
    return result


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
    exclude_paths: list[str | Path] | None = None,
) -> dict[str, Any]:
    """Create an encrypted, content-deduplicated snapshot via optional `restic` CLI."""
    if not restic.available():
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

    env = build_restic_env(password_file)
    try:
        restic.unlock(repo, env=env)  # a lock left by a run of this PC that was ended
    except (OSError, subprocess.SubprocessError):
        pass  # the backup says what is wrong with the place
    proc = restic.backup(
        repo,
        existing_paths,
        exclude_paths=[restic_pattern(Path(p).expanduser().resolve()) for p in exclude_paths or []],
        tags=tags or ["solid-engine"],
        exclude_patterns=[*backup_excluded_dirs(), earlier.sealed_originals_pattern()],
        env=env,
        on_progress=note_progress,
    )
    if proc.returncode not in (0, RESTIC_SOME_UNREAD):
        detail = proc.stderr.strip() or f"restic backup exited with code {proc.returncode}"
        plain = RESTIC_ERRORS.get(proc.returncode)
        return {
            "status": "failed",
            "available": True,
            "repository": repo,
            "error": f"{plain} {detail}" if plain else detail,
            "exit_code": proc.returncode,
        }

    result = {
        "status": "ok",
        "available": True,
        "repository": repo,
        "paths": existing_paths,
        "summary": parse_restic_backup_json(proc.stdout),
    }
    if proc.returncode == RESTIC_SOME_UNREAD:  # a snapshot was made, but not of everything
        unread = unread_items(f"{proc.stdout}\n{proc.stderr}")
        result["status"] = INCOMPLETE
        result["unread_files"] = len(unread)
        result["unread_paths"] = unread[:UNREAD_LISTED]  # kept in the local record only
        result["reason"] = incomplete_reason(len(unread))
        # When restic does not say what it missed, the database copy is not known to be sent.
        result["unread_database_copy"] = not unread or any(
            DB_DUMP_PATTERN.split("*")[0] in item for item in unread
        )
    elif lacking := _not_in_snapshot(
        repo, parse_restic_backup_json(proc.stdout), existing_paths, env
    ):
        result["status"] = "partial"
        result["reason"] = f"Not in the snapshot: {', '.join(lacking)}."
    return result


def restic_pattern(path: str | Path) -> str:
    """A path as a restic pattern that means only itself: `[`, `*` and `?` are pattern signs, and
    Windows has no backslash escape."""
    return re.sub(r"[\[*?]", lambda m: f"[{m.group()}]", str(path))


def _snapshot_path(path: str) -> str:
    """A path as restic names it inside a snapshot: `C:\\Users` is `/C/Users`."""
    plain = path.replace("\\", "/")
    if plain[1:2] == ":":
        plain = f"/{plain[0]}{plain[2:]}"
    return plain.rstrip("/")


def _not_in_snapshot(
    repo: str, summary: Mapping[str, Any], given: list[str], env: Mapping[str, str]
) -> list[str]:
    """What restic was given and the new snapshot does not hold. The snapshot's own list of paths
    names what was given, left out or not, so the contents are asked. Nothing when they cannot be
    read, and a network share (`\\\\server`) is not looked up."""
    snapshot = summary.get("snapshot_id")
    looked = {p: _snapshot_path(p) for p in given if not p.startswith("\\\\")}
    if not snapshot or not looked:
        return []
    try:
        proc = restic.ls(repo, str(snapshot), sorted(looked.values()), env=env)
        if proc.returncode != 0:
            return []
        nodes = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        if not any(n.get("struct_type") == "snapshot" for n in nodes):
            return []  # not a listing
        held = {os.path.normcase(n["path"].rstrip("/")) for n in nodes if "path" in n}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        return []
    return [path for path, inside in looked.items() if os.path.normcase(inside) not in held]


def unread_items(output: str) -> list[str]:
    """What restic reports it could not read (`--json` writes one error object per line)."""
    found: dict[str, None] = {}  # in the order restic names them, each once
    for line in output.splitlines():
        try:
            obj = json.loads(line.strip() or "null")
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("message_type") == "error" and obj.get("item"):
            found[str(obj["item"])] = None
    return list(found)


def incomplete_reason(unread: int) -> str:
    what = f"{unread} file(s)" if unread else "Some files"
    return f"Incomplete: {what} could not be read and are not in this backup."


def run_restic_check(
    *,
    repository: str | None = None,
    password_file: str | None = None,
    read_data_subset: str = "5%",
) -> dict[str, Any]:
    """Verify repository integrity using `restic check --read-data-subset=...`."""
    if not restic.available():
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

    proc = restic.check(
        repo, read_data_subset=read_data_subset, env=build_restic_env(password_file)
    )
    return {
        "status": "ok" if proc.returncode == 0 else "failed",
        "available": True,
        "repository": repo,
        "read_data_subset": read_data_subset,
        "damaged": proc.returncode != 0 and finds_damage(f"{proc.stdout}\n{proc.stderr}"),
        "output": (proc.stdout or "").strip()[-1000:],
        "error": None
        if proc.returncode == 0
        else (proc.stderr or "").strip() or f"exit {proc.returncode}",
    }


# --------------------------------------------------------------------------- one best tool
def backup_profile(target: str | None = None) -> dict[str, Any]:
    """Installed tools plus whether restic is ready for `target`; input to `choose_backup_method`."""
    tools = detect_backup_tools()
    return {
        **tools,
        "windows": platform.system() == "Windows",
        "restic_ready": restic_ready(target, tools),
    }


def choose_backup_method(profile: Mapping[str, Any], target: str | None) -> dict[str, Any]:
    """Best available way to back up to `target`; falls back instead of failing, else says why not."""

    def pick(method: str, label: str, *, versions: bool, encrypted: bool) -> dict[str, Any]:
        return {
            "method": method,
            "label": label,
            "keeps_versions": versions,
            "encrypted": encrypted,
            "reason": None,
        }

    def off(reason: str) -> dict[str, Any]:
        return {
            "method": "off",
            "label": f"Off: {reason}",
            "keeps_versions": False,
            "encrypted": False,
            "reason": reason,
        }

    if not target:
        return off(NO_TARGET_MESSAGE)
    if profile.get("restic_ready"):
        return pick("restic", "restic: keeps versions, encrypted", versions=True, encrypted=True)
    if is_cloud_target(target):
        return off(CLOUD_NEEDS_RESTIC)
    if profile.get("windows") and profile.get("robocopy"):
        return pick(
            "robocopy", "Windows copy: latest version only", versions=False, encrypted=False
        )
    if profile.get("rsync"):
        return pick("rsync", "rsync copy: latest version only", versions=False, encrypted=False)
    return off("No copy tool was found (robocopy or rsync).")


# --------------------------------------------------------------------------- what to back up
def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "folder"


def split_subfolder_levels(
    folder_levels: Mapping[str, str] | None,
) -> tuple[list[str], list[str]]:
    """Subfolder settings of a backed-up watched folder, as relative '/' paths.

    Returns (excluded, back_in): subfolders set to skip or list-only are left out of the
    backup; a subfolder set back to read/full inside an excluded one is returned in `back_in`
    so it can be backed up on its own (the closest setting wins, as for reading).
    """
    excluded: list[str] = []
    wanted: list[str] = []
    for key, value in (folder_levels or {}).items():
        clean = key.strip("/")
        if not clean:
            continue
        if as_level(value) in (WorkLevel.SKIP, WorkLevel.LIST):
            excluded.append(clean)
        else:
            wanted.append(clean)
    back_in = []
    for key in wanted:
        parents = [e for e in excluded if key.startswith(e + "/")]
        if not parents:
            continue
        # Back in only if the closest setting above it is an exclusion (not another include).
        closest = max(parents, key=len)
        if not any(w != key and key.startswith(w + "/") and len(w) > len(closest) for w in wanted):
            back_in.append(key)
    return sorted(excluded), sorted(back_in)


def restic_exclude_paths(root: Path, excluded: list[str], back_in: list[str]) -> list[str]:
    """Absolute paths restic should leave out of one watched folder.

    restic applies an exclusion to everything below it, so a skipped subfolder that contains a
    folder set back to read/full is opened up: everything in it is excluded except the way down
    to that folder.
    """
    paths: list[str] = []

    def walk(rel: str) -> None:
        inside = [b for b in back_in if b.startswith(rel + "/")]
        here = root / Path(rel)
        if not inside:
            paths.append(str(here))
            return
        try:
            entries = sorted(here.iterdir())
        except OSError:
            return
        for entry in entries:
            sub = f"{rel}/{entry.name}"
            match = next((b for b in inside if b.casefold() == sub.casefold()), None)
            if match is not None:
                sub = match
            if sub in back_in:
                continue  # backed up; its own skipped subfolders are in `excluded` too
            below = [b for b in inside if b.casefold().startswith(sub.casefold() + "/")]
            if below and entry.is_dir():
                walk(below[0][: len(sub)])  # keep the spelling used in the settings
            else:
                paths.append(str(entry))

    for key in excluded:
        # Skip settings below a folder set back in are reached through that folder's key.
        walk(key)
    return paths


async def collect_backup_folders(db: AsyncSession) -> list[dict[str, Any]]:
    """Active project folders plus watched roots that are read (not list-only, skipped or system).

    A paused folder is backed up like any other: pausing is about watching and sorting. A folder
    that must not or cannot be trusted carries `left_out`, why it is not copied.
    `private` marks folders inside a `local_only` root; they never leave the PC unencrypted.
    """
    roots = list((await db.scalars(select(WatchedRoot))).all())
    protected = await protected_places(db)
    private_roots = [Path(r.root_path) for r in roots if r.local_only]
    folders: list[dict[str, Any]] = []
    included_roots: list[tuple[Path, list[Path]]] = []
    for root in roots:
        level = as_level(root.processing_level)
        if level not in (WorkLevel.READ, WorkLevel.FULL) or is_system_path(root.root_path):
            continue
        slug = f"{_slug(root.name)}-{str(root.id)[:8]}"
        root_path = Path(root.root_path)
        # Paused and gone: a drive no longer used, or a folder not found again on a new computer.
        away = not root.enabled and not await asyncio.to_thread(root_path.is_dir)
        why = None if away else await asyncio.to_thread(_why_left_out, root, protected)
        if away or why:
            entry = {"name": f"{root.name} (watched folder)", "path": root.root_path}
            folders.append(entry | ({"away": True} if away else {"left_out": why}))
            continue
        excluded, back_in = split_subfolder_levels(root.folder_levels)
        covered_gaps = [root_path / Path(k) for k in excluded]
        included_roots.append((root_path, covered_gaps))
        folders.append(
            {
                "name": f"{root.name} (watched folder)",
                "path": root.root_path,
                "slug": slug,
                "section": "roots",
                "private": bool(root.local_only),
                "exclude": excluded,
                "back_in": back_in,
            }
        )
        # A folder set back to read/full inside a skipped one is backed up on its own.
        for key in back_in:
            folders.append(
                {
                    "name": f"{root.name} / {key} (watched folder)",
                    "path": str(Path(root.root_path) / Path(key)),
                    "slug": f"{slug}/{key}",  # same place it has inside the folder's copy
                    "section": "roots",
                    "private": bool(root.local_only),
                    "within_root": True,
                    "exclude": [k[len(key) + 1 :] for k in excluded if k.startswith(key + "/")],
                }
            )
    projects = (
        await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))
    ).all()
    for proj in projects:
        if not proj.canonical_folder:
            continue
        path = Path(proj.canonical_folder)
        if any(
            is_inside(path, r) and not any(is_inside(path, gap) for gap in gaps)
            for r, gaps in included_roots
        ):
            continue  # already covered by its watched root (not inside a skipped subfolder)
        folders.append(
            {
                "name": proj.name,
                "path": proj.canonical_folder,
                "slug": proj.slug,
                "section": "projects",
                "private": any(is_inside(path, r) for r in private_roots),
            }
        )
    # Every watched folder, also one not backed up by itself: any of them may lie in another's.
    every = [r.root_path for r in roots]
    return [f | {"watched": every} if "slug" in f else f for f in folders]


def _why_left_out(root: WatchedRoot, protected: list[Path]) -> str | None:
    """Why a watched folder that is there must not be copied. One that is not there is left to
    the copy itself, which says so."""
    path = Path(root.root_path)
    if not path.is_dir():
        return None
    if reason := unsafe_folder_reason(path, protected):
        return reason
    mark = check_marker(path, str(root.id))
    # A folder never scanned has no mark yet.
    if mark == "not_ours" or (mark == "missing" and root.last_reconciled_at):
        return "it is not recognised as the folder that was added"
    return None


# --------------------------------------------------------------------------- verification
def _source_files(
    src: Path, excluded: list[str] | None, skip_subfolders: list[str] | None
) -> Iterator[tuple[str, Path, os.stat_result]]:
    """The files of a folder that a plain copy is compared with."""
    skip = set(backup_excluded_dirs() if excluded is None else excluded)
    skip_rel = {k.strip("/").casefold() for k in (skip_subfolders or [])}
    for dirpath, dirnames, filenames in os.walk(src):
        if long_run.closing():
            raise long_run.Ended(long_run.CLOSING)
        here = Path(dirpath).relative_to(src)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in skip
            and (here / d).as_posix().casefold() not in skip_rel
            and not earlier.holds_sealed_originals(dirpath, d)
        ]
        for name in filenames:
            path = Path(dirpath) / name
            try:
                found = path.stat()
            except OSError:
                continue  # vanished while we were copying
            yield (here / name).as_posix(), path, found


def take_picture(
    src: Path, *, excluded: list[str] | None = None, skip_subfolders: list[str] | None = None
) -> dict[str, tuple[int, int]]:
    """Size and exact modified time of every file, taken just before the copy tool starts."""
    return {
        rel: (found.st_size, found.st_mtime_ns)
        for rel, _, found in _source_files(src, excluded, skip_subfolders)
    }


def _changed_since(path: Path, then: tuple[int, int] | None) -> bool:
    try:
        now = path.stat()
    except OSError:
        return True
    return (now.st_size, now.st_mtime_ns) != then


def verify_copy(
    src: Path,
    dest: Path,
    *,
    excluded: list[str] | None = None,
    skip_subfolders: list[str] | None = None,
    hash_sample: int = 20,
    small_limit: int = 200,
    small_bytes: int = 1024 * 1024,
    max_listed: int = 50,
    before: dict[str, tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """Check a finished copy: size and modified time for every file, sha256 for a sample.

    The sample is 20 random files plus every file under 1 MB (up to 200). With the picture
    taken before the copy (`before`), a file that is new or changed since is not compared: it
    is counted as `changed_during`, and the next backup takes it.
    """
    checked = 0
    mismatches: list[dict[str, str]] = []
    changed: list[str] = []
    small: list[tuple[str, Path, Path]] = []
    large: list[tuple[str, Path, Path]] = []
    for rel, s, s_stat in _source_files(src, excluded, skip_subfolders):
        if before is not None and before.get(rel) != (s_stat.st_size, s_stat.st_mtime_ns):
            changed.append(rel)
            continue
        d = dest / rel
        checked += 1
        try:
            d_stat = d.stat()
        except OSError:
            mismatches.append({"file": str(Path(rel)), "problem": "missing"})
            continue
        if d_stat.st_size != s_stat.st_size:
            mismatches.append({"file": str(Path(rel)), "problem": "size differs"})
        elif abs(d_stat.st_mtime - s_stat.st_mtime) > 2.0:  # FAT stores 2-second times
            mismatches.append({"file": str(Path(rel)), "problem": "time differs"})
        elif s_stat.st_size < small_bytes:
            small.append((rel, s, d))
        else:
            large.append((rel, s, d))
    sample = small[:small_limit] + random.sample(large, min(hash_sample, len(large)))
    for rel, s, d in sample:
        sha_src, sha_dst = compute_sha256(s), compute_sha256(d)
        if sha_src and sha_src != sha_dst:
            if before is not None and _changed_since(s, before.get(rel)):
                changed.append(rel)  # written to after it was compared above
                checked -= 1
            else:
                mismatches.append({"file": str(Path(rel)), "problem": "content differs"})
    return {
        "ok": not mismatches,
        "checked": checked,
        "hashed": len(sample),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:max_listed],
        "changed_during": len(changed),
        "changed_during_files": [str(Path(rel)) for rel in changed[:max_listed]],
    }


def set_aside_half_copies(source: Path, dest: Path, since: float) -> list[Path]:
    """After a copy that was ended: give a half-written file a name that says so.

    Only a file the run wrote (changed since `since`, or dated 1980 as robocopy marks an
    unfinished one) that differs from its source. rsync writes beside and renames; robocopy
    writes under the final name, which this undoes.
    """
    renamed = []
    for path in dest.rglob("*"):
        original = source / path.relative_to(dest)
        try:
            if not path.is_file() or not original.is_file():
                continue
            copy, made = path.stat(), original.stat()
            written = copy.st_mtime >= since - 2 or time.gmtime(copy.st_mtime).tm_year <= 1980
            same = copy.st_size == made.st_size and abs(copy.st_mtime - made.st_mtime) <= 2
            if written and not same:
                half = path.with_name(f"{path.name}.unfinished")
                # Never over what is there: an earlier half copy, or a file of that name.
                for number in itertools.count(2):
                    if not half.exists():
                        break
                    half = path.with_name(f"{path.name}.{number}.unfinished")
                os.replace(path, half)
                renamed.append(half)
        except OSError:
            continue  # the next run copies it again
    return renamed


def _sealed_originals_of(src: Path, watched: list[str]) -> list[str]:
    """What robocopy is told to leave out. It takes its list before it starts, so each place a
    file could be sealed into during the copy is named, whether it is there yet or not: this
    folder's own and that of each watched folder inside it. Any other one found is named too.
    """
    places = [src, *(p for w in watched if (p := Path(w).resolve()).is_relative_to(src))]
    aside = Path(settings.quarantine_dir_name, earlier.SEALED_ORIGINALS)
    found = {str(p / aside) for p in places}
    found.update(
        str(src / Path(k)) for k in earlier.sealed_original_folders(src, backup_excluded_dirs())
    )
    return sorted(found)


def mirror_project_folder(
    source_folder: str | Path,
    backup_target: str,
    project_slug: str,
    *,
    section: str = "projects",
    method: str | None = None,
    exclude: list[str] | None = None,
    watched: list[str] | None = None,
) -> dict[str, Any]:
    """Non-destructively copy a folder with the chosen tool, then verify the copy.

    exclude lists subfolders (relative, '/'-separated) the user set to skip or list-only.
    watched lists the watched folders, as one may lie inside this one and seal files of its own.

    Never uses mirror/sync/purge flags: robocopy /E, rsync -a, rclone copy only.
    """
    if is_cloud_target(backup_target):  # plain copies are for drives on this side only
        return {"status": "skipped", "reason": CLOUD_NEEDS_RESTIC}
    src = Path(source_folder).expanduser().resolve()
    if not src.is_dir():
        return {"status": "skipped", "reason": f"Source folder missing: {src}"}
    skipped_subfolders = [k.strip("/") for k in (exclude or []) if k.strip("/")]

    if method is None:
        method = choose_backup_method(backup_profile(backup_target), backup_target)["method"]
        if method == "restic":  # a single-folder mirror is never restic
            method = "robocopy"

    # Local or external drive
    dest_path = Path(backup_target).expanduser().resolve() / section / project_slug
    dest_path.mkdir(parents=True, exist_ok=True)

    if method == "robocopy":
        cmd = [
            "robocopy",
            str(src),
            str(dest_path),
            "/E",
            "/R:2",
            "/W:2",
            "/XA:O",
            "/NDL",
            "/XD",
            *backup_excluded_dirs(),
            *[str(src / Path(k)) for k in skipped_subfolders],
            *_sealed_originals_of(src, watched or []),
        ]
        tool = "robocopy"
    elif method == "rsync":
        cmd = ["rsync", "-a", "--checksum", "-v", "--progress"]
        for ex in backup_excluded_dirs():
            cmd.extend(["--exclude", ex])
        for k in skipped_subfolders:
            cmd.extend(["--exclude", f"/{k}/"])
        cmd.extend(["--exclude", f"{earlier.sealed_originals_pattern()}/"])
        cmd.extend([f"{src}/", f"{dest_path}/"])
        tool = "rsync"
    else:
        return {
            "status": "failed",
            "error": "No supported copy tool (robocopy, rsync, rclone) found.",
        }

    own = Path(backup_target).expanduser().resolve()
    # A half file from a cut run never becomes an earlier version (robocopy dates them 1980).
    set_aside_half_copies(src, dest_path, float("inf"))
    failed = {"status": "failed", "tool": tool, "dest": str(dest_path)}
    earlier.put_back(own, section, project_slug)  # what a cut run left aside
    plan = earlier.look(
        src,
        dest_path,
        method=method,
        excluded=backup_excluded_dirs(),
        skipped=skipped_subfolders,
    )
    try:
        earlier.check_room(own, plan)
    except earlier.NoRoom as exc:
        return {**failed, "error": str(exc)}

    lines = itertools.count()
    last: deque[str] = deque(maxlen=12)  # for the message of a failed copy; never logged

    def sign_of_life(line: str) -> int:
        last.append(line)
        return next(lines)

    kept: list[Path] = []
    started = time.time()
    copied = False
    try:  # from the first move on, what gets no new copy goes back whatever happens
        kept = earlier.move_aside(own, section, project_slug, plan)
        # robocopy takes more options at the end; rsync before the two folders.
        at = len(cmd) if method == "robocopy" else len(cmd) - 2
        cmd[at:at] = earlier.leave_out_args(method, src, plan)
        if tool == "robocopy" and len(subprocess.list2cmdline(cmd)) > earlier.COMMAND_LIMIT:
            return {
                **failed,
                "error": f"{len(plan.left_out)} names could not be kept, too many to tell "
                "robocopy to leave out, so nothing in this folder was copied.",
            }
        before = take_picture(src, skip_subfolders=skipped_subfolders)
        # robocopy's lines only arrive when it ends, so the data it moves counts as well.
        proc = long_run.run(
            cmd,
            on_line=sign_of_life,
            stall=long_run.STALL_SECONDS,
            watch_bytes=tool == "robocopy",
        )
        copied = is_robocopy_success(proc.returncode) if tool == "robocopy" else not proc.returncode
    finally:
        if not copied:
            set_aside_half_copies(src, dest_path, started)
        earlier.put_back(own, section, project_slug)
    ok = copied
    result = {
        "status": "ok" if ok else "failed",
        "tool": tool,
        "dest": str(dest_path),
        "error": None if ok else proc.stderr.strip() or "".join(last)[-300:],
    }
    if tool == "robocopy":
        result["exit_code"] = proc.returncode
    if stayed := sum(os.path.lexists(path) for path in kept):
        result["earlier"] = stayed
    if ok and plan.left_out:
        result["status"] = "partial"
        result["not_copied"] = plan.left_out[:50]
    if ok:
        result["verification"] = verify_copy(
            src, dest_path, skip_subfolders=skipped_subfolders, before=before
        )
    return result


# --------------------------------------------------------------------------- full cycle
# A tool that times out or a disk that fails is a failed part of the backup, which is recorded.
# Left to raise, nothing would be written and the last good backup would look like the latest.
_STEP_ERRORS = (OSError, subprocess.SubprocessError)


def failed_step(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, subprocess.TimeoutExpired):
        error = f"It took longer than {round(exc.timeout / 60)} minutes and was stopped."
    else:
        error = str(exc)[:300]
    return {"status": "failed", "available": True, "error": error}


async def run_full_backup_cycle(
    db: AsyncSession,
    *,
    backup_target: str | None = None,
    include_db: bool = True,
    include_projects: bool = True,
    keep_latest_dumps: int | None = None,
) -> dict[str, Any]:
    """Run DB snapshot + folder backups with the best available tool; write an AuditLog record."""
    target = backup_target or await get_backup_target(db)
    if not target:
        return await run_database_safety_copy(db)
    if keep_latest_dumps is None:
        keep_latest_dumps = await get_keep_db_copies(db)

    try:
        async with backup_run_slot():
            return await _run_cycle(db, target, include_db, include_projects, keep_latest_dumps)
    except BackupBusy:
        return {"status": "busy", "error": BUSY_MESSAGE}


async def run_database_safety_copy(db: AsyncSession) -> dict[str, Any]:
    """No backup place yet: keep a verified database dump beside the database, so a recent copy exists.

    Only the database is copied, and the copy is on the same disk as the database, so the result says so.
    Files are not copied until a backup place is chosen.
    """
    keep = await get_keep_db_copies(db)
    try:
        async with backup_run_slot():
            dump = await asyncio.to_thread(backup_postgres_db, str(data_root()), keep_latest=keep)
    except BackupBusy:
        return {"status": "busy", "error": BUSY_MESSAGE}
    except _STEP_ERRORS as exc:
        dump = failed_step(exc)
    result = {
        "status": dump.get("status", "failed"),
        "scope": "database_only",
        "reason": NO_TARGET_MESSAGE,
        "same_disk_as_database": True,
        "dump": dump,
    }
    if dump.get("error"):
        result["error"] = dump["error"]
    return result


async def _run_cycle(
    db: AsyncSession,
    target: str,
    include_db: bool,
    include_projects: bool,
    keep_latest_dumps: int,
) -> dict[str, Any]:
    forget_cloud_folders()  # a backup decides on what syncs now, not a minute ago
    install = await get_install(db)
    own = own_target(target, install)
    profile = backup_profile(target)
    method = choose_backup_method(profile, target)
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "backup_target": target,
        "method": method,
        "database": None,
        "projects": {},
    }

    # A cloud place never gets a plain copy: the dump is made on this computer and, with restic,
    # goes into the encrypted repository with the files.
    cloud = is_cloud_target(target)
    # For a cloud place the database copy stays on this computer, so it is still made; the
    # repository step asks about the place itself.
    if not cloud and (why := await place_problem(db, target, install)):
        if include_db and why != mark.PLACE_GONE:  # refused: as with no place, beside the database
            try:
                report["database"] = await asyncio.to_thread(
                    backup_postgres_db, str(data_root()), keep_latest=keep_latest_dumps
                )
            except _STEP_ERRORS as exc:
                report["database"] = failed_step(exc)
        return await _refused_run(db, report, why)

    db_files: list[str] = []
    if include_db:
        place = data_root() if cloud else own
        try:
            report["database"] = await asyncio.to_thread(
                backup_postgres_db, place, keep_latest=keep_latest_dumps
            )
        except _STEP_ERRORS as exc:
            report["database"] = failed_step(exc)
        dump = report["database"].get("dump_path")
        if cloud and dump and method["method"] == "restic":
            checksum = Path(dump).with_suffix(".dump.sha256")
            db_files = [dump, *([str(checksum)] if checksum.exists() else [])]

    if include_projects or db_files:
        await _backup_folders(
            db,
            report,
            target,
            method["method"],
            install=install,
            db_files=db_files,
            include_projects=include_projects,
        )

    not_sent = None
    if cloud and (report["database"] or {}).get("dump_path"):
        snapshot = report.get("restic") or {}
        sent = bool(db_files) and (
            snapshot.get("status") == "ok"
            or (snapshot.get("status") == INCOMPLETE and not snapshot["unread_database_copy"])
        )
        report["database"]["sent"] = sent
        if sent:
            report["database"]["stored_in"] = "restic"
        else:
            not_sent = DB_NOT_SENT_FAILED if db_files else DB_NOT_SENT_REASON
            if snapshot.get("error") == mark.PLACE_GONE:
                not_sent = mark.PLACE_GONE
            report["database"]["not_sent_reason"] = report["reason"] = not_sent
            await record_incident(
                service="backup",
                severity=IncidentSeverity.WARNING,
                error_code="BACKUP_DB_NOT_SENT",
                message=not_sent,
                context={"target": target},
                db=db,
            )
    files_not_sent = cloud and include_projects and method["method"] != "restic"
    if files_not_sent:
        report["reason"] = CLOUD_NEEDS_RESTIC
        await record_incident(
            service="backup",
            severity=IncidentSeverity.WARNING,
            error_code="BACKUP_FILES_NOT_SENT",
            message=CLOUD_NEEDS_RESTIC,
            context={"target": target},
            db=db,
        )
    if cloud:
        dump_folders, report["plain_dumps_in_cloud"] = await asyncio.to_thread(
            plain_dumps, target, install
        )
        written = await recorded_copy_folders(db)
        written.append(str(Path(own_target(target, install)).expanduser() / earlier.EARLIER))
        copies = await asyncio.to_thread(plain_copies_at, target, written, dump_folders)
        report["plain_copies_in_cloud"] = copies
        if copies:
            await record_incident(
                service="backup",
                severity=IncidentSeverity.WARNING,
                error_code="BACKUP_PLAIN_COPIES_IN_CLOUD",
                message=(
                    "Earlier backups left unencrypted copies in the cloud place: "
                    f"{'; '.join(copies)}. Solid Engine does not delete them. Look inside each "
                    "folder before you remove anything."
                ),
                context={"target": target},
                db=db,
                names=copies,
            )

    mismatched = [
        name
        for name, res in report["projects"].items()
        if (res.get("verification") or {}).get("ok") is False
    ]
    # A folder that was failed, skipped or missing is not in this backup, and neither is any
    # folder when no copy tool could run.
    unread = (report.get("restic") or {}).get("status") == INCOMPLETE
    left_out = [
        n for n, r in report["projects"].items() if r.get("status") not in ("ok", INCOMPLETE)
    ]
    folders_left = include_projects and bool(report.get("folders_note"))
    if unkept := [n for n, r in report["projects"].items() if r.get("not_copied")]:
        report["reason"] = (
            f"Some files or folders in {', '.join(unkept)} were not copied. "
            "The run's record names them."
        )
    if left_out and not report.get("reason"):
        report["reason"] = f"Not backed up: {', '.join(left_out)}."
    if folders_left and not report.get("reason"):
        report["reason"] = f"Folders were not copied. {report['folders_note']}"
    database = report.get("database") or {}
    if database.get("status") == "warning":  # dump did not verify: nothing was deleted
        await record_incident(
            service="backup",
            severity=IncidentSeverity.ERROR,
            error_code="BACKUP_DB_DUMP_UNVERIFIED",
            message="The new database dump could not be verified; older dumps were kept.",
            context={"detail": database.get("verify_detail")},
            db=db,
        )
    db_bad = database.get("status") in ("failed", "warning")  # warning: it did not verify
    if db_bad and not report.get("reason"):
        report["reason"] = (
            f"The database copy failed: {database.get('error')}"
            if database.get("status") == "failed"
            else "The database copy could not be verified."
        )
    incomplete = mismatched or left_out or folders_left or db_bad or not_sent or files_not_sent
    report["status"] = "partial" if incomplete else "ok"
    if include_projects and not report["projects"] and not report.get("reason"):
        # Every folder set to list only or skip is the owner's choice: a note, not a fault.
        if (await db.scalars(select(WatchedRoot.id).limit(1))).all():
            report["reason"] = "No watched folder is in this backup."
    if incomplete and not _copied_anything(report):
        if not report.get("reason"):
            report["reason"] = "Nothing was copied."
        report["status"] = "failed"  # never "partial": there is nothing to restore from it
    if unread:
        report["status"] = INCOMPLETE
        why = report["restic"]["reason"]
        report["reason"] = f"{why} {report['reason']}" if report.get("reason") else why
    if away := report.get("paused_not_there"):
        note = f"Paused and not there, so not copied: {', '.join(away)}."
        report["reason"] = f"{report['reason']} {note}" if report.get("reason") else note
    changed_during = sum(
        (res.get("verification") or {}).get("changed_during", 0)
        for res in report["projects"].values()
    )
    if changed_during:  # said, never skipped silently: a file that is always open is never checked
        note = (
            "1 file changed while the backup ran. The next backup takes it."
            if changed_during == 1
            else f"{changed_during} files changed while the backup ran. The next backup takes them."
        )
        report["reason"] = f"{report['reason']} {note}" if report.get("reason") else note
    if mismatched:
        samples = {
            name: report["projects"][name]["verification"]["mismatches"][:5] for name in mismatched
        }
        await record_incident(
            service="backup",
            severity=IncidentSeverity.ERROR,
            error_code="BACKUP_VERIFY_MISMATCH",
            message=f"Backup copy did not match the original for: {', '.join(mismatched)}.",
            context={"target": target, "examples": samples},
            db=db,
            names=mismatched,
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


def _copied_anything(report: Mapping[str, Any]) -> bool:
    """Whether a run wrote anything: a database copy (checked or not) or some folder."""
    if (report.get("database") or {}).get("status") in ("ok", "warning"):
        return True
    if (report.get("restic") or {}).get("status") in ("ok", "partial", INCOMPLETE):
        return True
    projects = (report.get("projects") or {}).values()
    return any(p.get("status") in ("ok", "partial", INCOMPLETE) for p in projects)


async def restic_backup_folders(
    folders: list[dict[str, Any]], repository: str | None, extra_files: list[str] | None = None
) -> dict[str, Any]:
    """One restic snapshot of the backup folders, leaving out skipped and list-only subfolders.

    restic is given only the folders that exist, so the answer names those that do not.
    """
    folders = [f for f in folders if not f.get("away")]
    missing = [
        f.get("name") or f["path"]
        for f in folders
        if f.get("left_out") or not Path(f["path"]).exists()
    ]
    folders = [f for f in folders if not f.get("left_out")]
    # A project folder inside a skipped subfolder is kept, as a folder set back to read is.
    projects = [Path(f["path"]) for f in folders if "back_in" not in f and not f.get("within_root")]
    result = await restic_backup_with_record(
        # Folders inside a watched root are covered by it already.
        [f["path"] for f in folders if not f.get("within_root")] + (extra_files or []),
        repository=repository,
        exclude_paths=[
            p
            for f in folders
            if "back_in" in f  # a watched folder's own entry covers all its settings
            for p in _excluded_but(Path(f["path"]), f["exclude"], f["back_in"], projects)
        ],
    )
    if missing:
        result["missing_folders"] = missing
    return result


def _excluded_but(
    root: Path, excluded: list[str], back_in: list[str], projects: list[Path]
) -> list[str]:
    """`restic_exclude_paths`, with the project folders inside a skipped subfolder kept."""
    kept = [
        rel
        for p in projects
        if p.is_relative_to(root)
        for rel in [p.relative_to(root).as_posix()]
        if any(rel == e or rel.startswith(e + "/") for e in excluded)
    ]
    return restic_exclude_paths(root, [e for e in excluded if e not in kept], [*back_in, *kept])


def note_missing_folders(result: dict[str, Any]) -> dict[str, Any]:
    """A snapshot that left a folder out is not "ok"."""
    missing = result.get("missing_folders")
    if missing and result.get("status") == "ok":
        result["status"] = "partial"
        result["reason"] = f"Not backed up: {', '.join(missing)}."
    return result


async def _backup_folders(
    db: AsyncSession,
    report: dict[str, Any],
    target: str,
    method: str,
    *,
    install: Install,
    db_files: list[str] | None = None,
    include_projects: bool = True,
) -> None:
    if method == "off":
        report["folders_note"] = report["method"]["reason"]
        return
    listed = await collect_backup_folders(db) if include_projects else []
    folders = [f for f in listed if not (f.get("left_out") or f.get("away"))]
    # Named, but not counted against the run: it would be partial for ever.
    if away := [f["name"] for f in listed if f.get("away")]:
        report["paused_not_there"] = away
    for f in listed:  # named in the run's record, which makes it partial
        if why := f.get("left_out"):
            report["projects"][f["name"]] = {"status": "skipped", "reason": why}
    await db.commit()  # no database connection is held while the copying runs
    if method == "restic":
        # RESTIC_REPOSITORY in `.env` lies outside the backup place.
        if not settings.restic_repository and (why := await place_problem(db, target, install)):
            report["reason"] = why
            report["restic"] = {"status": "failed", "error": why}
            for f in folders:
                report["projects"][f["name"]] = {"status": "failed", "error": why}
            return
        await db.commit()
        try:
            res = await restic_backup_folders(
                folders, effective_restic_repository(target, install), db_files
            )
        except _STEP_ERRORS as exc:
            res = failed_step(exc)
        report["restic"] = res
        report["summary"] = res.get("summary")
        missing = res.get("missing_folders") or []
        for f in folders:
            status = "skipped" if f["name"] in missing else res.get("status")
            report["projects"][f["name"]] = {"status": status, "tool": "restic"}
        return
    for f in folders:
        why = await place_problem(db, target, install)  # a drive can go between two folders
        await db.commit()
        if why:
            report["reason"] = why
            report["projects"][f["name"]] = {"status": "failed", "error": why}
            continue
        try:
            report["projects"][f["name"]] = await asyncio.to_thread(
                mirror_project_folder,
                f["path"],
                own_target(target, install),
                f["slug"],
                section=f["section"],
                method=method,
                exclude=f.get("exclude"),
                watched=f.get("watched"),
            )
        except _STEP_ERRORS as exc:  # the other folders are still copied
            report["projects"][f["name"]] = failed_step(exc)
