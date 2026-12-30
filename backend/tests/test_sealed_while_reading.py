
"""A file sealed while its scanned pages are being stored keeps none of the text."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from test_module_catch_up import _database as _database
from test_rename_recovery import pytestmark as pytestmark  # needs a database

from app.db.models import Asset, AssetChunk, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.services import read_result
from app.services.forget import forget_content
from app.services.hashing import compute_sha256
from app.services.readers.result import ReadResult
from app.workers import arq_worker


async def test_a_seal_waits_for_the_pages_and_then_removes_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"%PDF-1.4 made up")
    asset_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(tmp_path.resolve()))
        db.add(root)
        await db.flush()
        db.add(
            Asset(
                id=asset_id,
                root_id=root.id,
                full_path=str(path),
                filename=path.name,
                ext=".pdf",
                size_bytes=path.stat().st_size,
                sha256=compute_sha256(path),
                status=AssetStatus.INDEXED,
                text_source="waiting_ocr",
            )
        )
        await db.commit()

    found = ReadResult(
        text="the account page",
        private_found=True,
        skipped=(),
        complete=False,
        text_complete=True,
        sha256=compute_sha256(path),
        read_by="tesseract",
    )
    monkeypatch.setattr(read_result.reader_process, "read", lambda p, limits=None: found)

    async def seal() -> None:
        async with AsyncSessionLocal() as other:
            asset = await other.get(Asset, asset_id)
            asset.status = AssetStatus.ARCHIVED
            await forget_content(other, asset)
            await other.commit()

    sealing: list[asyncio.Task] = []
    store = arq_worker.store_text

    async def sealed_meanwhile(db, asset, text, chunks):
        sealing.append(asyncio.create_task(seal()))
        await asyncio.sleep(1)
        assert not sealing[0].done(), "the seal did not wait for the job"
        await store(db, asset, text, chunks)

    monkeypatch.setattr(arq_worker, "store_text", sealed_meanwhile)

    await arq_worker.read_again_job({})
    await sealing[0]

    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        assert asset.status == AssetStatus.ARCHIVED
        assert asset.extracted_text_preview is None and asset.text_source is None
        assert await db.scalar(select(func.count()).select_from(AssetChunk)) == 0
