"""Move the database and Redis data out of the app folder, with checks before and after.

Nothing here runs on your live data by itself: the CLI command `move-data` runs it, and only after you
approve a target folder. Every step either checks or refuses.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from app import paths
from app.config import REPO_ROOT
from app.db.models_incidents import IncidentSeverity
from app.services import folder_rights
from app.services.hashing import compute_sha256
from app.services.incidents import record_incident
from app.services.local_setup import set_env_value
from app.services.new_pc_steps import FETCHED
from app.services.storage_places import cloud_folder_name, detect_cloud_sync_folders, is_inside

logger = logging.getLogger("solid_engine.data_move")


class DataMoveError(RuntimeError):
    """A check refused the move. The message says why in plain words."""


def check_new_data_folder(folder: Path, watched_roots: list[Path]) -> Path:
    """Refuse a target that is inside the app, a watched folder, or a cloud-synced folder, or not empty."""
    target = folder.expanduser().resolve()
    if is_inside(target, REPO_ROOT.resolve()) or target == REPO_ROOT.resolve():
        raise DataMoveError("The database folder cannot be inside the app folder.")
    for root in watched_roots:
        if is_inside(target, root.resolve()) or is_inside(root.resolve(), target):
            raise DataMoveError("The database folder cannot be inside (or hold) a watched folder.")
    synced_by = cloud_folder_name(target, detect_cloud_sync_folders())
    if synced_by:
        raise DataMoveError(
            f"The database folder cannot be inside a {synced_by} folder: it would be synced."
        )
    if target.exists() and any(target.iterdir()):
        raise DataMoveError("The database folder must be empty.")
    return target


def own_folder(folder: Path, home: Path) -> str | None:
    """The person's own folder this is in (Desktop, Documents and the like), where it is
    easily moved or tidied away."""
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        if is_inside(folder, home / name):
            return name
    return None


def database_place() -> dict[str, object]:
    """Where the database lives now, and whether it is inside the app folder or a cloud-synced folder."""
    from app.services import local_runtime as runtime

    data = runtime.data_root().resolve()
    inside_app = is_inside(data, REPO_ROOT.resolve())
    name = cloud_folder_name(data, detect_cloud_sync_folders())
    synced = [name] if name else []
    return {
        "data_folder": str(data),
        "inside_app_folder": inside_app,
        "cloud_synced_by": synced,
        "own_folder": own_folder(data, Path.home().resolve()),
        "open_to_others": [str(folder) for folder in folder_rights.shared_folders()],
        # The installed app has no console to type into, and no button for this yet.
        "move_command": ""
        if paths.BUNDLED_DIR is not None
        else "python backend/scripts/local_services.py move-data <empty folder outside the app>",
    }


async def load_watched_roots() -> list[Path]:
    """Every watched folder (from the database). Used so the target can never hold or sit in one."""
    from sqlalchemy import select

    from app.db.models import WatchedRoot
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return [Path(p) for p in (await db.scalars(select(WatchedRoot.root_path))).all()]


async def report_synced_data_folder() -> None:
    """Record an incident when the database folder is uploaded by a cloud drive. Moves nothing.

    Runs beside startup: the search happens in a thread and a failure is only logged.
    """
    from app.services import local_runtime as runtime

    try:
        name = await asyncio.to_thread(
            lambda: cloud_folder_name(runtime.data_root(), detect_cloud_sync_folders())
        )
    except Exception:
        logger.warning("Could not check for a synced database folder", exc_info=True)
        return
    if not name:
        return
    await record_incident(
        service="api",
        severity=IncidentSeverity.ERROR,
        error_code="DATA_FOLDER_SYNCED",
        message=(
            f"The database folder is inside a {name} folder, so the database is uploaded "
            "unencrypted. Move it to a folder no cloud drive syncs: close the app and follow "
            "'Move your database' on the Dashboard, which sets DATA_DIR."
        ),
    )


def move_database_folder(folder: Path, watched_roots: list[Path]) -> str:
    """Move the database and Redis data to `folder`. The old copy is renamed, never deleted."""
    # It writes DATA_DIR into the program folder, which an installed app replaces on every update.
    if paths.BUNDLED_DIR is not None:
        raise DataMoveError("The installed app cannot move its database yet. Nothing was changed.")

    from datetime import UTC, datetime

    from app.config import settings
    from app.services import local_runtime as runtime
    from app.services.database_copy import UPDATE_COPIES, backup_postgres_db

    target = check_new_data_folder(folder, watched_roots)
    target.mkdir(parents=True, exist_ok=True)
    # It was empty, so it is the app's alone. Made under a drive it would be open to every account.
    folder_rights.keep_private(target)
    dump = backup_postgres_db(str(target), keep_latest=14)
    if dump.get("status") != "ok":
        raise DataMoveError("The safety dump failed, so nothing was changed.")

    old = runtime.data_root()
    runtime.stop_redis()
    runtime.stop_postgres()
    copy_verified(old / "pgdata", target / "pgdata")
    # Database copies hold private data: they leave with the database.
    also = [name for name in ("redis-data", UPDATE_COPIES, "db_snapshots") if (old / name).is_dir()]
    for name in also:  # the safety copy above is in `db_snapshots` already
        copy_verified(old / name, target / name, into=name == "db_snapshots")

    set_env_value(REPO_ROOT / ".env", "DATA_DIR", str(target))
    settings.data_dir = str(target)
    runtime.start_postgres()
    runtime.start_redis()
    if not runtime.port_open(int(runtime.db_params()["port"])):
        raise DataMoveError("The database did not start from the new folder. Open a ticket.")

    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    kept = []
    for name in ("pgdata", *also):
        (old / name).rename(old / f"{name}.moved-{stamp}")
        kept.append(f"{name}.moved-{stamp}")
    return f"Database moved to {target}. {_left_behind(old, kept)}"


def _left_behind(old: Path, kept: list[str]) -> str:
    """Everything with private data that stays in the old folder, and whether it is uploaded."""
    from app.services.local_runtime import COPY_NAME

    patterns = (f"{COPY_NAME}*", FETCHED, "going-back-*.txt")
    kept = kept + sorted(path.name for pattern in patterns for path in old.glob(pattern))
    said = f"Left in {old} until you delete it: {', '.join(kept)}."
    if synced := cloud_folder_name(old, detect_cloud_sync_folders()):
        said += (
            f" That folder is inside a {synced} folder, so these are still uploaded "
            "unencrypted. Delete them once the app works from the new folder."
        )
    return said


def copy_verified(src: Path, dst: Path, *, into: bool = False) -> int:
    """Copy a folder and check every file's SHA-256 against the copy. Returns the number of files."""
    if not src.is_dir():
        raise DataMoveError(f"Nothing to copy at {src}.")
    shutil.copytree(src, dst, dirs_exist_ok=into)
    count = 0
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        copied = dst / path.relative_to(src)
        if not copied.is_file() or compute_sha256(path) != compute_sha256(copied):
            raise DataMoveError(f"Copy check failed for {path.name}. The original is untouched.")
        count += 1
    return count
