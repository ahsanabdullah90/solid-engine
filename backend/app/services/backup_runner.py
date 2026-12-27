from __future__ import annotations

import asyncio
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
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AuditLog, Project, ProjectStatus, WatchedRoot
from app.db.models_incidents import IncidentSeverity
from app.db.models_system import AppSetting
from app.services.hashing import compute_sha256
from app.services.incidents import record_incident
from app.services.local_runtime import (
    data_root,
    db_params,
    pg_binary,
    pg_dump_command,
    pg_restore_list_command,
)
from app.services.secret_store import SecretStoreError, has_secret, read_secret, store_secret
from app.services.workload import WorkLevel, as_level, is_system_path


def backup_excluded_dirs() -> list[str]:
    """Folder names left out of backups. The quarantine is included unless the owner turns that off."""
    dirs = [".git", "node_modules", "__pycache__", ".venv", "venv"]
    if not settings.backup_include_quarantine:
        dirs.append(settings.quarantine_dir_name)
    return dirs


WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")

DB_CONTAINER = ""  # legacy parameter kept for pg_dump_command/pg_restore_list_command signatures
APP_ROOT = Path(__file__).resolve().parents[3]
BACKUP_TARGET_KEY = "backup_target_dir"
KEEP_DB_KEY = "backup_keep_db_copies"
DEFAULT_KEEP, MIN_KEEP, MAX_KEEP = 14, 1, 365
SIZE_CACHE_SECONDS = 600
RESTIC_SECRET = "restic_password"
RESTIC_REPO_NAME = "solid-engine-restic"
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
DB_DUMP_PATTERN = "solid_engine_*.dump"
RECOVERY_KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no look-alike characters

# One backup run at a time: this lock inside a process, and a Redis key across the app and the
# background worker (a run started by hand and a scheduled run never overlap).
backup_lock = asyncio.Lock()
BACKUP_RUNNING_KEY = "solid_engine:backup:running"
BACKUP_RUN_TTL_SECONDS = 3 * 3600  # a crashed run frees the slot by itself
BUSY_MESSAGE = "A backup is already running."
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
        try:
            yield
        finally:
            if client is not None:
                try:
                    await client.eval(_RELEASE_IF_OURS, 1, BACKUP_RUNNING_KEY, token)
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


def prune_old_snapshots(snapshot_dir: Path, keep_latest: int = 14) -> list[str]:
    """Delete .dump snapshots (and their .sha256) beyond the newest keep_latest.

    These are the app's own redundant database copies, not user files, so the zero-hard-delete
    rule (user files, quarantine, vault) does not apply. Callers must only prune after the newest
    dump has been verified.
    """
    dumps = sorted(
        snapshot_dir.glob("solid_engine_*.dump"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    removed: list[str] = []
    for old_dump in dumps[keep_latest:]:
        old_dump.unlink(missing_ok=True)
        old_dump.with_suffix(".dump.sha256").unlink(missing_ok=True)
        removed.append(old_dump.name)
    return removed


def detect_backup_tools() -> dict[str, bool]:
    return {
        "pg_dump": pg_binary("pg_dump") is not None or shutil.which("pg_dump") is not None,
        "rclone": shutil.which("rclone") is not None,
        "restic": shutil.which("restic") is not None,
        "robocopy": shutil.which("robocopy") is not None,
        "rsync": shutil.which("rsync") is not None,
    }


# --------------------------------------------------------------------------- backup place
async def get_backup_target(db: AsyncSession) -> str | None:
    """The chosen backup place: the Backups page setting wins over BACKUP_TARGET_DIR in .env.

    A saved empty value means "off" and also beats `.env`.
    """
    row = await db.get(AppSetting, BACKUP_TARGET_KEY)
    if row is not None:
        return str(row.value or "").strip() or None
    return (settings.backup_target_dir or "").strip() or None


async def set_backup_target(db: AsyncSession, path: str) -> None:
    row = await db.get(AppSetting, BACKUP_TARGET_KEY)
    if row is None:
        db.add(AppSetting(key=BACKUP_TARGET_KEY, value=path))
    else:
        row.value = path
    await db.commit()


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
    proc = subprocess.run(
        ["rclone", "size", "--json", remote, *extra],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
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
        proc = subprocess.run(
            ["rclone", "lsf", f"{target.rstrip('/')}/db_snapshots", "--include", DB_DUMP_PATTERN],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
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
        proc = subprocess.run(
            ["rclone", "lsf", folder],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


def plain_copies_at(target: str, written: list[str], dumps: int | None) -> list[str]:
    """Where this app is known to have left unencrypted copies in the backup place.

    Only its own database dumps and folders that an earlier backup recorded writing to. A folder
    that merely looks like one (the owner's own "Projects") is never named.
    """
    remote = is_rclone_remote(target)
    base = target.rstrip("/") if remote else Path(target).expanduser()
    found: list[str] = []
    if dumps:
        found.append(f"{base}/db_snapshots" if remote else str(Path(base) / "db_snapshots"))
    for dest in sorted(set(written)):
        if remote:
            if dest.startswith(f"{base}/") and _remote_has_files(dest):
                found.append(dest)
            continue
        folder = Path(dest)
        if is_rclone_remote(dest) or not _is_inside(folder, Path(base)):
            continue
        try:
            if any(item.is_file() for item in folder.rglob("*")):
                found.append(dest)
        except OSError:
            continue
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


def measure_backup_size(target: str, method: str, repository: str | None) -> dict[str, Any]:
    """Size of the database copies and of the file backup at the backup place (not cached)."""
    remote = is_rclone_remote(target)
    have_rclone = shutil.which("rclone") is not None
    database: dict[str, Any]
    plain_in_cloud: int | None = None
    if is_cloud_target(target):  # the copies stay on this computer
        count, size = _folder_bytes(data_root() / "db_snapshots", DB_DUMP_PATTERN)
        database = {"count": count, "bytes": size, "on_this_computer": True}
        plain_in_cloud = plain_dumps_at(target)
    else:
        count, size = _folder_bytes(Path(target).expanduser() / "db_snapshots", DB_DUMP_PATTERN)
        database = {"count": count, "bytes": size}

    files: dict[str, Any] = {"bytes": None, "reason": None}
    if method == "restic" and repository:
        proc = subprocess.run(
            ["restic", "-r", repository, "stats", "--mode", "raw-data", "--json"],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
            env=build_restic_env(),
        )
        try:
            files["bytes"] = (
                int(json.loads(proc.stdout)["total_size"]) if proc.returncode == 0 else None
            )
        except (ValueError, KeyError, TypeError):
            files["bytes"] = None
        if files["bytes"] is None:
            files["reason"] = "restic could not report the size."
    elif method == "rclone_copy" or (remote and have_rclone):
        _, size = _rclone_size(target.rstrip("/"), "--exclude", "db_snapshots/**")
        files["bytes"] = size
        if size is None:
            files["reason"] = "rclone could not report the size."
    elif method in ("robocopy", "rsync") and not remote:
        base = Path(target).expanduser()
        files["bytes"] = sum(_folder_bytes(base / sub)[1] for sub in ("projects", "roots"))
    else:
        files["reason"] = "Not measured: backups are off or the tool is missing."
    return {"database": database, "files": files, "plain_dumps_in_cloud": plain_in_cloud}


async def backup_sizes(target: str, method: str, repository: str | None) -> dict[str, Any]:
    """`measure_backup_size` in a thread, cached for 10 minutes per place and method."""
    key = (target, method)
    hit = _SIZE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < SIZE_CACHE_SECONDS:
        return hit[1]
    result = await asyncio.to_thread(measure_backup_size, target, method, repository)
    _SIZE_CACHE[key] = (time.monotonic(), result)
    return result


def _onedrive_registry_folders() -> list[str]:
    """OneDrive accounts and synced SharePoint libraries that Windows records, wherever they are."""
    if sys.platform != "win32":
        return []
    import winreg

    found: list[str] = []
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts"
        ) as accounts:
            for index in range(winreg.QueryInfoKey(accounts)[0]):
                with winreg.OpenKey(accounts, winreg.EnumKey(accounts, index)) as account:
                    try:
                        found.append(str(winreg.QueryValueEx(account, "UserFolder")[0]))
                    except OSError:
                        pass
                    try:
                        with winreg.OpenKey(account, "Tenants") as tenants:
                            for t in range(winreg.QueryInfoKey(tenants)[0]):
                                with winreg.OpenKey(tenants, winreg.EnumKey(tenants, t)) as tenant:
                                    for v in range(winreg.QueryInfoKey(tenant)[1]):
                                        found.append(winreg.EnumValue(tenant, v)[0])
                    except OSError:
                        pass
    except OSError:
        pass
    return found


def _dropbox_folders(env: Mapping[str, str], home: Path) -> list[str]:
    """Where Dropbox says its folders are (they can be moved anywhere)."""
    places = [env.get("APPDATA"), env.get("LOCALAPPDATA")]
    files = [Path(p) / "Dropbox" / "info.json" for p in places if p]
    files.append(home / ".dropbox" / "info.json")
    found: list[str] = []
    for info in files:
        try:
            data = json.loads(info.read_text(encoding="utf-8-sig"))
            found += [str(a["path"]) for a in data.values() if a.get("path")]
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return found


CLOUD_CACHE_SECONDS = 60
_CLOUD_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}


def forget_cloud_folders() -> None:
    """Look again next time."""
    _CLOUD_CACHE.clear()


def detect_cloud_sync_folders(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    drives: list[Path] | None = None,
) -> list[dict[str, str]]:
    """Cloud drives that sync a normal folder on this PC (read-only detection).

    The answer for this PC is remembered for a minute: pages ask several times in a row.
    """
    if env is not None or home is not None or drives is not None:
        return _find_cloud_folders(env, home, drives)
    hit = _CLOUD_CACHE.get("here")
    if hit and time.monotonic() - hit[0] < CLOUD_CACHE_SECONDS:
        return list(hit[1])
    found = _find_cloud_folders(None, None, None)
    _CLOUD_CACHE["here"] = (time.monotonic(), found)
    return list(found)


def _is_network_drive(drive: Path) -> bool:
    """A mapped network drive. Asking a disconnected one for a folder can take many seconds."""
    if sys.platform != "win32":
        return False
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(str(drive)) == 4  # DRIVE_REMOTE


def _find_cloud_folders(
    env: Mapping[str, str] | None, home: Path | None, drives: list[Path] | None
) -> list[dict[str, str]]:
    env = os.environ if env is None else env
    home = home or Path.home()
    if drives is None:  # Google Drive can take any drive letter
        drives = (
            [Path(f"{letter}:\\") for letter in "DEFGHIJKLMNOPQRSTUVWXYZ"]
            if sys.platform == "win32"
            else []
        )
    candidates: list[tuple[str, str | Path | None]] = [
        ("OneDrive", env.get("OneDrive")),
        ("OneDrive", env.get("OneDriveConsumer")),
        ("OneDrive (work or school)", env.get("OneDriveCommercial")),
        ("Google Drive", home / "Google Drive"),
        ("Google Drive", home / "My Drive"),
        ("Dropbox", home / "Dropbox"),
        ("iCloud Drive", home / "iCloudDrive"),
        ("iCloud Drive", home / "Library" / "Mobile Documents"),
        ("cloud drive", home / "Library" / "CloudStorage"),
        ("Box", home / "Box"),
        ("Box", home / "Box Sync"),
    ]
    candidates += [("OneDrive", p) for p in _onedrive_registry_folders()]
    candidates += [("Dropbox", p) for p in _dropbox_folders(env, home)]
    for drive in drives:
        try:
            if _is_network_drive(drive):
                continue
            # A drive with these folders is Google Drive's own: all of it is uploaded.
            if (drive / "My Drive").is_dir() or (drive / "Shared drives").is_dir():
                candidates.append(("Google Drive", drive))
        except OSError:
            continue
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for name, raw in candidates:
        if not raw:
            continue
        path = Path(raw)
        try:
            if not path.is_dir():
                continue
        except OSError:
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        found.append({"name": name, "path": str(path)})
    return found


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


# Folder names cloud drives use. A folder that looks like one is treated as one.
_CLOUD_NAMES = {
    "onedrive": "OneDrive",
    "dropbox": "Dropbox",
    "google drive": "Google Drive",
    "my drive": "Google Drive",
    "shared drives": "Google Drive",
    "iclouddrive": "iCloud Drive",
    "icloud drive": "iCloud Drive",
    "mobile documents": "iCloud Drive",
    "cloudstorage": "cloud drive",
    "box": "Box",
    "box sync": "Box",
    "mega": "MEGA",
    "nextcloud": "Nextcloud",
    "pcloud drive": "pCloud",
    "proton drive": "Proton Drive",
}
_CLOUD_PREFIXES = {
    "onedrive - ": "OneDrive",
    "dropbox (": "Dropbox",
    "googledrive-": "Google Drive",
}


def cloud_folder_name(path: Path, folders: list[dict[str, str]] | None = None) -> str | None:
    """The cloud drive that uploads this folder, or None. When unsure, the answer is a drive."""
    folders = detect_cloud_sync_folders() if folders is None else folders
    for item in folders:
        if _is_inside(path, Path(item["path"])):
            return item["name"]
    try:
        parts = [*path.parts, *path.resolve().parts]
    except OSError:
        parts = list(path.parts)
    for part in parts:
        low = part.lower()
        if low in _CLOUD_NAMES:
            return _CLOUD_NAMES[low]
        for prefix, name in _CLOUD_PREFIXES.items():
            if low.startswith(prefix):
                return name
    return None


def is_cloud_target(target: str, cloud_folders: list[dict[str, str]] | None = None) -> bool:
    """True for an rclone remote or a folder that a cloud drive uploads."""
    if is_rclone_remote(target):
        return True
    if cloud_folders is None:
        cloud_folders = detect_cloud_sync_folders()
    return cloud_folder_name(Path(target).expanduser(), cloud_folders) is not None


# --------------------------------------------------------------------------- restic
def restic_repo_for_target(target: str) -> str:
    """Repository location inside the chosen backup place."""
    if is_rclone_remote(target):
        return f"rclone:{target.rstrip('/')}/{RESTIC_REPO_NAME}"
    return str(Path(target).expanduser() / RESTIC_REPO_NAME)


def effective_restic_repository(target: str | None) -> str | None:
    """`.env` RESTIC_REPOSITORY wins; otherwise the app-made repository once set up."""
    if settings.restic_repository:
        return settings.restic_repository
    if target and has_secret(RESTIC_SECRET):
        return restic_repo_for_target(target)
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
    repo = effective_restic_repository(target)
    if not repo or not _has_restic_password():
        return False
    needs_rclone = repo.startswith("rclone:") or (bool(target) and is_rclone_remote(target or ""))
    return not (needs_rclone and not tools.get("rclone"))


def restic_is_set_up() -> bool:
    return bool(settings.restic_repository) or has_secret(RESTIC_SECRET)


def generate_recovery_key() -> str:
    """Six groups of five easy-to-read characters, e.g. 'K7M2P-...'."""
    return "-".join(
        "".join(secrets.choice(RECOVERY_KEY_ALPHABET) for _ in range(5)) for _ in range(6)
    )


def setup_restic(target: str) -> dict[str, Any]:
    """Create the restic repository with a new recovery key and keep the key protected.

    The password only travels in the subprocess environment, never on the command line or in a file.
    """
    if shutil.which("restic") is None:
        return {"status": "unavailable", "error": "restic is not installed on PATH."}
    repo = restic_repo_for_target(target)
    key = generate_recovery_key()
    env = dict(os.environ)
    env.pop("RESTIC_PASSWORD_FILE", None)
    env["RESTIC_PASSWORD"] = key
    proc = subprocess.run(
        ["restic", "-r", repo, "init"],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    if proc.returncode != 0:
        return {
            "status": "failed",
            "error": (proc.stderr or proc.stdout or "").strip()[-300:]
            or f"restic init exited with code {proc.returncode}",
        }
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
    for path in exclude_paths or []:
        cmd.extend(["--exclude", str(Path(path).expanduser().resolve())])
    for tag in tags or ["solid-engine"]:
        cmd.extend(["--tag", tag])
    for ex in backup_excluded_dirs():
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

    `private` marks folders inside a `local_only` root; they never leave the PC unencrypted.
    """
    roots = list((await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all())
    private_roots = [Path(r.root_path) for r in roots if r.local_only]
    folders: list[dict[str, Any]] = []
    included_roots: list[tuple[Path, list[Path]]] = []
    for root in roots:
        level = as_level(root.processing_level)
        if level not in (WorkLevel.READ, WorkLevel.FULL) or is_system_path(root.root_path):
            continue
        slug = f"{_slug(root.name)}-{str(root.id)[:8]}"
        excluded, back_in = split_subfolder_levels(root.folder_levels)
        root_path = Path(root.root_path)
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
            _is_inside(path, r) and not any(_is_inside(path, gap) for gap in gaps)
            for r, gaps in included_roots
        ):
            continue  # already covered by its watched root (not inside a skipped subfolder)
        folders.append(
            {
                "name": proj.name,
                "path": proj.canonical_folder,
                "slug": proj.slug,
                "section": "projects",
                "private": any(_is_inside(path, r) for r in private_roots),
            }
        )
    return folders


# --------------------------------------------------------------------------- verification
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
) -> dict[str, Any]:
    """Check a finished copy: size and modified time for every file, sha256 for a sample.

    The sample is 20 random files plus every file under 1 MB (up to 200).
    """
    skip = set(backup_excluded_dirs() if excluded is None else excluded)
    skip_rel = {k.strip("/").casefold() for k in (skip_subfolders or [])}
    checked = 0
    mismatches: list[dict[str, str]] = []
    small: list[tuple[Path, Path]] = []
    large: list[tuple[Path, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src):
        here = Path(dirpath).relative_to(src)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in skip and (here / d).as_posix().casefold() not in skip_rel
        ]
        for name in filenames:
            s = Path(dirpath) / name
            d = dest / s.relative_to(src)
            try:
                s_stat = s.stat()
            except OSError:
                continue  # vanished while we were copying
            checked += 1
            try:
                d_stat = d.stat()
            except OSError:
                mismatches.append({"file": str(s.relative_to(src)), "problem": "missing"})
                continue
            if d_stat.st_size != s_stat.st_size:
                mismatches.append({"file": str(s.relative_to(src)), "problem": "size differs"})
            elif abs(d_stat.st_mtime - s_stat.st_mtime) > 2.0:  # FAT stores 2-second times
                mismatches.append({"file": str(s.relative_to(src)), "problem": "time differs"})
            elif s_stat.st_size < small_bytes:
                small.append((s, d))
            else:
                large.append((s, d))
    sample = small[:small_limit] + random.sample(large, min(hash_sample, len(large)))
    for s, d in sample:
        sha_src, sha_dst = compute_sha256(s), compute_sha256(d)
        if sha_src and sha_src != sha_dst:
            mismatches.append({"file": str(s.relative_to(src)), "problem": "content differs"})
    return {
        "ok": not mismatches,
        "checked": checked,
        "hashed": len(sample),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:max_listed],
    }


def pg_restore_list(dump_path: Path) -> tuple[bool, str]:
    """Ask pg_restore to read the archive's table of contents (does not touch any database)."""
    cmd = pg_restore_list_command(DB_CONTAINER)
    if cmd is None:
        return (
            False,
            "pg_restore is not available. Install the local database extra or PostgreSQL client tools.",
        )
    with dump_path.open("rb") as fh:
        proc = subprocess.run(cmd, check=False, stdin=fh, capture_output=True, timeout=300)
    if proc.returncode != 0:
        return False, (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
    entries = sum(
        1
        for line in proc.stdout.decode("utf-8", "replace").splitlines()
        if line and line[0].isdigit()
    )
    return True, f"Archive readable: {entries} restore entries."


def backup_postgres_db(
    target_dir: str | Path,
    *,
    container_name: str = DB_CONTAINER,
    pg_user: str | None = None,
    pg_db: str | None = None,
    keep_latest: int = 14,
) -> dict[str, Any]:
    """Create a PostgreSQL custom-format dump, verify it, and only then delete older dumps."""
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
        return {
            "status": "failed",
            "error": "pg_dump is not available. Install the local database extra or PostgreSQL client tools.",
        }
    cmd, env = command
    with dump_path.open("wb") as out_f:
        proc = subprocess.run(
            cmd, check=False, stdout=out_f, stderr=subprocess.PIPE, timeout=300, env=env
        )

    if proc.returncode != 0 or not dump_path.exists() or dump_path.stat().st_size == 0:
        dump_path.unlink(missing_ok=True)  # our own half-written file, never a user asset
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return {"status": "failed", "error": err or f"pg_dump exited with code {proc.returncode}"}

    sha = compute_sha256(dump_path)
    if sha:
        dump_path.with_suffix(".dump.sha256").write_text(
            f"{sha}  {dump_path.name}\n", encoding="utf-8"
        )

    verified, verify_detail = pg_restore_list(dump_path) if sha else (False, "Hash not written.")
    result: dict[str, Any] = {
        "status": "ok",
        "dump_path": str(dump_path),
        "size_bytes": dump_path.stat().st_size,
        "sha256": sha,
        "verified": verified,
        "verify_detail": verify_detail,
        "pruned_old_dumps": [],
    }
    if not verified:
        # Keep every older dump: the new one cannot be trusted yet.
        result["status"] = "warning"
        return result
    result["pruned_old_dumps"] = prune_old_snapshots(snap_dir, keep_latest=keep_latest)
    return result


def mirror_project_folder(
    source_folder: str | Path,
    backup_target: str,
    project_slug: str,
    *,
    section: str = "projects",
    method: str | None = None,
    exclude: list[str] | None = None,
) -> dict[str, Any]:
    """Non-destructively copy a folder with the chosen tool, then verify the copy.

    exclude lists subfolders (relative, '/'-separated) the user set to skip or list-only.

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
            "/NFL",
            "/NDL",
            "/XD",
            *backup_excluded_dirs(),
            *[str(src / Path(k)) for k in skipped_subfolders],
        ]
        tool = "robocopy"
    elif method == "rsync":
        cmd = ["rsync", "-a", "--checksum"]
        for ex in backup_excluded_dirs():
            cmd.extend(["--exclude", ex])
        for k in skipped_subfolders:
            cmd.extend(["--exclude", f"/{k}/"])
        cmd.extend([f"{src}/", f"{dest_path}/"])
        tool = "rsync"
    else:
        return {
            "status": "failed",
            "error": "No supported copy tool (robocopy, rsync, rclone) found.",
        }

    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=600)
    ok = is_robocopy_success(proc.returncode) if tool == "robocopy" else proc.returncode == 0
    result = {
        "status": "ok" if ok else "failed",
        "tool": tool,
        "dest": str(dest_path),
        "error": None if ok else proc.stderr.strip() or proc.stdout[-300:],
    }
    if tool == "robocopy":
        result["exit_code"] = proc.returncode
    if ok:
        result["verification"] = verify_copy(src, dest_path, skip_subfolders=skipped_subfolders)
    return result


# --------------------------------------------------------------------------- full cycle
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
    return {
        "status": dump.get("status", "failed"),
        "scope": "database_only",
        "reason": NO_TARGET_MESSAGE,
        "same_disk_as_database": True,
        "dump": dump,
    }


async def _run_cycle(
    db: AsyncSession,
    target: str,
    include_db: bool,
    include_projects: bool,
    keep_latest_dumps: int,
) -> dict[str, Any]:
    forget_cloud_folders()  # a backup decides on what syncs now, not a minute ago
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
    db_files: list[str] = []
    if include_db:
        place = data_root() if cloud else target
        report["database"] = await asyncio.to_thread(
            backup_postgres_db, place, keep_latest=keep_latest_dumps
        )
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
            db_files=db_files,
            include_projects=include_projects,
        )

    not_sent = None
    if cloud and (report["database"] or {}).get("dump_path"):
        sent = bool(db_files) and (report.get("restic") or {}).get("status") == "ok"
        report["database"]["sent"] = sent
        if sent:
            report["database"]["stored_in"] = "restic"
        else:
            not_sent = DB_NOT_SENT_FAILED if db_files else DB_NOT_SENT_REASON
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
        report["plain_dumps_in_cloud"] = await asyncio.to_thread(plain_dumps_at, target)
        written = await recorded_copy_folders(db)
        copies = await asyncio.to_thread(
            plain_copies_at, target, written, report["plain_dumps_in_cloud"]
        )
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
            )

    mismatched = [
        name
        for name, res in report["projects"].items()
        if (res.get("verification") or {}).get("ok") is False
    ]
    failed = [n for n, r in report["projects"].items() if r.get("status") == "failed"]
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
    db_failed = database.get("status") == "failed"
    report["status"] = (
        "partial" if (mismatched or failed or db_failed or not_sent or files_not_sent) else "ok"
    )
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


async def restic_backup_folders(
    folders: list[dict[str, Any]], repository: str | None, extra_files: list[str] | None = None
) -> dict[str, Any]:
    """One restic snapshot of the backup folders, leaving out skipped and list-only subfolders."""
    return await asyncio.to_thread(
        run_restic_backup,
        # Folders inside a watched root are covered by it already.
        [f["path"] for f in folders if not f.get("within_root")] + (extra_files or []),
        repository=repository,
        exclude_paths=[
            p
            for f in folders
            if "back_in" in f  # a watched folder's own entry covers all its settings
            for p in restic_exclude_paths(Path(f["path"]), f["exclude"], f["back_in"])
        ],
    )


async def _backup_folders(
    db: AsyncSession,
    report: dict[str, Any],
    target: str,
    method: str,
    *,
    db_files: list[str] | None = None,
    include_projects: bool = True,
) -> None:
    if method == "off":
        report["folders_note"] = report["method"]["reason"]
        return
    folders = await collect_backup_folders(db) if include_projects else []
    if method == "restic":
        res = await restic_backup_folders(folders, effective_restic_repository(target), db_files)
        report["restic"] = res
        report["summary"] = res.get("summary")
        for f in folders:
            report["projects"][f["name"]] = {"status": res.get("status"), "tool": "restic"}
        return
    for f in folders:
        report["projects"][f["name"]] = await asyncio.to_thread(
            mirror_project_folder,
            f["path"],
            target,
            f["slug"],
            section=f["section"],
            method=method,
            exclude=f.get("exclude"),
        )
