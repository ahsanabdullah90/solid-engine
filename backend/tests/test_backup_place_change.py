# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""After the backup place is changed, setup makes the restic repository at the new one."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_cloud_outbound import database, needs_db  # noqa: F401

from app.db.models import AuditLog
from app.db.session import AsyncSessionLocal
from app.modules.backups import runner as backup_runner
from app.services.backup_folder import Install
from app.services.secret_store import SecretStoreError

INSTALL = Install("pc-1a2b3c")


def restic_answers(monkeypatch: pytest.MonkeyPatch, **codes: int) -> list[tuple[str, str]]:
    """A fake restic with a stored key; `codes` are the exit codes of init and cat."""
    ran: list[tuple[str, str]] = []

    def fake(cmd: list[str], **kwargs: Any) -> Any:
        ran.append((cmd[3], kwargs["env"]["RESTIC_PASSWORD"]))
        return SimpleNamespace(returncode=codes.get(cmd[3], 0), stdout="", stderr="said no")

    monkeypatch.setattr(backup_runner.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(backup_runner.subprocess, "run", fake)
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
async def test_a_repository_counts_only_at_the_place_it_is_at(
    database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first, second = str(tmp_path / "first"), str(tmp_path / "second")
    made_at = str(Path(first) / "solid-engine-restic")  # from before the computers' own folders
    monkeypatch.setattr(backup_runner, "has_secret", lambda name: True)
    async with AsyncSessionLocal() as db:
        db.add(AuditLog(action_type="RESTIC_SETUP", dest_path=made_at, reversible=False))
        await db.commit()
        assert await backup_runner.repository_made_here(db, first)
        assert not await backup_runner.repository_made_here(db, second)
        assert not await backup_runner.repository_made_here(db, None)

        # One copied there by hand is found by its files.
        install = await backup_runner.get_install(db)
        copied = Path(backup_runner.restic_repo_for_target(second, install))
        copied.mkdir(parents=True)
        (copied / "config").write_text("x", encoding="utf-8")
        assert await backup_runner.repository_made_here(db, second)

        monkeypatch.setattr(backup_runner, "has_secret", lambda name: False)
        assert not await backup_runner.repository_made_here(db, first)
