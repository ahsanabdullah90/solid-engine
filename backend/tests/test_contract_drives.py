"""The drive routes' answers match their response models.

The rows are the awkward ones: a new drive, one that is not connected and has nothing filled
in, and a cloud remote.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from contract import assert_answer

from app.api import routes_system
from app.api.schemas_system import (
    Drive,
    DriveDetail,
    EjectResult,
    QueuedCheck,
    ReconnectResult,
)
from app.db.models import Base, WatchedRoot
from app.db.models_cloud import (
    CloudProvider,
    CloudReconciliationRecord,
    CloudRemoteItem,
    CloudSyncState,
)
from app.db.models_system import StorageVolume, VolumeKind
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.services import job_queue, storage_volumes

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1", reason="needs a disposable PostgreSQL (RUN_DB_TESTS=1)"
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Fresh schema per test; engine disposed so pooled connections never cross event loops."""
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as http:
        yield http
    await engine.dispose()


async def _add(**values) -> str:
    async with AsyncSessionLocal() as db:
        volume = StorageVolume(**values)
        db.add(volume)
        await db.commit()
        return str(volume.id)


async def test_a_drive_that_is_not_connected_and_has_nothing_filled_in(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    mount = storage_volumes.normalize_mount(str(tmp_path))
    drive_id = await _add(mount_point=mount, kind=VolumeKind.REMOVABLE, is_online=False)

    listed = (await client.get("/api/drives")).json()
    assert [d["id"] for d in listed] == [drive_id]
    assert_answer(Drive, listed[0])
    assert listed[0]["last_seen_at"] is None and listed[0]["last_verify"] == {}

    detail = (await client.get(f"/api/drives/{drive_id}")).json()
    assert_answer(DriveDetail, detail)
    assert detail["roots"] == []
    assert "cloud_files" not in detail and "parity" not in detail  # only a cloud remote has them


async def test_a_drive_with_watched_folders(client: httpx.AsyncClient, tmp_path: Path) -> None:
    mount = storage_volumes.normalize_mount(str(tmp_path))
    drive_id = await _add(
        mount_point=mount,
        label="Archive",
        kind=VolumeKind.FIXED,
        fs_type="NTFS",
        total_bytes=4_000_000_000_000,
        used_bytes=1_000_000_000_000,
        last_seen_at=datetime.now(UTC),
        last_verify={"ok": 2, "corrupt": 0, "checked_at": datetime.now(UTC).isoformat()},
    )
    async with AsyncSessionLocal() as db:
        roots = [
            WatchedRoot(name="new", root_path=str(tmp_path / "new")),
            WatchedRoot(
                name="scanned",
                root_path=str(tmp_path / "scanned"),
                last_reconciled_at=datetime.now(UTC),
            ),
        ]
        db.add_all(roots)
        await db.commit()
    detail = (await client.get(f"/api/drives/{drive_id}")).json()
    assert_answer(DriveDetail, detail)
    assert [r["name"] for r in detail["roots"]] == ["new", "scanned"]
    assert "cloud_files" not in detail and "parity" not in detail


async def test_a_cloud_remote(client: httpx.AsyncClient) -> None:
    remote = f"drive-{uuid.uuid4().hex[:8]}"
    drive_id = await _add(mount_point=f"{remote}:", label=remote, kind=VolumeKind.CLOUD)

    empty = (await client.get(f"/api/drives/{drive_id}")).json()
    assert_answer(DriveDetail, empty)
    assert empty["cloud_files"] == 0 and empty["parity"] == {}

    async with AsyncSessionLocal() as db:
        db.add(
            CloudRemoteItem(
                provider=CloudProvider.GOOGLE_DRIVE,
                remote_name=remote,
                remote_path="a.txt",
                filename="a.txt",
            )
        )
        db.add(
            CloudReconciliationRecord(
                remote_name=remote, state=CloudSyncState.SYNCED_VERIFIED, filename="a.txt"
            )
        )
        await db.commit()
    full = (await client.get(f"/api/drives/{drive_id}")).json()
    assert_answer(DriveDetail, full)
    assert full["cloud_files"] == 1
    assert full["parity"] == {CloudSyncState.SYNCED_VERIFIED.value: 1}


async def test_a_first_listing_on_this_computer(client: httpx.AsyncClient) -> None:
    listed = (await client.get("/api/drives")).json()  # no drive stored yet: it looks for them
    assert listed
    for drive in listed:
        assert_answer(Drive, drive)
        assert_answer(DriveDetail, (await client.get(f"/api/drives/{drive['id']}")).json())


async def test_the_actions_answers(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = storage_volumes.normalize_mount(str(tmp_path))
    drive_id = await _add(mount_point=mount, kind=VolumeKind.REMOVABLE, is_online=True)

    async def queued(job: str, *args: str) -> str | None:
        return "job-1"

    monkeypatch.setattr(job_queue, "enqueue", queued)
    answer = (await client.post(f"/api/drives/{drive_id}/verify")).json()
    assert_answer(QueuedCheck, answer)

    async def no_worker(job: str, *args: str) -> str | None:
        raise ConnectionError("no Redis")

    async def checked(volume_id: uuid.UUID) -> None:
        return None

    monkeypatch.setattr(job_queue, "enqueue", no_worker)
    monkeypatch.setattr(routes_system, "_verify_in_api", checked)
    answer = (await client.post(f"/api/drives/{drive_id}/verify")).json()
    assert_answer(QueuedCheck, answer)
    assert answer == {"status": "started_in_api", "job_id": None}

    async with AsyncSessionLocal() as db:
        db.add(WatchedRoot(name="usb", root_path=str(tmp_path / "usb")))
        await db.commit()
    monkeypatch.setattr(storage_volumes, "IS_WINDOWS", True)
    for outcome in [(False, "Close any program using it."), (True, "It is safe to unplug.")]:
        monkeypatch.setattr(
            storage_volumes, "_eject_windows_drive", lambda mount_point, o=outcome: o
        )
        answer = (await client.post(f"/api/drives/{drive_id}/eject")).json()
        assert_answer(EjectResult, answer)
        assert answer["ejected"] is outcome[0]
        # A refused eject leaves the folder paused, and says how to get it watched again.
        assert ("press Resume watching" in answer["message"]) is (not outcome[0])
        assert len(answer["paused_roots"]) == (0 if outcome[0] else 1)
    monkeypatch.setattr(storage_volumes, "IS_WINDOWS", False)

    monkeypatch.setattr(storage_volumes, "detect_local_volumes", lambda extra_paths=None: [])
    answer = (await client.post(f"/api/drives/{drive_id}/reconnect")).json()
    assert_answer(ReconnectResult, answer)
    assert answer["online"] is False

    found = storage_volumes.DetectedVolume(
        mount_point=mount,
        label="Back",
        kind=VolumeKind.REMOVABLE,
        fs_type="exFAT",
        total_bytes=10,
        used_bytes=1,
    )
    monkeypatch.setattr(storage_volumes, "detect_local_volumes", lambda extra_paths=None: [found])
    answer = (await client.post(f"/api/drives/{drive_id}/reconnect")).json()
    assert_answer(ReconnectResult, answer)
    assert answer["online"] is True
    assert len(answer["resumed_roots"]) == 1
