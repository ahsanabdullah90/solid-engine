# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""The answers behind the Command Center match their response models."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from contract import assert_answer
from test_contract_quarantine import _watched, client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.api.routes import Relocated, Relocation
from app.api.routes_graph import DailyUsage
from app.api.routes_incidents import Incident, IncidentRetry
from app.api.routes_ops import RootScan
from app.api.routes_system import DatabasePlace, DropResult, IngestionDay
from app.db.models_incidents import IncidentSeverity
from app.modules.expiry_dates.routes import (
    ExpiryCorrected,
    ExpiryCreated,
    ExpiryScan,
    ExpiryStatusChanged,
    RenewalRow,
)
from app.modules.timeline.routes_health import ProjectHealthReport
from app.services import job_queue, relocate
from app.services.incidents import record_incident


async def test_spend_place_and_new_files(client: httpx.AsyncClient, tmp_path: Path) -> None:
    await _watched(client, tmp_path, "plan.txt")
    assert_answer(DailyUsage, (await client.get("/api/usage/today")).json())
    assert_answer(DatabasePlace, (await client.get("/api/system/database-place")).json())
    days = (await client.get("/api/analytics/ingestion?days=3")).json()
    assert len(days) == 3
    for day in days:
        assert_answer(IngestionDay, day)


@pytest.mark.parametrize("worker", [True, False])
async def test_a_scan_and_a_dropped_file(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    queued = AsyncMock(return_value="job-1") if worker else AsyncMock(side_effect=OSError)
    monkeypatch.setattr(job_queue, "enqueue", queued)
    await _watched(client, tmp_path, "plan.txt")
    root = (await client.get("/api/roots")).json()[0]["id"]
    for path in (f"/api/roots/{root}/reconcile", f"/api/roots/{root}/reconcile?background=true"):
        assert_answer(RootScan, (await client.post(path)).json())

    dropped = await client.post(f"/api/roots/{root}/drop", files={"file": ("memo.txt", b"words")})
    assert dropped.status_code == 201, dropped.text
    assert_answer(DropResult, dropped.json())


async def test_a_folder_that_moved(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relocate, "backup_postgres_db", lambda *a, **k: {"status": "ok"})
    old = tmp_path / "before"
    old.mkdir()
    await _watched(client, old, "plan.txt")
    old.rename(tmp_path / "after")

    (gone,) = (await client.get("/api/roots/relocations")).json()
    assert_answer(Relocation, gone)
    moved = await client.post(
        f"/api/roots/{gone['root_id']}/relocate", json={"new_path": str(tmp_path / "after")}
    )
    assert moved.status_code == 200, moved.text
    assert_answer(Relocated, moved.json())


async def test_project_health_with_a_missing_file(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    ids = await _watched(client, tmp_path, "plan.txt", "gone.txt")
    project = (await client.post("/api/projects", json={"name": "Alpha"})).json()
    await client.post(
        f"/api/assets/{ids['plan.txt']}/link",
        json={"target_type": "PROJECT", "target_id": project["id"]},
    )
    (tmp_path / "gone.txt").rename(tmp_path.parent / f"{tmp_path.name}-gone.txt")
    root = (await client.get("/api/roots")).json()[0]["id"]
    await client.post(f"/api/roots/{root}/reconcile")
    report = (await client.get("/api/health/projects")).json()
    assert report["projects"] and report["missing_files"] and report["alerts"]
    assert_answer(ProjectHealthReport, report)


async def test_incidents(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_queue, "enqueue", AsyncMock())
    for code in ("ONE", "TWO"):
        await record_incident(
            service="api", severity=IncidentSeverity.ERROR, error_code=code, message="words"
        )
    listed = (await client.get("/api/incidents")).json()
    for row in listed:
        assert_answer(Incident, row)
    listed = [row for row in listed if row["error_code"] in ("ONE", "TWO")]
    assert len(listed) == 2
    resolved = await client.post(f"/api/incidents/{listed[0]['id']}/resolve")
    assert_answer(Incident, resolved.json())
    retried = await client.post(f"/api/incidents/{listed[1]['id']}/retry")
    assert_answer(IncidentRetry, retried.json())


async def test_renewal_dates(client: httpx.AsyncClient, tmp_path: Path) -> None:
    ids = await _watched(client, tmp_path, "passport.txt")
    made = await client.post(
        "/api/expiries", json={"title": "Passport", "expires_on": "2027-01-01"}
    )
    assert_answer(ExpiryCreated, made.json())
    entry = made.json()["id"]
    rows = (await client.get("/api/expiries?within_days=3650&include_all=true")).json()
    assert rows
    for row in rows:
        assert_answer(RenewalRow, row)
    corrected = await client.patch(f"/api/expiries/{entry}", json={"title": "New passport"})
    assert_answer(ExpiryCorrected, corrected.json())
    status = await client.patch(f"/api/expiries/{entry}/status", json={"status": "DISMISSED"})
    assert_answer(ExpiryStatusChanged, status.json())
    scanned = await client.post(f"/api/expiries/scan/{ids['passport.txt']}?use_ai=false")
    assert_answer(ExpiryScan, scanned.json())
