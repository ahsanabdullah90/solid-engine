"""A file renamed after a move keeps its record and links."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models
from app.db.session import AsyncSessionLocal, engine
from app.modules.cloud_storage.routes_cloud import _upload_block_reason
from app.modules.sorting.send_gate import _folder_now_private
from app.services.executor import SafeExecutor
from app.watcher.reconciler import upsert_single_file

pytestmark = [needs_database, pytest.mark.usefixtures("client")]


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


async def _moved_out_of_private(tmp_path: Path) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, Path]:
    """A file of a private folder, moved by the app into one that is not."""
    private, other = tmp_path / "private", tmp_path / "other_100%"
    private.mkdir()
    other.mkdir()
    (private / "note.txt").write_text("the same words in every version", encoding="utf-8")
    mark = uuid.uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        first = models.WatchedRoot(name=f"a{mark}", root_path=str(private), local_only=True)
        second = models.WatchedRoot(name=f"b{mark}", root_path=str(other), local_only=False)
        db.add_all([first, second])
        await db.commit()
        asset = await upsert_single_file(db, first, private / "note.txt")
        assert asset is not None
        await SafeExecutor.move_asset(db, asset, other / "note.txt")
        await db.refresh(asset)
        assert asset.sha256, "the move records the content's hash"
        return asset.id, first.id, second.id, other


async def _seen(root_id: uuid.UUID, path: Path) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        root = await db.get(models.WatchedRoot, root_id)
        asset = await upsert_single_file(db, root, path)
        assert asset is not None
        return asset.id


async def test_renamed_and_moved_again_outside_the_app_it_stays_private(tmp_path: Path) -> None:
    asset_id, private_id, other_id, other = await _moved_out_of_private(tmp_path)

    (other / "note.txt").rename(other / "renamed.txt")
    assert await _seen(other_id, other / "renamed.txt") == asset_id

    (other / "sub").mkdir()
    (other / "renamed.txt").rename(other / "sub" / "renamed.txt")
    assert await _seen(other_id, other / "sub" / "renamed.txt") == asset_id

    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, asset_id)
        assert asset.root_id == private_id
        assert asset.full_path == str((other / "sub" / "renamed.txt").resolve())
        assert "local_only" in await _upload_block_reason(db, asset)
    assert await _folder_now_private(str(asset_id))


async def test_other_content_gets_its_own_record(tmp_path: Path) -> None:
    asset_id, _, other_id, other = await _moved_out_of_private(tmp_path)

    (other / "note.txt").unlink()
    (other / "new.txt").write_text("other words, of the same length!", encoding="utf-8")

    assert await _seen(other_id, other / "new.txt") != asset_id
