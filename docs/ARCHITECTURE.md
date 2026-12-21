# Solid Engine v2 — Architecture

Solid Engine v2 is a zero-loss local data guardian, deduplicator, semantic search engine, and Project/Personal knowledge linker built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Redis + ARQ**, **LangGraph**, a **hardware-adaptive local worker** (runs on any CPU/RAM PC, with optional NVIDIA CUDA acceleration), **DeepSeek**, **Claude**, and a **React + TypeScript + Tailwind** Web Control Center.

---

## 1. Zero-Loss Safety Invariants

Every component is built around non-destructive, auditable file management:

1. **Zero Silent Deletions (`MISSING` Lifecycle):** Files that vanish from disk (via `watchdog` deletion events or nightly reconciliation) are never purged from PostgreSQL. They transition to `AssetStatus.MISSING` with `missing_since` timestamped, and are automatically recovered if detected elsewhere via `sha256`.
2. **Pre/Post SHA-256 Verified Moves (`SafeExecutor`):** File moves (`os.replace` on same filesystem, or copy-verify-unlink via `.solid_tmp` across devices) compute SHA-256 before and after transfer and refuse to overwrite existing destinations (auto-suffixing `_1`, `_2`, ...).
3. **Quarantine Vault Soft-Deletes:** Resolving duplicates or quarantining files moves redundant copies to `<watched_root>/.solid_quarantine/YYYY-MM-DD/<asset_id>_<filename>` rather than hard-deleting them.
4. **Immutable Audit Ledger & 1-Click Rollback:** Every `MOVE` and `QUARANTINE` writes an `audit_logs` record with `sha256_before`, `sha256_after`, `source_path`, `dest_path`, and `reversible=True`. `POST /api/audit/{audit_id}/rollback` verifies the current file hash matches `sha256_after`, restores the file to its original path, restores its previous `AssetStatus`, and appends a `ROLLBACK` audit entry.
5. **Zero-Orphan `INBOX` Triage:** Files whose classification confidence falls below `AUTO_LINK_CONFIDENCE_THRESHOLD` (`0.85`) are parked in `AssetStatus.INBOX` for 1-click manual linking (`POST /api/assets/{asset_id}/link`), never dropped or silently misfiled. In **manual approval mode** (the starting mode) confident matches also wait there as `LINK` (or link-and-`MOVE`) proposals; the user's own switched-on rules still apply.
6. **Privacy Gate (Local-Only Enforcement):** Files under a `WatchedRoot` with `local_only=True`, or files matching sensitive patterns (`passport`, `cnic`, `nadra`, `ssn`, `iban`, `routing_number`, `bank_statement`, `tax_return`, `medical`, `prescription`, `lab_report`, `password`, `recovery_key`, `private_key`), are routed exclusively to the local heuristic/GPU path and never sent to DeepSeek or Claude. Backups follow the same rule: a `local_only` folder is copied to a cloud place only inside an encrypted restic repository, otherwise it is skipped and listed.
7. **Human-in-the-Loop (HITL) Disk Moves:** Metadata links (`AssetLink`) at `>= 0.85` confidence apply automatically, whereas any AI-suggested physical disk move creates an `ActionProposal` and pauses the LangGraph thread via `interrupt()` until explicitly approved or rejected in the Control Center.
8. **Database dumps are the one deliberate deletion:** the app's own redundant `db_snapshots` dumps (and `.sha256`) beyond the newest `keep_db_copies` (default 14, 1-365) are deleted, only after the newest dump was hashed and passed `pg_restore --list`; if verification fails nothing is deleted and an incident is recorded. These are the app's own copies, not user files, so the zero-hard-delete rule (user files, quarantine, vault) does not apply to them. With no backup place chosen, a verified database-only copy is still made each night beside the database (`DATA_DIR`, or `.solid_runtime/db_snapshots`, same disk); nothing else is copied until a backup place is set.
9. **Anti-Loop & Centralized Crash Reporting:** Jobs, watchers, and graphs enforce bounded retries, cooldowns, and terminal `AssetStatus.ERROR` states with centralized failure notifications; see [section 9](#9-error-handling-anti-loop-resilience--crash-reporting).

---

## 2. System Architecture & Processing Pipeline

```mermaid
flowchart TD
    FS["Local Watched Folders"] -->|"watchdog 4s debounce"| W["Watcher Daemon (app/watcher/daemon.py)"]
    CRON["Nightly 03:00 UTC Cron / Manual Trigger"] --> REC["Reconciler (app/watcher/reconciler.py)"]
    W -->|"Enqueue via Redis"| INGEST["ARQ: ingest_file_job"]
    REC -->|"upsert_single_file"| DEDUP["3-Stage Exact Dedup (size -> fast_hash -> sha256)"]
    INGEST --> DEDUP
    INGEST -->|"AssetStatus.NEW"| EXTRACT["ARQ: extract_and_embed_job"]

    EXTRACT -->|"CPU First: txt/md/code/docx/pypdf"| CPUEXT["extract_content_cpu (extractors.py)"]
    CPUEXT -->|"needs_ocr = True"| DOCLING["services/ocr.py: Docling, else Windows OCR or Tesseract, else waiting_ocr"]
    CPUEXT -->|"needs_transcription = True"| WHISPER["waiting_transcript, then transcribe_waiting_files_job: faster-whisper (services/transcription.py)"]
    CPUEXT --> EMBED["services/embeddings.py: BGE-M3 on NVIDIA, else Multilingual E5 small (ONNX, processor), else no vectors"]
    DOCLING --> EMBED
    WHISPER --> EMBED

    EMBED -->|"Save vector + INDEXED"| NEARDEDUP["Near-Dedup: pgvector (>=0.94) & pHash (<=4)"]
    NEARDEDUP -->|"Enqueue"| CLASSIFY["ARQ: classify_asset_job"]

    CLASSIFY --> LG_CTX["LangGraph: load_context -> rule_fastpath"]
    LG_CTX -->|"SmartRule hit (0 LLM cost)"| APPLY["apply_or_propose"]
    LG_CTX -->|"No rule hit"| PRIV["privacy_gate"]
    PRIV -->|"Same content answered before (Redis cache)"| APPLY
    PRIV -->|"local_only or PII match, or no cloud key"| LOCAL["local_vlm_classify (Ollama local AI, else quick guess)"]
    PRIV -->|"Non-sensitive & key set"| DS["deepseek_classify (deepseek-chat; Claude Haiku first if only a Claude key)"]
    DS -->|"cap / error"| LOCAL
    DS -->|"is_image or conf 0.55..0.85, Claude key set"| CLAUDE["claude_escalate (Claude Haiku second opinion)"]
    DS -->|"Otherwise"| APPLY
    LOCAL -->|"local AI result: always a LINK proposal"| APPLY
    CLAUDE -->|"refusal / cap / error: keep DeepSeek result, else"| LOCAL
    CLAUDE --> APPLY

    APPLY -->|"conf < 0.85"| INBOX["Park in AssetStatus.INBOX"]
    APPLY -->|"conf >= 0.85, no move"| LINKED["Auto-create AssetLink (LINKED)"]
    APPLY -->|"conf >= 0.85 + move suggested"| HITL["ActionProposal + interrupt()"]
    HITL -->|"User Approves"| EXEC["SafeExecutor.move_asset + AuditLog"]
```

### Key Subsystems

- **Real-Time Watcher (`app/watcher/daemon.py`) & Reconciler (`app/watcher/reconciler.py`):**
  - Watches all `enabled=True` roots with a `4.0`-second per-file debounce window (`DEBOUNCE_SECONDS = 4.0`). Folders whose work level is *list only* or *skip* are not watched live (the nightly scan keeps them current).
  - **Workload control (`services/workload.py`):** each watched folder has a work level (`full` read+search+sort, `read` searchable but never AI-sorted, `list` names/sizes only, never opened) with per-subfolder overrides (also `skip`). System and program folders, program files (`.exe`, `.dll`, disk images —) and files over `MAX_READ_FILE_MB` (sound/video excepted) are always listed only. Watching and scans only *list* files; reading happens in background batches (`read_new_files_job`) at below-normal priority, one heavy task at a time, and only when the guard allows it: not paused, plugged in, inside the schedule (`anytime` / `idle` = 5 min without keyboard or mouse / `night` 22—07) and the PC not busy. *Run now* ignores schedule and busy check for 30 minutes; *Pause everything* stops watching, reading, scans, transcripts and AI sorting.
  - Filters out `.git`, `node_modules`, `__pycache__`, `.venv`, `venv`, `.solid_quarantine`, `*.tmp`, `*.crdownload`, `*.part`, and `~$*`.
  - When a `WatchedRoot` has `is_project_container=True` and a subfolder contains project markers (`.git`, `pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`, `pom.xml`), `reconcile_root` does not descend into source/dependency trees and indexes only top-level `README*` / `*.md` files.
  - **Cloud placeholders (online-only):** a file marked offline or recall-on-access (Windows) or dataless (macOS) is listed only, never opened, unless `READ_ONLINE_ONLY_FILES` is on. Backups skip them (robocopy `/XA:O`).
- **Folder marker (`services/root_marker.py`):** the first scan writes a signed `.solid_root` file (folder id, random token, HMAC with a key in the secret store). A folder scanned before whose marker is missing or wrong is not scanned (`ROOT_NOT_RECOGNISED` incident), so its files are never marked missing. When a folder's path is gone, `GET /api/roots/relocations` looks for the same marker on the other drive letters; the Dashboard offers "Update to …". `POST /api/roots/{id}/relocate` (`{new_path}`, header `X-Solid-Request`) re-points only if the new folder's marker matches the folder's id, after a verified database dump, and updates the folder and every file path in one transaction (`services/relocate.py`). Nothing changes on refusal.
- Recovers externally moved or renamed `MISSING` files by matching `root_id + size_bytes + fast_hash` and verifying `sha256`, logging `EXTERNAL_MOVE_DETECTED` to `audit_logs`.
- **3-Stage Exact & Near Deduplication (`app/services/hashing.py`, `dedup.py`, `near_dedup.py`):**
  - **Exact:** Stage 1 (`size_bytes`) -> Stage 2 (`fast_hash`: `blake2b` 16-byte digest of size + 64 KB head + 64 KB tail) -> Stage 3 (1 MB streaming `sha256`).
  - **Work levels:** "list only" files (`WorkLevel.LIST`) are never hashed: they skip exact dedup and are never candidates for it.
  - **Near-Text:** by meaning: `pgvector` cosine similarity at or above the per-model line (`NEAR_DUPLICATE_SIMILARITY`: BGE-M3 `0.94`, E5 `0.97`; optional `NEAR_TEXT_SIMILARITY` overrides it). Without vectors: shared words (3-word shingle Jaccard `>= NEAR_TEXT_SIMILARITY_CPU`, `0.78`) over the top 50 keyword-search candidates (`ilike` on the file's most distinctive words); if that search fails, the 500 newest files.
  - **Near-Image:** 64-bit perceptual hash Hamming distance `<= NEAR_IMAGE_MAX_HAMMING` (`4`), compared inside PostgreSQL (`bit_count` of XOR, PG 14+, malformed hashes ignored, `NEAR_DUPLICATE_LIMIT` results); if the SQL errors the Python loop runs instead.
  - **Catch-up sweep (`services/duplicate_sweep.py`, `duplicate_sweep_job`):** nightly at 02:30, compares files read before a better method existed (e.g. after the Smart search add-on), oldest first in batches of `DUPLICATE_SWEEP_BATCH` (200), stops when the workload guard blocks, the job is paused or after `DUPLICATE_SWEEP_BUDGET_SECONDS` (240). The position and embedding model are kept in Redis (`solid:duplicate_sweep:cursor`); a changed model restarts it. Holds the heavy-task lock, publishes no events.
  - **Comparison (`services/duplicate_compare.py`):** canonical file vs up to 2 others. Order: saved summary (fingerprint of ids, sha256, size, modified time stored in a hidden footer of `diff_summary`) -> Claude Haiku (normal files only, key + under the spend cap) -> local AI (text, holds the heavy lock) -> plain `difflib` summary with size/date/folder/name differences. Any private member (local_only root or sensitive) keeps the whole group away from the cloud.
  - **Canonical Scoring:** `score_canonical_asset()` favors files in a `Project.canonical_folder` (`+30`), with verified links (`+20`), older creation dates, and shorter paths; penalizes noisy names (`copy`, `duplicate`, `(1)`, `_v2`, `final`, `temp`, `backup`, `downloads`: `-12`) and `downloads` paths (`-10`). `NEAR_IMAGE` also rewards larger file sizes.
- **Expiry Dates (`app/services/expiry_tracker.py`, `routes_expiry.py`):** `extract_and_embed_job` calls `detect_expiry_for_asset` for files at work level `read`/`full` (never fails the job; a failure is logged). Order per file: Claude Haiku (normal files: key, under the cap, breaker closed; image shrunk to 1568 px) -> local AI (`local_ai` model, vision only when supported; holds `heavy_lock`, skipped while the workload guard says busy) -> date patterns (always run). AI runs only for files that look like expiry documents (passport, ID, licence, insurance, policy, warranty, lease, contract, subscription, permit, certificate...). Private = local-only folder, sensitive pattern, or passport/ID/visa: never sent to Claude. AI answers are JSON (`expires_on`, `document_type`, `title`, `evidence`) validated strictly (real date, 2000-2100, evidence must appear in the text) and cached in Redis by SHA-256 for 30 days. Patterns read the preview plus all chunks, accept keywords such as valid to/until/thru, expires, end date, renews on, cover ends, and shapes such as `12th March 2027`, `March 2027`, `03/2027` (last day of the month) and two-digit years; the latest expiry-labelled date wins, issue/birth/signed dates are never matched. A row the user corrected (`verified_by_user`), renewed or dismissed is never overwritten; an unchecked row changes only when the date differs. `expiry_reminder_job` (daily 08:00) publishes one `EXPIRY_REMINDER` event per row per mark (its `reminder_days_before`, 30, 7 and 0 days left), deduplicated with a Redis key.- **Hardware-Adaptive Local Worker (`app/workers/gpu_service.py`):**
  - `LocalGpuManager` (aliased as `RTX3070TiManager` for backwards compatibility) keeps `BAAI/bge-m3` in FP16 (`~1.5 GB` VRAM) resident when CUDA is available, and falls back cleanly to CPU (`Multilingual E5 small` int8 ONNX or keyword-only search, `faster-whisper` `small`/`base` capped to 30 min) on any PC without an NVIDIA GPU.
  - Heavy models (`Docling` OCR and `faster-whisper`) share an `asyncio.Lock` (`_heavy_lock`) so they never coexist in memory/VRAM concurrently, automatically unloading the other model and calling `torch.cuda.empty_cache()` before loading, plus idle eviction after `GPU_IDLE_UNLOAD_SECONDS` (`120s`).
- **Hybrid Search (`app/services/near_dedup.py`, `app/services/text_search.py`):**
  - Combines `pgvector` cosine-distance ranking (vectors of the active model only: `BAAI/bge-m3` or `intfloat/multilingual-e5-small`, zero-padded to 1024) and tokenized keyword ranking (`filename` and `extracted_text_preview`) using Reciprocal Rank Fusion (`k = 60`), with 3-word shingle Jaccard near-text deduplication when local embeddings are disabled.
- **LangGraph Orchestration & Cost Guard (`app/graph/`, `app/services/cost_guard.py`, `llm_clients.py`):**
  - Uses `AsyncPostgresSaver` (`langgraph-checkpoint-postgres` via `psycopg` DSN) keyed by a unique per-run `thread_id = "asset-{asset_id}-{rand8}"`.
  - `cost_guard.py` logs token usage in `api_usage_logs` using conservative rates (`deepseek`: `$0.28 / $0.42` per 1M input/output tokens; `claude`: `$3.00 / $15.00`; `claude-haiku-5-5`: `$0.10 / $0.50` per 1M tokens, rate chosen by model id first) and falls back to `local_classify` when `DAILY_API_SPEND_CAP_USD` is reached. Sorting chain: rules, cached answer, cloud AI (normal files only), local AI, quick guess (capped 0.80), Inbox. Cloud payloads carry the cleaned file name only, never the folder path (`services/privacy.py`); the sensitive-word check reads the whole text. Every model answer passes `services/classification.py::normalize_classification`; AI answers are cached in Redis (`solid_engine:sortcache:v1:{sha256}:{candidates}`, 30 days, `services/sort_cache.py`). Local AI results (`services/local_ai.py`) are suggestions only and always become a `LINK` proposal. Proposal payloads carry `method`.

---

## 3. Repository Structure

```text
solid-engine/
├── .env                         # Active environment config (gitignored; copied from .env.example)
├── .env.example                 # Template for DB, Redis, LLM keys, GPU, and thresholds
├── .gitignore                   # Ignores .env, .venv, caches, .solid_quarantine, node_modules
├── SolidEngine.bat              # Windows 1-click desktop app launcher (--app mode)
├── StopSolidEngine.bat          # Windows clean process stopper
├── start.ps1 / stop.ps1         # PowerShell bootstrap & process manager
├── create-shortcut.ps1          # Desktop shortcut with the app logo
├── start.sh                     # Linux/macOS single-command launcher
├── .solid_runtime/              # Git-ignored: native PostgreSQL, Redis and logs
├── README.md                    # What the app is, quick start, where each doc lives
├── STATUS.md                    # Project state: Now, Built, Planned (updated by every PR)
├── AGENTS.md / CLAUDE.md        # How we work and the rules (CLAUDE.md loads AGENTS.md)
├── docs/
│   ├── SETUP.md                 # Install and run, requirements, models, optional tools
│   ├── ARCHITECTURE.md          # This file
│   ├── ENGINEERING.md           # Coding standards
│   ├── plans/                   # Design plans for large steps
│   ├── templates/               # Templates for git-ignored local files
│   └── history/                 # Frozen records of earlier build phases
├── backend/
│   ├── pyproject.toml           # Python package metadata & [gpu] / [dev] extras
│   ├── alembic.ini              # Alembic configuration
│   ├── alembic/
│   │   ├── env.py               # Async Alembic runner (creates pgvector extension)
│   │   ├── script.py.mako
│   │   └── versions/0001_initial_schema.py  # Initial schema: all 17 tables + pgvector HNSW indexes
│   ├── app/
│   │   ├── main.py              # FastAPI app, lifespan (DB init + seed), CORS, routers
│   │   ├── event_loop.py        # Windows-safe asyncio loop for the API and worker
│   │   ├── config.py            # Pydantic BaseSettings
│   │   ├── api/
│   │   │   ├── routes.py        # Health, watched roots, projects, categories
│   │   │   ├── routes_ops.py    # Dashboard summary, reconcile, assets, duplicates, audit
│   │   │   ├── routes_preview.py # Secure inline preview, thumbnails & unified text diff
│   │   │   ├── routes_search.py # GPU telemetry, on-demand indexing, hybrid search
│   │   │   ├── routes_graph.py  # LangGraph classify, HITL proposals, Claude diff, usage
│   │   │   ├── routes_rules.py  # SmartRules CRUD + project centroid recompute
│   │   │   ├── routes_health.py # Project backup & staleness health report
│   │   │   ├── routes_backup.py # Backups: place setting, restic setup, one-best-tool backup runner
│   │   │   ├── routes_rag.py    # Scoped "Ask Your Projects" RAG chat endpoint
│   │   │   ├── routes_expiry.py # Document expiry & renewal tracker: list, scan, correct (PATCH), status
│   │   │   ├── routes_timeline.py # Project activity timeline & weekly digest
│   │   │   ├── routes_vault.py  # Encrypted Personal Vault (AES-256-GCM / age CLI)
│   │   │   ├── routes_cloud.py  # Cloud reconciliation & safe offload connector
│   │   │   ├── routes_analytics.py # Storage analytics & quarantine expiry queue
│   │   │   ├── routes_incidents.py # Incident log list, resolve & safe retry API
│   │   │   ├── routes_ws.py     # WebSocket /ws/events live Redis Pub/Sub stream
│   │   │   ├── routes_system.py # Drives, GPU queue/VLM, backup schedules, runtime settings, drops
│   │   │   ├── routes_workload.py # Background-work status, schedule, approval mode, Run now
│   │   │   └── schemas.py       # Shared Pydantic schemas
│   │   ├── db/
│   │   │   ├── models.py        # 10 core SQLAlchemy 2.0 ORM tables + enums + HNSW index
│   │   │   ├── models_rules.py  # SmartRule ORM model (smart_rules)
│   │   │   ├── models_expiry.py # TrackedExpiry ORM model (tracked_expiries)
│   │   │   ├── models_vault.py  # VaultItem ORM model (vault_items)
│   │   │   ├── models_cloud.py  # CloudRemoteItem & CloudReconciliationRecord
│   │   │   ├── models_incidents.py # SystemIncident ORM model (system_incidents)
│   │   │   ├── models_system.py # AppSetting, StorageVolume, BackupSchedule
│   │   │   ├── session.py       # Async engine, AsyncSessionLocal, get_db()
│   │   │   └── seed.py          # Idempotent Personal category seeder
│   │   ├── graph/
│   │   │   ├── state.py         # FileProcessingState TypedDict
│   │   │   ├── nodes.py         # Privacy gate, LLM routing, apply/propose, interrupt HITL
│   │   │   ├── rule_fastpath.py # Deterministic SmartRule fast-path node
│   │   │   ├── local_classifier.py # Local Ollama VLM + deterministic fallback node
│   │   │   └── workflow.py      # Compiled StateGraph + AsyncPostgresSaver runner
│   │   ├── services/
│   │   │   ├── hashing.py       # fast_hash, sha256, phash, ignore globs, repo markers
│   │   │   ├── privacy.py       # One privacy rule for cloud calls (sorting, duplicates, expiry): sensitive words in full text, sensitive-category links (setting), file name only for cloud payloads
│   │   │   ├── dedup.py         # 3-stage exact dedup & canonical scoring
│   │   │   ├── near_dedup.py    # pgvector near-text, pHash near-image, RRF hybrid search
│   │   │   ├── extractors.py    # CPU text/PDF/DOCX extractors & 256px thumbnails
│   │   │   ├── executor.py      # SafeExecutor (verified move, quarantine, rollback)
│   │   │   ├── llm_clients.py   # DeepSeek & Claude async clients (classification + diff)
│   │   │   ├── local_vlm_client.py # Local Ollama client (qwen2.5vl:7b vision, qwen2.5:3b text)
│   │   │   ├── local_ai.py      # Which local model, readiness check (cached 60 s), Ollama install/start/pull
│   │   │   ├── classification.py # Shared validation of model answers + candidate fingerprint
│   │   │   ├── sort_cache.py    # Redis cache of AI sorting answers (30 days)
│   │   │   ├── feedback_learning.py # Project centroid & SmartRule auto-learning
│   │   │   ├── health_monitor.py # Git/cloud-sync/mirror backup & staleness checks
│   │   │   ├── backup_runner.py # Best-tool selector (restic > robocopy/rsync > rclone copy > off), verified copies, pg_dump snapshots, restic adapter
│   │   │   ├── backup_place.py  # Backup folder validation + drive/cloud-folder suggestions
│   │   │   ├── secret_store.py  # Windows DPAPI (ctypes) / 0600 file secret store for restic & API keys
│   │   │   ├── api_keys.py      # In-app DPAPI/0600 API key management & $0.00 /models connection test
│   │   │   ├── local_runtime.py # Docker-free PostgreSQL + Redis (binaries, start/stop, dump tools)
│   │   │   ├── cli_audits.py    # Feature-gated czkawka_cli video/corrupt/extension audit adapter
│   │       ├── project_rag.py   # Project chat: vector+keyword (RRF) retrieval, per-file privacy, level fallback; chat_cache.py = 24 h Redis answer cache
│   │   │       ├── expiry_tracker.py # Expiry dates: Claude Haiku / local AI / date patterns, saving rules, daily reminders
│   │   │       ├── project_timeline.py # Project timeline & weekly Markdown/AI digest
│   │   │       ├── personal_vault.py # Chunked AES-256-GCM + age CLI vault & RAM session
│   │   │       ├── cloud_reconciliation.py # rclone/GDrive checksum sync & safe offload
│   │   │   ├── storage_analytics.py # Project/category/ext storage & quarantine expiry
│   │   │   ├── root_removal.py  # Remove a watched folder from the index (files and audit history kept)
│   │   │   ├── incidents.py     # Sanitized incident logging, JSONL fallback & circuit breakers
│   │   │   ├── event_bus.py     # Redis Pub/Sub event builder, publisher & subscriber
│   │   │   ├── runtime_settings.py # App-editable spend cap & GPU idle overrides (app_settings)
│   │   │   ├── storage_volumes.py # Drive detection, SHA-256 sweeps, safe eject/reconnect
│   │   │   ├── gpu_jobs.py      # ARQ GPU queue view/pause, Ollama VLM load/evict
│   │   │   ├── backup_schedules.py # Editable backup schedules, snapshot history, restore drills
│   │   │   ├── system_check.py # What this computer can run; Full/Reduced/Off per module
│   │   │   ├── workload.py      # Work levels per folder, built-in caps, the background-work guard, approval mode
│   │   │   ├── ocr.py           # Scans/photos: Docling, else Windows built-in OCR, else Tesseract, else wait
│   │   │   ├── transcription.py # Speech: medium model on NVIDIA, else small/base on the processor (first 30 min), else wait
│   │   │   ├── addons.py        # Install button (transcription, search, local_ai): pip install / winget + model download, only after the user confirms
│   │   │   ├── embeddings.py    # Search vectors: BGE-M3 on NVIDIA, else Multilingual E5 small on the processor, else keywords
│   │   │   ├── ingestion.py     # Files-per-day stats & no-overwrite browser file drops
│   │   │       └── cost_guard.py    # Daily API spend tracking & cap enforcement
│   │   ├── watcher/
│   │   │   ├── daemon.py        # Real-time watchdog daemon with 4s debounce
│   │   │   └── reconciler.py    # Full directory scan, rename recovery, MISSING flagging
│   │   └── workers/
│   │       ├── arq_worker.py    # ARQ jobs (worker runs below normal priority), 03:00 UTC reconcile, 2-min batched reading of listed files, 5-min backup-schedule dispatcher, 10-min read of waiting scans, 5-min transcription of waiting audio/video (one at a time), 5-min search-index rebuild for another model, daily 08:00 expiry reminders
│   │       └── gpu_service.py   # LocalGpuManager (bge-m3, Docling, faster-whisper; alias RTX3070TiManager)
│   ├── scripts/
│   │   ├── local_services.py    # Start/stop PostgreSQL + Redis without Docker
│   │   ├── verify_wiring.py     # Static route, ORM table & LangGraph wiring check
│   │   └── run_all_checks.py    # Runs verify_wiring.py + pytest (optional --e2e)
│   └── tests/
│       ├── test_segment_2.py    # Hashing, ignore globs, verified move
│       ├── test_segment_3.py    # Plain text extraction, pHash Hamming, RRF
│       ├── test_segment_4.py    # Privacy gate sensitivity patterns, cost estimation
│       ├── test_feedback_learning.py # Weighted centroids & SmartRule matching
│       ├── test_local_vlm.py    # Ollama payload & JSON parsing
│       ├── test_adaptive_sorting.py # Sorting chain: routing, fallbacks, cache, Haiku request, local AI add-on
│       ├── test_health_monitor.py # Git/cloud/unbacked folder inspection
│       ├── test_preview_diff.py # Path containment & unified diff counting
│       ├── test_backup_runner.py # rclone/robocopy parsing & snapshot pruning (test_backup_step9.py: selector, verification, place, restic setup, sizes)
│       ├── test_project_rag.py  # Privacy-aware RAG provider routing
│       ├── test_expiry_tracker.py # Expiry patterns, AI levels and privacy order, saving rules, reminders
│       ├── test_project_timeline.py # Event sorting & weekly digest Markdown
│       ├── test_personal_vault.py # AES-256-GCM round-trip, tamper guards, verified quarantine (no shred)
│       ├── test_cloud_reconciliation.py # 5-state sync & TOCTOU offload gate
│       ├── test_storage_analytics.py # Quarantine path guard for permanent purge
│       ├── test_p0_safety_and_resilience.py # P0 rollback, privacy gate, bounds & anti-loop tests
│       ├── test_wave1_upgrades.py # Move conflict policies, rule dry-run, polling watcher & Redis GPU lock
│       ├── test_p1_reliability.py # Async reconciliation, thread_id uniqueness, CWD paths & 404/409 guards
│       ├── test_p2_performance_and_ops.py # Batched N+1 queries, pHash projection & ignore-group tests
│       ├── test_wave2_upgrades.py # Page/heading RAG chunks, restic & czkawka_cli adapter tests
│       ├── test_e2e_pipeline.py # Live E2E test (RUN_LIVE_E2E=1)
│       ├── test_system_views.py # Schedules, bounds, drop safety, hash-check & GPU pause
│       └── test_event_bus.py    # Normalized live event payload structure
└── frontend/
    ├── index.html
    ├── public/
    │   ├── logo.webp            # Obsidian Control Center app logo
    │   └── manifest.json        # Standalone PWA manifest
    ├── package.json
    ├── vite.config.ts           # Dev server on :5173, proxies /api & /ws -> :8000
    ├── tsconfig.json
    ├── tailwind.config.js
    ├── postcss.config.js
    └── src/
        ├── main.tsx
        ├── index.css
        ├── App.tsx              # Obsidian 10-view rail (keys 1–9, 0), CommandPalette, topbar & LiveToastFeed
        ├── api/client.ts        # Typed REST client & formatBytes helper
        ├── components/
        │   ├── CommandPalette.tsx   # Native <dialog> ⌘K command & view switcher
        │   ├── ErrorBoundary.tsx    # Global React crash boundary + Copy Bug Report
        │   ├── SystemAlertsPanel.tsx # Unresolved incidents, retry & redacted bug reports
        │   ├── ProjectHealthPanel.tsx # Project backup & staleness monitor UI
        │   ├── RenewalAlertsPanel.tsx # Document expiry & renewal alerts UI (edit date, Renewed, Dismiss)
        │   ├── SideBySideDiffModal.tsx # Visual & unified diff modal
        │   ├── ProjectChatDrawer.tsx  # Scoped "Ask Your Projects" RAG chat drawer
        │   ├── ProjectTimelinePanel.tsx # Project timeline & weekly digest UI
        │   ├── PersonalVaultPanel.tsx # Encrypted Personal Vault UI
        │   ├── CloudReconciliationPanel.tsx # Cloud sync & safe offload UI
        │   ├── StorageQuarantinePanel.tsx # Storage analytics & quarantine purge UI
        │   ├── SystemOverviewCards.tsx # Dashboard drives, 7-day ingestion (Chart.js), backups & live stream
        │   ├── AuditDrawer.tsx      # Global audit trail, rollback & JSON export
        │   ├── DropFileModal.tsx    # Drop/upload files into a watched folder
│   │   │   ├── SetupGuideCard.tsx   # Self-detecting hardware setup prompt on Command Center
│   │   │   ├── ApiKeysCard.tsx      # Encrypted in-app Cloud AI API keys & connection test panel
        │   └── LiveToastFeed.tsx      # WebSocket live toast notifications
        └── pages/
            ├── DashboardPage.tsx
            ├── HubPage.tsx
            ├── DuplicatesPage.tsx
            ├── InboxAuditPage.tsx
            ├── DrivesPage.tsx
            ├── GpuPipelinePage.tsx
            ├── BackupsPage.tsx
            └── SystemCheckPage.tsx # Module levels on this computer and how to raise them
```

---

## 4. Database Schema Reference (`backend/app/db/models.py`)

PostgreSQL 16 with `CREATE EXTENSION IF NOT EXISTS vector;` hosts **17 application tables** (`12` core + `5` module extension tables, plus LangGraph checkpoint tables managed by `AsyncPostgresSaver.setup()`):

| Table | Purpose | Key Columns & Indexes |
| :--- | :--- | :--- |
| `watched_roots` | Monitored folders/drives | `name`, `root_path` (unique), `local_only`, `is_project_container`, `ignore_globs` (JSONB), `enabled`, `use_polling`, `poll_interval_seconds`, `processing_level` (`full`/`read`/`list`), `folder_levels` (JSONB, subfolder → level incl. `skip`; migration `0006_workload_control`), `last_reconciled_at` |
| `assets` | Canonical file registry | `root_id` (FK), `full_path` (unique), `size_bytes`, `fast_hash`, `sha256`, `perceptual_hash`, `embedding` (`Vector(1024)` + HNSW `vector_cosine_ops`), `embedding_model` (which model made it; migration `0005_embedding_model`), `work_level` (`list`/`read`/`full` it got; `NULL` = from before), `status` (`AssetStatus`), `missing_since`, `text_source` (`file`, `docling`, `windows_ocr`, `tesseract`, `whisper`, `no_text`, `ocr_failed`, `transcript_failed`, or `waiting_ocr` / `waiting_transcript` until a reader or speech model exists; migrations `0003_text_source`, `0004_queue_transcripts`). Indexes on `(size_bytes, fast_hash)`, `sha256`, `perceptual_hash`, `status`. |
| `asset_chunks` | Page- & heading-anchored RAG chunks | `asset_id` (FK, cascade), `chunk_index`, `page_number`, `heading`, `content`, `embedding` (`Vector(1024)` + HNSW `vector_cosine_ops`), `embedding_model` |
| `projects` | User work/code projects | `name` (unique), `slug` (unique), `status` (`ACTIVE`/`PAUSED`/`ARCHIVED`), `canonical_folder`, `keywords` (JSONB), `centroid_embedding` (`Vector(1024)`) |
| `categories` | Hierarchical Personal categories | `parent_id` (self-FK), `name`, `is_sensitive` (`UniqueConstraint("parent_id", "name")`) |
| `asset_links` | Many-to-many asset-to-project/category links | `asset_id` (FK), `target_type` (`PROJECT`/`CATEGORY`), `target_id`, `confidence`, `rationale`, `source` (`RULE`/`LOCAL_GPU`/`DEEPSEEK`/`CLAUDE`/`USER`), `verified_by_user` |
| `duplicate_groups` | Exact/near duplicate clusters | `match_type` (`EXACT`/`NEAR_TEXT`/`NEAR_IMAGE`), `similarity_score`, `canonical_asset_id` (FK), `status` (`OPEN`/`RESOLVED`/`IGNORED`), `diff_summary` |
| `duplicate_members` | Assets inside a `DuplicateGroup` | `group_id` (FK), `asset_id` (FK), `canonical_score` |
| `action_proposals` | HITL approvals paused in LangGraph | `langgraph_thread_id`, `asset_id` (FK), `action_type` (`LINK`/`MOVE`/`QUARANTINE`/`RENAME`/`CLOUD_SEND`, migration `0007_cloud_send_proposal`), `payload` (JSONB; a move stores the file's `file_sha256`, `file_size`, `file_modified` when proposed), `status` (`PROPOSED`/`APPROVED`/`REJECTED`/`EXECUTED`/`FAILED`/`OUT_OF_DATE`/`EXPIRED`, migration `0008_proposal_states`) |
| `audit_logs` | Append-only mutation & rollback ledger | `proposal_id` (FK), `action_type`, `source_path`, `dest_path`, `sha256_before`, `sha256_after`, `details` (JSONB), `reversible`, `reverted_at` |
| `api_usage_logs` | Daily cloud LLM token & cost log | `provider`, `model`, `input_tokens`, `output_tokens`, `estimated_cost_usd`, `created_at` |
| `smart_rules` (`models_rules.py`) | Deterministic & feedback-learned routing rules | `name`, `priority`, `enabled`, `path_prefix`, `filename_glob`, `ext`, `keyword_any` (JSONB), `target_type`, `target_id`, `hit_count`, `created_from_feedback`. Learned rules start disabled and need every `keyword_any` word, whole, in the filename |
| `tracked_expiries` (`models_expiry.py`) | Extracted document renewal/expiry deadlines | `asset_id` (FK), `document_type`, `title`, `expires_on`, `status` (`ACTIVE`/`RENEWED`/`DISMISSED`), `reminder_days_before`, `extracted_snippet`, `verified_by_user` (set when the user corrects the row; scans never overwrite it) |
| `vault_items` (`models_vault.py`) | Encrypted Personal Vault items | `asset_id` (FK), `vault_path`, `plaintext_sha256`, `ciphertext_sha256`, `backend` (`AES_256_GCM`/`AGE_CLI`), `status` (`SEALED`/`RESTORED`/`ERROR`) |
| `cloud_remote_items` (`models_cloud.py`) | Indexed remote cloud inventory | `provider`, `remote_name`, `remote_path`, `size_bytes`, `md5_checksum`, `sha256_checksum`, `last_indexed_at` |
| `cloud_reconciliation_records` (`models_cloud.py`) | Local-vs-cloud sync & safe offload state | `remote_name`, `asset_id` (FK), `remote_item_id` (FK), `state` (`SYNCED_VERIFIED`/`NEEDS_UPLOAD`/`NEEDS_CLOUD_UPDATE`/`CONFLICT`/`REMOTE_ONLY`/`LOCAL_OFFLOADED`), `safe_to_offload` |
| `app_settings` (`models_system.py`) | App-edited overrides of `.env` values and UI state | `key` (PK), `value` (JSONB), `updated_at` |
| `storage_volumes` (`models_system.py`) | Known drives & cloud remotes | `mount_point` (unique), `label`, `kind` (`FIXED`/`REMOVABLE`/`CLOUD`), `total_bytes`, `used_bytes`, `is_online`, `paused_root_ids`, `last_verify` (JSONB) |
| `backup_schedules` (`models_system.py`) | Editable automated backups (replace fixed crons) | `name` (unique), `kind` (`FULL_BACKUP`/`RESTIC_SNAPSHOT`/`RESTIC_CHECK`), `cadence` (`HOURLY`/`DAILY`/`WEEKLY`), `hour`, `minute`, `weekday`, `enabled`, `last_run_at`, `last_status` |
| `system_incidents` (`models_incidents.py`) | Bounded system errors & crash reports | `service`, `severity` (`WARNING`/`ERROR`/`CRITICAL`), `error_code`, `message`, `traceback` (sanitized), `context` (JSONB), `retry_count`, `created_at`, `resolved_at` |

**Default Seeded Categories (`app/db/seed.py`):**
- Sensitive (`is_sensitive=True`): `Finance`, `Identity`, `Health`
- Standard (`is_sensitive=False`): `Learning`, `Media`, `Home`

**Asset Lifecycle (`AssetStatus`):** `NEW` -> `INDEXED` -> `LINKED` or `INBOX` (plus `QUARANTINED`, `MISSING`, `ARCHIVED`, `ERROR`).

---

## 5. REST API Reference (`http://localhost:8000`)

Interactive OpenAPI/Swagger UI is served at `http://localhost:8000/docs`.

**Access rules (all routes):** only the hosts `localhost` and `127.0.0.1` are served (anything else gets `400`). Change requests (`POST`, `PATCH`, `PUT`, `DELETE`) must carry the header `X-Solid-Request: 1`, which only the Control Center sends; without it the answer is `403`.

### Foundation (`app/api/routes.py`)
| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Checks PostgreSQL (`SELECT 1`), `vector` extension, and Redis `PING`. Returns `ok` or `degraded`. |
| `POST` | `/api/roots` | Register a watched directory (`name`, `root_path`, `local_only` (default **true**: nothing goes to the cloud until you switch it off), `is_project_container`, `ignore_globs`). A folder must exist (`422` otherwise) and may not hold or sit inside the app folder, `DATA_DIR`, the models folder or the backup place (`422`). The scanner and watcher always ignore the app's own folders (`.solid_runtime`, `.solid_models`, `.solid_vault`, `.solid_quarantine`, `.solid_cache`, `.solid_logs`, `*.solid_tmp`), whatever `ignore_globs` says. |
| `GET` | `/api/roots/sync-warnings` | Folder ids that sit inside a cloud-synced folder (OneDrive, Dropbox, Google Drive), with the service name. The Dashboard shows a warning on those folders. |
| `GET` | `/api/roots` | List all registered watched roots. |
| `PATCH` | `/api/roots/{root_id}` | Update `enabled`, `local_only`, `is_project_container`, `ignore_globs`, `use_polling`, and `poll_interval_seconds` (hot-reloaded by watcher). |
| `DELETE` | `/api/roots/{root_id}` | Stop watching a folder: drops its index records (tags, links, proposals), keeps files still inside another watched folder, all audit entries and tracked expiries; never touches disk. |
| `POST` | `/api/projects` | Create a Project (`name`, `description`, `canonical_folder`, `keywords`). |
| `GET` | `/api/projects` | List all Projects ordered by newest first. |
| `GET` | `/api/categories` | List all Personal categories ordered alphabetically. |
| `POST` | `/api/categories` | Create a Personal category (`name`, `parent_id`, `description`, `is_sensitive`). |

### Operations, Duplicates & Audit (`app/api/routes_ops.py`)
| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/dashboard/summary` | Aggregate KPIs: asset counts by status, open duplicate groups, reclaimable bytes, pending proposals, project/root counts. |
| `POST` | `/api/roots/{root_id}/reconcile` | Run non-blocking directory reconciliation (`background=true` enqueues ARQ `reconcile_root_job`). |
| `GET` | `/api/assets` | Query tracked assets filtered by `status`, `root_id`, `q` (filename substring), and `limit` (1–500). |
| `POST` | `/api/assets/{asset_id}/link` | Manually link an asset to a `PROJECT` or `CATEGORY` (`verified_by_user=True`, sets `AssetStatus.LINKED`); may suggest a rule. |
| `GET` | `/api/duplicates` | List `OPEN` duplicate groups with members, canonical scores, `diff_summary` (readable text only), `diff_method` (`claude`/`local_ai`/`plain`), and `reclaimable_bytes`. |
| `POST` | `/api/duplicates/{group_id}/resolve` | Keep `canonical_asset_id` and quarantine all other group members into `.solid_quarantine/YYYY-MM-DD/`. |
| `POST` | `/api/duplicates/{group_id}/ignore` | Mark an open duplicate group as `IGNORED` without moving any files. |
| `GET` / `POST` | `/api/audits/cli/status`, `/api/audits/cli/run` | Check optional `czkawka_cli` availability and run read-only similar-video, corrupt-file, or mismatched-extension audits. |
| `GET` | `/api/audit` | List immutable audit log entries incl. `details` (`limit` 1–500). |
| `POST` | `/api/audit/{audit_id}/rollback` | Hash-verified 1-click restoration of a reversible `MOVE` or `QUARANTINE` action. |

### GPU & Hybrid Search (`app/api/routes_search.py`)
| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/gpu/status` | Evicts idle heavy models if expired and merges live VRAM + loaded models with Redis-published ARQ worker telemetry. |
| `POST` | `/api/assets/{asset_id}/index` | Run CPU/GPU extraction, `bge-m3` embedding, and near-duplicate detection on demand for one asset. |
| `POST` | `/api/search` | Hybrid `pgvector` semantic (this computer's search model, same-model vectors only) + SQL keyword search merged via Reciprocal Rank Fusion (`query`, `use_semantic`, `limit`). Keywords only when no search model is installed. |

### LangGraph & HITL (`app/api/routes_graph.py`)
| Method | Path | Description |
| :--- | :--- | :--- |
| `POST` | `/api/assets/{asset_id}/classify` | Execute the LangGraph classification workflow on demand for one asset. |
| `GET` | `/api/proposals` | List `ActionProposal` records (defaults to `status=PROPOSED`). |
| `POST` | `/api/proposals/{proposal_id}/decide` | Resume a paused LangGraph thread (`approved`, optional `override_destination`). A `CLOUD_SEND` proposal (cloud consent for an unreadable image) is decided here too: `approved` = Send (re-queues sorting), `approved: false` = Keep on this computer (never asked again), plus `keep_folder_local: true` = also make the whole folder local-only. An executed move or link confirms the link and may suggest a rule. |
| `POST` | `/api/proposals/decide-batch` | Approve or reject up to 200 proposals (`proposal_ids`, `approved`). Bulk approval covers `LINK` proposals only; moves are approved one by one. |
| `GET` / `PATCH` | `/api/workload` | Background-work status in plain words (`state`, `reason`, `waiting_to_read`, `read`, `listed_only`) and settings (`schedule`, `approval_mode`). |
| `POST` | `/api/workload/run-now` | Ignore the schedule and busy check for 30 minutes (a pause still wins). |
| `POST` | `/api/duplicates/{group_id}/diff` | Summarise what differs in any group (exact included) and persist it. Never fails for a missing level: returns `method` (`saved`/`claude`/`local_ai`/`plain`), `private`, and `analysis` (`diff_summary`, `recommended_keep`, `rationale`); only `404` for a missing group. Claude calls still check `can_spend_cloud` and `record_usage`. |
| `GET` | `/api/usage/today` | Return today's UTC cloud API spend (`today_spend_usd`, `daily_cap_usd`, `remaining_usd`). |

### Smart Rules, Health Monitor & Real-Time Events (`routes_rules.py`, `routes_health.py`, `routes_ws.py`)
| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/rules` | List all deterministic and learned `SmartRule` entries ordered by priority and hit count. |
| `POST` | `/api/rules` | Create a new `SmartRule` (`path_prefix`, `filename_glob`, `ext`, `keyword_any`, `target_type`, `target_id`). |
| `POST` | `/api/rules/simulate` | Read-only dry-run simulation of `SmartRule` matches and `MoveConflictPolicy` outcomes (`skip`, `rename_new`, `rename_existing`, `quarantine_existing`). |
| `PATCH` | `/api/rules/{rule_id}/toggle` | Enable or disable a `SmartRule`. |
| `DELETE` | `/api/rules/{rule_id}` | Delete a `SmartRule`. |
| `POST` | `/api/projects/{project_id}/recompute-centroid` | Recompute a project's `centroid_embedding` (weighted 2x for `verified_by_user` links). |
| `GET` | `/api/health/projects` | Inspect Git remote/dirty state, cloud-sync hints, backup mirrors, stale projects/roots, and `MISSING` files. |
| `GET` | `/api/assets/{asset_id}/preview` | Stream inline text/code, PDF, or image preview (strictly bounded to asset's `WatchedRoot`). |
| `GET` | `/api/assets/{asset_id}/thumbnail` | Serve cached 256px PNG thumbnail or inline image for gallery views. |
| `GET` | `/api/assets/diff` | Compute a line-by-line unified diff between `left_id` and `right_id`. |
| `GET` | `/api/backup/status` | Backup place, how backups run (`method`: restic / robocopy / rsync / rclone_copy / off + reason), tools, private folders skipped, `keep_db_copies`, cached (10 min) `sizes` (database copies count + bytes; file backup bytes or "not measured" reason), recent snapshots. |
| `PATCH` | `/api/backup/target` | Choose the backup place `{path}` (overrides `BACKUP_TARGET_DIR`); absolute, existing, writable, not inside a watched root or the app folder, or an `rclone` remote; 422 with a plain reason; empty = off. |
| `GET` | `/api/backup/target/suggestions` | Other drives with free space and detected OneDrive / Google Drive / Dropbox folders (read-only). |
| `PATCH` | `/api/backup/settings` | `{keep_db_copies}` 1-365 (default 14, stored in `app_settings`); 422 outside the range. |
| `POST` | `/api/backup/restic/setup` | Header `X-Solid-Confirm: setup`. Creates `<place>/solid-engine-restic` with a generated 6x5 recovery key (password only in the subprocess env), protects it with DPAPI, returns the key once; 409 when already set up. |
| `POST` | `/api/backup/run` | Trigger an on-demand DB dump (verified with `pg_restore --list`; the newest N kept, older dumps and `.sha256` deleted only after the new dump verifies, otherwise an incident) + non-destructive backup of active project folders and read/full watched roots, leaving out subfolders set to `skip` or `list` (`BACKUP_SNAPSHOT` audit log). Copies (robocopy `/E`, rsync `-a`, `rclone copy`; never mirror/purge) are verified by size, time and a sha256 sample; mismatches raise an incident. `local_only` folders go to a cloud place (rclone remote or OneDrive/Drive/Dropbox folder) only inside an encrypted restic backup, else are skipped and listed. 409 while a backup runs here or in the worker (one run at a time: in-process lock plus Redis key `solid_engine:backup:running`). |
| `POST` | `/api/backup/restic/snapshot`, `/api/backup/restic/check` | Optional `restic` encrypted snapshot creation (skipped/list-only subfolders left out) and `--read-data-subset=5%` integrity verification. 409 while a backup runs. |
| `POST` | `/api/chat/ask` | Project chat over a Project, Personal Category, or all tracked files. Body: `question`, `scope_type`/`scope_id`, `provider` (`auto` or `local`; old `claude`/`deepseek` still accepted as "prefer this cloud first"), `top_k` (1-12, default `CHAT_TOP_K`). Never returns 500 for a model problem: private context (local-only folder, sensitive pattern in the path, name or passage text, or a sensitive category) -> local AI -> passages; normal context -> local AI first on an NVIDIA 8 GB card, otherwise Claude Haiku -> DeepSeek -> local AI; last resort is the best-matching passages (no AI). Response: `answer`, `model_used`, `method` (`local_ai`/`claude`/`deepseek`/`passages`), `note` (why a lower level answered, or null), `is_private_local` (nothing left this computer), `citations`. Answers are cached in Redis for 24 h (`chat_cache.py`; AI answers only). |
| `GET` / `POST` / `PATCH` | `/api/expiries`, `/api/expiries/scan/{asset_id}`, `/api/expiries/{id}`, `/api/expiries/{id}/status` | Upcoming renewal alerts; scan one file (`?use_ai=false` for patterns only; returns `method`: `claude`/`local_ai`/`patterns`/`none`); `PATCH /{id}` corrects `expires_on`, `title`, `document_type`, `reminder_days_before` and marks the row checked by the user; `/status` sets `RENEWED`/`DISMISSED`. |
| `GET` | `/api/projects/{project_id}/timeline`, `/api/digest/weekly` | Chronological project activity feed and deterministic/AI weekly Markdown digest. |
| `GET` / `POST` | `/api/vault/*` (`/status`, `/unlock`, `/lock`, `/items`, `/candidates`, `/seal`, `/unseal/{id}`, `/verify/{id}`) | RAM-locked AES-256-GCM / `age` Personal Vault encryption, integrity verification, and SHA-256 restore. Sealing always moves the original into the hash-verified `.solid_quarantine/vault_originals/`; shredding was removed (`shred_original`/`confirm_token` get 422); `unseal` with `overwrite` moves the existing file to quarantine first. |
| `GET` / `POST` | `/api/cloud/*` (`/status`, `/index`, `/reconcile`, `/reconciliation`, `/upload/{id}`, `/offload/{id}`) | Checksum-verified `rclone`/Google Drive reconciliation and TOCTOU-safe local offload. |
| `GET` / `POST` | `/api/analytics/storage`, `/api/quarantine/queue`, `/api/quarantine/purge-preview`, `/api/quarantine/purge` | Storage breakdown by Project/Category/Extension, quarantine age review, a preview with only-copy warnings (deletes nothing), and confirmed purge. A purge refuses a file younger than `QUARANTINE_MIN_AGE_DAYS` (30), one outside its own folder's `.solid_quarantine`, and a cloud-offloaded file (its cloud copy is not re-checked yet). A file already gone is logged `PURGE_MISSING`, not purged. |
| `GET` / `POST` | `/api/incidents`, `/api/incidents/{id}/resolve`, `/api/incidents/{id}/retry` | Inspect unresolved system incidents, dismiss resolved alerts, and safely re-queue failed assets. |
| `GET` / `PATCH` | `/api/settings/runtime` | Read / change the app-editable `daily_api_spend_cap_usd` (0–50) and `gpu_idle_unload_seconds` (30–3600); `null` resets to `.env`. |
| `GET` / `PATCH` / `POST` | `/api/settings/api-keys`, `/api/settings/api-keys/test` | Masked status (`secret_store` / `env` / `none`), DPAPI/0600 save/clear (`X-Solid-Confirm: save`, applied live to API & worker), and `$0.00` read-only `/models` test. |
| `GET` | `/api/system/database-place` | Where the database lives: `data_folder`, `inside_app_folder`, `cloud_synced_by`, and the move command. The Dashboard shows a warning card when it is inside the app or a cloud folder (`services/data_move.py`). |
| `GET` | `/api/system/check` | What this computer can run (hardware, add-ons, tools, keys), each module's level (`full` / `reduced` / `off`), and `recommendations` tailored to this PC. Cached 5 min; `?refresh=true` checks again. Warmed at API startup. Also `models` (folder and MB used), `search_index` (`model`, `ready` / `total` files with its vectors), `waiting_to_read` / `waiting_to_transcribe`; a module may name an `addon` the Install button can download. |
| `GET` | `/api/system/addons`, `/api/system/addons/{key}` | Optional add-ons (`gpu`, `transcription`, `search`, `local_ai`, `restic`, `rclone`): `ready`, `download_mb`, `downloads`, install `state` / `step` / `error`. |
| `POST` | `/api/system/addons/{key}/install` | Starts the download in the background (202). Needs header `X-Solid-Confirm: install`; 409 while installing. |
| `GET` / `POST` | `/api/system/stop` | Whether the app can be stopped from the dashboard / stop it (needs header `X-Solid-Confirm: stop`; `409` when not started by `start.ps1`). |
| `GET` | `/api/drives`, `/api/drives/{id}` | Drive & cloud-remote roster (`?refresh=true` rescans) and per-drive roots, file counts, cloud parity. |
| `POST` | `/api/drives/{id}/verify`, `/eject`, `/reconnect` | Read-only SHA-256 sweep (ARQ `verify_volume_job`; `SHA256_MISMATCH` incident on bit rot), Windows safe eject (pauses roots first), reconnect (resumes them). |
| `GET` / `POST` | `/api/gpu/jobs`, `/api/gpu/queue` | ARQ queued/running/recent jobs; pause/resume GPU jobs (paused jobs re-queue themselves every 60s). |
| `GET` / `POST` | `/api/gpu/vlm`, `/api/gpu/vlm/load`, `/api/gpu/vlm/evict` | Ollama VLM status; load under the GPU heavy lock; evict from VRAM. |
| `GET` | `/api/usage/breakdown` | Today's spend by provider, effective cap, total Smart Rule hits. |
| `GET` / `PATCH` / `POST` | `/api/backup/schedules`, `/{id}`, `/{id}/run` | List (seeds defaults), edit/toggle, or run a backup schedule now (409 while a backup runs; a scheduled slot that finds one running is retried on the next tick). |
| `GET` / `POST` | `/api/backup/snapshots`, `/{audit_id}/restore-test` | Snapshot history; restore drill (re-hash dump + `pg_restore --list`, or restic `--dry-run`), never touches live data. |
| `GET` | `/api/analytics/ingestion` | Files first indexed per UTC day (`days` 1–90, zero-filled). |
| `POST` | `/api/roots/{root_id}/drop` | Multipart upload into an enabled watched root; never overwrites (`_1` suffix), then ingests. |
| `GET` / `POST` | `/api/watcher/status`, `/api/watcher/pause-all` | "Pause everything": pause every enabled root (remembered) plus all background reading and AI sorting; resume restores exactly that set. `POST /api/roots` and `PATCH /api/roots/{id}` take `processing_level` and `folder_levels`; `POST /api/roots/{id}/reconcile?background=true` scans in the worker. |
| `WS` | `/ws/events` | Stream live Redis Pub/Sub events (`FILE_INDEXED`, `DUPLICATE_FOUND`, `PROPOSAL_CREATED`, `BACKUP_SNAPSHOT`, `CLOUD_CONSENT_NEEDED`) with 25s heartbeat pings. Connections whose `Origin` is not the Control Center (`localhost:5173`, `127.0.0.1:5173`, `localhost:3000`) are refused. |

---

## 6. Configuration & Environment Variables (`app/config.py`)

Settings load from `../.env` relative to `backend/` (i.e., `solid-engine/.env`):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `DATABASE_URL` | `postgresql+asyncpg://solid_user:solid_password@localhost:5432/solid_engine` | Async PostgreSQL connection string (also converted for `psycopg` LangGraph checkpointer) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis DSN for ARQ job queue |
| `AUTO_CREATE_TABLES_DEV` | `true` | Create missing tables on API startup (`create_tables_dev()`); set `false` once the DB is managed by `alembic upgrade head` |
| `DEEPSEEK_API_KEY` | `None` | Enables Tier 2 bulk classification (`deepseek-chat`) |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com/v1` | OpenAI-compatible DeepSeek endpoint |
| `DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek model identifier |
| `ANTHROPIC_API_KEY` | `None` | Enables the Claude Haiku second opinion (or first pass without a DeepSeek key), vision classification, and near-dup diffing |
| `CLAUDE_MODEL` | `claude-haiku-5-5` | Anthropic Claude model identifier (a `.env` line overrides this default) |
| `DAILY_API_SPEND_CAP_USD` | `2.00` | Daily UTC spend cap before automatic fallback to local classifier (default; the app can override it in `app_settings`) |
| `PRIVATE_CATEGORIES_STAY_LOCAL` | `true` | Files linked to a sensitive category (Finance, Identity, Health) use only local methods; editable on the AI & GPU Pipeline page (app setting) |
| `QUARANTINE_MIN_AGE_DAYS` | `30` | A quarantined file cannot be purged for good until it has been in quarantine this many days |
| `BACKUP_INCLUDE_QUARANTINE` | `true` | Backups include `.solid_quarantine`, so files that exist only there are not lost. `false` leaves it out |
| `READ_ONLINE_ONLY_FILES` | `false` | Cloud placeholder files (OneDrive, iCloud: "online only") are listed, never opened, so they are not downloaded. `true` reads them anyway |
| `PROPOSAL_EXPIRY_DAYS` | `30` | An open approval older than this expires at 04:15 daily (status `EXPIRED`); nothing moves. |
| `DATA_DIR` | `""` (empty) | Folder for the database and Redis data. Empty keeps them in `.solid_runtime/` inside the app; set a folder outside the app to move them (see the database-place batches D2-D5 in the audit plan) |
| `STALE_ASSET_MINUTES` | `120` | How long a file may stay in `NEW` or `INDEXED` before the stale-asset sweep re-queues it (then marks it `ERROR` if still stuck) |
| `CLOUD_CONSENT_MIN_TEXT_CHARS` | `40` | An image with less readable text than this cannot be checked, so it stays local and waits for the owner's OK (a `CLOUD_SEND` proposal) |
| `QUARANTINE_DIR_NAME` | `.solid_quarantine` | Hidden soft-delete vault folder inside each watched root |
| `AUTO_LINK_CONFIDENCE_THRESHOLD` | `0.85` | Confidence threshold for automatic `AssetLink` creation (automatic approval mode) or for a `LINK` proposal (manual mode) |
| `MAX_READ_FILE_MB` | `500` | Larger files are listed, not read (sound and video excepted) |
| `PROTECT_SYSTEM_FOLDERS` | `true` | System and program folders are listed only, whatever their level |
| `WORK_SCHEDULE` / `APPROVAL_MODE` | `idle` / `manual` | Starting values; the user changes them on the Dashboard |
| `WORKLOAD_GUARD_ENABLED`, `IDLE_AFTER_SECONDS`, `BUSY_CPU_PERCENT` | `true`, `300`, `70` | Wait while on battery, in use (idle schedule) or busy |
| `ESCALATE_CONFIDENCE_THRESHOLD` | `0.55` | Lower bound of medium-confidence band escalated to Claude |
| `ENABLE_LOCAL_GPU` | `true` | Enables local GPU embeddings, `Docling` OCR, `faster-whisper`, and Ollama VLM (default; toggleable in `app_settings` for CPU + Cloud API mode) |
| `EMBEDDING_MODEL` | `BAAI/bge-m3` | SentenceTransformers embedding model on NVIDIA (1024 dimensions); processor-only computers use Multilingual E5 small from the Install button |
| `GPU_IDLE_UNLOAD_SECONDS` | `120` | Idle seconds before evicting `Docling` or `faster-whisper` from VRAM (default; app-editable) |
| `MODELS_DIR` | `<repo>/.solid_models` | Downloaded AI models (git-ignored, skipped by the watcher). `config.py` points `HF_HOME` here, so speech and later search/scan models never land in the user's own folders |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama endpoint for offline VLM privacy classification |
| `LOCAL_VLM_MODEL` | `qwen2.5vl:7b` | Quantized local VLM, used only on an NVIDIA card with about 8 GB (private files, and normal files when no cloud key) |
| `LOCAL_TEXT_MODEL` | `qwen2.5:3b` | Small text-only local model (~1.9 GB) used on every other computer |
| `LOCAL_VLM_KEEP_ALIVE` | `90s` | Ollama VRAM retention window before auto-unload |
| `CHAT_TOP_K` / `CHAT_MAX_CONTEXT_CHARS` / `CHAT_MAX_ANSWER_TOKENS` | `6` / `12000` / `900` | Project chat: passages per question, total passage text sent (lowest-ranked trimmed first), answer length |
| `NEAR_TEXT_SIMILARITY_CPU` / `NEAR_TEXT_SIMILARITY` | `0.78` / unset | Shared-words threshold for similar text; optional override of the per-embedding-model meaning threshold |
| `NEAR_IMAGE_MAX_HAMMING` / `NEAR_DUPLICATE_LIMIT` | `4` / `5` | Similar photos: max differing bits out of 64; look-alikes added per file |
| `DUPLICATE_SWEEP_BATCH` / `DUPLICATE_SWEEP_BUDGET_SECONDS` | `200` / `240` | Nightly duplicate catch-up: files per batch and time budget per run |
| `SOLID_STOP_FILE` | `None` | Set by `start.ps1` itself; creating this file stops the app. Leave unset. |
| `BACKUP_TARGET_DIR` | `None` | Fallback backup place; the Backups page setting overrides it (no default folder, backups stay off until chosen) |
| `RESTIC_REPOSITORY` / `RESTIC_PASSWORD_FILE` | `None` | Optional encrypted `restic` snapshot repository & password file |
| `VAULT_DIR_NAME` | `.solid_vault` | Encrypted Personal Vault subdirectory inside watched roots |
| `VAULT_AUTO_LOCK_SECONDS` | `900` | RAM-only vault passphrase TTL before automatic lock |
| `AGE_RECIPIENT` / `AGE_IDENTITY_FILE` | `None` | Optional `age` CLI public recipient & identity key file for `AGE_CLI` vault backend |
| `GDRIVE_OAUTH_TOKEN_PATH` | `gdrive_token.json` | Optional Google Drive API v3 OAuth token path (if not using `rclone`) |

---

## 7. Web Control Center (`frontend/`)

Served via Vite on `http://localhost:5173` (proxying `/api` to `http://localhost:8000`) with the **Obsidian Control Center** theme, left navigation rail, hardware VRAM + spend pod, `⌘K` [`CommandPalette`](../frontend/src/components/CommandPalette.tsx), and global [`ErrorBoundary`](../frontend/src/components/ErrorBoundary.tsx):

1. **Command Center (`DashboardPage.tsx`):** `<SetupGuideCard />` hardware-tailored setup prompt, Compact Guardian Integrity / Reclaimable Disk / Queue KPI strip, **Stop app** button (`StopAppButton.tsx`), `<SystemAlertsPanel />` crash reports, `<SystemOverviewCards />` (drives, 7-day ingestion chart, backups with Run all, live watchdog stream with pause-all), GPU VRAM + Daily Spend telemetry, `<ProjectHealthPanel />`, `<RenewalAlertsPanel />`, and Watched Folder manager (`local_only`, `is_project_container`, `use_polling`, Pause/Resume, Remove, Reconcile Now).
2. **Projects & Hub (`HubPage.tsx`):** Runs hybrid semantic + keyword search, creates Projects, displays Personal Categories, `<ProjectTimelinePanel />` activity & weekly digests, filters assets by status, triggers on-demand `Index & Classify`, and performs 1-click Inbox linking.
3. **Inbox & Smart Rules (`InboxAuditPage.tsx`):** "Needs your OK: send to Claude?" lists unreadable images with thumbnails and three choices (Send, Keep on this computer, Always keep this folder on this computer); approves/rejects paused LangGraph `MOVE` proposals (with editable `override_destination`), manages `SmartRule` entries (learned ones appear as **Suggested** until switched on) + read-only **Dry-Run Simulation** (`POST /api/rules/simulate`), and renders the immutable `AuditLog` with 1-click **Rollback**.
4. **Duplicates & Diff (`DuplicatesPage.tsx`):** Lists `EXACT`, `NEAR_TEXT`, and `NEAR_IMAGE` clusters with member thumbnails, `SideBySideDiffModal`, **Compare with AI** / **Summarise differences** (shows how it was compared; private files stay on this computer), **Ignore Group**, and safe quarantine resolution.
5. **Cloud Offload (`CloudReconciliationPanel.tsx`):** Dedicated view for checksum-verified `rclone`/Google Drive reconciliation and TOCTOU-safe offload.
6. **Personal Vault (`PersonalVaultPanel.tsx`):** Dedicated view for RAM-locked AES-256-GCM / `age` encrypted vault operations.
7. **Quarantine & Space (`StorageQuarantinePanel.tsx`):** Dedicated view for storage breakdowns and guarded `.solid_quarantine/` purge review.
8. **Drives & Fleet (`DrivesPage.tsx`):** Volume roster (ONLINE/OFFLINE/CLOUD), used/free/index freshness, Verify SHA-256, Safe Eject / Reconnect, indexed roots with cloud-mirror parity.
9. **AI & GPU Pipeline (`GpuPipelinePage.tsx`):** "Private categories" switch (`PRIVATE_CATEGORIES_STAY_LOCAL`); VRAM split (embeddings vs VLM), VLM Load/Evict, idle-unload 60/90/180s, GPU queue Pause/Resume, Privacy Gate routing, Daily Spend Guard with $1/$2/$5 caps and provider breakdown.
0. **Backups & Restore (`BackupsPage.tsx`):** Backup place card (folder, drive/cloud suggestions, Save with inline 422 reason, how backups run, skipped private folders, restic Install / Set up with one-time recovery-key modal, database copies to keep, backup size), 3-2-1 status, snapshot history with Test Restore, Run Full Snapshot, editable ACTIVE/PAUSED schedules.
- **System Check (`SystemCheckPage.tsx`, no number key):** this computer's hardware, each module's level with what it uses now and what would raise it, and which add-ons, programs and keys were found.

Every change request from the page (anything except GET) carries the header `X-Solid-Request: 1`, added once in `frontend/src/main.tsx` (`api/requestGuard.ts`). The API refuses change requests without it (batch B2).

Topbar **Audit** opens the global audit drawer (rollback, Export JSON); **Drop Files** copies files into a watched folder; sidebar **Test VLM** loads the local vision model.

---

## 8. Running and testing

Installing and running: [SETUP.md](SETUP.md). The checks to run before a pull request: [AGENTS.md](../AGENTS.md#7-checks). CI (`.github/workflows/ci.yml`, once a day on `main` and on demand; see AGENTS.md) runs them on Linux (with a `pgvector/pgvector:pg16` database and an Alembic `upgrade head` → `check` → `downgrade base` round-trip) and the non-database checks on Windows.

---

## 9. Error Handling, Anti-Loop Resilience & Crash Reporting

Solid Engine v2 is designed to **never enter infinite error loops, runaway retries, or silent stuck states**. Whenever a background worker, watcher, GPU task, LangGraph node, API route, or frontend view fails or crashes, the failure is bounded, quarantined into a terminal state, and surfaced in a **centralized notification & crash-report channel** so the user immediately knows what happened and can report a clean diagnostic bundle back.

---

### 9.1 Anti-Loop & Bounded-State Guarantees

| Failure Mode | Anti-Loop Control | Terminal / Safe State |
| :--- | :--- | :--- |
| **ARQ Job Failures** (`ingest_file_job`, `extract_and_embed_job`, `classify_asset_job`) | Cap retries to **3 attempts**, retried after 30 s, then 2 min (`RETRY_DELAYS_SECONDS`); do not re-enqueue failed jobs automatically on the same asset state. | Transition asset to `AssetStatus.ERROR`, log incident, and wait for manual retry or a new file modification (`sha256` / `mtime` change). |
| **Watcher Self-Trigger Loops** (`daemon.py`) | Ignore `.solid_quarantine`, `.solid_cache`, and `*.solid_tmp`; apply a **per-path failure cooldown** so a repeatedly crashing file cannot trigger endless `watchdog` → ARQ cycles. | Skip re-enqueue during cooldown and surface a `WARNING` / `ERROR` incident. |
| **LangGraph Cycles & Hangs** (`workflow.py`, `nodes.py`) | Keep graph edges strictly acyclic (`START → load_context → privacy_gate → classify → apply_or_propose → hitl_approval/END`), enforce explicit `recursion_limit` and HTTP client timeouts. | Fail closed to `AssetStatus.INBOX` (if recoverable) or `AssetStatus.ERROR` (if unrecoverable); never bounce between DeepSeek and Claude. |
| **External Service Outages** (PostgreSQL, Redis, GPU, DeepSeek, Claude). Today the breakers count failures and open one incident per outage for PostgreSQL, Redis and GPU OCR (`report_outage` in `services/incidents.py`); they do not block work, the fallbacks do. | Short-lived **circuit breakers** open after consecutive failures to stop tight retry storms and fall back where safe (e.g., cloud LLM → `local_classify_node`, GPU → CPU fallback). | Emit a `CRITICAL` (DB/Redis) or `WARNING` (LLM/GPU fallback) incident once per outage window rather than spamming per file. |
| **Stuck Processing States** | Enforce ARQ `job_timeout` (`900s`). Every 30 minutes `stale_asset_sweep_job` finds files in `NEW` or `INDEXED` untouched for `STALE_ASSET_MINUTES` (120), skipping listed-only files and files waiting for OCR or a transcript. It re-queues each once; if still stuck the next time, it marks them `ERROR` with a `STALE_ASSET` incident. | Actionable incident and a Retry button. |

---

### 9.2 Centralized Crash & Failure Notification Architecture

Every service reports unrecovered errors into a unified three-layer notification pipeline so failures are visible even if the database or UI is down:

```mermaid
flowchart LR
    API["FastAPI API & Middleware"] --> INC["Layer 1: PostgreSQL system_incidents"]
    WRK["ARQ Worker & GPU Manager"] --> INC
    WCH["Watchdog Daemon"] --> INC
    LG["LangGraph Workflow"] --> INC

    API -->|"Always / DB-Down Fallback"| FILE["Layer 2: .solid_cache/logs/crash_report.jsonl"]
    WRK -->|"Always / DB-Down Fallback"| FILE
    WCH -->|"Always / DB-Down Fallback"| FILE
    LG -->|"Always / DB-Down Fallback"| FILE

    INC -->|"GET /api/incidents"| UI["Layer 3: Control Center UI Alert Banner & Crash Panel"]
    FE["React Error Boundary (App.tsx)"] --> UI
    UI -->|"1-Click Copy Bug Report"| USER["Redacted Markdown Report for User & AI Assistant"]
    FILE -->|"Readable When API/DB Offline"| USER
```

#### Layer 1 — Persistent Incident Store (`system_incidents` + `/api/incidents`)
All non-fatal errors and unhandled crashes that occur while PostgreSQL is reachable are persisted in a dedicated `system_incidents` table and exposed via `GET /api/incidents`, `POST /api/incidents/{id}/resolve`, and `POST /api/incidents/{id}/retry`:

- `id` (`UUID`): Unique incident identifier for tracking and reporting.
- `created_at` (`TIMESTAMPTZ`, UTC): Exact failure timestamp.
- `service` (`api` | `worker` | `watcher` | `gpu` | `langgraph` | `frontend`): Originating subsystem.
- `severity` (`WARNING` | `ERROR` | `CRITICAL`): Impact level (`CRITICAL` for DB/Redis/disk safety failures, `ERROR` for failed jobs/unhandled exceptions, `WARNING` for degraded fallbacks).
- `error_code` (`str`): Machine-readable category (e.g., `ARQ_MAX_RETRIES`, `CUDA_OOM`, `LLM_TIMEOUT`, `SAFE_MOVE_ABORTED`, `UNHANDLED_EXCEPTION`).
- `message` (`text`): Concise human-readable summary of what failed and why.
- `traceback` (`text`, sanitized): Stack trace with API keys, auth headers, and sensitive document previews stripped.
- `context` (`JSONB`): Correlation IDs (`asset_id`, `root_id`, `group_id`, `proposal_id`, `thread_id`), retry count, and active model/config flags.
- `resolved_at` (`TIMESTAMPTZ | None`): Timestamp when dismissed, resolved, or retried successfully.

#### Layer 2 — Offline Fallback Crash File (`.solid_cache/logs/crash_report.jsonl`)
If PostgreSQL, Redis, or FastAPI itself crashes or cannot be reached, every backend process writes a structured JSON-lines entry to `.solid_cache/logs/crash_report.jsonl` (with log rotation so disk usage stays bounded):

- Never requires DB or network availability to record a crash.
- Automatically redacts `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, connection passwords, and any text from `local_only` or sensitive (`SENSITIVE_PATTERNS`) files.
- Can always be opened directly or shared even when the Control Center UI cannot connect to the backend.

#### Layer 3 — Control Center UI Notification & 1-Click Bug Report
Inside the React Control Center (`frontend/`):

1. **Global React Error Boundary (`src/App.tsx`):** Catches rendering/runtime exceptions anywhere in the UI so a frontend bug never leaves a blank white screen—renders a recovery card with **Reload View** and **Copy Bug Report**.
2. **Global Alert Banner & Sidebar Badge:** Whenever `GET /api/incidents?unresolved=true` returns active `ERROR` or `CRITICAL` items (or `/api/health` is `degraded` / `offline`), a persistent badge on **Health Dashboard** and a top dismissible banner alert the user immediately.
3. **System Alerts & Crash Log Panel (`DashboardPage.tsx`):** Lists recent unresolved incidents with severity, service name, affected `asset_id`/path, and three actions:
   - **Retry** (re-triggers the failed asset/job safely, resetting retry counter once).
   - **Mark Resolved** (clears the banner after inspection).
   - **Copy Bug Report** (copies a pre-formatted, redacted Markdown diagnostic report to the clipboard).

---

### 9.3 How to Report a Failure Back

When an alert appears in the **Health Dashboard** (or if the backend fails to start), click **Copy Bug Report** (or copy the latest entry from `.solid_cache/logs/crash_report.jsonl`) and paste it back. The standardized report format contains everything needed to diagnose and fix the root cause without leaking secrets:

```markdown
### Solid Engine Bug Report
- **Incident ID:** `<uuid>`
- **Timestamp (UTC):** `YYYY-MM-DDTHH:MM:SSZ`
- **Service / Severity:** `worker` / `ERROR`
- **Error Code:** `ARQ_MAX_RETRIES`
- **System Health:** `db=ok | pgvector=ok | redis=ok | gpu=RTX 3070 Ti (4120/8192 MB)`
- **Context:** `asset_id=<uuid>, root_id=<uuid>, retries=3/3`
- **What Happened:** `<concise error message>`
- **Sanitized Traceback / Logs:**
  ```text
  <redacted stack trace — no API keys or sensitive file contents>
  ```
```

#### Privacy & Redaction Checklist for Reports
Before sharing logs manually from terminal output or `crash_report.jsonl`:
- Confirm `.env` values (`DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `DATABASE_URL` credentials) are redacted.
- Confirm file text previews from `local_only` roots or sensitive documents (finance, identity, health) are omitted.
