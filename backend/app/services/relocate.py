"""Re-point a watched folder whose drive letter changed, with its files, in one transaction.

Only runs when the new folder carries this folder's own signed marker. A verified database dump is
taken first. If anything fails, nothing is changed.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, WatchedRoot
from app.services.database_copy import backup_postgres_db
from app.services.folder_records import keep_copies, move_records
from app.services.local_runtime import data_root
from app.services.root_marker import check_marker


class RelocateError(ValueError):
    """A check refused the move. The message says why in plain words."""


async def relocate_root(db: AsyncSession, root: WatchedRoot, new_path: Path) -> dict[str, Any]:
    old = root.root_path
    new = str(new_path.resolve())
    if old == new:
        raise RelocateError("The folder is already at that place.")
    if not new_path.is_dir():
        raise RelocateError("The new folder does not exist.")
    if check_marker(new_path, str(root.id)) != "ok":
        raise RelocateError("The new folder is not this folder: its signed marker does not match.")

    keep = await keep_copies(db)
    dump = await asyncio.to_thread(backup_postgres_db, str(data_root()), keep_latest=keep)
    if dump.get("status") != "ok":
        raise RelocateError("The safety dump failed, so nothing was changed.")

    files, nested = await move_records(db, root, new)
    root.root_path = new
    db.add(
        AuditLog(
            action_type="ROOT_RELOCATED",
            source_path=old,
            dest_path=new,
            details={
                "root_id": str(root.id),
                "files_updated": files,
                "nested": nested,
                "at": datetime.now(UTC).isoformat(),
            },
            reversible=False,
        )
    )
    await db.commit()
    return {"root_id": str(root.id), "new_path": new, "files_updated": files}
