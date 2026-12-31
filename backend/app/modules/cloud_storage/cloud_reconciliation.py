"""Cloud Reconciliation & Safe Offload service (Google Drive API + rclone).

Core capabilities:
1. Single-pass local streaming MD5 + SHA-256 hashing.
2. Remote inventory indexing via `rclone lsjson --hash --recursive` (works with
   Google Drive, OneDrive, Dropbox, S3, B2) or Google Drive API v3.
3. Deterministic 4+ state reconciliation:
   - SYNCED_VERIFIED: exact checksum match locally & in cloud (safe to offload)
   - NEEDS_UPLOAD: exists locally, absent in cloud
   - NEEDS_CLOUD_UPDATE: same relative path exists in both, local copy is newer/modified
   - CONFLICT: same relative path exists in both, remote copy is newer
   - REMOTE_ONLY: exists in cloud only (zero local disk usage)
4. Pre-Offload Safety Gate:
   - Re-hashes the local file immediately before moving (prevents TOCTOU races).
   - Refuses offload unless checksum matches cloud 100%.
   - Moves local file into `<root>/.solid_quarantine/cloud_offload/` (never hard-deletes).
5. Verified Cloud Upload:
   - Uploads `NEEDS_UPLOAD` / `NEEDS_CLOUD_UPDATE` files via `rclone copyto` and
     immediately verifies remote checksum before marking `SYNCED_VERIFIED`.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.paths import THUMBNAILS_DIR
from app.services import rclone
from app.services.cloud_trust import NOT_RELIED_ON, clean_remote, normal
from app.services.executor import SafeExecutionError, _verified_move, prefixed_name
from app.services.rclone import CloudConnectorError, parse_iso_dt, parse_rclone_lsjson

CHUNK_SIZE = 1024 * 1024  # 1 MiB
logger = logging.getLogger(__name__)


CLOUD_CHANGED = "The cloud copy has changed; run the check again."
CLOUD_NOT_CHECKED = "The cloud copy could not be checked, so nothing was done."
FILE_CHANGED = "The file has changed since the last check; run the check again."


class FileChangedError(CloudConnectorError):
    """The local file is not the one the record was made from."""


class OffloadSafetyError(CloudConnectorError):
    """Raised when the pre-offload checksum or boundary check fails."""


@dataclass
class LocalFileEntry:
    asset_id: str | None
    abs_path: str
    rel_path: str
    filename: str
    size_bytes: int
    md5: str | None
    sha256: str | None
    modified_at: datetime | None
    own_path: str | None = None  # where it is uploaded to; None: at rel_path


@dataclass
class RemoteFileEntry:
    remote_item_id: str | None
    remote_path: str
    filename: str
    size_bytes: int
    md5: str | None
    sha256: str | None
    modified_at: datetime | None
    web_view_link: str | None = None


@dataclass
class ReconciledItem:
    state: str
    filename: str
    asset_id: str | None
    remote_item_id: str | None
    local_path: str | None
    remote_path: str | None
    local_size_bytes: int | None
    remote_size_bytes: int | None
    local_md5: str | None
    remote_md5: str | None
    local_sha256: str | None
    remote_sha256: str | None
    safe_to_offload: bool
    reason: str


def compute_local_hashes(path: Path, chunk_size: int = CHUNK_SIZE) -> tuple[str, str]:
    """Compute (md5_hex, sha256_hex) in a single streaming read."""
    md5 = hashlib.md5(usedforsecurity=False)  # what the cloud drive reports
    sha256 = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            md5.update(buf)
            sha256.update(buf)
    return md5.hexdigest(), sha256.hexdigest()


def is_rclone_available() -> bool:
    return rclone.available()


def list_rclone_remotes() -> list[str]:
    if not is_rclone_available():
        return []
    try:
        proc = rclone.list_remotes()
    except subprocess.TimeoutExpired:
        return []
    if proc.returncode != 0:
        return []
    return [line.strip().rstrip(":") for line in proc.stdout.splitlines() if line.strip()]


def fetch_gdrive_api_inventory(
    token_path: Path,
    folder_id: str | None = None,
) -> list[dict[str, Any]]:
    """Read-only Google Drive API v3 inventory using saved OAuth credentials."""
    try:
        from google.oauth2.credentials import Credentials  # type: ignore
        from googleapiclient.discovery import build  # type: ignore
    except ImportError as exc:
        raise CloudConnectorError(
            "Google Drive API dependencies missing. Install `google-api-python-client` "
            "and `google-auth-oauthlib`, or use the `RCLONE_REMOTE` provider."
        ) from exc

    if not token_path.is_file():
        raise CloudConnectorError(f"Google OAuth token file not found: {token_path}")

    creds = Credentials.from_authorized_user_file(str(token_path))
    service = build("drive", "v3", credentials=creds, cache_discovery=False)

    query = "trashed = false and mimeType != 'application/vnd.google-apps.folder'"
    if folder_id:
        query += f" and '{folder_id}' in parents"

    results: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        resp = (
            service.files()
            .list(
                q=query,
                spaces="drive",
                fields=(
                    "nextPageToken, files(id, name, size, md5Checksum, "
                    "sha256Checksum, modifiedTime, webViewLink, mimeType)"
                ),
                pageSize=500,
                pageToken=page_token,
            )
            .execute()
        )
        for f in resp.get("files", []):
            results.append(
                {
                    "remote_file_id": f.get("id"),
                    "remote_path": f.get("name", ""),
                    "filename": f.get("name", ""),
                    "size_bytes": int(f.get("size") or 0),
                    "md5_checksum": (f.get("md5Checksum") or "").lower() or None,
                    "sha256_checksum": (f.get("sha256Checksum") or "").lower() or None,
                    "modified_at": parse_iso_dt(f.get("modifiedTime")),
                    "web_view_link": f.get("webViewLink"),
                    "raw_metadata": f,
                }
            )
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return results


def _normalize_rel(p: str) -> str:
    return normal(p)


def _hashes_match(local: LocalFileEntry, remote: RemoteFileEntry) -> bool:
    if local.sha256 and remote.sha256:
        return hmac.compare_digest(local.sha256.lower(), remote.sha256.lower())
    if local.md5 and remote.md5:
        return hmac.compare_digest(local.md5.lower(), remote.md5.lower())
    return False


def own_place(folder_id: uuid.UUID, moved: str | None = None) -> str:
    """Where a watched folder's new files go in the cloud, so that no two folders claim one path.

    The id only: a folder's name would be something new leaving this computer.
    """
    return f"Solid Engine/{moved or folder_id.hex[:8]}"


def reconcile_inventory(
    local_files: list[LocalFileEntry],
    remote_files: list[RemoteFileEntry],
    uploaded: frozenset[tuple[str, str, str]] = frozenset(),
    relies_on: Callable[[str | None, str, tuple[str | None, ...]], bool] | None = None,
) -> list[ReconciledItem]:
    """Compare local physical files against indexed cloud files into 5 clear states.

    `uploaded` holds (file id, cloud path, checksum) of the uploads made from here. Only a cloud
    copy that is one of those may be updated; any other is left as it is.
    """
    remote_by_sha256: dict[str, list[RemoteFileEntry]] = {}
    remote_by_md5: dict[str, list[RemoteFileEntry]] = {}
    remote_by_path: dict[str, RemoteFileEntry] = {}
    matched_remote_keys: set[int] = set()
    remote_index_map: dict[int, int] = {}

    for idx, r in enumerate(remote_files):
        remote_index_map[id(r)] = idx
        if r.sha256:
            remote_by_sha256.setdefault(r.sha256.lower(), []).append(r)
        if r.md5:
            remote_by_md5.setdefault(r.md5.lower(), []).append(r)
        remote_by_path[_normalize_rel(r.remote_path)] = r

    output: list[ReconciledItem] = []

    def relied(loc: LocalFileEntry, found: RemoteFileEntry) -> bool:
        return relies_on is None or relies_on(
            loc.asset_id, found.remote_path, (found.sha256, found.md5)
        )

    def equal_copy(loc: LocalFileEntry) -> RemoteFileEntry | None:
        """A cloud copy with the file's content; one that may be relied on where there is one."""
        found = remote_by_sha256.get((loc.sha256 or "").lower()) or remote_by_md5.get(
            (loc.md5 or "").lower()
        )
        return next((r for r in found if relied(loc, r)), found[0]) if found else None

    # A path that holds the checked copy of one file is not another file's to update.
    held = {id(found) for found in map(equal_copy, local_files) if found}

    def put_there(loc: LocalFileEntry, found: RemoteFileEntry) -> bool:
        path = _normalize_rel(found.remote_path)
        return any(
            checksum and (loc.asset_id or "", path, checksum.lower()) in uploaded
            for checksum in (found.sha256, found.md5)
        )

    for loc in local_files:
        norm_rel = _normalize_rel(loc.rel_path)

        # 1. Exact content-hash match (even if renamed/moved in cloud)
        matched_remote = equal_copy(loc)
        if matched_remote is not None:
            safe = relied(loc, matched_remote)
            matched_remote_keys.add(remote_index_map[id(matched_remote)])
            output.append(
                ReconciledItem(
                    state="SYNCED_VERIFIED",
                    filename=loc.filename,
                    asset_id=loc.asset_id,
                    remote_item_id=matched_remote.remote_item_id,
                    local_path=loc.abs_path,
                    remote_path=matched_remote.remote_path,
                    local_size_bytes=loc.size_bytes,
                    remote_size_bytes=matched_remote.size_bytes,
                    local_md5=loc.md5,
                    remote_md5=matched_remote.md5,
                    local_sha256=loc.sha256,
                    remote_sha256=matched_remote.sha256,
                    safe_to_offload=safe,
                    reason="Exact checksum match verified on cloud remote."
                    if safe
                    else NOT_RELIED_ON,
                )
            )
            continue

        # 2. Same relative path exists in cloud, but checksum differs
        place = loc.own_path or loc.rel_path
        in_place = remote_by_path.get(_normalize_rel(place))
        path_match = next(
            (
                found
                for found in (in_place, remote_by_path.get(norm_rel))
                if found is not None and id(found) not in held and put_there(loc, found)
            ),
            None,
        )
        if path_match is not None:
            matched_remote_keys.add(remote_index_map[id(path_match)])
            loc_ts = loc.modified_at.timestamp() if loc.modified_at else 0.0
            rem_ts = path_match.modified_at.timestamp() if path_match.modified_at else 0.0
            if loc_ts >= rem_ts:
                state = "NEEDS_CLOUD_UPDATE"
                reason = "Local file is newer or modified compared to cloud copy."
            else:
                state = "CONFLICT"
                reason = "Cloud copy is newer than local file with a different checksum."
            output.append(
                ReconciledItem(
                    state=state,
                    filename=loc.filename,
                    asset_id=loc.asset_id,
                    remote_item_id=path_match.remote_item_id,
                    local_path=loc.abs_path,
                    remote_path=path_match.remote_path,
                    local_size_bytes=loc.size_bytes,
                    remote_size_bytes=path_match.size_bytes,
                    local_md5=loc.md5,
                    remote_md5=path_match.md5,
                    local_sha256=loc.sha256,
                    remote_sha256=path_match.sha256,
                    safe_to_offload=False,
                    reason=reason,
                )
            )
            continue

        # A file at its place that this computer did not put there is never replaced.
        if in_place is not None and id(in_place) not in held:
            matched_remote_keys.add(remote_index_map[id(in_place)])
            output.append(
                ReconciledItem(
                    state="CONFLICT",
                    filename=loc.filename,
                    asset_id=loc.asset_id,
                    remote_item_id=in_place.remote_item_id,
                    local_path=loc.abs_path,
                    remote_path=in_place.remote_path,
                    local_size_bytes=loc.size_bytes,
                    remote_size_bytes=in_place.size_bytes,
                    local_md5=loc.md5,
                    remote_md5=in_place.md5,
                    local_sha256=loc.sha256,
                    remote_sha256=in_place.sha256,
                    safe_to_offload=False,
                    reason="The cloud already holds a different file at this place. "
                    "Nothing is replaced.",
                )
            )
            continue

        # 3. Exists only on physical drive -> must upload before removing locally
        output.append(
            ReconciledItem(
                state="NEEDS_UPLOAD",
                filename=loc.filename,
                asset_id=loc.asset_id,
                remote_item_id=None,
                local_path=loc.abs_path,
                remote_path=(loc.own_path or loc.rel_path).replace("\\", "/"),
                local_size_bytes=loc.size_bytes,
                remote_size_bytes=None,
                local_md5=loc.md5,
                remote_md5=None,
                local_sha256=loc.sha256,
                remote_sha256=None,
                safe_to_offload=False,
                reason="File exists on physical drive only; not found in cloud.",
            )
        )

    # 4. Remaining unmatched remote files -> REMOTE_ONLY
    for idx, r in enumerate(remote_files):
        if idx in matched_remote_keys:
            continue
        output.append(
            ReconciledItem(
                state="REMOTE_ONLY",
                filename=r.filename,
                asset_id=None,
                remote_item_id=r.remote_item_id,
                local_path=None,
                remote_path=r.remote_path,
                local_size_bytes=None,
                remote_size_bytes=r.size_bytes,
                local_md5=None,
                remote_md5=r.md5,
                local_sha256=None,
                remote_sha256=r.sha256,
                safe_to_offload=False,
                reason="Exists on cloud remote only (zero local disk usage).",
            )
        )

    return output


def cloud_files_named(remote_name: str, remote_rel_path: str) -> list[dict[str, Any]]:
    """The cloud files at this path now, also those whose name differs only in capitals.

    Raises CloudConnectorError when the cloud cannot be looked at, so "not there" is never guessed.
    """
    if not is_rclone_available():
        raise CloudConnectorError("`rclone` is not installed on PATH.")
    folder, _, name = remote_rel_path.replace("\\", "/").strip("/").rpartition("/")
    target = f"{clean_remote(remote_name)}:{folder}"
    try:
        proc = rclone.list_folder(target)
    except (subprocess.TimeoutExpired, OSError):
        raise CloudConnectorError(f"rclone did not answer for {rclone.hide(target)}.") from None
    if proc.returncode == 3:  # rclone: directory not found
        return []
    if proc.returncode != 0:
        raise CloudConnectorError(
            f"rclone lsjson failed for {rclone.hide(target)}: {proc.stderr.strip()}"
        )
    return [
        entry
        for entry in parse_rclone_lsjson(proc.stdout)
        if entry["filename"].casefold() == name.casefold()
    ]


def cloud_copy_problem(
    remote_name: str,
    remote_rel_path: str,
    size_bytes: int | None,
    md5: str | None,
    sha256: str | None,
) -> str | None:
    """None when the cloud file is still the recorded one; otherwise why it cannot be relied on."""
    try:
        entries = cloud_files_named(remote_name, remote_rel_path)
    except Exception:
        logger.warning("Could not look at the cloud copy.", exc_info=True)
        return CLOUD_NOT_CHECKED
    name = remote_rel_path.replace("\\", "/").rsplit("/", 1)[-1]
    if len(entries) != 1 or entries[0]["filename"] != name:
        return CLOUD_CHANGED
    remote = entries[0]
    if size_bytes is not None and remote["size_bytes"] != size_bytes:
        return CLOUD_CHANGED
    compared = False
    for recorded, actual in (
        (sha256, remote["sha256_checksum"]),
        (md5, remote["md5_checksum"]),
    ):
        if recorded and actual:
            if recorded.lower() != actual:
                return CLOUD_CHANGED
            compared = True
    return None if compared else CLOUD_NOT_CHECKED


UPLOAD_DIR = THUMBNAILS_DIR.parent / "uploading"


class UploadCopyError(Exception):
    """The copy an upload is made from could not be made: nothing was sent."""


# Left free on the disk beside the copy.
SPARE_BYTES = 100 * 1024 * 1024
NO_ROOM = (
    "There is not enough free disk space to copy the file for the upload, so nothing was sent."
)
NOT_COPIED = (
    "The file could not be copied for the upload, so nothing was sent. Is it open elsewhere?"
)


def clear_upload_copies() -> None:
    """Remove the app's own upload copies, also what a crash left behind."""
    shutil.rmtree(UPLOAD_DIR, ignore_errors=True)


@contextmanager
def _private_copy(path: Path) -> Iterator[Path]:
    """The file copied into a folder of the app's own, removed afterwards. One upload at a time."""
    clear_upload_copies()
    try:
        try:
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            stat = path.stat()
            if shutil.disk_usage(UPLOAD_DIR).free < stat.st_size + SPARE_BYTES:
                raise UploadCopyError(NO_ROOM)
            copy = UPLOAD_DIR / path.name
            # The bytes and the time only: a read-only mark would keep the copy from removal.
            shutil.copyfile(path, copy)
            os.utime(copy, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        except OSError as exc:
            raise UploadCopyError(NOT_COPIED) from exc
        yield copy
    finally:
        clear_upload_copies()


def upload_and_verify_via_rclone(
    local_path: Path,
    remote_name: str,
    remote_rel_path: str,
    expected_sha256: str | None = None,
    *,
    new_only: bool = False,
) -> dict[str, Any]:
    """Upload a local file to an rclone remote and verify remote checksum immediately."""
    if not is_rclone_available():
        raise CloudConnectorError("`rclone` is not installed on PATH.")
    if not local_path.is_file():
        raise CloudConnectorError(f"Local file missing: {local_path}")

    clean_rel = remote_rel_path.replace("\\", "/").lstrip("/")
    dest = f"{clean_remote(remote_name)}:{clean_rel}"

    # What goes out is a private copy, hashed after it was made: the file itself can change
    # between a check of it and the moment the copy program reads it.
    with _private_copy(local_path) as copy:
        local_md5, local_sha256 = compute_local_hashes(copy)
        if expected_sha256 and local_sha256 != expected_sha256.lower():
            raise FileChangedError(FILE_CHANGED)
        up = rclone.copy_file(str(copy), dest, new_only=new_only)
    if up.returncode != 0:
        raise CloudConnectorError(
            f"rclone upload failed for {rclone.hide(dest)}: {up.stderr.strip()}"
        )

    # Verify remote hash immediately after upload
    chk = rclone.file_details(dest)
    if chk.returncode != 0:
        raise CloudConnectorError(
            f"Post-upload verification failed for {rclone.hide(dest)}: {chk.stderr.strip()}"
        )

    parsed = parse_rclone_lsjson(chk.stdout)
    if not parsed:
        raise CloudConnectorError(
            f"Uploaded file not visible on remote after copyto: {rclone.hide(dest)}"
        )

    remote_item = parsed[0]
    remote_md5 = remote_item.get("md5_checksum")
    remote_sha256 = remote_item.get("sha256_checksum")

    verified = False
    if remote_sha256 and hmac.compare_digest(local_sha256, remote_sha256):
        verified = True
    elif remote_md5 and hmac.compare_digest(local_md5, remote_md5):
        verified = True

    if not verified and new_only:
        raise OffloadSafetyError(
            f"The file at {rclone.hide(dest)} is not the one that was to be sent. "
            "A file that appeared there meanwhile is not replaced. Reconcile again."
        )
    if not verified:
        raise OffloadSafetyError(
            f"Post-upload checksum mismatch for {rclone.hide(dest)} "
            f"(local md5={local_md5}, remote md5={remote_md5})."
        )

    return {
        "verified": True,
        "remote_path": clean_rel,
        "local_md5": local_md5,
        "local_sha256": local_sha256,
        "remote_md5": remote_md5,
        "remote_sha256": remote_sha256,
        "remote_size_bytes": remote_item.get("size_bytes", local_path.stat().st_size),
    }


def move_offloaded(plan: dict[str, Any]) -> None:
    """Move a checked file into quarantine; put it back if it changed on the way."""
    source, dest = Path(plan["original_path"]), Path(plan["quarantine_path"])
    try:
        moved_sha256, _ = _verified_move(source, dest)
        if moved_sha256 != plan["verified_sha256"]:
            _verified_move(dest, source)
            raise OffloadSafetyError(
                "The file changed while it was being moved, so it was put back. "
                "Run reconcile again."
            )
    except SafeExecutionError as exc:
        raise OffloadSafetyError(str(exc)) from exc


def execute_safe_offload(
    local_path: Path,
    root_path: Path,
    expected_remote_md5: str | None,
    expected_remote_sha256: str | None,
    quarantine_dir_name: str = ".solid_quarantine",
) -> dict[str, Any]:
    """Pre-Offload Safety Gate: re-hash locally, verify 100% cloud match, then quarantine.

    Never hard-deletes files; moves the verified local file into
    `<root>/.solid_quarantine/cloud_offload/` so rollback remains possible.
    """
    plan = check_offload(
        local_path, root_path, expected_remote_md5, expected_remote_sha256, quarantine_dir_name
    )
    move_offloaded(plan)
    return plan


def check_offload(
    local_path: Path,
    root_path: Path,
    expected_remote_md5: str | None,
    expected_remote_sha256: str | None,
    quarantine_dir_name: str = ".solid_quarantine",
) -> dict[str, Any]:
    """Re-hash, compare with the cloud copy and name the place in quarantine. Moves nothing."""
    resolved_local = local_path.resolve()
    resolved_root = root_path.resolve()

    try:
        resolved_local.relative_to(resolved_root)
    except ValueError as exc:
        raise OffloadSafetyError(
            "Refusing to offload file outside its registered WatchedRoot."
        ) from exc

    if not resolved_local.is_file():
        raise OffloadSafetyError(f"Local file does not exist: {resolved_local}")

    if not expected_remote_md5 and not expected_remote_sha256:
        raise OffloadSafetyError(
            "Cannot verify cloud copy: remote item has neither MD5 nor SHA-256 checksum."
        )

    live_md5, live_sha256 = compute_local_hashes(resolved_local)

    matched = False
    if expected_remote_sha256 and hmac.compare_digest(
        live_sha256.lower(), expected_remote_sha256.lower()
    ):
        matched = True
    elif expected_remote_md5 and hmac.compare_digest(live_md5.lower(), expected_remote_md5.lower()):
        matched = True

    if not matched:
        raise OffloadSafetyError(
            "Pre-offload safety gate BLOCKED removal: local file checksum does not match "
            "the cloud copy (file may have been edited since last reconciliation)."
        )

    size_bytes = resolved_local.stat().st_size
    offload_dir = resolved_root / quarantine_dir_name / "cloud_offload"
    dest = offload_dir / prefixed_name(f"{uuid.uuid4()}_", resolved_local.name)
    return {
        "offloaded": True,
        "original_path": str(resolved_local),
        "quarantine_path": str(dest),
        "reclaimed_bytes": size_bytes,
        "verified_md5": live_md5,
        "verified_sha256": live_sha256,
    }
