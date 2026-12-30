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
from app.services import backup_folder, database_copy, long_run
from app.services.backup_folder import Install

ONE = Install("desk-aaaaaa")
TWO = Install("laptop-bbbbbb")


async def install(top_repository: str = "") -> Install:
    async with AsyncSessionLocal() as db:
        return await backup_folder.this_install(db, top_repository=top_repository)


@needs_db
async def test_the_folder_stays_and_another_computer_gets_a_new_one(
    database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_folder, "machine_fingerprint", lambda: "first")
    monkeypatch.setattr(backup_folder.platform, "node", lambda: "Desk.local")
    made = await install("F:/Backups/solid-engine-restic")
    assert made.folder.startswith("Desk-")
    assert made.top_repository == "F:/Backups/solid-engine-restic"

    monkeypatch.setattr(backup_folder.platform, "node", lambda: "Renamed")
    assert await install() == made
    monkeypatch.setattr(backup_folder, "machine_fingerprint", lambda: "")  # unreadable for once
    assert await install() == made

    # The database was brought to another computer: it must not take the first one's folder.
    monkeypatch.setattr(backup_folder, "machine_fingerprint", lambda: "second")
    moved = await install(made.top_repository)
    assert moved.folder != made.folder and moved.folder.startswith("Renamed-")
    assert not moved.top_repository
    assert await install() == moved


@needs_db
async def test_a_new_install_keeps_its_repository_in_its_own_folder(database: None) -> None:
    made = await install()
    assert not made.top_repository
    assert await install("set up later") == made  # still its own


def test_the_folder_name_does_not_carry_the_user_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_folder.Path, "home", lambda: Path("/srv/people/samira"))
    monkeypatch.setattr(backup_folder.platform, "node", lambda: "SAMIRA's PC")
    name = backup_folder._new_folder_name()
    assert "samira" not in name.lower() and name.startswith("pc")


def test_places_inside_the_backup_place(tmp_path: Path) -> None:
    assert backup_runner.own_target(str(tmp_path), ONE) == str(tmp_path / ONE.folder)
    assert backup_runner.own_target("drive:Backups/", ONE) == f"drive:Backups/{ONE.folder}"
    assert backup_runner.own_target("drive:", ONE) == f"drive:{ONE.folder}"
    old = Install("desk-aaaaaa", str(tmp_path / "solid-engine-restic"))
    assert backup_runner.restic_repo_for_target(str(tmp_path), old) == old.top_repository
    # Only at the place it was made at: two such computers must not meet at another one.
    assert backup_runner.restic_repo_for_target(str(tmp_path / "other"), old) == str(
        tmp_path / "other" / old.folder / "solid-engine-restic"
    )
    remote = Install("desk-aaaaaa", "rclone:drive:Backups/solid-engine-restic")
    assert backup_runner.restic_repo_for_target("drive:Backups/", remote) == remote.top_repository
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

    monkeypatch.setattr(database_copy, "dump_and_verify", dumped)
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

    folders = backup_runner.old_copies(str(tmp_path), ONE, recorded)

    assert folders == [str(dump.parent), str(mine.parent)]
    assert backup_runner.old_copies("drive:Backups", ONE, recorded) == []
    assert dump.exists() and mine.exists()


def test_unencrypted_dumps_are_found_in_both_places(tmp_path: Path) -> None:
    """A folder on a drive can be turned into a cloud-synced one after copies were made."""
    name = "solid_engine_2026-01-01_000000.dump"
    for folder in (tmp_path / "db_snapshots", tmp_path / ONE.folder / "db_snapshots"):
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"x")

    folders, count = backup_runner.plain_dumps(str(tmp_path), ONE)

    assert count == 2
    assert folders == [str(tmp_path / "db_snapshots"), str(tmp_path / ONE.folder / "db_snapshots")]
    assert backup_runner.plain_copies_at(str(tmp_path), [], folders) == folders


@needs_db
async def test_where_versioned_backups_were_set_up_is_remembered(
    database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_runner, "has_secret", lambda name: True)
    made_at = "F:/Backups/solid-engine-restic"
    async with AsyncSessionLocal() as db:
        db.add(AuditLog(action_type="RESTIC_SETUP", dest_path=made_at, reversible=False))
        await db.commit()
        assert (await backup_runner.get_install(db)).top_repository == made_at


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
    monkeypatch.setattr(long_run, "run", fake)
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
    assert result["unread_paths"] == ["/a", "/b"] and not result["unread_database_copy"]
    assert result["summary"]["snapshot_id"] == "abc123"
    assert "2 file(s)" in result["reason"]


def test_the_first_ten_unread_files_are_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines = "\n".join(
        json.dumps({"message_type": "error", "item": f"/file-{i:02}"}) for i in range(14)
    )
    result = restic_run(monkeypatch, tmp_path, 3, lines)
    assert result["unread_files"] == 14
    assert result["unread_paths"] == [f"/file-{i:02}" for i in range(10)]


@pytest.mark.parametrize(
    "stderr",
    ["error: open /x: locked\n", json.dumps({"message_type": "error", "item": ""})],
)
def test_a_database_copy_is_not_sent_when_restic_does_not_say_what_it_missed(
    stderr: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = restic_run(monkeypatch, tmp_path, 3, stderr)
    assert result["status"] == "incomplete" and result["unread_files"] == 0
    assert result["unread_database_copy"]


def test_an_unread_database_copy_is_noticed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    line = json.dumps({"message_type": "error", "item": "/d/solid_engine_2026-01-01_000000.dump"})
    assert restic_run(monkeypatch, tmp_path, 3, line)["unread_database_copy"]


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
        latest.details = {
            **latest.details,
            "restic": {**latest.details["restic"], "unread_files": 1, "unread_paths": ["/a"]},
        }
        db.add(latest)
        await db.commit()
        shown = await backup_schedules.last_backup(db) or {}
        assert shown["unread_paths"] == ["/a"] and shown["unread_files"] == 1
        report = await backup_schedules.run_restore_drill(db, latest.id)
        assert not report["passed"]
        assert "every_file_read" in {c["check"] for c in report["checks"] if not c["ok"]}


@pytest.mark.parametrize(
    ("report", "copied"),
    [
        ({"database": {"status": "failed"}, "projects": {}}, False),
        ({"database": {"status": "warning"}}, True),  # written, though it did not verify
        ({"database": {"status": "skipped"}, "restic": {"status": "failed"}}, False),
        ({"database": {"status": "ok"}, "restic": {"status": "failed"}}, True),
        ({"database": {"status": "failed"}, "restic": {"status": "partial"}}, True),
        ({"database": {"status": "failed"}, "projects": {"a": {"status": "ok"}}}, True),
        ({"database": {"status": "failed"}, "projects": {"a": {"status": "failed"}}}, False),
    ],
)
def test_what_counts_as_something_copied(report: dict[str, Any], copied: bool) -> None:
    assert backup_runner._copied_anything(report) is copied


@needs_db
async def test_a_run_that_copied_nothing_is_never_the_latest_copy(database: None) -> None:
    now = datetime.now(UTC)

    def run(status: str, database_status: str, age: int) -> AuditLog:
        return AuditLog(
            action_type="BACKUP_SNAPSHOT",
            dest_path="/backups",
            created_at=now - timedelta(hours=age),
            details={
                "status": status,
                "method": {"method": "off"},
                "database": {"status": database_status},
                "plain_dumps_in_cloud": [],
            },
            reversible=False,
        )

    async with AsyncSessionLocal() as db:
        db.add(run("failed", "failed", 0))
        await db.commit()
        nothing = await backup_schedules.copy_places(db)
        assert nothing == {"local_copy": None, "offsite_copy": None}
        assert (await backup_schedules.last_backup(db) or {})["status"] == "failed"

        db.add(run("partial", "ok", 25))
        await db.commit()
        places = await backup_schedules.copy_places(db)
        assert places["local_copy"]["status"] == "ok"
        assert places["offsite_copy"]["created_at"] < (now - timedelta(hours=1)).isoformat()
