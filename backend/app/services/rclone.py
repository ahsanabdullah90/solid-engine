"""rclone, behind one module. Nothing else starts rclone.

It only reads and copies single files: there is no sync, move, delete or purge here. It decides
nothing about what may leave the computer: callers have already checked that before they call it.
rclone reads its own settings; secrets from them are removed from the output of a failed run.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Sequence

# `user:password@` inside an address
_ADDRESS_LOGIN = re.compile(r"(?<=://)[^/\s@]+@")
# `secret_access_key=...` and the like, as written in an on-the-fly remote
_NAMED_SECRET = re.compile(r"(?i)\b(\w*(?:pass|secret|token|key)\w*)=[^,\s:\"']+")
_SECRET_WORDS = ("PASS", "SECRET", "TOKEN", "KEY")


def available() -> bool:
    return shutil.which("rclone") is not None


def hide(text: str) -> str:
    """`text` without rclone secrets, for error messages and logs."""
    for name, value in os.environ.items():
        # short values are switches such as RCLONE_ASK_PASSWORD=false, not secrets
        secret_name = name.startswith("RCLONE_") and any(w in name for w in _SECRET_WORDS)
        if secret_name and len(value) >= 6:
            text = text.replace(value, "***")
    text = _NAMED_SECRET.sub(r"\1=***", text)
    return _ADDRESS_LOGIN.sub("***@", text)


def _run(args: Sequence[str], *, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["rclone", *args], check=False, capture_output=True, text=True, timeout=timeout
    )
    if proc.returncode != 0:  # a good run is parsed by the caller, so it is left as it is
        proc.stdout = hide(proc.stdout or "")
        proc.stderr = hide(proc.stderr or "")
    return proc


def list_remotes() -> subprocess.CompletedProcess[str]:
    return _run(["listremotes"])


def size(remote: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(["size", "--json", remote, *extra], timeout=120)


def list_files(folder: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(["lsf", folder, *extra], timeout=120)


def list_tree(target: str) -> subprocess.CompletedProcess[str]:
    """Every file under `target`, with hashes, as JSON."""
    return _run(["lsjson", "--hash", "--recursive", "--files-only", target])


def file_details(target: str) -> subprocess.CompletedProcess[str]:
    """One file, with hashes, as JSON."""
    return _run(["lsjson", "--hash", target])


def copy_file(local_path: str, dest: str) -> subprocess.CompletedProcess[str]:
    """Upload one file to `dest`.

    The caller must already have checked that this file may leave the computer
    (private files, encrypted copies only at a cloud place, the owner's consent).
    """
    return _run(["copyto", local_path, dest])


def about(remote_name: str) -> subprocess.CompletedProcess[str]:
    return _run(["about", f"{remote_name}:", "--json"], timeout=20)
