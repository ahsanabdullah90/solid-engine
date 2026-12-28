# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""The Cloud Offload screen's answers match their response models."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from contract import assert_answer
from test_cloud_outbound import _file, _record, client, database, needs_db  # noqa: F401
from test_cloud_upload_safety import FakeCloud, cloud  # noqa: F401

from app.api import routes_cloud
from app.api.routes_cloud import (
    CloudStatus,
    IndexResult,
    OffloadResult,
    ReconcileResult,
    ReconciliationRecord,
    UploadResult,
)
from app.db.models_cloud import CloudSyncState

pytestmark = needs_db


@pytest.fixture(autouse=True)
def _one_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake cloud answers file commands only, not `rclone listremotes`."""
    monkeypatch.setattr(routes_cloud, "list_rclone_remotes", lambda: ["gdrive"])


async def test_a_new_install(client: httpx.AsyncClient, cloud: FakeCloud) -> None:
    status = (await client.get("/api/cloud/status?remote_name=gdrive")).json()
    assert_answer(CloudStatus, status)
    assert (await client.get("/api/cloud/reconciliation?remote_name=gdrive")).json() == []


async def test_from_check_to_offload(
    client: httpx.AsyncClient, tmp_path: Path, cloud: FakeCloud
) -> None:
    await _file(tmp_path / "docs", "prices.txt")
    cloud.files["elsewhere.txt"] = b"only in the cloud"
    remote = {"remote_name": "gdrive"}

    indexed = await client.post("/api/cloud/index", json=remote)
    assert indexed.status_code == 200, indexed.text
    assert_answer(IndexResult, indexed.json())

    checked = await client.post("/api/cloud/reconcile", json=remote)
    assert checked.status_code == 200, checked.text
    assert_answer(ReconcileResult, checked.json())

    records = (await client.get("/api/cloud/reconciliation?remote_name=gdrive")).json()
    assert sorted(r["state"] for r in records) == ["NEEDS_UPLOAD", "REMOTE_ONLY"]
    for record in records:
        assert_answer(ReconciliationRecord, record)

    waiting = next(r["id"] for r in records if r["state"] == "NEEDS_UPLOAD")
    uploaded = await client.post(f"/api/cloud/upload/{waiting}")
    assert uploaded.status_code == 200, uploaded.text
    assert_answer(UploadResult, uploaded.json())

    offloaded = await client.post(f"/api/cloud/offload/{waiting}")
    assert offloaded.status_code == 200, offloaded.text
    assert_answer(OffloadResult, offloaded.json())
    assert_answer(CloudStatus, (await client.get("/api/cloud/status")).json())


async def test_a_record_with_no_local_file(client: httpx.AsyncClient, tmp_path: Path) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    await _record(asset, CloudSyncState.CONFLICT)

    for record in (await client.get("/api/cloud/reconciliation")).json():
        assert_answer(ReconciliationRecord, record)
