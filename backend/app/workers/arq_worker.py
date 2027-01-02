from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, TypeVar, cast

from arq.cron import cron
from arq.worker import Retry
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.exc import OperationalError as SQLAlchemyOperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import move_state
from app.config import settings
from app.db.change_time import record_without_a_change
from app.db.ids import parse_uuid_safe
from app.db.models import (
    ActionProposal,
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal
from app.event_loop import use_selector_loop_on_windows
from app.module_registry import fill_links
from app.modules.backups.drill_schedule import run_due_drill
from app.modules.backups.runner import run_restic_check
from app.modules.backups.schedules import run_due_schedules, seed_default_schedules
from app.modules.duplicates.dedup import ACTIVE_DEDUP_STATUSES, detect_exact_duplicates
from app.modules.duplicates.near import (
    detect_near_image_duplicates,
    detect_near_text_duplicates,
)
from app.modules.duplicates.sweep import run_duplicate_sweep
from app.modules.expiry_dates.tracker import detect_expiry_for_asset, run_expiry_reminders
from app.modules.rules.suggest import suggest_and_check
from app.modules.sorting.workflow import prepare_workflow_tables, run_file_workflow
from app.services import activity, intake, job_queue, long_run, pc_faults, read_result
from app.services.embeddings import active_model, embed
from app.services.event_bus import publish_event
from app.services.extractors import (
    EARLIER_STORED_CHUNKS,
    EARLIER_TEXT_CHARS,
    IMAGE_EXTENSIONS,
    READER_TEXT_EXTENSIONS,
    STORED_CHUNKS,
    Stopped,
    TooSlow,
    chunk_markdown_text,
    chunk_pdf_pages,
    chunk_plain_text,
    chunks_from_reading,
    extract_content_cpu,
    pdf_process,
    photo_facts_of,
)
from app.services.forget import forget_if_archived, gone_meanwhile
from app.services.gpu_jobs import is_gpu_queue_paused
from app.services.hashing import (
    compute_perceptual_hash,
    compute_sha256,
    is_online_only,
    openable_path,
)
from app.services.incidents import circuit_breakers, record_incident, report_outage
from app.services.module_state import (
    CLOUD_AGAIN_MARK,
    CLOUD_ANSWERED_KEY,
    CLOUD_LIMIT_MARK,
    CLOUD_SEND_MARK,
    clear_skipped,
    mark_skipped,
    off_modules,
)
from app.services.ocr import (
    OCR_READERS,
    SOURCE_FAILED,
    SOURCE_FILE,
    SOURCE_NO_TEXT,
    SOURCE_UNCLEAR,
    SOURCE_WAITING,
    can_read_scans,
    docling_usable,
    page_count,
    read_scanned,
)
from app.services.privacy import (
    check_stored_transcripts,
    is_text_sensitive,
    note_copies_on_record,
)
from app.services.readers import READABLE_SUFFIXES
from app.services.readers.items import Reason
from app.services.readers.result import ReadResult
from app.services.readers.scan import clear_pictures
from app.services.retention import (
    delete_finished_checkpoints,
    delete_old_incidents,
    delete_orphan_thumbnails,
    summarise_old_usage,
)
from app.services.root_marker import folder_is_here
from app.services.runtime_settings import apply_overrides_to_process
from app.services.storage_volumes import verify_volume
from app.services.transcription import SOURCE_FAILED as TRANSCRIPT_FAILED
from app.services.transcription import SOURCE_WAITING as WAITING_TRANSCRIPT
from app.services.transcription import transcribe, transcriber_ready
from app.services.workload import (
    WorkLevel,
    check_guard,
    file_level,
    heavy_lock,
    last_check_payload,
    load_settings,
    lower_process_priority,
    root_folder_level,
    stop_asked,
)
from app.watcher.reconciler import (
    fill_sha256,
    mark_missing,
    reconcile_root,
    upsert_single_file,
)
from app.workers.gpu_service import gpu_manager
from app.workers.only_worker import OnlyWorker, free_dead_jobs

logger = logging.getLogger("solid_engine.worker")
fill_links()
use_selector_loop_on_windows()  # must run before arq creates its loop
RETRY_DELAYS_SECONDS = (30, 120, 600)
SWITCH_RETRY_SECONDS = 60
_Job = TypeVar("_Job", bound=Callable[..., Awaitable[dict]])


async def _switched_off() -> frozenset[str] | None:
    """The switched-off modules, or None when they cannot be read: nothing may then assume on."""
    try:
        async with AsyncSessionLocal() as db:
            return await off_modules(db)
    except SQLAlchemyOperationalError as exc:
        await report_outage("postgres", "worker", exc)  # the database is down, not the list
        return None
    except Exception as exc:
        await _report_unreadable_switch(exc)
        return None


async def _report_unreadable_switch(exc: Exception) -> None:
    """One incident while it is unresolved, however many jobs find the same."""
    try:
        async with AsyncSessionLocal() as db:
            already = await db.scalar(
                select(SystemIncident.id)
                .where(
                    SystemIncident.error_code == "MODULE_STATE_UNREADABLE",
                    SystemIncident.resolved_at.is_(None),
                )
                .limit(1)
            )
    except Exception:
        logger.warning("Could not look for an earlier incident.", exc_info=True)
        return
    if already is None:
        await record_incident(
            service="worker",
            severity=IncidentSeverity.ERROR,
            error_code="MODULE_STATE_UNREADABLE",
            message="Which features are switched off could not be read. The jobs try again.",
            exc=exc,
        )


async def _remember_left_out(asset_id: str, module: str) -> None:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        if asset is None:
            return
        mark = module
        # Only an approved cloud send queues a file that is already linked.
        if module == "sorting" and asset.status == AssetStatus.LINKED:
            approved = await db.scalar(
                select(ActionProposal.id)
                .where(
                    ActionProposal.asset_id == asset.id,
                    ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
                    ActionProposal.status == ProposalStatus.APPROVED,
                )
                .limit(1)
            )
            mark = CLOUD_SEND_MARK if approved else module
        mark_skipped(asset, mark)
        await db.commit()


def _only_when_on(module: str, *, mark_file: bool = False) -> Callable[[_Job], _Job]:
    """A module's job does nothing while the module is off.

    With `mark_file`, the job's first argument is a file, remembered for the catch-up.
    """

    def wrap(job: _Job) -> _Job:
        @functools.wraps(job)  # arq knows a job by its name
        async def gated(ctx: dict, *args: str) -> dict:
            off = await _switched_off()
            if off is None:
                raise Retry(defer=SWITCH_RETRY_SECONDS)
            if module in off:
                if mark_file:
                    await _remember_left_out(args[0], module)
                return {"status": "skipped", "reason": "module_off"}
            return await job(ctx, *args)

        return cast(_Job, gated)

    return wrap


PC_FAULT_WAIT = 60
MEMORY_TRIES = 3
MEMORY_KEY = "solid_engine:memory_tries:{}"


async def _not_the_files_fault(ctx: dict, asset_id: str, exc: Exception) -> bool:
    """Whether the file waits instead of failing. Memory trouble counts: three tries."""
    kind = pc_faults.cause(exc)
    if kind != pc_faults.MEMORY:
        return kind == pc_faults.WAIT
    try:
        key = MEMORY_KEY.format(asset_id)
        tries = await ctx["redis"].incr(key)
        await ctx["redis"].expire(key, 7 * 86400)
    except Exception:
        return False  # no way to count: the usual three job tries apply
    return tries < MEMORY_TRIES


SLOW_KEY = "solid_engine:slow_reading:{}"
SLOW_TRIES = 3


async def _too_slow(ctx: dict, asset_id: uuid.UUID) -> dict:
    """Count one try. After `SLOW_TRIES` the file is set aside and named; until then it waits."""
    tries = SLOW_TRIES
    key = SLOW_KEY.format(asset_id)
    if ctx.get("redis"):
        try:
            tries = int(await ctx["redis"].incr(key))
            await ctx["redis"].expire(key, 30 * 86400)
        except Exception as exc:
            logger.debug("Could not count a slow reading: %s", type(exc).__name__)
    if tries < SLOW_TRIES:
        if not ctx.get("heavy_lock_held"):  # a batch comes back itself
            await ctx["redis"].enqueue_job("extract_and_embed_job", str(asset_id), _defer_by=60)
        return {"status": "slow", "asset_id": str(asset_id)}
    await _set_aside(asset_id, "Reading it takes too long.")
    if ctx.get("redis"):
        with contextlib.suppress(Exception):
            await ctx["redis"].delete(key)  # a retry gets its tries again
    return {"status": "error", "error_code": "TOO_SLOW", "asset_id": str(asset_id)}


async def _handle_terminal_job_failure(
    ctx: dict,
    job_name: str,
    asset_id: str | None,
    exc: Exception,
) -> dict:
    """Retry with backoff up to WorkerSettings.max_tries, then move the asset to ERROR.

    A file is not at fault for a full disk or a silent database: it waits (`pc_faults`).
    """
    # An on-demand request has no queue to wait in (empty ctx): it is told below as before.
    if ctx and asset_id and await _not_the_files_fault(ctx, asset_id, exc):
        if ctx.get("redis") and not ctx.get("heavy_lock_held"):  # a batch comes back itself
            try:
                await ctx["redis"].enqueue_job(job_name, asset_id, _defer_by=PC_FAULT_WAIT)
            except Exception:
                raise Retry(defer=PC_FAULT_WAIT) from exc
        logger.warning("%s of asset %s waits: %s", job_name, asset_id, type(exc).__name__)
        return {"status": "deferred", "reason": "computer_trouble", "asset_id": asset_id}
    if isinstance(exc, SQLAlchemyOperationalError):
        await report_outage("postgres", "worker", exc)
    elif isinstance(exc, RedisConnectionError):
        await report_outage("redis", "worker", exc)
    if circuit_breakers.is_open("postgres") and asset_id:
        # The database is down: wait by re-queuing the same job instead of failing the file.
        try:
            await ctx["redis"].enqueue_job(job_name, asset_id, _defer_by=60)
            return {"status": "deferred", "reason": "postgres circuit open"}
        except Exception:
            pass  # Redis is down too: fall through to the normal retry
    if circuit_breakers.is_open("redis"):
        raise Retry(defer=60) from exc
    job_try = int(ctx.get("job_try", 1))
    max_tries = WorkerSettings.max_tries
    if job_try < max_tries:
        raise Retry(
            defer=RETRY_DELAYS_SECONDS[min(job_try - 1, len(RETRY_DELAYS_SECONDS) - 1)]
        ) from exc

    asset_uuid = parse_uuid_safe(asset_id)
    if asset_uuid is not None:
        try:
            async with AsyncSessionLocal() as db:
                asset = await db.get(Asset, asset_uuid)
                if asset:
                    asset.status = AssetStatus.ERROR
                    await db.commit()
        except Exception as db_exc:
            logger.warning("Failed marking asset %s as ERROR: %s", asset_id, db_exc)

    await record_incident(
        service="worker",
        severity=IncidentSeverity.ERROR,
        error_code="ARQ_MAX_RETRIES",
        message=f"{job_name} failed after {job_try}/{max_tries} attempts: {exc}",
        exc=exc,
        context={"job": job_name, "asset_id": asset_id},
        retry_count=job_try,
    )
    return {"status": "error", "error_code": "ARQ_MAX_RETRIES", "asset_id": asset_id}


async def _folder_is_here(root: WatchedRoot) -> bool:
    return await asyncio.to_thread(
        folder_is_here,
        Path(root.root_path),
        str(root.id),
        scanned_before=root.last_reconciled_at is not None,
    )


async def _file_here(db: AsyncSession, asset: Asset) -> bool:
    """Ask before opening a file that is on record. False too while its folder is not there."""
    root = await db.get(WatchedRoot, asset.root_id) if asset.root_id else None
    if root is not None and not await _folder_is_here(root):
        return False
    return await asyncio.to_thread(openable_path(asset.full_path).exists)


async def _roots_here(db: AsyncSession) -> dict[uuid.UUID, WatchedRoot]:
    """The switched-on folders that are there now, by id."""
    roots = await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))
    return {root.id: root for root in roots.all() if await _folder_is_here(root)}


async def ingest_file_job(ctx: dict, root_id: str, file_path: str) -> dict:
    try:
        async with AsyncSessionLocal() as db:
            root = await db.get(WatchedRoot, uuid.UUID(root_id))
            if not root:
                return {"status": "ignored", "reason": "root_not_found"}
            if not await _folder_is_here(root):
                return {"status": "ignored", "reason": "root_not_here"}
            asset = await upsert_single_file(db, root, Path(file_path))
            if not asset:
                return {"status": "ignored"}
            # Only listed here; reading happens in background batches (read_new_files_job).
            return {"status": "ok", "asset_id": str(asset.id), "asset_status": asset.status.value}
    except Exception as exc:
        return await _handle_terminal_job_failure(ctx, "ingest_file_job", None, exc)


async def _still_arriving(db: AsyncSession, asset: Asset) -> bool:
    """True for a file of an intake folder that may still be being written."""
    root = await db.get(WatchedRoot, asset.root_id) if asset.root_id else None
    if not root or not root.is_intake or not Path(asset.full_path).is_relative_to(root.root_path):
        return False
    return not await asyncio.to_thread(intake.settled, asset.full_path)


async def extract_and_embed_job(ctx: dict, asset_id: str) -> dict:
    if ctx.get("redis") and await is_gpu_queue_paused(ctx["redis"]):
        # User paused GPU work: re-queue as a fresh job (not a retry, so max_tries is untouched).
        await ctx["redis"].enqueue_job("extract_and_embed_job", asset_id, _defer_by=60)
        return {"status": "deferred", "reason": "gpu_queue_paused", "asset_id": asset_id}
    off = await _switched_off()
    if off is None:  # try again as a fresh job, so the file is never marked failed for this
        if ctx.get("redis") and not ctx.get("heavy_lock_held"):  # a batch comes back itself
            await ctx["redis"].enqueue_job(
                "extract_and_embed_job", asset_id, _defer_by=SWITCH_RETRY_SECONDS
            )
        return {"status": "deferred", "reason": "module_state_unreadable", "asset_id": asset_id}
    if ctx.get("quick"):  # read now while the PC is in use: the heavier steps are caught up
        off = off | {"sorting", "expiry-dates"}
    try:
        async with AsyncSessionLocal() as db:
            await apply_overrides_to_process(db)
            asset = await db.get(Asset, uuid.UUID(asset_id))
            if not asset or not await _file_here(db, asset):
                return {"status": "skipped", "reason": "asset_missing"}
            if await _still_arriving(db, asset):
                if asset.text_source != intake.SOURCE_ARRIVING:
                    asset.text_source = intake.SOURCE_ARRIVING  # the screen says why it waits
                    await db.commit()
                if ctx.get("redis") and not ctx.get("heavy_lock_held"):  # a batch comes back
                    await ctx["redis"].enqueue_job(
                        "extract_and_embed_job",
                        asset_id,
                        _defer_by=intake.retry_delay(asset.full_path),
                    )
                return {"status": "skipped", "reason": "still_arriving"}

            read_from = await _picture_hash(asset)
            try:
                extraction = await asyncio.to_thread(
                    extract_content_cpu, asset.full_path, asset_id=str(asset.id)
                )
            except Stopped:
                return {"status": "skipped", "reason": "app_closing"}
            except TooSlow:
                return await _too_slow(ctx, asset.id)
            if asset.perceptual_hash is None:
                asset.perceptual_hash = await asyncio.to_thread(
                    compute_perceptual_hash, asset.full_path
                )
            await fill_sha256(asset)  # so a rename outside the app is recognised
            full_text = extraction.text
            chunks = extraction.chunks
            asset.text_source = SOURCE_FILE
            asset.photo_facts = extraction.photo

            # The whole file first: it reads pages that are pictures, one by one.
            whole = await _read_whole_file(asset, quick=bool(ctx.get("quick")))
            pages_read = whole.text if whole and whole.read_by else ""
            if extraction.needs_ocr and ctx.get("quick"):
                asset.text_source = SOURCE_WAITING  # a scan is read with the others
            elif extraction.needs_ocr and (not pages_read or docling_usable()):
                outcome = await read_scanned(asset.full_path)
                asset.text_source = outcome.source
                if outcome.private:  # also from a page too badly read to keep
                    asset.private_found = True
                if len(outcome.text.strip()) > len(full_text.strip()):
                    full_text, chunks = outcome.text, chunk_pdf_pages(list(outcome.pages))
            elif extraction.needs_ocr:
                asset.text_source = whole.read_by
            elif extraction.needs_transcription:
                # Transcribing can take minutes: done one file at a time by its own job.
                asset.text_source = WAITING_TRANSCRIPT

            if len(pages_read.strip()) > len(full_text.strip()):
                full_text, chunks = pages_read, []
                if (asset.ext or "").lower() == ".pdf":  # each passage keeps its page
                    chunks = chunk_pdf_pages([(s.number, s.text) for s in whole.sections])
            if whole and (asset.ext or "").lower() in READER_TEXT_EXTENSIONS:
                full_text, chunks = whole.text, chunks_from_reading(whole)

            asset.thumbnail_path = extraction.thumbnail_path or asset.thumbnail_path
            if await gone_meanwhile(db, [asset.id]):
                gone_id = asset.id
                await db.rollback()
                await forget_if_archived(gone_id)
                return {"status": "skipped", "reason": "file_gone"}
            await store_text(db, asset, full_text, chunks)
            asset.text_sha256 = read_from if read_from == await _picture_hash(asset) else None

            # Owed from the moment the file counts as read: a cut here is caught up later.
            if "expiry-dates" not in off or asset.work_level in (
                WorkLevel.READ.value,
                WorkLevel.FULL.value,
            ):
                mark_skipped(asset, "expiry-dates")
            asset.status = AssetStatus.INDEXED
            await db.commit()
            await db.refresh(asset)

            if "expiry-dates" not in off:
                lock_held = bool(ctx.get("heavy_lock_held"))
                await _detect_expiry_safely(db, asset, lock_held=lock_held)
                await db.refresh(asset)
                clear_skipped(asset, "expiry-dates")
                await db.commit()

            near_text = near_img = None
            if "duplicates" not in off:
                if "duplicates" in (asset.skipped_steps or []):  # the scan left it out
                    await detect_exact_duplicates(db, asset)
                near_text = await detect_near_text_duplicates(db, asset)
                near_img = await detect_near_image_duplicates(db, asset)
                clear_skipped(asset, "duplicates")
            else:
                mark_skipped(asset, "duplicates")
            gpu_manager.maybe_evict_idle()
            await gpu_manager.publish_gpu_telemetry()

            await publish_event(
                "FILE_INDEXED",
                f"Indexed {asset.filename}",
                asset.full_path,
                severity="success",
                payload={"asset_id": str(asset.id)},
            )
            if near_text or near_img:
                await publish_event(
                    "DUPLICATE_FOUND",
                    "Near-duplicate detected",
                    asset.filename,
                    severity="warning",
                    payload={
                        "asset_id": str(asset.id),
                        "group_id": str((near_text or near_img).id),
                    },
                )

            # "Read" folders are searchable but never sorted by AI.
            if asset.work_level != WorkLevel.READ.value:
                if "sorting" in off:
                    mark_skipped(asset, "sorting")
                elif ctx.get("redis"):
                    await ctx["redis"].enqueue_job("classify_asset_job", str(asset.id))
                    clear_skipped(asset, "sorting")
                    clear_skipped(asset, CLOUD_SEND_MARK)
            await db.commit()

            return {
                "status": "indexed",
                "asset_id": str(asset.id),
                "near_text_group": str(near_text.id) if near_text else None,
                "near_image_group": str(near_img.id) if near_img else None,
            }
    except Exception as exc:
        return await _handle_terminal_job_failure(ctx, "extract_and_embed_job", asset_id, exc)


async def _detect_expiry_safely(db: AsyncSession, asset: Asset, *, lock_held: bool = False) -> None:
    """Look for an expiry date in files that are read or fully worked; never fails the job."""
    if asset.work_level not in (WorkLevel.READ.value, WorkLevel.FULL.value):
        return
    try:
        await detect_expiry_for_asset(db, asset, lock_held=lock_held)
    except Exception:
        logger.warning("Expiry detection failed for asset %s; continuing", asset.id, exc_info=True)
        await db.rollback()


async def expire_proposals_job(ctx: dict) -> dict:
    """Open approvals older than PROPOSAL_EXPIRY_DAYS expire: status EXPIRED, nothing moves."""
    await _record_daily(ctx, "expire_proposals_job")
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=settings.proposal_expiry_days)
    async with AsyncSessionLocal() as db:
        rows = (
            await db.scalars(
                select(ActionProposal).where(
                    ActionProposal.status == ProposalStatus.PROPOSED,
                    ActionProposal.created_at < cutoff,
                )
            )
        ).all()
        for row in rows:
            row.status = ProposalStatus.EXPIRED
            row.decided_at = now
        await db.commit()
    return {"expired": len(rows)}


DAILY_JOB_MINUTE = {
    "reconcile_all_roots_job": 3 * 60,
    "expire_proposals_job": 4 * 60 + 15,
    "duplicate_sweep_job": 2 * 60 + 30,
    "retention_cleanup_job": 5 * 60 + 10,
    "expiry_reminder_job": 8 * 60,
}


def daily_jobs_due(now_local: datetime, last_ran: dict[str, datetime | None]) -> list[str]:
    """Daily jobs whose time has passed today and that did not run in the last 20 hours."""
    due: list[str] = []
    for name, minute in DAILY_JOB_MINUTE.items():
        scheduled = now_local.replace(
            hour=minute // 60, minute=minute % 60, second=0, microsecond=0
        )
        if now_local < scheduled:
            continue
        last = last_ran.get(name)
        if last is None or now_local - last.astimezone(now_local.tzinfo) >= timedelta(hours=20):
            due.append(name)
    return due


async def _record_daily(ctx: dict, name: str) -> None:
    if ctx.get("redis"):
        await ctx["redis"].set(f"solid_engine:daily_ran:{name}", datetime.now(UTC).isoformat())


async def note_database_job(ctx: dict) -> dict:
    """Keep the note of which database runs fresh, for a start that finds its folder gone."""
    from app.services import lost_database

    await asyncio.to_thread(lost_database.remember)
    return {"status": "ok"}


async def catch_up_daily_jobs_job(ctx: dict) -> dict:
    """A PC that was off at 03:00 runs the missed daily jobs once it is on (checked hourly)."""
    now_local = datetime.now().astimezone()
    last_ran: dict[str, datetime | None] = {}
    for name in DAILY_JOB_MINUTE:
        raw = await ctx["redis"].get(f"solid_engine:daily_ran:{name}")
        if isinstance(raw, bytes):  # the queue's own connection answers in bytes
            raw = raw.decode()
        last_ran[name] = datetime.fromisoformat(raw) if raw else None
    due = daily_jobs_due(now_local, last_ran)
    for name in due:
        await ctx["redis"].enqueue_job(name)
    return {"enqueued": due}


RETENTION_STEPS = {
    "incidents_deleted": delete_old_incidents,
    "usage_rows_summarised": summarise_old_usage,
    "thumbnails_deleted": delete_orphan_thumbnails,
    "checkpoints_deleted": delete_finished_checkpoints,
    "activity_entries_deleted": activity.delete_old_activity,
}


async def retention_cleanup_job(ctx: dict) -> dict:
    """Nightly cleanup of the app's own history (never user files). A failed step does not stop the rest."""
    await _record_daily(ctx, "retention_cleanup_job")
    done: dict[str, int] = {}
    for name, step in RETENTION_STEPS.items():
        try:
            async with AsyncSessionLocal() as db:
                done[name] = await step(db)
        except Exception as exc:
            await record_incident(
                service="worker",
                severity=IncidentSeverity.WARNING,
                error_code="RETENTION_CLEANUP_FAILED",
                message=f"Nightly cleanup step '{name}' failed; it runs again tomorrow.",
                exc=exc,
            )
    return done


STALE_LIMIT = 200
STALE_KEY = "solid_engine:stale_requeued:{}"


async def _stale_files(db: AsyncSession, waiting: set[str]) -> list[uuid.UUID]:
    """Files whose sorting was owed long ago and has no job left: it was lost or never ended.

    Only files in INDEXED in a folder that is sorted ("full") today: the folder's level is worked
    out now, because a file in a "read" folder rests in INDEXED, whatever its stored work_level
    says. A NEW file is only waiting to be read, however long: the reading job takes every one.
    """
    cutoff = datetime.now(UTC) - timedelta(minutes=settings.stale_asset_minutes)
    query = (
        select(Asset.id, Asset.full_path, Asset.size_bytes, Asset.root_id)
        .where(
            Asset.status == AssetStatus.INDEXED,
            # Files owed a sort since Sorting was off are the catch-up's work, not stuck.
            ~Asset.skipped_steps.has_any(array(["sorting", CLOUD_SEND_MARK])),
            Asset.updated_at < cutoff,
            or_(Asset.work_level.is_(None), Asset.work_level != WorkLevel.LIST.value),
            or_(
                Asset.text_source.is_(None),
                ~Asset.text_source.in_(["waiting_ocr", "waiting_transcript"]),
            ),
        )
        .order_by(Asset.id)
        .limit(STALE_LIMIT)
    )
    roots = {r.id: r for r in await db.scalars(select(WatchedRoot))}
    found: list[uuid.UUID] = []
    last_id = None
    while len(found) < STALE_LIMIT:  # walk on, so waiting files do not crowd out lost ones
        page = query if last_id is None else query.where(Asset.id > last_id)
        rows = (await db.execute(page)).all()
        for asset_id, full_path, size, root_id in rows:
            root = roots.get(root_id)
            if root is None or str(asset_id) in waiting:
                continue
            path = Path(full_path)
            if file_level(root_folder_level(root, path.parent), path, size) == WorkLevel.FULL:
                found.append(asset_id)
        if len(rows) < STALE_LIMIT:
            break
        last_id = rows[-1][0]
    return found[:STALE_LIMIT]


async def stale_asset_sweep_job(ctx: dict) -> dict:
    """Queue a lost sort again once; if it is lost again, mark ERROR with one incident.

    Waiting is not being stuck: a file waiting to be read, or with a job in the queue (waiting
    or running), is left alone however long it takes. What is queued here waits for the same
    pause, busy, battery and schedule checks as reading.
    """
    nothing = {"requeued": 0, "failed": 0}
    redis = ctx["redis"]
    async with AsyncSessionLocal() as db:
        if (await load_settings(db)).paused:  # everything waits: nothing is stuck
            return nothing
        if "sorting" in await off_modules(db):
            return nothing  # an indexed file is not stuck: it waits
    waiting = await job_queue.waiting_arguments(redis, "classify_asset_job")
    async with AsyncSessionLocal() as db:
        rows = await _stale_files(db, waiting)
    if not rows or await _heavy_blocked(ctx):
        return nothing

    requeued = failed = 0
    for asset_id in rows:
        if await redis.set(STALE_KEY.format(asset_id), "1", nx=True, ex=86400):
            await redis.enqueue_job("classify_asset_job", str(asset_id))
            requeued += 1
            continue
        await _set_aside(asset_id, "Sorting did not finish after a second try.")
        failed += 1
    return {"requeued": requeued, "failed": failed}


@_only_when_on("expiry-dates")
async def expiry_reminder_job(ctx: dict) -> dict:
    await _record_daily(ctx, "expiry_reminder_job")
    """Daily: publish an event for each tracked date that reached a reminder step."""
    async with AsyncSessionLocal() as db:
        sent = await run_expiry_reminders(db)
    return {"status": "ok", "sent": sent}


def _vector_text(asset: Asset, text: str) -> str:
    return f"Filename: {asset.filename}\nPath: {asset.full_path}\n\n{text[:6000]}"


async def store_text(db: AsyncSession, asset: Asset, full_text: str, chunks: list) -> None:
    """Save a file's text, its search chunks and (when a search model exists) their vectors."""
    model, vectors = await embed([_vector_text(asset, full_text)])
    asset.extracted_text_preview = full_text[:4000] if full_text else None
    asset.embedding, asset.embedding_model = (vectors[0], model) if vectors else (None, None)

    chunks_to_store = (
        chunks[:STORED_CHUNKS]
        if chunks
        else (chunk_plain_text(full_text)[:STORED_CHUNKS] if full_text else [])
    )
    # The vectors first: a long file can take a minute, and no old passage row waits for it.
    chunk_model, chunk_vecs = await embed([c.content for c in chunks_to_store])
    # Passages of an earlier version of the file never stay: what may be sent is judged by
    # the reading of the file as it is now.
    await db.execute(delete(AssetChunk).where(AssetChunk.asset_id == asset.id))
    if chunks_to_store:
        for idx, chunk in enumerate(chunks_to_store):
            db.add(
                AssetChunk(
                    asset_id=asset.id,
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    heading=chunk.heading,
                    content=chunk.content,
                    embedding=chunk_vecs[idx] if idx < len(chunk_vecs) else None,
                    embedding_model=chunk_model if idx < len(chunk_vecs) else None,
                )
            )


async def _picture_hash(asset: Asset) -> str | None:
    """For a picture, the hash of the file as it is now; kept with the text read from it."""
    if (asset.ext or "").lower() not in IMAGE_EXTENSIONS:
        return None
    return await asyncio.to_thread(compute_sha256, asset.full_path)


async def _heavy_blocked(ctx: dict) -> str | None:
    """None when heavy background work may run now; otherwise the reason it must wait."""
    if ctx.get("redis") and await is_gpu_queue_paused(ctx["redis"]):
        return "gpu_queue_paused"
    async with AsyncSessionLocal() as db:
        return await check_guard(db)


_refreshing = asyncio.Lock()
REFRESH_BUDGET_SECONDS = 4 * 60
REFRESH_PASSAGES = 400  # the most passages given vectors before the clock is looked at again


async def refresh_search_index_job(ctx: dict, batch: int = 20) -> dict:
    """Give files indexed by another model (or by none) vectors of the active model.

    Runs every 5 minutes for at most 4: after a new computer or a newly installed search model,
    the whole library becomes searchable by meaning in the background. Text and chunks are
    reused as stored; only the vectors change.
    """
    if _refreshing.locked():
        return {"status": "skipped", "reason": "already_running"}
    async with AsyncSessionLocal() as db:
        await apply_overrides_to_process(db)
    model = await asyncio.to_thread(active_model)
    if model is None:
        return {"status": "skipped", "reason": "no_search_model"}
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    done, started = 0, time.monotonic()
    async with _refreshing, heavy_lock:
        while time.monotonic() - started < REFRESH_BUDGET_SECONDS:
            if done and await _heavy_blocked(ctx):
                break
            async with AsyncSessionLocal() as db:
                assets = (
                    await db.scalars(
                        select(Asset)
                        .where(
                            Asset.embedding_model.is_distinct_from(model),
                            # Files waiting to be read get vectors when read; listed ones none.
                            Asset.status.not_in([*GONE_STATUSES, AssetStatus.NEW]),
                            Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
                        )
                        .order_by(Asset.created_at.asc())
                        .limit(batch)
                    )
                ).all()
                if not assets:
                    break
                used, vectors = await embed(
                    [_vector_text(a, a.extracted_text_preview or "") for a in assets]
                )
                if used != model or len(vectors) != len(assets):
                    break  # the model changed or failed: try again next run
                gone = await gone_meanwhile(db, [a.id for a in assets])
                chunks = (
                    await db.scalars(
                        select(AssetChunk)
                        .where(
                            AssetChunk.asset_id.in_([a.id for a in assets if a.id not in gone]),
                            AssetChunk.embedding_model.is_distinct_from(model),
                        )
                        .limit(REFRESH_PASSAGES)
                    )
                ).all()
                if chunks:
                    used, chunk_vecs = await embed([c.content for c in chunks])
                    if used != model or len(chunk_vecs) != len(chunks):
                        await db.rollback()
                        break
                    for chunk, vector in zip(chunks, chunk_vecs, strict=True):
                        chunk.embedding, chunk.embedding_model = vector, model
                # A long file is done in several passes: it gets its own vector with the last.
                unfinished = set(
                    await db.scalars(
                        select(AssetChunk.asset_id).where(
                            AssetChunk.asset_id.in_([a.id for a in assets]),
                            AssetChunk.embedding_model.is_distinct_from(model),
                        )
                    )
                )
                for asset, vector in zip(assets, vectors, strict=True):
                    if asset.id not in gone and asset.id not in unfinished:
                        asset.embedding, asset.embedding_model = vector, model
                await db.commit()
                done += len(assets) - len(unfinished)
        gpu_manager.maybe_evict_idle()
    if done:
        await publish_event(
            "SEARCH_INDEX_UPDATED",
            f"{done} file(s) made searchable by meaning",
            f"Search model: {model}",
        )
    return {"status": "ok", "updated": done, "model": model}


_sweeping = asyncio.Lock()


@_only_when_on("rules")
async def rule_suggestions_job(ctx: dict) -> dict:
    """Suggest rules from filed files, and check the waiting ones against every file."""
    async with AsyncSessionLocal() as db:
        waiting = await suggest_and_check(db)
    return {"status": "ok", "waiting": waiting}


@_only_when_on("duplicates")
async def duplicate_sweep_job(ctx: dict) -> dict:
    await _record_daily(ctx, "duplicate_sweep_job")
    """Nightly catch-up: find similar text and photos among files read before a better method.

    Works through the library oldest first in batches of 200 (a Redis position survives
    restarts), stops when the computer gets busy or after 4 minutes; a changed search model
    starts it over. Quiet: no events, only the groups it finds appear on the Duplicates page.
    """
    if _sweeping.locked():
        return {"status": "skipped", "reason": "already_running"}
    if not ctx.get("redis"):
        return {"status": "skipped", "reason": "no_redis"}
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    async with AsyncSessionLocal() as db:
        await apply_overrides_to_process(db)
    model = await asyncio.to_thread(active_model)
    async with _sweeping, heavy_lock:
        return await run_duplicate_sweep(
            ctx["redis"], model=model, blocked=lambda: _heavy_blocked(ctx)
        )


CATCH_UP_BATCH = 10  # sorts queued per run: each can cost a cloud call
CATCH_UP_BUDGET_SECONDS = 4 * 60  # the time a run gives to work done on this computer


_catching_up = asyncio.Lock()


async def _left_out(
    *marks: str,
    statuses: tuple[AssetStatus, ...] | None = None,
    skip: set[uuid.UUID] | None = None,
    limit: int | None = None,
) -> list[uuid.UUID]:
    """A small batch of files still waiting for a step with one of these marks."""
    gone = [AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED]
    query = select(Asset.id).where(
        Asset.skipped_steps.has_any(array(list(marks))), Asset.status.not_in(gone)
    )
    if statuses is not None:
        query = query.where(Asset.status.in_(statuses))
    if skip:
        query = query.where(Asset.id.not_in(skip))
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(
            query.order_by(Asset.updated_at, Asset.id).limit(limit or CATCH_UP_BATCH)
        )
        return list(rows.all())


async def _work_through(
    ctx: dict,
    module: str,
    step: Callable[[AsyncSession, Asset], Awaitable[bool]],
    *,
    until: float,
    statuses: tuple[AssetStatus, ...] | None = None,
) -> int:
    """Run one step on every file owed it, until the time is up or the computer is needed.

    A step that returns False could not be done now: the file keeps its mark and the next one
    is taken, so files that cannot be reached do not block the rest.
    """
    done, tried = 0, set[uuid.UUID]()
    while ids := await _left_out(module, statuses=statuses, skip=tried):
        for asset_id in ids:
            if time.monotonic() >= until or (tried and await _heavy_blocked(ctx)):
                return done
            tried.add(asset_id)
            async with AsyncSessionLocal() as db:
                asset = await db.get(Asset, asset_id)
                if asset is not None and await step(db, asset):
                    done += 1
    return done


async def _expiry_step(db: AsyncSession, asset: Asset) -> bool:
    await _detect_expiry_safely(db, asset)  # the same step, privacy rules and spend cap
    await db.refresh(asset)
    clear_skipped(asset, "expiry-dates")
    await db.commit()
    return True


async def _catch_up_expiry(ctx: dict, until: float) -> int:
    return await _work_through(ctx, "expiry-dates", _expiry_step, until=until)


async def _duplicates_step(db: AsyncSession, asset: Asset) -> bool:
    """Compare what the scan and the read left out: exact copies, then similar text and photos."""
    if not await _file_here(db, asset):
        return False  # e.g. its drive is unplugged: nothing can be compared yet
    asset_id = asset.id
    try:
        await detect_exact_duplicates(db, asset)
        if asset.extracted_text_preview:
            await detect_near_text_duplicates(db, asset)
        if asset.perceptual_hash:
            await detect_near_image_duplicates(db, asset)
    except Exception:  # like the sweep: one file never holds up the rest
        logger.warning("Could not compare %s", asset_id, exc_info=True)
        await db.rollback()
    await db.refresh(asset)
    clear_skipped(asset, "duplicates")
    await db.commit()
    return True


async def _catch_up_duplicates(ctx: dict, until: float) -> int:
    if heavy_lock.locked():
        return 0  # other heavy work runs: next time
    async with heavy_lock:  # a file in another status keeps its mark until it can be compared
        return await _work_through(
            ctx,
            "duplicates",
            _duplicates_step,
            until=until,
            statuses=tuple(ACTIVE_DEDUP_STATUSES),
        )


async def _catch_up_sorting(ctx: dict, until: float) -> int:
    """Queue the files owed a sort: read while Sorting was off, or an approved cloud send.

    A few each run, so switching on does not flood the queue or the day's cloud spend. A file
    linked meanwhile needs no sort, unless its cloud send was approved (linking it by hand
    takes that mark away). A new or failed one keeps its mark: reading decides again.
    An approved send keeps its mark until its job has run, so a lost job is queued again.
    """
    if not ctx.get("redis"):
        return 0
    queued = 0
    ready = (AssetStatus.INDEXED, AssetStatus.INBOX, AssetStatus.LINKED)
    for asset_id in await _left_out("sorting", CLOUD_SEND_MARK, statuses=ready):
        async with AsyncSessionLocal() as db:
            asset = await db.get(Asset, asset_id)
            root = await db.get(WatchedRoot, asset.root_id) if asset else None
            if asset is None or root is None:
                continue
            path = Path(asset.full_path)
            level = file_level(root_folder_level(root, path.parent), path, asset.size_bytes)
            # The folder may have been set to read only since.
            send = CLOUD_SEND_MARK in asset.skipped_steps
            if (send or asset.status != AssetStatus.LINKED) and level == WorkLevel.FULL:
                await ctx["redis"].delete(STALE_KEY.format(asset_id))
                once = {"_job_id": job_queue.owed_sort_id(asset_id)} if send else {}
                await ctx["redis"].enqueue_job("classify_asset_job", str(asset_id), **once)
                queued += 1
            clear_skipped(asset, "sorting")  # also restarts the stale sweep's clock
            if level != WorkLevel.FULL:
                clear_skipped(asset, CLOUD_SEND_MARK)
            await db.commit()
    return queued + await _sort_again_after_outage(ctx)


CLOUD_AGAIN_KEY = "solid_engine:cloud_again"  # stands for an hour after a try
CLOUD_AGAIN_STATE = "cloud_again_tries"  # AppSetting: the last try, and each file's tries
CLOUD_AGAIN_BATCH = 5
CLOUD_AGAIN_GIVE_UP = 3  # failures while the cloud answered: the fault is the file's
CLOUD_AGAIN_EVERY = 3600  # seconds between single tries while nothing answers


def _clock() -> float:
    return time.time()


async def _judge_last_try(last: dict, tries: dict, answered_at: float) -> None:
    """A tried file that still has its mark failed. It counts against the file only when the
    cloud is known to work: it answered during this try, or this file was tried alone and the
    cloud has answered since its first try. So neither an outage nor the daily limit uses up
    a try."""
    alone = len(last["ids"]) == 1
    async with AsyncSessionLocal() as db:
        for said in last["ids"]:
            asset = await db.get(Asset, uuid.UUID(said))
            if asset is None or CLOUD_AGAIN_MARK not in asset.skipped_steps:
                tries.pop(said, None)
                continue
            if CLOUD_LIMIT_MARK in asset.skipped_steps:
                continue  # the daily limit stopped it
            one = tries.setdefault(said, {})
            if answered_at >= last["at"] or (alone and answered_at >= one.get("first", math.inf)):
                one["failed"] = one.get("failed", 0) + 1
                if one["failed"] >= CLOUD_AGAIN_GIVE_UP:
                    clear_skipped(asset, CLOUD_AGAIN_MARK)  # it keeps the app's own answer
                    tries.pop(said)
        await db.commit()


async def _keep_tries(last: dict, tries: dict) -> None:
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=CLOUD_AGAIN_STATE, value={"last": last, "tries": tries}))
        await db.commit()


async def _sort_again_after_outage(ctx: dict) -> int:
    """Files the app sorted by itself because the cloud AI did not answer, while the owner has
    not sorted or answered them. One tries first, at most hourly; once the cloud has answered
    again, a few follow each run. A file that was tried goes to the back. The job itself asks
    the privacy gate and the daily limit again."""
    if not (settings.anthropic_api_key or settings.deepseek_api_key):
        return 0
    waiting = await _left_out(CLOUD_AGAIN_MARK, statuses=(AssetStatus.INBOX,), limit=500)
    if not waiting:
        return 0
    redis, now = ctx["redis"], _clock()
    async with AsyncSessionLocal() as db:
        kept = await db.get(AppSetting, CLOUD_AGAIN_STATE)
        answered = await db.get(AppSetting, CLOUD_ANSWERED_KEY)
    state = dict(kept.value) if kept is not None else {}
    last, tries = state.get("last"), dict(state.get("tries", {}))
    answered_at = float(answered.value) if answered is not None else 0.0
    batch = 1
    if last:
        if await job_queue.waiting_arguments(redis, "classify_asset_job") & set(last["ids"]):
            return 0  # still at work
        if not last.get("judged"):
            await _judge_last_try(last, tries, answered_at)
            last = {**last, "judged": True}
            await _keep_tries(last, tries)
        if answered_at >= last["at"]:
            batch = CLOUD_AGAIN_BATCH
        elif await redis.get(CLOUD_AGAIN_KEY) and now - last["at"] < CLOUD_AGAIN_EVERY:
            return 0  # no answer yet
    if batch == 1:  # a file that failed alone is not asked about hourly for ever
        waiting = [i for i in waiting if tries.get(str(i), {}).get("not_before", 0) <= now]
    waiting = sorted(waiting, key=lambda i: tries.get(str(i), {}).get("tried", 0))
    queued: list[str] = []
    for asset_id in waiting:
        if len(queued) == batch:
            break
        async with AsyncSessionLocal() as db:
            asset = await db.get(Asset, asset_id)
            root = await db.get(WatchedRoot, asset.root_id) if asset else None
            if asset is None or root is None or CLOUD_AGAIN_MARK not in asset.skipped_steps:
                continue
            path = Path(asset.full_path)
            level = file_level(root_folder_level(root, path.parent), path, asset.size_bytes)
            # A question about sending it is not an answer about where it belongs.
            answered_by_owner = await db.scalar(
                select(ActionProposal.id)
                .where(
                    ActionProposal.asset_id == asset.id,
                    ActionProposal.action_type != ProposalActionType.CLOUD_SEND,
                )
                .limit(1)
            ) or await db.scalar(
                select(AssetLink.id).where(AssetLink.asset_id == asset.id).limit(1)
            )
            if answered_by_owner or level != WorkLevel.FULL:
                clear_skipped(asset, CLOUD_AGAIN_MARK)
                await db.commit()
                continue
        one = tries.setdefault(str(asset_id), {})
        one["tried"] = one.get("tried", 0) + 1
        one.setdefault("first", now)
        one["not_before"] = now + CLOUD_AGAIN_EVERY * min(2 ** (one["tried"] - 1), 24)
        await redis.enqueue_job("classify_asset_job", str(asset_id))
        queued.append(str(asset_id))
    if queued:
        await _keep_tries({"ids": queued, "at": now}, tries)
        await redis.set(CLOUD_AGAIN_KEY, "1", ex=CLOUD_AGAIN_EVERY)
    return len(queued)


CATCH_UP_STEPS = {
    "expiry-dates": _catch_up_expiry,
    "duplicates": _catch_up_duplicates,
    "sorting": _catch_up_sorting,
}


async def catch_up_skipped_steps_job(ctx: dict) -> dict:
    """Do what was left out while a module was off (every 5 minutes).

    Waits like all heavy background work and stops after a few minutes, so switching a module on
    after weeks does not flood the computer.
    """
    if _catching_up.locked():
        return {"status": "skipped", "reason": "already_running"}
    async with _catching_up:  # two runs would take the same files, and could pay twice
        off = await _switched_off()
        if off is None:
            return {"status": "waiting", "reason": "module_state_unreadable"}
        if reason := await _heavy_blocked(ctx):
            return {"status": "waiting", "reason": reason}
        async with AsyncSessionLocal() as db:
            await apply_overrides_to_process(db)
        # One budget for the run: the first step has half, the next has what is left of it.
        started, half = time.monotonic(), CATCH_UP_BUDGET_SECONDS / 2
        done = {}
        for turn, (module, step) in enumerate(CATCH_UP_STEPS.items()):
            if module not in off:
                until = started + (half if turn == 0 else CATCH_UP_BUDGET_SECONDS)
                done[module] = await step(ctx, until)
    return {"status": "ok", "done": done}


async def _read_whole_file(asset: Asset, *, quick: bool = False) -> ReadResult | None:
    """A failure here never fails the job: without a result, nothing of the file is sent.

    A quick reading leaves pages that are pictures for later: the file is then read again.
    """
    try:
        found = await read_result.read_and_keep(asset, pages=not quick)
        if quick and found and any(s.reason == Reason.NEEDS_OCR for s in found.skipped):
            asset.reader_version = None
        return found
    except Exception:
        logger.warning("The whole-file reading of asset %s failed", asset.id, exc_info=True)
        return None


async def _keep_new_text(db: AsyncSession, asset: Asset, whole: ReadResult) -> None:
    """Make newly read text searchable for a file indexed earlier: pages read from their
    picture, all of an Office file, email or web page, and the later parts of a long file.

    So does a file that kept as many passages as an earlier version kept at most.
    Text another reader made of the whole scan is left as it is. The change time stays.
    """
    ext = (asset.ext or "").lower()
    by_reader = ext in READER_TEXT_EXTENSIONS
    # A file that now reads as empty loses its old passages too.
    pieces = await db.scalar(
        select(func.count()).select_from(AssetChunk).where(AssetChunk.asset_id == asset.id)
    )
    cut = (pieces or 0) >= EARLIER_STORED_CHUNKS  # it may go on past what was kept
    wanted = whole.read_by or by_reader or cut or len(whole.text) > EARLIER_TEXT_CHARS
    if not wanted or not (whole.text or (by_reader and whole.text_complete)):
        return
    if asset.text_source not in (None, SOURCE_FILE, SOURCE_WAITING):
        # A scan read now in full by the same reader: its passages were cut off, or they
        # do not say which page they are from.
        same = whole.read_by == asset.text_source and whole.text_complete
        if not (same and (cut or ext == ".pdf")):
            return
    if by_reader:
        chunks = chunks_from_reading(whole)
    elif ext == ".pdf":
        chunks = chunk_pdf_pages([(s.number, s.text) for s in whole.sections if s.number])
    elif ext in (".md", ".markdown"):
        chunks = chunk_markdown_text(whole.text)
    else:
        chunks = []
    source = whole.read_by if asset.text_source == SOURCE_WAITING else asset.text_source
    with db.no_autoflush:  # a flush of the changed row would move its change time
        await store_text(db, asset, whole.text, chunks)
        await record_without_a_change(
            db,
            asset,
            extracted_text_preview=asset.extracted_text_preview,
            embedding=asset.embedding,
            embedding_model=asset.embedding_model,
            text_source=source,
        )


async def read_waiting_files_job(ctx: dict, max_assets: int = 25) -> dict:
    """Read scans that arrived before this computer had a reader (runs every 10 minutes).

    Only the text changes: the file keeps its status, links and Inbox place.
    """
    if not await asyncio.to_thread(can_read_scans):
        return {"status": "skipped", "reason": "no_reader"}
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    read = 0
    async with heavy_lock, AsyncSessionLocal() as db:
        waiting = (
            await db.scalars(
                select(Asset)
                .where(
                    Asset.text_source == SOURCE_WAITING,
                    Asset.status.not_in(GONE_STATUSES),
                )
                .order_by(Asset.created_at.asc())
                .limit(max_assets)
            )
        ).all()
        for asset_id in await _tried_last(ctx, [a.id for a in waiting]):
            asset = await db.get(Asset, asset_id)
            if asset is None or not await _file_here(db, asset):
                continue
            if await _reading_never_ends(ctx, asset_id):
                await _not_again(db, asset_id, SOURCE_FAILED)
                continue
            read_from = await _picture_hash(asset)
            path = asset.full_path
            outcome = await _counted(ctx, asset_id, functools.partial(read_scanned, path))
            # A reader is here now, so the pages may be readable for the cloud check too.
            await read_result.read_again(db, asset, download=False)
            if await gone_meanwhile(db, [asset_id]):
                await db.rollback()
                continue
            asset.text_source = outcome.source
            if outcome.private:  # also from a page too badly read to keep
                asset.private_found = True
            if outcome.text:
                await store_text(db, asset, outcome.text, chunk_pdf_pages(list(outcome.pages)))
                unchanged = read_from == await _picture_hash(asset)
                asset.text_sha256 = read_from if unchanged else None
                read += 1
            await db.commit()
    if read:
        await publish_event(
            "FILES_READ", f"Read {read} waiting scan(s)", "Their text is now searchable."
        )
    return {"status": "ok", "checked": len(waiting), "read": read}


_transcribing = asyncio.Lock()
TRANSCRIBE_BUDGET_SECONDS = 20 * 60
TRANSCRIBE_LOOK = 20  # how many waiting recordings the order is chosen from


async def transcribe_waiting_files_job(ctx: dict) -> dict:
    """Transcribe waiting audio and video, oldest first, one file at a time (every 5 minutes).

    Stops starting new files after 20 minutes so the job ends within its time limit; the next
    run continues. Only the text changes: status, links and Inbox place stay as they are.
    """
    if _transcribing.locked():
        return {"status": "skipped", "reason": "already_running"}
    if not await asyncio.to_thread(transcriber_ready):
        return {"status": "skipped", "reason": "no_transcriber"}
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    done, tried, started, unreachable = 0, 0, time.monotonic(), set[uuid.UUID]()
    async with _transcribing, heavy_lock:
        while time.monotonic() - started < TRANSCRIBE_BUDGET_SECONDS:
            if tried and await _heavy_blocked(ctx):
                break
            tried += 1
            async with AsyncSessionLocal() as db:
                await apply_overrides_to_process(db)
                queued = await db.scalars(
                    select(Asset.id)
                    .where(
                        Asset.text_source == WAITING_TRANSCRIPT,
                        Asset.status.not_in(GONE_STATUSES),
                        Asset.id.not_in(unreachable),
                    )
                    .order_by(Asset.created_at.asc())
                    .limit(TRANSCRIBE_LOOK)
                )
                ids = await _tried_last(ctx, list(queued))
                asset = await db.get(Asset, ids[0]) if ids else None
                if asset is None:
                    break
                if not await _file_here(db, asset):
                    unreachable.add(asset.id)  # e.g. a drive is unplugged: try again next run
                    continue
                if await _reading_never_ends(ctx, asset.id):
                    await _not_again(db, asset.id, TRANSCRIPT_FAILED)
                    continue
                path = asset.full_path
                outcome = await _counted(ctx, asset.id, functools.partial(transcribe, path))
                if outcome.source == WAITING_TRANSCRIPT:
                    break  # the transcriber went away (Local AI switched off)
                if await gone_meanwhile(db, [asset.id]):
                    await db.rollback()
                    continue
                asset.text_source = outcome.source
                if outcome.text:
                    # The whole transcript, also what is not kept. Never cleared here.
                    if is_text_sensitive(outcome.text):
                        asset.private_found = True
                    await store_text(db, asset, outcome.text, [])
                    done += 1
                await db.commit()
                await publish_event(
                    "FILE_TRANSCRIBED",
                    f"Transcribed {asset.filename}"
                    if outcome.text
                    else f"No speech in {asset.filename}",
                    asset.full_path,
                    severity="success" if outcome.text else "info",
                    payload={"asset_id": str(asset.id)},
                )
        gpu_manager.maybe_evict_idle()
    return {"status": "ok", "transcribed": done}


GONE_STATUSES = (AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED)


async def _folder_is_sorted(db: AsyncSession, asset: Asset) -> bool:
    """Whether the file's folder is set to AI sorting today."""
    root = await db.get(WatchedRoot, asset.root_id)
    if root is None:
        return False
    path = Path(asset.full_path)
    level = file_level(root_folder_level(root, path.parent), path, asset.size_bytes)
    return level == WorkLevel.FULL


async def _sort_no_longer_wanted(asset_id: str) -> tuple[str | None, bool]:
    """What changed while the job waited, and whether a cloud send is owed to this file."""
    asset_uuid = parse_uuid_safe(asset_id)
    if asset_uuid is None:
        return None, False
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_uuid)
        if asset is None:
            return None, False
        owed = CLOUD_SEND_MARK in (asset.skipped_steps or [])
        if asset.status in GONE_STATUSES:
            return "file_gone", owed  # the mark stays: it is owed again if the file returns
        if asset.status == AssetStatus.NEW:
            return "not_read_yet", owed  # reading it queues the sort
        if not await _folder_is_sorted(db, asset):
            if owed:
                clear_skipped(asset, CLOUD_SEND_MARK)
                await db.commit()
            return "folder_not_sorted", False
        return None, owed


async def _owed_sort_done(asset_id: str) -> None:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        if asset is not None:
            clear_skipped(asset, CLOUD_SEND_MARK)
            clear_skipped(asset, "sorting")
            await db.commit()


@_only_when_on("sorting", mark_file=True)
async def classify_asset_job(ctx: dict, asset_id: str) -> dict:
    """Run the LangGraph privacy-aware DeepSeek/Claude classification & HITL proposal workflow."""
    try:
        async with AsyncSessionLocal() as db:
            await apply_overrides_to_process(db)
            paused = (await load_settings(db)).paused
        stop, owed = await _sort_no_longer_wanted(asset_id)
        if stop:
            return {"status": "skipped", "reason": stop, "asset_id": asset_id}
        if paused:
            # "Pause everything" also stops AI sorting: try again in 10 minutes (not a retry).
            # An owed send is left to the catch-up, so it is never queued twice.
            if ctx.get("redis") and not owed:
                # Due at the next tenth minute, under one name for that minute: however many
                # sorts of this file were waiting, one is left.
                due = (int(time.time()) // 600 + 1) * 600
                await ctx["redis"].enqueue_job(
                    "classify_asset_job",
                    asset_id,
                    _job_id=f"sort-paused:{asset_id}:{due}",
                    _defer_until=datetime.fromtimestamp(due, UTC),
                )
            return {"status": "deferred", "reason": "paused", "asset_id": asset_id}
        result = await run_file_workflow(asset_id)
        if owed and not result.get("read_again"):
            await _owed_sort_done(asset_id)
        return {
            "status": result.get("final_status", "completed"),
            "asset_id": asset_id,
            "proposal_id": result.get("proposal_id"),
        }
    except Exception as exc:
        return await _handle_terminal_job_failure(ctx, "classify_asset_job", asset_id, exc)


async def handle_deleted_path_job(ctx: dict, root_id: str, file_path: str) -> dict:
    path = Path(file_path)
    if openable_path(path).exists():
        return {"status": "still_exists"}

    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, uuid.UUID(root_id))
        if root and not await _folder_is_here(root):  # a drive pulled out deletes nothing
            return {"status": "ignored", "reason": "root_not_here"}
        # One statement, so a rename recorded at the same moment is never overwritten.
        asset_id = await db.scalar(
            update(Asset)
            .where(
                Asset.root_id == uuid.UUID(root_id),
                Asset.full_path == str(path.resolve()),
                Asset.status.not_in(
                    [AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED]
                ),
            )
            .values(
                status_before_missing=Asset.status,
                status=AssetStatus.MISSING,
                missing_since=datetime.now(UTC),
            )
            .returning(Asset.id)
        )
        await db.commit()
        if asset_id is None:
            return {"status": "ignored"}
        return {"status": "marked_missing", "asset_id": str(asset_id)}


async def reconcile_root_job(ctx: dict, root_id: str) -> dict:
    """Reconcile a single WatchedRoot asynchronously in the ARQ worker."""
    root_uuid = parse_uuid_safe(root_id)
    if root_uuid is None:
        return {"status": "not_found", "root_id": root_id}
    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, root_uuid)
        if not root:
            return {"status": "not_found", "root_id": root_id}
        stats = await reconcile_root(db, root)
    if ctx.get("redis"):  # what was just found is read now, not at the next timed run
        await ctx["redis"].enqueue_job("read_new_files_job")
    return {"status": "completed", "root_id": root_id, "stats": stats}


async def reconcile_all_roots_job(ctx: dict) -> dict:
    """The nightly scan: the folder scanned longest ago first, each on its own.

    When time ends, or a folder fails, the rest is scanned by the next run (the hourly catch-up),
    and the night counts as done only when every folder was.
    """
    async with AsyncSessionLocal() as db:
        if (await load_settings(db)).paused:
            return {"status": "skipped", "reason": "paused"}
        roots = list(
            (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all()
        )
    since = _last_time_of_day(DAILY_JOB_MINUTE["reconcile_all_roots_job"])
    waiting: list[tuple[datetime, uuid.UUID, str]] = []
    for root in roots:
        done = await _scan_mark(ctx, "done", root.id)
        if done is not None and done >= since:
            continue
        began = await _scan_mark(ctx, "began", root.id)
        # A folder whose scan was cut off goes behind those that had no turn since.
        turns = [t for t in (root.last_reconciled_at, began) if t is not None]
        waiting.append((max(turns, default=datetime.min.replace(tzinfo=UTC)), root.id, root.name))
    summary: dict[str, dict] = {}
    started, left = time.monotonic(), 0
    for number, (_, root_id, name) in enumerate(sorted(waiting)):
        late = number and time.monotonic() - started > NIGHTLY_SCAN_BUDGET_SECONDS
        if late or stop_asked.is_set():
            left += len(waiting) - number
            break
        await _set_scan_mark(ctx, "began", root_id)
        try:
            async with AsyncSessionLocal() as db:
                folder = await db.get(WatchedRoot, root_id)
                if folder is None:
                    continue
                summary[name] = await reconcile_root(db, folder)
        except Exception as exc:  # one folder never keeps the others from being scanned
            logger.warning("The nightly scan of a folder failed: %s", type(exc).__name__)
            left += 1
            continue
        await _set_scan_mark(ctx, "done", root_id)
    if not left:
        await _record_daily(ctx, "reconcile_all_roots_job")
    totals: dict[str, int] = {}
    for found in summary.values():
        for what, count in found.items():
            totals[what] = totals.get(what, 0) + count
    # The summary is keyed by folder name, so only its numbers are written.
    logger.info("Reconciliation complete: %s folders, %s left, %s", len(summary), left, totals)
    return summary


NIGHTLY_SCAN_BUDGET_SECONDS = 10 * 60  # no new folder is begun after this
SCAN_MARK_KEY = "solid_engine:nightly_scan:{}:{}"


def _last_time_of_day(minute: int) -> datetime:
    """The latest time the clock here showed that minute of the day."""
    now = datetime.now().astimezone()
    at = now.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    return at if at <= now else at - timedelta(days=1)


async def _scan_mark(ctx: dict, what: str, root_id: uuid.UUID) -> datetime | None:
    if not ctx.get("redis"):
        return None
    raw = await ctx["redis"].get(SCAN_MARK_KEY.format(what, root_id))
    if isinstance(raw, bytes):
        raw = raw.decode()
    return datetime.fromisoformat(raw) if raw else None


async def _set_scan_mark(ctx: dict, what: str, root_id: uuid.UUID) -> None:
    if ctx.get("redis"):
        await ctx["redis"].set(SCAN_MARK_KEY.format(what, root_id), datetime.now(UTC).isoformat())


@_only_when_on("backups")
async def weekly_restic_check_job(ctx: dict) -> dict:
    """Verify restic repository integrity weekly (feature-gated when restic is configured)."""
    if not settings.restic_repository:
        return {"status": "skipped", "reason": "restic_repository_unset"}
    return await asyncio.to_thread(run_restic_check, read_data_subset="5%")


WORKLOAD_STATUS_KEY = "solid_engine:workload:last"
READ_BUDGET_SECONDS = 4 * 60
READ_BATCH = 25


async def _waiting_to_read(
    db: AsyncSession, tried: frozenset[uuid.UUID] = frozenset()
) -> list[uuid.UUID]:
    """Oldest files waiting to be read, from folders that are switched on and reachable."""
    roots = (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all()
    reachable = [r.id for r in roots if await asyncio.to_thread(Path(r.root_path).exists)]
    if not reachable:
        return []
    return list(
        (
            await db.scalars(
                select(Asset.id)
                .where(
                    Asset.status == AssetStatus.NEW,
                    Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
                    Asset.root_id.in_(reachable),
                    Asset.id.notin_(tried),
                )
                .order_by(Asset.created_at.asc())
                .limit(READ_BATCH)
            )
        ).all()
    )


async def _still_to_be_read(asset_id: uuid.UUID) -> bool:
    """False when another round read the file, or its folder was set to skip or list, after it
    was listed. Two rounds can list the same files, and reading one twice would sort it twice."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        root = await db.get(WatchedRoot, asset.root_id) if asset else None
        if asset is None or root is None or asset.status != AssetStatus.NEW:
            return False
        path = Path(asset.full_path)
        level = file_level(root_folder_level(root, path.parent), path, asset.size_bytes)
        if level in (WorkLevel.READ, WorkLevel.FULL):
            return True
        asset.work_level = WorkLevel.LIST.value  # kept as listed; nothing is read
        asset.status = AssetStatus.INDEXED
        await db.commit()
        return False


READ_BEGINS = 3  # times a reading may begin and never end before the file is set aside
BEGUN_KEY = "solid_engine:reading_begun:{}"
STOP_LOOK_SECONDS = 0.5


async def _reading_never_ends(ctx: dict, asset_id: uuid.UUID) -> bool:
    """Count that this file's reading begins. True, and the file is set aside, when it began
    READ_BEGINS times before and the worker never got to the end of it."""
    key = BEGUN_KEY.format(asset_id)
    try:
        begun = int(await ctx["redis"].incr(key))
        await ctx["redis"].expire(key, 7 * 86400)
    except Exception as exc:  # no count: read it
        logger.debug("Could not count the reading of %s: %s", asset_id, exc)
        return False
    if begun <= READ_BEGINS:
        return False
    await _set_aside(asset_id, f"Reading began {READ_BEGINS} times and never ended.")
    await _reading_ended(ctx, asset_id)  # a retry gets its tries again
    return True


async def _reading_ended(ctx: dict, asset_id: uuid.UUID) -> None:
    try:
        await ctx["redis"].delete(BEGUN_KEY.format(asset_id))
    except Exception as exc:
        logger.debug("Could not forget the reading of %s: %s", asset_id, exc)


async def _counted(ctx: dict, asset_id: uuid.UUID, work: Callable[[], Any]) -> Any:
    """Do one file's work, whose beginning was counted.

    A crash, a kill or the time limit leave it counted, so a file that never ends is set aside.
    A stop of the app is not the file's fault and is taken back.
    """
    taken_back = False

    async def take_back() -> None:
        nonlocal taken_back
        if taken_back:
            return
        taken_back = True
        try:
            await ctx["redis"].decr(BEGUN_KEY.format(asset_id))
        except Exception as exc:
            logger.debug("Could not take back the work on %s: %s", asset_id, exc)

    async def watch_for_a_stop() -> None:
        while not stop_asked.is_set():  # asked, not waited for: tests have a loop each
            await asyncio.sleep(STOP_LOOK_SECONDS)
        await take_back()  # at once: the worker is ended soon after

    watching = asyncio.create_task(watch_for_a_stop())
    try:
        result = await work()
    except asyncio.CancelledError:
        if stop_asked.is_set():
            await take_back()
        raise
    finally:
        watching.cancel()
    await _reading_ended(ctx, asset_id)
    return result


async def _read_counted(ctx: dict, file_ctx: dict, asset_id: uuid.UUID) -> dict:
    return await _counted(ctx, asset_id, lambda: extract_and_embed_job(file_ctx, str(asset_id)))


async def _tried_last(ctx: dict, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """The same files, those tried before without an end behind the others: work that never
    ended, and readings that ran out of time."""
    if not ids or not ctx.get("redis"):
        return ids
    try:
        counts = [
            (
                await ctx["redis"].get(BEGUN_KEY.format(i)),
                await ctx["redis"].get(SLOW_KEY.format(i)),
            )
            for i in ids
        ]
    except Exception as exc:  # no counts: the order stays
        logger.debug("Could not read which files were tried: %s", exc)
        return ids
    tried = {
        i: int(begun or 0) + int(slow or 0) for i, (begun, slow) in zip(ids, counts, strict=True)
    }
    return sorted(ids, key=lambda i: tried[i])


async def _set_aside(asset_id: uuid.UUID, what: str) -> None:
    """Mark a file whose work never ends as failed, with one alert."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        if asset is not None:
            asset.status = AssetStatus.ERROR
            await db.commit()
    await record_incident(
        service="worker",
        severity=IncidentSeverity.ERROR,
        error_code="STALE_ASSET",
        message=f"{what} Retry it from Health.",
        context={"asset_id": str(asset_id)},
    )


async def _not_again(db: AsyncSession, asset_id: uuid.UUID, source: str) -> None:
    """A file set aside also leaves the list of scans or recordings that wait."""
    await db.execute(update(Asset).where(Asset.id == asset_id).values(text_source=source))
    await db.commit()


async def _publish_status(ctx: dict, reason: str | None, waiting: int) -> None:
    """Remember the last decision so the Dashboard can say why work is waiting."""
    if ctx.get("redis"):
        try:
            payload = json.dumps(last_check_payload(reason, waiting))
            await ctx["redis"].set(WORKLOAD_STATUS_KEY, payload, ex=900)
        except Exception as exc:
            logger.debug("Could not store workload status: %s", exc)


_reading = asyncio.Lock()  # one reading run at a time

# A folder just added: its first documents are read even while the PC is in use, so that the
# first try does not look broken. Not while paused or on battery; no scans, speech or pictures.
FIRST_FILES = 200  # per folder
FIRST_FILE_BYTES = 20 * 1024 * 1024
FIRST_HOURS = 24  # how long a folder counts as just added
FIRST_PAUSE_SECONDS = 0.5  # between two files
_DOES_NOT_HOLD_FIRST_FILES = ("in_use", "busy", "night")


async def _first_files(
    db: AsyncSession, tried: frozenset[uuid.UUID] = frozenset()
) -> list[uuid.UUID]:
    """Waiting documents among the first files of folders just added."""
    since = datetime.now(UTC) - timedelta(hours=FIRST_HOURS)
    roots = (
        await db.scalars(
            select(WatchedRoot).where(WatchedRoot.enabled.is_(True), WatchedRoot.created_at > since)
        )
    ).all()
    found: list[uuid.UUID] = []
    for root in roots:
        if not await asyncio.to_thread(Path(root.root_path).exists):
            continue
        done = await db.scalar(
            select(func.count())
            .select_from(Asset)
            .where(
                Asset.root_id == root.id,
                Asset.status != AssetStatus.NEW,
                Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
            )
        )
        room = min(READ_BATCH - len(found), FIRST_FILES - (done or 0))
        if room <= 0:
            continue
        found += await db.scalars(
            select(Asset.id)
            .where(
                Asset.root_id == root.id,
                Asset.status == AssetStatus.NEW,
                Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
                func.lower(Asset.ext).in_(READABLE_SUFFIXES),
                Asset.size_bytes <= FIRST_FILE_BYTES,
                Asset.id.notin_(tried),
            )
            .order_by(Asset.created_at.asc())
            .limit(room)
        )
    return found


BUSY_CHECK_SECONDS = 10  # the busy check watches the processor for a second, so not at every file


async def _asked_to_wait(ctx: dict, *, quick: bool) -> bool:
    """The cheap half of the busy check, made before every file.

    A quick reading also ends when "Read now" is pressed: the next one leaves no step out.
    """
    if ctx.get("redis") and await is_gpu_queue_paused(ctx["redis"]):
        return True
    async with AsyncSessionLocal() as db:
        ws = await load_settings(db)
        return ws.paused or (quick and ws.run_now)


async def read_new_files_job(ctx: dict) -> dict:
    """Read listed files, a batch after a batch (every 2 minutes, at most 4 minutes a run).

    Waits while paused, on battery, outside the chosen schedule or while the PC is busy, and
    re-checks between files so it backs off as soon as the user needs the PC. Only the first
    documents of a folder just added are read sooner (`_first_files`).
    """
    async with AsyncSessionLocal() as db:
        if (await load_settings(db)).paused:  # paused folders are switched off: check first
            await _publish_status(ctx, "paused", 0)
            return {"status": "waiting", "reason": "paused", "waiting": 0}
        ids = await _waiting_to_read(db)
    if not ids:
        await _publish_status(ctx, None, 0)
        return {"status": "ok", "read": 0, "waiting": 0}
    if await _switched_off() is None:  # checked once, so no file is tried and queued again
        await _publish_status(ctx, "module_state_unreadable", len(ids))
        return {"status": "waiting", "reason": "module_state_unreadable", "waiting": len(ids)}
    first = False
    if reason := await _heavy_blocked(ctx):
        if reason in _DOES_NOT_HOLD_FIRST_FILES:
            async with AsyncSessionLocal() as db:
                if early := await _first_files(db):
                    ids, first = early, True
        if not first:
            await _publish_status(ctx, reason, len(ids))
            return {"status": "waiting", "reason": reason, "waiting": len(ids)}
    if _reading.locked() or heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    await _publish_status(ctx, None, len(ids))
    read, started = 0, time.monotonic()
    # Failures mark that one file ERROR (no retries here) so the queue never gets stuck.
    file_ctx = {**ctx, "job_try": WorkerSettings.max_tries, "heavy_lock_held": True}
    if first:
        file_ctx["quick"] = True
    next_files = _first_files if first else _waiting_to_read
    tried: set[uuid.UUID] = set()
    unheld = False  # a quick round that nothing holds any more
    async with _reading:
        checked = started
        while ids:
            for aid in await _tried_last(ctx, ids):
                if stop_asked.is_set() or time.monotonic() - started > READ_BUDGET_SECONDS:
                    break
                if read and await _asked_to_wait(ctx, quick=first):
                    unheld = first and await _heavy_blocked(ctx) is None
                    break
                if read and time.monotonic() - checked > BUSY_CHECK_SECONDS:
                    held = await _heavy_blocked(ctx)
                    if held and not (first and held in _DOES_NOT_HOLD_FIRST_FILES):
                        break
                    if first and not held:
                        unheld = True
                        break
                    checked = time.monotonic()
                tried.add(aid)
                if not await _still_to_be_read(aid) or await _reading_never_ends(ctx, aid):
                    continue
                # Held for one file only, so a question or another job gets its turn between.
                async with heavy_lock:
                    result = await _read_counted(ctx, file_ctx, aid)
                if result.get("reason") == "asset_missing":
                    async with AsyncSessionLocal() as db:
                        asset = await db.get(Asset, aid)
                        if asset and asset.status == AssetStatus.NEW:
                            mark_missing(asset, datetime.now(UTC))
                            await db.commit()
                    continue
                if result.get("reason") == "still_arriving" or result.get("status") == "slow":
                    continue
                if result.get("status") == "deferred":
                    break
                read += 1
                if first:
                    await asyncio.sleep(FIRST_PAUSE_SECONDS)
            else:
                async with AsyncSessionLocal() as db:
                    ids = await next_files(db, frozenset(tried))
                if ids:
                    await _publish_status(ctx, None, len(ids))
                continue
            break
        async with AsyncSessionLocal() as db:
            ids = await _waiting_to_read(db, frozenset(tried))
    if unheld and ctx.get("redis"):  # the rest is read now, with every step
        await ctx["redis"].enqueue_job("read_new_files_job")
        # And what this round left out: a catch-up asked for earlier may have run before it ended.
        await ctx["redis"].enqueue_job("catch_up_skipped_steps_job")
    if first:  # the rest still waits, and the screens say why
        await _publish_status(ctx, None if unheld else reason, len(ids))
    if read:
        await publish_event(
            "FILES_READ", f"Read {read} new file(s)", "They are now searchable.", severity="info"
        )
    return {"status": "ok", "read": read, "waiting": len(ids)}


REREAD_BUDGET_SECONDS = 90
REREAD_BATCH = 500  # the time limit ends a run first when files are large


async def _queue_tiff_scans(db: AsyncSession) -> None:
    """TIFF scans read before every page was looked at are read once more, if they have more."""
    old = (
        await db.scalars(
            select(Asset)
            .where(
                func.lower(Asset.ext).in_((".tif", ".tiff")),
                Asset.status.not_in(GONE_STATUSES),
                Asset.text_source.in_((*OCR_READERS, SOURCE_UNCLEAR, SOURCE_NO_TEXT)),
                Asset.reader_version.is_distinct_from(read_result.READER_VERSION),
            )
            .limit(REREAD_BATCH)
        )
    ).all()
    for asset in old:
        if not await _file_here(db, asset):
            continue
        path = openable_path(asset.full_path)
        try:
            if is_online_only(path.stat()):
                continue
            pages = await asyncio.to_thread(page_count, path)
        except Exception as exc:  # not there just now, or damaged: nothing to add
            logger.debug("Could not count the pages of %s: %s", asset.id, type(exc).__name__)
            continue
        changes: dict[str, Any] = {"reader_version": read_result.READER_VERSION}
        if pages > 1:
            changes["text_source"] = SOURCE_WAITING
        await record_without_a_change(db, asset, **changes)
    await db.commit()


async def read_again_job(ctx: dict) -> dict:
    """Read files indexed earlier in full, a few at a time (every 5 minutes).

    A file with no current reading is kept from the cloud until this has seen it. New files go
    first, and a file that is only online is never fetched for this.
    """
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    read, started = 0, time.monotonic()
    async with heavy_lock, AsyncSessionLocal() as db:
        if await _waiting_to_read(db):
            return {"status": "skipped", "reason": "new_files_first"}
        await _queue_tiff_scans(db)
        behind = (
            await db.scalars(
                select(Asset)
                .where(
                    Asset.status.in_([AssetStatus.INDEXED, AssetStatus.LINKED, AssetStatus.INBOX]),
                    Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
                    func.lower(Asset.ext).in_(READABLE_SUFFIXES),
                    or_(
                        Asset.reader_version.is_distinct_from(read_result.READER_VERSION),
                        Asset.read_sha256.is_distinct_from(Asset.sha256),
                    ),
                )
                # In no fixed order: a file that cannot be read must not hold up the others.
                .order_by(func.random())
                .limit(REREAD_BATCH)
            )
        ).all()
        for asset_id in [a.id for a in behind]:
            if time.monotonic() - started > REREAD_BUDGET_SECONDS:
                break
            asset = await db.get(Asset, asset_id)
            if asset is None or not await _file_here(db, asset):
                continue
            try:
                await fill_sha256(asset)
                await db.commit()
                whole = await read_result.read_again(db, asset, download=False)
                if await gone_meanwhile(db, [asset_id]):
                    await db.rollback()
                    continue
                if whole:
                    await _keep_new_text(db, asset, whole)
                    read += 1
                await db.commit()
            except Exception:
                logger.warning("Reading asset %s again failed", asset_id, exc_info=True)
                await db.rollback()
                break
    return {"status": "ok", "read": read}


HASH_BUDGET_SECONDS = 90
HASH_BATCH = 25


async def fill_photo_facts_job(ctx: dict) -> dict:
    """Photos read by an earlier version: note what each says, a little at a time.

    The Upload screen needs to know whether a photo says where it was taken. Listed and
    cloud-only files are never opened, and only this note changes.
    """
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    noted, last_id, started = 0, None, time.monotonic()

    def _in_time() -> bool:
        return time.monotonic() - started < HASH_BUDGET_SECONDS

    async with heavy_lock, AsyncSessionLocal() as db:
        roots = await _roots_here(db)
        while _in_time():
            query = (
                select(Asset)
                .where(
                    Asset.photo_facts.is_(None),
                    func.lower(Asset.ext).in_(IMAGE_EXTENSIONS),
                    Asset.status.not_in(
                        [AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED]
                    ),
                    Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
                    Asset.text_source.is_distinct_from("cloud_only"),
                    Asset.root_id.in_(roots),
                )
                .order_by(Asset.id)
                .limit(HASH_BATCH)
            )
            if last_id is not None:  # walk on, past pictures that cannot be opened
                query = query.where(Asset.id > last_id)
            batch = (await db.scalars(query)).all()
            if not batch:
                break
            for asset in batch:
                if not _in_time():
                    break
                last_id = asset.id
                path = Path(asset.full_path)
                folder = root_folder_level(roots[asset.root_id], path.parent)
                if file_level(folder, path, asset.size_bytes) not in (
                    WorkLevel.READ,
                    WorkLevel.FULL,
                ):
                    continue
                try:
                    if is_online_only(openable_path(path).stat()):
                        continue
                except OSError:
                    continue
                facts = await asyncio.to_thread(photo_facts_of, path)
                if facts is None:
                    continue
                db.expunge(asset)  # written only by the statement below
                await db.execute(
                    update(Asset)
                    .where(
                        Asset.id == asset.id,
                        Asset.full_path == asset.full_path,
                        Asset.photo_facts.is_(None),
                    )
                    .values(photo_facts=facts, updated_at=Asset.updated_at)
                    .execution_options(synchronize_session=False)
                )
                await db.commit()
                noted += 1
            if await _heavy_blocked(ctx):
                break
    return {"status": "done", "noted": noted}


async def fill_missing_hashes_job(ctx: dict) -> dict:
    """Give files indexed earlier their SHA-256, a little at a time (every 10 minutes).

    Without it a rename outside the app cannot be recognised. Listed and cloud-only files are
    never opened. It waits like all heavy work, and only hashes change.
    """
    if reason := await _heavy_blocked(ctx):
        return {"status": "waiting", "reason": reason}
    if heavy_lock.locked():
        return {"status": "skipped", "reason": "heavy_task_running"}
    hashed, last_id, started = 0, None, time.monotonic()

    def _in_time() -> bool:
        return time.monotonic() - started < HASH_BUDGET_SECONDS

    async with heavy_lock, AsyncSessionLocal() as db:
        roots = await _roots_here(db)
        while _in_time():
            query = (
                select(Asset)
                .where(
                    Asset.sha256.is_(None),
                    Asset.fast_hash.is_not(None),
                    Asset.status.not_in(
                        [AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED]
                    ),
                    Asset.work_level.is_distinct_from(WorkLevel.LIST.value),
                    Asset.text_source.is_distinct_from("cloud_only"),
                    Asset.root_id.in_(roots),
                )
                .order_by(Asset.id)
                .limit(HASH_BATCH)
            )
            if last_id is not None:  # walk on, so files that cannot be read do not block others
                query = query.where(Asset.id > last_id)
            batch = (await db.scalars(query)).all()
            if not batch:
                break
            for asset in batch:
                if not _in_time():
                    break
                last_id = asset.id
                path = Path(asset.full_path)
                folder = root_folder_level(roots[asset.root_id], path.parent)
                level = file_level(folder, path, asset.size_bytes)
                if level not in (WorkLevel.READ, WorkLevel.FULL):
                    continue
                if await fill_sha256(asset):
                    db.expunge(asset)  # written only by the statement below
                    # updated_at is set to itself: recording a hash is not a change to the file
                    # (the weekly digest counts files by it).
                    await db.execute(
                        update(Asset)
                        .where(
                            Asset.id == asset.id,
                            Asset.full_path == asset.full_path,
                            Asset.size_bytes == asset.size_bytes,
                            Asset.file_modified_at == asset.file_modified_at,
                        )
                        .values(sha256=asset.sha256, updated_at=Asset.updated_at)
                        .execution_options(synchronize_session=False)
                    )
                    await db.commit()
                    hashed += 1
            if await _heavy_blocked(ctx):
                break
    return {"status": "ok", "hashed": hashed}


async def verify_volume_job(ctx: dict, volume_id: str) -> dict:
    """Re-hash every indexed file on one drive (read-only integrity sweep)."""
    vid = parse_uuid_safe(volume_id)
    if vid is None:
        return {"status": "not_found", "volume_id": volume_id}
    async with AsyncSessionLocal() as db:
        return await verify_volume(db, vid)


async def run_backup_schedules_job(ctx: dict) -> dict:
    """Every 5 minutes: pick up runtime setting changes and run any backup schedule that is due."""
    async with AsyncSessionLocal() as db:
        await apply_overrides_to_process(db)  # for the whole worker, so never switched off
    return await _run_due_backups(ctx)


@_only_when_on("backups")
async def _run_due_backups(ctx: dict) -> dict:
    async with AsyncSessionLocal() as db:
        await seed_default_schedules(db)
        ran = await run_due_schedules(db)
        if not ran:  # after a long first backup the drill could run past the job's time limit
            await run_due_drill(db)
    return {"status": "ok", "ran": ran}


ERRORS_READ_AGAIN = "pc_fault_errors_read_again"
# How earlier versions worded the computer's own trouble in the alert about a failed file.
_PC_TROUBLE = (
    "no space left",
    "could not extend file",
    "could not write",
    "connect call failed",
    "connection refused",
    "connection is closed",
    "connectiondoesnotexist",
    "the database system is",
    "cannot allocate memory",
    "memoryerror",
)


async def read_pc_fault_errors_again() -> int:
    """Once: files an earlier version marked failed for the computer's trouble are read again.

    Those with no alert at all are among them: a full or silent database could not keep one.
    """
    async with AsyncSessionLocal() as db:
        if await db.get(AppSetting, ERRORS_READ_AGAIN) is not None:
            return 0
        failed = (await db.scalars(select(Asset).where(Asset.status == AssetStatus.ERROR))).all()
        alerts: dict[str, list[str]] = {}
        rows = await db.execute(
            select(SystemIncident.context, SystemIncident.message).where(
                SystemIncident.error_code.in_(("ARQ_MAX_RETRIES", "STALE_ASSET"))
            )
        )
        for context, message in rows:
            alerts.setdefault(str((context or {}).get("asset_id")), []).append(message.lower())
        again = 0
        for asset in failed:
            said = alerts.get(str(asset.id), [])
            if not said or any(words in message for message in said for words in _PC_TROUBLE):
                asset.status = AssetStatus.NEW
                again += 1
        db.add(AppSetting(key=ERRORS_READ_AGAIN, value={"files": again}))
        await db.commit()
    return again


WAITING_ERRORS_READ_AGAIN = "stale_waiting_errors_read_again"


async def read_waiting_errors_again() -> int:
    """Once: files an earlier stale sweep marked failed, mostly for waiting, are read again.

    A file that also failed its job is left as it is.
    """
    async with AsyncSessionLocal() as db:
        if await db.get(AppSetting, WAITING_ERRORS_READ_AGAIN) is not None:
            return 0
        said: dict[str, set[str]] = {}
        rows = await db.execute(
            select(SystemIncident.context, SystemIncident.error_code).where(
                SystemIncident.error_code.in_(("ARQ_MAX_RETRIES", "STALE_ASSET"))
            )
        )
        for context, code in rows:
            said.setdefault(str((context or {}).get("asset_id")), set()).add(code)
        again = 0
        for asset in await db.scalars(select(Asset).where(Asset.status == AssetStatus.ERROR)):
            if said.get(str(asset.id)) == {"STALE_ASSET"}:
                asset.status = AssetStatus.NEW
                again += 1
        db.add(AppSetting(key=WAITING_ERRORS_READ_AGAIN, value={"files": again}))
        await db.commit()
    return again


async def on_worker_startup(ctx: dict) -> None:
    if reason := move_state.clone_refusal() or move_state.unfinished_move():
        raise RuntimeError(reason)
    lower_process_priority()
    try:
        await asyncio.to_thread(clear_pictures)  # pictures of pages left by a stop
    except Exception as exc:  # never keeps the worker from starting
        logger.warning("Old pictures of pages could not be removed: %s", type(exc).__name__)
    try:
        async with AsyncSessionLocal() as db:
            await apply_overrides_to_process(db)
    except Exception as exc:
        logger.warning("Could not load runtime settings overrides: %s", exc)
    await prepare_workflow_tables("worker")
    await _take_over_cut_jobs(ctx)  # before this worker starts any job of its own
    try:
        if again := await read_pc_fault_errors_again():
            logger.info("%s file(s) marked failed earlier will be read again.", again)
    except Exception as exc:
        logger.warning("Could not look at failed files again: %s", exc)
    try:
        if again := await read_waiting_errors_again():
            logger.info("%s file(s) marked failed for waiting will be read again.", again)
    except Exception as exc:
        logger.warning("Could not look at waiting files again: %s", exc)
    try:
        async with AsyncSessionLocal() as db:
            await check_stored_transcripts(db)
    except Exception as exc:  # tried again at the next start: the mark is set only at the end
        logger.warning("Could not check the stored transcripts: %s", type(exc).__name__)
    try:
        async with AsyncSessionLocal() as db:
            await note_copies_on_record(db)
    except Exception as exc:  # tried again at the next start
        logger.warning("Could not note the held copies: %s", type(exc).__name__)
    await activity.record("start of the worker")


async def _take_over_cut_jobs(ctx: dict) -> None:
    """Jobs a dead worker was in the middle of run again at once, if this one is the only one."""
    redis = ctx.get("redis")
    if redis is None:
        return
    only = OnlyWorker(redis.default_queue_name)
    ctx["only_worker"] = only
    try:
        seen = await job_queue.marked_running(redis)  # none of these is ours

        async def free() -> None:
            for function, args in await free_dead_jobs(redis, seen, WorkerSettings.max_tries):
                await _say_given_up(function, args)

        if await only.take():
            await free()
            only.keep()
        else:
            logger.warning("Another worker may be running: marked jobs wait until it is gone.")
            only.keep(when_taken=free)
    except Exception as exc:  # never keeps the worker from starting
        logger.warning("Could not look for cut jobs: %s", type(exc).__name__)


async def _say_given_up(function: str, args: tuple) -> None:
    """A job that stopped the worker each time: shown, and its file set aside."""
    asset_id = parse_uuid_safe(args[0]) if args else None
    what = f"{function} stopped the background worker {WorkerSettings.max_tries} times."
    if asset_id and function in ("extract_and_embed_job", "classify_asset_job"):
        await _set_aside(asset_id, what)
        return
    await record_incident(
        service="worker",
        severity=IncidentSeverity.ERROR,
        error_code="ARQ_MAX_RETRIES",
        message=f"{what} It is not run again.",
        context={"job": function},
    )


async def on_worker_shutdown(ctx: dict) -> None:
    if only := ctx.get("only_worker"):
        await only.close()
    await activity.record("stop of the worker")
    await asyncio.to_thread(read_result.reader_process.close)
    await asyncio.to_thread(pdf_process.close)


_last_timed_start: dict[str, float] = {}  # job name -> when its latest timed run began, ms


def _already_covered(ctx: dict) -> bool:
    """A timed run whose minute came before the same job last started has nothing left to do.

    After a sleep or a stop, ARQ queues every missed minute as a job of its own: the first one
    runs and stands for all of them. A run that only waited its turn is never dropped.
    """
    kind, _, rest = str(ctx.get("job_id") or "").partition(":")
    name, _, minute = rest.rpartition(":")
    if kind != "cron" or not minute.isdigit():
        return False
    if int(minute) <= _last_timed_start.get(name, 0):
        return True
    _last_timed_start[name] = time.time() * 1000
    return False


def _often(job: Callable) -> Callable:
    """A job that runs every few minutes: missed runs fold into one. Not for the nightly ones."""
    return activity.recorded(job, timed=True, covered=_already_covered)


# A first backup of a large folder takes hours; `long_run` ends one that hangs long before this.
BACKUP_JOB_SECONDS = long_run.LIMIT_SECONDS + 3600


class WorkerSettings:
    # Every job leaves an entry in the activity log.
    functions: ClassVar[list] = [
        activity.recorded(job)
        for job in (
            ingest_file_job,
            extract_and_embed_job,
            classify_asset_job,
            handle_deleted_path_job,
            reconcile_root_job,
            reconcile_all_roots_job,
            weekly_restic_check_job,
            read_new_files_job,
            verify_volume_job,
            run_backup_schedules_job,
            read_waiting_files_job,
            transcribe_waiting_files_job,
            refresh_search_index_job,
            duplicate_sweep_job,
            rule_suggestions_job,
            catch_up_skipped_steps_job,
            expiry_reminder_job,
            stale_asset_sweep_job,
            expire_proposals_job,
            catch_up_daily_jobs_job,
            note_database_job,
            retention_cleanup_job,
            fill_missing_hashes_job,
            fill_photo_facts_job,
            read_again_job,
        )
    ]
    # Nightly backup / weekly restic check now run from editable ackup_schedules rows.
    cron_jobs: ClassVar[list] = [
        cron(activity.recorded(reconcile_all_roots_job, timed=True), hour=3, minute=0),
        cron(
            _often(read_new_files_job),
            minute=set(range(1, 60, 2)),
            timeout=600,
        ),
        cron(
            _often(run_backup_schedules_job),
            minute=set(range(0, 60, 5)),
            timeout=BACKUP_JOB_SECONDS,
        ),
        cron(_often(read_waiting_files_job), minute=set(range(0, 60, 10))),
        cron(_often(read_again_job), minute=set(range(4, 60, 5))),
        cron(
            _often(transcribe_waiting_files_job),
            minute=set(range(2, 60, 5)),
            timeout=1800,
        ),
        cron(
            _often(refresh_search_index_job),
            minute=set(range(4, 60, 5)),
            timeout=600,
        ),
        cron(activity.recorded(duplicate_sweep_job, timed=True), hour=2, minute=30, timeout=600),
        cron(_often(rule_suggestions_job), minute=set(range(6, 60, 10)), timeout=300),
        cron(
            _often(catch_up_skipped_steps_job),
            minute=set(range(3, 60, 5)),
            timeout=600,
        ),
        cron(activity.recorded(expiry_reminder_job, timed=True), hour=8, minute=0, timeout=300),
        cron(_often(stale_asset_sweep_job), minute={0, 30}, timeout=300),
        cron(activity.recorded(expire_proposals_job, timed=True), hour=4, minute=15, timeout=300),
        cron(_often(catch_up_daily_jobs_job), minute=7, timeout=120),
        cron(_often(note_database_job), minute=47, timeout=120),
        cron(activity.recorded(retention_cleanup_job, timed=True), hour=5, minute=10, timeout=300),
        cron(
            _often(fill_missing_hashes_job),
            minute=set(range(6, 60, 10)),
            timeout=600,
        ),
        cron(_often(fill_photo_facts_job), minute=set(range(8, 60, 10)), timeout=600),
    ]
    on_startup = on_worker_startup
    on_shutdown = on_worker_shutdown
    redis_settings = job_queue.redis_settings()
    expires_extra_ms = job_queue.KEEP_WAITING_MS  # for the jobs the worker queues itself
    max_jobs = 4
    max_tries = 3
    job_timeout = 900
