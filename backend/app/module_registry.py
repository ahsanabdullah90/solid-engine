"""Which parts of the app are modules that can be switched off, and what each one holds.

This is the one list the on and off switches read. A route or background job that is not in a
module is always on, and is named in ALWAYS_ON_ROUTES or ALWAYS_ON_JOBS, so a new one has to
be placed here on purpose (`tests/test_module_registry.py`). Switching is not built yet: every
module is on.

Never a module: the file catalogue and watcher, the safe mover, quarantine, audit and undo, the
privacy gate, the spending guard, approvals, the folder guard, incidents and health, System
check with its add-ons, and settings.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    key: str  # as in importlinter.toml
    name: str
    needs: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()  # "METHOD /path" that stops while the module is off
    jobs: tuple[str, ...] = ()  # worker jobs that are skipped while it is off
    settings: tuple[str, ...] = ()  # app_settings keys it owns; kept while off
    tab: str | None = None  # its own entry in the screen menu


@dataclass(frozen=True)
class JobCall:
    """A call from background work (or an approval) straight into a module."""

    caller: str
    module: str
    call: str
    when_off: str


MODULES: tuple[Module, ...] = (
    Module(
        "duplicates",
        "Duplicates",
        routes=(
            "GET /api/duplicates",
            "POST /api/duplicates/{group_id}/ignore",
            "POST /api/duplicates/{group_id}/resolve",
            "POST /api/duplicates/{group_id}/diff",
            "GET /api/assets/diff",
        ),
        jobs=("duplicate_sweep_job",),
        tab="duplicates",
    ),
    Module(
        "sorting",
        "Sorting files",
        routes=(
            "POST /api/assets/{asset_id}/classify",
            "POST /api/proposals/{proposal_id}/sort-again",
        ),
        jobs=("classify_asset_job",),
    ),
    Module(
        "rules",
        "Smart rules",
        routes=(
            "GET /api/rules",
            "POST /api/rules",
            "PATCH /api/rules/{rule_id}/toggle",
            "DELETE /api/rules/{rule_id}",
            "POST /api/rules/simulate",
            "POST /api/projects/{project_id}/recompute-centroid",
        ),
    ),
    # Unlocking, unsealing and checking stay on, so locked files are never stranded.
    Module(
        "vault",
        "Personal vault",
        routes=("POST /api/vault/seal", "GET /api/vault/candidates"),
        tab="vault",
    ),
    # Restoring and the status stay on: getting data back is never switched off.
    Module(
        "backups",
        "Backups",
        routes=(
            "PATCH /api/backup/target",
            "PATCH /api/backup/settings",
            "GET /api/backup/target/suggestions",
            "POST /api/backup/restic/setup",
            "POST /api/backup/run",
            "POST /api/backup/restic/snapshot",
            "POST /api/backup/restic/check",
            "PATCH /api/backup/schedules/{schedule_id}",
            "POST /api/backup/schedules/{schedule_id}/run",
        ),
        jobs=("run_backup_schedules_job", "weekly_restic_check_job"),
        settings=("backup_target_dir", "backup_keep_db_copies"),
        tab="backups",
    ),
    Module(
        "cloud-storage",
        "Cloud storage",
        routes=(
            "GET /api/cloud/status",
            "POST /api/cloud/index",
            "POST /api/cloud/reconcile",
            "GET /api/cloud/reconciliation",
            "POST /api/cloud/upload/{record_id}",
            "POST /api/cloud/offload/{record_id}",
            "GET /api/analytics/storage",
        ),
        tab="cloud",
    ),
    Module(
        "expiry-dates",
        "Expiry dates",
        routes=(
            "GET /api/expiries",
            "POST /api/expiries",
            "POST /api/expiries/scan/{asset_id}",
            "PATCH /api/expiries/{expiry_id}",
            "PATCH /api/expiries/{expiry_id}/status",
        ),
        jobs=("expiry_reminder_job",),
    ),
    Module("search", "Search", routes=("POST /api/search",)),
    Module("chat", "Project chat", needs=("search",), routes=("POST /api/chat/ask",)),
    Module(
        "timeline",
        "Timeline and project health",
        routes=(
            "GET /api/projects/{project_id}/timeline",
            "GET /api/digest/weekly",
            "GET /api/health/projects",
        ),
    ),
)

ALWAYS_ON_JOBS: tuple[str, ...] = (
    "ingest_file_job",
    "extract_and_embed_job",
    "handle_deleted_path_job",
    "reconcile_root_job",
    "reconcile_all_roots_job",
    "read_new_files_job",
    "read_waiting_files_job",
    "transcribe_waiting_files_job",
    "refresh_search_index_job",
    "verify_volume_job",
    "expire_proposals_job",
    "stale_asset_sweep_job",
    "catch_up_daily_jobs_job",
    "retention_cleanup_job",
    "fill_missing_hashes_job",
)

JOB_CALLS: tuple[JobCall, ...] = (
    JobCall(
        "extract_and_embed_job",
        "expiry-dates",
        "detect_expiry_for_asset",
        "not called; files read meanwhile are checked when it is on again",
    ),
    JobCall(
        "extract_and_embed_job",
        "duplicates",
        "detect_near_text_duplicates",
        "not called; the nightly sweep compares them later",
    ),
    JobCall(
        "extract_and_embed_job",
        "duplicates",
        "detect_near_image_duplicates",
        "not called; the nightly sweep compares them later",
    ),
    JobCall(
        "extract_and_embed_job",
        "sorting",
        "classify_asset_job",
        "not queued; the file stays indexed and is queued when it is on again",
    ),
    JobCall(
        "stale_asset_sweep_job",
        "sorting",
        "classify_asset_job",
        "indexed files are left alone and never marked as failed",
    ),
    JobCall("classify_asset_job", "sorting", "run_file_workflow", "the job is skipped"),
    JobCall("classify_asset_job", "rules", "match_smart_rules", "sorting runs without rules"),
    JobCall("approval", "rules", "learn_from_approval", "the approval works; nothing is learned"),
    JobCall("duplicate_sweep_job", "duplicates", "run_duplicate_sweep", "the job is skipped"),
    JobCall("expiry_reminder_job", "expiry-dates", "run_expiry_reminders", "the job is skipped"),
    JobCall("run_backup_schedules_job", "backups", "run_due_schedules", "the job is skipped"),
    JobCall("weekly_restic_check_job", "backups", "run_restic_check", "the job is skipped"),
    JobCall("catch_up_daily_jobs_job", "duplicates", "duplicate_sweep_job", "the job skips itself"),
    JobCall(
        "catch_up_daily_jobs_job", "expiry-dates", "expiry_reminder_job", "the job skips itself"
    ),
)

ALWAYS_ON_ROUTES: tuple[str, ...] = (
    "GET /api/analytics/ingestion",
    "GET /api/assets",
    "POST /api/assets/{asset_id}/index",
    "POST /api/assets/{asset_id}/link",
    "GET /api/assets/{asset_id}/preview",
    "GET /api/assets/{asset_id}/thumbnail",
    "GET /api/audit",
    "POST /api/audit/{audit_id}/rollback",
    "POST /api/audits/cli/run",
    "GET /api/audits/cli/status",
    "GET /api/backup/schedules",
    "GET /api/backup/snapshots",
    "POST /api/backup/snapshots/{audit_id}/restore-test",
    "GET /api/backup/status",
    "GET /api/categories",
    "POST /api/categories",
    "GET /api/dashboard/summary",
    "GET /api/drives",
    "GET /api/drives/{volume_id}",
    "POST /api/drives/{volume_id}/eject",
    "POST /api/drives/{volume_id}/reconnect",
    "POST /api/drives/{volume_id}/verify",
    "GET /api/gpu/jobs",
    "POST /api/gpu/queue",
    "GET /api/gpu/status",
    "GET /api/gpu/vlm",
    "POST /api/gpu/vlm/evict",
    "POST /api/gpu/vlm/load",
    "GET /api/health",
    "GET /api/incidents",
    "POST /api/incidents/{incident_id}/resolve",
    "POST /api/incidents/{incident_id}/retry",
    "GET /api/modules",
    "GET /api/projects",
    "POST /api/projects",
    "GET /api/proposals",
    "POST /api/proposals/decide-batch",
    "POST /api/proposals/{proposal_id}/decide",
    "POST /api/quarantine/purge",
    "POST /api/quarantine/purge-preview",
    "GET /api/quarantine/queue",
    "GET /api/roots",
    "POST /api/roots",
    "GET /api/roots/relocations",
    "GET /api/roots/sync-warnings",
    "DELETE /api/roots/{root_id}",
    "PATCH /api/roots/{root_id}",
    "POST /api/roots/{root_id}/drop",
    "POST /api/roots/{root_id}/reconcile",
    "POST /api/roots/{root_id}/relocate",
    "GET /api/settings/api-keys",
    "PATCH /api/settings/api-keys",
    "POST /api/settings/api-keys/test",
    "GET /api/settings/runtime",
    "PATCH /api/settings/runtime",
    "GET /api/system/addons",
    "GET /api/system/addons/{key}",
    "POST /api/system/addons/{key}/install",
    "GET /api/system/check",
    "GET /api/system/database-place",
    "GET /api/system/stop",
    "POST /api/system/stop",
    "GET /api/usage/breakdown",
    "GET /api/usage/today",
    "GET /api/vault/items",
    "POST /api/vault/lock",
    "GET /api/vault/readable-originals",
    "POST /api/vault/readable-originals/{vault_item_id}/remove",
    "GET /api/vault/status",
    "POST /api/vault/unlock",
    "POST /api/vault/unseal/{vault_item_id}",
    "GET /api/vault/verify/{vault_item_id}",
    "POST /api/watcher/pause-all",
    "GET /api/watcher/status",
    "GET /api/workload",
    "PATCH /api/workload",
    "POST /api/workload/run-now",
    "WS /ws/events",
)
