# Solid Engine v2 — Planned Upgrades & Agent Handoff Log

> **Frozen on 2026-12-13.** No longer updated: current state is in [`STATUS.md`](../../STATUS.md) and the rules are in [`AGENTS.md`](../../AGENTS.md).
>
> *(Previously:)* **Canonical Resume File:** Read this file together with [`AGENTS.md`](../AGENTS.md) and [`.agents/rules/`](../.agents/rules/) before starting any upgrade, and **update this file immediately after every upgrade** so the next agent or developer can pick up seamlessly from where work left off.

---

## 1. Agent Quick-Start & Mandatory Handoff Protocol

1. **Before Starting Work:**
   - Read this file (`docs/PLANNED_UPGRADES.md`), [`AGENTS.md`](../AGENTS.md), and the detailed acceptance criteria in [`docs/IMPROVEMENT_TASKS.md`](IMPROVEMENT_TASKS.md).
   - Never touch `Reference/` or commit `.env` / runtime artifacts (`.solid_cache/`, `.solid_quarantine/`, `.solid_vault/`, `.venv/`).
2. **After Completing Every Upgrade (Mandatory DoD):**
   - Update **Current Verified Baseline Snapshot** below (routes, optional modules, SQLAlchemy tables, LangGraph nodes, pytest & ruff counts).
   - Move the completed sequence from **Planned Upgrade Sequences** to **Completed Upgrade Log** (with exact files changed, new symbols/endpoints, and verified test output).
   - Update **Next Up — Pick Up Here** to point directly at the next unblocked sequence and exact target files.
   - Check off `[x]` in [`docs/IMPROVEMENT_TASKS.md`](IMPROVEMENT_TASKS.md) and sync [`docs/ARCHITECTURE_AND_GUIDE.md`](ARCHITECTURE_AND_GUIDE.md) / [`docs/TECH_STACK_REQUIREMENTS.md`](TECH_STACK_REQUIREMENTS.md) as needed.

---

## 2. Current Verified Baseline Snapshot

- **Last Updated:** `2026-12-13` (after **Sequence 28 — Docker-Free Native Runtime, Self-Detecting Setup Guide & Optional NVIDIA GPU Add-on**)
- **Repository Root:** `solid-engine/` (Git on `main`; baseline commit + Sequences 07–28 merged; work happens on short-lived branches merged back after the full check)
- **Verified Checks:**
  - `ruff check app tests scripts`: **All checks passed** (`0` errors)
  - `ruff format --check app tests scripts`: **clean** (`129` files formatted)
  - `scripts/verify_wiring.py`: **ALL CORE CHECKS PASSED**
    - Core FastAPI routes: **`13` registered** (`/api/health`, `/api/roots`, `/api/projects`, `/api/categories`, `/api/assets`, `/api/duplicates`, `/api/audit`, `/api/proposals`, `/api/search`, `/api/gpu/status`, `/api/usage/today`, `/api/dashboard/summary`, `/api/incidents`)
    - Optional drop-in modules: **`11 / 11` `INSTALLED`**
    - SQLAlchemy ORM tables: **`20` registered** (`12` core incl. `asset_chunks` & `system_incidents` + `5` optional module tables + `3` system tables: `app_settings`, `storage_volumes`, `backup_schedules`)
    - LangGraph `StateGraph`: compiled cleanly (**`11` nodes** incl. `rule_fastpath`)
  - `pytest` (`scripts/run_all_checks.py`): **`363 passed, 30 skipped`** (`test_e2e_pipeline.py` needs `RUN_LIVE_E2E=1`; DB route tests in `test_api_routes.py` need `RUN_DB_TESTS=1` + a `*test*` DB)
  - `pytest` with `RUN_DB_TESTS=1` against PostgreSQL 16 + pgvector (last run after Sequence 26): **`386 passed, 3 skipped`**
  - `RUN_LIVE_E2E=1` (`test_e2e_pipeline.py`, last run after Sequence 26): **`1 passed`**
  - Alembic `0001_initial_schema` → `0002_system_views` → `0003_text_source` → `0004_queue_transcripts` → `0005_embedding_model` → `0006_workload_control`: `upgrade head` → `check` ("No new upgrade operations detected") → `downgrade base` → `upgrade head` all clean on PostgreSQL 16 + pgvector
  - Frontend: `npm run typecheck` clean; `npm test` (`vitest`) **`31 passed`** (`smoke.test.tsx`, `chat.drawer.test.tsx`, `workflows.core.test.tsx`, `workflows.system.test.tsx`, `workload.panel.test.tsx`, `renewal.panel.test.tsx`); `npm run build` clean
- **Environment & Tooling Notes:**
  - **OS / Shell:** Windows + PowerShell 5.1 (`;` command separator + `$LASTEXITCODE` checks — do not use `&&` or `||`). Use `npm.cmd` / `npx.cmd` in PowerShell if execution policy blocks `.ps1` shims.
  - **Python Venv:** `solid-engine/backend/.venv` (`Python 3.12.10`, `-e ".[dev]"` installed).
  - **Frontend Deps:** `solid-engine/frontend/node_modules` installed via `npm.cmd install` (incl. `vitest`, `jsdom`, `@testing-library/*` dev deps). `npm audit --omit=dev`: 0 issues; dev-only advisories remain in `vite@5`/`esbuild` and `vitest@2`/`tinypool` (fixing needs a Vite major upgrade).
  - **Cold Import Latency:** `from app.main import app` takes ~25–90s cold on Windows; use `-u` and a generous timeout (`240s`) when running `scripts/run_all_checks.py`.
  - **PostgreSQL + Redis:** native `.solid_runtime/` runtime (`local` extra `pgserver` + pinned Redis via `python scripts/local_services.py start`, no Docker required).
  - **Tester agent:** `.claude/agents/tester.md` (Haiku, runs the checks and reports; told not to edit files).
  - **Remaining Workstation Gaps:** no NVIDIA GPU, Ollama or `gpu` extras; API keys are still placeholders.

---

## 3. Next Up — Pick Up Here

> **NEXT: `P3-4` personal setup (needs the user): choose the backup folder on the Backups page, add API keys to `.env`, optionally Install restic / rclone / Local AI.** All adaptive modules (Steps 1-9) are done.

| Task ID | Summary | Primary Target Files | Status |
| :--- | :--- | :--- | :--- |
| **P3-4** | Add real API keys to `.env` and choose a backup folder on the Backups page; optionally install AI extras / Ollama. Services and the file workflow are verified without Docker | `.env` | `[ ] NEXT (needs user)` |

---

## 4. Planned Upgrade Sequences (Remaining Backlog)

**Adaptive modules** (agreed 2026-12-12): every module runs at the best level the computer allows and falls back instead of failing; `services/system_check.py` (Step 1, done) decides the level; Steps 2 (reading scans), 3 (audio and video), 4 (search), 5 (sorting), 6 (duplicates), 7 (project chat) 8 (expiry dates) and 9 (backups, vault, cloud sync) are done. Nothing is downloaded without the user's OK (an Install button that asks first); private files never go to the cloud; NVIDIA only for GPU work (AMD/Intel count as processor-only); Windows first, design kept OS-neutral; Docker stays optional. Step 9 (backups, vault, cloud sync) is also done: best tool, then built-in Windows copy and encryption, else off with the reason.

Detailed acceptance criteria for every item live in [`docs/IMPROVEMENT_TASKS.md`](IMPROVEMENT_TASKS.md).

- **`P3-4`** (above): personal setup.
- **Rules, stage 2** (not started): suggest rules from similar file content, suggest-only at first. Needs the smart-search add-on (ask before downloading).

---

## 5. Completed Upgrade Log

### Sequence 28 — Docker-Free Native Runtime, Self-Detecting Setup Guide & Optional NVIDIA GPU Add-on (`DONE`)
- Removed `docker-compose.yml` and Docker container branches from `start.ps1`, `stop.ps1`, `start.sh` (LF preserved), `local_runtime.py`, `backup_runner.py`, and `system_check.py`. Native PostgreSQL 16 (`pgvector`) + Redis in `.solid_runtime/` is now the standard runtime (external `DATABASE_URL` servers remain supported).
- Added the opt-in `gpu` add-on (`addons.py`: PyTorch CUDA 12.4 + `sentence-transformers` + `docling`, guarded by `nvidia-smi` detection) so NVIDIA PCs can install GPU acceleration directly from the UI after confirmation.
- Added `build_recommendations()` and hardware flags (`nvidia_gpu`, `nvidia_vram_gb`, `cuda_ready`, `gpu_addon_recommended`) to `/api/system/check` (`system_check.py`), plus `<SetupGuideCard />` on Command Center (`DashboardPage.tsx`) and the `gpu` Install prompt on `SystemCheckPage.tsx`.
- **Verified:** updated `test_local_runtime.py` (`test_pg_dump_uses_system_binary_without_docker`), added 2 tests in `test_system_check.py` (hardware recommendations & `gpu` add-on), and 3 tests in `workflows.system.test.tsx` (`SystemCheckPage` GPU button & `SetupGuideCard`); `ruff check` & `ruff format --check` clean; `scripts/run_all_checks.py` (`363 passed, 30 skipped`); `npm.cmd run typecheck`, `npm.cmd test` (`31 passed`), `npm.cmd run build` clean.

### Sequence 27 — Any-PC Portability & Hardware-Agnostic Cleanup (`DONE`)
- Renamed `RTX3070TiManager` → `LocalGpuManager` (`backend/app/workers/gpu_service.py`, keeping backwards-compatible `RTX3070TiManager = LocalGpuManager` alias) and fixed `get_gpu_status()` to report the actual `self._whisper_size` (`small`/`base`/`medium`) instead of hardcoding `faster-whisper:medium`.
- Updated `backend/app/services/gpu_jobs.py` (`get_vlm_status`, `load_vlm`, `evict_vlm`) to query `local_ai.current_model()` (`qwen2.5:3b` on CPU/non-8GB systems, `qwen2.5vl:7b` on 8 GB+ NVIDIA CUDA) and match `<model>:latest` tags in Ollama `/api/ps`.
- Removed the hardcoded `8192` MB VRAM fallback in `frontend/src/pages/GpuPipelinePage.tsx` so CPU/AMD/Intel systems show **Processor only** (without fake `0.0 / 8.0 GB` bars) and show accurate Load/Evict notices for local text vs vision models.
- Updated `start.ps1` (`Find-Python` preferring Python 3.12/3.11/3.13, `npm.cmd install`, explicit `$LASTEXITCODE` checks) and `start.sh` (LF preserved, Python 3.12/3.11/3.13 selection), plus cleaned `RTX 3070 Ti` framing in `config.py`, `.env.example`, `routes_search.py`, `README.md`, `docs/ARCHITECTURE_AND_GUIDE.md`, `docs/TECH_STACK_REQUIREMENTS.md`, `docs/LAUNCHER_GUIDE.md`, `docs/PLANNED_UPGRADES.md`, and `HANDOVER.md`.
- **Verified:** 2 new backend unit tests (`test_system_views.py`: `LocalGpuManager` whisper size telemetry + `gpu_jobs` active model routing), 1 new frontend test (`workflows.system.test.tsx`: processor-only `GpuPipelinePage` without 8 GB VRAM); `ruff check` & `ruff format --check` clean; `scripts/run_all_checks.py` (`361 passed, 30 skipped`); `npm.cmd run typecheck`, `npm.cmd test` (`28 passed`), `npm.cmd run build` clean.

### Sequence 26 — Adaptive Backups, Vault and Cloud Sync, Step 9 (`DONE`)
- Backup place is chosen on the Backups page (`PATCH /api/backup/target`, stored in `app_settings`, overrides `BACKUP_TARGET_DIR`; validated: absolute, exists, writable, not inside a watched root or the app folder, or an rclone remote; no default folder, backups stay off until chosen). `GET /api/backup/target/suggestions` lists other drives with free space and OneDrive / Google Drive / Dropbox folders.
- One best tool (`choose_backup_method`): restic (versions, encrypted) -> robocopy (Windows) / rsync -> rclone copy -> off with the reason. Backs up active project folders plus watched roots read at `read`/`full` (not system folders; a project inside a backed-up root is covered by it). Subfolders set to `skip` or `list` are left out of every tool (robocopy `/XD`, rsync/rclone `--exclude`, restic `--exclude`) and out of verification; a subfolder set back to `read`/`full` inside one is still backed up. `local_only` folders reach a cloud place (rclone remote or sync folder) only inside restic, else skipped and listed. Copies are verified (size + time for all files, sha256 for 20 random + files under 1 MB up to 200; `rclone check` for remotes); mismatches raise an incident.
- restic setup (`POST /api/backup/restic/setup`, header `X-Solid-Confirm: setup`): generated 6x5 recovery key shown once, stored with `secret_store` (Windows DPAPI via `ctypes`, else a 0600 file under `.solid_cache/secrets/`), password only in the subprocess env; 409 on repeat. New Install add-ons `restic` and `rclone` (winget, ~30 / ~60 MB).
- DB dumps: verified with `pg_restore --list` before pruning; the newest N kept (setting "Database copies to keep", 1-365, default 14), older dumps and `.sha256` deleted only after verification (the app's own copies; nothing deleted and an incident when verification fails). rclone stage folder absolute under `.solid_cache/backup_stage/`, removed after a verified upload. Backup size (database copies and files) in `GET /api/backup/status`, cached 10 minutes.
- Schedules respect "Pause everything" and the workload guard: a blocked slot is retried every 5 minutes for 3 hours, then recorded as missed; the slot is claimed only when the run starts; one run at a time across the app and the worker (in-process lock plus Redis key `solid_engine:backup:running`, 3-hour expiry; 409 from the run endpoints, a busy scheduled slot is retried on the next tick). Unused `nightly_backup_job` removed.
- Vault: shredding removed (422 on `shred_original`/`confirm_token`); the original always moves to the hash-verified quarantine; `unseal` with `overwrite` moves the existing file to quarantine first. System check: `7z`/`winget` detected; backups off / reduced ("latest version only", add-on `restic`) / full; cloud falls back to a sync folder (add-on `rclone`).
- **Verified:** about 41 new backend tests (selector, verification, pruning only after verify, place validation, secret store, restic setup, sizes, schedules, add-ons, system check) plus 2 DB route tests (written, not yet run); 3 frontend tests (backup place, copies to keep, recovery-key modal) and a vault-without-shred check.

### Sequence 25 — Adaptive Expiry Dates, Step 8 (`DONE`)
- Files read at work level `read`/`full` get an expiry check after text extraction (`extract_and_embed_job`; never fails the job). Order: Claude Haiku (normal files only; image shrunk to 1568 px) -> local AI (private files and as backup; vision only when the model supports it; holds the heavy lock, skipped while the workload guard says busy) -> date patterns (always). AI runs only for files that look like expiry documents; answers are JSON validated strictly (real date 2000-2100, quoted evidence must be in the text) and cached in Redis by SHA-256 for 30 days. Private = local-only folder, sensitive pattern, or passport/ID/visa. The old direct Ollama call (`local_vlm_model`) is replaced by `local_ai`.
- Better patterns: whole text (preview plus all chunks), more keywords (valid to/through/till, good until/thru, expires, exp., end date, renews on, renewal due, next renewal, cover ends, coverage until, term ends), more shapes (`12th March 2027`, `March 2027`, `03/2027` = last day of month, two-digit years, unambiguous day/month), latest labelled date wins; issue/birth/signed dates are never matched.
- Saving never overwrites the user: rows that are `verified_by_user`, `RENEWED` or `DISMISSED` stay as they are; other rows change only when the date differs. New `PATCH /api/expiries/{id}` corrects date, title, type or reminder window and marks the row as checked; `POST /api/expiries/scan/{asset_id}` now uses the same detector, takes `use_ai` (replaces `use_local_vlm`) and returns `method`.
- `expiry_reminder_job` (daily 08:00): one `EXPIRY_REMINDER` event per row per mark (`reminder_days_before`, 30, 7, 0 days left), deduplicated in Redis. System check text for Expiry dates lists the real levels (full = local AI plus a Claude key). Renewal panel: edit date inline, Renewed, Dismiss, "You checked this"; requests moved into `api/client.ts`. No new dependencies, settings or migration.
- **Verified:** 60 new backend unit tests (patterns, levels and privacy, fallbacks, cache, saving rules, job hook, reminders, system check) and 2 frontend tests; the new `PATCH` route test (`test_api_routes.py`) needs `RUN_DB_TESTS=1` and was not run. Not done: no live run; a file skipped because the computer was busy is only re-checked the next time it is read or scanned by hand.
### Sequence 24 — Adaptive Project Chat, Step 7 (`DONE`)
- `POST /api/chat/ask` answers at the best level and falls back instead of failing: private context -> local AI -> passages; normal context -> local AI first on an NVIDIA 8 GB card, otherwise Claude Haiku -> DeepSeek -> local AI -> passages. Cap, open breaker, error, timeout or refusal moves to the next level (never a 500). Privacy is decided per file before the prompt is built (local-only folder, sensitive pattern in path/name/preview or the passage text, sensitive category); one private passage keeps the whole answer local.
- Retrieval merges meaning and word search with reciprocal rank fusion; context capped by `CHAT_MAX_CONTEXT_CHARS`; Claude call has no `temperature`, `max_tokens` = `CHAT_MAX_ANSWER_TOKENS`, effort low; local AI uses the model for this computer (text-only, 120 s, waits up to 20 s for the background lock). Response adds `method` and `note`; AI answers are cached in Redis for 24 h (`chat_cache.py`). The `enable_local_gpu=False` special case is gone.
- System check text for Project chat lists the real levels (Install button for local AI). Chat drawer: "Auto" / "This computer only", "Answered by ..." line and the note; sidebar pod shows "Processor only" and hides the VRAM bar when there is no graphics-card data (no invented RTX 3070 Ti / 8 GB).
- **Verified:** 31 new backend tests (level order, privacy, trimming, RRF, fallbacks, cache, request shapes, system check) and 5 frontend tests; DB-backed retrieval SQL (new `_load_privacy_facts` query, fused chunk/asset queries) not run by the worker (`RUN_DB_TESTS=1`). Not done: no live run.

### Sequence 23 — Adaptive Duplicates, Step 6 (`DONE`)
- Levels: exact copies (always) -> similar text (by meaning with the Smart search add-on, else shared words over the top 50 keyword candidates) -> similar photos (compared in PostgreSQL with `bit_count`, Python loop as fallback) -> comparison. "List only" files are never hashed. Thresholds moved to settings (`NEAR_TEXT_SIMILARITY_CPU`, `NEAR_TEXT_SIMILARITY`, `NEAR_IMAGE_MAX_HAMMING`, `NEAR_DUPLICATE_LIMIT`, `DUPLICATE_SWEEP_*`).
- `duplicate_sweep_job` (nightly 02:30): catches up older files in batches of 200 with a Redis cursor tied to the embedding model, stops on the workload guard or after 4 minutes.
- `POST /api/duplicates/{id}/diff` never fails for a missing level: saved summary -> Claude Haiku (normal files, key, under the cap) -> local AI -> plain `difflib` summary; any private member blocks the cloud; response has `method`. The old 400/403/429 are gone (404 for a missing group stays). The fingerprint of compared files lives in a hidden footer of `diff_summary` (no migration); `GET /api/duplicates` returns readable text plus `diff_method`. System check text lists what is available. Duplicates page: **Compare with AI** / **Summarise differences** for every group, with the method shown.
- **Verified:** about 21 new unit tests (`test_step6_duplicates.py`) and an updated frontend test; DB tests (`RUN_DB_TESTS=1`) not run by the worker, so the SQL `bit_count` query is only compile-checked. Not done: the catch-up does not yet compute missing photo fingerprints or run right after an add-on install (nightly only).

### Sequence 22 — Adaptive Sorting, Step 5 (`DONE`)
- Order per file: your rules, then a remembered answer for the same content (Redis, 30 days, keyed by SHA-256 + the projects on offer), then private files go to local AI and normal files to cloud AI (DeepSeek, else Claude Haiku). Cloud problems (spend cap, open circuit, error, refusal) fall back instead of failing: DeepSeek to local AI, Claude keeps the DeepSeek answer or goes to local AI. No key means local AI; no local AI means a quick guess; unsure files wait in the Inbox. The method used (`rule`/`cache`/`deepseek`/`claude`/`local_ai`/`guess`) is in graph state and in proposal payloads (`method`).
- Claude second opinion is now **Claude Haiku** (`claude-haiku-5-5`, $0.10 / $0.50 per 1M tokens; no `temperature`, `effort: low`, `max_tokens` 1024; images shrunk to 1568 px); DeepSeek `max_tokens` 400; cost rates are keyed by model id. One shared check (`services/classification.py`) validates every model answer (target must be an offered candidate, confidence clamped).
- Local AI (`services/local_ai.py`): cheap readiness check (2 s, cached 60 s) so a missing Ollama means an instant quick guess; vision model (`qwen2.5vl:7b`) only on an NVIDIA card with about 8 GB, else the text model `qwen2.5:3b` (`LOCAL_TEXT_MODEL`); holds the heavy-task lock and waits when the workload guard says the computer is busy. **Local AI only suggests**: its result is always a `LINK` proposal, even in auto mode. The quick guess is capped at 0.80 and never auto-links.
- New **Local AI** add-on (Install button on the Sorting module): installs Ollama with winget (Windows; other systems get a clear message), starts it, pulls the model with progress. No new dependencies, no migration.
- **Verified:** 38 new unit tests (routing for every key/privacy combination, fallbacks, cache, requests, add-on steps) and one new frontend test; DB tests (`RUN_DB_TESTS=1`) not run by the worker. Note: a local `.env` with `CLAUDE_MODEL=claude-sonnet-4-20250514` overrides the new default; change or remove that line.

### Sequence 21 — Workload Control (`DONE`)
- Work level per watched folder and subfolder (`full` / `read` / `list` / `skip`; `watched_roots.processing_level`, `folder_levels`, `assets.work_level`; migration `0006_workload_control`). System and program folders, program files and files over 500 MB (sound/video excepted) are listed only; listed folders are not watched live.
- Watching and scans only list; `read_new_files_job` (every 2 min, 4-min budget, 25 files) reads in batches. One heavy task at a time; worker at below-normal priority; guard waits while paused, on battery, outside the schedule (starting value: when idle 5 min) or busy. Image fingerprints moved from listing to reading; reading no longer blocks the worker loop; files whose folder is later skipped are not read; files in skipped folders are not marked missing.
- Approval switch (starting value: manual): confident matches wait in the Inbox as `LINK` or link-and-`MOVE` proposals; own rules still apply. `POST /api/proposals/decide-batch` (bulk approval for links only). "Pause everything" also stops reading and AI sorting. Dashboard: Background work panel, level picker, subfolder overrides, skip list, background scans.
- **Verified:** new unit and PostgreSQL tests (levels, caps, guard, batch reading, pause, Run now, manual approval with bulk approve through the real workflow); live run on a throwaway database in the browser: the real battery sensor held reading back, Run now read 2 files, the skipped folder and the installer were not opened, the worker ran below normal priority.

### Sequence 20 — Smart Search on Any Computer (`DONE`)
- `services/embeddings.py` picks the search model: BGE-M3 on an NVIDIA card (GPU add-on), else **Multilingual E5 small** (int8 ONNX, ~135 MB, English/Urdu/90+ languages) on half the processor threads, else none (keywords only). Small vectors are zero-padded to 1024 (cosine unchanged).
- Every vector records its model (`assets.embedding_model`, `asset_chunks.embedding_model`; migration `0005_embedding_model` marks existing ones `BAAI/bge-m3`). Search, project chat, project learning and near-duplicates compare only same-model vectors; near-duplicate line per model (BGE-M3 0.94, E5 0.97).
- `refresh_search_index_job` (every 5 min, 4-min budget) re-embeds files whose vectors came from another model or none, reusing stored text, so a new computer or new model rebuilds the index once in the background. System Check: Search level, Install button (`search` add-on), files ready by meaning.
- **Verified:** new tests (model choice, padding, fallback, real-model ranking incl. Urdu, same-model search and rebuild on PostgreSQL); live run on a throwaway database: 7 files indexed, `holiday in the mountains` → trip notes, `something to cook for dinner` → recipe, `electricity bill` (English or Urdu) → the Urdu note and the invoice; only the two near-identical reports grouped as near copies; a library marked as BGE-M3 was rebuilt by the job in one run.

### Sequence 19 — AI Models Kept in the App Folder (`DONE`)
- Downloaded models go to `.solid_models/` in the app folder (`MODELS_DIR`; git-ignored, ignored by the watcher): `config.py` sets `HF_HOME` there for every process, and transcription passes the folder explicitly. System Check shows the folder and the space it uses. Each app keeps its own copies; nothing goes to the user's `.cache`.
- **Verified:** tests; the 464 MB `small` model moved from the user folder and transcribed a voice memo offline (`HF_HUB_OFFLINE=1`) from the new place.

### Sequence 18 — Audio and Video Transcripts on Any Computer (`DONE`)
- `services/transcription.py` picks the speech model: `medium` on an NVIDIA card (whole file), else `small` (8 GB+ memory) or `base` on the processor, first 30 minutes per file. Models load only from the local cache (`local_files_only`); the graphics card falls back to the processor.
- Audio/video is marked `waiting_transcript` on indexing; `transcribe_waiting_files_job` (every 5 min, one file at a time, 20-min budget, 30-min timeout) fills in the text without changing status or links. Migration `0004_queue_transcripts` queues media indexed earlier.
- `services/addons.py` + System Check **Install** button: shows the download size, asks first, then `pip install` (`transcription` extra) and the model download run in the background with progress.
- **Verified:** new tests (model choice, 30-minute limit stops decoding, install only after the header/confirm, waiting audio transcribed without status change); live run on a throwaway database: Install downloaded the add-on and `small` model (566 MB, 86 s), a spoken voice memo (WAV) and a narrated video (MP4) were transcribed on the processor in 29 s and found by search, a silent MP3 was marked `no_text`. The live run caught PyAV 19 breaking faster-whisper 1.2, so the add-on pins `av<19` and System Check treats a wrong PyAV as not installed (Install repairs it).

### Sequence 17 — Reading Scans on Any Computer (`DONE`)
- `services/ocr.py` reads scanned PDFs (picture on each page, up to 20 pages) and photos with Docling when installed and Local AI is on, else **Windows' built-in text reader** (Windows 10/11, nothing to download; PowerShell + `Windows.Media.Ocr`), else the `tesseract` program, else marks them `waiting_ocr`. `read_waiting_files_job` (every 10 min) reads waiting files once a reader exists, changing only their text, never status or links.
- `assets.text_source` (migration `0003_text_source`) records how text was read; System Check counts waiting scans and rates Reading files Full with any reader. The migration also queues photos and text-less PDFs indexed earlier, so existing libraries get read too.
- **Verified:** new tests (including a real Windows OCR read of a scanned PDF); live run on a throwaway database: a 2-page scanned PDF and a tilted, blurred receipt photo were read and found by search, a photo without writing was marked `no_text`.

### Sequence 16 — System Check (`DONE`)
- `services/system_check.py` detects the hardware (NVIDIA card and VRAM, other graphics, memory, processor), optional add-ons, programs, local Ollama, API keys and backup settings, and rates 11 modules `full` / `reduced` / `off` with what they use now, why and what would raise them. `GET /api/system/check` (cached 5 min, `?refresh=true`, warmed at startup); **System Check** page in the app.
- Only reports for now: module behaviour changes come in the Adaptive modules steps (section 4).
- **Verified:** new backend and frontend tests; on this laptop (AMD graphics, no add-ons or keys) the page shows 2 Full, 6 Reduced, 3 Off and **Check again** works.

### Sequence 15 — Stop Button (`DONE`)
- **Stop app** on the dashboard (`StopAppButton.tsx`, `GET`/`POST /api/system/stop`, `services/app_control.py`) asks the launcher to shut everything down through `SOLID_STOP_FILE`. Hidden when the app was not started by `start.ps1` (manual start, `start.sh`).
- **Verified:** new backend and frontend tests; in the running app the button stopped the API, UI, worker, watcher, database and Redis.

### Sequence 14 — Desktop Shortcut (`DONE`)
- `create-shortcut.ps1` puts a **Solid Engine** shortcut with the logo (`frontend/public/logo.ico`) on the desktop. `start.ps1` now opens the window only when the app answers, shows the window again instead of starting a second copy, and reports failures or busy ports in a message box.
- **Verified:** started from the shortcut on Windows (window in 34s), clicked again while starting and while running, stopped with `stop.ps1`, and the busy-port message.

### Sequence 13 — Safer Learned Rules (`DONE`)
- A learned rule needs words shared by the confirmed file names (numbers, dates and words like "scan" or "copy" do not count), matches them as whole words, and starts switched off, marked **Suggested** on the Inbox screen. Approving a move now teaches too, using the folder the file arrived in. Older learned rules without words are switched off at startup.
- **Found:** the old folder comparison never matched Windows paths, so this PC had learned no rules; on other systems it would have tagged every file of one type in a folder.
- **Verified:** new tests (failed before the change) and a live run: two approved water bills suggested a rule; once switched on, a third bill matched and an unrelated file did not.

### Sequence 12 — CPU + Cloud API Mode, Tokenized Search/RAG & CPU Near-Text Dedup (`DONE`)
- **Tokenized CPU Search, RAG & Shingle Near-Text Dedup (`text_search.py`, `near_dedup.py`, `project_rag.py`):** Replaced literal substring `ILIKE` fallbacks with stopword-filtered tokenized keyword ranking (`extract_search_tokens`, `score_text_match`) across hybrid search and scoped RAG chunks/assets; added 3-word shingle Jaccard similarity (`compute_text_shingles`, `text_jaccard_similarity`) in `detect_near_text_duplicates` when `embedding is None`.
- **Runtime `enable_local_gpu` Toggle & Clean CPU Mode (`runtime_settings.py`, `routes_system.py`, `local_classifier.py`, `gpu_service.py`, `arq_worker.py`):** Exposed boolean `enable_local_gpu` in `app_settings` (`PATCH /api/settings/runtime`), synced worker processes via `apply_overrides_to_process(db)`, and skipped Ollama VLM / `sentence-transformers` cleanly when disabled (falling back to CPU heuristics and `local:cpu_excerpts` for sensitive RAG scopes).
- **UI (`client.ts`, `GpuPipelinePage.tsx`, `App.tsx`):** Added Compute Mode banner + toggle (`CPU + Cloud API Mode` vs `Local GPU + Cloud Mode`), hid VRAM/Ollama noise when disabled, and updated the sidebar telemetry pod.
- **Verified:** `ruff check` & `ruff format --check` clean; `scripts/run_all_checks.py` (`101 passed, 13 skipped`); `npm run typecheck`, `npm test` (`9 passed`), `npm run build` clean.

### Sequence 11 - Folder Removal Fix (`DONE`)
- Removing a watched folder with duplicates, proposals or tracked expiries returned an error. New `services/root_removal.py` drops the index records in one transaction, keeps files, audit entries (with `removed_proposal_id`) and expiries, and hands files inside another watched folder over to it. The confirm dialog says what is forgotten.
- **Verified:** two new route tests (failed before the fix), live E2E test, and removal of a busy folder in the running app.

### Sequence 10 — Run Without Docker + Windows Fixes (`DONE`)
- **Docker optional:** `local_runtime.py` + `scripts/local_services.py` run PostgreSQL 16 + pgvector (`local` extra) and Redis directly, data in `.solid_runtime/`; `start.ps1` / `stop.ps1` choose it automatically; backup and restore drill use the local `pg_dump` / `pg_restore`.
- **Bugs fixed:** approvals/sorting failed on Windows (psycopg on the Proactor loop, `event_loop.py`); first files sorted together collided creating checkpoint tables; indexing stopped when optional AI packages were missing; placeholder API keys caused cloud calls; DB backup dumped `POSTGRES_DB` instead of the database in `DATABASE_URL`; stop scripts left child processes running.
- **Verified live on Windows without Docker:** drop file → detected → rule match → proposal → approve → moved → undo; backup, restore drill, and a full `pg_restore` into an empty database.

### Sequence 09 — Test Isolation, Launcher Auto-Migrations, Frontend Workflow Tests & GitHub CI (`DONE`)
- **Test Isolation & Cleanup:** Added `backend/tests/conftest.py` (`_isolate_crash_log` autouse fixture patching `incidents.DEFAULT_CRASH_LOG_PATH` into `tmp_path`) + regression test in `test_p0_safety_and_resilience.py`; cleared stale synthetic entries from `.solid_cache/logs/crash_report.jsonl`; synced `docs/MASTER_WIRING_CHECKLIST.md`; removed 0-byte `Solid Engine Plan.md.txt`.
- **Launcher Auto-Migrations:** Updated `start.ps1`, `start.sh` (LF preserved), and `docs/LAUNCHER_GUIDE.md` to verify Postgres health and run `alembic upgrade head` automatically on startup.
- **Frontend Workflow Test Suite:** Added `frontend/src/__tests__/testUtils.ts`, `workflows.core.test.tsx` (`InboxAuditPage`, `DuplicatesPage`, `PersonalVaultPanel`), and `workflows.system.test.tsx` (`DrivesPage`, `GpuPipelinePage`, `BackupsPage`).
- **Verified:** `ruff check` & `ruff format --check` clean; `scripts/run_all_checks.py` (`88 passed, 9 skipped`, zero writes to `.solid_cache/logs/crash_report.jsonl`); `npm run typecheck`, `npm test` (`9 passed`), `npm run build` clean.

### Sequence 08 — Reference UI v2: System & Engine Views (`DONE`)
- **Scope:** Built the updated `Reference/solid_engine_control_center.html` design with real backend actions (no demo data).
- **Backend:** New `models_system.py` (`app_settings`, `storage_volumes`, `backup_schedules`; migration `0002_system_views`) and `routes_system.py`. Services: `runtime_settings.py` (spend cap & GPU idle seconds editable from the app, bounded, reset to `.env`; `cost_guard.can_spend_cloud` and `/api/usage/today` use the effective cap), `storage_volumes.py` (drive detection, read-only SHA-256 sweep that baselines unhashed files and raises `SHA256_MISMATCH` on same-timestamp changes, Windows safe eject that pauses roots first, reconnect), `gpu_jobs.py` (ARQ queue view, Redis pause flag honoured by `extract_and_embed_job`/backfill, Ollama VLM load under the heavy lock / evict), `backup_schedules.py` (editable schedules replace the fixed 04:00/Sunday crons via a 5-minute dispatcher; missed slots run once; snapshot history; restore drills that never touch live data), `ingestion.py` (files per day; browser drops streamed to a temp file and renamed without overwrite). Global watcher pause-all. `/api/audit` now returns `details`.
- **Frontend:** Views 8 Drives & Fleet, 9 AI & GPU Pipeline, 0 Backups & Restore; Command Center cards (drives, 7-day ingestion with `chart.js`, backups with Run all, live watchdog stream with pause-all); topbar Audit drawer (rollback, Export JSON) and Drop Files; sidebar Test VLM; Command Palette entries.
- **Verified:** `ruff` (`0` errors); `scripts/run_all_checks.py` (`87 passed, 9 skipped`); `RUN_DB_TESTS=1` on PostgreSQL 16 + pgvector (`95 passed, 1 skipped`); Alembic base↔head round-trip + `check` clean; `npm run typecheck`, `npm test` (`3 passed`), `npm run build` clean; new views and endpoints exercised in a browser against a live API (Redis/Ollama offline paths shown correctly).

### Sequence 07 — P3 Migrations, Expanded Tests & CI: `P3-1`, `P3-2`, `P3-3` (`DONE`)
- **`P3-1`:** Added `backend/alembic/versions/0001_initial_schema.py` (all 17 tables, 14 shared enum types created once up front, HNSW indexes); added `AUTO_CREATE_TABLES_DEV` (`config.py`, default `true` so existing launchers keep working) gating `create_tables_dev()` in `main.py`. Fixed two pre-existing Alembic bugs: `alembic.ini` loggers lacked `qualname` (every `alembic` command crashed), and `env.py` left the migration inside an uncommitted autobegun transaction (migrations silently rolled back).
- **`P3-2`:** Added `tests/test_api_routes.py` (opt-in `RUN_DB_TESTS=1` real-DB route tests via `httpx.AsyncClient`: roots CRUD + 409/404, reconcile, exact-dup detect/resolve/quarantine, audit rollback, projects/categories/link validation, health, dashboard, incidents) and `tests/test_migrations.py` (every ORM table has a migration). SafeExecutor, rollback hash guard, `detect_exact_duplicates`, and `apply_or_propose_node` invalid-ID cases were already covered by earlier sequences. Frontend: `typecheck` + `test` scripts, `vitest` jsdom config, `src/__tests__/smoke.test.tsx` (app shell renders with backend offline; `ErrorBoundary` fallback). The smoke test exposed an unhandled fetch rejection in `RenewalAlertsPanel.tsx`, now caught.
- **`P3-3`:** Baseline commit on `main`; added `.github/workflows/ci.yml` (backend: `ruff`, Alembic upgrade/check/downgrade, `verify_wiring.py`, `pytest` with a `pgvector/pgvector:pg16` service; frontend: `npm ci`, `typecheck`, `test`, `build`). CI has not run yet (repo not pushed).
- **Verified:** `ruff` (`0` errors); `scripts/run_all_checks.py` (`77 passed, 5 skipped`); with `RUN_DB_TESTS=1` on PostgreSQL 16 + pgvector (`81 passed, 1 skipped`); Alembic round-trip clean; `npm run typecheck`, `npm test` (`2 passed`), `npm run build` clean.

### Sequence 01 — Final Module Integration, DB Checksums & Anti-Bloat Rules (`DONE`)
- **Integrated 13th Drop-In Module:** Extracted & wired `routes_analytics.py`, `storage_analytics.py`, `test_storage_analytics.py`, `StorageQuarantinePanel.tsx`; deleted `module-quarantine-storage-analytics.zip` (`13/13` in `MASTER_WIRING_CHECKLIST.md`, `11/11` in `verify_wiring.py`).
- **Infrastructure & Governance:** Added `POSTGRES_INITDB_ARGS: "--data-checksums"` to `docker-compose.yml`; added `## 5. Anti-Bloat Architectural Guardrails` to `.agents/rules/01-upgrade-and-module-lifecycle.md`; added curated `T1`–`T6` teardown upgrades to `docs/IMPROVEMENT_TASKS.md`.
- **Verified:** `ruff check app tests scripts` (`0` errors); `scripts/run_all_checks.py` (`40 passed, 1 skipped`).

### Sequence 02 — P0 Critical Safety, Privacy & Anti-Loop Crash Reporting (`DONE`)
- **`P0-1` (`backend/app/services/executor.py`):** Verified `current_loc.exists()` and `compute_sha256(current_loc) == entry.sha256_after` **before** `_verified_move()` in `rollback_audit_log`.
- **`P0-2` (`backend/app/api/routes_graph.py`):** Enforced Privacy Gate (`check_cloud_diff_privacy` via `detect_sensitivity`) on `POST /api/duplicates/{group_id}/diff` (`403 Forbidden` if `local_only` or sensitive PII).
- **`P0-3` (`backend/app/graph/nodes.py`):** Added `parse_uuid_safe` + DB target existence check and `is_allowed_move_folder` path-containment guard in `apply_or_propose_node`.
- **`P0-4` (Anti-Loop & Crash Notifications):**
  - Backend: Added `SystemIncident` (`models_incidents.py`), `incidents.py` (redacted `.solid_cache/logs/crash_report.jsonl`, `CircuitBreaker`, `format_bug_report_markdown`, `record_incident`), `routes_incidents.py` (`/api/incidents`, `/resolve`, `/retry`), `@app.exception_handler(Exception)` in `main.py`, `WorkerSettings.max_tries = 3` + `AssetStatus.ERROR` in `arq_worker.py`, `FailureCooldownTracker` + `MANDATORY_IGNORE_GLOBS` in `daemon.py`, `recursion_limit=20` in `workflow.py`, `timeout=45.0` + `circuit_breakers` in `llm_clients.py`.
  - Frontend: Added `ErrorBoundary.tsx`, `SystemAlertsPanel.tsx` (Retry / Mark Resolved / Copy Bug Report), alert banner & badge in `App.tsx`, mounted in `DashboardPage.tsx`.
- **Verified:** `test_p0_safety_and_resilience.py` added; `ruff` (`0` errors); `scripts/run_all_checks.py` (`13` core routes, `16` DB tables, `51 passed, 1 skipped`).

### Sequence 03 — Wave 1 Upgrades: `T1`, `T2`+`P1-1`, `T3`+`P1-6` (`DONE`)
- **`T1` (`executor.py`, `feedback_learning.py`, `routes_rules.py`):** Added `MoveConflictPolicy` (`skip`, `rename_new`, `rename_existing`, `quarantine_existing`) to `SafeExecutor.move_asset` and dry-run `simulate_smart_rules` + `POST /api/rules/simulate`.
- **`T2` + `P1-1` (`models.py`, `schemas.py`, `routes.py`, `daemon.py`):** Added `use_polling` / `poll_interval_seconds` on `WatchedRoot`, `PATCH /api/roots/{root_id}`, and `RootWatchManager` supporting `PollingObserver` + 30s DB hot-reload in `run_watcher_daemon`.
- **`T3` + `P1-6` (`gpu_service.py`, `arq_worker.py`, `routes_search.py`, `project_rag.py`):** Added `DistributedGpuCoordinator` (Redis interactive priority guard + `heavy_lock` with offline fallback), `slice_batches` + `backfill_pending_assets_job`, and `publish_gpu_telemetry` / `get_merged_gpu_status`.
- **Verified:** `test_wave1_upgrades.py` added; `ruff` (`0` errors); `scripts/run_all_checks.py` (`58 passed, 1 skipped`).

### Sequence 04 — Remaining P1 Reliability Tasks: `P1-2`, `P1-3`, `P1-4`, `P1-5` (`DONE`)
- **`P1-2` (`reconciler.py`, `dedup.py`, `arq_worker.py`, `routes_ops.py`):** Offloaded `os.walk` (`_walk_root_files`), `stat`, and SHA-256/`blake2b`/`phash` computations via `asyncio.to_thread`; added `reconcile_root_job` + `?background=true` on `POST /api/roots/{root_id}/reconcile`.
- **`P1-3` (`state.py`, `workflow.py`, `nodes.py`):** Added `make_workflow_thread_id` (`asset-{asset_id}-{rand8}`) and propagated `thread_id` through LangGraph state into `ActionProposal.langgraph_thread_id`.
- **`P1-4` (`config.py`, `.env.example`, `extractors.py`):** Anchored `REPO_ROOT` (`Path(__file__).resolve().parents[2]`) for `.env` and `thumbnail_cache_dir`.
- **`P1-5` (`routes.py`, `routes_ops.py`):** Added `404` missing-parent + `409 Conflict` duplicate guards on `POST /api/categories` and `404` target validation on `POST /api/assets/{asset_id}/link`.
- **Verified:** `test_p1_reliability.py` added; `ruff` (`0` errors); `scripts/run_all_checks.py` (`65 passed, 1 skipped`).

### Sequence 05 — P2 Performance & Control Center UX: `P2-1`, `P2-2`, `P2-3`, `P2-4` (`DONE`)
- **`P2-1` (`routes_ops.py`, `dedup.py`):** Replaced 5 separate asset status counts with grouped `Asset.status` count query, batched `Asset.id.in_(...)` member/size loads in `get_dashboard_summary` & `list_open_duplicates`, and preloaded project folders + verified links once per `detect_exact_duplicates` cluster.
- **`P2-2` (`near_dedup.py`):** Projected only `(Asset.id, Asset.perceptual_hash, Asset.sha256)` during `detect_near_image_duplicates` scanning and hydrated full `Asset` ORM rows only for matching pairs.
- **`P2-3` (`HubPage.tsx`):** Wrapped `handleSearch`, `handleCreateProject`, `handleLink`, and `handleIndexAndClassify` in `try/catch/finally` with inline error notices and disabled loading/row busy states.
- **`P2-4` (`routes_ops.py`, `client.ts`, `DashboardPage.tsx`, `DuplicatesPage.tsx`, `InboxAuditPage.tsx`):** Added `POST /api/duplicates/{group_id}/ignore`, root Pause/Resume, Polling On/Off, & non-destructive Remove controls, duplicate card thumbnails + **Ignore Group** action, and editable `override_destination` input on `MOVE` proposals.
- **Verified:** `test_p2_performance_and_ops.py` added; `ruff` (`0` errors); `scripts/run_all_checks.py` (`70 passed, 1 skipped`).

### Sequence 05.5 — Approved Obsidian Control Center UI & WebP Logo Integration (`DONE`)
- **Logo & Reference Archiving:** Decoded approved WebP logo from `solid_engine_control_center.html` to `frontend/public/logo.webp` (`4,840` bytes, `RIFF....WEBP` verified) and archived `solid_engine_control_center.html` into `Reference/`.
- **Obsidian Theme & PWA (`index.html`, `manifest.json`, `tailwind.config.js`, `index.css`):** Configured `class="dark"`, `color-scheme: dark`, `accent-color`, `scrollbar-color` + WebKit fallback, Inter / Plus Jakarta Sans / JetBrains Mono font setup, `.surface-card` / `.surface-inset` / `.nav-item` / `.live-dot` utilities, and modal `<dialog>` `overscroll-behavior: contain` styling.
- **7-View Obsidian App Shell & Command Palette (`App.tsx`, `CommandPalette.tsx`, `client.ts`):** Upgraded navigation rail (`Command Center`, `Projects & Hub`, `Inbox & Smart Rules`, `Duplicates & Diff`, `Cloud Offload`, `Personal Vault`, `Quarantine & Space`), added live Hardware Telemetry Pod (GPU VRAM + Cloud Spend Guard), topbar quick-search + Quick Scan, native `<dialog>` `⌘K` Command Palette (`closedby="any"` + outside-click fallback), and `SmartRule` / `simulateRules` / `vaultStatus` API methods.
- **Page Upgrades (`DashboardPage.tsx`, `HubPage.tsx`, `InboxAuditPage.tsx`, `DuplicatesPage.tsx`):** Applied Obsidian bento/card styling across all views and added the Smart Rules list + read-only Dry-Run Simulator (`POST /api/rules/simulate` with `MoveConflictPolicy`) in `InboxAuditPage.tsx`.
- **Verified:** `npm.cmd install` + `npm.cmd run build` (`tsc && vite build`, `0` errors, built in `4.15s`); `ruff check app tests scripts` (`0` errors); `scripts/run_all_checks.py` (`70 passed, 1 skipped`).

### Sequence 06 — Wave 2 Architectural Teardown Upgrades: `T4`, `T5`, `T6` (`DONE`)
- **`T4` (`models.py`, `extractors.py`, `arq_worker.py`, `project_rag.py`, `client.ts`, `ProjectChatDrawer.tsx`):** Added `AssetChunk` (`asset_chunks` table with `Vector(1024)` + HNSW index), Markdown heading + PDF page-number chunking (`chunk_markdown_text`, `chunk_pdf_pages`, `chunk_plain_text`), chunk embedding storage in `extract_and_embed_job`, chunk-first RAG retrieval (`build_chunk_rag_context`, `_retrieve_scoped_chunks`), and `· p.{page} · § {heading}` citation badges in `ProjectChatDrawer.tsx`.
- **`T5` (`config.py`, `.env.example`, `backup_runner.py`, `routes_backup.py`, `arq_worker.py`):** Added optional `restic` snapshot & `--read-data-subset=5%` verification (`run_restic_backup`, `run_restic_check`, `POST /api/backup/restic/snapshot`, `POST /api/backup/restic/check`, `weekly_restic_check_job` Sunday 05:00 UTC cron), feature-gated via `shutil.which("restic")`.
- **`T6` (`cli_audits.py`, `routes_ops.py`, `client.ts`, `DuplicatesPage.tsx`):** Added optional read-only `czkawka_cli` adapter (`run_czkawka_audit` for `similar_videos`, `broken_files`, `bad_extensions`), `GET /api/audits/cli/status`, `POST /api/audits/cli/run`, and **Deep Media & Integrity Audit** card in `DuplicatesPage.tsx`.
- **Verified:** `test_wave2_upgrades.py` added; `ruff` (`0` errors); `npm.cmd run build` (`0` TS errors, `5.69s`); `scripts/run_all_checks.py` (`13` core routes, `11/11` optional modules, `17` SQLAlchemy tables, `76 passed, 1 skipped`).

---

## 6. Standard Verification Commands (PowerShell 5.1)

Run from `<repo>/backend`:

```powershell
.\.venv\Scripts\ruff.exe check app tests scripts
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
.\.venv\Scripts\python.exe -u scripts/run_all_checks.py
```

When Node/`npm` is available on `PATH`, also run from `solid-engine/frontend`:

```powershell
npm run build
```
