"""Ingestion insights (files indexed per day) and safe browser file drops into a watched folder."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, WatchedRoot
from app.services.executor import _unique_destination, fit_name, temp_name

MAX_DROP_BYTES = 2 * 1024**3  # 2 GiB per dropped file
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class DropError(ValueError):
    """The dropped file was rejected (bad name, too large, root unavailable)."""


async def ingestion_by_day(
    db: AsyncSession, days: int = 7, *, today: date | None = None
) -> list[dict[str, Any]]:
    """Files first seen per UTC day for the last `days` days (zero-filled), oldest first."""
    today = today or datetime.now(UTC).date()
    start = today - timedelta(days=days - 1)
    start_dt = datetime(start.year, start.month, start.day, tzinfo=UTC)
    day_col = cast(func.timezone("UTC", Asset.created_at), Date)
    rows = (
        await db.execute(
            select(day_col, func.count(), func.coalesce(func.sum(Asset.size_bytes), 0))
            .where(Asset.created_at >= start_dt)
            .group_by(day_col)
        )
    ).all()
    by_day = {d: (int(n), int(size)) for d, n, size in rows}
    out = []
    for i in range(days):
        d = start + timedelta(days=i)
        n, size = by_day.get(d, (0, 0))
        out.append({"date": d.isoformat(), "files": n, "bytes": size})
    return out


def sanitize_drop_filename(raw: str | None) -> str:
    """Keep only a plain file name: no folders, no traversal, no reserved Windows names."""
    name = Path((raw or "").replace("\\", "/")).name.strip().strip(".")
    name = "".join(ch for ch in name if ch not in '<>:"|?*' and ord(ch) >= 32)
    if not name:
        raise DropError("The file needs a name.")
    if Path(name).stem.upper() in _WINDOWS_RESERVED:
        raise DropError(f"'{name}' is a reserved file name.")
    return fit_name(Path(name).stem, Path(name).suffix)


def _publish_without_overwrite(tmp: Path, dest: Path) -> Path:
    """Atomically give the temp file its final name, failing (and retrying a new name) if taken."""
    for _ in range(50):
        final = _unique_destination(dest)
        try:
            if os.name == "nt":
                os.rename(tmp, final)  # Windows rename never replaces an existing file
            else:
                os.link(tmp, final)  # link fails if `final` exists; then drop the temp name
                tmp.unlink()
            return final
        except FileExistsError:
            continue
    raise DropError("Could not find a free file name.")


async def save_dropped_file(
    root: WatchedRoot, raw_name: str | None, chunks: AsyncIterator[bytes]
) -> Path:
    """Stream an upload into the root folder without ever overwriting an existing file."""
    if not root.enabled:
        raise DropError("This watched folder is paused.")
    root_dir = Path(root.root_path)
    if not root_dir.is_dir():
        raise DropError("This watched folder is not reachable (drive offline?).")

    dest = _unique_destination(root_dir / sanitize_drop_filename(raw_name))
    tmp = dest.with_name(temp_name(dest.name, ".solid_tmp"))
    written = 0
    try:
        with tmp.open("xb") as fh:
            async for chunk in chunks:
                written += len(chunk)
                if written > MAX_DROP_BYTES:
                    raise DropError("File is larger than the 2 GB drop limit.")
                fh.write(chunk)
        return _publish_without_overwrite(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()  # our own partial temp file, never a user asset
