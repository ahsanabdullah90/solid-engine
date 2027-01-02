"""A small signed file in each watched folder, so the app knows the folder when its drive letter changes.

The file `.solid_root` holds the folder's id and a random token, signed with a key kept in the secret store.
It is written when a folder is first scanned. A folder scanned before whose marker is missing or wrong is
not scanned, so its files are never marked missing by mistake.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path

from app.services.secret_store import has_secret, read_secret, store_secret

MARKER_NAME = ".solid_root"
KEY_NAME = "root_marker_key"


def _key() -> bytes:
    if not has_secret(KEY_NAME):
        store_secret(KEY_NAME, secrets.token_hex(32))
    value = read_secret(KEY_NAME)
    if not value:
        raise RuntimeError("The folder-marker key could not be read.")
    return value.encode("utf-8")


def _sign(payload: dict[str, str]) -> str:
    body = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hmac.new(_key(), body, hashlib.sha256).hexdigest()


def write_marker(folder: Path, root_id: str) -> None:
    from app.services.storage_volumes import drive_volume_serial

    payload = {
        "root_id": root_id,
        "token": secrets.token_hex(16),
        "created": datetime.now(UTC).isoformat(),
        "volume_serial": drive_volume_serial(folder) or "",
    }
    (folder / MARKER_NAME).write_text(
        json.dumps({"payload": payload, "signature": _sign(payload)}), encoding="utf-8"
    )


def drive_variants(old_path: str, letters: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZ") -> list[Path]:
    """The same folder path on every other drive letter (Windows paths only)."""
    if len(old_path) < 3 or old_path[1:3] != ":\\":
        return []
    current = old_path[0].upper()
    tail = old_path[3:]
    return [Path(f"{letter}:\\") / tail for letter in letters if letter != current]


def read_marker_payload(folder: Path) -> dict[str, str] | None:
    """The signed payload of a folder's marker, or None if it cannot be read."""
    try:
        return json.loads((folder / MARKER_NAME).read_text(encoding="utf-8"))["payload"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def find_relocated_folder(root_id: str, old_path: str, letters: str | None = None) -> list[str]:
    """Other places where this folder's own marker (same id) is found: a drive letter has changed.

    The drive's volume serial must match the one recorded in the marker, so an old copy of the
    folder on another drive is not mistaken for the real one.
    """
    from app.services.storage_volumes import drive_volume_serial

    found: list[str] = []
    candidates = (
        drive_variants(old_path)
        if letters is None
        else [Path(f"{letter}:\\") / old_path[3:] for letter in letters]
    )
    for candidate in candidates:
        try:
            if not candidate.is_dir() or check_marker(candidate, root_id) != "ok":
                continue
            recorded = (read_marker_payload(candidate) or {}).get("volume_serial")
            current = drive_volume_serial(candidate)
            if recorded and current and recorded != current:
                continue  # same path, different drive: not our folder
            found.append(str(candidate))
        except OSError:
            continue
    return found


def check_marker(folder: Path, root_id: str) -> str:
    """'ok', 'missing', or 'not_ours' (unreadable, wrong signature, or another folder's marker)."""
    marker = folder / MARKER_NAME
    if not marker.is_file():
        return "missing"
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        payload = data["payload"]
        signature = data["signature"]
    except (OSError, ValueError, KeyError, TypeError):
        return "not_ours"
    if not hmac.compare_digest(_sign(payload), str(signature)):
        return "not_ours"
    return "ok" if payload.get("root_id") == root_id else "not_ours"


def folder_is_here(folder: Path, root_id: str, *, scanned_before: bool) -> bool:
    """Whether what is at a watched folder's path is that folder: it carries its own mark. A
    folder never scanned has none yet. A drive that is out, or another drive under the same
    letter, is not it."""
    if not folder.is_dir():
        return False
    state = check_marker(folder, root_id)
    return state == "ok" or (state == "missing" and not scanned_before)
