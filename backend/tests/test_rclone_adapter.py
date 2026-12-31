"""rclone: the exact command lines, no settings in errors, one place that starts it."""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.modules.backups import runner as backup_runner
from app.modules.cloud_storage import cloud_reconciliation
from app.services import long_run, rclone, storage_volumes

APP = Path(__file__).resolve().parents[1] / "app"
ADAPTER = APP / "services" / "rclone.py"
ALLOWED_COMMANDS = {"about", "copyto", "listremotes", "lsf", "lsjson", "size"}


class Runs:
    """Stands in for subprocess.run and remembers what it was asked to start."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(cmd), kwargs))
        stdout = "{}" if cmd[1] in ("about", "size") and self.returncode == 0 else self.stdout
        return subprocess.CompletedProcess(cmd, self.returncode, stdout, self.stderr)


def _use(monkeypatch: pytest.MonkeyPatch, runs: Runs) -> Runs:
    monkeypatch.setattr(subprocess, "run", runs)
    monkeypatch.setattr(long_run, "run", runs)  # an upload or a whole listing
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    return runs


# Recorded from the code as it was before the adapter; they must not change.
def test_the_command_lines_are_unchanged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    local = tmp_path / "b.txt"
    local.write_bytes(b"x")
    listing = [{"Path": "b.txt", "Name": "b.txt", "Hashes": {"md5": hashlib.md5(b"x").hexdigest()}}]
    runs = _use(monkeypatch, Runs(stdout=json.dumps(listing)))

    backup_runner._rclone_size("r:x")
    backup_runner._rclone_size("r:x", "--exclude", "db_snapshots/**")
    backup_runner.plain_dumps_at("r:x/")
    backup_runner._remote_has_files("r:x/db_snapshots")
    cloud_reconciliation.list_rclone_remotes()
    rclone.fetch_rclone_inventory("r:", "/a/b/")
    cloud_reconciliation.upload_and_verify_via_rclone(local, "r:", "\\a\\b.txt")
    storage_volumes.rclone_about("r")

    dumps = ["rclone", "lsf", "r:x/db_snapshots", "--include", backup_runner.DB_DUMP_PATTERN]
    assert [cmd for cmd, _ in runs.calls] == [
        ["rclone", "size", "--json", "r:x"],
        ["rclone", "size", "--json", "r:x", "--exclude", "db_snapshots/**"],
        dumps,
        ["rclone", "lsf", "r:x/db_snapshots"],
        ["rclone", "listremotes"],
        ["rclone", "lsjson", "--hash", "--recursive", "--files-only", "r:a/b"],
        ["rclone", "copyto", str(cloud_reconciliation.UPLOAD_DIR / "b.txt"), "r:a/b.txt"],
        ["rclone", "lsjson", "--hash", "r:a/b.txt"],
        ["rclone", "about", "r:", "--json"],
    ]
    timeouts = [kw.get("timeout") for _, kw in runs.calls]
    # listremotes (fifth) is waited on by the Cloud Offload screen, so it gives up like `about`.
    assert timeouts == [120, 120, 120, 120, 20, None, None, None, 20]
    for (_, kwargs), timeout in zip(runs.calls, timeouts, strict=True):
        assert "env" not in kwargs
        if timeout:
            assert (kwargs["capture_output"], kwargs["text"], kwargs["check"]) == (
                True,
                True,
                False,
            )
        else:  # no time limit: ended only when it stops moving
            assert (kwargs["stall"], kwargs["watch_bytes"]) == (rclone.STALL_SECONDS, True)


def test_a_failing_call_does_not_show_rclone_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("RCLONE_CONFIG_PASS", "config-pass-123")
    local = tmp_path / "b.txt"
    local.write_bytes(b"x")
    said = "denied config-pass-123 secret_access_key=abc987, https://me:hunter2@host/x"
    _use(monkeypatch, Runs(returncode=1, stdout=said, stderr=said))
    errors: list[str] = []
    for call in (
        lambda: rclone.fetch_rclone_inventory("r", "a"),
        lambda: cloud_reconciliation.upload_and_verify_via_rclone(local, "r", "b.txt"),
    ):
        with pytest.raises(rclone.CloudConnectorError) as raised:
            call()
        errors.append(str(raised.value))
    shown = " ".join(errors) + caplog.text
    assert "denied" in shown
    for secret in ("config-pass-123", "abc987", "hunter2"):
        assert secret not in shown


def _starts(source: str, tool: str) -> bool:
    """A command list whose program is `tool`."""
    return any(
        isinstance(node, ast.List)
        and node.elts
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == tool
        for node in ast.walk(ast.parse(source))
    )


def test_only_the_adapter_starts_rclone() -> None:
    offenders = [
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if path != ADAPTER and _starts(path.read_text(encoding="utf-8"), "rclone")
    ]
    assert offenders == []


def test_the_adapter_cannot_sync_move_delete_or_purge() -> None:
    tree = ast.parse(ADAPTER.read_text(encoding="utf-8"))
    commands = {
        node.args[0].elts[0].value  # type: ignore[attr-defined]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("_run", "_run_long")
    }
    assert commands == ALLOWED_COMMANDS
    names = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    words = ("sync", "move", "delete", "purge")
    assert not [name for name in names if any(word in name for word in words)]


def test_the_useful_part_of_an_error_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RCLONE_ASK_PASSWORD", "false")
    said = "Failed to copy https://me:hunter2@host/x: token=abc987, quota exceeded: false alarm"
    _use(monkeypatch, Runs(returncode=1, stderr=said))
    with pytest.raises(rclone.CloudConnectorError) as raised:
        rclone.fetch_rclone_inventory("r", "a")
    assert str(raised.value) == (
        "rclone lsjson failed for r:a: Failed to copy https://***@host/x: "
        "token=***, quota exceeded: false alarm"
    )


def test_a_timeout_does_not_show_rclone_settings_or_a_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RCLONE_CONFIG_PASS", "config-pass-123")

    def slow(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        said = b"waiting at https://me:hun@ter2@host/x with config-pass-123"
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], said, said)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        backup_runner._rclone_size(":http,pass=abc987:x")
    error = raised.value
    shown = f"{error} {error.cmd} {error.output} {error.stderr}"
    assert "https://***@host/x" in shown
    for secret in ("config-pass-123", "abc987", "ter2"):
        assert secret not in shown
    assert error.__context__ is None
    assert error.__cause__ is None
