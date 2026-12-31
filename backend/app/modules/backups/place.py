"""Choosing the backup place: validation of the folder and read-only suggestions."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WatchedRoot
from app.modules.backups.runner import APP_ROOT, is_rclone_remote
from app.move_state import belongs_to_moved_copy
from app.paths import DATA_HOME
from app.services.storage_places import detect_cloud_sync_folders, is_inside, plain_path


class BackupPlaceError(ValueError):
    """The chosen backup place cannot be used; the message is shown to the user as is."""


async def validate_backup_target(db: AsyncSession, raw: str) -> str:
    """Return the cleaned backup place, or raise BackupPlaceError with a plain reason.

    An empty value is allowed and switches backups off.
    """
    value = (raw or "").strip().strip('"')
    if not value:
        return ""
    if is_rclone_remote(value):
        if shutil.which("rclone") is None:
            raise BackupPlaceError("rclone is not installed, so a cloud remote cannot be used yet.")
        return value
    try:
        path = Path(plain_path(value)).expanduser()
    except ValueError as exc:
        raise BackupPlaceError("Use a folder's full path, for example D:\\Backups.") from exc
    if not path.is_absolute():
        raise BackupPlaceError("Use the full folder path, for example D:\\Backups.")
    if not path.is_dir():
        raise BackupPlaceError("That folder does not exist. Create it first, then try again.")
    resolved = path.resolve()
    if not os.access(resolved, os.W_OK):
        raise BackupPlaceError("Solid Engine cannot write to that folder.")
    try:
        with tempfile.TemporaryFile(dir=resolved):  # removes itself on close
            pass
    except OSError as exc:
        raise BackupPlaceError(
            f"Solid Engine cannot write to that folder ({exc.strerror})."
        ) from exc
    if is_inside(resolved, APP_ROOT) or is_inside(resolved, DATA_HOME):
        raise BackupPlaceError("Choose a folder outside the Solid Engine program folder.")
    if belongs_to_moved_copy(resolved):
        raise BackupPlaceError(
            "That folder belongs to a copy of Solid Engine whose data was moved. Choose another."
        )
    for root in (await db.scalars(select(WatchedRoot))).all():
        if is_inside(resolved, Path(root.root_path)):
            raise BackupPlaceError(
                f"That folder is inside the watched folder '{root.name}'. "
                "Backups must live somewhere that is not watched."
            )
    return str(resolved)


def suggest_backup_places() -> dict[str, list[dict[str, Any]]]:
    """Other drives with free space and cloud-drive folders on this PC. Detection only."""
    from app.services.storage_volumes import detect_local_volumes

    # The drives the app and its data are on. An installed app's data may be on another one.
    taken = {os.path.splitdrive(str(p))[0].upper() for p in (APP_ROOT, DATA_HOME)} - {""}
    cloud_folders = detect_cloud_sync_folders()
    # A whole drive that a cloud app uploads (Google Drive's own) is offered once, as that.
    uploaded = {os.path.normcase(os.path.join(c["path"], "")) for c in cloud_folders}
    drives: list[dict[str, Any]] = []
    for vol in detect_local_volumes():
        if vol.mount_point[:2].upper() in taken:
            continue  # the same drive as the app or its data is not a safe second copy
        if os.path.normcase(os.path.join(vol.mount_point, "")) in uploaded:
            continue
        total = vol.total_bytes or 0
        used = vol.used_bytes or 0
        drives.append(
            {
                "path": vol.mount_point,
                "label": vol.label,
                "removable": vol.kind.value == "REMOVABLE",
                "free_bytes": max(0, total - used),
                "total_bytes": total,
            }
        )
    drives.sort(key=lambda d: d["free_bytes"], reverse=True)
    return {"drives": drives, "cloud_folders": cloud_folders}
