# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""The answers of the Backups screen match their response models."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from contract import assert_answer
from test_contract_quarantine import client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.db.models import AuditLog
from app.db.session import AsyncSessionLocal
from app.modules.backups.answers import (
    BackupStatus,
    KeptCopies,
    Place,
    PlaceSuggestions,
    RestoreTestReport,
    RunResult,
    Schedule,
    Snapshot,
)


async def _record(action: str, details: dict[str, Any]) -> str:
    async with AsyncSessionLocal() as db:
        row = AuditLog(action_type=action, dest_path="D:\\B", details=details, reversible=False)
        db.add(row)
        await db.commit()
        return str(row.id)


async def test_a_new_install(client: httpx.AsyncClient) -> None:
    status = (await client.get("/api/backup/status")).json()
    assert_answer(BackupStatus, status)
    assert status["last_backup"] is None and status["last_restore_test"] is None
    assert_answer(PlaceSuggestions, (await client.get("/api/backup/target/suggestions")).json())
    for schedule in (await client.get("/api/backup/schedules")).json():
        assert_answer(Schedule, schedule)
    assert (await client.get("/api/backup/snapshots")).json() == []


async def test_a_place_a_backup_and_a_restore_test(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "place").mkdir()
    place = await client.patch("/api/backup/target", json={"path": str(tmp_path / "place")})
    assert place.status_code == 200, place.text
    assert_answer(Place, place.json())
    kept = await client.patch("/api/backup/settings", json={"keep_db_copies": 3})
    assert_answer(KeptCopies, kept.json())

    backup = await _record(
        "BACKUP_SNAPSHOT", {"status": "partial", "database": {"status": "failed"}}
    )
    tested = await client.post(f"/api/backup/snapshots/{backup}/restore-test")
    assert tested.status_code == 200, tested.text
    assert_answer(RestoreTestReport, tested.json())
    # More rows than the history shows: the last backup is still found.
    for _ in range(31):
        await _record("RESTIC_CHECK", {"status": "ok"})

    status = (await client.get("/api/backup/status")).json()
    assert_answer(BackupStatus, status)
    assert status["last_backup"]["status"] == "partial"
    assert status["last_restore_test"]["passed"] is False
    assert status["last_restore_test"]["backup_created_at"] == status["last_backup"]["created_at"]
    assert status["restic_offsite"] is False

    history = (await client.get("/api/backup/snapshots?limit=200")).json()
    for row in history:
        assert_answer(Snapshot, row)
    assert [r["status"] for r in history if r["action_type"] == "RESTORE_TEST"] == ["failed"]

    async def ran(*_: object) -> dict[str, Any]:
        return {"status": "skipped", "reason": "No place."}

    monkeypatch.setattr("app.modules.backups.routes_schedules.run_backup_kind", ran)
    first = (await client.get("/api/backup/schedules")).json()[0]
    result = await client.post(f"/api/backup/schedules/{first['id']}/run")
    assert result.status_code == 200, result.text
    assert_answer(RunResult, result.json())
    assert "error" not in result.json()
    changed = await client.patch(f"/api/backup/schedules/{first['id']}", json={"enabled": False})
    assert_answer(Schedule, changed.json())


@pytest.mark.parametrize("fails", [subprocess.TimeoutExpired("x", 300), OSError("disk gone")])
async def test_a_restore_test_that_cannot_finish_is_recorded_as_failed(
    fails: Exception,
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dump = tmp_path / "copy.dump"
    dump.write_bytes(b"PGDMP")
    backup = await _record(
        "BACKUP_SNAPSHOT", {"status": "ok", "database": {"dump_path": str(dump)}}
    )
    await _record("RESTORE_TEST", {"snapshot_id": backup, "passed": True})

    def cannot(*_: object) -> Any:
        raise fails

    monkeypatch.setattr("app.modules.backups.schedules.pg_restore_list", cannot)
    tested = await client.post(f"/api/backup/snapshots/{backup}/restore-test")
    assert tested.status_code == 200, tested.text
    assert_answer(RestoreTestReport, tested.json())
    assert tested.json()["checks"][-1]["check"] == "pg_restore_list"
    status = (await client.get("/api/backup/status")).json()
    assert status["last_restore_test"]["passed"] is False


@pytest.mark.parametrize("ends", ["timed out", "failed"])
@pytest.mark.parametrize("action", ["snapshot", "check"])
async def test_a_restic_run_by_hand_that_fails_is_recorded(
    action: str,
    ends: str,
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(*a: Any, **k: Any) -> dict[str, Any]:
        if ends == "timed out":
            raise subprocess.TimeoutExpired("restic", 600)
        return {"status": "failed", "available": True, "repository": "repo", "error": "no"}

    monkeypatch.setattr("app.modules.backups.schedules.run_restic_backup", run)
    monkeypatch.setattr("app.modules.backups.schedules.run_restic_check", run)
    body: dict[str, Any] = {"repository": "repo"}
    if action == "snapshot":
        body["paths"] = [str(tmp_path)]
    answer = await client.post(f"/api/backup/restic/{action}", json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "failed"
    history = (await client.get("/api/backup/snapshots")).json()
    assert [(r["action_type"], r["status"]) for r in history] == [
        (f"RESTIC_{action.upper()}", "failed")
    ]


def _full_run(method: str, *, cloud: bool, repo: str | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "status": "ok",
        "method": {"method": method},
        "database": {"status": "ok"},
    }
    if repo:
        report["restic"] = {"status": "ok", "repository": repo}
    if cloud:
        report["plain_dumps_in_cloud"] = 0
        report["database"]["stored_in"] = "restic"
    return report


async def test_the_copies_are_where_the_runs_put_them(client: httpx.AsyncClient) -> None:
    async def copies() -> tuple[Any, Any]:
        status = (await client.get("/api/backup/status")).json()
        assert_answer(BackupStatus, status)
        return status["local_copy"], status["offsite_copy"]

    assert await copies() == (None, None)

    # To a drive with a copy tool: a local copy, nothing off-site.
    await _record("BACKUP_SNAPSHOT", _full_run("robocopy", cloud=False))
    local, offsite = await copies()
    assert (local["database_only"], local["place"], offsite) == (False, "D:\\B", None)

    # To a cloud place: everything went through restic; only the database copy stayed here.
    await _record("BACKUP_SNAPSHOT", _full_run("restic", cloud=True, repo="rclone:gdrive:B/r"))
    local, offsite = await copies()
    assert (local["database_only"], local["place"], local["status"]) == (True, None, "ok")
    assert offsite["sent"] and offsite["offsite"] and offsite["with_database"]

    # A later run by hand to a repository on a drive is another copy, not an off-site one.
    await _record("RESTIC_SNAPSHOT", {"status": "ok", "repository": "E:\\repo"})
    _, offsite = await copies()
    assert (offsite["sent"], offsite["offsite"], offsite["with_database"]) == (True, False, False)

    # Nothing sent: no restic in a run to a cloud place.
    await _record("BACKUP_SNAPSHOT", {**_full_run("off", cloud=True), "status": "partial"})
    local, offsite = await copies()
    assert local["database_only"] and not offsite["sent"] and offsite["status"] == "partial"


async def test_a_run_cannot_ask_to_keep_no_copies(client: httpx.AsyncClient) -> None:
    answer = await client.post("/api/backup/run", json={"keep_latest_dumps": 0})
    assert answer.status_code == 422, answer.text
