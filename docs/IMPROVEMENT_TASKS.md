# Solid Engine v2 — Improvement Tasks & Roadmap

Prioritized engineering backlog derived from a codebase audit of `backend/` and `frontend/`. Follow the invariants and verification steps in [`AGENTS.md`](../AGENTS.md) when implementing any item.

---

## P0 — Critical Safety & Privacy Fixes

- [x] **P0-1: Verify SHA-256 *before* moving in `SafeExecutor.rollback_audit_log`**
  - **Location:** `backend/app/services/executor.py` (`SafeExecutor.rollback_audit_log`, lines 160–165)
  - **Why:** `_verified_move(current_loc, restore_loc)` currently executes *before* checking `if entry.sha256_after and sha_before != entry.sha256_after:`. If a quarantined or moved file was modified on disk after the original action, rollback moves the modified file on disk first and then raises `SafeExecutionError` without committing the DB update.
  - **Acceptance Criteria:**
    - Check `current_loc.exists()` and compare `compute_sha256(current_loc)` against `entry.sha256_after` *before* calling `_verified_move()`.
    - Add a regression test in `backend/tests/` verifying that a post-action modified file aborts without moving on disk.

- [x] **P0-2: Enforce Privacy Gate on `POST /api/duplicates/{group_id}/diff`**
  - **Location:** `backend/app/api/routes_graph.py` (`generate_near_duplicate_diff`)
  - **Why:** The endpoint sends `extracted_text_preview` from both duplicate members to Anthropic Claude (`compare_near_duplicates_with_claude`) without checking `WatchedRoot.local_only` or `detect_sensitivity()`, allowing sensitive or local-only files to leak to a cloud API.
  - **Acceptance Criteria:**
    - Load each member's `WatchedRoot` and run `detect_sensitivity(asset.full_path, asset.filename, asset.extracted_text_preview or "", root.local_only)` for both assets before calling Claude.
    - Return HTTP `403 Forbidden` (or local-only fallback notice) if either asset is `local_only` or sensitive.

- [x] **P0-3: Validate LLM `target_id` and `suggested_move_folder` in `apply_or_propose_node`**
  - **Location:** `backend/app/graph/nodes.py` (`apply_or_propose_node`)
  - **Why:** A hallucinated or malformed `target_id` from DeepSeek/Claude will raise `ValueError` inside `uuid.UUID(target_id)` or insert a dangling `AssetLink.target_id` that does not exist in `projects`/`categories`. Likewise, an arbitrary `suggested_move_folder` is accepted without verifying it resides under a registered `WatchedRoot` or `Project.canonical_folder`.
  - **Acceptance Criteria:**
    - Parse `target_id` safely and verify the target row exists in `projects` or `categories` (otherwise park the asset in `AssetStatus.INBOX`).
    - Validate that any `suggested_move_folder` resolves inside an active `Project.canonical_folder` or `WatchedRoot.root_path`, ignoring unsafe/outside paths.

- [x] **P0-4: Anti-Loop Retry Caps, Circuit Breakers & Centralized Crash Notification System**
  - **Location:** `backend/app/db/models.py`, `backend/app/main.py`, `backend/app/workers/arq_worker.py`, `backend/app/watcher/daemon.py`, `backend/app/graph/workflow.py`, `frontend/src/App.tsx`, `frontend/src/pages/DashboardPage.tsx` (design spec: `docs/ERROR_HANDLING_AND_RESILIENCE.md`)
  - **Why:** Currently ARQ jobs, watcher events, and LangGraph calls lack bounded retry caps, failure cooldowns, and a centralized incident store/UI alert banner—meaning repeated failures or crashes can loop or go unnoticed without an easy diagnostic report.
  - **Acceptance Criteria:**
    - Add `system_incidents` table + `GET /api/incidents`, `POST /api/incidents/{id}/resolve`, and `POST /api/incidents/{id}/retry` endpoints, plus redacted `.solid_cache/logs/crash_report.jsonl` offline fallback logging.
    - Cap ARQ job retries to 3 attempts (transitioning exhausted assets to `AssetStatus.ERROR`), add per-path failure cooldown in `daemon.py`, and set explicit `recursion_limit` + LLM HTTP timeouts + circuit breakers.
    - Add a global React Error Boundary (`App.tsx`), persistent unresolved-incident alert banner/badge, and **System Alerts & Crash Log** panel (`DashboardPage.tsx`) with 1-click redacted **Copy Bug Report**.

---

## P1 — Reliability, Async & Correctness

- [x] **P1-1: Hot-reload `WatchedRoot` changes in `run_watcher_daemon`**
  - **Location:** `backend/app/watcher/daemon.py` (`run_watcher_daemon`)
  - **Why:** Watched folders are queried only once at daemon startup; adding, disabling, or deleting a root in the Control Center has no effect on real-time watching until the daemon is restarted.
  - **Acceptance Criteria:**
    - Periodically (e.g., every 30s) sync active `WatchedRoot` rows with `observer` watches (scheduling new roots and unscheduling removed/disabled roots).

- [x] **P1-2: Prevent FastAPI event-loop blocking during reconciliation & hashing**
  - **Location:** `backend/app/api/routes_ops.py` (`trigger_reconcile`), `backend/app/watcher/reconciler.py` (`reconcile_root`), `backend/app/services/dedup.py`
  - **Why:** `POST /api/roots/{root_id}/reconcile` runs `os.walk()` and synchronous SHA-256 / `blake2b` / `phash` I/O directly on the FastAPI async event loop, which stalls concurrent API requests and risks HTTP timeouts on large directories.
  - **Acceptance Criteria:**
    - Wrap blocking file hashing/extraction I/O in `asyncio.to_thread()` and/or support enqueueing reconciliation to ARQ with a job status response.

- [x] **P1-3: Avoid LangGraph `thread_id` collisions on re-classification**
  - **Location:** `backend/app/graph/workflow.py` (`run_file_workflow`), `backend/app/graph/nodes.py` (`apply_or_propose_node`), `backend/app/graph/state.py`
  - **Why:** Both `run_file_workflow` and `ActionProposal.langgraph_thread_id` hardcode `f"asset-{asset_id}"`. Re-classifying an asset reuses the same checkpoint thread history and risks resuming or conflicting with prior `ActionProposal` state.
  - **Acceptance Criteria:**
    - Generate a unique per-run `thread_id` (e.g., `f"asset-{asset_id}-{uuid.uuid4().hex[:8]}"`), pass it into state/config, and store that exact `thread_id` on the created `ActionProposal`.

- [x] **P1-4: Make `.env` and thumbnail cache paths CWD-independent**
  - **Location:** `backend/app/config.py` (`env_file="../.env"`), `backend/app/services/extractors.py` (`thumbnail_cache_dir=".solid_cache/thumbnails"`)
  - **Why:** Relative paths break or scatter `.solid_cache/` folders if `uvicorn`, `arq`, `python -m app.watcher.daemon`, or `pytest` is launched from outside `backend/`.
  - **Acceptance Criteria:**
    - Anchor `env_file` using `Path(__file__).resolve().parents[2] / ".env"` and add a configurable `thumbnail_cache_dir` setting in `app/config.py`.

- [x] **P1-5: Harden API validation & root management endpoints**
  - **Location:** `backend/app/api/routes.py` (`create_category`), `backend/app/api/routes_ops.py` (`link_asset_manually`)
  - **Why:** Duplicate `(parent_id, name)` categories trigger an unhandled `IntegrityError` (500), `link_asset_manually` does not verify `target_id` exists in `projects`/`categories`, and `WatchedRoot` lacks an update endpoint (`PATCH /api/roots/{root_id}`) to toggle `enabled` or `local_only`.
  - **Acceptance Criteria:**
    - Return `409 Conflict` for duplicate categories and `404 Not Found` for nonexistent manual link targets.
    - Add `PATCH /api/roots/{root_id}` for updating `enabled`, `local_only`, `is_project_container`, and `ignore_globs`.

- [x] **P1-6: Share ARQ worker GPU telemetry with FastAPI**
  - **Location:** `backend/app/workers/gpu_service.py` (`RTX3070TiManager.get_gpu_status`), `backend/app/api/routes_search.py` (`get_gpu_status`)
  - **Why:** `extract_and_embed_job` loads `BAAI/bge-m3`, `Docling`, and `faster-whisper` inside the ARQ worker process, whereas `GET /api/gpu/status` inspects `gpu_manager` inside the separate FastAPI process (`loaded_models` will appear empty unless `/api/search` loaded the embedder in-process).
  - **Acceptance Criteria:**
    - Periodically publish worker GPU status (loaded models + VRAM stats) to Redis with a short TTL and merge/read it in `GET /api/gpu/status`.

---

## P2 — Performance & Control Center UX

- [x] **P2-1: Eliminate N+1 database queries in Dashboard, Duplicates & Dedup**
  - **Location:** `backend/app/api/routes_ops.py` (`get_dashboard_summary`, `list_open_duplicates`), `backend/app/services/dedup.py` (`_score_context`)
  - **Why:** `get_dashboard_summary` and `list_open_duplicates` execute `await db.get(Asset, member.asset_id)` inside nested loops over every duplicate member, and `get_dashboard_summary` runs 8 separate `COUNT` queries.
  - **Acceptance Criteria:**
    - Batch-load member `Asset` rows in a single `WHERE Asset.id.in_(...)` query and cache/preload `Project.canonical_folder` per dedup pass.

- [x] **P2-2: Scale `detect_near_image_duplicates` beyond full-table ORM loads**
  - **Location:** `backend/app/services/near_dedup.py` (`detect_near_image_duplicates`)
  - **Why:** Currently loads all image `Asset` ORM rows (including `embedding` and `extracted_text_preview`) into Python memory on every indexed image.
  - **Acceptance Criteria:**
    - Project only `(Asset.id, Asset.perceptual_hash, Asset.sha256)` (or compute Hamming distance in PostgreSQL) and hydrate only matched `Asset` rows.

- [x] **P2-3: Add error handling & in-flight loading states across `HubPage.tsx`**
  - **Location:** `frontend/src/pages/HubPage.tsx` (`handleSearch`, `handleCreateProject`, `handleLink`, `Index & Classify` button)
  - **Why:** Uncaught rejections in `HubPage.tsx` fail silently without updating `notice`, and buttons allow duplicate clicks while indexing/classifying is in flight.
  - **Acceptance Criteria:**
    - Wrap all async handlers in `try/catch/finally`, surface errors via `notice`, and track per-row busy state on `Index & Classify` and link selectors.

- [x] **P2-4: Complete UI controls for existing & missing workflows**
  - **Location:** `frontend/src/pages/DashboardPage.tsx`, `DuplicatesPage.tsx`, `InboxAuditPage.tsx`, `backend/app/api/routes_ops.py`
  - **Why:** `DELETE /api/roots/{root_id}` is implemented in the backend (`routes.py`) but not exposed in `DashboardPage.tsx`; `DuplicateGroupStatus.IGNORED` has no endpoint or UI button; `GET /api/assets/{asset_id}/thumbnail` and `SideBySideDiffModal` are wired for pairs, though card-level thumbnails in the duplicate list are not yet shown; and `override_destination` supported by `POST /api/proposals/{id}/decide` has no input in `InboxAuditPage.tsx`.
  - **Acceptance Criteria:**
    - Add remove/toggle controls for watched roots in `DashboardPage.tsx`.
    - Add `POST /api/duplicates/{group_id}/ignore` and an **Ignore Group** action in `DuplicatesPage.tsx`.
    - Render asset thumbnail previews directly on duplicate member cards in `DuplicatesPage.tsx` (using existing `GET /api/assets/{asset_id}/thumbnail`).
    - Allow editing `override_destination` before approving `MOVE` proposals in `InboxAuditPage.tsx`.

---

## P3 — Testing, Migrations, CI & Developer Experience

- [x] **P3-1: Generate initial Alembic migration and gate dev auto-table creation**
  - **Location:** `backend/alembic/versions/`, `backend/app/main.py` (`lifespan`)
  - **Why:** `alembic/versions/` currently has only `.gitkeep`, and `lifespan` unconditionally calls `create_tables_dev()`, bypassing versioned Alembic schema tracking.
  - **Acceptance Criteria:**
    - Generate and verify the initial `alembic` migration against `pgvector/pgvector:pg16`.
    - Gate `create_tables_dev()` behind an explicit `AUTO_CREATE_TABLES_DEV=false` / dev config flag.

- [x] **P3-2: Expand automated test coverage (`backend/tests/` & `frontend/`)**
  - **Location:** `backend/tests/`, `frontend/package.json`
  - **Why:** Current tests (`test_segment_2.py`, `test_segment_3.py`, `test_segment_4.py`) cover core helpers only; DB workflows, API routes, rollback safety, and UI components are untested.
  - **Acceptance Criteria:**
    - Add backend tests for `SafeExecutor` (`move_asset`, `quarantine_asset`, `rollback_audit_log` hash-mismatch guard), `detect_exact_duplicates`, `apply_or_propose_node` invalid-ID handling, and FastAPI endpoints via `httpx.AsyncClient`.
    - Add `typecheck` (`tsc --noEmit`) and basic component/smoke tests to `frontend/package.json`.

- [x] **P3-3: Initialize Git repository & add CI workflow**
  - **Location:** `solid-engine/.github/workflows/ci.yml`
  - **Why:** No `.git` repo or CI pipeline exists yet to enforce `ruff`, `pytest`, and `tsc && vite build` automatically.
  - **Acceptance Criteria:**
    - Initialize Git inside `solid-engine/` (verifying `.gitignore` excludes `.env`, `.venv/`, `.solid_cache/`, `.solid_quarantine/`, `node_modules/`).
    - Add a GitHub Actions workflow running `ruff check app tests`, `pytest`, and `npm run build`.

- [ ] **B1: Removing a watched folder fails once its files have history**
  - **Location:** `DELETE /api/roots/{root_id}` (`app/api/routes.py`); found by `tests/test_e2e_pipeline.py` cleanup.
  - **Why:** `duplicate_members`, `duplicate_groups`, `action_proposals` and `tracked_expiries` still reference the folder's assets, so the request returns 500. Run that test on its own migrated database (`test_api_routes.py` drops the tables).
  - **Acceptance Criteria:** Removing a folder succeeds without touching files on disk and keeps the audit history; `RUN_LIVE_E2E=1` passes.

- [ ] **P3-4: Complete local workstation runtime setup**
  - **Location:** Local workstation (`solid-engine/.env`)
  - **Why:** The app now runs without Docker and was verified end to end; what is left is personal setup.
  - **Acceptance Criteria:**
    - Add real `DEEPSEEK_API_KEY` / `ANTHROPIC_API_KEY` and `BACKUP_TARGET_DIR` to `.env`, then check a real file is classified by the cloud models.
    - Optional: install the `gpu` extras (CPU on this machine) for semantic search, and Ollama for local AI classification of sensitive files.

---

## Architectural Teardown Upgrades (Post-P0)

Curated from `Reference/solid_engine_12_repo_architectural_teardown_anti_bloat_guide.html` and adjusted to match Solid Engine's multi-process (`FastAPI` + `ARQ`) and database architecture:

### Wave 1 — Pure Python & Low-Risk Upgrades
- [x] **T1: Rule dry-run simulation & explicit move/rename conflict policies (`organize` pattern)**
  - **Location:** `backend/app/api/routes_rules.py`, `backend/app/services/feedback_learning.py`, `backend/app/services/executor.py`
  - **Acceptance Criteria:**
    - Add `POST /api/rules/simulate` (`dry_run=True`) returning proposed links/moves without touching disk.
    - Support explicit conflict modes (`skip`, `rename_new`, `rename_existing`, `quarantine_existing`) in `SafeExecutor.move_asset()`.

- [x] **T2: Per-root USB/NAS `PollingObserver` fallback (`paperless-ngx` pattern; combine with `P1-1`)**
  - **Location:** `backend/app/db/models.py` (`WatchedRoot`), `backend/app/watcher/daemon.py`
  - **Acceptance Criteria:**
    - Add optional `use_polling` / `poll_interval_seconds` on `WatchedRoot` so removable USB/NAS roots use `watchdog.observers.polling.PollingObserver` while local SSDs stay on native OS events, alongside `P1-1` hot-reload.

- [x] **T3: Cross-process Redis GPU priority lock & sliced background backfill (`paperless-local-ai` pattern)**
  - **Location:** `backend/app/workers/gpu_service.py`, `backend/app/workers/arq_worker.py`
  - **Why:** FastAPI (`/api/search`, `/api/chat/ask`) and ARQ (`extract_and_embed_job`) run in separate processes, so an in-process `asyncio.Lock` alone cannot coordinate VRAM across them.
  - **Acceptance Criteria:**
    - Coordinate interactive vs. background GPU work via a Redis-backed priority lock and yield between bulk backfill batches (`10–15` files) so interactive search/chat stays responsive.

### Wave 2 — Schema & Optional CLI Adapters
- [x] **T4: Page- and heading-anchored RAG chunks (`khoj` / `paperless-ai` pattern)**
  - **Location:** `backend/app/db/models.py`, `backend/alembic/versions/`, `backend/app/services/extractors.py`, `backend/app/services/project_rag.py`
  - **Why:** Currently `Asset` stores a single document-level `embedding` and 4,000-char `extracted_text_preview`; jumping to exact PDF page numbers or Markdown headings requires chunk-level storage (~250–350 LOC + migration).
  - **Acceptance Criteria:**
    - Add an `asset_chunks` table (`asset_id`, `chunk_index`, `page_number`, `heading`, `content`, `embedding Vector(1024)` + HNSW index) with an Alembic migration.
    - Populate chunks in `extractors.py` and surface `page_number`/`heading` in `ProjectChatDrawer` citations.

- [x] **T5: Optional `restic` encrypted snapshot adapter (`restic` pattern)**
  - **Location:** `backend/app/services/backup_runner.py`, `backend/app/api/routes_backup.py`
  - **Acceptance Criteria:**
    - Feature-gate via `shutil.which("restic")`; support `restic backup` + scheduled `restic check --read-data-subset=5%` into local or `rclone:` repositories without re-implementing chunking in Python.

- [x] **T6: Optional `czkawka_cli` video-similarity & corrupt-file audit (`czkawka` pattern)**
  - **Location:** `backend/app/services/near_dedup.py` (or new `cli_audits.py`), `backend/app/api/routes_ops.py`
  - **Acceptance Criteria:**
    - Feature-gate via `shutil.which("czkawka_cli")`; invoke JSON CLI audits for similar videos, corrupt files, and mismatched extensions and surface findings in the Duplicate/Health UI without rewriting dedup in Rust.
