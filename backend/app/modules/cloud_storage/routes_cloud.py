"""FastAPI router for the Cloud Reconciliation & Safe Offload Connector.

Endpoints:
- GET  /api/cloud/status
- POST /api/cloud/index
- POST /api/cloud/reconcile
- GET  /api/cloud/reconciliation
- POST /api/cloud/upload/{record_id}
- POST /api/cloud/offload/{record_id}
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import ColumnElement, delete, exists, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.config import settings
from app.db.models import Asset, AssetChunk, AssetStatus, AuditLog, WatchedRoot
from app.db.models_cloud import (
    CloudProvider,
    CloudReconciliationRecord,
    CloudRemoteItem,
    CloudSyncState,
)
from app.db.session import get_db
from app.modules.cloud_storage.cloud_reconciliation import (
    CLOUD_CHANGED,
    CLOUD_NOT_CHECKED,
    FILE_CHANGED,
    FileChangedError,
    LocalFileEntry,
    OffloadSafetyError,
    RemoteFileEntry,
    UploadCopyError,
    _normalize_rel,
    check_offload,
    cloud_copy_problem,
    cloud_files_named,
    compute_local_hashes,
    fetch_gdrive_api_inventory,
    is_rclone_available,
    list_rclone_remotes,
    move_offloaded,
    own_place,
    reconcile_inventory,
    upload_and_verify_via_rclone,
)
from app.services import cloud_trust, sent_log
from app.services.executor import close_unmoved, record_offload, write_down
from app.services.extractors import (
    AUDIO_VIDEO_EXTENSIONS,
    CHECK_SECONDS,
    CHECKED_CHUNKS,
    IMAGE_EXTENSIONS,
    TEXT_EXTENSIONS,
    UPLOAD_TEXT_CHARS,
    unread_parts,
    words_outside_text,
)
from app.services.ocr import OCR_READERS, SOURCE_FILE, SOURCE_UNCLEAR
from app.services.privacy import (
    any_must_stay,
    detect_sensitivity,
    in_private_folder,
    is_name_sensitive,
    linked_to_private_category,
    needs_cloud_consent,
)
from app.services.rclone import CloudConnectorError, fetch_rclone_inventory
from app.services.read_result import read_again, why_file_stays
from app.services.readers.kinds import other_than_named
from app.services.transcription import SOURCE_WHISPER
from app.workers.gpu_service import TRANSCRIPT_CUT

router = APIRouter(prefix="/api/cloud", tags=["Cloud Reconciliation & Safe Offload"])

# One upload, offload, reconcile or index write at a time: each relies on what the others change.
_transfer_lock = asyncio.Lock()

NOT_WAITING = "This file is not waiting to be uploaded; run the check again."
NOT_OURS = (
    "The copy in the cloud is not one this app uploaded from this file, so it is not replaced. "
    "Run Sync & Reconcile again."
)
NAME_TAKEN = "Another file already uses this name in the cloud."


WEB_PAGE_EXTENSIONS = {".html", ".htm"}
# Sound without pictures: a full transcript is the whole content.
SOUND_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _cloud_name(value: str) -> str:
    name = cloud_trust.clean_remote(value)
    if not name:
        raise ValueError("Name the cloud.")
    return name


class IndexRemoteRequest(BaseModel):
    provider: CloudProvider = CloudProvider.RCLONE_REMOTE
    remote_name: str = Field(..., min_length=1, description="rclone remote name or 'gdrive'")
    folder_path: str = Field(default="", description="Subfolder path or Drive folder ID")

    _one_name = field_validator("remote_name")(_cloud_name)


class ReconcileRequest(BaseModel):
    remote_name: str = Field(..., min_length=1)
    root_id: uuid.UUID | None = None
    include_local_only_roots: bool = False
    folder_path: str = Field(
        default="", description="The rclone subfolder that was indexed: the files belong under it"
    )

    _one_name = field_validator("remote_name")(_cloud_name)


class UploadRequest(BaseModel):
    allow_local_only_upload: bool = False


class CloudStatus(Answer):
    rclone_available: bool
    rclone_remotes: list[str]
    gdrive_oauth_configured: bool
    counts: dict[str, int]
    reclaimable_bytes: int
    bytes_by_state: dict[str, int]
    moved: MovedSizes | None = None


class SizedFiles(Answer):
    files: int = 0
    bytes: int = 0


class MovedSizes(Answer):
    """What an upload would send from a PC whose database came from another one."""

    already_there: SizedFiles  # in the cloud from before the move: nothing to send
    not_there: SizedFiles
    no_checksum: SizedFiles  # there, perhaps, but it cannot be compared: sent again
    old_place_listed: bool


class IndexResult(Answer):
    remote_name: str
    provider: CloudProvider
    indexed_files: int
    indexed_at: str


class ReconcileResult(Answer):
    remote_name: str
    summary: dict[str, int]
    reclaimable_bytes: int
    reconciled_at: str


class ReconciliationRecord(Answer):
    id: str
    remote_name: str
    asset_id: str | None
    state: CloudSyncState
    filename: str
    local_path: str | None
    remote_path: str | None
    local_size_bytes: int | None
    remote_size_bytes: int | None
    safe_to_offload: bool
    offloaded_quarantine_path: str | None
    reason: str | None
    reconciled_at: str
    # A photo that says where it was taken, which goes with it. None: not looked at yet.
    carries_place: bool | None = False


class UploadResult(Answer):
    verified: bool
    remote_path: str
    local_md5: str
    local_sha256: str
    remote_md5: str | None
    remote_sha256: str | None
    remote_size_bytes: int


class ReadAgainResult(Answer):
    read: bool
    reason: str | None  # why it still may not be uploaded


@router.post("/read-again/{record_id}", response_model=ReadAgainResult)
async def read_again_for_upload(record_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Read this record's file in full now, rather than when the background reading gets there."""
    rec = await db.get(CloudReconciliationRecord, record_id)
    asset = await db.get(Asset, rec.asset_id) if rec and rec.asset_id else None
    if rec is None or asset is None:
        raise HTTPException(status_code=404, detail="No tracked file for this record.")
    read = await read_again(db, asset, download=True) is not None
    await db.commit()
    return {"read": read, "reason": why_file_stays(asset, rec.local_sha256)}


class OffloadResult(Answer):
    offloaded: bool
    original_path: str
    quarantine_path: str
    reclaimed_bytes: int
    verified_md5: str
    verified_sha256: str


def _require_same_file(asset: Asset, rec: CloudReconciliationRecord) -> None:
    """The record must still describe the asset's file: every check below is made on the asset."""
    if rec.local_path and Path(asset.full_path).resolve() != Path(rec.local_path).resolve():
        raise HTTPException(
            status_code=409,
            detail="Blocked: the file has moved since the last check. Run reconcile again.",
        )


def _changed_since_read(asset: Asset) -> bool:
    """For a file with no full hash recorded: its size or time is not what was read."""
    path = Path(asset.full_path)
    if asset.sha256 or not path.is_file():
        return False
    stat = path.stat()
    modified = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
    return stat.st_size != asset.size_bytes or (
        asset.file_modified_at is not None and asset.file_modified_at != modified
    )


async def _name_used_by_another(db: AsyncSession, rec: CloudReconciliationRecord) -> bool:
    """Two watched folders can give two files the same place in the cloud."""
    other = await db.scalar(
        select(CloudReconciliationRecord.id)
        .where(
            cloud_trust.same_cloud(CloudReconciliationRecord.remote_name, rec.remote_name),
            func.lower(CloudReconciliationRecord.remote_path) == (rec.remote_path or "").lower(),
            CloudReconciliationRecord.local_path.is_not(None),
            CloudReconciliationRecord.asset_id.is_distinct_from(rec.asset_id),
        )
        .limit(1)
    )
    return other is not None


async def _cloud_problem_before_upload(
    db: AsyncSession, rec: CloudReconciliationRecord
) -> str | None:
    """Look at the cloud now: the upload must not replace anything the record does not know of."""
    if rec.state == CloudSyncState.NEEDS_UPLOAD:
        try:
            found = await asyncio.to_thread(cloud_files_named, rec.remote_name, rec.remote_path)
        except CloudConnectorError:
            return CLOUD_NOT_CHECKED
        if not found:
            return None
        return NAME_TAKEN if await _name_used_by_another(db, rec) else CLOUD_CHANGED
    if await _name_used_by_another(db, rec):
        return NAME_TAKEN
    uploaded = await cloud_trust.uploaded_from_here(db, rec.remote_name)
    if not any(
        checksum
        and (str(rec.asset_id), _normalize_rel(rec.remote_path or ""), checksum.lower()) in uploaded
        for checksum in (rec.remote_sha256, rec.remote_md5)
    ):
        return NOT_OURS
    return await asyncio.to_thread(
        cloud_copy_problem,
        rec.remote_name,
        rec.remote_path,
        rec.remote_size_bytes,
        rec.remote_md5,
        rec.remote_sha256,
    )


def _not_read_in_full(asset: Asset, pieces: int, text: str) -> str | None:
    """Why the stored text may not be all of the file, or None.

    The upload sends the whole file, so a file goes only when we can show all of it was read.
    """
    ext, source = asset.ext.lower(), asset.text_source
    if source == SOURCE_UNCLEAR:
        return "the text in it could not be read well enough"
    if ext in WEB_PAGE_EXTENSIONS:  # a word split by tags or a picture in it would be missed
        return "the app cannot read web pages in full yet"
    if ext in TEXT_EXTENSIONS:
        if asset.size_bytes > UPLOAD_TEXT_CHARS:
            return "it is longer than the part that is read"
        read = source == SOURCE_FILE
    elif ext in (".pdf", ".docx"):
        read = source == SOURCE_FILE
    elif ext in IMAGE_EXTENSIONS:
        read = source in OCR_READERS
    elif ext in SOUND_EXTENSIONS:
        read = source == SOURCE_WHISPER
    elif ext in AUDIO_VIDEO_EXTENSIONS:
        return "the pictures in a video were not read"
    else:
        return _why_not_covered(ext)
    if not read:
        return "reading it has not finished, failed, or was not recorded"
    if pieces >= CHECKED_CHUNKS:
        return "it is longer than the part that is kept"
    if asset.size_bytes and not text.strip():
        return "no text was read from it"
    if "\ufffd" in text or "\x00" in text:
        return "some of its text could not be decoded"
    if ext in TEXT_EXTENSIONS and "data:image/" in text.lower():
        return "a picture written into it was not read"
    if ext in SOUND_EXTENSIONS and TRANSCRIPT_CUT in text:
        return "only its start was transcribed"
    return None


def _carries_place(local_path: str | None, facts: dict | None) -> bool | None:
    if Path(local_path or "").suffix.lower() not in IMAGE_EXTENSIONS | {".heic", ".heif"}:
        return False
    return None if facts is None else "place" in facts


def _why_not_covered(ext: str) -> str:
    if ext in (".xlsx", ".xlsm", ".pptx", ".pptm", ".eml"):
        return "Upload cannot yet check every part of an Excel, PowerPoint or email file"
    if ext == ".zip":
        return "the files inside a ZIP are not read"
    return "the app cannot read this kind of file"


def _not_read(reason: str) -> str:
    return f"file was not read in full, so it cannot be checked for private content: {reason}"


def _blocked(reason: str) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail=f"Blocked: {reason}. Pass allow_local_only_upload=true to override explicitly.",
    )


async def _require_whole_file_read(asset: Asset, rec: CloudReconciliationRecord) -> None:
    """Look into the very file about to be sent for parts the readers skip.

    The upload compares the same hash again before it copies, so what is sent is what was seen.
    """
    try:
        _md5, sha256 = await asyncio.to_thread(compute_local_hashes, Path(rec.local_path))
    except OSError as exc:
        raise HTTPException(status_code=400, detail="Local file missing.") from exc
    if sha256 != (rec.local_sha256 or "").lower():
        raise HTTPException(status_code=409, detail=FILE_CHANGED)
    try:
        reason = await asyncio.wait_for(
            asyncio.to_thread(_look_into, rec.local_path), CHECK_SECONDS + 10
        )
    except TimeoutError:
        reason = _not_read("checking it took too long")
    if reason:
        raise _blocked(reason)


def _look_into(path: str) -> str | None:
    """Why the file itself may not be sent, or None."""
    if other_than_named(Path(path)):
        return _not_read("its content is not what its name says")
    if reason := unread_parts(path):
        return _not_read(reason)
    try:
        words = words_outside_text(path)
    except Exception:
        return _not_read("its properties could not be checked")
    if is_name_sensitive(words):
        return "its properties, links or hidden fields look private"
    return None


async def _upload_block_reason(db: AsyncSession, asset: Asset) -> str | None:
    """Why this file needs an explicit override before it goes to the cloud, or None."""
    if await in_private_folder(db, asset):
        return "file belongs to a `local_only` Personal root"
    if asset.status == AssetStatus.NEW or asset.work_level == "list":
        return "file has not been read, so it cannot be checked for private content"
    chunks = (
        await db.execute(
            select(AssetChunk.heading, AssetChunk.content).where(AssetChunk.asset_id == asset.id)
        )
    ).all()
    text = "\n".join(
        [asset.extracted_text_preview or ""]
        + [f"{heading or ''}\n{content}" for heading, content in chunks]
    )
    if asset.private_found or detect_sensitivity(asset.full_path, asset.filename, text, False):
        return "file looks private"
    if await linked_to_private_category(db, asset.id):
        return "file is linked to a private category"
    if await asyncio.to_thread(other_than_named, Path(asset.full_path)):
        return "its content is not what its name says, so it cannot be checked for private content"
    if reason := _not_read_in_full(asset, len(chunks), text):
        return _not_read(reason)
    min_chars = settings.cloud_consent_min_text_chars
    unreadable_scan = asset.ext.lower() == ".pdf" and len(text.strip()) < min_chars
    if unreadable_scan or needs_cloud_consent(asset.ext, text, min_chars):
        return "file has too little readable text to check for private content"
    return None


async def _moved_sizes(db: AsyncSession, remote_name: str | None) -> dict | None:
    """None on a PC whose database was never loaded from another one."""
    loaded = select(AuditLog.id).where(AuditLog.action_type == cloud_trust.LOADED).limit(1)
    if await db.scalar(loaded) is None:
        return None
    rec, item = CloudReconciliationRecord, CloudRemoteItem
    unsure = exists().where(
        cloud_trust.cleaned(item.remote_name) == cloud_trust.cleaned(rec.remote_name),
        item.md5_checksum.is_(None),
        item.sha256_checksum.is_(None),
        func.lower(item.filename) == func.lower(rec.filename),
        item.size_bytes == rec.local_size_bytes,
    )
    chosen = [cloud_trust.same_cloud(rec.remote_name, remote_name)] if remote_name else []

    async def sized(*where: ColumnElement[bool]) -> dict[str, int]:
        files, size = (
            await db.execute(
                select(func.count(), func.coalesce(func.sum(rec.local_size_bytes), 0)).where(
                    *chosen, *where
                )
            )
        ).one()
        return {"files": int(files), "bytes": int(size)}

    waiting = rec.state == CloudSyncState.NEEDS_UPLOAD
    # The old computer's places are named by the ids of the folders that came with the database;
    # one added since has no place of its own because its id's place is this computer's.
    old = [
        item.remote_path.ilike(f"%solid engine/{root_id.hex[:8]}/%")
        for root_id in await db.scalars(
            select(WatchedRoot.id).where(WatchedRoot.cloud_place.is_not(None))
        )
    ]
    listed = select(item.id).where(or_(false(), *old)).limit(1)
    if remote_name:
        listed = listed.where(cloud_trust.same_cloud(item.remote_name, remote_name))
    return {
        "already_there": await sized(
            rec.state == CloudSyncState.SYNCED_VERIFIED, rec.safe_to_offload.is_(False)
        ),
        "not_there": await sized(waiting, ~unsure),
        "no_checksum": await sized(waiting, unsure),
        "old_place_listed": await db.scalar(listed) is not None,
    }


@router.get("/status", response_model=CloudStatus)
async def get_cloud_status(
    remote_name: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    stmt = select(
        CloudReconciliationRecord.state,
        func.count(CloudReconciliationRecord.id),
        func.coalesce(func.sum(CloudReconciliationRecord.local_size_bytes), 0),
    ).group_by(CloudReconciliationRecord.state)
    if remote_name:
        stmt = stmt.where(
            cloud_trust.same_cloud(CloudReconciliationRecord.remote_name, remote_name)
        )

    rows = (await db.execute(stmt)).all()
    counts = {state.value: 0 for state in CloudSyncState}
    bytes_by_state = {state.value: 0 for state in CloudSyncState}
    for state, cnt, total_bytes in rows:
        counts[state.value] = int(cnt or 0)
        bytes_by_state[state.value] = int(total_bytes or 0)

    token_path = Path(settings.gdrive_oauth_token_path)
    return {
        "rclone_available": is_rclone_available(),
        "rclone_remotes": await asyncio.to_thread(list_rclone_remotes),
        "gdrive_oauth_configured": token_path.is_file(),
        "counts": counts,
        "reclaimable_bytes": bytes_by_state["SYNCED_VERIFIED"],
        "bytes_by_state": bytes_by_state,
        "moved": await _moved_sizes(db, remote_name),
    }


@router.post("/index", response_model=IndexResult)
async def index_cloud_remote(
    payload: IndexRemoteRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Index remote file metadata & checksums without downloading file contents."""
    try:
        if payload.provider == CloudProvider.RCLONE_REMOTE:
            if why := await cloud_trust.why_not_a_cloud(payload.remote_name, holds_a_copy=False):
                raise HTTPException(status_code=400, detail=why)
            items = await asyncio.to_thread(
                fetch_rclone_inventory, payload.remote_name, payload.folder_path
            )
        else:
            token_path = Path(settings.gdrive_oauth_token_path)
            items = await asyncio.to_thread(
                fetch_gdrive_api_inventory,
                token_path=token_path,
                folder_id=payload.folder_path or None,
            )
    except CloudConnectorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Replace cached inventory for this remote_name. A reconcile stores ids of these rows, so
    # none may be running; the listing above can take long and holds nothing.
    now = _utcnow()
    async with _transfer_lock:
        await db.execute(
            delete(CloudRemoteItem).where(
                cloud_trust.same_cloud(CloudRemoteItem.remote_name, payload.remote_name)
            )
        )
        for item in items:
            db.add(
                CloudRemoteItem(
                    provider=payload.provider,
                    remote_name=payload.remote_name,
                    remote_file_id=item["remote_file_id"],
                    remote_path=item["remote_path"],
                    filename=item["filename"],
                    size_bytes=item["size_bytes"],
                    md5_checksum=item["md5_checksum"],
                    sha256_checksum=item["sha256_checksum"],
                    modified_at=item["modified_at"],
                    web_view_link=item["web_view_link"],
                    raw_metadata=item["raw_metadata"],
                    last_indexed_at=now,
                )
            )
        await db.commit()
    return {
        "remote_name": payload.remote_name,
        "provider": payload.provider.value,
        "indexed_files": len(items),
        "indexed_at": now.isoformat(),
    }


@router.post("/reconcile", response_model=ReconcileResult)
async def run_reconciliation(
    payload: ReconcileRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Compare physical drive assets against cached remote checksums."""
    # A Google Drive read without rclone lists under a name rclone does not know.
    listed_here = await db.scalar(
        select(CloudRemoteItem.id)
        .where(
            CloudRemoteItem.provider != CloudProvider.RCLONE_REMOTE,
            cloud_trust.same_cloud(CloudRemoteItem.remote_name, payload.remote_name),
        )
        .limit(1)
    )
    if listed_here is None:
        if why := await cloud_trust.why_not_a_cloud(payload.remote_name, holds_a_copy=False):
            raise HTTPException(status_code=400, detail=why)
    async with _transfer_lock:
        return await _reconcile(payload, db)


async def _reconcile(payload: ReconcileRequest, db: AsyncSession) -> dict:
    root_stmt = select(WatchedRoot)
    if payload.root_id is not None:
        root_stmt = root_stmt.where(WatchedRoot.id == payload.root_id)
    elif not payload.include_local_only_roots:
        root_stmt = root_stmt.where(WatchedRoot.local_only.is_(False))

    roots = (await db.execute(root_stmt)).scalars().all()
    root_map = {r.id: r for r in roots}

    asset_stmt = select(Asset).where(
        Asset.root_id.in_(list(root_map.keys())) if root_map else False,
        Asset.status.in_(
            [AssetStatus.NEW, AssetStatus.INDEXED, AssetStatus.LINKED, AssetStatus.INBOX]
        ),
    )
    assets = (await db.execute(asset_stmt)).scalars().all() if root_map else []

    subfolder = payload.folder_path.strip("/")
    local_entries: list[LocalFileEntry] = []
    for asset in assets:
        root = root_map.get(asset.root_id)
        if not root:
            continue
        abs_p = Path(asset.full_path)
        if not abs_p.is_file():
            continue
        try:
            rel_p = str(abs_p.resolve().relative_to(Path(root.root_path).resolve()))
        except ValueError:
            rel_p = asset.filename

        md5_hex, sha256_hex = await asyncio.to_thread(compute_local_hashes, abs_p)
        stat = abs_p.stat()
        local_entries.append(
            LocalFileEntry(
                asset_id=str(asset.id),
                abs_path=str(abs_p.resolve()),
                rel_path=f"{subfolder}/{rel_p}" if subfolder else rel_p,
                own_path="/".join(
                    filter(None, [subfolder, own_place(root.id, root.cloud_place), rel_p])
                ),
                filename=asset.filename,
                size_bytes=stat.st_size,
                md5=md5_hex,
                sha256=sha256_hex,
                modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            )
        )

    remote_rows = (
        (
            await db.execute(
                select(CloudRemoteItem).where(
                    cloud_trust.same_cloud(CloudRemoteItem.remote_name, payload.remote_name)
                )
            )
        )
        .scalars()
        .all()
    )
    remote_entries = [
        RemoteFileEntry(
            remote_item_id=str(r.id),
            remote_path=r.remote_path,
            filename=r.filename,
            size_bytes=r.size_bytes,
            md5=r.md5_checksum,
            sha256=r.sha256_checksum,
            modified_at=r.modified_at,
            web_view_link=r.web_view_link,
        )
        for r in remote_rows
    ]

    trust = await cloud_trust.trust(db, payload.remote_name)
    reconciled = reconcile_inventory(local_entries, remote_entries, trust.uploaded, trust.relies_on)

    # The record of an offloaded file stays until the file is back in its folder: it says where the
    # cloud copy is, also after the local one is purged or lost.
    back = select(Asset.id).where(
        Asset.status.in_(
            [AssetStatus.NEW, AssetStatus.INDEXED, AssetStatus.LINKED, AssetStatus.INBOX]
        )
    )
    await db.execute(
        delete(CloudReconciliationRecord).where(
            cloud_trust.same_cloud(CloudReconciliationRecord.remote_name, payload.remote_name),
            or_(
                CloudReconciliationRecord.state != CloudSyncState.LOCAL_OFFLOADED,
                CloudReconciliationRecord.asset_id.in_(back),
            ),
        )
    )
    now = _utcnow()
    summary = {s.value: 0 for s in CloudSyncState}
    reclaimable_bytes = 0
    for rec in reconciled:
        summary[rec.state] += 1
        if rec.safe_to_offload and rec.local_size_bytes:
            reclaimable_bytes += rec.local_size_bytes
        db.add(
            CloudReconciliationRecord(
                remote_name=payload.remote_name,
                asset_id=uuid.UUID(rec.asset_id) if rec.asset_id else None,
                remote_item_id=uuid.UUID(rec.remote_item_id) if rec.remote_item_id else None,
                state=CloudSyncState(rec.state),
                local_path=rec.local_path,
                remote_path=rec.remote_path,
                filename=rec.filename,
                local_size_bytes=rec.local_size_bytes,
                remote_size_bytes=rec.remote_size_bytes,
                local_md5=rec.local_md5,
                remote_md5=rec.remote_md5,
                local_sha256=rec.local_sha256,
                remote_sha256=rec.remote_sha256,
                safe_to_offload=rec.safe_to_offload,
                reason=rec.reason,
                reconciled_at=now,
            )
        )

    await db.commit()
    return {
        "remote_name": payload.remote_name,
        "summary": summary,
        "reclaimable_bytes": reclaimable_bytes,
        "reconciled_at": now.isoformat(),
    }


@router.get("/reconciliation", response_model=list[ReconciliationRecord])
async def list_reconciliation_records(
    remote_name: str | None = Query(default=None),
    state: CloudSyncState | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    stmt = (
        select(CloudReconciliationRecord)
        .order_by(CloudReconciliationRecord.local_size_bytes.desc().nullslast())
        .limit(limit)
    )
    if remote_name:
        stmt = stmt.where(
            cloud_trust.same_cloud(CloudReconciliationRecord.remote_name, remote_name)
        )
    if state is not None:
        stmt = stmt.where(CloudReconciliationRecord.state == state)

    rows = (await db.execute(stmt)).scalars().all()
    photo_facts = {
        asset_id: facts
        for asset_id, facts in await db.execute(
            select(Asset.id, Asset.photo_facts).where(
                Asset.id.in_([r.asset_id for r in rows if r.asset_id])
            )
        )
    }
    return [
        {
            "id": str(r.id),
            "remote_name": r.remote_name,
            "asset_id": str(r.asset_id) if r.asset_id else None,
            "state": r.state.value,
            "filename": r.filename,
            "local_path": r.local_path,
            "remote_path": r.remote_path,
            "local_size_bytes": r.local_size_bytes,
            "remote_size_bytes": r.remote_size_bytes,
            "safe_to_offload": r.safe_to_offload,
            "offloaded_quarantine_path": r.offloaded_quarantine_path,
            "reason": r.reason,
            "reconciled_at": r.reconciled_at.isoformat(),
            "carries_place": _carries_place(r.local_path, photo_facts.get(r.asset_id)),
        }
        for r in rows
    ]


@router.post("/upload/{record_id}", response_model=UploadResult)
async def upload_and_verify_record(
    record_id: uuid.UUID,
    payload: UploadRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Upload a NEEDS_UPLOAD or NEEDS_CLOUD_UPDATE file and verify its remote hash."""
    async with _transfer_lock:
        return await _upload(record_id, payload, db)


async def _upload(record_id: uuid.UUID, payload: UploadRequest | None, db: AsyncSession) -> dict:
    rec = await db.get(CloudReconciliationRecord, record_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Reconciliation record not found.")
    if not rec.local_path or not rec.remote_path:
        raise HTTPException(status_code=400, detail="Record has no local file to upload.")
    if rec.state not in (CloudSyncState.NEEDS_UPLOAD, CloudSyncState.NEEDS_CLOUD_UPDATE):
        raise HTTPException(status_code=409, detail=NOT_WAITING)

    req = payload or UploadRequest()
    asset = await db.get(Asset, rec.asset_id) if rec.asset_id else None
    if asset:
        _require_same_file(asset, rec)
        reason = await _upload_block_reason(db, asset)
    else:
        reason = "file is no longer tracked, so it cannot be checked"
    if reason and not req.allow_local_only_upload:
        raise _blocked(reason)

    # The privacy check read the file as it was indexed, and the record was made from one version.
    if not rec.local_sha256 or (
        asset
        and (
            (asset.sha256 and asset.sha256 != rec.local_sha256)
            or await asyncio.to_thread(_changed_since_read, asset)
        )
    ):
        raise HTTPException(status_code=409, detail=FILE_CHANGED)
    if asset and not req.allow_local_only_upload:
        await _require_whole_file_read(asset, rec)
        # The upload sends a copy that has this fingerprint, so these are the bytes that go out.
        if reason := why_file_stays(asset, rec.local_sha256):
            raise _blocked(reason)
    remote = cloud_trust.clean_remote(rec.remote_name)
    if why := await cloud_trust.why_not_a_cloud(remote, holds_a_copy=True):
        raise HTTPException(status_code=409, detail=why)
    problem = await _cloud_problem_before_upload(db, rec)
    if problem:
        raise HTTPException(status_code=409, detail=problem)

    # Asked once more just before the copy: the checks above can take long.
    if asset and not req.allow_local_only_upload and await any_must_stay(db, [asset.id]):
        raise _blocked("the file must stay on this computer")
    local = Path(rec.local_path)
    record = await sent_log.start(
        service=remote,
        purpose="upload",
        files=[local.name],
        size=local.stat().st_size if local.is_file() else None,
    )
    try:
        res = await asyncio.to_thread(
            upload_and_verify_via_rclone,
            local_path=Path(rec.local_path),
            remote_name=remote,
            remote_rel_path=rec.remote_path,
            expected_sha256=rec.local_sha256,
            new_only=rec.state == CloudSyncState.NEEDS_UPLOAD,
        )
    except FileChangedError as exc:
        await sent_log.finish(record, "not_sent")
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except UploadCopyError as exc:
        await sent_log.finish(record, "not_sent")
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (CloudConnectorError, OffloadSafetyError) as exc:
        await sent_log.finish(record, "failed")
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await sent_log.finish(record, "sent")

    rec.state = CloudSyncState.SYNCED_VERIFIED
    rec.remote_md5 = res["remote_md5"]
    rec.remote_sha256 = res["remote_sha256"]
    rec.remote_size_bytes = res["remote_size_bytes"]
    rec.safe_to_offload = True
    rec.reason = "Uploaded to cloud and checksum verified."
    rec.reconciled_at = _utcnow()

    db.add(
        AuditLog(
            action_type="CLOUD_UPLOAD_VERIFIED",
            source_path=rec.local_path,
            dest_path=f"{remote}:{rec.remote_path}",
            sha256_before=rec.local_sha256,
            sha256_after=rec.remote_sha256,
            details={
                "asset_id": str(rec.asset_id) if rec.asset_id else None,
                "remote_name": remote,
                "remote_path": rec.remote_path,
                "remote_md5": rec.remote_md5,
            },
            reversible=False,
        )
    )
    await db.commit()
    return res


@router.post("/offload/{record_id}", response_model=OffloadResult)
async def safe_offload_local_copy(
    record_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Move a SYNCED_VERIFIED local file to `.solid_quarantine/cloud_offload/` after live re-hash."""
    async with _transfer_lock:
        return await _offload(record_id, db)


async def _offload(record_id: uuid.UUID, db: AsyncSession) -> dict:
    rec = await db.get(CloudReconciliationRecord, record_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Reconciliation record not found.")
    if rec.state != CloudSyncState.SYNCED_VERIFIED or not rec.safe_to_offload:
        raise HTTPException(
            status_code=409,
            detail=f"Blocked: record state is {rec.state.value}, not SYNCED_VERIFIED.",
        )
    if not rec.local_path or not rec.asset_id:
        raise HTTPException(status_code=400, detail="Record has no linked local asset.")

    asset = await db.get(Asset, rec.asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Linked Asset not found.")
    root = await db.get(WatchedRoot, asset.root_id)
    if root is None:
        raise HTTPException(status_code=404, detail="WatchedRoot not found.")
    _require_same_file(asset, rec)
    if why := await cloud_trust.why_not_a_cloud(rec.remote_name, holds_a_copy=True):
        raise HTTPException(status_code=409, detail=why)
    # The record may be older than what is known now about whose copy it is.
    trust = await cloud_trust.trust(db, rec.remote_name)
    if not trust.relies_on(
        rec.asset_id, rec.remote_path or "", (rec.remote_sha256, rec.remote_md5)
    ):
        raise HTTPException(status_code=409, detail=cloud_trust.NOT_RELIED_ON)
    problem = await asyncio.to_thread(
        cloud_copy_problem,
        rec.remote_name,
        rec.remote_path or "",
        rec.remote_size_bytes,
        rec.remote_md5,
        rec.remote_sha256,
    )
    if problem:
        raise HTTPException(status_code=409, detail=problem)

    try:
        result = await asyncio.to_thread(
            check_offload,
            local_path=Path(rec.local_path),
            root_path=Path(root.root_path),
            expected_remote_md5=rec.remote_md5,
            expected_remote_sha256=rec.remote_sha256,
            quarantine_dir_name=settings.quarantine_dir_name,
        )
    except OffloadSafetyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # Written down before the file moves, so a start after a cut can finish the record.
    entry = await write_down(
        db,
        "CLOUD_SAFE_OFFLOAD",
        asset.full_path,
        result["quarantine_path"],
        result["verified_sha256"],
        {
            "asset_id": str(asset.id),
            "record_id": str(rec.id),
            "remote_name": rec.remote_name,
            "remote_path": rec.remote_path,
            "verified_md5": result["verified_md5"],
            "previous_status": asset.status.value,
        },
    )
    try:
        await asyncio.to_thread(move_offloaded, result)
    except OffloadSafetyError as exc:
        await close_unmoved(db, entry, str(exc))
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await record_offload(db, entry)
    await db.commit()
    return result
