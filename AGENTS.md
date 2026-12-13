# Solid Engine v2 — Agent & Engineering Rules (`AGENTS.md`)

This file defines mandatory rules for maintaining a safe, zero-loss, and clean working environment in **Solid Engine v2**, along with best practices for writing, modifying, and verifying code.

## 0. Work Boundaries (read first)

These rules apply to every person and every AI agent (Claude, Codex, Antigravity, Copilot or any other). The step-by-step version is in [CONTRIBUTING.md](CONTRIBUTING.md).

1. **The repo is the source of truth.** Project state lives in [`STATUS.md`](STATUS.md) (Now, Built, Planned). Notion and other tools only mirror it; never treat them as the master copy.
2. **Every change goes through a pull request.** Work on a short-lived branch, open a pull request to `main`, and let CI pass. Agents never push to `main` directly and never merge their own pull request unless the owner says so in that conversation.
3. **Every pull request updates `STATUS.md`.** Add a row to **Built** for finished work (date merged, what, branch), and change **Now** and **Planned** when they change. CI fails a pull request that leaves `STATUS.md` untouched.
4. **Every commit is signed off.** Each commit message ends with a `Signed-off-by:` trailer naming who made the change. People use `git commit -s`. Agents sign as themselves, for example `Signed-off-by: Claude Opus 5.5 (agent) <noreply@anthropic.com>`, and may add `Requested-by: <person>`. CI fails a pull request with an unsigned commit.
5. **Nothing tied to one computer is committed.** No absolute paths (`C:\Users\...`, `D:\...`, `/home/<name>/...`), no usernames, hardware notes, API keys, `.env`, editor settings, databases, logs or caches. Machine settings go in `.env` (template: [`.env.example`](.env.example)); notes about one computer go in the git-ignored `.local/` folder (template: [`docs/templates/machine-notes.example.md`](docs/templates/machine-notes.example.md)). Code builds paths from `REPO_ROOT` in `backend/app/config.py` or from settings, never from a fixed location.
6. **Windows first.** The app must install and run on any Windows 10/11 PC or laptop from a fresh clone with `SolidEngine.bat`. Keep `.bat`/`.ps1` files working (CRLF line endings come from `.gitattributes`), use `pathlib` instead of string paths, and keep Linux/macOS (`start.sh`) working too.
7. **Stay in scope.** One goal per pull request. Ask the owner before new features, new dependencies, paid APIs, downloads, or changes to live data.

## Modular Rule Suite (`.agents/rules/`)

All new upgrades and modules must also follow the modular Antigravity workspace rules in `.agents/rules/`:
- [01-upgrade-and-module-lifecycle.md](.agents/rules/01-upgrade-and-module-lifecycle.md) — Modularity, backwards-compatible schema/API evolution, dependency hygiene, and Definition of Done.
- [02-backend-api-and-data-standards.md](.agents/rules/02-backend-api-and-data-standards.md) — Thin FastAPI routers, SQLAlchemy 2.0 async/N+1 prevention, non-blocking I/O, and structured logging.
- [03-ai-privacy-and-gpu-standards.md](.agents/rules/03-ai-privacy-and-gpu-standards.md) — Privacy Gate enforcement, untrusted LLM output validation, cost guardrails, LangGraph HITL, and 8 GB VRAM safety.
- [04-frontend-security-and-testing.md](.agents/rules/04-frontend-security-and-testing.md) — Strict TypeScript/React UX, path & SHA-256 security invariants, and isolated regression testing.

---

## 1. Workspace & Repository Hygiene

- **Single Canonical Source of Truth:**
  - Keep all project code, docs, and configuration inside `solid-engine/`. Never leave stray `.zip` archives, duplicate copies (`*_old`, `*_copy`, `*_backup`), or scratch scripts in the workspace root or repository folders.
  - Manage Python dependencies exclusively in `backend/pyproject.toml` (never create parallel `requirements.txt` files unless explicitly requested).
  - Manage frontend dependencies exclusively in `frontend/package.json`.
- **Never Commit Secrets or Runtime Artifacts:**
  - Keep `.env`, `.local/`, `.venv/`, `venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.ruff_cache/`, `.solid_cache/`, `.solid_runtime/`, `.solid_logs/`, `.solid_quarantine/`, `.solid_vault/`, `.solid_models/`, `node_modules/`, `dist/`, and editor folders (`.vscode/`, `.idea/`, `.claude/settings.local.json`) excluded via `.gitignore`.
  - When adding a new environment variable to `backend/app/config.py`, always document a safe placeholder in `.env.example`—never place real API keys or credentials in `.env.example`, code, tests, or docs.
- **Keep Documentation Synchronized:**
  - Update [`STATUS.md`](STATUS.md) in **every** pull request (see section 0).
  - Update `docs/PLANNED_UPGRADES.md` after **every** completed upgrade (updating the baseline snapshot, completed log, verification counts, and next-up sequence so any agent can resume seamlessly).
  - Update `docs/ARCHITECTURE_AND_GUIDE.md` whenever REST endpoints, database tables/enums, LangGraph nodes, or env vars change.
  - Update `docs/TECH_STACK_REQUIREMENTS.md` whenever dependencies, models, or runtime requirements change.

---

## 2. Non-Negotiable Solid Engine Safety Invariants

Never weaken, bypass, or work around these core zero-loss and privacy guarantees:

1. **Zero Hard Deletes:**
   - Never call `os.remove()`, `Path.unlink()`, or `shutil.rmtree()` on user-tracked assets.
   - Always soft-delete via `SafeExecutor.quarantine_asset()` (`backend/app/services/executor.py`), which moves files into `<watched_root>/.solid_quarantine/YYYY-MM-DD/<asset_id>_<filename>` and records a reversible `AuditLog`.
2. **Hash-Verified & Zero-Overwrite Moves:**
   - All physical disk moves must go through `SafeExecutor.move_asset()` (or `_verified_move()`), which computes SHA-256 before and after transfer, uses `_unique_destination()` to prevent overwrites, and uses an atomic `os.replace()` (or copy-verify-unlink `.solid_tmp` fallback across devices).
3. **Never Silently Purge Vanished Files:**
   - Missing files on disk must be marked `AssetStatus.MISSING` with `missing_since` timestamped (`reconciler.py` / `arq_worker.py`) so external moves/renames can be recovered via `sha256`.
4. **Strict Privacy Gate Enforcement:**
   - Any file inside a `WatchedRoot` with `local_only=True`, or flagged by `detect_sensitivity()` (`SENSITIVE_PATTERNS` in `backend/app/graph/nodes.py`), must route exclusively to `local_classify_node` and must **never** be sent to DeepSeek, Claude, or any external network service.
5. **Mandatory HITL Approval for Physical Disk Mutations:**
   - High-confidence metadata links (`AssetLink`) may apply automatically at `>= AUTO_LINK_CONFIDENCE_THRESHOLD`, but any AI-suggested physical disk move must create an `ActionProposal` and pause via LangGraph `interrupt()` in `hitl_approval_node` until approved via `POST /api/proposals/{proposal_id}/decide`.
6. **Mandatory Cloud Spend Guard:**
   - Every cloud LLM call (`classify_with_deepseek`, `review_with_claude`, `compare_near_duplicates_with_claude`) must check `await can_spend_cloud(db)` beforehand and call `await record_usage(db, ...)` immediately afterward (`backend/app/services/cost_guard.py`).
7. **8 GB VRAM Safety (`RTX3070TiManager`):**
   - Heavy GPU models (`Docling` OCR and `faster-whisper`) must remain guarded by `RTX3070TiManager._heavy_lock` in `backend/app/workers/gpu_service.py` so they never load simultaneously, and workers must call `gpu_manager.maybe_evict_idle()` after processing.

---

## 3. Backend Engineering Standards (`backend/`)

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

---

## 4. Frontend Engineering Standards (`frontend/`)

- **TypeScript & React:**
  - Maintain `strict: true` (`frontend/tsconfig.json`); avoid `any` and keep interfaces synchronized with FastAPI Pydantic schemas in `frontend/src/api/client.ts`.
  - All HTTP requests must go through the centralized `api` client in `frontend/src/api/client.ts` using relative `/api/...` paths (proxied by Vite in dev via `vite.config.ts`). Never hardcode `http://localhost:8000` inside page components.
- **UI & UX Safety:**
  - Keep components modular, functional, and styled consistently with Tailwind CSS (`slate-950` / `slate-900` dark theme).
  - Disable action buttons (`busyId` / loading state) during mutating requests (`reconcile`, `resolve`, `decide`, `rollback`) and surface clear inline status or error notices to the user.

---

## 5. Testing & Verification Checklist

- **Test Isolation:**
  - Place tests under `backend/tests/` and use `pytest`'s `tmp_path` fixture for all filesystem operations. Never run tests against real user folders, production databases, or live paid cloud APIs.
- **Before Considering Any Change Done:**
  - **Backend changes:** Run from `backend/`:
    ```bash
    ruff check app tests
    pytest
    ```
  - **Frontend changes:** Run from `frontend/`:
    ```bash
    npm run build
    ```
    (`tsc && vite build` verifies both strict TypeScript compilation and Vite bundling.)
  - Only report tests, builds, or linters as passing if actually executed after the final edit with all checks passing.

---

## 6. AI Agent Conduct

- **Resume & Handoff Continuity:** Read [`STATUS.md`](STATUS.md) first, then `docs/PLANNED_UPGRADES.md` before starting any upgrade or module, and update its baseline snapshot, completed log, and next-up sequence before finishing.
- **Inspect Before Editing:** Read the target files and their callers before proposing or applying changes; follow existing project conventions.
- **Minimal, Scoped Diffs:** Do not refactor unrelated modules, alter existing docstrings/comments outside your task scope, or invent new dependencies when existing libraries already cover the need.
- **Sign Off and Hand Off:** Sign off every commit (section 0) and leave `STATUS.md` saying what you did and what is next, so the next agent on any computer can continue.
- **Zero-Fabrication Reporting:** Report only file paths, symbols, behaviors, and command outputs directly observed in this repository. If a required tool (e.g., Docker, `npm`, GPU drivers) is missing on `PATH`, state the gap clearly rather than working around safety checks.
