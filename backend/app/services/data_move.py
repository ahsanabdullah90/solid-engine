"""Move the database and Redis data out of the app folder, with checks before and after.

Nothing here runs on your live data by itself: the CLI command `move-data` runs it, and only after you
approve a target folder. Every step either checks or refuses.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from app.config import REPO_ROOT
from app.services.backup_runner import _is_inside, detect_cloud_sync_folders
from app.services.hashing import compute_sha256


class DataMoveError(RuntimeError):
    """A check refused the move. The message says why in plain words."""


def check_new_data_folder(folder: Path, watched_roots: list[Path]) -> Path:
    """Refuse a target that is inside the app, a watched folder, or a cloud-synced folder, or not empty."""
    target = folder.expanduser().resolve()
    if _is_inside(target, REPO_ROOT.resolve()) or target == REPO_ROOT.resolve():
        raise DataMoveError("The database folder cannot be inside the app folder.")
    for root in watched_roots:
        if _is_inside(target, root.resolve()) or _is_inside(root.resolve(), target):
            raise DataMoveError("The database folder cannot be inside (or hold) a watched folder.")
    for item in detect_cloud_sync_folders():
        if _is_inside(target, Path(item["path"])):
            raise DataMoveError(
                f"The database folder cannot be inside a {item['name']} folder: it would be synced."
            )
    if target.exists() and any(target.iterdir()):
        raise DataMoveError("The database folder must be empty.")
    return target


def database_place() -> dict[str, object]:
    """Where the database lives now, and whether it is inside the app folder or a cloud-synced folder."""
    from app.services import local_runtime as runtime

    data = runtime.data_root().resolve()
    inside_app = _is_inside(data, REPO_ROOT.resolve())
    synced = [
        item["name"] for item in detect_cloud_sync_folders() if _is_inside(data, Path(item["path"]))
    ]
    return {
        "data_folder": str(data),
        "inside_app_folder": inside_app,
        "cloud_synced_by": synced,
        "move_command": "python backend/scripts/local_services.py move-data <empty folder outside the app>",
    }


async def load_watched_roots() -> list[Path]:
    """Every watched folder (from the database). Used so the target can never hold or sit in one."""
    from sqlalchemy import select

    from app.db.models import WatchedRoot
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return [Path(p) for p in (await db.scalars(select(WatchedRoot.root_path))).all()]


def set_env_value(env_file: Path, key: str, value: str) -> None:
    """Set KEY=value in the .env file, keeping every other line."""
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    out = [line for line in lines if not line.startswith(f"{key}=")]
    out.append(f"{key}={value}")
    env_file.write_text("\n".join(out) + "\n", encoding="utf-8")


def move_database_folder(folder: Path, watched_roots: list[Path]) -> str:
    """Move the database and Redis data to `folder`. The old copy is renamed, never deleted."""
    from datetime import UTC, datetime

    from app.config import settings
    from app.services import local_runtime as runtime
    from app.services.backup_runner import backup_postgres_db

    target = check_new_data_folder(folder, watched_roots)
    target.mkdir(parents=True, exist_ok=True)
    dump = backup_postgres_db(str(target), keep_latest=14)
    if dump.get("status") != "ok":
        raise DataMoveError("The safety dump failed, so nothing was changed.")

    old = runtime.data_root()
    runtime.stop_redis()
    runtime.stop_postgres()
    copy_verified(old / "pgdata", target / "pgdata")
    if (old / "redis-data").is_dir():
        copy_verified(old / "redis-data", target / "redis-data")

    set_env_value(REPO_ROOT / ".env", "DATA_DIR", str(target))
    settings.data_dir = str(target)
    runtime.start_postgres()
    runtime.start_redis()
    if not runtime.port_open(int(runtime.db_params()["port"])):
        raise DataMoveError("The database did not start from the new folder. Open a ticket.")

    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    (old / "pgdata").rename(old / f"pgdata.moved-{stamp}")
    return f"Database moved to {target}. The old copy is kept as pgdata.moved-{stamp} until you delete it."


def copy_verified(src: Path, dst: Path) -> int:
    """Copy a folder and check every file's SHA-256 against the copy. Returns the number of files."""
    if not src.is_dir():
        raise DataMoveError(f"Nothing to copy at {src}.")
    shutil.copytree(src, dst, dirs_exist_ok=False)
    count = 0
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        copied = dst / path.relative_to(src)
        if not copied.is_file() or compute_sha256(path) != compute_sha256(copied):
            raise DataMoveError(f"Copy check failed for {path.name}. The original is untouched.")
        count += 1
    return count
