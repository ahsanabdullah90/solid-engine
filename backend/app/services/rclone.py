"""rclone, behind one module. Nothing else starts rclone.

It only reads and copies single files: there is no sync, move, delete or purge here. It decides
nothing about what may leave the computer: callers have already checked that before they call it.
rclone reads its own settings; secrets from them are removed from what a failed or timed-out
run shows.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.services import long_run, tool_output

# An upload or a whole listing may take hours, so it has no time limit: it is ended only when rclone
# has read and written next to nothing for this long.
STALL_SECONDS = 15 * 60

# `secret_access_key=...` and the like, as written in an on-the-fly remote
_NAMED_SECRET = re.compile(r"(?i)\b(\w*(?:pass|secret|token|key)\w*)=[^,\s:\"']+")
_SECRET_WORDS = ("PASS", "SECRET", "TOKEN", "KEY")


class CloudConnectorError(Exception):
    """Base error for cloud connector operations."""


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
    return tool_output.hide_logins(text)


def _run(args: Sequence[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    return tool_output.run(
        ["rclone", *args], hide=hide, timeout=timeout, encoding="utf-8", errors="replace"
    )


def _run_long(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """For work whose size is not known: see `STALL_SECONDS`. rclone writes UTF-8."""
    try:
        proc = long_run.run(
            ["rclone", *args],
            stall=STALL_SECONDS,
            limit=float("inf"),
            poll=0.1,
            encoding="utf-8",
            watch_bytes=True,
        )
    except long_run.Ended:
        why = (
            "the app was closing"
            if long_run.closing()
            else f"it made no progress for {round(STALL_SECONDS / 60)} minutes"
        )
        raise CloudConnectorError(f"rclone was stopped because {why}. Try again.") from None
    if proc.returncode != 0:
        proc.stdout, proc.stderr = hide(proc.stdout), hide(proc.stderr)
    return proc


def list_remotes() -> subprocess.CompletedProcess[str]:
    return _run(["listremotes"], timeout=20)


def list_remote_kinds() -> subprocess.CompletedProcess[str]:
    """Each name with its kind ("drive", "local", ...). No settings or secrets."""
    return _run(["listremotes", "--long"], timeout=20)


def size(remote: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(["size", "--json", remote, *extra], timeout=120)


def list_files(folder: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(["lsf", folder, *extra], timeout=120)


def list_tree(target: str) -> subprocess.CompletedProcess[str]:
    """Every file under `target`, with hashes, as JSON."""
    return _run_long(["lsjson", "--hash", "--recursive", "--files-only", target])


def list_folder(folder: str) -> subprocess.CompletedProcess[str]:
    """The files directly in `folder`, with hashes, as JSON. Exit code 3: there is no such folder."""
    return _run(["lsjson", "--hash", "--files-only", folder], timeout=120)


def file_details(target: str) -> subprocess.CompletedProcess[str]:
    """One file, with hashes, as JSON."""
    return _run_long(["lsjson", "--hash", target])


def copy_file(
    local_path: str, dest: str, *, new_only: bool = False
) -> subprocess.CompletedProcess[str]:
    """Upload one file to `dest`.

    The caller must already have checked that this file may leave the computer
    (private files, encrypted copies only at a cloud place, the owner's consent).

    `new_only`: nothing that is already at `dest` is replaced. rclone then skips the upload
    and says it went well, so the caller has to look at what is there afterwards.
    """
    keep = ["--ignore-existing", "--immutable"] if new_only else []
    return _run_long(["copyto", *keep, local_path, dest])


def about(remote_name: str) -> subprocess.CompletedProcess[str]:
    return _run(["about", f"{remote_name}:", "--json"], timeout=20)


def parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        cleaned = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_rclone_lsjson(raw_json: str, base_prefix: str = "") -> list[dict[str, Any]]:
    """Parse `rclone lsjson --hash --recursive` output into normalized remote records."""
    entries = json.loads(raw_json or "[]")
    prefix = base_prefix.strip("/")
    results: list[dict[str, Any]] = []
    for item in entries:
        if item.get("IsDir"):
            continue
        rel = str(item.get("Path") or item.get("Name") or "").lstrip("/")
        full_remote_path = f"{prefix}/{rel}" if prefix else rel
        hashes = item.get("Hashes") or {}
        md5_val = hashes.get("md5") or hashes.get("MD5")
        sha256_val = hashes.get("sha256") or hashes.get("SHA-256")
        results.append(
            {
                "remote_file_id": item.get("ID"),
                "remote_path": full_remote_path,
                "filename": item.get("Name") or Path(rel).name,
                "size_bytes": int(item.get("Size") or 0),
                "md5_checksum": md5_val.lower() if isinstance(md5_val, str) else None,
                "sha256_checksum": sha256_val.lower() if isinstance(sha256_val, str) else None,
                "modified_at": parse_iso_dt(item.get("ModTime")),
                "web_view_link": None,
                "raw_metadata": item,
            }
        )
    return results


def fetch_rclone_inventory(remote_name: str, folder_path: str = "") -> list[dict[str, Any]]:
    """Run `rclone lsjson --hash --recursive` against a configured remote."""
    if not available():
        raise CloudConnectorError("`rclone` is not installed on PATH.")
    clean_remote = remote_name.rstrip(":")
    target = f"{clean_remote}:{folder_path.strip('/')}"
    proc = list_tree(target)
    if proc.returncode != 0:
        raise CloudConnectorError(f"rclone lsjson failed for {hide(target)}: {proc.stderr.strip()}")
    return parse_rclone_lsjson(proc.stdout, base_prefix=folder_path)
