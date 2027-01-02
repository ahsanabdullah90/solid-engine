# Engineering standards

How to write code for Solid Engine: backend, AI and privacy, frontend, file safety and tests.
The rules for how we work (branches, sign-off, STATUS.md, checks) and the non-negotiable safety invariants are in [AGENTS.md](../AGENTS.md); this page is the detail behind them.

**How rules are enforced.** *PR check* is `.github/scripts/check_pr_rules.py`, run on every pull request. *Full CI* is the run of the `CI` workflow on `main` once a day and on demand. *Before a merge* means the commands in [`AGENTS.md` §7](../AGENTS.md#7-checks), run by the author. A rule with no check named is checked by the reviewer (the planner) before the merge.

## 1. Module design and lifecycle

### Design & Modularity
- **Single Responsibility:** Keep each module focused on one domain (`api/` for HTTP contracts, `services/` for pure/reusable business logic, `db/` for ORM/sessions, `modules/` for one package per feature, `watcher/` for filesystem observation, `workers/` for ARQ/GPU jobs).
- **Zero Circular Imports & Explicit Interfaces:** Define clear function signatures, Pydantic schemas, and dataclasses; never import routers into services (`lint-imports` in full CI checks this; a module's own router is the one case it does not see) or services into `db/models.py`.
- **Reuse Before Rebuilding:** Always reuse existing primitives (`SafeExecutor`, `hashing`, `cost_guard`, `gpu_manager`, `detect_sensitivity`, `api` client) instead of duplicating logic across modules.

### Backwards-Compatible Upgrades
- **Additive Schema & API Evolution:** Prefer additive columns/fields with safe defaults over breaking existing REST payloads or database columns.
- **Explicit Database Migrations:** Every change to `backend/app/db/models.py` must be paired with an Alembic migration under `backend/alembic/versions/`. Never rely on runtime table auto-creation for production upgrades.
- **Centralized Configuration:** Add all new runtime settings to `backend/app/config.py` (`Settings`) with safe defaults and document placeholder keys in `.env.example` (never hardcode secrets or CWD-fragile relative paths).

### Dependency Hygiene
- **Justify Every New Package:** Prefer Python stdlib or already-installed stack dependencies (`FastAPI`, `SQLAlchemy`, `Pydantic`, `Pillow`, `React`, `Tailwind`, `lucide-react`) before adding new dependencies.
- **Single Dependency Manifests:** Declare Python packages only in `backend/pyproject.toml` (`[project.dependencies]`, `[gpu]`, or `[dev]`) and frontend packages only in `frontend/package.json`. Keep `docs/SETUP.md` synchronized.
- **Locked Versions:** `backend/uv.lock` fixes the version of every Python package, and `backend/constraints.txt` is written from it for `pip`. After changing dependencies run `python scripts/lock.py` in `backend/` (needs `uv`; `--upgrade` moves to newer versions) and commit the files it writes: those two and `requirements-bundle.txt`, the hash-checked list of what the installer will carry (no add-ons). *Check: full CI fails when they are out of date.* The GPU packages are not pinned: PyTorch comes from its own download index on the PC that has the card. `frontend/package-lock.json` does the same for npm.

### Licences
- **Code the app imports:** MIT, MIT-0, BSD (0BSD too), ISC, Zlib, CC0-1.0, Apache-2.0, MPL-2.0, PostgreSQL, BlueOak-1.0.0 (permissive: it asks only that its text or a link goes with each copy) or Python Software Foundation (PSF-2.0, Python-2.0) licences. Ask the planner before adding any other. *Check: full CI (`.github/scripts/licences.py`, which reads each locked package's own licence).*
- **One exception in place:** `psycopg` (LGPL-3.0), installed unchanged from PyPI as a separate library (`psycopg`, `psycopg-binary`, `psycopg-pool`). *Check: full CI.*
- **GPL and AGPL:** only as a separate program the app starts, or as a design reference with no copied code. *Check: reviewer checks it.*
- **What a package carries inside counts too**, such as libraries bundled in its wheel. *Check: reviewer checks it.* Known case: the `av` wheel (transcription) includes the GPL libraries x264 and x265. That is allowed for the owner's own use and must be settled (a build without them, or a separate program) before the installer or any public release.
- **Build and test tools** follow the same list; `caniuse-lite` (browser data, CC-BY-4.0) is the one exception. *Check: full CI.*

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
  - `app/services/` — Pure/reusable domain services (`hashing.py`, `extractors.py`, `executor.py`, `llm_clients.py`, `cost_guard.py`).
  - `app/db/` — SQLAlchemy 2.0 ORM models (`models.py`), async session lifecycle (`session.py`), and idempotent seeds (`seed.py`).
  - `app/modules/sorting/` — LangGraph `FileProcessingState`, nodes, and compiled `StateGraph` + `AsyncPostgresSaver` entry points.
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
- **Centralized Incident & Crash Notification:** Persist unhandled exceptions and terminal failures to `system_incidents` (surfaced via `GET /api/incidents`) and always append a redacted JSON-lines record to `.solid_cache/logs/crash_report.jsonl` as an offline fallback when PostgreSQL/API is unreachable (see [ARCHITECTURE.md section 8](ARCHITECTURE.md#8-running-testing--crash-reporting)).
- **Zero Secret/PII Leakage in Logs:** Never log API keys, auth headers, or raw contents of sensitive user documents.

## 3. AI, privacy gate, LangGraph and GPU

### Privacy-by-Design (Zero Cloud Leakage)
Safety invariants live in [`AGENTS.md` §8](../AGENTS.md#8-safety-invariants-never-weaken-these). Code-level implementation rules:
- **Single privacy helper (`app/services/privacy.py`):** sorting, duplicate comparison, expiry, and chat all check privacy through `is_private_content`, `linked_to_private_category`, `needs_cloud_consent`, and `cloud_consent_block`. Never write a second sensitive-word check; the check must read the full text, not a cut-off prefix.
- **Payload minimization:** truncate text previews (`<= 4,000` chars), send only candidate metadata, and pass `cloud_filename` (cleaned file name only, never the folder path).
- **Unreadable images wait for consent:** images with `< CLOUD_CONSENT_MIN_TEXT_CHARS` readable text route locally and create a grouped `CLOUD_SEND` proposal (`CLOUD_CONSENT_NEEDED`). *Keep on this computer* is final and never re-asked.

### Untrusted LLM Output Validation
- **Validate Every Field:** Treat all JSON from DeepSeek or Claude as untrusted input:
  - Safely parse JSON with defensive fallbacks (`_safe_parse_json`).
  - Validate `target_type` (`PROJECT` / `CATEGORY` / `NONE`) and verify `uuid.UUID(target_id)` parses cleanly **and** corresponds to an existing active `Project` or `Category` row in PostgreSQL before creating an `AssetLink`.
  - Validate any `suggested_move_folder` path so it resolves strictly within an authorized `Project.canonical_folder` or `WatchedRoot.root_path`. On any validation failure, park safely in `AssetStatus.INBOX`.

### Cost Governance & Tiered Routing
- **Cheapest Tier First:** Deterministic rules & hashing -> local GPU (`BAAI/bge-m3`) -> Claude Haiku (`claude-haiku-5-5`, the first cloud pass) -> DeepSeek (`deepseek-flash`, backup only when Haiku gives no answer).
- **Mandatory Spend Guard:** Every cloud LLM call must verify `await can_spend_cloud(db)` beforehand and persist token counts via `await record_usage(db, ...)` immediately after (`app/services/cost_guard.py`).

### LangGraph & HITL Integrity (`app/modules/sorting/`)
- **Unique Thread IDs & Durable Checkpoints:** Use unique per-run `thread_id` values backed by `AsyncPostgresSaver` and store the exact `thread_id` on `ActionProposal`.
- **Mandatory Human Approval:** Never let an AI agent execute physical disk moves, renames, or deletions autonomously—always pause via `interrupt()` and execute only through `SafeExecutor` after explicit user approval.

### Local GPU & 8 GB VRAM Safety (`app/workers/gpu_service.py`)
- **Mutual Exclusion Lock:** Keep `Docling` OCR and `faster-whisper` behind `LocalGpuManager._heavy_lock`  so they never share memory or VRAM concurrently; call `torch.cuda.empty_cache()` on eviction and `gpu_manager.maybe_evict_idle()` after jobs.
- **CPU Fallback:** Every extraction and embedding path must remain functional when `ENABLE_LOCAL_GPU=false` or CUDA is unavailable.

## 4. Frontend (`frontend/`)
- **Strict TypeScript:** Maintain `"strict": true` (`tsconfig.json`). Never introduce `any` or untyped API responses. Answer types come from `src/api/schema.d.ts`, generated from `backend/openapi.json` (see `tools/api-types/README.md`; *Check: full CI fails when it differs*); a screen not yet moved keeps its interfaces in `src/api/client.ts` synchronized with the backend's Pydantic models by hand.
- **Centralized API Client:** Route all HTTP calls through `frontend/src/api/client.ts` using relative `/api/...` paths (proxied by `vite.config.ts`). Never hardcode hostnames or ports inside React components.
- **Server data (TanStack Query):** every query key starts with a group from `src/api/liveEvents.ts`, so a live event can mark it old. A screen does not add a timer for data an event covers. An event only says "ask again": never write its content into query data. After an approval, undo, purge or vault action, refetch before the button can be used again.
- **Resilient Interactive States:** Every async user action (`fetch`, `reconcile`, `index`, `classify`, `resolve`, `decide`, `rollback`) must wrap calls in `try/catch/finally`, disable buttons while in flight, show loading/empty states, and render clear user-facing error/success notices.
- **Crash Visibility & Bug Reporting:** Wrap the app in a global React Error Boundary (`App.tsx`), surface unresolved `ERROR`/`CRITICAL` backend incidents via a visible alert banner/badge, and provide a 1-click redacted **Copy Bug Report** action (see [ARCHITECTURE.md section 8](ARCHITECTURE.md#8-running-testing--crash-reporting)).
- **XSS & Accessibility:** Rely on React's default escaping (never use `dangerouslySetInnerHTML`), use semantic HTML (`<button>`, `<label>`, `<table>`), and keep Tailwind styling consistent with the `slate-950`/`slate-900` Control Center theme.

## 5. Filesystem and path security
- **Path Canonicalization & Containment:** Normalize paths with `Path.resolve()`, validate directory boundaries before serving cached files or executing moves, and ignore `.solid_quarantine` / temp files consistently.
- **Zero-Loss Mutation Invariants:**
  - Verify `sha256` *before* moving (and abort *before* touching disk if a rollback target changed).
  - Verify `sha256` *after* moving (`_verified_move`) and never overwrite existing files (`_unique_destination`).
  - Never hard-delete user files—soft-delete exclusively into `.solid_quarantine/YYYY-MM-DD/` with a reversible `AuditLog`.

## 6. Testing

### Test strategy
Many fast tests of single parts, fewer that use a real database, and a few of the whole app.

| Level | What it covers | Where | Check |
| --- | --- | --- | --- |
| Unit and component | One function, service or screen, with temporary folders and fake cloud calls | `backend/tests/`, `frontend/src/__tests__/`, `tests/` (repo tools) | Full CI, on Linux and Windows; the screen tests on Linux only, and on Windows the agent board's tests only on `main` or when the board changed |
| Database | Services, routes and migrations against PostgreSQL; needs `RUN_DB_TESTS=1` and a database whose name contains `test` | `backend/tests/` | Full CI, Linux only |
| Migrations | Upgrade, match with the models, downgrade | `backend/alembic/` | Full CI, Linux only |
| Screen, end to end | The app started by its own launcher on an empty machine and driven in a browser (add a folder, approve a move, undo it, set a copy aside and restore it), then started again. `SOLID_NO_POPUP=1` turns the launcher's popups off | `frontend/e2e/`, `.github/scripts/e2e.py` | Full CI, on Linux and Windows. The update from an older version runs on Windows when full CI is started by hand with `update_from` |
| Whole app | The trial on copies of real files (`python -m tools.trial_copy`) | `tools/trial_copy` | Not in CI; the reviewer checks that a change to the pipeline was tried |

Code style and types: `ruff check`, the backend type check and the frontend `typecheck` run in full CI; `ruff format --check` runs before a merge.

- **Backend types:** `mypy app` passes against the recorded baseline in `backend/pyproject.toml`. That list only gets shorter. *Check: full CI, step "Type check".*
- **Coverage floor:** backend tests stay at or above `fail_under` in `backend/pyproject.toml`. Raise it, never lower it. *Check: full CI, step "Backend tests, with coverage and its floor" (Linux, with the database).*

### Test rules
- **Isolated, Deterministic Tests:**
  - Use `pytest` `tmp_path` fixtures for all filesystem, hashing, extractor, and executor tests.
  - Mock external LLM APIs (`DeepSeek`, `Claude`) and heavy GPU downloads; never touch real user directories or spend cloud quota in tests.
- **Regression Coverage Required:** Every bug fix (especially P0/P1 safety, privacy, or rollback fixes) must include a targeted regression test proving the failure mode is prevented.
- **Checks:** run the checks in [AGENTS.md](../AGENTS.md#7-checks) and report only what you actually ran.
- **No test is skipped, disabled or weakened to get a passing run.** *Check: reviewer checks it.*

## 7. Definition of done

A change is done when:
1. Types, schemas and error handling are complete and strict.
2. Isolated tests exist (with `tmp_path` and mocks: no real user folders, no paid LLM calls).
3. The checks in [AGENTS.md](../AGENTS.md#7-checks) pass, and you report only what you ran.
4. `STATUS.md` is updated, and so are [ARCHITECTURE.md](ARCHITECTURE.md) (endpoints, tables, graph nodes, settings) and [SETUP.md](SETUP.md) (requirements, models, optional tools) when those change. New settings also get a placeholder in `.env.example`.
5. The pull request says what tests and documents changed, and links a decision record ([`docs/adr/`](adr/template.md)) if a major part of the stack changed.

## 8. Security checklist

The items of [OWASP ASVS 5.0](https://owasp.org/www-project-application-security-verification-standard/) that apply to a local, single-user app, by chapter. The safety rules in [`AGENTS.md` §8](../AGENTS.md#8-safety-invariants-never-weaken-these) come first; the threats behind them are in [ARCHITECTURE.md](ARCHITECTURE.md#9-threat-model).

| ASVS | Rule | Check |
| --- | --- | --- |
| V1 Encoding and Sanitization | Database queries bind their values; programs are started with an argument list, never through a shell; screens never use `dangerouslySetInnerHTML` | Reviewer checks it |
| V2 Validation and Business Logic | Request bodies have Pydantic models; answers from an AI are validated before use | Full CI (`test_p0_safety_and_resilience.py`); reviewer for new routes |
| V3 Web Frontend, V4 API | Foreign host names, foreign live-feed origins and change requests without the app's header are refused | Full CI (`test_api_guard.py`, `test_ws_origin.py`) |
| V4 API | List routes have a `limit` with bounds | Reviewer checks it |
| V5 File Handling | Paths are resolved and must stay inside their allowed folder; files move only through `SafeExecutor` | Full CI (`test_preview_diff.py`, `test_purge_guards.py`); reviewer for new file code |
| V6 to V10 Sign-in, sessions, permissions, tokens, OAuth | Not applicable: one user, no accounts. Adding any needs a decision record | Reviewer checks it |
| V11 Cryptography | Only the `cryptography` package and `hashlib`, never a home-made method; vault passphrases are not written to disk | Full CI (`test_personal_vault.py`); reviewer checks it |
| V12 Secure Communication | Calls that leave the computer use HTTPS with certificate checks on | Reviewer checks it |
| V13 Configuration | No secrets or machine files in Git; services listen on this computer only; keys saved in the app go through `secret_store.py` | PR check (machine files); reviewer for secrets and ports |
| V14 Data Protection | Private files stay off the cloud (rule 4), including in backups | Full CI (`test_privacy.py`, `test_cloud_outbound.py`, `test_backup_cloud_database.py`, `test_backup_cloud_files.py`) |
| V15 Secure Coding and Architecture | Dependency versions are locked | Full CI (`lock.py --check`, `tests/test_lockfile.py`) |
| V16 Security Logging and Error Handling | Stored errors are redacted; keys and file contents are never logged | Full CI (`test_p0_safety_and_resilience.py`); reviewer for new log lines |
| V17 WebRTC | Not applicable | |

## 9. Accessibility

Target: [WCAG 2.2](https://www.w3.org/TR/WCAG22/) level AA. These rules apply to every new or changed screen; the existing screens have not been audited. There is no automatic accessibility check, so **the reviewer checks them**.

- Use real buttons, links, labels and tables, so the keyboard and screen readers work.
- Everything can be done with the keyboard, the focused item is visible and nothing covers it.
- Every input has a label, and every icon-only button has a name.
- Text contrast is at least 4.5:1 (3:1 for large text); controls and meaningful graphics at least 3:1.
- Clickable targets are at least 24 by 24 CSS pixels, or well spaced.
- Colour is never the only sign of a state.
- Anything done by dragging can also be done with a click.

## 10. Version numbers

The app follows [Semantic Versioning](https://semver.org/) `MAJOR.MINOR.PATCH`:

- **MAJOR:** an update the owner has to act on by hand, or that cannot read earlier data or backups.
- **MINOR:** a new feature that keeps existing data and settings working.
- **PATCH:** fixes only.

The number is written in `backend/pyproject.toml`. `frontend/package.json`, its lock file and `backend/uv.lock` carry a copy of it, and it changes when a version is released, not in every pull request. *Check: full CI (`tests/release/test_rules.py`).*

### Releasing
1. In one pull request: the number in `backend/pyproject.toml` and its copies, and 3 to 6 plain lines at the top of `backend/app/release_notes.txt`. A database change raises the second number at least. *Check: PR check (`python -m tools.release.rules`).*
2. Full CI green on `main`, the update run from the oldest version included.
3. Tag `vX.Y.Z` on `main`, then run **Release build** on the tag. It builds twice, compares, installs what it packed and leaves a draft.
4. The package carries its licences (`LICENSES.txt`) and the same list for programs (`parts.cdx.json`, CycloneDX).
5. The owner tries the draft and publishes it. Signing is not set up.

## 11. Upgrades of what the app stands on

Once a month, and when a security report names a part: look at the Dependabot pull requests, the `pip-audit` result and `.github/security-exceptions.json`. Start moving to a newer major version a year before support ends. A download to the owner's computers needs the owner's yes.

| Part | In use | Support ends | Source |
| --- | --- | --- | --- |
| Node.js (building the screens) | 24 (22.12 or newer still runs the app) | 30 April 2028 | [Release schedule](https://github.com/nodejs/Release) |
| Python | 3.12 | October 2028 | [Status of versions](https://devguide.python.org/versions/) |
| PostgreSQL | 16 | 9 November 2028 | [Versioning policy](https://www.postgresql.org/support/versioning) |
| Redis | 7.4 | 1 December 2029 | [Version management](https://redis.io/docs/latest/operate/oss_and_stack/install/version-mgmt/) |

pgvector publishes no end date; it moves with PostgreSQL. Dates were read on 31 December 2026. *Check: reviewer, in the monthly look.*
