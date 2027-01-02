"""Which parts of the app are modules that can be switched off, and what each one holds.

This is the one list the on and off switches read. A route or background job that is not in a
module is always on, and is named in ALWAYS_ON_ROUTES or ALWAYS_ON_JOBS, so a new one has to
be placed here on purpose (`tests/test_module_registry.py`). Everything is on until the owner
switches it off (`PUT /api/modules/{module_key}`).

Never a module: the file catalogue and watcher, the safe mover, quarantine, audit and undo, the
privacy gate, the spending guard, approvals, the folder guard, incidents and health, System
check with its add-ons, and settings.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.links import BackupFacts, backup_facts, learn_from_approval, match_rules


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
class SwitchedCall:
    """A call into a module from outside its own routes, which the switch has to change."""

    caller: str  # a worker job, or what the owner was doing
    module: str
    call: str  # the function called, or the job queued
    when_off: str
    file: str | None = None  # the core or entry file that imports `call`, under app/


@dataclass(frozen=True)
class AlwaysCall:
    """A call into a module that runs even while the module is off."""

    file: str  # under app/
    module: str
    call: str
    why: str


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
            "GET /api/sorting/accuracy",
            "POST /api/sorting/projects/{project_id}/limit",
            "POST /api/sorting/projects/{project_id}/limit/not-now",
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
            "GET /api/rules/export",
            "POST /api/rules/import",
            "POST /api/projects/{project_id}/recompute-centroid",
        ),
        jobs=("rule_suggestions_job",),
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
            "GET /api/new-computer",
            "POST /api/new-computer/place",
            "POST /api/new-computer/open",
            "POST /api/new-computer/load",
            "POST /api/new-computer/remove-copy",
            "POST /api/new-computer/dismiss",
            "POST /api/backup/run",
            "POST /api/backup/restic/snapshot",
            "POST /api/backup/restic/check",
            "PATCH /api/backup/schedules/{schedule_id}",
            "POST /api/backup/schedules/{schedule_id}/run",
            "PATCH /api/backup/drill",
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
            "POST /api/cloud/read-again/{record_id}",
            "POST /api/cloud/offload/{record_id}",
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
    Module(
        "search",
        "Search",
        routes=(
            "POST /api/search",
            "GET /api/searches",
            "POST /api/searches",
            "DELETE /api/searches/{search_id}",
            "POST /api/searches/{search_id}/run",
        ),
    ),
    Module(
        "chat",
        "Project chat",
        needs=("search",),
        routes=(
            "POST /api/chat/ask",
            "GET /api/chat/conversations",
            "POST /api/chat/conversations",
            "GET /api/chat/conversations/{conversation_id}",
            "PATCH /api/chat/conversations/{conversation_id}",
            "DELETE /api/chat/conversations/{conversation_id}",
        ),
    ),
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
    "note_database_job",
    "catch_up_skipped_steps_job",
    "retention_cleanup_job",
    "fill_missing_hashes_job",
    "fill_photo_facts_job",
    "read_again_job",
)

SWITCHED_CALLS: tuple[SwitchedCall, ...] = (
    SwitchedCall(
        "reading a file",
        "expiry-dates",
        "detect_expiry_for_asset",
        "not called; the file is marked and the catch-up job does it when this is on again",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "reading a file",
        "duplicates",
        "detect_near_text_duplicates",
        "not called; the file is marked and the catch-up job compares it when this is on again",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "reading a file",
        "duplicates",
        "detect_near_image_duplicates",
        "not called; the file is marked and the catch-up job compares it when this is on again",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "scanning a file",
        "duplicates",
        "detect_exact_duplicates",
        "not called; the file is marked and the catch-up job compares it when this is on again",
        "watcher/reconciler.py",
    ),
    SwitchedCall(
        "reading a file",
        "sorting",
        "classify_asset_job",
        "not queued; the file is marked and the catch-up job queues it when this is on again",
    ),
    SwitchedCall(
        "stale_asset_sweep_job",
        "sorting",
        "classify_asset_job",
        "indexed files are left alone and never marked as failed",
    ),
    SwitchedCall(
        "approving a cloud send",
        "sorting",
        "classify_asset_job",
        "the approval is kept and the file marked; the catch-up job queues it, so nothing is sent meanwhile",
    ),
    SwitchedCall(
        "classify_asset_job",
        "sorting",
        "run_file_workflow",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall("classify_asset_job", "rules", "match_smart_rules", "sorting runs without rules"),
    SwitchedCall(
        "rule_suggestions_job",
        "rules",
        "suggest_and_check",
        "the job skips itself",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "approving", "rules", "learn_from_approval", "the approval works; nothing is learned"
    ),
    SwitchedCall(
        "linking a file by hand",
        "rules",
        "record_user_feedback",
        "the link works; nothing is learned",
        "api/routes_ops.py",
    ),
    SwitchedCall(
        "removing a wrong link",
        "rules",
        "recompute_project_centroid",
        "the link is removed; the project is not learned again",
        "api/routes_ops.py",
    ),
    SwitchedCall(
        "purging an offloaded file",
        "cloud-storage",
        "fetch_rclone_inventory",
        'no cloud call; the purge is refused with "Cloud storage is switched off, so the cloud copy cannot be checked", never counted as checked',
    ),
    SwitchedCall(
        "duplicate_sweep_job",
        "duplicates",
        "run_duplicate_sweep",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "expiry_reminder_job",
        "expiry-dates",
        "run_expiry_reminders",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "run_backup_schedules_job",
        "backups",
        "run_due_schedules",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "run_backup_schedules_job",
        "backups",
        "run_due_drill",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "run_backup_schedules_job",
        "backups",
        "seed_default_schedules",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "weekly_restic_check_job",
        "backups",
        "run_restic_check",
        "the job is skipped",
        "workers/arq_worker.py",
    ),
    SwitchedCall(
        "catch_up_daily_jobs_job", "duplicates", "duplicate_sweep_job", "the job skips itself"
    ),
    SwitchedCall(
        "catch_up_daily_jobs_job", "expiry-dates", "expiry_reminder_job", "the job skips itself"
    ),
    SwitchedCall(
        "catch_up_skipped_steps_job",
        "duplicates",
        "detect_exact_duplicates",
        "not called",
        "workers/arq_worker.py",
    ),
    SwitchedCall("catch_up_skipped_steps_job", "sorting", "classify_asset_job", "not queued"),
)

ALWAYS_CALLS: tuple[AlwaysCall, ...] = (
    AlwaysCall(
        "api/routes_sealed_backups.py",
        "backups",
        "runner",
        "the clean-up of readable copies is never switched off",
    ),
    AlwaysCall(
        "api/routes_sealed_backups.py",
        "backups",
        "sealed_copies",
        "looks for readable copies; removes one only after a yes",
    ),
    AlwaysCall(
        "api/routes_sealed_backups.py",
        "vault",
        "personal_vault",
        "opens the sealed copy once before anything is removed",
    ),
    AlwaysCall(
        "api/routes_settings_file.py",
        "rules",
        "screen_check",
        "a rule from a settings file passes the same check as on the screen",
    ),
    AlwaysCall(
        "api/routes_settings_file.py",
        "rules",
        "files",
        "reads the rules to write them into the file",
    ),
    AlwaysCall(
        "api/routes_update.py",
        "backups",
        "backup_running",
        "asks only: an update waits for a backup",
    ),
    AlwaysCall(
        "api/routes_modules.py",
        "vault",
        "vault_session",
        "locks the vault when it is switched off",
    ),
    AlwaysCall(
        "workers/arq_worker.py",
        "duplicates",
        "ACTIVE_DEDUP_STATUSES",
        "a list of statuses; nothing of the module runs",
    ),
    AlwaysCall(
        "main.py", "backups", "seed_default_schedules", "tidying at startup; runs no backup"
    ),
    AlwaysCall(
        "main.py",
        "backups",
        "clear_left_over_copies",
        "removes the restore test's own leftover copies; runs no backup",
    ),
    AlwaysCall(
        "main.py",
        "cloud-storage",
        "clear_upload_copies",
        "removes the app's own leftover upload copies; sends nothing",
    ),
    AlwaysCall(
        "main.py",
        "rules",
        "disable_broad_learned_rules",
        "tidying at startup; only turns risky rules off",
    ),
    AlwaysCall(
        "main.py",
        "vault",
        "clear_open_check_leftovers",
        "removes opened copies a check left behind",
    ),
    AlwaysCall(
        "api/routes_proposals.py",
        "sorting",
        "resume_file_workflow",
        "approvals are never switched off",
    ),
    AlwaysCall(
        "main.py",
        "sorting",
        "prepare_workflow_tables",
        "approvals need these tables",
    ),
    AlwaysCall(
        "workers/arq_worker.py",
        "sorting",
        "prepare_workflow_tables",
        "approvals need these tables",
    ),
)

ALWAYS_ON_ROUTES: tuple[str, ...] = (
    "GET /api/analytics/ingestion",
    "GET /api/analytics/storage",
    "GET /api/assets",
    "GET /api/names/similar",
    "POST /api/names/similar/different",
    "POST /api/settings-file",
    "GET /api/diagnostics",
    "GET /api/file-map/search",
    "POST /api/file-map/export",
    "GET /api/file-map/maps",
    "POST /api/file-map/maps",
    "DELETE /api/file-map/maps/{map_id}",
    "POST /api/settings-file/preview",
    "POST /api/settings-file/take",
    "POST /api/assets/{asset_id}/index",
    "POST /api/assets/{asset_id}/allow-cloud",
    "POST /api/assets/{asset_id}/keep-private",
    "POST /api/assets/{asset_id}/link",
    "DELETE /api/assets/{asset_id}/link/{target_type}/{target_id}",
    "GET /api/assets/{asset_id}/preview",
    "POST /api/assets/{asset_id}/show-in-folder",
    "GET /api/assets/{asset_id}/thumbnail",
    "GET /api/audit",
    "POST /api/audit/{audit_id}/rollback",
    "POST /api/audits/cli/run",
    "GET /api/audits/cli/status",
    "GET /api/activity",
    "GET /api/activity/export",
    "GET /api/sent",
    "GET /api/sent/export",
    "GET /api/backup/schedules",
    "GET /api/backup/snapshots",
    "POST /api/backup/snapshots/{audit_id}/restore-test",
    "GET /api/backup/drill",
    "POST /api/backup/drill/run",
    "GET /api/backup/folders",
    "GET /api/backup/health",
    "GET /api/backup/running",
    "GET /api/backup/status",
    "GET /api/categories",
    "POST /api/categories",
    "GET /api/dashboard/summary",
    "GET /api/drives",
    "POST /api/drives/refresh",
    "GET /api/drives/{volume_id}",
    "POST /api/drives/{volume_id}/eject",
    "POST /api/drives/{volume_id}/reconnect",
    "POST /api/drives/{volume_id}/verify",
    "POST /api/folders/pick",
    "GET /api/gpu/jobs",
    "POST /api/gpu/queue",
    "GET /api/gpu/status",
    "GET /api/gpu/vlm",
    "POST /api/gpu/vlm/evict",
    "POST /api/gpu/vlm/load",
    "GET /api/health",
    "GET /api/move/check",
    "POST /api/move/accept",
    "POST /api/move/cancel",
    "POST /api/move/dismiss",
    "GET /api/incidents",
    "POST /api/incidents/{incident_id}/resolve",
    "POST /api/incidents/{incident_id}/retry",
    "GET /api/modules",
    "PUT /api/modules/{module_key}",
    "GET /api/move-sets/{set_id}",
    "POST /api/move-sets/{set_id}/decide",
    "POST /api/move-sets",
    "GET /api/move-sets/latest",
    "POST /api/move-sets/{set_id}/undo",
    "GET /api/projects",
    "POST /api/projects",
    "POST /api/projects/naming-example",
    "PUT /api/projects/{project_id}/naming",
    "GET /api/proposals",
    "POST /api/proposals/decide-batch",
    "POST /api/proposals/{proposal_id}/decide",
    "POST /api/quarantine/purge",
    "POST /api/quarantine/purge-preview",
    "GET /api/quarantine/queue",
    "GET /api/roots",
    "POST /api/roots",
    "GET /api/roots/file-counts",
    "GET /api/roots/relocations",
    "GET /api/roots/to-find",
    "POST /api/roots/{root_id}/find",
    "POST /api/roots/{root_id}/find/look",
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
    "POST /api/system/addons/{key}/stop",
    "GET /api/system/check",
    "GET /api/system/database-place",
    "POST /api/system/database-place/private",
    "GET /api/system/stop",
    "POST /api/system/stop",
    "GET /api/system/update",
    "POST /api/system/update",
    "POST /api/system/update/check",
    "POST /api/system/update/pick",
    "GET /api/usage/breakdown",
    "GET /api/usage/today",
    "GET /api/vault/backup-copies",
    "POST /api/vault/backup-copies/remove",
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


def fill_links() -> None:
    """Connect the parts that may not import each other (`app/links.py`); run at every start."""
    from app.modules.backups import runner
    from app.modules.rules import feedback_learning

    backup_facts.fill(
        BackupFacts(runner.is_cloud_target, runner.restic_is_set_up, runner.find_old_copies)
    )
    match_rules.fill(feedback_learning.match_smart_rules)
    learn_from_approval.fill(feedback_learning.learn_from_approval)
