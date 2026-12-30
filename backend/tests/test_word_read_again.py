"""A Word file indexed before the app read all its parts gets their words into search."""

from __future__ import annotations

from pathlib import Path

from reading_set.build import word
from sqlalchemy import select
from test_module_catch_up import _database as _database
from test_rename_recovery import pytestmark as pytestmark  # needs a database

from app.db.models import Asset, AssetChunk, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.services.hashing import compute_sha256
from app.workers import arq_worker


async def test_the_header_of_an_old_word_file_becomes_searchable(tmp_path: Path) -> None:
    path = tmp_path / "letter.docx"
    word(["About the garden."], header="Greenfield allotments").write(path)
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(tmp_path.resolve()))
        db.add(root)
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(path),
            filename=path.name,
            ext=".docx",
            size_bytes=path.stat().st_size,
            sha256=compute_sha256(path),
            status=AssetStatus.INDEXED,
            text_source="file",
            extracted_text_preview="About the garden.",
        )
        db.add(asset)
        await db.commit()
        changed = asset.updated_at

    await arq_worker.read_again_job({})

    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset))
        assert "Greenfield allotments" in (asset.extracted_text_preview or "")
        chunks = await db.scalars(select(AssetChunk.content))
        assert any("Greenfield" in content for content in chunks)
        headed = select(AssetChunk.content).where(AssetChunk.heading == "Header")
        assert "Greenfield" in (await db.scalar(headed) or "")
        assert asset.updated_at == changed and asset.text_source == "file"


async def test_passages_of_an_earlier_version_do_not_stay(tmp_path: Path) -> None:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(tmp_path.resolve()))
        db.add(root)
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(tmp_path / "a.docx"),
            filename="a.docx",
            ext=".docx",
            size_bytes=1,
            status=AssetStatus.INDEXED,
        )
        db.add(asset)
        await db.flush()
        db.add(AssetChunk(asset_id=asset.id, chunk_index=0, content="old account words"))
        await arq_worker.store_text(db, asset, "", [])
        await db.commit()
        assert not list(await db.scalars(select(AssetChunk.content)))
