"""Look at this computer and say which setup steps are done, without reading secret values out.

The checks only answer yes or no. They never print, store or publish a key, a path or any other value.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DONE = "done"
MISSING = "missing"
UNKNOWN = "unknown"

LOCAL_MARKS_FILE = Path(".local") / "machine-setup.json"
SECRETS_DIR = Path(".solid_cache") / "secrets"
PORTS_FILE = Path(".solid_logs") / "ports.json"  # written by the launcher
DEFAULT_API_PORT = 8000


@dataclass(frozen=True)
class Item:
    """One setup step that every computer running the app needs (or may want)."""

    key: str
    title: str
    required: bool
    hint: str


ITEMS: tuple[Item, ...] = (
    Item(
        "env-file",
        ".env file created from .env.example",
        True,
        "The first run of SolidEngine.bat creates it.",
    ),
    Item(
        "anthropic-key",
        "Claude (Anthropic) API key",
        True,
        "Add it on the AI & GPU Pipeline page, or as ANTHROPIC_API_KEY in .env.",
    ),
    Item(
        "deepseek-key",
        "DeepSeek API key",
        True,
        "Add it on the AI & GPU Pipeline page, or as DEEPSEEK_API_KEY in .env.",
    ),
    Item(
        "backup-folder",
        "Backup folder chosen",
        True,
        "Choose it on the Backups page. If the app is not running, confirm with "
        "`python -m tools.machine_setup mark backup-folder`.",
    ),
    Item(
        "restic",
        "restic installed (optional)",
        False,
        "Install button on the Backups page.",
    ),
    Item(
        "rclone",
        "rclone installed (optional)",
        False,
        "Install button on the Backups page.",
    ),
    Item(
        "local-ai",
        "Local AI (Ollama) installed (optional)",
        False,
        "Install button for Local AI.",
    ),
)
ITEM_KEYS: tuple[str, ...] = tuple(item.key for item in ITEMS)


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines of a .env file. Values stay in memory only."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def is_real_value(value: str | None) -> bool:
    """True when a setting holds something other than nothing or the .env.example placeholder."""
    cleaned = (value or "").strip()
    if not cleaned:
        return False
    return not (cleaned.startswith("your_") and cleaned.endswith("_here"))


def machine_name(env: dict[str, str]) -> str:
    """The label this computer reports under: MACHINE_NAME from .env, else the Windows computer name."""
    for candidate in (
        env.get("MACHINE_NAME"),
        os.environ.get("MACHINE_NAME"),
        os.environ.get("COMPUTERNAME"),
        socket.gethostname(),
    ):
        cleaned = (candidate or "").strip()
        if cleaned:
            return cleaned
    return "unnamed-computer"


def read_marks(root: Path) -> dict[str, bool]:
    """Steps the owner confirmed by hand on this computer (kept in the git-ignored .local/ folder)."""
    path = root / LOCAL_MARKS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    marks = data.get("marks", {}) if isinstance(data, dict) else {}
    return {key: bool(value) for key, value in marks.items() if key in ITEM_KEYS}


def write_mark(root: Path, key: str, done: bool) -> Path:
    """Record (or clear) a hand confirmation for one step on this computer."""
    if key not in ITEM_KEYS:
        raise ValueError(f"Unknown setup step {key!r}. Known steps: {', '.join(ITEM_KEYS)}")
    marks = read_marks(root)
    if done:
        marks[key] = True
    else:
        marks.pop(key, None)
    path = root / LOCAL_MARKS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"marks": marks}, indent=2) + "\n", encoding="utf-8")
    return path


def backup_status_url(root: Path) -> str:
    """The running app's address: the launcher picks another port when 8000 is busy."""
    try:
        port = int(json.loads((root / PORTS_FILE).read_text(encoding="utf-8"))["api_port"])
    except (OSError, ValueError, KeyError, TypeError):
        port = DEFAULT_API_PORT
    return f"http://localhost:{port}/api/backup/status"


def fetch_backup_target_chosen(url: str, timeout: float = 5.0) -> bool | None:
    """Ask the running app whether a backup place is chosen. None when the app is not running."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - this app
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return None
    return bool((data or {}).get("configured_target"))


def _key_result(root: Path, env: dict[str, str], env_name: str, secret_name: str) -> dict[str, str]:
    if (root / SECRETS_DIR / f"{secret_name}.secret").is_file():
        return {"state": DONE, "how": "saved in the app"}
    if is_real_value(env.get(env_name)):
        return {"state": DONE, "how": "set in .env"}
    return {"state": MISSING, "how": ""}


def _tool_result(found: bool) -> dict[str, str]:
    return {"state": DONE, "how": "found"} if found else {"state": MISSING, "how": ""}


def check_machine(
    root: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    backup_probe: Callable[[], bool | None] | None = None,
) -> dict[str, Any]:
    """Check every setup step on this computer. Returns states only, never values."""
    env_path = root / ".env"
    env = read_env_file(env_path)
    marks = read_marks(root)
    items: dict[str, dict[str, str]] = {}

    items["env-file"] = (
        {"state": DONE, "how": "found"} if env_path.is_file() else {"state": MISSING, "how": ""}
    )
    items["anthropic-key"] = _key_result(root, env, "ANTHROPIC_API_KEY", "anthropic_api_key")
    items["deepseek-key"] = _key_result(root, env, "DEEPSEEK_API_KEY", "deepseek_api_key")

    if is_real_value(env.get("BACKUP_TARGET_DIR")):
        items["backup-folder"] = {"state": DONE, "how": "set in .env"}
    else:
        chosen = (
            backup_probe() if backup_probe else fetch_backup_target_chosen(backup_status_url(root))
        )
        if chosen is True:
            items["backup-folder"] = {
                "state": DONE,
                "how": "chosen on the Backups page",
            }
        elif chosen is False:
            items["backup-folder"] = {"state": MISSING, "how": "app says none chosen"}
        elif marks.get("backup-folder"):
            items["backup-folder"] = {"state": DONE, "how": "confirmed by hand"}
        else:
            items["backup-folder"] = {"state": UNKNOWN, "how": "start the app to check"}

    items["restic"] = _tool_result(which("restic") is not None)
    items["rclone"] = _tool_result(which("rclone") is not None)
    items["local-ai"] = _tool_result(which("ollama") is not None)

    for key, done in marks.items():
        if done and items.get(key, {}).get("state") != DONE and key != "backup-folder":
            items[key] = {"state": DONE, "how": "confirmed by hand"}

    return {"machine": machine_name(env), "items": items}
