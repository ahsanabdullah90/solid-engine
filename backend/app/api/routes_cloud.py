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

import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetChunk, AssetStatus, AuditLog, WatchedRoot
from app.db.models_cloud import (
    CloudProvider,
    CloudReconciliationRecord,
    CloudRemoteItem,
    CloudSyncState,
)
from app.db.session import get_db
from app.graph.nodes import detect_sensitivity
from app.services.cloud_reconciliation import (
    CloudConnectorError,
    LocalFileEntry,
    OffloadSafetyError,
    RemoteFileEntry,
    compute_local_hashes,
    execute_safe_offload,
    fetch_gdrive_api_inventory,
    fetch_rclone_inventory,
    is_rclone_available,
    list_rclone_remotes,
    reconcile_inventory,
    upload_and_verify_via_rclone,
)
from app.services.privacy import linked_to_private_category, needs_cloud_consent

router = APIRouter(prefix="/api/cloud", tags=["Cloud Reconciliation & Safe Offload"])


def _utcnow() -> datetime:
    return datetime.now(UTC)


class IndexRemoteRequest(BaseModel):
    provider: CloudProvider = CloudProvider.RCLONE_REMOTE
    remote_name: str = Field(..., min_length=1, description="rclone remote name or 'gdrive'")
    folder_path: str = Field(default="", description="Subfolder path or Drive folder ID")


class ReconcileRequest(BaseModel):
    remote_name: str = Field(..., min_length=1)
    root_id: uuid.UUID | None = None
    include_local_only_roots: bool = False


class UploadRequest(BaseModel):
    allow_local_only_upload: bool = False


def _require_same_file(asset: Asset, rec: CloudReconciliationRecord) -> None:
    """The record must still describe the asset's file: every check below is made on the asset."""
    if rec.local_path and Path(asset.full_path).resolve() != Path(rec.local_path).resolve():
        raise HTTPException(
            status_code=409,
            detail="Blocked: the file has moved since the last check. Run reconcile again.",
        )


async def _upload_block_reason(db: AsyncSession, asset: Asset) -> str | None:
    """Why this file needs an explicit override before it goes to the cloud, or None."""
    root = await db.get(WatchedRoot, asset.root_id)
    if root and root.local_only:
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
    if detect_sensitivity(asset.full_path, asset.filename, text, False):
        return "file looks private"
    if await linked_to_private_category(db, asset.id):
        return "file is linked to a private category"
    min_chars = settings.cloud_consent_min_text_chars
    unreadable_scan = asset.ext.lower() == ".pdf" and len(text.strip()) < min_chars
    if unreadable_scan or needs_cloud_consent(asset.ext, text, min_chars):
        return "file has too little readable text to check for private content"
    return None


@router.get("/status")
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
        stmt = stmt.where(CloudReconciliationRecord.remote_name == remote_name)

    rows = (await db.execute(stmt)).all()
    counts = {state.value: 0 for state in CloudSyncState}
    bytes_by_state = {state.value: 0 for state in CloudSyncState}
    for state, cnt, total_bytes in rows:
        counts[state.value] = int(cnt or 0)
        bytes_by_state[state.value] = int(total_bytes or 0)

    token_path = Path(settings.gdrive_oauth_token_path)
    return {
        "rclone_available": is_rclone_available(),
        "rclone_remotes": list_rclone_remotes(),
        "gdrive_oauth_configured": token_path.is_file(),
        "counts": counts,
        "reclaimable_bytes": bytes_by_state["SYNCED_VERIFIED"],
        "bytes_by_state": bytes_by_state,
    }


@router.post("/index")
async def index_cloud_remote(
    payload: IndexRemoteRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Index remote file metadata & checksums without downloading file contents."""
    try:
        if payload.provider == CloudProvider.RCLONE_REMOTE:
            items = fetch_rclone_inventory(payload.remote_name, payload.folder_path)
        else:
            token_path = Path(settings.gdrive_oauth_token_path)
            items = fetch_gdrive_api_inventory(
                token_path=token_path,
                folder_id=payload.folder_path or None,
            )
    except CloudConnectorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Replace cached inventory for this remote_name
    await db.execute(
        delete(CloudRemoteItem).where(CloudRemoteItem.remote_name == payload.remote_name)
    )
    now = _utcnow()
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


@router.post("/reconcile")
async def run_reconciliation(
    payload: ReconcileRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Compare physical drive assets against cached remote checksums."""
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

        md5_hex, sha256_hex = compute_local_hashes(abs_p)
        stat = abs_p.stat()
        local_entries.append(
            LocalFileEntry(
                asset_id=str(asset.id),
                abs_path=str(abs_p.resolve()),
                rel_path=rel_p,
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
                select(CloudRemoteItem).where(CloudRemoteItem.remote_name == payload.remote_name)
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

    reconciled = reconcile_inventory(local_entries, remote_entries)

    await db.execute(
        delete(CloudReconciliationRecord).where(
            CloudReconciliationRecord.remote_name == payload.remote_name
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


@router.get("/reconciliation")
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
        stmt = stmt.where(CloudReconciliationRecord.remote_name == remote_name)
    if state is not None:
        stmt = stmt.where(CloudReconciliationRecord.state == state)

    rows = (await db.execute(stmt)).scalars().all()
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
        }
        for r in rows
    ]


@router.post("/upload/{record_id}")
async def upload_and_verify_record(
    record_id: uuid.UUID,
    payload: UploadRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Upload a NEEDS_UPLOAD or NEEDS_CLOUD_UPDATE file and verify its remote hash."""
    rec = await db.get(CloudReconciliationRecord, record_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Reconciliation record not found.")
    if not rec.local_path or not rec.remote_path:
        raise HTTPException(status_code=400, detail="Record has no local file to upload.")

    req = payload or UploadRequest()
    asset = await db.get(Asset, rec.asset_id) if rec.asset_id else None
    if asset:
        _require_same_file(asset, rec)
        reason = await _upload_block_reason(db, asset)
    else:
        reason = "file is no longer tracked, so it cannot be checked"
    if reason and not req.allow_local_only_upload:
        raise HTTPException(
            status_code=403,
            detail=f"Blocked: {reason}. Pass allow_local_only_upload=true to override explicitly.",
        )

    try:
        res = upload_and_verify_via_rclone(
            local_path=Path(rec.local_path),
            remote_name=rec.remote_name,
            remote_rel_path=rec.remote_path,
        )
    except (CloudConnectorError, OffloadSafetyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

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
            dest_path=f"{rec.remote_name}:{rec.remote_path}",
            sha256_before=rec.local_sha256,
            sha256_after=rec.remote_sha256,
            details={
                "asset_id": str(rec.asset_id) if rec.asset_id else None,
                "remote_name": rec.remote_name,
                "remote_path": rec.remote_path,
                "remote_md5": rec.remote_md5,
            },
            reversible=False,
        )
    )
    await db.commit()
    return res


@router.post("/offload/{record_id}")
async def safe_offload_local_copy(
    record_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Move a SYNCED_VERIFIED local file to `.solid_quarantine/cloud_offload/` after live re-hash."""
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

    try:
        result = execute_safe_offload(
            local_path=Path(rec.local_path),
            root_path=Path(root.root_path),
            expected_remote_md5=rec.remote_md5,
            expected_remote_sha256=rec.remote_sha256,
            quarantine_dir_name=settings.quarantine_dir_name,
        )
    except OffloadSafetyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    rec.state = CloudSyncState.LOCAL_OFFLOADED
    rec.safe_to_offload = False
    rec.offloaded_quarantine_path = result["quarantine_path"]
    rec.reason = "Verified against cloud checksum and safely moved to quarantine."
    rec.reconciled_at = _utcnow()
    previous_status = asset.status.value
    original_path = asset.full_path
    asset.full_path = result["quarantine_path"]
    asset.status = AssetStatus.QUARANTINED
    asset.sha256 = result["verified_sha256"]

    db.add(
        AuditLog(
            action_type="CLOUD_SAFE_OFFLOAD",
            source_path=original_path,
            dest_path=result["quarantine_path"],
            sha256_before=result["verified_sha256"],
            sha256_after=result["verified_sha256"],
            details={
                "asset_id": str(asset.id),
                "remote_name": rec.remote_name,
                "remote_path": rec.remote_path,
                "verified_md5": result["verified_md5"],
                "previous_status": previous_status,
            },
            reversible=True,
        )
    )
    await db.commit()
    return result
