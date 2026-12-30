# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""After the backup place is changed, setup makes the restic repository at the new one."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_cloud_outbound import database, needs_db  # noqa: F401

from app.db.models import AuditLog
from app.db.session import AsyncSessionLocal
from app.modules.backups import runner as backup_runner
from app.services import long_run
from app.services.backup_folder import Install
from app.services.secret_store import SecretStoreError

INSTALL = Install("pc-1a2b3c")


def restic_answers(monkeypatch: pytest.MonkeyPatch, **codes: int) -> list[tuple[str, str]]:
    """A fake restic with a stored key; `codes` are the exit codes of init and cat."""
    ran: list[tuple[str, str]] = []

    def fake(cmd: list[str], **kwargs: Any) -> Any:
        ran.append((cmd[3], kwargs["env"].get("RESTIC_PASSWORD", "")))
        return SimpleNamespace(returncode=codes.get(cmd[3], 0), stdout="", stderr="said no")

    monkeypatch.setattr(backup_runner.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(backup_runner.subprocess, "run", fake)
    monkeypatch.setattr(long_run, "run", fake)
    monkeypatch.setattr(backup_runner, "has_secret", lambda name: True)
    monkeypatch.setattr(backup_runner, "read_secret", lambda name: "THE-KEY")
    monkeypatch.setattr(backup_runner, "store_secret", lambda n, v: pytest.fail("replaced"))
    return ran


def test_a_later_repository_opens_with_the_same_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran = restic_answers(monkeypatch)
    result = backup_runner.setup_restic(str(tmp_path), INSTALL)
    assert result["status"] == "ok" and result["recovery_key"] is None
    assert result["repository"] == str(tmp_path / INSTALL.folder / "solid-engine-restic")
    assert ran == [("init", "THE-KEY")]


def test_a_repository_that_is_there_already_is_used_only_if_the_key_opens_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran = restic_answers(monkeypatch, init=1)
    assert backup_runner.setup_restic(str(tmp_path), INSTALL)["status"] == "ok"
    assert [command for command, _ in ran] == ["init", "cat"]

    restic_answers(monkeypatch, init=1, cat=12)
    refused = backup_runner.setup_restic(str(tmp_path), INSTALL)
    assert refused["status"] == "failed" and "said no" in refused["error"]


def test_nothing_is_made_when_the_stored_key_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran = restic_answers(monkeypatch)

    def refuse(name: str) -> str:
        raise SecretStoreError("another computer's key")

    monkeypatch.setattr(backup_runner, "read_secret", refuse)
    assert backup_runner.setup_restic(str(tmp_path), INSTALL)["status"] == "failed"
    assert ran == []


@needs_db
async def test_a_folder_that_is_there_is_looked_into(
    database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first, second = str(tmp_path / "first"), str(tmp_path / "second")
    made_at = str(Path(first) / "solid-engine-restic")  # from before the computers' own folders
    monkeypatch.setattr(backup_runner, "has_secret", lambda name: True)
    async with AsyncSessionLocal() as db:
        db.add(AuditLog(action_type="RESTIC_SETUP", dest_path=made_at, reversible=False))
        await db.commit()
        # The drive is not plugged in: the record is all there is to go by.
        assert await backup_runner.repository_made_here(db, first)
        assert not await backup_runner.repository_made_here(db, second)
        assert not await backup_runner.repository_made_here(db, None)

        # A new or wiped drive with the same letter: setup is offered again.
        Path(first).mkdir()
        assert not await backup_runner.repository_made_here(db, first)
        Path(made_at).mkdir()
        (Path(made_at) / "config").write_text("x", encoding="utf-8")
        assert await backup_runner.repository_made_here(db, first)

        monkeypatch.setattr(backup_runner, "has_secret", lambda name: False)
        assert not await backup_runner.repository_made_here(db, first)


@needs_db
async def test_a_cloud_remote_that_lost_its_repository_can_be_set_up_again(
    database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_runner, "has_secret", lambda name: True)
    start = datetime.now(UTC)

    def row(action: str, minutes: int, **details: Any) -> AuditLog:
        return AuditLog(
            action_type=action,
            dest_path=repository,
            details=details,
            created_at=start + timedelta(minutes=minutes),
            reversible=False,
        )

    async with AsyncSessionLocal() as db:
        install = await backup_runner.get_install(db)
        repository = backup_runner.restic_repo_for_target("drive:Backups", install)
        assert not await backup_runner.repository_made_here(db, "drive:Backups")
        db.add(row("RESTIC_SETUP", 0))
        await db.commit()
        assert await backup_runner.repository_made_here(db, "drive:Backups")

        db.add(row("BACKUP_SNAPSHOT", 1, restic={"repository": repository, "exit_code": 10}))
        await db.commit()
        assert not await backup_runner.repository_made_here(db, "drive:Backups")

        db.add(row("RESTIC_SETUP", 2))  # set up again
        await db.commit()
        assert await backup_runner.repository_made_here(db, "drive:Backups")

        db.add(row("RESTIC_SNAPSHOT", 3, repository=repository, exit_code=11))  # only locked
        await db.commit()
        assert await backup_runner.repository_made_here(db, "drive:Backups")


def test_a_place_that_does_not_answer_is_a_plain_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    restic_answers(monkeypatch)

    def silent(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(backup_runner.subprocess, "run", silent)
    monkeypatch.setattr(long_run, "run", silent)
    result = backup_runner.setup_restic(str(tmp_path), INSTALL)
    assert result == {
        "status": "failed",
        "error": "The backup place did not answer in time. Try again.",
    }


def test_a_run_that_found_no_repository_records_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    restic_answers(monkeypatch, backup=10)
    result = backup_runner.run_restic_backup([tmp_path], repository="REPO")
    assert result["exit_code"] == 10 and "Backups page" in result["error"]
