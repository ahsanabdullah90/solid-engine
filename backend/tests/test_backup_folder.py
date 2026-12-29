# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""Each install keeps its backup copies in its own folder; an unread file is not a good backup."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_cloud_outbound import database, needs_db  # noqa: F401

from app.db.models import AuditLog
from app.db.session import AsyncSessionLocal
from app.modules.backups import runner as backup_runner
from app.modules.backups import schedules as backup_schedules
from app.modules.system_check import check
from app.services import backup_folder, database_copy
from app.services.backup_folder import Install

ONE = Install("desk-aaaaaa", repository_at_top=False)
TWO = Install("laptop-bbbbbb", repository_at_top=False)
OLD = Install("desk-aaaaaa", repository_at_top=True)


async def install(has_repository: bool = False) -> Install:
    async with AsyncSessionLocal() as db:
        return await backup_folder.this_install(db, has_repository=has_repository)


@needs_db
async def test_the_folder_stays_and_another_computer_gets_a_new_one(
    database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_folder, "machine_fingerprint", lambda: "first")
    monkeypatch.setattr(backup_folder.platform, "node", lambda: "Desk.local")
    made = await install(has_repository=True)
    assert made.folder.startswith("Desk-") and made.repository_at_top

    monkeypatch.setattr(backup_folder.platform, "node", lambda: "Renamed")
    assert await install() == made
    monkeypatch.setattr(backup_folder, "machine_fingerprint", lambda: "")  # unreadable for once
    assert await install() == made

    # The database was brought to another computer: it must not take the first one's folder.
    monkeypatch.setattr(backup_folder, "machine_fingerprint", lambda: "second")
    moved = await install(has_repository=True)
    assert moved.folder != made.folder and moved.folder.startswith("Renamed-")
    assert not moved.repository_at_top
    assert await install() == moved


@needs_db
async def test_a_new_install_keeps_its_repository_in_its_own_folder(database: None) -> None:
    made = await install()
    assert not made.repository_at_top
    assert await install(has_repository=True) == made  # set up later: still its own


def test_the_folder_name_does_not_carry_the_user_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_folder.Path, "home", lambda: Path("/srv/people/samira"))
    monkeypatch.setattr(backup_folder.platform, "node", lambda: "SAMIRA's PC")
    name = backup_folder._new_folder_name()
    assert "samira" not in name.lower() and name.startswith("pc")


def test_places_inside_the_backup_place(tmp_path: Path) -> None:
    assert backup_runner.own_target(str(tmp_path), ONE) == str(tmp_path / ONE.folder)
    assert backup_runner.own_target("drive:Backups/", ONE) == f"drive:Backups/{ONE.folder}"
    assert backup_runner.own_target("drive:", ONE) == f"drive:{ONE.folder}"
    top = str(tmp_path / "solid-engine-restic")
    assert backup_runner.restic_repo_for_target(str(tmp_path), OLD) == top
    assert backup_runner.restic_repo_for_target(str(tmp_path), TWO) == str(
        tmp_path / TWO.folder / "solid-engine-restic"
    )
    assert backup_runner.restic_repo_for_target("drive:Backups", TWO) == (
        f"rclone:drive:Backups/{TWO.folder}/solid-engine-restic"
    )


def test_two_installs_on_one_folder_never_prune_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dumped(cmd: list[str], env: Any, path: Path, timeout: int) -> dict[str, Any]:
        good = path.with_name(path.name.replace(database_copy.UNVERIFIED_SUFFIX, ".dump"))
        good.write_bytes(b"copy")
        return {"status": "ok", "dump_path": str(good)}

    monkeypatch.setattr(database_copy, "_dump_and_verify", dumped)
    monkeypatch.setattr(database_copy, "pg_dump_command", lambda *a: (["pg_dump"], None))
    old = tmp_path / "db_snapshots" / "solid_engine_2026-01-01_000000.dump"
    old.parent.mkdir()
    old.write_bytes(b"from before")

    for install_ in (ONE, TWO, ONE, TWO):
        database_copy.backup_postgres_db(
            backup_runner.own_target(str(tmp_path), install_), keep_latest=1
        )

    for install_ in (ONE, TWO):
        assert len(list((tmp_path / install_.folder / "db_snapshots").glob("*.dump"))) == 1
    assert old.read_bytes() == b"from before"


def test_copies_from_before_are_found_and_left_alone(tmp_path: Path) -> None:
    def put(path: Path, content: bytes = b"12345") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    dump = put(tmp_path / "db_snapshots" / "solid_engine_2026-01-01_000000.dump")
    mine = put(tmp_path / "projects" / "house" / "plan.txt")
    put(tmp_path / "projects" / "owners-own" / "letter.txt")  # never recorded: not ours
    new = put(tmp_path / ONE.folder / "projects" / "house" / "plan.txt")
    recorded = [str(mine.parent), str(new.parent), "drive:Backups/projects/house"]

    folders, size = backup_runner.old_copies(str(tmp_path), ONE, recorded)

    assert folders == [str(dump.parent), str(mine.parent)] and size == 10
    assert backup_runner.old_copies("drive:Backups", ONE, recorded) == ([], 0)
    assert dump.exists() and mine.exists()


def test_system_check_says_what_is_left_from_before() -> None:
    said = "1 MB in somewhere"
    profile = check.SystemProfile(
        os_name="x", cpu_threads=1, ram_gb=8, gpu_name=None, old_backup_copies=said
    )
    recs = check.build_recommendations(profile)
    assert {r["id"]: r["detail"] for r in recs}["old_backup_copies"] == said


# ------------------------------------------------------------------ restic's exit codes
def restic_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, stderr: str = ""
) -> dict[str, Any]:
    out = json.dumps({"message_type": "summary", "snapshot_id": "abc123"})

    def fake(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, code, out, stderr)

    monkeypatch.setattr(backup_runner.restic, "available", lambda: True)
    monkeypatch.setattr(backup_runner.subprocess, "run", fake)
    return backup_runner.run_restic_backup([tmp_path], repository="REPO")


def test_every_file_read_is_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    result = restic_run(monkeypatch, tmp_path, 0)
    assert result["status"] == "ok" and result["summary"]["snapshot_id"] == "abc123"


def test_some_files_unread_is_incomplete(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lines = "\n".join(
        json.dumps({"message_type": "error", "during": during, "item": item})
        for during, item in (("scan", "/a"), ("archival", "/a"), ("archival", "/b"))
    )
    result = restic_run(monkeypatch, tmp_path, 3, f"{lines}\nwarning: some files\n")
    assert result["status"] == "incomplete" and result["unread_files"] == 2
    assert result["summary"]["snapshot_id"] == "abc123"
    assert "2 file(s)" in result["reason"]


@pytest.mark.parametrize(("code", "said"), [(11, "locked"), (12, "recovery key")])
def test_other_exit_codes_are_failures(
    code: int, said: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = restic_run(monkeypatch, tmp_path, code, "details")
    assert result["status"] == "failed" and said in result["error"]
    assert "summary" not in result


@needs_db
async def test_an_incomplete_run_is_not_the_latest_copy_and_fails_its_restore_test(
    database: None,
) -> None:
    now = datetime.now(UTC)

    def run(status: str, age: int) -> AuditLog:
        return AuditLog(
            action_type="BACKUP_SNAPSHOT",
            dest_path="/backups",
            created_at=now - timedelta(hours=age),
            details={
                "status": status,
                "method": {"method": "restic"},
                "restic": {"status": status, "repository": "drive-repo"},
            },
            reversible=False,
        )

    async with AsyncSessionLocal() as db:
        db.add(run("incomplete", 1))
        await db.commit()
        only = await backup_schedules.copy_places(db)
        assert only["local_copy"]["status"] == "incomplete"  # nothing better: say so

        complete = run("ok", 25)
        db.add(complete)
        await db.commit()
        places = await backup_schedules.copy_places(db)
        assert places["local_copy"]["status"] == places["offsite_copy"]["status"] == "ok"
        assert (await backup_schedules.last_backup(db) or {})["status"] == "incomplete"

        latest = run("incomplete", 0)
        db.add(latest)
        await db.commit()
        report = await backup_schedules.run_restore_drill(db, latest.id)
        assert not report["passed"]
        assert "every_file_read" in {c["check"] for c in report["checks"] if not c["ok"]}
