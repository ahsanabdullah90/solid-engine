# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""An upload or offload never replaces or relies on a cloud file the record does not describe."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_cloud_outbound import (  # noqa: F401
    _file,
    _record,
    client,
    database,
    needs_db,
)

from app.config import settings
from app.db.models import Asset, AssetStatus, AuditLog
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.session import AsyncSessionLocal
from app.modules.cloud_storage import cloud_reconciliation, routes_cloud
from app.services import long_run, rclone
from app.services.read_result import read_again

pytestmark = needs_db

CHANGED = "The cloud copy has changed; run the check again."
NOT_CHECKED = "The cloud copy could not be checked, so nothing was done."
FILE_CHANGED = "The file has changed since the last check; run the check again."
NOT_WAITING = "This file is not waiting to be uploaded; run the check again."
NAME_TAKEN = "Another file already uses this name in the cloud."


class FakeCloud:
    """Answers as rclone does, for one remote held in a dictionary of path to content."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.uploads: list[str] = []
        self.unreachable = False
        self.stuck = False  # the listing never answers in time
        self.copy_gate: threading.Event | None = None
        self.list_gate: threading.Event | None = None  # holds the two listings the screen asks for
        self.listing = threading.Event()  # set once a held listing has been asked for

    def __call__(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        def done(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, code, out, err)

        if self.stuck:
            raise subprocess.TimeoutExpired(cmd, 120)
        if self.list_gate and (cmd[1] == "listremotes" or "--recursive" in cmd):
            self.listing.set()
            assert self.list_gate.wait(10)
        if self.unreachable:
            return done(1, err="dial tcp: no route to host")
        verb, target = cmd[1], cmd[-1].partition(":")[2]
        if verb == "listremotes":
            return done(out="gdrive:\n")
        if verb == "copyto":
            if self.copy_gate:
                assert self.copy_gate.wait(10)
            if "--ignore-existing" in cmd and target in self.files:
                return done()  # rclone leaves what is there and says it went well
            self.files[target] = Path(cmd[-2]).read_bytes()
            self.uploads.append(target)
            return done()
        assert verb == "lsjson", cmd
        deep = "--recursive" in cmd
        inside = f"{target}/" if target else ""
        if target in self.files:  # a file path lists that file
            found, inside = [target], target.rsplit("/", 1)[0] + "/" if "/" in target else ""
        else:
            prefix = f"{target}/" if target else ""
            found = [
                p
                for p in self.files
                if p.startswith(prefix) and (deep or "/" not in p[len(prefix) :])
            ]
            if target and not any(p.startswith(prefix) for p in self.files):
                return done(3, err="directory not found")
        listing = [
            {
                "Path": p[len(inside) :],
                "Name": p.rsplit("/", 1)[-1],
                "Size": len(self.files[p]),
                "Hashes": {"md5": hashlib.md5(self.files[p]).hexdigest()},
            }
            for p in found
        ]
        return done(out=json.dumps(listing))


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> FakeCloud:
    fake = FakeCloud()
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(long_run, "run", fake)  # an upload or a whole listing
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    return fake


async def _set(record_id: uuid.UUID, **values: Any) -> None:
    async with AsyncSessionLocal() as db:
        rec = await db.get(CloudReconciliationRecord, record_id)
        assert rec is not None
        for name, value in values.items():
            setattr(rec, name, value)
        await db.commit()


async def _waiting(asset: Asset, state: CloudSyncState, cloud_content: bytes | None) -> uuid.UUID:
    """A record as the check leaves it, for a cloud that held `cloud_content` at that time."""
    record_id = await _record(asset, state)
    await _set(
        record_id,
        remote_md5=None if cloud_content is None else hashlib.md5(cloud_content).hexdigest(),
        remote_sha256=None,
        remote_size_bytes=None if cloud_content is None else len(cloud_content),
    )
    if state == CloudSyncState.NEEDS_CLOUD_UPDATE and cloud_content is not None:
        await _uploaded_before(asset, asset.filename, cloud_content)
    return record_id


async def _uploaded_before(asset: Asset, path: str, content: bytes, remote: str = "drive") -> None:
    """The log an earlier upload of this file leaves: what lets its cloud copy be updated."""
    async with AsyncSessionLocal() as db:
        rec = await db.scalar(
            select(CloudReconciliationRecord.remote_name).where(
                CloudReconciliationRecord.asset_id == asset.id
            )
        )
        db.add(
            AuditLog(
                action_type="CLOUD_UPLOAD_VERIFIED",
                details={
                    "asset_id": str(asset.id),
                    "remote_name": rec or remote,
                    "remote_path": path,
                    "remote_md5": hashlib.md5(content).hexdigest(),
                },
                reversible=False,
            )
        )
        await db.commit()


async def _refused(client: httpx.AsyncClient, url: str, detail: str) -> None:
    answer = await client.post(url)
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == detail


@pytest.mark.parametrize(
    "state",
    [
        CloudSyncState.SYNCED_VERIFIED,
        CloudSyncState.CONFLICT,
        CloudSyncState.LOCAL_OFFLOADED,
        CloudSyncState.REMOTE_ONLY,
    ],
)
async def test_only_a_file_that_waits_for_upload_is_uploaded(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, state: CloudSyncState
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    cloud.files["prices.txt"] = b"a newer cloud version"
    record_id = await _waiting(asset, state, b"a newer cloud version")

    await _refused(client, f"/api/cloud/upload/{record_id}", NOT_WAITING)

    assert cloud.uploads == [] and cloud.files["prices.txt"] == b"a newer cloud version"


@pytest.mark.parametrize("name", ["prices.txt", "Prices.TXT"])
async def test_a_new_upload_is_refused_when_the_cloud_now_has_the_name(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, name: str
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)
    cloud.files[name] = b"put there since the check"

    await _refused(client, f"/api/cloud/upload/{record_id}", CHANGED)

    assert cloud.uploads == []


async def test_a_new_upload_into_a_folder_the_cloud_lacks_goes_through(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)
    await _set(record_id, remote_path="2026/march/prices.txt")

    done = await client.post(f"/api/cloud/upload/{record_id}")

    assert done.status_code == 200, done.text
    assert cloud.uploads == ["2026/march/prices.txt"]


@pytest.mark.parametrize("now", [None, b"edited in the cloud", b"xxxxx"])
async def test_an_update_needs_the_cloud_copy_that_was_checked(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, now: bytes | None
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, CloudSyncState.NEEDS_CLOUD_UPDATE, b"older")
    if now is not None:
        cloud.files["prices.txt"] = now  # "xxxxx": same size, other content

    await _refused(client, f"/api/cloud/upload/{record_id}", CHANGED)

    assert cloud.uploads == []


async def test_an_update_of_an_unchanged_cloud_copy_goes_through(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    cloud.files["prices.txt"] = b"older"
    record_id = await _waiting(asset, CloudSyncState.NEEDS_CLOUD_UPDATE, b"older")

    done = await client.post(f"/api/cloud/upload/{record_id}")

    assert done.status_code == 200, done.text
    assert cloud.files["prices.txt"] == Path(asset.full_path).read_bytes()


@pytest.mark.parametrize("state", [CloudSyncState.NEEDS_UPLOAD, CloudSyncState.NEEDS_CLOUD_UPDATE])
async def test_nothing_is_uploaded_when_the_cloud_cannot_be_reached(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, state: CloudSyncState
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, state, b"older")
    cloud.unreachable = True

    await _refused(client, f"/api/cloud/upload/{record_id}", NOT_CHECKED)

    assert cloud.uploads == []


@pytest.mark.parametrize("hash_recorded", [True, False])
async def test_a_file_changed_since_the_check_is_not_uploaded(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, hash_recorded: bool
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)
    if hash_recorded:
        async with AsyncSessionLocal() as db:
            row = await db.get(Asset, asset.id)
            assert row is not None
            row.sha256 = hashlib.sha256(Path(asset.full_path).read_bytes()).hexdigest()
            await db.commit()
    Path(asset.full_path).write_text("Passport number X1234567.", encoding="utf-8")

    await _refused(client, f"/api/cloud/upload/{record_id}", FILE_CHANGED)

    assert cloud.uploads == []


async def test_a_record_made_from_newer_text_than_was_read_is_not_uploaded(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    async with AsyncSessionLocal() as db:
        row = await db.get(Asset, asset.id)
        assert row is not None
        row.sha256 = "0" * 64  # what was read for the privacy check
        await db.commit()
    record_id = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)

    await _refused(client, f"/api/cloud/upload/{record_id}", FILE_CHANGED)

    assert cloud.uploads == []


@pytest.mark.parametrize("state", [CloudSyncState.NEEDS_UPLOAD, CloudSyncState.NEEDS_CLOUD_UPDATE])
async def test_two_folders_with_one_name_do_not_replace_each_other(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, state: CloudSyncState
) -> None:
    first = await _file(tmp_path / "work", "notes.txt", "Work notes.")
    second = await _file(tmp_path / "home", "notes.txt", "Home notes, longer.")
    first_record = await _waiting(first, CloudSyncState.NEEDS_UPLOAD, None)
    assert (await client.post(f"/api/cloud/upload/{first_record}")).status_code == 200
    second_record = await _waiting(second, state, Path(first.full_path).read_bytes())

    await _refused(client, f"/api/cloud/upload/{second_record}", NAME_TAKEN)

    assert cloud.uploads == ["notes.txt"]
    assert cloud.files["notes.txt"] == b"Work notes."


async def test_a_cloud_copy_this_file_did_not_put_there_is_never_replaced(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "report.txt")
    cloud.files["report.txt"] = b"someone else's"
    record_id = await _waiting(asset, CloudSyncState.NEEDS_CLOUD_UPDATE, None)
    await _set(
        record_id, remote_md5=hashlib.md5(b"someone else's").hexdigest(), remote_size_bytes=14
    )

    await _refused(client, f"/api/cloud/upload/{record_id}", routes_cloud.NOT_OURS)

    assert cloud.uploads == []


async def test_a_file_uploaded_here_and_then_changed_is_updated_at_the_same_place(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    """The whole way, with no log written by hand: the upload's own row is what allows it."""
    asset = await _file(tmp_path / "docs", "report.txt")
    body = {"remote_name": "drive"}

    async def check() -> dict:
        assert (await client.post("/api/cloud/index", json=body)).status_code == 200
        assert (await client.post("/api/cloud/reconcile", json=body)).status_code == 200
        found = await client.get("/api/cloud/reconciliation?remote_name=drive")
        return next(r for r in found.json() if r["asset_id"] == str(asset.id))

    first = await check()
    done = await client.post(f"/api/cloud/upload/{first['id']}")
    assert done.status_code == 200, done.text
    Path(asset.full_path).write_text("The note again, with the new delivery days.", "utf-8")
    async with AsyncSessionLocal() as db:
        row = await db.get(Asset, asset.id)
        assert row is not None and await read_again(db, row, download=True) is not None
        content = Path(row.full_path).read_bytes()  # as the watcher leaves the row
        row.size_bytes, row.sha256 = len(content), hashlib.sha256(content).hexdigest()
        await db.commit()

    second = await check()

    assert second["state"] == "NEEDS_CLOUD_UPDATE"
    assert second["remote_path"] == first["remote_path"]
    done = await client.post(f"/api/cloud/upload/{second['id']}")
    assert done.status_code == 200, done.text
    assert cloud.files[first["remote_path"]] == Path(asset.full_path).read_bytes()


@pytest.mark.parametrize(
    ("now", "detail"),
    [(None, CHANGED), (b"edited in the cloud", CHANGED), ("unreachable", NOT_CHECKED)],
)
async def test_offload_needs_the_cloud_copy_to_be_there_now(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, now: Any, detail: str
) -> None:
    asset = await _file(tmp_path / "docs", "report.txt")
    content = Path(asset.full_path).read_bytes()
    record_id = await _waiting(asset, CloudSyncState.SYNCED_VERIFIED, content)
    if now == "unreachable":
        cloud.unreachable = True
    elif now is not None:
        cloud.files["report.txt"] = now

    await _refused(client, f"/api/cloud/offload/{record_id}", detail)

    assert Path(asset.full_path).read_bytes() == content


async def test_the_record_of_a_set_aside_file_survives_the_next_check(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "report.txt", status=AssetStatus.INDEXED)
    content = Path(asset.full_path).read_bytes()
    cloud.files["report.txt"] = content
    record_id = await _waiting(asset, CloudSyncState.SYNCED_VERIFIED, content)
    done = await client.post(f"/api/cloud/offload/{record_id}")
    assert done.status_code == 200, done.text

    checked = await client.post("/api/cloud/reconcile", json={"remote_name": "drive"})

    assert checked.status_code == 200, checked.text
    async with AsyncSessionLocal() as db:
        states = [r.state for r in await db.scalars(select(CloudReconciliationRecord))]
    assert CloudSyncState.LOCAL_OFFLOADED in states


async def test_a_cloud_that_does_not_answer_in_time_counts_as_not_checked(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    new = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)
    other = await _file(tmp_path / "docs", "costs.txt")
    update = await _waiting(other, CloudSyncState.NEEDS_CLOUD_UPDATE, b"older")
    cloud.stuck = True

    await _refused(client, f"/api/cloud/upload/{new}", NOT_CHECKED)
    await _refused(client, f"/api/cloud/upload/{update}", NOT_CHECKED)

    assert cloud.uploads == []


@pytest.mark.parametrize("after", ["kept", "purged", "missing"])
async def test_an_offloaded_files_cloud_copy_is_never_replaced_by_a_new_file_there(
    client: httpx.AsyncClient,
    tmp_path: Path,
    cloud: FakeCloud,
    monkeypatch: pytest.MonkeyPatch,
    after: str,
) -> None:
    monkeypatch.setattr(settings, "quarantine_min_age_days", 0)
    asset = await _file(tmp_path / "docs", "report.txt")
    content = Path(asset.full_path).read_bytes()
    cloud.files["report.txt"] = content
    record_id = await _waiting(asset, CloudSyncState.SYNCED_VERIFIED, content)
    offloaded = await client.post(f"/api/cloud/offload/{record_id}")
    assert offloaded.status_code == 200, offloaded.text
    if after == "purged":
        purged = await client.post(
            "/api/quarantine/purge",
            json={
                "asset_ids": [str(asset.id)],
                "confirm_phrase": "PERMANENTLY_PURGE",
                "acknowledged_ids": [str(asset.id)],
            },
        )
        assert purged.status_code == 200, purged.text
        assert not Path(offloaded.json()["quarantine_path"]).exists()
    elif after == "missing":
        async with AsyncSessionLocal() as db:
            row = await db.get(Asset, asset.id)
            assert row is not None
            row.status = AssetStatus.MISSING
            await db.commit()

    async def check() -> list[CloudReconciliationRecord]:
        answer = await client.post("/api/cloud/reconcile", json={"remote_name": "drive"})
        assert answer.status_code == 200, answer.text
        async with AsyncSessionLocal() as db:
            return list(await db.scalars(select(CloudReconciliationRecord)))

    # The listing the check works from, as indexing would leave it.
    await client.post("/api/cloud/index", json={"remote_name": "drive"})
    await check()
    again = await _file(tmp_path / "docs", "report.txt", "Something else entirely.")
    records = await check()

    new = next(r for r in records if r.asset_id == again.id)
    # The old copy is left where it is; the new file gets a place of its own.
    assert new.state == CloudSyncState.NEEDS_UPLOAD
    assert new.remote_path == f"Solid Engine/{again.root_id.hex[:8]}/report.txt"
    assert (await client.post(f"/api/cloud/upload/{new.id}")).status_code == 200
    assert cloud.files["report.txt"] == content


async def test_the_app_keeps_answering_during_a_check(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _file(tmp_path / "docs", "prices.txt")
    gate = threading.Event()
    real = routes_cloud.compute_local_hashes

    def slow(path: Path) -> tuple[str, str]:
        assert gate.wait(10)
        return real(path)

    monkeypatch.setattr(routes_cloud, "compute_local_hashes", slow)
    check = asyncio.create_task(client.post("/api/cloud/reconcile", json={"remote_name": "drive"}))
    try:
        listed = await asyncio.wait_for(client.get("/api/cloud/reconciliation"), timeout=5)
        assert listed.status_code == 200
        assert not check.done()
    finally:
        gate.set()
    assert (await check).status_code == 200


async def test_the_app_keeps_answering_during_an_upload(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)
    cloud.copy_gate = threading.Event()
    upload = asyncio.create_task(client.post(f"/api/cloud/upload/{record_id}"))
    try:
        listed = await asyncio.wait_for(client.get("/api/cloud/reconciliation"), timeout=5)
        assert listed.status_code == 200
        assert not upload.done()
    finally:
        cloud.copy_gate.set()
    assert (await upload).status_code == 200


@pytest.mark.parametrize("request_it", ["index", "status"])
async def test_the_app_keeps_answering_while_a_listing_hangs(
    client: httpx.AsyncClient, cloud: FakeCloud, request_it: str
) -> None:
    cloud.list_gate = threading.Event()
    listing = asyncio.create_task(
        client.post("/api/cloud/index", json={"remote_name": "gdrive"})
        if request_it == "index"
        else client.get("/api/cloud/status")
    )
    try:
        assert await asyncio.to_thread(cloud.listing.wait, 5)
        other = await asyncio.wait_for(client.get("/api/cloud/reconciliation"), timeout=5)
        assert other.status_code == 200
        assert not listing.done()
    finally:
        cloud.list_gate.set()
    assert (await listing).status_code == 200


async def test_a_listing_that_times_out_leaves_the_status_with_no_remotes(
    client: httpx.AsyncClient, cloud: FakeCloud
) -> None:
    cloud.stuck = True

    status = await client.get("/api/cloud/status")

    assert status.status_code == 200, status.text
    assert status.json()["rclone_remotes"] == []


async def test_an_index_that_finishes_during_a_check_waits_for_it(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _file(tmp_path / "docs", "prices.txt")
    cloud.files["prices.txt"] = b"an older copy"
    body = {"remote_name": "gdrive"}
    assert (await client.post("/api/cloud/index", json=body)).status_code == 200

    hashing, go_on = threading.Event(), threading.Event()
    real_hashes = routes_cloud.compute_local_hashes

    def held_hashes(path: Path) -> tuple[str, str]:
        hashing.set()
        assert go_on.wait(10)
        return real_hashes(path)

    monkeypatch.setattr(routes_cloud, "compute_local_hashes", held_hashes)
    check = asyncio.create_task(client.post("/api/cloud/reconcile", json=body))
    try:
        assert await asyncio.to_thread(hashing.wait, 5)
        index = asyncio.create_task(client.post("/api/cloud/index", json=body))
        done, _ = await asyncio.wait({index}, timeout=1)
        assert not done
    finally:
        go_on.set()
    assert (await check).status_code == 200
    assert (await index).status_code == 200


def test_the_check_tells_a_missing_folder_from_an_unreachable_cloud(cloud: FakeCloud) -> None:
    assert cloud_reconciliation.cloud_files_named("drive", "nowhere/a.txt") == []
    cloud.unreachable = True
    with pytest.raises(rclone.CloudConnectorError):
        cloud_reconciliation.cloud_files_named("drive", "nowhere/a.txt")


async def test_a_check_of_a_cloud_subfolder_uploads_into_that_subfolder(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    prices = await _file(tmp_path / "docs", "prices.txt")
    rates = await _file(tmp_path / "docs", "rates.txt", "The rates for the coming year, as agreed.")
    cloud.files["Backup/prices.txt"] = b"an older copy"
    await _uploaded_before(prices, "Backup/prices.txt", b"an older copy", remote="gdrive")
    new_at = f"Backup/Solid Engine/{rates.root_id.hex[:8]}/rates.txt"
    body = {"remote_name": "gdrive", "folder_path": "/Backup/"}
    assert (await client.post("/api/cloud/index", json=body)).status_code == 200
    assert (await client.post("/api/cloud/reconcile", json=body)).status_code == 200

    records = (await client.get("/api/cloud/reconciliation?remote_name=gdrive")).json()

    assert {r["filename"]: (r["state"], r["remote_path"]) for r in records} == {
        "prices.txt": ("NEEDS_CLOUD_UPDATE", "Backup/prices.txt"),
        "rates.txt": ("NEEDS_UPLOAD", new_at),
    }
    for record in records:
        done = await client.post(f"/api/cloud/upload/{record['id']}")
        assert done.status_code == 200, done.text
    assert sorted(cloud.uploads) == sorted(["Backup/prices.txt", new_at])


async def test_a_copy_that_fails_is_recorded_as_not_sent(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    record_id = await _waiting(asset, CloudSyncState.NEEDS_UPLOAD, None)

    def locked(*args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(shutil, "copyfile", locked)

    answer = await client.post(f"/api/cloud/upload/{record_id}")

    assert answer.status_code == 400 and "nothing was sent" in answer.json()["detail"]
    assert cloud.uploads == []
    rows = (await client.get("/api/sent")).json()["items"]
    assert rows[0]["outcome"] == "not_sent"
