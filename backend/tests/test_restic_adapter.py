"""restic: the exact command lines, no password on them or in errors, one place that starts it."""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.modules.backups import runner as backup_runner
from app.modules.backups import schedules as backup_schedules
from app.services import long_run, restic
from app.services.backup_folder import Install

APP = Path(__file__).resolve().parents[1] / "app"
SECRET = "sekret-value-123"


class Runs:
    """Stands in for subprocess.run and remembers what it was asked to start."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(cmd), kwargs))
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def stored_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RESTIC_PASSWORD", "RESTIC_PASSWORD_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(backup_runner.settings, "restic_password_file", None)
    monkeypatch.setattr(backup_runner, "read_secret", lambda _name: SECRET)
    monkeypatch.setattr(backup_runner, "store_secret", lambda _name, _value: None)
    monkeypatch.setattr(backup_runner, "generate_recovery_key", lambda: SECRET)
    monkeypatch.setattr(backup_runner, "backup_excluded_dirs", lambda: ["EXCLUDED"])
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")


def _use(monkeypatch: pytest.MonkeyPatch, runs: Runs) -> Runs:
    monkeypatch.setattr(subprocess, "run", runs)
    monkeypatch.setattr(long_run, "run", runs)
    return runs


# Recorded from the code as it was before the adapter; they must not change.
def test_the_command_lines_are_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored_secret: None
) -> None:
    runs = _use(monkeypatch, Runs(stdout='{"total_size": 5}'))
    folder, skipped = tmp_path / "project", tmp_path / "project" / "skip"
    skipped.mkdir(parents=True)

    backup_runner.run_restic_backup([folder], repository="REPO", exclude_paths=[skipped])
    backup_runner.run_restic_backup([folder], repository="REPO", tags=["a", "b"])
    backup_runner.run_restic_check(repository="REPO")
    backup_runner.run_restic_check(repository="REPO", read_data_subset="10%")
    backup_runner.setup_restic(str(tmp_path), Install("pc-1"))
    backup_runner.measure_backup_size(str(tmp_path), "restic", "REPO", Install("pc-1"))
    backup_schedules._restic_restore_dry_run(None, "REPO")
    backup_schedules._restic_restore_dry_run("abc123", "REPO")

    new_repo = str(tmp_path / "pc-1" / "solid-engine-restic")
    commands = [cmd for cmd, _ in runs.calls]
    for cmd in commands[-2:]:
        cmd[cmd.index("--target") + 1] = "TEMP"
    backup = ["restic", "-r", "REPO", "backup", "--json"]
    path = str(folder.resolve())
    sealed = ["--exclude", ".solid_quarantine/vault_originals"]  # added 2027-01-02
    first = ["--exclude", str(skipped.resolve()), "--tag", "solid-engine", "--exclude", "EXCLUDED"]
    first += [*sealed, path]
    unlock = ["restic", "-r", "REPO", "unlock"]  # stale locks only, before each backup
    assert commands == [
        unlock,
        [*backup, *first],
        unlock,
        [*backup, "--tag", "a", "--tag", "b", "--exclude", "EXCLUDED", *sealed, path],
        ["restic", "-r", "REPO", "check", "--read-data-subset=5%"],
        ["restic", "-r", "REPO", "check", "--read-data-subset=10%"],
        ["restic", "-r", new_repo, "init"],
        ["restic", "-r", "REPO", "stats", "--mode", "raw-data", "--json"],
        ["restic", "-r", "REPO", "restore", "latest", "--target", "TEMP", "--dry-run"],
        ["restic", "-r", "REPO", "restore", "abc123", "--target", "TEMP", "--dry-run"],
    ]
    # A backup has no fixed short limit: `long_run` ends it when it stops moving.
    limits = [kw.get("timeout") for _, kw in runs.calls]
    assert limits == [300, None, 300, None, None, None, 300, 300, None, None]
    hours = [kw.get("limit") for cmd, kw in runs.calls if "check" in cmd or "restore" in cmd]
    assert hours == [14400] * 4
    for cmd, kwargs in runs.calls:
        assert SECRET not in " ".join(cmd)
        assert kwargs["env"]["RESTIC_PASSWORD"] == SECRET
        if not {"backup", "check", "restore"} & set(cmd):
            ran = (kwargs["capture_output"], kwargs["text"], kwargs["check"])
            assert ran == (True, True, False)


def test_a_failing_call_does_not_show_the_password(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stored_secret: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    said = f"wrong password {SECRET} for rest:https://me:hunter2@host/repo"
    _use(monkeypatch, Runs(returncode=1, stdout=said, stderr=said))
    results = [
        backup_runner.run_restic_backup([tmp_path], repository="REPO"),
        backup_runner.run_restic_check(repository="REPO"),
        backup_runner.setup_restic(str(tmp_path), Install("pc-1")),
        backup_runner.measure_backup_size(str(tmp_path), "restic", "REPO", Install("pc-1")),
        backup_schedules._restic_restore_dry_run(None, "REPO"),
    ]
    shown = repr(results) + caplog.text
    assert "wrong password" in shown
    assert SECRET not in shown
    assert "hunter2" not in shown


def test_a_timeout_does_not_show_the_password_or_a_login(
    monkeypatch: pytest.MonkeyPatch, stored_secret: None
) -> None:
    repo = "rest:https://me:hunter2@host/repo"

    def slow(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        said = f"waiting for {repo} with {SECRET}"
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], said.encode(), said.encode())

    monkeypatch.setattr(subprocess, "run", slow)
    monkeypatch.setattr(long_run, "run", slow)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        restic.stats(repo, env=backup_runner.build_restic_env(None))
    error = raised.value
    shown = f"{error} {error.cmd} {error.output} {error.stderr}"
    assert "rest:https://***@host/repo" in shown
    assert SECRET not in shown
    assert "hunter2" not in shown
    assert error.__context__ is None
    assert error.__cause__ is None
    assert error.timeout == 300


def test_a_login_whose_password_holds_an_at_sign_is_hidden_whole(
    monkeypatch: pytest.MonkeyPatch, stored_secret: None
) -> None:
    said = "cannot reach rest:https://me:hun@ter2@host/repo today"
    _use(monkeypatch, Runs(returncode=1, stderr=said))
    result = backup_runner.run_restic_check(repository="REPO")
    assert result["error"] == "cannot reach rest:https://***@host/repo today"


def _starts(source: str, tool: str) -> bool:
    """A command list whose program is `tool`."""
    return any(
        isinstance(node, ast.List)
        and node.elts
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == tool
        for node in ast.walk(ast.parse(source))
    )


def test_only_the_adapter_starts_restic() -> None:
    offenders = [
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if path != APP / "services" / "restic.py"
        and _starts(path.read_text(encoding="utf-8"), "restic")
    ]
    assert offenders == []


def test_the_useful_part_of_an_error_stays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored_secret: None
) -> None:
    said = (
        "Fatal: unable to open repository at rest:https://me:hunter2@host/repo: "
        f"wrong password {SECRET} or no key found"
    )
    _use(monkeypatch, Runs(returncode=1, stderr=said))
    result = backup_runner.run_restic_check(repository="REPO")
    assert result["error"] == (
        "Fatal: unable to open repository at rest:https://***@host/repo: "
        "wrong password *** or no key found"
    )
