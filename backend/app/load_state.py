"""How far loading another computer's database is (`services/new_pc_steps.py` does the loading).

The supervisor asks this before and after a start, so only the standard library and app.paths.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from app import paths


def file(name: str) -> Path:
    """``load-request``, ``load-running`` or ``load-result`` in the data folder."""
    return paths.DATA_HOME / f"load-{name}.json"


def read(name: str) -> dict[str, Any] | None:
    try:
        found = json.loads(file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def write(name: str, content: dict[str, Any]) -> None:
    """Replace the file in one step, and have it on the disk before going on."""
    target = file(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".tmp")
    with part.open("w", encoding="utf-8") as out:
        json.dump(content, out, indent=1)
        out.flush()
        os.fsync(out.fileno())
    os.replace(part, target)


def waiting() -> bool:
    if file("request").exists() or file("running").exists():
        return True
    found = read("result")  # a swap back that was cut off is finished at the next start
    return found is not None and found.get("state") == "going_back"


def unconfirmed() -> bool:
    """A database was loaded and the app has not yet been up on it."""
    found = read("result")
    return found is not None and found.get("state") == "loaded" and not found.get("confirmed")


def confirm() -> None:
    """The app is up: from now on the loaded database is never swapped back."""
    if unconfirmed():
        write("result", {**(read("result") or {}), "confirmed": True})
