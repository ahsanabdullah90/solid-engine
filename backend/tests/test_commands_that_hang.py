"""A command that hangs is ended, and nothing half-made is taken for a finished one."""

from __future__ import annotations

import sys
from pathlib import Path

import psutil
import pytest

from app.modules.vault import personal_vault
from app.services import local_runtime, long_run

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", tmp_path / "runtime")
    (tmp_path / "runtime").mkdir()
    monkeypatch.setattr(local_runtime, "data_root", lambda: tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(local_runtime, "pg_binary", lambda name: name)
    monkeypatch.setattr(local_runtime, "pinned_pg_binary", lambda name: None)
    monkeypatch.setattr(local_runtime, "db_params", lambda: {"user": "u", "password": "made-up"})
    return tmp_path / "data"


def _made(command: list[str]) -> Path:
    folder = Path(command[command.index("-D") + 1])
    folder.mkdir()
    (folder / "PG_VERSION").write_text("16", encoding="utf-8")
    return folder


def test_a_first_database_that_was_cut_off_is_not_taken_for_one(
    cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut(command: list[str]) -> tuple[int, str]:
        _made(command)
        raise KeyboardInterrupt  # the window was closed

    monkeypatch.setattr(local_runtime, "_run_initdb", cut)
    with pytest.raises(KeyboardInterrupt):
        local_runtime._create_cluster()
    assert not local_runtime.uses_local_database()

    monkeypatch.setattr(local_runtime, "_run_initdb", lambda c: (_made(c) and 0, ""))
    local_runtime._create_cluster()

    assert local_runtime.uses_local_database()
    assert (cluster / "pgdata.unfinished-1" / "PG_VERSION").is_file()  # kept, not removed


def test_a_folder_holding_something_else_is_left_alone(
    cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (cluster / "pgdata").mkdir()
    (cluster / "pgdata" / "mine.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(local_runtime.LocalRuntimeError, match="not empty"):
        local_runtime._create_cluster()

    assert (cluster / "pgdata" / "mine.txt").read_text(encoding="utf-8") == "keep"


def test_initdb_that_takes_too_long_is_ended_with_what_it_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(local_runtime, "INITDB_SECONDS", 3)
    note = tmp_path / "child.txt"
    parent = (
        "import subprocess, sys, time, pathlib\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(note)!r}).write_text(str(child.pid))\n"
        "time.sleep(60)\n"
    )

    with pytest.raises(local_runtime.LocalRuntimeError, match="did not finish"):
        local_runtime._run_initdb([sys.executable, "-c", parent])

    child = int(note.read_text())
    assert not psutil.pid_exists(child) or psutil.Process(child).status() == "zombie"


def test_age_that_stops_moving_is_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(personal_vault, "AGE_STALL_SECONDS", 1)

    with pytest.raises(personal_vault.VaultError, match="stopped making progress"):
        personal_vault._run_age(SLEEP)


def test_a_command_that_cannot_be_measured_is_not_ended_as_stalled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(long_run, "_bytes_moved", lambda pid: None)  # macOS

    done = long_run.run(
        [sys.executable, "-c", "import time; time.sleep(2)"], stall=0.5, watch_bytes=True
    )

    assert done.returncode == 0
