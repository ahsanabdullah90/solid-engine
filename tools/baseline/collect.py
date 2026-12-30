"""Read the app's database for the baseline report. Reads only, and never a name or text."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

from app.config import settings
from app.db.models import (
    ActivityEvent,
    Asset,
    DuplicateGroup,
    DuplicateMember,
    WatchedRoot,
)
from app.db.models_incidents import SystemIncident
from app.modules.search.hybrid import hybrid_search_assets
from app.services.read_result import READ_AGAIN, why_text_stays
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .core import FileRow, Rows

# Made up: they only time the search. Nothing is read from a person.
QUESTIONS = (
    "when does the insurance end",
    "electricity bill for last month",
    "meeting notes about the budget",
    "photos from the holiday",
    "warranty for the washing machine",
)
BATCH = 500
# The columns the cloud gate looks at. The path is used to tell the file's kind and is dropped.
_COLUMNS = (
    Asset.ext,
    Asset.size_bytes,
    Asset.status,
    Asset.private_found,
    Asset.read_complete,
    Asset.read_text_complete,
    Asset.read_skipped,
    Asset.reader_version,
    Asset.read_sha256,
    Asset.sha256,
    Asset.full_path,
    WatchedRoot.local_only,
)


def _held_back(row: object) -> str | None:
    asset = SimpleNamespace(**row._asdict())  # type: ignore[attr-defined]
    # None for pictures and sound: the rules for text from OCR and speech are applied to them.
    why = why_text_stays(asset)
    if why is None:
        return None
    if why == READ_AGAIN:
        return "not read yet"
    return "looks private" if asset.private_found else "not read in full"


def folder_size(folder: Path) -> int:
    total = 0
    for base, _dirs, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                continue
    return total


async def collect(db: AsyncSession) -> Rows:
    await db.execute(text("SET TRANSACTION READ ONLY"))
    rows = Rows()
    query = select(*_COLUMNS).join(WatchedRoot, Asset.root_id == WatchedRoot.id)
    async for row in await db.stream(query.execution_options(yield_per=BATCH)):
        rows.files.append(
            FileRow(
                ext=row.ext or "",
                size=row.size_bytes or 0,
                status=row.status.value,
                private_found=row.private_found,
                read_complete=row.read_complete,
                read_text_complete=row.read_text_complete,
                skipped=tuple(str(s.get("reason")) for s in row.read_skipped or []),
                local_only_folder=row.local_only,
                held_back=_held_back(row),
            )
        )
    for code, count in await db.execute(
        select(SystemIncident.error_code, func.count()).group_by(SystemIncident.error_code)
    ):
        rows.incidents.append((code, count))
    for name, result, ms, kind, target, error in await db.execute(
        select(
            ActivityEvent.name,
            ActivityEvent.result,
            ActivityEvent.duration_ms,
            ActivityEvent.target_kind,
            ActivityEvent.target_id,
            ActivityEvent.error,
        ).where(ActivityEvent.action.like("job %"), ActivityEvent.quiet.is_(False))
    ):
        file_id = target if kind == "asset" else None
        rows.jobs.append((name or "", result, ms, file_id, error))
    for kind, state, files in await db.execute(
        select(DuplicateGroup.match_type, DuplicateGroup.status, func.count(DuplicateMember.id))
        .join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
        .group_by(DuplicateGroup.id)
    ):
        rows.duplicates.append((kind.value, state.value, files))
    for question in QUESTIONS:
        started = time.perf_counter()
        # Words only: no model is loaded and nothing is sent anywhere.
        await hybrid_search_assets(db, query=question, query_embedding=None, limit=25)
        rows.search_ms.append(int((time.perf_counter() - started) * 1000))
    rows.database_bytes = await db.scalar(text("SELECT pg_database_size(current_database())"))
    rows.folder_bytes = {
        "thumbnails": folder_size(Path(settings.thumbnail_cache_dir)),
        "models": folder_size(Path(settings.models_dir)),
    }
    return rows
