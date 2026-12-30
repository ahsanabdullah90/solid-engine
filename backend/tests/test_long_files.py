"""A long file is searched to its end; what may leave this computer is as it was."""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import func, select
from test_module_catch_up import _database as _database
from test_rename_recovery import pytestmark as pytestmark  # needs a database

from app.db.models import Asset, AssetChunk, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.modules.expiry_dates.tracker import _asset_text
from app.services.extractors import CHECKED_CHUNKS, STORED_CHUNKS, extract_content_cpu
from app.services.hashing import compute_sha256
from app.workers import arq_worker

LAST = "the zeppelin mooring mast"


def _long(folder: Path, name: str = "long.txt") -> Path:
    path = folder / name
    path.write_text("The garden needs water in the evening. " * 7_500 + LAST, encoding="utf-8")
    return path


def test_the_end_of_a_hundred_pages_is_in_a_passage(tmp_path: Path) -> None:
    found = extract_content_cpu(_long(tmp_path), asset_id="x", thumbnail_cache_dir=tmp_path)
    assert len(found.text) > 290_000 and LAST in found.chunks[-1].content
    assert CHECKED_CHUNKS < len(found.chunks) <= STORED_CHUNKS


async def _asset(path: Path, **values: object) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(path.parent.resolve()), local_only=False)
        db.add(root)
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(path),
            filename=path.name,
            ext=path.suffix,
            size_bytes=path.stat().st_size,
            sha256=compute_sha256(path),
            status=AssetStatus.INDEXED,
            text_source="file",
            **values,
        )
        db.add(asset)
        await db.commit()
        return asset.id


async def test_a_long_file_read_earlier_gets_its_later_passages(tmp_path: Path) -> None:
    asset_id = await _asset(_long(tmp_path), extracted_text_preview="The garden")

    await arq_worker.read_again_job({})

    async with AsyncSessionLocal() as db:
        mine = AssetChunk.asset_id == asset_id
        assert await db.scalar(select(func.count()).select_from(AssetChunk).where(mine)) > 200
        assert await db.scalar(select(AssetChunk.id).where(mine, AssetChunk.content.contains(LAST)))
        # What an AI in the cloud may be given for a date ends where it always did.
        asset = await db.get(Asset, asset_id)
        assert asset is not None and LAST not in await _asset_text(db, asset)
