# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""A database from another computer gives no right to replace or rely on its cloud copies."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from test_cloud_outbound import (  # noqa: F401
    _file,
    client,
    database,
    needs_db,
)
from test_cloud_upload_safety import (  # noqa: F401
    FakeCloud,
    _refused,
    _waiting,
    cloud,
)

from app.config import settings
from app.db import models
from app.db.models import AuditLog
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.session import AsyncSessionLocal
from app.modules.cloud_storage.cloud_reconciliation import (
    LocalFileEntry,
    RemoteFileEntry,
    own_place,
    reconcile_inventory,
)
from app.modules.cloud_storage.routes_cloud import NOT_OURS
from app.services import cloud_trust

NOW = datetime(2026, 12, 1, tzinfo=UTC)
OURS = "Solid Engine/aaaaaaaa/a.txt"
THEIRS = "backup/Solid Engine/bbbbbbbb/a.txt"


def _trust(loaded: bool, *uploaded: tuple[str, str, str]) -> cloud_trust.Trust:
    return cloud_trust.Trust(loaded, frozenset({"aaaaaaaa"}), frozenset(uploaded))


def test_another_computers_place_is_not_relied_on() -> None:
    trust = _trust(False)
    assert trust.relies_on("1", OURS, ["m"])
    assert trust.relies_on("1", "Photos/a.txt", ["m"])  # the person's own cloud folder
    assert trust.relies_on("1", "my solid engine/bbbbbbbb/a.txt", ["m"])  # not the app's folder
    assert not trust.relies_on("1", THEIRS, ["m"])


def test_after_a_move_only_an_upload_from_here_is_proof() -> None:
    trust = _trust(True, ("1", "photos/a.txt", "m"))
    assert trust.relies_on("1", "Photos/a.txt", [None, "M"])
    assert not trust.relies_on("1", OURS, ["m"])  # the old computer's folder has this place too
    assert not trust.relies_on("2", "Photos/a.txt", ["m"])


def _remote(path: str) -> RemoteFileEntry:
    return RemoteFileEntry(
        remote_item_id=str(uuid.uuid4()),
        remote_path=path,
        filename="a.txt",
        size_bytes=1,
        md5="m",
        sha256=None,
        modified_at=NOW - timedelta(days=1),
    )


def test_a_copy_that_may_be_relied_on_is_chosen() -> None:
    local = LocalFileEntry(
        asset_id="1",
        abs_path="/w/a.txt",
        rel_path="a.txt",
        own_path=OURS,
        filename="a.txt",
        size_bytes=1,
        md5="m",
        sha256=None,
        modified_at=NOW,
    )
    relies = _trust(False).relies_on
    both = reconcile_inventory([local], [_remote(THEIRS), _remote(OURS)], relies_on=relies)
    assert (both[0].remote_path, both[0].safe_to_offload) == (OURS, True)
    only = reconcile_inventory([local], [_remote(THEIRS)], relies_on=relies)[0]
    assert (only.state, only.safe_to_offload) == ("SYNCED_VERIFIED", False)  # nothing to send
    assert only.reason == cloud_trust.NOT_RELIED_ON


async def _loaded(at: datetime) -> None:
    async with AsyncSessionLocal() as db:
        db.add(AuditLog(action_type=cloud_trust.LOADED, reversible=False, created_at=at))
        await db.commit()


def _migration():
    path = Path(__file__).parents[1] / "alembic/versions/0032_uploads_elsewhere.py"
    spec = importlib.util.spec_from_file_location("uploads_elsewhere", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _upgrade_twice() -> None:
    def run(connection: object) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            _migration().upgrade()
            _migration().upgrade()

    async with AsyncSessionLocal() as db:
        await (await db.connection()).run_sync(run)
        await db.commit()


@needs_db
async def test_the_migration_renames_only_what_came_before_the_load(
    client: httpx.AsyncClient,
) -> None:
    async with AsyncSessionLocal() as db:
        for days, path in ((-2, "older"), (2, "newer")):
            db.add(
                AuditLog(
                    action_type=cloud_trust.UPLOADED,
                    details={"remote_path": path},
                    reversible=False,
                    created_at=NOW + timedelta(days=days),
                )
            )
        await db.commit()

    await _upgrade_twice()  # never loaded anywhere: nothing changes
    async with AsyncSessionLocal() as db:
        kept = await db.scalar(
            text("SELECT count(*) FROM audit_logs WHERE action_type = 'CLOUD_UPLOAD_VERIFIED'")
        )
    assert kept == 2

    await _loaded(NOW - timedelta(days=30))  # an earlier move
    await _loaded(NOW)
    await _upgrade_twice()

    async with AsyncSessionLocal() as db:
        rows = (
            await db.scalars(select(AuditLog).where(AuditLog.action_type.like("CLOUD_UPLOAD%")))
        ).all()
    assert {r.details["remote_path"]: (r.action_type, r.details.get("was")) for r in rows} == {
        "older": ("CLOUD_UPLOAD_ELSEWHERE", "CLOUD_UPLOAD_VERIFIED"),
        "newer": ("CLOUD_UPLOAD_VERIFIED", None),
    }


@needs_db
async def test_an_upload_refuses_to_replace_the_other_computers_copy_without_a_check(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    """A record that says "update this copy" as it came with the database, not from a check here."""
    asset = await _file(tmp_path / "docs", "prices.txt")
    cloud.files["prices.txt"] = b"the other computer's"
    record_id = await _waiting(asset, CloudSyncState.NEEDS_CLOUD_UPDATE, b"the other computer's")
    await _loaded(datetime.now(UTC))
    async with AsyncSessionLocal() as db:
        await db.execute(
            text(
                "UPDATE audit_logs SET action_type = 'CLOUD_UPLOAD_ELSEWHERE' "
                "WHERE action_type = 'CLOUD_UPLOAD_VERIFIED'"
            )
        )
        await db.commit()

    await _refused(client, f"/api/cloud/upload/{record_id}", NOT_OURS)

    assert cloud.uploads == [] and cloud.files["prices.txt"] == b"the other computer's"


@needs_db
async def test_nothing_is_set_aside_or_purged_on_the_other_computers_copy(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "quarantine_min_age_days", 0)
    asset = await _file(tmp_path / "docs", "report.txt")
    content = Path(asset.full_path).read_bytes()
    cloud.files["report.txt"] = content
    record_id = await _waiting(asset, CloudSyncState.SYNCED_VERIFIED, content)
    await _loaded(datetime.now(UTC))

    await _refused(client, f"/api/cloud/offload/{record_id}", cloud_trust.NOT_RELIED_ON)
    assert Path(asset.full_path).read_bytes() == content

    # Set aside before the move (the record came with the database): not purged either.
    async with AsyncSessionLocal() as db:
        await db.execute(
            text("DELETE FROM audit_logs WHERE action_type = 'LOADED_ON_NEW_COMPUTER'")
        )
        await db.commit()
    offloaded = await client.post(f"/api/cloud/offload/{record_id}")
    assert offloaded.status_code == 200, offloaded.text
    await _loaded(datetime.now(UTC))
    purged = await client.post(
        "/api/quarantine/purge",
        json={
            "asset_ids": [str(asset.id)],
            "confirm_phrase": "PERMANENTLY_PURGE",
            "acknowledged_ids": [str(asset.id)],
        },
    )
    assert cloud_trust.NOT_RELIED_ON in purged.text
    assert Path(offloaded.json()["quarantine_path"]).read_bytes() == content


@needs_db
async def test_a_moved_computer_uploads_to_its_own_place_and_says_the_sizes_first(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    same = await _file(tmp_path / "docs", "same.txt")
    other = await _file(tmp_path / "docs", "other.txt", text="nobody has this")
    async with AsyncSessionLocal() as db:
        root = await db.get(models.WatchedRoot, same.root_id)
        assert root is not None
        old, root.cloud_place = own_place(root.id), "cccccccc"
        await db.commit()
    cloud.files[f"{old}/same.txt"] = Path(same.full_path).read_bytes()
    assert (await client.get("/api/cloud/status")).json()["moved"] is None
    await _loaded(datetime.now(UTC))

    listed = await client.post(
        "/api/cloud/index", json={"provider": "RCLONE_REMOTE", "remote_name": "gdrive"}
    )
    assert listed.status_code == 200, listed.text
    checked = await client.post(
        "/api/cloud/reconcile", json={"remote_name": "gdrive", "include_local_only_roots": True}
    )
    assert checked.status_code == 200, checked.text

    moved = (await client.get("/api/cloud/status?remote_name=gdrive")).json()["moved"]
    assert moved["already_there"] == {"files": 1, "bytes": same.size_bytes}
    assert moved["not_there"] == {"files": 1, "bytes": other.size_bytes}
    assert moved["no_checksum"]["files"] == 0 and moved["old_place_listed"] is True
    async with AsyncSessionLocal() as db:
        waiting = await db.scalar(
            select(CloudReconciliationRecord.remote_path).where(
                CloudReconciliationRecord.state == CloudSyncState.NEEDS_UPLOAD
            )
        )
    assert waiting == "Solid Engine/cccccccc/other.txt"

    # A folder added since the move: its id's place is this computer's, not the other one's.
    added = await _file(tmp_path / "new", "added.txt")
    cloud.files.clear()
    cloud.files[f"{own_place(added.root_id)}/added.txt"] = b"uploaded from here"
    listed = await client.post(
        "/api/cloud/index", json={"provider": "RCLONE_REMOTE", "remote_name": "gdrive"}
    )
    assert listed.status_code == 200, listed.text
    moved = (await client.get("/api/cloud/status?remote_name=gdrive")).json()["moved"]
    assert moved["old_place_listed"] is False
