# Setup and running

How to install and run Solid Engine on any computer, and what it needs. Windows PCs and laptops come first.
Python and frontend package versions live in `backend/pyproject.toml` and `frontend/package.json`; this page does not repeat them.

## Windows (double-click)

1. Install Git, Python 3.11+ (with **Add python.exe to PATH**) and Node.js 22 LTS, then clone the repo into any folder: `git clone https://github.com/ahsanabdullah90/solid-engine.git`. The first run copies `.env.example` to `.env`; add your `DEEPSEEK_API_KEY` + `ANTHROPIC_API_KEY` there (`.env` is git-ignored and stays on this computer).
2. Run `.\create-shortcut.ps1` once for a **Solid Engine** desktop shortcut with the app logo (run it again if the folder moves), or double-click `SolidEngine.bat`.
   - First run automatically creates `backend/.venv` and runs `npm install` if missing.
   - Starts PostgreSQL (`pgvector`) + Redis, applies pending database migrations (`alembic upgrade head`), and starts FastAPI, ARQ worker, `watchdog` daemon, and Vite.
   - **Docker is optional.** Without it, the database and Redis run directly on the computer and keep their data in `.solid_runtime/` (back up with the app, do not delete). With Docker installed and no local data yet, Docker is used. Force either with `.\start.ps1 -Local` or `-Docker`. Data is not copied between the two.
   - Without Docker, the first run downloads the `pgserver` package (PostgreSQL 16 + pgvector) from PyPI and a pinned, fingerprint-checked Redis build from the community `redis-windows` project. Both listen on this computer only.
   - Opens a **borderless standalone app window** (`--app=http://localhost:5173`) via Edge or Chrome once the server and UI answer.
   - Opening it again while the app runs only shows the window. A message appears if startup fails or ports 8000 / 5173 are taken.
3. To stop cleanly, click **Stop app** on the dashboard (Command Center). `Ctrl+C` in the launcher window or **`StopSolidEngine.bat`** also work, and are needed if the app window will not load.

## Linux / macOS (one command)

```bash
chmod +x start.sh
./start.sh
```

Opens a borderless standalone app window automatically and stops all services cleanly on `Ctrl+C` (pass `--stop-docker` to also stop Docker containers on exit).

## Optional NVIDIA GPU Extras

After the first run creates `backend/.venv`, install CUDA PyTorch and the `[gpu]` extras once inside `backend/`:

```bash
# Windows
.\.venv\Scripts\pip install torch --index-url https://download.pytorch.org/whl/cu124
.\.venv\Scripts\pip install -e ".[gpu]"
```

## Manual setup (four processes, for development)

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
   python -m venv .venv
   # Windows PowerShell: .venv\Scripts\Activate.ps1 | Linux/macOS: source .venv/bin/activate
   pip install -e ".[dev]"
   # Optional, NVIDIA graphics only: pip install torch --index-url https://download.pytorch.org/whl/cu124; pip install -e ".[gpu]"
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

## Hardware & OS Requirements

| Tier | CPU / RAM | GPU / VRAM | Disk & OS |
| :--- | :--- | :--- | :--- |
| **Recommended (Full Local GPU)** | 6+ core x86_64 CPU, 16 GB+ system RAM | NVIDIA GPU with **>= 8 GB VRAM** (tuned for 8 GB cards) + CUDA 12.4 drivers | Windows 11, Linux, or macOS; ~10 GB+ free SSD space for model weights, Docker volumes, and `.solid_cache/thumbnails` |
| **CPU-Only / Minimal** | 4+ core CPU, 8–16 GB RAM | None required (`ENABLE_LOCAL_GPU=false` or `torch` omitted; skips Docling OCR & Whisper GPU acceleration) | Windows 11, Linux, or macOS |

### Local GPU memory budget (NVIDIA, 8 GB)
- **Resident (`~1.5 GB` FP16):** `BAAI/bge-m3` via `sentence-transformers` (1024-dim L2-normalized embeddings).
- **Exclusive On-Demand (`~2.5–3.5 GB`, guarded by `asyncio.Lock`):** `Docling` OCR **or** `faster-whisper:medium` (`int8_float16`), never loaded simultaneously, automatically evicted after `GPU_IDLE_UNLOAD_SECONDS=120`.

## Core System Prerequisites

| Tool | Required Version | Purpose |
| :--- | :--- | :--- |
| **Python** | `>= 3.11` | Backend API, ARQ worker, LangGraph workflow, and `watchdog` daemon |
| **Node.js & npm** | Node 22 LTS (`>= 18` works) + `npm` | Frontend React/Vite toolchain (`tsc`, `vite`) |
| **Docker & Docker Compose** *(Optional)* | Docker Engine / Desktop + Compose v2 | Runs `pgvector/pgvector:pg16` and `redis:7-alpine` (`docker-compose.yml`); not required on Windows |
| **CUDA Toolkit / Driver** *(Optional GPU)* | CUDA 12.x driver (PyTorch `cu124` wheel) | Enables GPU acceleration for `torch`, `sentence-transformers`, `docling`, `faster-whisper` |

## Infrastructure Services (`docker-compose.yml`)

| Service | Docker Image | Port | Persistence / Config |
| :--- | :--- | :--- | :--- |
| **Database + Vector Store + LangGraph Checkpoints** | `pgvector/pgvector:pg16` | `5432` | Volume `postgres_data`; extension `vector` enabled; HNSW index on `assets.embedding` (`1024` dims, `vector_cosine_ops`) |
| **Task Queue Broker** | `redis:7-alpine` | `6379` | Volume `redis_data`; `redis-server --appendonly yes` |

**Without Docker** (`app/services/local_runtime.py`): PostgreSQL 16 + pgvector from the optional `local` extra (`pgserver>=0.1.4`, last released June 2024) and Redis 7.4.11 from the community `redis-windows` GitHub release (SHA-256 pinned; Windows only, Linux/macOS use a system `redis-server`). Same ports and `.env` URLs, localhost only, data in `.solid_runtime/`.

## External Cloud APIs & Local Model Weights

| Provider / Model | Default Identifier | Purpose | Notes |
| :--- | :--- | :--- | :--- |
| **DeepSeek** *(Cloud Tier 2)* | `deepseek-chat` | Bulk JSON classification of non-sensitive text assets | Requires `DEEPSEEK_API_KEY`; cost tracked at `$0.28 / $0.42` per 1M input/output tokens |
| **Anthropic Claude** *(Cloud Tier 3)* | `claude-haiku-5-5` | Second opinion on medium-confidence (`0.55–0.85`) files, image vision classification, first pass when only a Claude key is set, & near-duplicate diff summaries | Requires `ANTHROPIC_API_KEY`; cost tracked at `$0.10 / $0.50` per 1M input/output tokens; no `temperature` parameter, `effort: low` |
| **BAAI/bge-m3** *(Local)* | `BAAI/bge-m3` | 1024-dim multilingual semantic embeddings (NVIDIA) | Downloaded automatically on first run via `sentence-transformers` |
| **Multilingual E5 small** *(Local)* | `Xenova/multilingual-e5-small` (int8 ONNX) | 384-dim multilingual search vectors on the processor (zero-padded to 1024) | Downloaded only with the System Check Install button (about 135 MB) into `.solid_models/` |
| **Docling** *(Local)* | `DocumentConverter` | Scanned PDF & image OCR (best: tables and layout) | Downloaded on first OCR run |
| **Windows built-in OCR** *(Local)* | `Windows.Media.Ocr` | Scan & photo OCR when Docling is absent | Part of Windows 10/11; needs a Windows language with text recognition |
| **Tesseract** *(Local, optional)* | `tesseract` program | Scan & photo OCR on Linux/macOS (or Windows without OCR languages) | `apt install tesseract-ocr` / `brew install tesseract` |
| **Faster-Whisper** *(Local)* | `medium` (NVIDIA), `small` (8 GB+ memory) or `base` (processor) | Audio/video transcription | Downloaded only with the System Check Install button (148 / 486 / 1531 MB) into `.solid_models/` in the app folder |
| **Ollama `qwen2.5vl:7b`** *(Optional Local VLM)* | `qwen2.5vl:7b` | Offline classification & vision for sensitive files, on an NVIDIA card with about 8 GB only | Optional: `ollama pull qwen2.5vl:7b`; falls back to the quick guess if Ollama is stopped |
| **Ollama `qwen2.5:3b`** *(Optional local text model)* | `qwen2.5:3b` (~1.9 GB) | Offline text classification on every other computer (suggest-only) | Installed by the Install button (Ollama about 1 GB via winget on Windows, then the model); `LOCAL_TEXT_MODEL` |

> **Offline / Zero-Cloud Mode:** Omit `DEEPSEEK_API_KEY` and `ANTHROPIC_API_KEY` (or mark roots `local_only=true`) to keep 100% of processing local via `local_classify_node`.

### Optional External CLIs & Add-ons

The app's **System Check** page (`GET /api/system/check`) shows which of these this computer has and what each would unlock.
- **`restic`** *(optional, Install button on Backups / System Check; winget `restic.restic`, about 30 MB; Windows only, other systems install it themselves)* — versioned, encrypted backups; the app creates the repository `<backup place>/solid-engine-restic` and keeps its password protected with the Windows login (DPAPI via `ctypes`, no new dependency). Without it backups use robocopy (Windows) / rsync and keep only the latest version.
- **`rclone`** *(optional, Install button; winget `Rclone.Rclone`, about 60 MB; `rclone config` is still needed to connect a cloud account)* — Recommended for cloud remote backups (`module-automated-backup-runner`) and multi-provider checksum reconciliation (`module-cloud-reconciliation-connector`).
- **`age` CLI** — Optional alongside built-in `AES-256-GCM` for `AGE_CLI` vault encryption (`module-encrypted-personal-vault`).
- **`google-api-python-client` + `google-auth-oauthlib`** — Optional if using direct Google Drive API v3 instead of `rclone`.
