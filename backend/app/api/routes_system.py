"""Routes for the Drives & Fleet, AI & GPU Pipeline and Backups & Restore views, plus
runtime settings, ingestion stats, spend breakdown, file drops and global watcher pause."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas_system import (
    AddonStatus,
    Drive,
    DriveDetail,
    EjectResult,
    QueuedCheck,
    ReconnectResult,
    SystemCheckReport,
)
from app.config import settings
from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_rules import SmartRule
from app.db.models_system import AppSetting, BackupCadence, BackupSchedule, StorageVolume
from app.db.session import AsyncSessionLocal, get_db
from app.modules.backups.runner import backup_running
from app.modules.backups.schedules import (
    list_snapshots,
    run_backup_kind,
    run_restore_drill,
    seed_default_schedules,
    serialize_schedule,
)
from app.services import job_queue
from app.services.addons import AddonBusy, describe, list_addons, start_install
from app.services.api_keys import get_api_keys_status, save_api_keys, test_api_key
from app.services.app_control import can_stop_app, request_app_stop
from app.services.cost_guard import (
    get_daily_cap_usd,
    get_today_spend_by_provider,
    get_today_spend_usd,
)
from app.services.embeddings import active_model
from app.services.event_bus import publish_event
from app.services.gpu_jobs import (
    GpuActionError,
    evict_vlm,
    get_vlm_status,
    list_gpu_jobs,
    load_vlm,
    set_gpu_queue_paused,
)
from app.services.ingestion import DropError, ingestion_by_day, save_dropped_file
from app.services.module_state import ModuleStateUnreadable, off_modules
from app.services.ocr import SOURCE_WAITING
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
from app.services.system_check import get_system_check, with_switched_off
from app.services.transcription import SOURCE_WAITING as WAITING_TRANSCRIPT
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
@router.get("/system/database-place")
async def get_database_place() -> dict:
    """Where the database lives; the Dashboard shows a card when it is inside the app folder."""
    from app.services.data_move import database_place

    return database_place()


@router.get("/system/check", response_model=SystemCheckReport)
async def system_check(
    refresh: bool = Query(default=False), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """What this computer can run and the level each module works at (cached)."""
    report = await get_system_check(refresh=refresh)
    try:
        off = set(await off_modules(db))
    except ModuleStateUnreadable:
        off = None
    report = with_switched_off(report, off)
    counts = dict(
        (
            await db.execute(
                select(Asset.text_source, func.count())
                .where(Asset.text_source.in_([SOURCE_WAITING, WAITING_TRANSCRIPT]))
                .group_by(Asset.text_source)
            )
        ).all()
    )
    model = await asyncio.to_thread(active_model)
    active = Asset.status.not_in([AssetStatus.MISSING, AssetStatus.QUARANTINED])
    total = await db.scalar(select(func.count()).select_from(Asset).where(active))
    ready = (
        await db.scalar(
            select(func.count()).select_from(Asset).where(active, Asset.embedding_model == model)
        )
        if model
        else 0
    )
    return {
        **report,
        "search_index": {"model": model, "ready": int(ready or 0), "total": int(total or 0)},
        "waiting_to_read": int(counts.get(SOURCE_WAITING, 0)),
        "waiting_to_transcribe": int(counts.get(WAITING_TRANSCRIPT, 0)),
    }


@router.get("/system/addons", response_model=list[AddonStatus])
async def system_addons() -> list[dict[str, Any]]:
    """Optional add-ons: ready or not, download size, install progress."""
    return await asyncio.to_thread(list_addons)


@router.get("/system/addons/{key}", response_model=AddonStatus)
async def system_addon(key: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(describe, key)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown add-on.") from None


@router.post("/system/addons/{key}/install", status_code=202, response_model=AddonStatus)
async def install_system_addon(
    key: str, x_solid_confirm: str = Header(pattern="^install$")
) -> dict[str, Any]:
    """Download an add-on the user confirmed. The header stops other websites sending this."""
    try:
        return start_install(key)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown add-on.") from None
    except AddonBusy:
        raise HTTPException(status_code=409, detail="Already installing.") from None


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


@router.get("/settings/runtime")
async def read_runtime_settings(db: AsyncSession = Depends(get_db)) -> dict:
    return await get_effective_settings(db)


@router.patch("/settings/runtime")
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


@router.get("/settings/api-keys")
async def read_api_keys_status() -> dict[str, Any]:
    return await asyncio.to_thread(get_api_keys_status)


@router.patch("/settings/api-keys")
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


@router.post("/settings/api-keys/test")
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
async def list_drives(
    refresh: bool = Query(default=False), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    if refresh or not await db.scalar(select(func.count()).select_from(StorageVolume)):
        vols = await refresh_storage_volumes(db, query_cloud_quota=refresh)
    else:
        vols = list(
            (await db.scalars(select(StorageVolume).order_by(StorageVolume.mount_point))).all()
        )
    return [serialize_volume(v) for v in vols]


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


@router.get("/gpu/jobs")
async def get_gpu_jobs() -> dict:
    return await list_gpu_jobs()


@router.post("/gpu/queue")
async def pause_gpu_queue(payload: QueuePauseRequest) -> dict:
    try:
        paused = await set_gpu_queue_paused(payload.paused)
    except GpuActionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    await publish_event(
        "GPU_QUEUE", "GPU queue paused" if paused else "GPU queue resumed", severity="info"
    )
    return {"paused": paused}


@router.get("/gpu/vlm")
async def vlm_status() -> dict:
    if not settings.enable_local_gpu:
        return {
            "reachable": False,
            "model": settings.local_vlm_model,
            "loaded": False,
            "disabled": True,
        }
    return await get_vlm_status()


@router.post("/gpu/vlm/load")
async def vlm_load() -> dict:
    if not settings.enable_local_gpu:
        raise HTTPException(
            status_code=409,
            detail="Local GPU mode is turned off. Enable Local GPU in AI & GPU Pipeline to load Ollama.",
        )
    try:
        return await load_vlm()
    except GpuActionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/gpu/vlm/evict")
async def vlm_evict() -> dict:
    try:
        return await evict_vlm()
    except GpuActionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/usage/breakdown")
async def usage_breakdown(db: AsyncSession = Depends(get_db)) -> dict:
    return {
        "today_spend_usd": await get_today_spend_usd(db),
        "daily_cap_usd": await get_daily_cap_usd(db),
        "providers": await get_today_spend_by_provider(db),
        "smart_rule_hits_total": int(
            await db.scalar(select(func.coalesce(func.sum(SmartRule.hit_count), 0))) or 0
        ),
    }


# ---------------------------------------------------------------- backups & restore
class ScheduleUpdate(BaseModel):
    enabled: bool | None = None
    cadence: BackupCadence | None = None
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    weekday: int | None = Field(default=None, ge=0, le=6)


@router.get("/backup/schedules")
async def list_schedules(db: AsyncSession = Depends(get_db)) -> list[dict]:
    await seed_default_schedules(db)
    rows = (await db.scalars(select(BackupSchedule).order_by(BackupSchedule.name))).all()
    return [serialize_schedule(s) for s in rows]


@router.patch("/backup/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: uuid.UUID, payload: ScheduleUpdate, db: AsyncSession = Depends(get_db)
) -> dict:
    sched = await db.get(BackupSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(sched, field, value)
    await db.commit()
    return serialize_schedule(sched)


@router.post("/backup/schedules/{schedule_id}/run")
async def run_schedule_now(schedule_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    sched = await db.get(BackupSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    if await backup_running():
        raise HTTPException(status_code=409, detail="A backup is already running.")
    result = await run_backup_kind(db, sched.kind)
    if result.get("status") == "busy":  # the other process started one meanwhile
        raise HTTPException(status_code=409, detail=result.get("error"))
    sched.last_status = str(result.get("status", "ok"))
    await db.commit()
    return result


@router.get("/backup/snapshots")
async def get_snapshots(
    limit: int = Query(default=30, ge=1, le=200), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    return await list_snapshots(db, limit=limit)


@router.post("/backup/snapshots/{audit_id}/restore-test")
async def restore_test(audit_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await run_restore_drill(db, audit_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------- ingestion & drops
@router.get("/analytics/ingestion")
async def get_ingestion(
    days: int = Query(default=7, ge=1, le=90), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    return await ingestion_by_day(db, days)


async def _upload_chunks(upload: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await upload.read(1024 * 1024):
        yield chunk


@router.post("/roots/{root_id}/drop", status_code=201)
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


@router.get("/watcher/status")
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


@router.post("/watcher/pause-all")
async def pause_all_watchers(
    payload: WatcherPauseRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Pause every enabled root, remembering which ones, so resume restores exactly that set."""
    row = await db.get(AppSetting, WATCHER_PAUSE_KEY)
    if payload.paused and row is None:
        roots = (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all()
        for r in roots:
            r.enabled = False
        db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=[str(r.id) for r in roots]))
    elif not payload.paused and row is not None:
        for rid in row.value or []:
            root = await db.get(WatchedRoot, uuid.UUID(rid))
            if root is not None:
                root.enabled = True
        await db.delete(row)
    await db.commit()
    await publish_event(
        "WATCHER",
        "Everything paused" if payload.paused else "Everything resumed",
        "Watching, reading and AI sorting" if payload.paused else "",
        severity="info",
    )
    return await watcher_status(db)
