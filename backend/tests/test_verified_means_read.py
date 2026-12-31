"""A backup is verified, and damage cleared, only by what read it back."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.db.models import AuditLog
from app.modules.backups import runner, verified

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _row(action: str, minutes: int, dest: str | None = None, **details: Any) -> AuditLog:
    return AuditLog(
        id=uuid.uuid4(),
        action_type=action,
        created_at=NOW + timedelta(minutes=minutes),
        dest_path=dest,
        source_path=dest,
        details=details,
    )


def _restic_backup() -> AuditLog:
    return _row("RESTIC_SNAPSHOT", 0, "repo", status="ok", repository="repo")


def _test_of(backup: AuditLog, minutes: int, **details: Any) -> AuditLog:
    return _row("RESTORE_TEST", minutes, snapshot_id=str(backup.id), passed=True, **details)


def test_only_a_drill_makes_a_restic_backup_verified() -> None:
    backup = _restic_backup()
    assert verified._judge([backup, _test_of(backup, 1)])[2] == set()
    assert verified._judge([backup, _test_of(backup, 1, kind="drill")])[2] == {backup.id}


@pytest.mark.parametrize(
    ("answer", "cleared"),
    [
        ({"read_data_subset": "5%"}, False),
        ({"read_data_subset": "100%"}, True),
    ],
)
def test_damage_a_check_found_needs_a_check_of_everything(answer: dict, cleared: bool) -> None:
    rows = [
        _row("RESTIC_CHECK", 1, repository="repo", status="failed", damaged=True),
        _row("RESTIC_CHECK", 2, repository="repo", status="ok", **answer),
    ]
    assert ("repo" not in verified._judge(rows)[3]) is cleared


def test_the_quick_test_clears_no_damage_of_a_restic_place() -> None:
    backup = _restic_backup()
    found = _row("RESTIC_CHECK", 1, repository="repo", status="failed", damaged=True)

    assert "repo" in verified._judge([backup, found, _test_of(backup, 2)])[3]
    assert "repo" not in verified._judge([backup, found, _test_of(backup, 2, kind="drill")])[3]


def test_paths_picked_by_hand_are_never_the_verified_backup() -> None:
    assert verified._whole(_restic_backup())
    assert not verified._whole(_row("RESTIC_SNAPSHOT", 0, status="ok", chosen_paths=True))


def test_a_run_that_copied_no_folder_is_never_a_compared_copy() -> None:
    row = _row("BACKUP_SNAPSHOT", 1, status="ok", method={"method": "robocopy"}, projects={})

    assert not verified._copy_was_compared(row)


def test_pattern_signs_in_a_name_mean_only_the_name() -> None:
    assert runner.restic_pattern("C:\\A\\Scans [1]*?") == "C:\\A\\Scans [[]1][*][?]"


def test_a_project_inside_a_skipped_folder_is_not_left_out(tmp_path: Path) -> None:
    for name in ("skip/project", "skip/other"):
        (tmp_path / name).mkdir(parents=True)

    left_out = runner._excluded_but(tmp_path, ["skip"], [], [tmp_path / "skip" / "project"])

    assert left_out == [str(tmp_path / "skip" / "other")]
    assert runner._excluded_but(tmp_path, ["skip"], [], [tmp_path / "skip"]) == []


@pytest.mark.skipif(not shutil.which("restic"), reason="restic is not installed")
def test_real_restic_leaves_out_only_the_named_folder(tmp_path: Path) -> None:
    source = tmp_path / "files"
    for name in ("Scans [1]", "Scans 1"):
        (source / name).mkdir(parents=True)
        (source / name / "page.txt").write_text("made up", encoding="utf-8")
    password = tmp_path / "password"
    password.write_text("made-up-for-a-test", encoding="utf-8")
    repo = str(tmp_path / "repo")
    env = {**os.environ, "RESTIC_PASSWORD_FILE": str(password)}
    subprocess.run(["restic", "-r", repo, "init"], env=env, check=True, capture_output=True)

    result = runner.run_restic_backup(
        [source],
        repository=repo,
        password_file=str(password),
        exclude_paths=[source / "Scans [1]"],
    )

    listed = subprocess.run(
        ["restic", "-r", repo, "ls", "latest"], env=env, check=True, capture_output=True, text=True
    ).stdout
    assert result["status"] == "ok", result
    assert "Scans 1/page.txt" in listed
    assert "Scans [1]/page.txt" not in listed


def test_a_quick_test_clears_no_damage_a_drill_found_in_files() -> None:
    backup = _row("BACKUP_SNAPSHOT", 0, "/drive", status="ok")
    failed = {"snapshot_id": str(backup.id), "passed": False, "damaged": True}
    found = _row("RESTORE_TEST", 1, kind="drill", **failed)

    assert "/drive" in verified._judge([backup, found, _test_of(backup, 2)])[3]
    assert "/drive" not in verified._judge([backup, found, _test_of(backup, 2, kind="drill")])[3]


def test_a_quick_test_clears_what_a_quick_test_found() -> None:
    backup = _row("BACKUP_SNAPSHOT", 0, "/drive", status="ok")
    found = _row("RESTORE_TEST", 1, snapshot_id=str(backup.id), passed=False, damaged=True)

    assert "/drive" not in verified._judge([backup, found, _test_of(backup, 2)])[3]


@pytest.mark.skipif(not shutil.which("restic"), reason="restic is not installed")
def test_real_restic_says_which_given_folder_it_left_out(tmp_path: Path) -> None:
    for name in ("kept", "gone [1]"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "page.txt").write_text("made up", encoding="utf-8")
    password = tmp_path / "password"
    password.write_text("made-up-for-a-test", encoding="utf-8")
    repo = str(tmp_path / "repo")
    env = {**os.environ, "RESTIC_PASSWORD_FILE": str(password)}
    subprocess.run(["restic", "-r", repo, "init"], env=env, check=True, capture_output=True)

    result = runner.run_restic_backup(
        [tmp_path / "kept", tmp_path / "gone [1]"],
        repository=repo,
        password_file=str(password),
        exclude_paths=[tmp_path / "gone [1]"],
    )

    assert result["status"] == "partial", result
    assert result["reason"] == f"Not in the snapshot: {tmp_path / 'gone [1]'}."


def test_a_windows_path_is_looked_up_as_restic_names_it() -> None:
    assert runner._snapshot_path("C:\\Users\\Me\\") == "/C/Users/Me"
