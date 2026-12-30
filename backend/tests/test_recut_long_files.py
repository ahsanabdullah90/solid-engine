"""A file that kept only an earlier version's passages is cut again when it is read again."""

from __future__ import annotations

from pathlib import Path

import pytest
from reading_set.build import pdf, word
from sqlalchemy import select
from test_module_catch_up import _database as _database
from test_rename_recovery import pytestmark as pytestmark  # needs a database

from app.db.models import Asset, AssetChunk, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.services.hashing import compute_sha256
from app.services.readers.items import Part
from app.services.readers.result import ReadResult, Section
from app.workers import arq_worker


async def _indexed_earlier(path: Path, kept: int) -> None:
    """The file as an earlier version of the app left it: its first `kept` passages."""
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(path.parent.resolve()))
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
            extracted_text_preview="as before",
        )
        db.add(asset)
        await db.flush()
        for number in range(kept):
            db.add(AssetChunk(asset_id=asset.id, chunk_index=number, content=f"old {number}"))
        await db.commit()


async def _passages() -> list[tuple[str, str]]:
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(AssetChunk.id, AssetChunk.content).order_by(AssetChunk.chunk_index)
        )
        return [(str(key), content) for key, content in rows.all()]


def _pages(path: Path, count: int) -> None:
    pdf(path, [f"Page {n} of the manual" for n in range(1, count)] + ["The last quince gasket"])


@pytest.mark.parametrize("name", ["manual.pdf", "manual.docx"])
async def test_a_short_file_of_many_passages_is_cut_again(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    if path.suffix == ".pdf":
        _pages(path, 30)
    else:
        word([f"Line {n} of the manual " * 40 for n in range(30)] + ["quince gasket"]).write(path)
    await _indexed_earlier(path, 24)

    await arq_worker.read_again_job({})

    found = await _passages()
    assert len(found) > 24 and any("quince" in content for _, content in found)


async def test_a_file_of_exactly_24_passages_is_cut_once(tmp_path: Path) -> None:
    _pages(tmp_path / "manual.pdf", 24)
    await _indexed_earlier(tmp_path / "manual.pdf", 24)

    await arq_worker.read_again_job({})
    first = await _passages()
    await arq_worker.read_again_job({})

    assert len(first) == 24 and "quince" in first[-1][1]
    assert await _passages() == first  # the same rows: not written a second time


async def test_a_file_below_the_old_limit_is_left_alone(tmp_path: Path) -> None:
    _pages(tmp_path / "manual.pdf", 23)
    await _indexed_earlier(tmp_path / "manual.pdf", 23)
    before = await _passages()

    await arq_worker.read_again_job({})

    assert await _passages() == before


@pytest.mark.parametrize(("stored_by", "cut_again"), [("tesseract", True), ("docling", False)])
async def test_a_cut_scan_is_replaced_only_by_the_same_reader(
    tmp_path: Path, stored_by: str, cut_again: bool
) -> None:
    (tmp_path / "scan.pdf").write_bytes(b"made up")
    await _indexed_earlier(tmp_path / "scan.pdf", 24)
    whole = ReadResult(
        text="the quince gasket",
        private_found=False,
        skipped=(),
        complete=True,
        text_complete=True,
        read_by="tesseract",
        sections=(Section(Part.BODY, 30, "the quince gasket"),),
    )
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset))
        asset.text_source = stored_by
        await arq_worker._keep_new_text(db, asset, whole)
        await db.commit()

    found = await _passages()
    assert (len(found) == 1) is cut_again
    async with AsyncSessionLocal() as db:
        assert (await db.scalar(select(Asset))).text_source == stored_by
