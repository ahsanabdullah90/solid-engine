# Solid Engine v2 — Zero-Loss Local Data Guardian

Zero-loss local data guardian, deduplicator, hybrid semantic search engine, and Project/Personal knowledge linker built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Redis + ARQ**, **LangGraph**, **hardware-adaptive local AI (CPU or optional NVIDIA GPU)**, **DeepSeek**, **Claude**, and **React + Vite + Tailwind CSS**.

## Documentation Index

- **[Handover](HANDOVER.md)**: one-page snapshot of where the project stands, what is next, and the owner's decisions.
- **[Planned Upgrades & Agent Handoff](docs/PLANNED_UPGRADES.md)** — Canonical upgrade progress log, verified baseline snapshot, and next-up resume guide (updated after every upgrade).
- **[Agent & Engineering Rules](AGENTS.md)** & **[Workspace Rule Suite](.agents/rules/)** — Mandatory zero-loss safety invariants, repository hygiene, upgrade lifecycle, backend/AI/frontend standards, and verification checklist.
- **[Tester agent](.claude/agents/tester.md)**: Claude Code helper that runs every check and reports in plain language. In a session opened in `solid-engine/`, ask "run the tester".
- **[Architecture & Developer Guide](docs/ARCHITECTURE_AND_GUIDE.md)** — Safety invariants, end-to-end pipeline diagram, database schema, full REST API reference, environment config, and Web Control Center guide.
- **[Error Handling, Resilience & Crash Reporting](docs/ERROR_HANDLING_AND_RESILIENCE.md)** — Anti-loop retry caps, bounded states, circuit breakers, centralized crash notifications, and standardized bug-report format.
- **[Launcher Guide](docs/LAUNCHER_GUIDE.md)** — One-click Windows (`SolidEngine.bat`) & Linux/macOS (`./start.sh`) standalone app launchers.
- **[Master Wiring Checklist](docs/MASTER_WIRING_CHECKLIST.md)** — Integration status across all drop-in modules, optional CLIs, and wiring checks.
- **[Tech Stack & System Requirements](docs/TECH_STACK_REQUIREMENTS.md)** — Hardware/VRAM budget, prerequisites, exact Python & Node.js dependency versions, cloud APIs, installation commands, and workstation audit.
- **[Improvement Tasks & Roadmap](docs/IMPROVEMENT_TASKS.md)** — Prioritized (`P0`–`P3`) safety, reliability, performance, UX, and testing backlog.

### Segment Build Notes
1. **[Segment 1 — Foundation](docs/SEGMENT_1_FOUNDATION.md)**: Docker (`pgvector/pgvector:pg16` + `redis:7-alpine`), SQLAlchemy 2.0 + Alembic schema, FastAPI foundation.
2. **[Segment 2 — Watcher, Dedup & Safe Executor](docs/SEGMENT_2_WATCHER_DEDUP_EXECUTOR.md)**: `watchdog` real-time monitor, rename/missing-file reconciler, ARQ worker, 3-stage exact dedup, and hash-verified `SafeExecutor` with `.solid_quarantine/` rollback.
3. **[Segment 3 — Local Extraction & Search](docs/SEGMENT_3_GPU_EXTRACTION_SEARCH.md)**: Hardware-adaptive extraction & search worker (`LocalGpuManager`: `BAAI/bge-m3` or ONNX E5 small, `Docling` / Windows OCR / Tesseract, `faster-whisper`), `pgvector` hybrid search, and near-duplicate detection.
4. **[Segment 4 — LangGraph Routing & HITL](docs/SEGMENT_4_LANGGRAPH_ROUTING.md)**: LangGraph `StateGraph` + `AsyncPostgresSaver`, Privacy Gate, DeepSeek bulk classifier, Claude escalation & diff reviewer, daily spend cap, and HITL `interrupt()` approvals.
5. **[Segment 5 — Web Control Center UI](docs/SEGMENT_5_WEB_CONTROL_CENTER.md)**: React 18 + Vite + TypeScript + Tailwind local Control Center UI.

## Quick Start

- **One-Click Desktop App Mode:** Double-click the **Solid Engine** desktop shortcut (create it with `.\create-shortcut.ps1`) or `SolidEngine.bat` on Windows (stop with **Stop app** on the dashboard, or `StopSolidEngine.bat`), or run `./start.sh` on Linux/macOS (see [Launcher Guide](docs/LAUNCHER_GUIDE.md)).

### Manual Setup & Launch

1. **Start PostgreSQL (`pgvector`) & Redis**, either way:
   - **Without Docker** (Windows; one-click does this automatically when Docker is not installed): after step 2's install (add the `local` extra: `pip install -e ".[dev,local]"`), run `python scripts/local_services.py start` in `backend/` before `alembic upgrade head` (`stop` / `status` also work). Data stays in `.solid_runtime/`. Optional AI models you install from the System Check page go to `.solid_models/` (both stay out of Git).
   - **With Docker**:
     ```bash
     docker compose up -d
     ```
   Configure your API keys (`DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`) in `.env` (already initialized from `.env.example`). Placeholder keys count as not configured: nothing is sent to the cloud.

2. **Install & Migrate Backend (`backend/`)**:
   ```bash
   cd backend
   python -m venv .venv   # Python 3.11 or 3.12 recommended
   # Windows PowerShell: .venv\Scripts\Activate.ps1 | Linux/macOS: source .venv/bin/activate
   pip install -e ".[dev,local]"   # Any PC (Docker-free local PostgreSQL + Redis on Windows)
   # Optional — only if you have an NVIDIA GPU with CUDA 12.4+:
   # pip install torch --index-url https://download.pytorch.org/whl/cu124
   # pip install -e ".[gpu,dev,local]"
   alembic upgrade head
   ```
   Then set `AUTO_CREATE_TABLES_DEV=false` in `.env`. (A DB already created by the app on startup: run `alembic stamp head` once instead.)

3. **Run Backend Services (`backend/`, 3 terminals)**:
   - API Server: `uvicorn app.main:app --reload --port 8000 --loop app.event_loop:new_event_loop` (the `--loop` part is required on Windows)
   - ARQ Worker: `arq app.workers.arq_worker.WorkerSettings`
   - File Watcher: `python -m app.watcher.daemon`

4. **Run Frontend Control Center (`frontend/`)**:
   ```bash
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://localhost:5173` (API docs available at `http://localhost:8000/docs`).
