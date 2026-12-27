# Solid Engine v2 — Architecture

Solid Engine v2 is a zero-loss local data guardian, deduplicator, hybrid semantic search engine, and Project/Personal knowledge linker built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Redis + ARQ**, **LangGraph**, a **hardware-adaptive local worker** (CPU or optional NVIDIA CUDA), **Claude Haiku** (primary cloud) / **DeepSeek** (backup), and a **React + TypeScript + Tailwind** Web Control Center.

---

## 1. Safety Invariants

All non-negotiable zero-loss, privacy, HITL, spend-guard, GPU lock, and self-watch invariants live in [`AGENTS.md` §8](../AGENTS.md#8-safety-invariants-never-weaken-these).

- **App history cleanup:** `retention_cleanup_job` (05:10, caught up if the PC was off; `services/retention.py`) cleans only the app's own records: resolved incidents after 90 days, saved steps of sorting runs that finished over 30 days ago (never one with an open approval), thumbnails of files that were purged, sealed in the vault or no longer listed, and cloud calls older than a year, which become one total per month and model in `api_usage_monthly`. The audit log is never cleaned.
- **Database dump retention:** the one deliberate deletion of backups is redundant `db_snapshots` dumps (and `.sha256`) beyond `keep_db_copies` (default 14, 1–365), deleted only after the newest dump passes SHA-256 and `pg_restore --list`. Without a backup place, nightly dumps go beside the database (`DATA_DIR` or `.solid_runtime/db_snapshots`).

---

## 2. System Architecture & Processing Pipeline

```mermaid
flowchart TD
    FS["Local Watched Folders"] -->|"watchdog 4s debounce"| W["Watcher Daemon (app/watcher/daemon.py)"]
    CRON["Nightly 03:00 (local time) / Manual"] --> REC["Reconciler (app/watcher/reconciler.py)"]
    W -->|"Enqueue via Redis"| INGEST["ARQ: ingest_file_job"]
    REC -->|"upsert_single_file"| DEDUP["3-Stage Exact Dedup (size -> fast_hash -> sha256)"]
    INGEST --> DEDUP
    INGEST -->|"AssetStatus.NEW"| EXTRACT["ARQ: extract_and_embed_job"]

    EXTRACT -->|"CPU First: txt/md/code/docx/pypdf"| CPUEXT["extract_content_cpu (extractors.py)"]
    CPUEXT -->|"needs_ocr = True"| DOCLING["services/ocr.py: Docling / Windows OCR / Tesseract"]
    CPUEXT -->|"needs_transcription = True"| WHISPER["waiting_transcript -> faster-whisper (transcription.py)"]
    CPUEXT --> EMBED["services/embeddings.py: BGE-M3 (CUDA) or E5 small (ONNX CPU)"]
    DOCLING --> EMBED
    WHISPER --> EMBED

    EMBED -->|"Save vector + INDEXED"| NEARDEDUP["Near-Dedup: pgvector & pHash"]
    NEARDEDUP -->|"Enqueue"| CLASSIFY["ARQ: classify_asset_job"]

    CLASSIFY --> LG_CTX["LangGraph: load_context -> rule_fastpath"]
    LG_CTX -->|"SmartRule hit"| APPLY["apply_or_propose"]
    LG_CTX -->|"No rule hit"| PRIV["privacy_gate"]
    PRIV -->|"Redis cache hit"| APPLY
    PRIV -->|"local_only / PII / unverified image / no key"| LOCAL["local_vlm_classify (Ollama or quick guess)"]
    PRIV -->|"Non-sensitive & Claude key set"| CLAUDE["claude_escalate (Claude Haiku: primary)"]
    PRIV -->|"Non-sensitive & only DeepSeek key"| DS["deepseek_classify (DeepSeek: backup)"]
    CLAUDE -->|"answer"| APPLY
    CLAUDE -->|"refusal / cap / error"| DS
    DS -->|"answer"| APPLY
    DS -->|"cap / error / no answer"| LOCAL
    LOCAL -->|"always a LINK proposal"| APPLY

    APPLY -->|"conf < 0.85"| INBOX["Park in AssetStatus.INBOX"]
    APPLY -->|"conf >= 0.85, no move"| LINKED["Auto-create AssetLink (LINKED)"]
    APPLY -->|"conf >= 0.85 + move"| HITL["ActionProposal + interrupt()"]
    HITL -->|"User Approves"| EXEC["SafeExecutor.move_asset + AuditLog"]
```

### Key Subsystems

- **Watcher & Reconciler (`app/watcher/daemon.py`, `reconciler.py`, `services/workload.py`):**
  - 4 s debounce on `enabled=True` roots (`list`/`skip` folders skip live watching and update on the nightly 03:00 scan).
  - Scans and watching only *list* files; `read_new_files_job` reads them in background batches at below-normal priority under the workload guard (not paused, plugged in, schedule `anytime`/`idle`/`night`, PC not busy).
  - Mandatory ignores (`MANDATORY_IGNORE_GLOBS` in `hashing.py`): `.solid_*`, `.git`, `node_modules`, `__pycache__`, `.venv`, temp files.
  - Unreadable folders are reported (one `SCAN_FOLDERS_SKIPPED` incident per scan), files in them are not marked missing, a file locked by another program is retried on each scan, a failed approved move marks its proposal `FAILED` with a clear reason and can be sorted again, and Windows long paths use the `\\?\` form (`hashing.openable_path`).
  - Folder guard (`services/folder_guard.py`): a folder that is, holds or sits inside the app folder, `DATA_DIR`, the models folder or the backup place is refused when added; at startup an already watched one is paused (not deleted) with a `ROOT_UNSAFE_PAUSED` incident.
  - Project containers (`is_project_container=True`) index only top-level `README*` / `*.md` inside project subfolders.
  - Cloud placeholders (Windows offline/recall-on-access, macOS dataless) are listed only unless `READ_ONLINE_ONLY_FILES` is on; backups skip them (`robocopy /XA:O`).
  - Signed `.solid_root` marker (`services/root_marker.py`): missing/mismatched markers stop scans (`ROOT_NOT_RECOGNISED` incident); `services/relocate.py` re-points moved drive letters after a verified DB dump.
  - A file renamed or moved outside the app, inside the same watched folder, keeps its record and links: it is matched by `size_bytes + fast_hash` + `sha256` against a record whose old path is empty (`EXTERNAL_MOVE_DETECTED`). `sha256` is recorded when a file is read and filled in for older records by `fill_missing_hashes_job`. Listed and cloud-only files are never hashed, so their renames are not recognised.
  - A `MISSING` file that returns or is found again gets its earlier status back (`status_before_missing`); one whose content changed is read again.
  - An approval that cannot run never looks done: a refused destination leaves the proposal waiting, a file renamed or changed since it was proposed becomes `OUT_OF_DATE`, and unanswered proposals expire (04:15, caught up if the PC was off).
- **3-Stage Exact & Near Deduplication (`hashing.py`, `dedup.py`, `near_dedup.py`, `duplicate_sweep.py`, `duplicate_compare.py`):**
  - Exact: `size_bytes` → `blake2b` 16-byte `fast_hash` → streaming `sha256` (`WorkLevel.LIST` files are never hashed).
  - Near-Text: `pgvector` cosine similarity (BGE-M3 `0.94`, E5 `0.97`) or 3-word shingle Jaccard (`>= 0.78`) without vectors; Near-Image: 64-bit pHash Hamming distance `<= 4`.
  - Nightly `duplicate_sweep_job` (02:30) catches up older files; `duplicate_compare.py` compares via saved summary → Claude Haiku → local AI → `difflib` (private members keep the group local).
- **Expiry Dates (`services/expiry_tracker.py`, `routes_expiry.py`):**
  - Runs during `extract_and_embed_job` on `read`/`full` files (never fails the job); order: Claude Haiku (normal files, image shrunk to 1568 px) → local AI → date regexes.
  - AI runs only on expiry-like docs; answers are strict-validated (`expires_on`, `document_type`, `title`, `evidence` in text) and cached 30 days in Redis; `verified_by_user` / renewed / dismissed rows are never overwritten.
  - `expiry_reminder_job` (08:00 daily) emits deduplicated `EXPIRY_REMINDER` events at `reminder_days_before`, 30, 7, and 0 days.
- **Hardware-Adaptive Worker & Hybrid Search (`workers/gpu_service.py`, `near_dedup.py`, `text_search.py`):**
  - CUDA: resident `BAAI/bge-m3` FP16 (`~1.5 GB` VRAM) + `_heavy_lock`-guarded `Docling` OCR / `faster-whisper` with idle eviction (`GPU_IDLE_UNLOAD_SECONDS=120`).
  - CPU fallback: `intfloat/multilingual-e5-small` ONNX or keyword-only search, Windows OCR / Tesseract, `faster-whisper` `small`/`base` (30 min cap).
  - Hybrid search combines active-model `pgvector` cosine distance and tokenized keyword ranking via Reciprocal Rank Fusion (`k = 60`).
- **LangGraph, Privacy & Cost Guard (`app/graph/`, `services/privacy.py`, `cost_guard.py`, `llm_clients.py`):**
  - Uses `AsyncPostgresSaver` keyed by `thread_id = "asset-{asset_id}-{rand8}"`.
  - Sorting chain: `SmartRule` → Redis sort cache (30 days) → privacy gate → Claude Haiku (primary) → DeepSeek (backup) → local AI (always `LINK` proposal) → quick guess (capped `0.80`) → `INBOX`.
  - `cost_guard.py` enforces `DAILY_API_SPEND_CAP_USD` and logs token usage in `api_usage_logs`; `llm_clients.py` caps concurrent cloud calls to 2 per process.

---

## 3. Module Map

- `backend/app/api/`: FastAPI routers (`routes*.py`) and Pydantic schemas (`schemas.py`).
- `backend/app/db/`: SQLAlchemy 2.0 ORM models (`models*.py`), async session (`session.py`), default seeds (`seed.py`).
- `backend/app/graph/`: LangGraph `StateGraph`, nodes, and `AsyncPostgresSaver` setup.
- `backend/app/services/`: Reusable domain logic (`privacy.py`, `executor.py`, `hashing.py`, `dedup.py`, `near_dedup.py`, `extractors.py`, `ocr.py`, `transcription.py`, `embeddings.py`, `llm_clients.py`, `cost_guard.py`, `expiry_tracker.py`, `backup_runner.py`, `personal_vault.py`, `cloud_reconciliation.py`, `incidents.py`, `local_runtime.py`, etc.).
- `backend/app/watcher/` & `workers/`: `watchdog` daemon, directory reconciler, ARQ background jobs (including hourly catch-up for missed daily jobs), and GPU manager.
- `backend/alembic/` & `scripts/`: Schema migrations (`alembic/versions/`) and `local_services.py` / `verify_wiring.py` / `run_all_checks.py`.
- `frontend/src/`: React Control Center (`pages/`, `components/`, `api/`, `__tests__/`).
- `tools/` & `tests/`: Repo CLI utilities (`agent_board`, `machine_setup`, `trial_copy`) and their pytest suites.

---

## 4. Database Schema (`backend/app/db/models*.py`)

PostgreSQL 16 + `pgvector` (`alembic/versions/`):

| Domain | Tables |
| --- | --- |
| **Core & Assets** | `watched_roots`, `assets`, `asset_chunks`, `projects`, `categories`, `asset_links` |
| **Dedup & HITL** | `duplicate_groups`, `duplicate_members`, `action_proposals`, `audit_logs`, `api_usage_logs`, `api_usage_monthly` |
| **Modules** | `smart_rules`, `tracked_expiries`, `vault_items`, `cloud_remote_items`, `cloud_reconciliation_records` |
| **System & Ops** | `app_settings`, `storage_volumes`, `backup_schedules`, `system_incidents`, plus LangGraph checkpoint tables |

- **Default Categories (`seed.py`):** Sensitive (`is_sensitive=True`): `Finance`, `Identity`, `Health`; Standard: `Learning`, `Media`, `Home`.
- **Asset Lifecycle (`AssetStatus`):** `NEW` → `INDEXED` → `LINKED` or `INBOX` (plus `QUARANTINED`, `MISSING`, `ARCHIVED`, `ERROR`).

---

## 5. REST & WebSocket API (`http://localhost:8000/docs`)

Interactive OpenAPI/Swagger UI at `http://localhost:8000/docs` is the authoritative endpoint reference.

- **Security guards:** `TrustedHostMiddleware` restricts HTTP to `localhost` / `127.0.0.1` / `[::1]`; non-GET mutations require `X-Solid-Request: 1` (`403` otherwise); `POST /api/system/stop` requires `X-Solid-Confirm: stop`; `/ws/events` refuses foreign `Origin` headers.
- **Router modules (`backend/app/api/`):**
  - `routes.py`: health, watched folders (incl. relocate), projects, categories.
  - `routes_ops.py`: dashboard summary, manual scan, file list and linking, duplicates, audit, rollback, CLI audits.
  - `routes_search.py`: GPU status, indexing one file, search.
  - `routes_graph.py`: classify, proposals (decide, bulk decide, sort again), duplicate compare, today's spend.
  - `routes_rules.py`: SmartRules, dry-run simulate, project centroid.
  - `routes_health.py`: project health. `routes_analytics.py`: storage analytics, quarantine queue and purge.
  - `routes_preview.py`: preview, thumbnail, diff. `routes_timeline.py`: project timeline, weekly digest.
  - `routes_rag.py`: chat over your files. `routes_expiry.py`, `routes_vault.py`, `routes_backup.py`, `routes_cloud.py`, `routes_incidents.py`, `routes_workload.py`: their own modules.
  - `routes_system.py`: system check, add-ons, stop, runtime settings and API keys, drives, GPU queue and local model, usage breakdown, backup schedules and restore tests, file drop, watcher pause.
  - `routes_ws.py`: live events.

---

## 6. Configuration (`backend/app/config.py`, `.env.example`)

All runtime settings are centralized in `Settings` (`backend/app/config.py`) with defaults and placeholders in `.env.example` (never read `os.environ` ad hoc):
- **Infrastructure & Paths:** `DATABASE_URL`, `REDIS_URL`, `DATA_DIR`, `MODELS_DIR`, `AUTO_CREATE_TABLES_DEV`.
- **Cloud & Local AI:** `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `DAILY_API_SPEND_CAP_USD`, `ENABLE_LOCAL_GPU`, `GPU_IDLE_UNLOAD_SECONDS`, `LOCAL_AI_*`.
- **Privacy, Safety & Retention:** `PRIVATE_CATEGORIES_STAY_LOCAL`, `CLOUD_CONSENT_MIN_TEXT_CHARS`, `QUARANTINE_MIN_AGE_DAYS`, `PROPOSAL_EXPIRY_DAYS`, `INCIDENT_RETENTION_DAYS`, `CHECKPOINT_RETENTION_DAYS`, `USAGE_DETAIL_RETENTION_DAYS`, `STALE_ASSET_MINUTES`, `READ_ONLINE_ONLY_FILES`, `BACKUP_INCLUDE_QUARANTINE`. A quarantine purge shows a preview first, and a cloud-offloaded file is purged only after its cloud copy is re-checked against the checksum recorded at offload; if the cloud cannot be reached or differs, the file is left out. When a file is sealed in the vault, its readable original is kept for `VAULT_ORIGINAL_HOLD_DAYS` (7); after that the vault page offers to remove it, and only a second click does it (never automatic).

---

## 7. Web Control Center (`frontend/`)

Served via Vite on `http://localhost:5173` (proxying `/api` and `/ws` to `:8000`) with `⌘K` `CommandPalette`, global `ErrorBoundary`, and `X-Solid-Request: 1` injected via `api/requestGuard.ts`:
- **Command Center (`DashboardPage.tsx`):** setup/DB-place/relocation prompts, Stop app, system alerts, drives/backups/watchdog overview, VRAM + spend pod, renewal alerts, watched folders (`local_only`, `sync_warning`, `work_level`).
- **Projects & Hub (`HubPage.tsx`):** hybrid search, projects, categories, timeline digests, Inbox linking.
- **Inbox & Smart Rules (`InboxAuditPage.tsx`):** "Needs your OK" cloud-consent list, HITL proposals (with `OUT_OF_DATE`/`EXPIRED` + "Sort again"), SmartRules + dry-run simulation, `AuditLog` + 1-click Rollback.
- **Operations & System Views:** `DuplicatesPage.tsx` (diff + quarantine), `CloudReconciliationPanel.tsx`, `PersonalVaultPanel.tsx`, `StorageQuarantinePanel.tsx`, `DrivesPage.tsx`, `GpuPipelinePage.tsx` (`PRIVATE_CATEGORIES_STAY_LOCAL` + spend cap), `BackupsPage.tsx` (backup target, restic, DB restore check, schedules), `SystemCheckPage.tsx` (module levels + add-on installs).

---

## 8. Running, Testing & Crash Reporting

- **Install & run:** [`SETUP.md`](SETUP.md). **Pre-merge checks & CI:** [`AGENTS.md` §7](../AGENTS.md#7-checks) (full CI runs daily on `main` and on demand; PRs run `check_pr_rules.py`).
- **Anti-loop guarantees:** ARQ jobs retry up to 3 times (`30s`, `2m`) before `AssetStatus.ERROR`; `stale_asset_sweep_job` runs every 30 min (`STALE_ASSET_MINUTES=120`); watcher uses mandatory `.solid_*` ignores + per-path failure cooldowns; LangGraph is acyclic with `recursion_limit`; `services/incidents.py` tracks DB/Redis/GPU outages (one incident each) and open breakers pause work: a database-outage failure re-queues the job after 60 s instead of failing the file, jobs defer 60 s while Redis is open, GPU OCR returns no text while open.
- **3-Layer Crash Reporting:**
  1. **PostgreSQL (`system_incidents`):** surfaced via `GET /api/incidents`, `POST /api/incidents/{id}/resolve`, and `POST /api/incidents/{id}/retry` (resolved incidents cleaned after 90 days).
  2. **Offline Fallback (`.solid_cache/logs/crash_report.jsonl`):** rotating redacted JSON-lines written even when DB/API is unreachable.
  3. **Control Center UI:** global `ErrorBoundary`, top alert banner, and 1-click **Copy Bug Report** (secrets and sensitive previews stripped).
