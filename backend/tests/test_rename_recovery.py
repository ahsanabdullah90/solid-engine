"""A file renamed or moved outside the app keeps its project links, and its place in the Inbox.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fresh_database import empty_tables
from sqlalchemy import func, select, update
from sqlalchemy.engine import make_url

from app.api import routes
from app.api.schemas import WatchedRootUpdate
from app.config import settings
from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    LinkSource,
    LinkTargetType,
    Project,
    WatchedRoot,
)
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.session import AsyncSessionLocal, engine
from app.services.folder_guard import paused_as_away
from app.watcher import reconciler
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    await empty_tables()
    yield
    await engine.dispose()


async def _add_root(folder: Path, **fields: object) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="docs", root_path=str(folder.resolve()), **fields)
        db.add(root)
        await db.commit()
        return root.id


async def _scan(root_id: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, root_id)
        await reconciler.reconcile_root(db, root)


async def _asset(path: Path) -> Asset:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(select(Asset).where(Asset.full_path == str(path.resolve())))
        ).scalar_one()


async def _count() -> int:
    async with AsyncSessionLocal() as db:
        return await db.scalar(select(func.count(Asset.id)))


async def _link(asset_id: uuid.UUID, status: AssetStatus = AssetStatus.LINKED) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        project = Project(name="Renovation", slug="renovation")
        db.add(project)
        await db.flush()
        db.add(
            AssetLink(
                asset_id=asset_id,
                target_type=LinkTargetType.PROJECT,
                target_id=project.id,
                confidence=1.0,
                source=LinkSource.USER,
                verified_by_user=True,
            )
        )
        (await db.get(Asset, asset_id)).status = status
        await db.commit()
        return project.id


async def _links_of(asset_id: uuid.UUID) -> int:
    async with AsyncSessionLocal() as db:
        return await db.scalar(
            select(func.count(AssetLink.id)).where(AssetLink.asset_id == asset_id)
        )


async def _set_status(asset_id: uuid.UUID, status: AssetStatus) -> None:
    async with AsyncSessionLocal() as db:
        (await db.get(Asset, asset_id)).status = status
        await db.commit()


async def _read(asset_id: uuid.UUID) -> None:
    await arq_worker.extract_and_embed_job({}, str(asset_id))


async def _listed_read_and_linked(tmp_path: Path) -> tuple[uuid.UUID, Path, uuid.UUID]:
    root_id = await _add_root(tmp_path)
    old = tmp_path / "quote.txt"
    old.write_text("Kitchen quote: cabinets and worktop.", encoding="utf-8")
    await _scan(root_id)
    asset = await _asset(old)
    await _read(asset.id)
    await _link(asset.id)
    return root_id, old, asset.id


# --------------------------------------------------------------------------- B1


async def test_rename_outside_the_app_keeps_the_links(tmp_path: Path) -> None:
    root_id, old, asset_id = await _listed_read_and_linked(tmp_path)
    new = tmp_path / "kitchen quote 2026.txt"
    old.rename(new)

    await _scan(root_id)

    moved = await _asset(new)
    assert moved.id == asset_id
    assert moved.filename == new.name
    assert moved.status == AssetStatus.LINKED
    assert await _links_of(asset_id) == 1
    assert await _count() == 1
    async with AsyncSessionLocal() as db:
        actions = list((await db.scalars(select(AuditLog.action_type))).all())
    assert actions == ["EXTERNAL_MOVE_DETECTED"]


async def test_a_copy_does_not_take_the_links_from_the_original(tmp_path: Path) -> None:
    root_id, old, asset_id = await _listed_read_and_linked(tmp_path)
    copy = tmp_path / "quote copy.txt"
    copy.write_bytes(old.read_bytes())

    await _scan(root_id)

    assert (await _asset(old)).id == asset_id
    assert (await _asset(copy)).id != asset_id
    assert await _links_of(asset_id) == 1


async def test_reading_a_file_records_its_sha256(tmp_path: Path) -> None:
    root_id = await _add_root(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("hello", encoding="utf-8")
    await _scan(root_id)
    await _read((await _asset(f)).id)
    assert (await _asset(f)).sha256 == reconciler.compute_sha256(f)


async def test_backfill_hashes_existing_rows_but_never_listed_or_cloud_only_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "listed").mkdir()
    (tmp_path / "later-listed").mkdir()
    root_id = await _add_root(tmp_path, folder_levels={"listed": "list"})
    plain = tmp_path / "plain.txt"
    listed = tmp_path / "listed" / "big.txt"
    later = tmp_path / "later-listed" / "b.txt"
    cloud = tmp_path / "cloud.txt"
    for n, f in enumerate((plain, listed, later, cloud)):
        f.write_text("x" * (n + 1), encoding="utf-8")
    await _scan(root_id)
    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, root_id)
        root.folder_levels = {"listed": "list", "later-listed": "list"}  # not rescanned yet
        await db.commit()

    # cloud.txt becomes a cloud placeholder after it was listed
    cloud_inode = cloud.stat().st_ino
    monkeypatch.setattr(
        reconciler, "is_online_only", lambda st: getattr(st, "st_ino", None) == cloud_inode
    )
    opened: list[str] = []
    real = reconciler.compute_sha256

    def recording(path: str | Path) -> str | None:
        opened.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(reconciler, "compute_sha256", recording)

    result = await arq_worker.fill_missing_hashes_job({})

    assert result == {"status": "ok", "hashed": 1}
    assert opened == ["plain.txt"]
    assert (await _asset(plain)).sha256 == real(plain)
    assert (await _asset(listed)).sha256 is None
    assert (await _asset(later)).sha256 is None
    assert (await _asset(cloud)).sha256 is None


async def test_backfill_gets_past_files_it_cannot_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_id = await _add_root(tmp_path)
    for n in range(7):
        (tmp_path / f"{n}.txt").write_text("y" * (n + 1), encoding="utf-8")
    await _scan(root_id)
    real = reconciler.compute_sha256
    monkeypatch.setattr(
        reconciler, "compute_sha256", lambda p: None if Path(p).name < "5" else real(p)
    )
    monkeypatch.setattr(arq_worker, "HASH_BATCH", 2)

    result = await arq_worker.fill_missing_hashes_job({})

    assert result == {"status": "ok", "hashed": 2}


async def test_backfilled_row_is_recovered_after_a_rename(tmp_path: Path) -> None:
    root_id = await _add_root(tmp_path)
    old = tmp_path / "old.txt"
    old.write_text("indexed before hashes were kept", encoding="utf-8")
    await _scan(root_id)
    asset_id = (await _asset(old)).id
    await _link(asset_id)

    await arq_worker.fill_missing_hashes_job({})
    old.rename(tmp_path / "new.txt")
    await _scan(root_id)

    assert (await _asset(tmp_path / "new.txt")).id == asset_id


def test_backfill_is_scheduled() -> None:
    jobs = [c.coroutine.__wrapped__ for c in arq_worker.WorkerSettings.cron_jobs]
    assert arq_worker.fill_missing_hashes_job in jobs
    assert arq_worker.fill_missing_hashes_job in [
        j.__wrapped__ for j in arq_worker.WorkerSettings.functions
    ]


# --------------------------------------------------------------------------- B2


@pytest.mark.parametrize("delete_first", [True, False])
async def test_live_rename_is_recovered_whichever_event_arrives_first(
    tmp_path: Path, delete_first: bool
) -> None:
    root_id, old, asset_id = await _listed_read_and_linked(tmp_path)
    new = tmp_path / "renamed.txt"
    old.rename(new)

    steps = [
        lambda: arq_worker.handle_deleted_path_job({}, str(root_id), str(old.resolve())),
        lambda: arq_worker.ingest_file_job({}, str(root_id), str(new)),
    ]
    for step in steps if delete_first else reversed(steps):
        await step()

    moved = await _asset(new)
    assert moved.id == asset_id
    assert moved.status == AssetStatus.LINKED
    assert moved.missing_since is None
    assert moved.status_before_missing is None
    assert await _count() == 1


@pytest.mark.parametrize("status", [AssetStatus.LINKED, AssetStatus.INBOX, AssetStatus.INDEXED])
@pytest.mark.parametrize("noticed_by", ["watcher", "scan"])
async def test_a_returning_file_gets_its_earlier_status_back(
    tmp_path: Path, status: AssetStatus, noticed_by: str
) -> None:
    root_id = await _add_root(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("back soon", encoding="utf-8")
    await _scan(root_id)
    asset_id = (await _asset(f)).id
    await _read(asset_id)
    await _set_status(asset_id, status)
    away = tmp_path.parent / f"away-{uuid.uuid4().hex}.txt"
    f.rename(away)

    if noticed_by == "watcher":
        await arq_worker.handle_deleted_path_job({}, str(root_id), str(f.resolve()))
    else:
        await _scan(root_id)
    # Noticing it again must not overwrite the saved status with MISSING.
    await arq_worker.handle_deleted_path_job({}, str(root_id), str(f.resolve()))
    await _scan(root_id)
    gone = await _asset(f)
    assert gone.status == AssetStatus.MISSING
    assert gone.status_before_missing == status

    away.rename(f)
    await _scan(root_id)

    back = await _asset(f)
    assert back.status == status
    assert back.status_before_missing is None
    assert back.missing_since is None


async def test_a_renamed_inbox_file_stays_in_the_inbox(tmp_path: Path) -> None:
    root_id = await _add_root(tmp_path)
    old = tmp_path / "a.txt"
    old.write_text("needs sorting", encoding="utf-8")
    await _scan(root_id)
    asset_id = (await _asset(old)).id
    await _read(asset_id)
    await _set_status(asset_id, AssetStatus.INBOX)
    await arq_worker.handle_deleted_path_job({}, str(root_id), str(old.resolve()))  # not gone yet
    new = tmp_path / "b.txt"
    old.rename(new)
    await arq_worker.handle_deleted_path_job({}, str(root_id), str(old.resolve()))

    await _scan(root_id)

    assert (await _asset(new)).status == AssetStatus.INBOX


@pytest.mark.parametrize("instead", ["nothing", "another folder"])
async def test_live_events_change_nothing_while_the_folder_is_not_there(
    tmp_path: Path, instead: str
) -> None:
    """Nothing changes while the folder is not there."""
    watched = tmp_path / "watched"
    watched.mkdir()
    root_id = await _add_root(watched)
    f = watched / "a.txt"
    f.write_text("mine", encoding="utf-8")
    await _scan(root_id)
    watched.rename(tmp_path / "unplugged")
    if instead == "another folder":
        watched.mkdir()
        (watched / "theirs.txt").write_text("not mine", encoding="utf-8")

    await arq_worker.handle_deleted_path_job({}, str(root_id), str(f.resolve()))
    taken = await arq_worker.ingest_file_job({}, str(root_id), str(watched / "theirs.txt"))

    assert taken == {"status": "ignored", "reason": "root_not_here"}
    assert await _count() == 1
    assert (await _asset(f)).status != AssetStatus.MISSING


async def test_a_file_changed_while_away_is_read_again(tmp_path: Path) -> None:
    root_id, f, asset_id = await _listed_read_and_linked(tmp_path)
    content = f.read_bytes()
    f.unlink()
    await _scan(root_id)
    f.write_bytes(content + b" plus new notes")

    await _scan(root_id)

    back = await _asset(f)
    assert back.id == asset_id
    assert back.status == AssetStatus.NEW
    assert back.status_before_missing is None


@pytest.mark.parametrize(
    ("linked", "expected"), [(True, AssetStatus.LINKED), (False, AssetStatus.INDEXED)]
)
async def test_rows_already_missing_without_a_saved_status(
    tmp_path: Path, linked: bool, expected: AssetStatus
) -> None:
    root_id = await _add_root(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("old row", encoding="utf-8")
    await _scan(root_id)
    asset_id = (await _asset(f)).id
    await _read(asset_id)
    if linked:
        await _link(asset_id)
    async with AsyncSessionLocal() as db:  # as left by the version before this change
        asset = await db.get(Asset, asset_id)
        asset.status = AssetStatus.MISSING
        asset.missing_since = datetime.now(UTC)
        await db.commit()

    await _scan(root_id)

    assert (await _asset(f)).status == expected


async def test_a_vanished_unread_file_returns_as_new(tmp_path: Path) -> None:
    root_id = await _add_root(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("not read yet", encoding="utf-8")
    await _scan(root_id)
    away = tmp_path.parent / f"away-{uuid.uuid4().hex}.txt"
    f.rename(away)
    asset_id = (await _asset(f)).id
    await arq_worker.read_new_files_job({})
    assert (await _asset(f)).status_before_missing == AssetStatus.NEW

    away.rename(f)
    await _scan(root_id)

    assert (await _asset(f)).status == AssetStatus.NEW
    assert (await _asset(f)).id == asset_id


async def test_hashing_leaves_the_unreadable_file_retry_to_the_scan(tmp_path: Path) -> None:
    """A file locked while listed has no fast_hash; the next scan uses that to queue a re-read."""
    root_id = await _add_root(tmp_path)
    f = tmp_path / "a.txt"
    f.write_text("was locked", encoding="utf-8")
    await _scan(root_id)
    asset_id = (await _asset(f)).id
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        asset.fast_hash = None
        asset.status = AssetStatus.ERROR
        await db.commit()

    await arq_worker.fill_missing_hashes_job({})
    await _scan(root_id)

    assert (await _asset(f)).status == AssetStatus.NEW


async def test_backfill_does_not_make_old_files_look_recently_changed(tmp_path: Path) -> None:
    root_id = await _add_root(tmp_path)
    f = tmp_path / "old.txt"
    f.write_text("unchanged for months", encoding="utf-8")
    await _scan(root_id)
    long_ago = datetime(2026, 1, 1, tzinfo=UTC)
    async with AsyncSessionLocal() as db:
        await db.execute(update(Asset).values(updated_at=long_ago))
        await db.commit()

    await arq_worker.fill_missing_hashes_job({})

    asset = await _asset(f)
    assert asset.sha256 is not None
    assert asset.updated_at == long_ago


async def test_a_folder_paused_only_for_being_away_says_so_until_switched_on(
    tmp_path: Path,
) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    root_id = await _add_root(watched)
    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, root_id)
        root.enabled = False
        db.add(
            SystemIncident(
                service="api",
                severity=IncidentSeverity.ERROR,
                error_code="ROOT_UNSAFE_PAUSED",
                message="Folder 'x' was paused because that folder does not exist. Nothing.",
                context={"root_id": str(root_id)},
            )
        )
        await db.commit()
        [listed] = await routes.list_watched_roots(db)
        assert listed.paused_as_away is True
        await routes.update_watched_root(root_id, WatchedRootUpdate(enabled=True), db)
        assert await paused_as_away(db) == {}


async def test_a_record_is_only_read_from_its_own_folder(
    tmp_path: Path,
) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    root_id = await _add_root(watched)
    f = watched / "a.txt"
    f.write_text("mine", encoding="utf-8")
    await _scan(root_id)
    watched.rename(tmp_path / "unplugged")
    watched.mkdir()
    f.write_text("words of another", encoding="utf-8")
    asset = await _asset(f)

    await arq_worker.extract_and_embed_job({}, str(asset.id))
    await arq_worker.fill_missing_hashes_job({})

    after = await _asset(f)
    assert "another" not in (after.extracted_text_preview or "")
    assert after.status == asset.status and after.sha256 == asset.sha256
