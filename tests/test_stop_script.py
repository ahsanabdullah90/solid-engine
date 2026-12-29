"""stop.ps1 closes a process only when it can show the launcher started that very one."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="stop.ps1 is for Windows")


def powershell(*arguments: str) -> str:
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", *arguments]
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=60).stdout


@pytest.fixture
def process() -> Iterator[subprocess.Popen]:
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield running
    running.kill()
    running.wait()


def identity(pid: int) -> dict[str, str]:
    """What start.ps1 writes down about a part besides its number."""
    ask = f"$p = Get-Process -Id {pid}; $p.StartTime.ToUniversalTime().Ticks; $p.Path"
    started, path = powershell("-Command", ask).split("\n")[:2]
    return {"started": started.strip(), "path": path.strip()}


@pytest.mark.parametrize(
    ("saved", "closed"),
    [
        ("the same start time and program", True),
        ("another start time", False),
        ("another program", False),
        ("an older list, written while it ran", True),
        ("an older list, written before it started", False),
    ],
)
def test_only_the_launchers_own_process_is_closed(
    tmp_path: Path, process: subprocess.Popen, saved: str, closed: bool
) -> None:
    entry: dict[str, object] = {"name": "fastapi", "pid": process.pid}
    if not saved.startswith("an older list"):
        entry.update(identity(process.pid))
    if saved == "another start time":
        entry["started"] = "1"
    if saved == "another program":
        entry["path"] = r"C:\Windows\System32\notepad.exe"
    (tmp_path / "stop.ps1").write_bytes((ROOT / "stop.ps1").read_bytes())
    pid_file = tmp_path / ".solid_logs" / "pids.json"
    pid_file.parent.mkdir()
    pid_file.write_text(json.dumps([entry]), encoding="utf-8")
    if saved.startswith("an older list"):
        # Set the time outright: a file's own stamp is coarse and can read as earlier than
        # a process started a moment before.
        shift = -3600 if saved.endswith("before it started") else 5
        os.utime(pid_file, (time.time() + shift, time.time() + shift))

    output = powershell("-File", str(tmp_path / "stop.ps1"))

    if closed:
        process.wait(timeout=20)
        assert "Stopped fastapi" in output
    else:
        assert process.poll() is None
        assert "nothing was closed" in output
    assert not pid_file.exists()
