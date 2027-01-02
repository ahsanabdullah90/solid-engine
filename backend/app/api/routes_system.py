"""Routes for the Drives & Fleet and AI & GPU Pipeline views, plus
runtime settings, ingestion stats, spend breakdown, file drops and global watcher pause."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.api.schemas_system import (
    Drive,
    DriveDetail,
    EjectResult,
    QueuedCheck,
    ReconnectResult,
)
from app.config import settings
from app.db.models import AuditLog, WatchedRoot
from app.db.models_rules import SmartRule
from app.db.models_system import AppSetting, StorageVolume
from app.db.session import AsyncSessionLocal, get_db
from app.modules.system_check.check import get_system_check
from app.services import job_queue
from app.services.api_keys import get_api_keys_status, save_api_keys, test_api_key
from app.services.app_control import can_stop_app, request_app_stop
from app.services.cost_guard import (
    get_daily_cap_usd,
    get_today_spend_by_provider,
    get_today_spend_usd,
    price_is_known,
)
from app.services.event_bus import publish_event
from app.services.folder_guard import switch_on_refusal
from app.services.gpu_jobs import (
    GpuActionError,
    evict_vlm,
    get_vlm_status,
    list_gpu_jobs,
    load_vlm,
    set_gpu_queue_paused,
)
from app.services.ingestion import DropError, ingestion_by_day, save_dropped_file
from app.services.runtime_settings import (
    RuntimeSettingError,
    get_effective_settings,
    update_runtime_settings,
)
from app.services.secret_store import SecretStoreError
from app.services.storage_volumes import (
    VolumeActionError,
    reconnect_volume,
    refresh_storage_volumes,
    safe_eject_volume,
    serialize_volume,
    verify_volume,
    volume_detail,
)
from app.services.workload import WATCHER_PAUSE_KEY as WORKLOAD_PAUSE_KEY

logger = logging.getLogger("solid_engine.api.system")
router = APIRouter(prefix="/api", tags=["system"])
_background: set[asyncio.Task] = set()
WATCHER_PAUSE_KEY = WORKLOAD_PAUSE_KEY  # also pauses all background work


async def _enqueue_or_run(job: str, *args: str, fallback: Any = None) -> dict[str, Any]:
    """Prefer the ARQ worker; if Redis is down, run `fallback` as an in-process background task."""
    try:
        return {"status": "queued", "job_id": await job_queue.enqueue(job, *args)}
    except Exception:
        if fallback is None:
            raise HTTPException(
                status_code=503, detail="Background worker is unreachable."
            ) from None
        task = asyncio.create_task(fallback())
        _background.add(task)
        task.add_done_callback(_background.discard)
        return {"status": "started_in_api", "job_id": None}


# ---------------------------------------------------------------- system check
class DatabasePlace(Answer):
    data_folder: str
    inside_app_folder: bool
    cloud_synced_by: list[str]
    own_folder: str | None
    move_command: str
    open_to_others: list[str]


@router.get("/system/database-place", response_model=DatabasePlace)
async def get_database_place() -> dict:
    """Where the database lives; the Dashboard shows a card when it is inside the app folder."""
    from app.services.data_move import database_place

    return await asyncio.to_thread(database_place)


class MadePrivate(Answer):
    still_open: list[str]


@router.post("/system/database-place/private", response_model=MadePrivate)
async def keep_database_private(x_solid_confirm: str = Header(pattern="^private$")) -> dict:
    """Leave the app's data folders to this account, SYSTEM and Administrators."""
    from app.services.folder_rights import make_private

    return {"still_open": [str(f) for f in await asyncio.to_thread(make_private)]}


# ---------------------------------------------------------------- stop the app
@router.get("/system/stop")
async def stop_status() -> dict[str, bool]:
    return {"available": can_stop_app()}


@router.post("/system/stop", status_code=202)
async def stop_app(x_solid_confirm: str = Header(pattern="^stop$")) -> dict[str, str]:
    """A custom header is required, so another website cannot send this for the user."""
    if not request_app_stop():
        raise HTTPException(status_code=409, detail="The app was not started by the launcher.")
    return {"status": "stopping"}


# ---------------------------------------------------------------- runtime settings
class RuntimeSettingsUpdate(BaseModel):
    values: dict[str, Any]


class RuntimeSetting(Answer):
    value: bool | int | float
    default: bool | int | float
    overridden: bool
    min: int | float | None
    max: int | float | None
    description: str


class RuntimeSettings(Answer):
    daily_api_spend_cap_usd: RuntimeSetting
    gpu_idle_unload_seconds: RuntimeSetting
    private_categories_stay_local: RuntimeSetting
    enable_local_gpu: RuntimeSetting


@router.get("/settings/runtime", response_model=RuntimeSettings)
async def read_runtime_settings(db: AsyncSession = Depends(get_db)) -> dict:
    return await get_effective_settings(db)


@router.patch("/settings/runtime", response_model=RuntimeSettings)
async def patch_runtime_settings(
    payload: RuntimeSettingsUpdate, db: AsyncSession = Depends(get_db)
) -> dict:
    try:
        result = await update_runtime_settings(db, payload.values)
    except RuntimeSettingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(
        AuditLog(
            action_type="SETTINGS_UPDATE", details={"values": payload.values}, reversible=False
        )
    )
    await db.commit()
    return result


# ---------------------------------------------------------------- api keys
class ApiKeysUpdateRequest(BaseModel):
    anthropic: str | None = None
    deepseek: str | None = None


class ApiKeyTestRequest(BaseModel):
    provider: Literal["anthropic", "deepseek"]
    api_key: str | None = None


class ApiKeyProviderStatus(Answer):
    """A saved key is only ever sent masked."""

    configured: bool
    source: Literal["secret_store", "env", "none"]
    masked: str | None
    model: str


class ApiKeysStatus(Answer):
    anthropic: ApiKeyProviderStatus
    deepseek: ApiKeyProviderStatus


class ApiKeyTestResult(Answer):
    ok: bool
    provider: Literal["anthropic", "deepseek"]
    status_code: int | None
    configured_model: str
    model_available: bool | None
    available_models: list[str]
    message: str


@router.get("/settings/api-keys", response_model=ApiKeysStatus)
async def read_api_keys_status() -> dict[str, Any]:
    return await asyncio.to_thread(get_api_keys_status)


@router.patch("/settings/api-keys", response_model=ApiKeysStatus)
async def patch_api_keys(
    payload: ApiKeysUpdateRequest,
    x_solid_confirm: str = Header(pattern="^save$"),
) -> dict[str, Any]:
    _ = x_solid_confirm
    changes = {field: getattr(payload, field) for field in payload.model_fields_set}
    try:
        result = await asyncio.to_thread(save_api_keys, changes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SecretStoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    await get_system_check(refresh=True)
    return result


@router.post("/settings/api-keys/test", response_model=ApiKeyTestResult)
async def post_test_api_key(payload: ApiKeyTestRequest) -> dict[str, Any]:
    try:
        return await test_api_key(payload.provider, api_key=payload.api_key)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ---------------------------------------------------------------- drives & fleet
async def _get_volume(db: AsyncSession, volume_id: uuid.UUID) -> StorageVolume:
    vol = await db.get(StorageVolume, volume_id)
    if vol is None:
        raise HTTPException(status_code=404, detail="Drive not found.")
    return vol


@router.get("/drives", response_model=list[Drive])
async def list_drives(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """The drives as last looked up. Looking again, which asks the cloud, is a POST."""
    if not await db.scalar(select(func.count()).select_from(StorageVolume)):
        vols = await refresh_storage_volumes(db, query_cloud_quota=False)
    else:
        vols = list(
            (await db.scalars(select(StorageVolume).order_by(StorageVolume.mount_point))).all()
        )
    return [serialize_volume(v) for v in vols]


@router.post("/drives/refresh", response_model=list[Drive])
async def refresh_drives(db: AsyncSession = Depends(get_db)) -> list[dict]:
    return [serialize_volume(v) for v in await refresh_storage_volumes(db, query_cloud_quota=True)]


@router.get("/drives/{volume_id}", response_model=DriveDetail, response_model_exclude_unset=True)
async def get_drive(volume_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    vol = await _get_volume(db, volume_id)
    return {**serialize_volume(vol), **await volume_detail(db, vol)}


async def _verify_in_api(volume_id: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        try:
            await verify_volume(db, volume_id)
        except Exception as exc:
            logger.warning("Drive verification failed: %s", exc)


@router.post("/drives/{volume_id}/verify", response_model=QueuedCheck)
async def verify_drive(volume_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    vol = await _get_volume(db, volume_id)
    if not vol.is_online or vol.kind.value == "CLOUD":
        raise HTTPException(status_code=409, detail="Only connected local drives can be verified.")
    return await _enqueue_or_run(
        "verify_volume_job", str(volume_id), fallback=lambda: _verify_in_api(volume_id)
    )


@router.post("/drives/{volume_id}/eject", response_model=EjectResult)
async def eject_drive(volume_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    await _get_volume(db, volume_id)
    try:
        return await safe_eject_volume(db, volume_id)
    except VolumeActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/drives/{volume_id}/reconnect", response_model=ReconnectResult)
async def reconnect_drive(volume_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    await _get_volume(db, volume_id)
    result = await reconnect_volume(db, volume_id)
    for rid in result["resumed_roots"]:
        try:
            await _enqueue_or_run("reconcile_root_job", rid)
        except HTTPException:
            break  # worker offline: the watcher's own startup reconcile will catch up
    return result


# ---------------------------------------------------------------- AI & GPU pipeline
class QueuePauseRequest(BaseModel):
    paused: bool


class QueuedJob(Answer):
    """A job waiting, running or finished. Only a finished one says how it ended."""

    job_id: str
    function: str
    args: list[str]
    enqueued_at: str | None = None
    success: bool | None = None
    status: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None


class GpuJobsReport(Answer):
    """`error` comes only when the queue is unreachable, `paused` only when it answers."""

    available: bool
    queued: list[QueuedJob]
    running: list[QueuedJob]
    recent: list[QueuedJob]
    error: str | None = None
    paused: bool | None = None


class QueueState(Answer):
    paused: bool


class VlmStatus(Answer):
    reachable: bool
    model: str
    loaded: bool
    disabled: bool | None = None
    size_vram_bytes: int | None = None
    expires_at: str | None = None
    error: str | None = None


class ProviderSpend(Answer):
    provider: str
    calls: int
    cost_usd: float


class UsageBreakdown(Answer):
    today_spend_usd: float
    daily_cap_usd: float
    providers: list[ProviderSpend]
    smart_rule_hits_total: int
    unpriced_models: list[str]  # chosen models whose price is not known: counted high


@router.get("/gpu/jobs", response_model=GpuJobsReport, response_model_exclude_unset=True)
async def get_gpu_jobs() -> dict:
    return await list_gpu_jobs()


@router.post("/gpu/queue", response_model=QueueState)
async def pause_gpu_queue(payload: QueuePauseRequest) -> dict:
    try:
        paused = await set_gpu_queue_paused(payload.paused)
    except GpuActionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    await publish_event(
        "GPU_QUEUE", "GPU queue paused" if paused else "GPU queue resumed", severity="info"
    )
    return {"paused": paused}


@router.get("/gpu/vlm", response_model=VlmStatus, response_model_exclude_unset=True)
async def vlm_status() -> dict:
    if not settings.enable_local_gpu:
        return {
            "reachable": False,
            "model": settings.local_vlm_model,
            "loaded": False,
            "disabled": True,
        }
    return await get_vlm_status()


@router.post("/gpu/vlm/load", response_model=VlmStatus, response_model_exclude_unset=True)
async def vlm_load() -> dict:
    if not settings.enable_local_gpu:
        raise HTTPException(
            status_code=409,
            detail="Local AI is turned off. Turn it on under AI & GPU Pipeline first.",
        )
    try:
        return await load_vlm()
    except GpuActionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/gpu/vlm/evict", response_model=VlmStatus, response_model_exclude_unset=True)
async def vlm_evict() -> dict:
    try:
        return await evict_vlm()
    except GpuActionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/usage/breakdown", response_model=UsageBreakdown)
async def usage_breakdown(db: AsyncSession = Depends(get_db)) -> dict:
    return {
        "today_spend_usd": await get_today_spend_usd(db),
        "daily_cap_usd": await get_daily_cap_usd(db),
        "providers": await get_today_spend_by_provider(db),
        "unpriced_models": [
            model
            for model in (settings.deepseek_model, settings.claude_model)
            if not price_is_known(model)
        ],
        "smart_rule_hits_total": int(
            await db.scalar(select(func.coalesce(func.sum(SmartRule.hit_count), 0))) or 0
        ),
    }


# ---------------------------------------------------------------- ingestion & drops
class IngestionDay(Answer):
    date: str
    files: int
    bytes: int


class IngestState(Answer):
    status: str
    job_id: str | None = None  # left out when the watcher will pick the file up


class DropResult(Answer):
    path: str
    filename: str
    ingest: IngestState


@router.get("/analytics/ingestion", response_model=list[IngestionDay])
async def get_ingestion(
    days: int = Query(default=7, ge=1, le=90), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    return await ingestion_by_day(db, days)


async def _upload_chunks(upload: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await upload.read(1024 * 1024):
        yield chunk


@router.post(
    "/roots/{root_id}/drop",
    status_code=201,
    response_model=DropResult,
    response_model_exclude_unset=True,
)
async def drop_file_into_root(
    root_id: uuid.UUID, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)
) -> dict:
    """Save a file dragged into the app into a watched folder (never overwriting) and ingest it."""
    root = await db.get(WatchedRoot, root_id)
    if root is None:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    try:
        saved = await save_dropped_file(root, file.filename, _upload_chunks(file))
    except DropError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()

    db.add(
        AuditLog(
            action_type="FILE_DROP",
            dest_path=str(saved),
            details={"root_id": str(root_id)},
            reversible=False,
        )
    )
    await db.commit()
    try:
        ingest = await _enqueue_or_run("ingest_file_job", str(root_id), str(saved))
    except HTTPException:
        ingest = {"status": "pending_watcher"}  # the watchdog picks it up when the worker is back
    await publish_event("FILE_DROPPED", f"Dropped {saved.name}", str(saved), severity="info")
    return {"path": str(saved), "filename": saved.name, "ingest": ingest}


# ---------------------------------------------------------------- global watcher pause
class WatcherPauseRequest(BaseModel):
    paused: bool


class WatcherStatus(Answer):
    paused: bool
    paused_root_ids: list[str]
    enabled_roots: int


@router.get("/watcher/status", response_model=WatcherStatus)
async def watcher_status(db: AsyncSession = Depends(get_db)) -> dict:
    row = await db.get(AppSetting, WATCHER_PAUSE_KEY)
    enabled = int(
        await db.scalar(
            select(func.count()).select_from(WatchedRoot).where(WatchedRoot.enabled.is_(True))
        )
        or 0
    )
    return {
        "paused": row is not None,
        "paused_root_ids": row.value if row else [],
        "enabled_roots": enabled,
    }


@router.post("/watcher/pause-all", response_model=WatcherStatus)
async def pause_all_watchers(
    payload: WatcherPauseRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Pause every enabled root, remembering which ones, so resume restores exactly that set.

    A folder that may no longer be watched stays off, and the event says why."""
    stayed_off: list[str] = []
    row = await db.get(AppSetting, WATCHER_PAUSE_KEY)
    if payload.paused and row is None:
        roots = (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all()
        for r in roots:
            r.enabled = False
        db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=[str(r.id) for r in roots]))
    elif not payload.paused and row is not None:
        for rid in row.value or []:
            root = await db.get(WatchedRoot, uuid.UUID(rid))
            if root is None:
                continue
            if why := await switch_on_refusal(db, Path(root.root_path)):
                stayed_off.append(f"'{root.name}' stays off: {why}.")
            else:
                root.enabled = True
        await db.delete(row)
    await db.commit()
    await publish_event(
        "WATCHER",
        "Everything paused" if payload.paused else "Everything resumed",
        "Watching, reading and AI sorting" if payload.paused else " ".join(stayed_off),
        severity="warning" if stayed_off else "info",
    )
    return await watcher_status(db)
