"""The app's own parts: how each is started and how it is known to be well.

``app.run_part`` is what they run; what it writes to its status file is read here.
"""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from app.paths import PROGRAM_DIR, STATUS_DIR
from app.supervisor.process import Program

BACKEND_DIR = PROGRAM_DIR / "backend"
RUN_APP = BACKEND_DIR / "scripts" / "run_app.py"  # catches a refusal to run (see there)
BEATING_WITHIN = 30.0  # seconds: it writes every few


def said(status: Path) -> dict[str, Any]:
    try:
        return json.loads(status.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def beating(status: Path) -> bool:
    return time.time() - float(said(status).get("at", 0)) < BEATING_WITHIN


def _answers(port: int) -> bool:
    url = f"http://127.0.0.1:{port}/api/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never by a proxy
    with opener.open(url, timeout=5) as reply:
        return reply.status == 200


def api_is_well(port: int, status: Path) -> bool:
    """It answers, or it is in the middle of a change: a long file move can hold it."""
    try:
        if _answers(port):
            return True
    except OSError:
        pass
    return bool(said(status).get("finishing")) and beating(status)


def api(python: str, port: int, *, log: Path, check: bool = False) -> Program:
    status = STATUS_DIR / "api.json"
    return Program(
        "api",
        [python, str(RUN_APP), "part", "api", "--port", str(port), *(["--check"] if check else [])],
        log=log,
        cwd=BACKEND_DIR,
        healthy=lambda: api_is_well(port, status),
        status=status,
    )


def move(python: str, port: int, *, log: Path) -> Program:
    """The move part answers like the API, on its own status file."""
    status = STATUS_DIR / "move.json"
    return Program(
        "move",
        [python, str(RUN_APP), "part", "move", "--port", str(port)],
        log=log,
        cwd=BACKEND_DIR,
        healthy=lambda: api_is_well(port, status),
        status=status,
    )


def _beating_part(name: str, python: str, log: Path) -> Program:
    status = STATUS_DIR / f"{name}.json"
    return Program(
        name,
        [python, str(RUN_APP), "part", name],
        log=log,
        cwd=BACKEND_DIR,
        healthy=lambda: beating(status),
        status=status,
    )


def worker(python: str, *, log: Path) -> Program:
    return _beating_part("worker", python, log)


def watcher(python: str, *, log: Path) -> Program:
    return _beating_part("watcher", python, log)
