---
description: Upgrade lifecycle, modularity, dependency hygiene, and Definition of Done rules for new Solid Engine v2 modules.
---

# Upgrade & Module Lifecycle Standards

Apply these rules whenever adding a new module, endpoint, background job, or upgrade to **Solid Engine v2**:

## 1. Design & Modularity
- **Single Responsibility:** Keep each module focused on one domain (`api/` for HTTP contracts, `services/` for pure/reusable business logic, `db/` for ORM/sessions, `graph/` for LangGraph orchestration, `watcher/` for filesystem observation, `workers/` for ARQ/GPU jobs).
- **Zero Circular Imports & Explicit Interfaces:** Define clear function signatures, Pydantic schemas, and dataclasses; never import routers into services or services into `db/models.py`.
- **Reuse Before Rebuilding:** Always reuse existing primitives (`SafeExecutor`, `hashing`, `cost_guard`, `gpu_manager`, `detect_sensitivity`, `api` client) instead of duplicating logic across modules.

## 2. Backwards-Compatible Upgrades
- **Additive Schema & API Evolution:** Prefer additive columns/fields with safe defaults over breaking existing REST payloads or database columns.
- **Explicit Database Migrations:** Every change to `backend/app/db/models.py` must be paired with an Alembic migration under `backend/alembic/versions/`. Never rely on runtime table auto-creation for production upgrades.
- **Centralized Configuration:** Add all new runtime settings to `backend/app/config.py` (`Settings`) with safe defaults and document placeholder keys in `.env.example` (never hardcode secrets or CWD-fragile relative paths).

## 3. Dependency Hygiene
- **Justify Every New Package:** Prefer Python stdlib or already-installed stack dependencies (`FastAPI`, `SQLAlchemy`, `Pydantic`, `Pillow`, `React`, `Tailwind`, `lucide-react`) before adding new dependencies.
- **Single Dependency Manifests:** Declare Python packages only in `backend/pyproject.toml` (`[project.dependencies]`, `[gpu]`, or `[dev]`) and frontend packages only in `frontend/package.json`. Keep `docs/TECH_STACK_REQUIREMENTS.md` synchronized.

## 4. Definition of Done (DoD)
An upgrade or new module is complete only when:
1. Types, schemas, and error handling are complete and strict.
2. Isolated unit/regression tests exist in `backend/tests/` (using `tmp_path` and mocks—no live user directories or paid LLM calls).
3. `ruff check app tests` and `pytest` pass (for backend changes) and `npm run build` (`tsc && vite build`) passes (for frontend changes).
4. `docs/PLANNED_UPGRADES.md` (updated after every upgrade with verified counts and next-up handoff state), `docs/ARCHITECTURE_AND_GUIDE.md`, `docs/TECH_STACK_REQUIREMENTS.md`, and `docs/IMPROVEMENT_TASKS.md` are updated to reflect the change.

## 5. Anti-Bloat Architectural Guardrails
Do not introduce heavy external infrastructure or duplicate subsystems that violate Solid Engine's single-machine lean core:
- **No Separate Vector DB:** Keep vector embeddings (`Vector(1024)`) inside PostgreSQL 16 (`pgvector`); never add Chroma, Qdrant, or Milvus.
- **No Heavy Desktop Shell:** Keep the browser `--app` launcher (`SolidEngine.bat`, `start.sh`); never wrap the UI in Electron or Tauri.
- **CLI Subprocess Boundary for Heavy I/O:** Use compiled Go/Rust CLIs (`rclone`, optional `restic`, optional `czkawka_cli`) behind thin subprocess adapters for cloud providers, content-defined chunked snapshots, and deep video/corrupt-file audits—never re-implement cloud SDKs or block-dedup pack formats in Python.
- **Localhost Single-User Scope:** Never add multi-user RBAC, SSO/OAuth identity servers, or public internet bindings.
- **Deterministic Math & Guarded Mutations:** Keep counts, totals, storage analytics, and folder routing deterministic via SQL + `SmartRule` + HITL approvals (`SafeExecutor` + `.solid_quarantine/`); never rely on LLMs for arithmetic or unguarded disk moves.
