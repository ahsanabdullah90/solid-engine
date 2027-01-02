import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError
from starlette.middleware.trustedhost import TrustedHostMiddleware

import app.db.models_cloud  # register cloud reconciliation tables on Base.metadata
import app.db.models_expiry  # register tracked_expiries table on Base.metadata
import app.db.models_incidents  # register system_incidents table on Base.metadata
import app.db.models_rules  # register smart_rules table on Base.metadata
import app.db.models_system  # register app_settings, storage_volumes, backup_schedules
import app.db.models_vault  # register vault_items table on Base.metadata
from app import move_state
from app.api.module_gate import SwitchedOff, refuse_switched_off, switched_off_handler
from app.api.request_guard import OTHER_SITE, UploadLimit, from_another_site
from app.api.routes import router as foundation_router
from app.api.routes_activity import router as activity_router
from app.api.routes_diagnostics import router as diagnostics_router
from app.api.routes_file_map import router as file_map_router
from app.api.routes_find_folder import router as find_folder_router
from app.api.routes_graph import router as graph_router
from app.api.routes_incidents import router as incidents_router
from app.api.routes_indexing import router as indexing_router
from app.api.routes_modules import router as modules_router
from app.api.routes_move import router as move_router
from app.api.routes_names import router as names_router
from app.api.routes_ops import router as ops_router
from app.api.routes_preview import router as preview_router
from app.api.routes_proposals import router as proposals_router
from app.api.routes_quarantine import router as quarantine_router
from app.api.routes_sealed_backups import router as sealed_backups_router
from app.api.routes_settings_file import router as settings_file_router
from app.api.routes_system import router as system_router
from app.api.routes_update import router as update_router
from app.api.routes_workload import router as workload_router
from app.api.routes_ws import router as ws_router
from app.api.schemas import Refusal
from app.config import control_center_origins, settings
from app.db.models_incidents import IncidentSeverity
from app.db.seed import seed_default_categories
from app.db.session import AsyncSessionLocal, create_tables_dev
from app.event_loop import UVICORN_LOOP, loop_supports_psycopg
from app.module_registry import fill_links
from app.modules.backups.drill_schedule import clear_left_over_copies
from app.modules.backups.routes import router as backup_router
from app.modules.backups.routes_new_computer import router as new_computer_router
from app.modules.backups.routes_schedules import router as backup_schedules_router
from app.modules.backups.schedules import seed_default_schedules
from app.modules.chat.routes import router as rag_router
from app.modules.cloud_storage.cloud_reconciliation import clear_upload_copies
from app.modules.cloud_storage.routes_analytics import router as analytics_router
from app.modules.cloud_storage.routes_cloud import router as cloud_router
from app.modules.duplicates.routes import router as duplicates_router
from app.modules.expiry_dates.routes import router as expiry_router
from app.modules.rules.feedback_learning import disable_broad_learned_rules
from app.modules.rules.routes import router as rules_router
from app.modules.search.routes import router as search_router
from app.modules.sorting.routes import router as sorting_router
from app.modules.sorting.workflow import prepare_workflow_tables
from app.modules.system_check.addons import check_again_after_update
from app.modules.system_check.check import get_system_check
from app.modules.system_check.routes import router as system_check_router
from app.modules.timeline.routes_health import router as health_monitor_router
from app.modules.timeline.routes_timeline import router as timeline_router
from app.modules.vault.personal_vault import clear_open_check_leftovers
from app.modules.vault.routes import router as vault_router
from app.screens import screen_routes
from app.services import activity
from app.services.activity import ActivityLog
from app.services.asset_files import FileUnavailable
from app.services.data_move import report_synced_data_folder
from app.services.executor import settle_pending_moves
from app.services.extractors import pdf_process
from app.services.file_map import MAX_UNPACKED
from app.services.file_map_import import clear_map_copies
from app.services.folder_guard import pause_unsafe_roots
from app.services.forget import tidy_sealed_earlier
from app.services.incidents import record_incident
from app.services.ingestion import MAX_DROP_BYTES
from app.services.move_sets import close_cut_sets
from app.services.read_result import reader_process
from app.services.runtime_settings import apply_overrides_to_process
from app.version import running_version

fill_links()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if reason := move_state.clone_refusal():
        raise RuntimeError(reason)
    # The check after an update (run_part --check): the start does nothing at all, so that the
    # database copy can still be put back without losing anything.
    if getattr(app.state, "checking", False):
        yield
        return
    # Until a move to a new data folder is accepted, the start leaves out what writes, so that
    # cancelling it loses nothing. Anything added here that writes belongs under this.
    writes = move_state.unfinished_move() is None
    # A start that left those out takes no change requests for as long as it runs.
    app.state.restart_needed = not writes
    if writes and settings.auto_create_tables_dev:
        await create_tables_dev()
    async with AsyncSessionLocal() as db:
        if writes:
            await seed_default_categories(db)
            await seed_default_schedules(db)
        await apply_overrides_to_process(db)
        if writes:
            await disable_broad_learned_rules(db)
            await pause_unsafe_roots(db)
            await settle_pending_moves(db)  # a move cut off before it was recorded
            await close_cut_sets(db)  # and the list it belonged to
            await tidy_sealed_earlier(db)
            await clear_open_check_leftovers(db)
            await asyncio.to_thread(clear_upload_copies)
            await clear_left_over_copies()  # readable copies a cut restore test left
            await asyncio.to_thread(clear_map_copies)
    if writes:
        await prepare_workflow_tables("api")  # after the session above has closed
    if writes and not loop_supports_psycopg():
        await record_incident(
            service="api",
            severity=IncidentSeverity.ERROR,
            error_code="WINDOWS_EVENT_LOOP",
            message=f"Sorting approvals will fail: start the API with --loop {UVICORN_LOOP}",
        )
    # Check what this computer can run in the background, so the System Check page is ready.
    warm_up = asyncio.create_task(get_system_check())
    synced_check = asyncio.create_task(report_synced_data_folder()) if writes else None
    addon_check = asyncio.create_task(check_again_after_update()) if writes else None
    await activity.record("start of the API")
    yield
    await activity.record("stop of the API")
    await asyncio.to_thread(reader_process.close)
    await asyncio.to_thread(pdf_process.close)
    warm_up.cancel()
    if synced_check:
        synced_check.cancel()
    if addon_check:
        addon_check.cancel()


app = FastAPI(
    title="Solid Engine v2",
    version=running_version(),
    description="Zero-loss local data guardian, deduplicator, and Project/Personal knowledge linker.",
    lifespan=lifespan,
    # Swagger and ReDoc run a script from another site with full use of the API: not served.
    docs_url=None,
    redoc_url=None,
    # A switched-off module's routes are refused; every other route runs as before.
    dependencies=[Depends(refuse_switched_off)],
    # A 422 holds a sentence or the list of fields that did not pass: said once, for every route.
    responses={422: {"model": Refusal, "description": "The request was refused"}},
)

# What may still be asked while a move is unfinished (the installed app adds the routes).
MOVE_ANSWERS = ("/api/move/accept", "/api/move/cancel")  # api/routes_move.py
RESTART_TO_GO_ON = "The move is finished. Restart Solid Engine to go on."

# What a form adds around the file it carries.
FORM_EXTRA = 64 * 1024


def upload_limit(path: str) -> int | None:
    if path == "/api/file-map/maps":
        return MAX_UNPACKED + FORM_EXTRA
    if path.startswith("/api/roots/") and path.endswith("/drop"):
        return MAX_DROP_BYTES + FORM_EXTRA
    return None


app.add_middleware(UploadLimit, limit_for=upload_limit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(control_center_origins()),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Only this computer may call the API: a rebound hostname (DNS rebinding) is refused.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.middleware("http")
async def require_control_center_header(request: Request, call_next):
    """Change requests must carry X-Solid-Request (sent by the Control Center only).

    A web page on another site cannot add this header without a browser pre-check, which
    the API does not answer, so such a page cannot change anything here.

    While a move to a new data folder is not yet accepted, the only changes taken are the
    answers to the move itself: an approval or an undo would move a file that a cancel forgets.
    A start made before the move was accepted takes no others either until it is made again: it
    left out work that a change relies on, such as pausing folders that must not be watched.

    A request that a browser says comes from another site is refused, a GET too: some ask
    another program something, or hand out a list as a download.
    """
    path = request.url.path
    if path.startswith("/api/") and from_another_site(request.headers, control_center_origins()):
        return JSONResponse(status_code=403, content={"detail": OTHER_SITE})
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("x-solid-request") != "1":
            return JSONResponse(
                status_code=403,
                content={"detail": "Change requests must come from the Control Center."},
            )
        if request.url.path not in MOVE_ANSWERS:
            reason = move_state.unfinished_move()
            if reason is None and getattr(request.app.state, "restart_needed", False):
                reason = RESTART_TO_GO_ON
            if reason:
                return JSONResponse(status_code=409, content={"detail": reason})
    return await call_next(request)


# Outside the guard above, so that a refused change is written down too.
app.add_middleware(ActivityLog)

app.include_router(foundation_router)
app.include_router(sealed_backups_router)
app.include_router(activity_router)
app.include_router(names_router)
app.include_router(settings_file_router)
app.include_router(file_map_router)
app.include_router(find_folder_router)
app.include_router(ops_router)
app.include_router(duplicates_router)
app.include_router(indexing_router)
app.include_router(search_router)
app.include_router(graph_router)
app.include_router(sorting_router)
app.include_router(proposals_router)
app.include_router(rules_router)
app.include_router(health_monitor_router)
app.include_router(preview_router)
app.include_router(move_router)
app.include_router(backup_router)
app.include_router(new_computer_router)
app.include_router(rag_router)
app.include_router(expiry_router)
app.include_router(timeline_router)
app.include_router(vault_router)
app.include_router(cloud_router)
app.include_router(analytics_router)
app.include_router(quarantine_router)
app.include_router(ws_router)
app.include_router(incidents_router)
app.include_router(diagnostics_router)
app.include_router(modules_router)
app.include_router(system_router)
app.include_router(update_router)
app.include_router(backup_schedules_router)
app.include_router(system_check_router)
app.include_router(workload_router)
# Last: the built screens. Every address above is answered first.
app.router.routes.extend(screen_routes())


app.add_exception_handler(SwitchedOff, switched_off_handler)


@app.exception_handler(FileUnavailable)
async def file_unavailable_handler(request: Request, exc: FileUnavailable) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail})


@app.exception_handler(DataError)
async def refused_value_handler(request: Request, exc: DataError) -> JSONResponse:
    """A value the database cannot store, such as a NUL character, is the caller's mistake.

    Only SQLSTATE class 22 (data exception); any other data error is ours and stays a crash. Jobs
    outside a request never come here. The session is closed, and so rolled back, by `get_db`.
    The error itself is not logged: it repeats the SQL and the values sent.
    """
    if not str(getattr(exc.orig, "sqlstate", None) or "").startswith("22"):
        return await unhandled_exception_handler(request, exc)
    logging.getLogger(__name__).warning(
        "Refused a value the database cannot store: %s %s",
        request.method,
        getattr(request.scope.get("route"), "path", "unknown route"),
    )
    return JSONResponse(
        status_code=422,
        content={"detail": "A value sent holds a character or a number that cannot be stored."},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    incident = await record_incident(
        service="api",
        severity=IncidentSeverity.ERROR,
        error_code="UNHANDLED_EXCEPTION",
        message=str(exc) or exc.__class__.__name__,
        exc=exc,
        context={"method": request.method, "path": str(request.url.path)},
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error",
            "incident_id": incident["id"],
            "error_code": "UNHANDLED_EXCEPTION",
        },
    )
