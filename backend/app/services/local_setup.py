"""Ports and passwords for this copy of the app, and writing them to ``.env``.

No password is ever printed, logged or put in an error message here.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import sys
from pathlib import Path

from app.config import REPO_ROOT, settings
from app.paths import ENV_FILE, LOG_DIR

PORTS_FILE = "ports.json"
PIDS_FILE = "pids.json"
PORT_SEARCH = 100
# What the command line of a running part of the app contains.
_APP_PARTS = ("app.main:app", "arq", "app.watcher", "npm run dev", "vite", "run_app.py")


class SetupError(RuntimeError):
    """A plain-language reason the app cannot start."""


def write_private(path: Path, text: str) -> None:
    """Write a file that holds a password: only its owner can read it, from the first byte."""
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        os.chmod(path, 0o600)  # a file left by an earlier run would keep its old mode
        out.write(text)


def set_env_value(env_file: Path, key: str, value: str) -> None:
    """Set KEY=value in the .env file, keeping every other line. The file is replaced in one step."""
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    out = [line for line in lines if not line.startswith(f"{key}=")]
    out.append(f"{key}={value}")
    temp = env_file.with_name(f"{env_file.name}.tmp")
    write_private(temp, "\n".join(out) + "\n")
    os.replace(temp, env_file)


def set_in_environment(key: str) -> bool:
    """True when the setting comes from the environment, which wins over ``.env``."""
    return any(name.upper() == key for name in os.environ)


def save_setting(key: str, value: str) -> None:
    """Remember a connection address in ``.env`` and use it from now on."""
    if set_in_environment(key):
        raise SetupError(
            f"{key} is set as an environment variable, so the app cannot change it. "
            "Free the port it names, or change the variable."
        )
    set_env_value(ENV_FILE, key, value)
    setattr(settings, key.lower(), value)


def mirror_env_value(key: str, value: str) -> None:
    """Keep an extra line of .env.example in step, only where the file already has it."""
    if ENV_FILE.exists() and any(
        line.startswith(f"{key}=") for line in ENV_FILE.read_text(encoding="utf-8").splitlines()
    ):
        set_env_value(ENV_FILE, key, value)


def new_password() -> str:
    return secrets.token_hex(24)  # letters and digits only: safe in a URL and a config file


def port_is_free(port: int) -> bool:
    """True when nothing listens on this port, on any address of this computer."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return False
        except OSError:
            pass
    for host in ("0.0.0.0", "127.0.0.1"):  # noqa: S104 - only asks whether the port is free
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sys.platform != "win32":  # on Windows this option would let us steal the port
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                return False
    return True


def choose_port(preferred: int, taken: set[int] | None = None) -> int:
    """The preferred port, or the next free one after it."""
    for port in range(preferred, min(preferred + PORT_SEARCH, 65536)):
        if port not in (taken or set()) and port_is_free(port):
            return port
    raise SetupError(f"No free port found from {preferred} to {preferred + PORT_SEARCH - 1}.")


def parts_left_running(pid_file: Path, root: Path | None = None) -> list[str]:
    """Parts of a copy of the app (this one unless ``root`` says) that a start left running."""
    import psutil

    try:
        entries = json.loads(pid_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if isinstance(entries, dict):  # PowerShell writes a single entry without a list
        entries = [entries]
    root = (root or REPO_ROOT).resolve()
    running = []
    for entry in entries:
        try:
            process = psutil.Process(int(entry["pid"]))
            command = " ".join(process.cmdline())
            # A process number can be reused by something else, so check what it is.
            if Path(process.cwd()).resolve().is_relative_to(root) and any(
                part in command for part in _APP_PARTS
            ):
                running.append(str(entry["name"]))
        except (psutil.Error, OSError, ValueError, KeyError, TypeError):
            continue
    return running


def refuse_if_running() -> None:
    """A part left over from an earlier start would run twice beside the new one."""
    left = parts_left_running(LOG_DIR / PIDS_FILE)
    if left:
        raise SetupError(
            f"Solid Engine from this folder is still running ({', '.join(left)}). "
            "Run StopSolidEngine.bat (stop.ps1 on Windows), then start again."
        )


def pick_app_ports(db_port: int, redis_port: int) -> dict[str, int]:
    """Choose the ports for the API and the screen, and write them to ``.solid_logs/ports.json``."""
    refuse_if_running()
    taken = {db_port, redis_port}
    api = choose_port(settings.api_port, taken)
    ui = choose_port(settings.ui_port, taken | {api})
    ports = {"api_port": api, "ui_port": ui}
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / PORTS_FILE).write_text(json.dumps(ports), encoding="utf-8")
    return ports
