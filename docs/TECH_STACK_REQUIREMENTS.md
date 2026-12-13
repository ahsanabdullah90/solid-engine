# Solid Engine v2 — Tech Stack & System Requirements

This document specifies the hardware, system software, containerized infrastructure, Python backend packages, Node.js frontend packages, AI models, and cloud APIs required by **Solid Engine v2**.

---

## 1. Hardware & OS Requirements

| Tier | CPU / RAM | GPU / VRAM | Disk & OS |
| :--- | :--- | :--- | :--- |
| **Any PC (Standard / CPU-Only / AMD / Intel / Low RAM)** | 4+ core CPU, 8–16 GB RAM | None required (no CUDA or `torch` needed; automatically uses Windows OCR / Tesseract, `small` or `base` Whisper on CPU, ONNX E5 small or keyword search, and `qwen2.5:3b` or heuristics) | Windows 11, Linux, or macOS; ~2 GB+ free SSD space |
| **Optional NVIDIA GPU (Accelerated Local AI)** | 6+ core x86_64 CPU, 16 GB+ system RAM | NVIDIA GPU with **>= 8 GB VRAM** + CUDA 12.4 drivers (`[gpu]` extra) | Windows 11, Linux, or macOS; ~10 GB+ free SSD space for model weights, optional Docker volumes, and `.solid_cache/thumbnails` |

### Local GPU VRAM Budget (Optional 8 GB+ NVIDIA Card)
- **Resident (`~1.5 GB` FP16):** `BAAI/bge-m3` via `sentence-transformers` (1024-dim L2-normalized embeddings).
- **Exclusive On-Demand (`~2.5–3.5 GB`, guarded by `asyncio.Lock`):** `Docling` OCR **or** `faster-whisper:medium` (`int8_float16`), never loaded simultaneously, automatically evicted after `GPU_IDLE_UNLOAD_SECONDS=120`.

---

## 2. Core System Prerequisites

| Tool | Required Version | Purpose |
| :--- | :--- | :--- |
| **Python** | `>= 3.11` | Backend API, ARQ worker, LangGraph workflow, and `watchdog` daemon |
| **Node.js & npm** | Node `>= 18` (LTS recommended) + `npm` | Frontend React/Vite toolchain (`tsc`, `vite`) |
| **Docker & Docker Compose** *(Optional)* | Docker Engine / Desktop + Compose v2 | Runs `pgvector/pgvector:pg16` and `redis:7-alpine` (`docker-compose.yml`); not required on Windows |
| **CUDA Toolkit / Driver** *(Optional GPU)* | CUDA 12.x driver (PyTorch `cu124` wheel) | Enables GPU acceleration for `torch`, `sentence-transformers`, `docling`, `faster-whisper` |

---

## 3. Infrastructure Services (`docker-compose.yml`)

| Service | Docker Image | Port | Persistence / Config |
| :--- | :--- | :--- | :--- |
| **Database + Vector Store + LangGraph Checkpoints** | `pgvector/pgvector:pg16` | `5432` | Volume `postgres_data`; extension `vector` enabled; HNSW index on `assets.embedding` (`1024` dims, `vector_cosine_ops`) |
| **Task Queue Broker** | `redis:7-alpine` | `6379` | Volume `redis_data`; `redis-server --appendonly yes` |

**Without Docker** (`app/services/local_runtime.py`): PostgreSQL 16 + pgvector from the optional `local` extra (`pgserver>=0.1.4`, last released June 2024) and Redis 7.4.11 from the community `redis-windows` GitHub release (SHA-256 pinned; Windows only, Linux/macOS use a system `redis-server`). Same ports and `.env` URLs, localhost only, data in `.solid_runtime/`.

---

## 4. Backend Python Dependencies (`backend/pyproject.toml`)

Build backend: `setuptools>=68.0` (`requires-python = ">=3.11"`).

### Core Runtime Dependencies
| Category | Package & Constraint | Role in Solid Engine |
| :--- | :--- | :--- |
| **Web & Config** | `fastapi>=0.115.0` | REST API framework & OpenAPI docs (`/docs`) |
| | `uvicorn[standard]>=0.36.0` | ASGI server (custom `--loop` on Windows) |
| | `pydantic>=2.9.0` | Request/response schemas & validation |
| | `pydantic-settings>=2.6.0` | Typed `.env` configuration loader (`app/config.py`) |
| | `httpx>=0.27.0` | Async HTTP client for local Ollama VLM (`local_vlm_client.py`) & API tests |
| | `python-multipart>=0.0.20` | Multipart parsing for `POST /api/roots/{id}/drop` file uploads |
| **Database & Migrations** | `sqlalchemy[asyncio]>=2.0.35` | Async ORM & query builder |
| | `asyncpg>=0.30.0` | Async PostgreSQL driver for FastAPI & ARQ |
| | `psycopg[binary,pool]>=3.2.0` | PostgreSQL driver required by `AsyncPostgresSaver` |
| | `alembic>=1.13.3` | Async schema migration tool |
| | `pgvector>=0.3.5` | SQLAlchemy `Vector(1024)` column & cosine distance support |
| **Queue & File Watcher** | `redis>=5.2.0` | Async Redis client (health checks & queue transport) |
| | `arq>=0.26.1` | Async job worker, 03:00 UTC reconcile cron & 5-minute backup-schedule dispatcher |
| | `psutil>=5.9` | Workload guard: battery and processor use, below-normal worker priority (already installed with `pgserver`) |
| | `watchdog>=5.0.3` | Cross-platform real-time filesystem observer |
| **AI & Orchestration** | `langgraph>=0.2.50` | Stateful classification & HITL `interrupt()` graph |
| | `langgraph-checkpoint-postgres>=2.0.0` | Persistent PostgreSQL checkpointing (`AsyncPostgresSaver`) |
| | `anthropic>=0.40.0` | Async Claude API client (escalation, vision, diffing) |
| | `openai>=1.55.0` | Async OpenAI-compatible client for DeepSeek API |
| **Extraction, Hashing & Crypto** | `Pillow>=10.4.0` | Image loading & 256x256 PNG thumbnail generation |
| | `ImageHash>=4.3.1` | 64-bit perceptual hashing (`phash`) for `NEAR_IMAGE` dedup |
| | `pypdf>=5.0.0` | Fast CPU text extraction for digital PDFs |
| | `python-docx>=1.1.2` | CPU paragraph & table text extraction for `.docx` files |
| | `cryptography>=43.0.0` | Chunked `AES-256-GCM` encryption/decryption for Encrypted Personal Vault |

### Optional GPU Extras (`pip install -e ".[gpu]"`)
| Package & Constraint | Role |
| :--- | :--- |
| `torch>=2.4.0` | PyTorch runtime (install CUDA 12.4 wheel first on NVIDIA GPUs) |
| `sentence-transformers>=3.3.0` | Loads and runs `BAAI/bge-m3` embeddings |
| `onnxruntime`, `tokenizers`, `huggingface-hub` | `search` extra: runs Multilingual E5 small on the processor (about 25 MB; already present with transcription) |
| `docling>=2.10.0` | On-demand OCR and layout extraction for scanned PDFs and images |
| `faster-whisper>=1.1.0` | On-demand INT8/FP16 speech-to-text for audio/video (`gpu` or `transcription` extra; the System Check Install button adds it, about 80 MB) |

### Optional Dev Extras (`pip install -e ".[dev]"`)
| Package & Constraint | Role |
| :--- | :--- |
| `pytest>=8.3.0` | Unit test runner |
| `pytest-asyncio>=0.24.0` | Async test support |
| `ruff>=0.7.0` | Linter & formatter |

---

## 5. Frontend Dependencies (`frontend/package.json`)

### Production Dependencies
| Package | Version | Role |
| :--- | :--- | :--- |
| `react` | `^18.3.1` | UI component library |
| `react-dom` | `^18.3.1` | React DOM renderer |
| `lucide-react` | `^0.460.0` | Icon set across Control Center pages |
| `chart.js` | `^4.4.1` | 7-day ingestion bar chart on the Command Center (tree-shaken bar chart only) |

### Build & Dev Dependencies
| Package | Version | Role |
| :--- | :--- | :--- |
| `vite` | `^5.4.11` | Dev server (`:5173` with `/api` proxy to `:8000`) & bundler |
| `@vitejs/plugin-react` | `^4.3.3` | React Fast Refresh & JSX transform |
| `typescript` | `^5.6.3` | Strict TypeScript compiler (`tsc`) |
| `@types/react` | `^18.3.12` | React type definitions |
| `@types/react-dom` | `^18.3.1` | ReactDOM type definitions |
| `tailwindcss` | `^3.4.15` | Utility-first CSS framework |
| `postcss` | `^8.4.49` | CSS processing |
| `autoprefixer` | `^10.4.20` | CSS vendor prefixing |
| `vitest` | `^2.1.9` | Component smoke test runner (`npm test`) |
| `jsdom` | `^25.0.1` | Browser DOM for `vitest` |
| `@testing-library/react` / `@testing-library/dom` | `^16.1.0` / `^10.4.0` | Render & query helpers for smoke tests |

---

## 6. External Cloud APIs & Local Model Weights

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

---

## 7. Installation Commands

### Windows (PowerShell)
```powershell
# 1. Start PostgreSQL (pgvector) & Redis
cd solid-engine
docker compose up -d   # or skip this and install the "local" extra below (no Docker)

# 2. Backend virtual environment & dependencies (Python 3.11 or 3.12 recommended)
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,local]"
# Optional — only if you have an NVIDIA GPU with CUDA 12.4+:
# pip install torch --index-url https://download.pytorch.org/whl/cu124
# pip install -e ".[gpu,dev,local]"

# 3. Frontend dependencies
cd ..\frontend
npm.cmd install
```

### Linux / macOS (bash/zsh)
```bash
cd solid-engine
docker compose up -d

cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
# Optional — only if you have an NVIDIA GPU with CUDA 12.4+:
# pip install torch --index-url https://download.pytorch.org/whl/cu124
# pip install -e ".[gpu,dev]"

cd ../frontend
npm install
```

---

## 8. Current Workstation Environment Audit

Verified via local command checks at project setup:

| Component | Detected Status | Action Needed |
| :--- | :--- | :--- |
| **Python** | `Python 3.12.10` *(Ready)* | Meets `>=3.11` requirement |
| **Node.js** | `v22.23.5` *(Ready)* | Meets `>=18` requirement |
| **npm** | Not found on current shell `PATH` | Ensure Node.js `npm` bin folder is on `PATH` (or verify `npm.cmd`) before running `npm install` |
| **Docker** | Not installed | Not needed: the launcher runs PostgreSQL + Redis directly (`.solid_runtime/`) |
| **NVIDIA GPU (`nvidia-smi`)** | None (AMD Radeon integrated graphics) | Runs on CPU; the `gpu` extras and Ollama are optional and not installed, so semantic search and local AI classification are off |
