"""A supervisor for the tests to kill: it takes the lock, starts what it is told and waits.

Run as ``python tests/supervised_app.py '<json>'``. It prints the process numbers once all answer.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from app.supervisor import lock, process, servers, tie

# Waits for its input to end, like a part of the app. Asked to, it starts programs as a part
# would: "own" one of its own and one the way the app starts Ollama, "plain" only its own. It
# says which; "0" is none.
STAND_IN = """
import subprocess, sys
own = outlives = 0
command = [getattr(sys, "_base_executable", sys.executable), "-c", "import time; time.sleep(600)"]
if sys.argv[1] != "none":
    own = subprocess.Popen(command).pid
if sys.argv[1] == "own":
    from app import part_status
    from app.services import local_ai
    part_status.begin("stand-in")
    started = local_ai._launch_on_its_own(command)
    outlives = getattr(started, "pid", started)
print(own, outlives, flush=True)
sys.stdin.read()
"""


def main() -> int:
    wanted = json.loads(sys.argv[1])
    folder = Path(wanted["folder"])
    tie.tie_to_this_process()
    held = lock.InstanceLock(folder / "supervisor.lock")
    if not held.acquire():
        return 3
    stand_in = process.Program(
        "worker",
        [wanted.get("python", sys.executable), "-c", STAND_IN, wanted.get("starts", "none")],
        log=folder / "stand-in.log",
        healthy=lambda: bool((folder / "stand-in.log").read_text().strip()),
    )
    parts: list = [stand_in]
    if "database" in wanted:
        database = _paths(wanted["database"])
        log = database["data"].parent / "postgres.log"  # the server writes it itself
        parts.append(servers.database(log=log, **database))
    if "redis" in wanted:
        parts.append(servers.redis(log=folder / "redis.log", **_paths(wanted["redis"])))
    for part in parts:
        part.start()
    deadline = time.monotonic() + 120
    while not all(_answers(part) for part in parts):
        if time.monotonic() > deadline:
            return 4
        time.sleep(0.2)
    own, outlives = map(int, (folder / "stand-in.log").read_text().split()[-2:])
    print(json.dumps({"stand-in": stand_in.pid, "its own": own, "outlives": outlives}), flush=True)
    time.sleep(600)
    return 0


def _paths(settings: dict) -> dict:
    return {
        key: Path(value) if key in ("binaries", "data") else value
        for key, value in settings.items()
    }


def _answers(part: servers.WindowsDatabase | process.Program) -> bool:
    try:
        return part.healthy()
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main())
