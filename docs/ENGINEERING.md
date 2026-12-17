# Engineering standards

How to write code for Solid Engine: backend, AI and privacy, frontend, file safety and tests.
The rules for how we work (branches, sign-off, STATUS.md, checks) and the non-negotiable safety invariants are in [AGENTS.md](../AGENTS.md); this page is the detail behind them.

## 1. Module design and lifecycle

### Design & Modularity
- **Single Responsibility:** Keep each module focused on one domain (`api/` for HTTP contracts, `services/` for pure/reusable business logic, `db/` for ORM/sessions, `graph/` for LangGraph orchestration, `watcher/` for filesystem observation, `workers/` for ARQ/GPU jobs).
- **Zero Circular Imports & Explicit Interfaces:** Define clear function signatures, Pydantic schemas, and dataclasses; never import routers into services or services into `db/models.py`.
- **Reuse Before Rebuilding:** Always reuse existing primitives (`SafeExecutor`, `hashing`, `cost_guard`, `gpu_manager`, `detect_sensitivity`, `api` client) instead of duplicating logic across modules.

### Backwards-Compatible Upgrades
- **Additive Schema & API Evolution:** Prefer additive columns/fields with safe defaults over breaking existing REST payloads or database columns.
- **Explicit Database Migrations:** Every change to `backend/app/db/models.py` must be paired with an Alembic migration under `backend/alembic/versions/`. Never rely on runtime table auto-creation for production upgrades.
- **Centralized Configuration:** Add all new runtime settings to `backend/app/config.py` (`Settings`) with safe defaults and document placeholder keys in `.env.example` (never hardcode secrets or CWD-fragile relative paths).

### Dependency Hygiene
- **Justify Every New Package:** Prefer Python stdlib or already-installed stack dependencies (`FastAPI`, `SQLAlchemy`, `Pydantic`, `Pillow`, `React`, `Tailwind`, `lucide-react`) before adding new dependencies.
- **Single Dependency Manifests:** Declare Python packages only in `backend/pyproject.toml` (`[project.dependencies]`, `[gpu]`, or `[dev]`) and frontend packages only in `frontend/package.json`. Keep `docs/SETUP.md` synchronized.

### Anti-Bloat Architectural Guardrails
Do not introduce heavy external infrastructure or duplicate subsystems that violate Solid Engine's single-machine lean core:
- **No Separate Vector DB:** Keep vector embeddings (`Vector(1024)`) inside PostgreSQL 16 (`pgvector`); never add Chroma, Qdrant, or Milvus.
- **No Heavy Desktop Shell:** Keep the browser `--app` launcher (`SolidEngine.bat`, `start.sh`); never wrap the UI in Electron or Tauri.
- **CLI Subprocess Boundary for Heavy I/O:** Use compiled Go/Rust CLIs (`rclone`, optional `restic`, optional `czkawka_cli`) behind thin subprocess adapters for cloud providers, content-defined chunked snapshots, and deep video/corrupt-file audits—never re-implement cloud SDKs or block-dedup pack formats in Python.
- **Localhost Single-User Scope:** Never add multi-user RBAC, SSO/OAuth identity servers, or public internet bindings.
- **Deterministic Math & Guarded Mutations:** Keep counts, totals, storage analytics, and folder routing deterministic via SQL + `SmartRule` + HITL approvals (`SafeExecutor` + `.solid_quarantine/`); never rely on LLMs for arithmetic or unguarded disk moves.

## 2. Backend (`backend/`)

- **Python & Typing:**
  - Target Python `>= 3.11`; include `from __future__ import annotations` at the top of new modules.
  - Add explicit type annotations to all function signatures, Pydantic schemas, and SQLAlchemy `Mapped[...]` columns.
  - Centralize all configuration in `backend/app/config.py` (`Settings` via `pydantic-settings`); never read `os.environ` ad hoc inside routes or services.
- **Module Layering & Boundaries:**
  - `app/api/` — HTTP validation, Pydantic request/response schemas, dependency injection (`get_db`), and HTTP error mapping only. No filesystem mutations or direct LLM/SQL business logic inside route handlers.
  - `app/services/` — Pure/reusable domain services (`hashing.py`, `dedup.py`, `near_dedup.py`, `extractors.py`, `executor.py`, `llm_clients.py`, `cost_guard.py`).
  - `app/db/` — SQLAlchemy 2.0 ORM models (`models.py`), async session lifecycle (`session.py`), and idempotent seeds (`seed.py`).
  - `app/graph/` — LangGraph `FileProcessingState`, nodes, and compiled `StateGraph` + `AsyncPostgresSaver` entry points.
  - `app/watcher/` & `app/workers/` — `watchdog` daemon, directory reconciler, ARQ background jobs, and GPU manager.
- **Async & Concurrency Discipline:**
  - Use `AsyncSession` (`sqlalchemy.ext.asyncio`) cleanly without blocking the event loop; wrap synchronous CPU/disk/GPU work (PIL, `pypdf`, `Docling`, `faster-whisper`, `SentenceTransformer`) in `asyncio.to_thread()`.
  - Always store and compare timezone-aware UTC datetimes (`datetime.now(timezone.utc)`).
- **Database Schema Changes:**
  - Keep `backend/app/db/models.py` and Alembic migrations (`backend/alembic/versions/`) aligned. Never mutate existing production columns destructively without an explicit migration plan.
- **Code Quality:**
  - Keep functions focused and shallow; extract shared helpers instead of duplicating logic across endpoints or jobs.
  - Add concise docstrings for new classes/functions and comment non-obvious invariants (why, not what).

### REST API Contracts (`app/api/`)
- **Thin Route Handlers:** Routers validate inputs, inject `AsyncSession` via `Depends(get_db)`, call domain services, and map domain errors to HTTP status codes. Keep filesystem I/O, hashing, and LLM prompts out of route functions.
- **Explicit Schemas & Status Codes:** Define Pydantic v2 request/response models (`ConfigDict(from_attributes=True)`) and return consistent status codes (`201` created, `204` no content, `400` invalid request, `403` privacy/policy blocked, `404` not found, `409` conflict/duplicate, `422` validation error, `429` spend cap reached).
- **Bounded Queries & Idempotency:** Enforce explicit `limit` bounds (`ge=1, le=500`) on list endpoints and design mutations (seeding, indexing, reconciliation, linking) to be safe when retried.

### Database & Query Performance (`app/db/`, `app/services/`)
- **Async SQLAlchemy 2.0:** Use `select()`, `await db.scalar()`, `await db.scalars()`, and `AsyncSession` consistently. Never use legacy 1.x `.query()` patterns.
- **Prevent N+1 Queries:** Use `selectinload(...)` or batched `WHERE id IN (...)` lookups instead of issuing `await db.get(...)` inside loops.
- **Minimal Projections & Indexing:** For large scans (e.g., `perceptual_hash`, `embedding`, `sha256`), project only the columns needed and ensure filter/join columns have B-tree or HNSW indexes.
- **Atomic State Consistency:** Perform preconditions and hash checks *before* committing DB mutations or moving files on disk; roll back cleanly on failure.

### Non-Blocking Async, Anti-Loop & Resilience
- **Never Block the Event Loop:** Offload synchronous CPU/disk/ML work (`os.walk`, `compute_sha256`, `compute_fast_hash`, `PIL`, `pypdf`, `Docling`, `faster-whisper`, `SentenceTransformer`) via `asyncio.to_thread()` or enqueue to ARQ (`arq_worker.py`).
- **Bounded Retries & Terminal `ERROR` State:** Cap ARQ job retries (max `3` attempts with exponential backoff). On exhaustion, transition the asset to `AssetStatus.ERROR`, log an incident, and stop re-enqueueing until manual retry or file content change.
- **Watcher Cooldowns & Circuit Breakers:** Never watch `.solid_quarantine`, `.solid_cache`, or `*.solid_tmp`; enforce per-path failure cooldowns in `daemon.py`, acyclic LangGraph execution with `recursion_limit`, and short-lived circuit breakers on repeated DB/Redis/GPU/LLM outages.
- **Timeouts & Graceful Fallbacks:** Set explicit client timeouts on network calls, handle `OSError`/`SQLAlchemyError` explicitly without swallowing silent failures, and store all timestamps as timezone-aware UTC (`datetime.now(timezone.utc)`).

### Structured Observability & Crash Reporting
- **Module-Scoped Loggers:** Use `logging.getLogger("solid_engine.<module>")` with contextual IDs (`asset_id`, `root_id`, `group_id`, `proposal_id`).
- **Centralized Incident & Crash Notification:** Persist unhandled exceptions and terminal failures to `system_incidents` (surfaced via `GET /api/incidents`) and always append a redacted JSON-lines record to `.solid_cache/logs/crash_report.jsonl` as an offline fallback when PostgreSQL/API is unreachable (see [ARCHITECTURE.md section 9](ARCHITECTURE.md#9-error-handling-anti-loop-resilience--crash-reporting)).
- **Zero Secret/PII Leakage in Logs:** Never log API keys, auth headers, or raw contents of sensitive user documents.

## 3. AI, privacy gate, LangGraph and GPU

### Privacy-by-Design (Zero Cloud Leakage)
- **Universal Privacy Gate:** Every cloud LLM entry point (classification, vision, near-duplicate diffing, or any future summarization/search helper) must check `WatchedRoot.local_only` and `detect_sensitivity()` (`app/graph/nodes.py`) **before** any external API call.
- **Fail Closed to Local:** If a file is flagged sensitive or `local_only`, route strictly to `local_classify_node` (or return `403` for cloud-only diff actions). Never send sensitive filenames, paths, previews, or images to DeepSeek or Claude.
- **Payload Minimization:** Truncate text previews (`<= 4,000` chars) and send only candidate metadata needed for classification. Cloud payloads carry the cleaned file name only, never the folder path (`app/services/privacy.py::cloud_filename`).
- **One privacy rule (`app/services/privacy.py`):** sorting, duplicate comparison, expiry and chat all decide "stays on this computer" through the same helpers (`is_private_content`, `linked_to_private_category`, `needs_cloud_consent`, `cloud_consent_block`). Do not write a second sensitive-word check. The sensitive-word check reads the whole text, never a cut-off start.
- **Unreadable images wait for consent:** an image with too little readable text (`CLOUD_CONSENT_MIN_TEXT_CHARS`) never goes to the cloud without an approved `CLOUD_SEND` proposal (Send on the Inbox). Keep on this computer is final: the file is not asked about again.

### Untrusted LLM Output Validation
- **Validate Every Field:** Treat all JSON from DeepSeek or Claude as untrusted input:
  - Safely parse JSON with defensive fallbacks (`_safe_parse_json`).
  - Validate `target_type` (`PROJECT` / `CATEGORY` / `NONE`) and verify `uuid.UUID(target_id)` parses cleanly **and** corresponds to an existing active `Project` or `Category` row in PostgreSQL before creating an `AssetLink`.
  - Validate any `suggested_move_folder` path so it resolves strictly within an authorized `Project.canonical_folder` or `WatchedRoot.root_path`. On any validation failure, park safely in `AssetStatus.INBOX`.

### Cost Governance & Tiered Routing
- **Cheapest Tier First:** Deterministic rules & hashing -> local GPU (`BAAI/bge-m3`) -> DeepSeek (`deepseek-chat`) -> Claude Haiku (`claude-haiku-5-5`, for images, confidence `0.55–0.85`, or near-duplicate diffs).
- **Mandatory Spend Guard:** Every cloud LLM call must verify `await can_spend_cloud(db)` beforehand and persist token counts via `await record_usage(db, ...)` immediately after (`app/services/cost_guard.py`).

### LangGraph & HITL Integrity (`app/graph/`)
- **Unique Thread IDs & Durable Checkpoints:** Use unique per-run `thread_id` values backed by `AsyncPostgresSaver` and store the exact `thread_id` on `ActionProposal`.
- **Mandatory Human Approval:** Never let an AI agent execute physical disk moves, renames, or deletions autonomously—always pause via `interrupt()` and execute only through `SafeExecutor` after explicit user approval.

### Local GPU & 8 GB VRAM Safety (`app/workers/gpu_service.py`)
- **Mutual Exclusion Lock:** Keep `Docling` OCR and `faster-whisper` behind `LocalGpuManager._heavy_lock` (alias `RTX3070TiManager`) so they never share memory or VRAM concurrently; call `torch.cuda.empty_cache()` on eviction and `gpu_manager.maybe_evict_idle()` after jobs.
- **CPU Fallback:** Every extraction and embedding path must remain functional when `ENABLE_LOCAL_GPU=false` or CUDA is unavailable.

## 4. Frontend (`frontend/`)
- **Strict TypeScript:** Maintain `"strict": true` (`tsconfig.json`). Never introduce `any` or untyped API responses; keep interfaces in `src/api/client.ts` synchronized with backend Pydantic schemas.
- **Centralized API Client:** Route all HTTP calls through `frontend/src/api/client.ts` using relative `/api/...` paths (proxied by `vite.config.ts`). Never hardcode hostnames or ports inside React components.
- **Resilient Interactive States:** Every async user action (`fetch`, `reconcile`, `index`, `classify`, `resolve`, `decide`, `rollback`) must wrap calls in `try/catch/finally`, disable buttons while in flight, show loading/empty states, and render clear user-facing error/success notices.
- **Crash Visibility & Bug Reporting:** Wrap the app in a global React Error Boundary (`App.tsx`), surface unresolved `ERROR`/`CRITICAL` backend incidents via a visible alert banner/badge, and provide a 1-click redacted **Copy Bug Report** action (see [ARCHITECTURE.md section 9](ARCHITECTURE.md#9-error-handling-anti-loop-resilience--crash-reporting)).
- **XSS & Accessibility:** Rely on React's default escaping (never use `dangerouslySetInnerHTML`), use semantic HTML (`<button>`, `<label>`, `<table>`), and keep Tailwind styling consistent with the `slate-950`/`slate-900` Control Center theme.

## 5. Filesystem and path security
- **Path Canonicalization & Containment:** Normalize paths with `Path.resolve()`, validate directory boundaries before serving cached files or executing moves, and ignore `.solid_quarantine` / temp files consistently.
- **Zero-Loss Mutation Invariants:**
  - Verify `sha256` *before* moving (and abort *before* touching disk if a rollback target changed).
  - Verify `sha256` *after* moving (`_verified_move`) and never overwrite existing files (`_unique_destination`).
  - Never hard-delete user files—soft-delete exclusively into `.solid_quarantine/YYYY-MM-DD/` with a reversible `AuditLog`.

## 6. Testing
- Place tests under `backend/tests/` (frontend tests under `frontend/src/__tests__/`).
- **Isolated, Deterministic Tests:**
  - Use `pytest` `tmp_path` fixtures for all filesystem, hashing, extractor, and executor tests.
  - Mock external LLM APIs (`DeepSeek`, `Claude`) and heavy GPU downloads; never touch real user directories or spend cloud quota in tests.
- **Regression Coverage Required:** Every bug fix (especially P0/P1 safety, privacy, or rollback fixes) must include a targeted regression test proving the failure mode is prevented.
- **Checks:** run the checks in [AGENTS.md](../AGENTS.md#checks) and report only what you actually ran.

## 7. Definition of done

A change is done when:
1. Types, schemas and error handling are complete and strict.
2. Isolated tests exist (with `tmp_path` and mocks: no real user folders, no paid LLM calls).
3. The checks in [AGENTS.md](../AGENTS.md#checks) pass, and you report only what you ran.
4. `STATUS.md` is updated, and so are [ARCHITECTURE.md](ARCHITECTURE.md) (endpoints, tables, graph nodes, settings) and [SETUP.md](SETUP.md) (requirements, models, optional tools) when those change. New settings also get a placeholder in `.env.example`.
