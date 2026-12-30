"""What a running part says about itself, and how it is stopped."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_supervisor_processes import BACKEND, free_port, listening, until

from app import part_status, run_part
from app.db.models_system import BackupCadence, BackupJobKind, BackupSchedule
from app.modules.backups import schedules
from app.paths import STATUS_DIR
from app.supervisor import parts, process


@pytest.fixture
def status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(part_status._Saying, "file", tmp_path / "part.json")
    yield tmp_path / "part.json"
    part_status._Saying.doing.clear()


def said(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_it_says_what_it_is_finishing_while_it_lasts(status: Path) -> None:
    with part_status.busy("moving a file"):
        with part_status.busy("moving a file"):  # two at once
            pass
        assert said(status)["finishing"] == "moving a file"
        assert parts.beating(status)
    assert said(status)["finishing"] is None


def test_nothing_is_written_by_a_process_that_is_not_a_part(tmp_path: Path) -> None:
    assert part_status._Saying.file is None
    before = set(STATUS_DIR.glob("*")) if STATUS_DIR.is_dir() else set()
    with part_status.busy("moving a file"):
        pass
    assert (set(STATUS_DIR.glob("*")) if STATUS_DIR.is_dir() else set()) == before


def test_a_part_is_well_only_while_it_keeps_saying_so(tmp_path: Path) -> None:
    path = tmp_path / "worker.json"
    assert not parts.beating(path)
    path.write_text(json.dumps({"at": time.time(), "finishing": None}), encoding="utf-8")
    assert parts.beating(path)
    path.write_text(json.dumps({"at": time.time() - 60}), encoding="utf-8")
    assert not parts.beating(path)
    path.write_text("half a li", encoding="utf-8")
    assert not parts.beating(path)


async def test_only_a_request_that_changes_something_is_waited_for(status: Path) -> None:
    seen: list[str | None] = []

    async def app(scope: dict, receive: object, send: object) -> None:
        seen.append(said(status)["finishing"] if status.exists() else None)

    wrapped = run_part.SaysWhatItIsFinishing(app)
    for method, path in (
        ("GET", "/api/vault/items"),
        ("POST", "/api/folders/pick"),
        ("POST", "/api/vault/seal"),
        ("POST", "/api/duplicates/resolve"),
    ):
        await wrapped({"type": "http", "method": method, "path": path}, None, None)  # type: ignore[arg-type]

    assert seen == [None, None, "a vault operation", "a change to your files"]
    assert said(status)["finishing"] is None


async def test_a_stop_is_told_of_a_backup_only_while_one_runs(
    status: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timed job looks every five minutes; finding nothing to do is not a backup."""
    now = datetime(2026, 12, 13, 4, 10, tzinfo=UTC)
    sched = BackupSchedule(
        name="n",
        kind=BackupJobKind.FULL_BACKUP,
        cadence=BackupCadence.DAILY,
        hour=4,
        minute=0,
        weekday=0,
        enabled=True,
        last_run_at=now - timedelta(days=1),
        created_at=now - timedelta(days=5),
    )
    seen: list[str | None] = []

    class DB:
        async def scalars(self, q: object) -> object:
            seen.append(said(status)["finishing"] if status.exists() else None)
            return SimpleNamespace(all=lambda: [sched])

        async def commit(self) -> None:
            return None

    async def run(db: object, kind: object) -> dict:
        seen.append(said(status)["finishing"])
        return {"status": "ok"}

    async def nothing(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(schedules, "run_backup_kind", run)
    monkeypatch.setattr(schedules, "check_guard", nothing)
    monkeypatch.setattr(schedules, "publish_event", nothing)
    monkeypatch.setattr(schedules, "note_outcome", nothing)

    await schedules.run_due_schedules(DB(), now)  # type: ignore[arg-type]

    assert seen == [None, "a backup"]
    assert said(status)["finishing"] is None


def test_the_api_is_well_while_a_long_change_holds_it(tmp_path: Path) -> None:
    path, port = tmp_path / "api.json", free_port()
    with pytest.raises(OSError):
        parts._answers(port)
    assert not parts.api_is_well(port, path)
    path.write_text(json.dumps({"at": time.time(), "finishing": None}), encoding="utf-8")
    assert not parts.api_is_well(port, path)
    path.write_text(json.dumps({"at": time.time(), "finishing": "a vault operation"}), "utf-8")
    assert parts.api_is_well(port, path)


def test_a_start_forgets_what_the_run_before_said(tmp_path: Path) -> None:
    path = tmp_path / "worker.json"
    path.write_text(json.dumps({"at": time.time(), "finishing": "moving a file"}), "utf-8")
    part = process.Program(
        "worker",
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        log=tmp_path / "worker.log",
        healthy=lambda: True,
        status=path,
    )
    assert part.finishing() == "moving a file"
    part.start()
    try:
        assert part.finishing() is None
    finally:
        part.kill()


def test_a_request_under_way_is_finished_before_the_api_leaves(tmp_path: Path) -> None:
    port = free_port()
    status_file = STATUS_DIR / "api.json"
    part = process.Program(
        "api",
        [
            sys.executable,
            "-c",
            "import sys; from app.run_part import run_api; "
            f"sys.exit(run_api({port}, app='tests.slow_app:app'))",
        ],
        log=tmp_path / "api.log",
        cwd=BACKEND,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
        healthy=lambda: listening(port),
        status=status_file,
    )
    answered: list[int] = []

    def ask() -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(f"http://127.0.0.1:{port}/api/cloud/slow", method="POST")
        with opener.open(request, timeout=30) as reply:
            answered.append(reply.status)

    part.start()
    try:
        assert until(part.healthy), (tmp_path / "api.log").read_text(errors="replace")
        asking = threading.Thread(target=ask)
        asking.start()
        assert until(lambda: part.finishing() == "a cloud transfer", 10)

        part.ask_to_stop()

        asking.join(30)
        assert answered == [200]
        assert until(lambda: part.exit_code() == 0, 30)
    finally:
        part.kill()


def test_the_parts_the_supervisor_starts(tmp_path: Path) -> None:
    log = tmp_path / "part.log"
    worker, watcher = parts.worker("py", log=log), parts.watcher("py", log=log)
    api = parts.api("py", 8123, log=log)
    assert [p.name for p in (api, worker, watcher)] == ["api", "worker", "watcher"]
    assert worker._command == ["py", str(parts.RUN_APP), "part", "worker"]
    assert api._command[-3:] == ["api", "--port", "8123"]
    assert watcher._status == STATUS_DIR / "watcher.json"


def test_run_part_needs_a_port_for_the_api() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "app.run_part", "api"],
        check=False,
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2 and "--port" in done.stderr
