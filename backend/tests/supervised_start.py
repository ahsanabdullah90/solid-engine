"""``run_app.py start`` and ``stop`` with stand-in scripts and one stand-in part.

Run as ``python tests/supervised_start.py <folder> <command words>``. The folder holds the
stand-in scripts and takes the logs, the lock and the state files of this run.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from app import paths
from app.supervisor import lock, process, run

PART = "import sys; print('the part is up', flush=True); sys.stdin.read()"


def build(folder: Path, plan: dict[str, Any], python: str) -> list:
    if (folder / "breaks").is_file():
        raise RuntimeError("something nobody thought of")
    log = folder / "api.log"
    healthy = lambda: log.is_file() and "the part is up" in log.read_text(encoding="utf-8")  # noqa: E731
    return [process.Program("api", [python, "-c", PART], log=log, healthy=healthy)]


def main(argv: list[str]) -> int:
    folder = Path(argv[0])
    if (folder / "installed").is_file():
        run.DATA_HOME = folder  # as if the data were outside the program folder
        paths.DATA_HOME = folder
    run.SCRIPTS = folder
    run.LOG_DIR = folder / "logs"
    run.STOP_FILE = run.LOG_DIR / "stop.request"
    run.PIDS_FILE = run.LOG_DIR / "pids.json"
    run.PORTS_FILE = run.LOG_DIR / "ports.json"
    run.RESTART_FILE = run.LOG_DIR / "restart.request"
    run.build = lambda plan, python: build(folder, plan, python)
    lock.app_lock = lambda: lock.InstanceLock(folder / "supervisor.lock")
    return run.main(argv[1:], show=lambda text: (folder / "shown").write_text(text, "utf-8"))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
