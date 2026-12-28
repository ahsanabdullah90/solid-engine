"""A rescan leaves the change time of an unchanged file alone (the weekly digest counts by it).

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetStatus, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.duplicates.dedup import detect_exact_duplicates
from app.watcher.reconciler import reconcile_root, upsert_single_file

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

LONG_AGO = datetime.now(UTC) - timedelta(days=30)


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _scan(root_id: object) -> None:
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, root_id))


async def _folder(tmp_path: Path, files: dict[str, str]) -> object:
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="made-up", root_path=str(tmp_path), enabled=True, local_only=True)
        db.add(root)
        await db.commit()
        root_id = root.id
    await _scan(root_id)
    return root_id


async def _age(**values: object) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(update(Asset).values(updated_at=LONG_AGO, last_seen_at=LONG_AGO, **values))
        await db.commit()


async def _files() -> dict[str, Asset]:
    async with AsyncSessionLocal() as db:
        return {a.filename: a for a in (await db.scalars(select(Asset))).all()}


async def test_unchanged_files_keep_their_change_time(tmp_path: Path) -> None:
    # "setup.exe" is only listed; the two text files are waiting to be read.
    root_id = await _folder(tmp_path, {"a.txt": "one", "b.txt": "three", "setup.exe": "bytes"})
    await _age()

    await _scan(root_id)

    files = await _files()
    assert len(files) == 3
    for asset in files.values():
        assert asset.updated_at == LONG_AGO, asset.filename
        assert asset.last_seen_at > LONG_AGO, asset.filename


async def test_noting_the_work_level_is_not_a_change(tmp_path: Path) -> None:
    root_id = await _folder(tmp_path, {"a.txt": "one"})
    await _age(work_level=None, status=AssetStatus.INDEXED)  # a row from before levels were kept

    await _scan(root_id)

    asset = (await _files())["a.txt"]
    assert asset.work_level is not None
    assert asset.updated_at == LONG_AGO


async def test_a_changed_or_returned_file_gets_a_new_change_time(tmp_path: Path) -> None:
    root_id = await _folder(tmp_path, {"a.txt": "one", "b.txt": "three"})
    (tmp_path / "b.txt").rename(tmp_path.parent / f"{tmp_path.name}-away.txt")
    await _scan(root_id)
    await _age()
    (tmp_path / "a.txt").write_text("rewritten, and longer", encoding="utf-8")
    (tmp_path.parent / f"{tmp_path.name}-away.txt").rename(tmp_path / "b.txt")

    await _scan(root_id)

    for asset in (await _files()).values():
        assert asset.updated_at > LONG_AGO, asset.filename
        assert asset.status != AssetStatus.MISSING


async def test_comparing_a_new_copy_does_not_touch_the_old_file(tmp_path: Path) -> None:
    root_id = await _folder(tmp_path, {"a.txt": "the same words"})
    await _age()
    (tmp_path / "copy.txt").write_text("the same words", encoding="utf-8")

    await _scan(root_id)

    files = await _files()
    assert files["a.txt"].sha256 and files["a.txt"].sha256 == files["copy.txt"].sha256
    assert files["a.txt"].updated_at == LONG_AGO


async def _set_aside_elsewhere(filename: str, when: datetime) -> None:
    """The owner quarantines a file while another session is still working on it."""
    async with AsyncSessionLocal() as other:
        await other.execute(
            update(Asset)
            .where(Asset.filename == filename)
            .values(status=AssetStatus.QUARANTINED, updated_at=when)
        )
        await other.commit()


async def test_a_scan_does_not_write_an_old_time_over_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_id = await _folder(tmp_path, {"a.txt": "one"})
    await _age()
    set_aside_at = datetime.now(UTC)

    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, root_id)
        load = db.scalar

        async def load_then_set_aside(statement: object) -> object:
            found = await load(statement)
            if isinstance(found, Asset):
                await _set_aside_elsewhere("a.txt", set_aside_at)
            return found

        monkeypatch.setattr(db, "scalar", load_then_set_aside)
        await upsert_single_file(db, root, tmp_path / "a.txt")

    asset = (await _files())["a.txt"]
    assert asset.status == AssetStatus.QUARANTINED
    assert asset.updated_at == set_aside_at
    assert asset.last_seen_at > LONG_AGO


async def test_hashing_does_not_write_an_old_time_over_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _folder(tmp_path, {"a.txt": "the same words", "copy.txt": "the same words"})
    await _age(sha256=None)
    set_aside_at = datetime.now(UTC)

    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.filename == "copy.txt"))
        load = db.scalars

        async def load_then_set_aside(statement: object) -> object:
            monkeypatch.setattr(db, "scalars", load)  # only the first load: the other copies
            found = await load(statement)
            await _set_aside_elsewhere("a.txt", set_aside_at)
            return found

        monkeypatch.setattr(db, "scalars", load_then_set_aside)
        await detect_exact_duplicates(db, asset)
        await db.commit()

    old = (await _files())["a.txt"]
    assert old.sha256
    assert old.updated_at == set_aside_at
