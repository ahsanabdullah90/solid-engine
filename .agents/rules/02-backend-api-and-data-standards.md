---
description: Industry best practices for FastAPI routers, SQLAlchemy 2.0 async queries, non-blocking execution, and structured logging.
---

# Backend API, Database & Async Standards

Apply these rules to every file under `backend/app/`:

## 1. REST API Contracts (`app/api/`)
- **Thin Route Handlers:** Routers validate inputs, inject `AsyncSession` via `Depends(get_db)`, call domain services, and map domain errors to HTTP status codes. Keep filesystem I/O, hashing, and LLM prompts out of route functions.
- **Explicit Schemas & Status Codes:** Define Pydantic v2 request/response models (`ConfigDict(from_attributes=True)`) and return consistent status codes (`201` created, `204` no content, `400` invalid request, `403` privacy/policy blocked, `404` not found, `409` conflict/duplicate, `422` validation error, `429` spend cap reached).
- **Bounded Queries & Idempotency:** Enforce explicit `limit` bounds (`ge=1, le=500`) on list endpoints and design mutations (seeding, indexing, reconciliation, linking) to be safe when retried.

## 2. Database & Query Performance (`app/db/`, `app/services/`)
- **Async SQLAlchemy 2.0:** Use `select()`, `await db.scalar()`, `await db.scalars()`, and `AsyncSession` consistently. Never use legacy 1.x `.query()` patterns.
- **Prevent N+1 Queries:** Use `selectinload(...)` or batched `WHERE id IN (...)` lookups instead of issuing `await db.get(...)` inside loops.
- **Minimal Projections & Indexing:** For large scans (e.g., `perceptual_hash`, `embedding`, `sha256`), project only the columns needed and ensure filter/join columns have B-tree or HNSW indexes.
- **Atomic State Consistency:** Perform preconditions and hash checks *before* committing DB mutations or moving files on disk; roll back cleanly on failure.

## 3. Non-Blocking Async, Anti-Loop & Resilience
- **Never Block the Event Loop:** Offload synchronous CPU/disk/ML work (`os.walk`, `compute_sha256`, `compute_fast_hash`, `PIL`, `pypdf`, `Docling`, `faster-whisper`, `SentenceTransformer`) via `asyncio.to_thread()` or enqueue to ARQ (`arq_worker.py`).
- **Bounded Retries & Terminal `ERROR` State:** Cap ARQ job retries (max `3` attempts with exponential backoff). On exhaustion, transition the asset to `AssetStatus.ERROR`, log an incident, and stop re-enqueueing until manual retry or file content change.
- **Watcher Cooldowns & Circuit Breakers:** Never watch `.solid_quarantine`, `.solid_cache`, or `*.solid_tmp`; enforce per-path failure cooldowns in `daemon.py`, acyclic LangGraph execution with `recursion_limit`, and short-lived circuit breakers on repeated DB/Redis/GPU/LLM outages.
- **Timeouts & Graceful Fallbacks:** Set explicit client timeouts on network calls, handle `OSError`/`SQLAlchemyError` explicitly without swallowing silent failures, and store all timestamps as timezone-aware UTC (`datetime.now(timezone.utc)`).

## 4. Structured Observability & Crash Reporting
- **Module-Scoped Loggers:** Use `logging.getLogger("solid_engine.<module>")` with contextual IDs (`asset_id`, `root_id`, `group_id`, `proposal_id`).
- **Centralized Incident & Crash Notification:** Persist unhandled exceptions and terminal failures to `system_incidents` (surfaced via `GET /api/incidents`) and always append a redacted JSON-lines record to `.solid_cache/logs/crash_report.jsonl` as an offline fallback when PostgreSQL/API is unreachable (see `docs/ERROR_HANDLING_AND_RESILIENCE.md`).
- **Zero Secret/PII Leakage in Logs:** Never log API keys, auth headers, or raw contents of sensitive user documents.
