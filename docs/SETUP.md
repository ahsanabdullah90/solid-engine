# Setup and running

How to install and run Solid Engine on any computer, and what it needs. Windows PCs and laptops come first; no Docker or NVIDIA card is needed.
Python and frontend package versions live in `backend/pyproject.toml` and `frontend/package.json`; this page does not repeat them.

## Windows (double-click)

1. Install Git, Python 3.12 or 3.11 (with **Add python.exe to PATH**) and Node.js 24 LTS (22.12 or newer also runs the app), then clone the repo into any folder: `git clone https://github.com/ahsanabdullah90/solid-engine.git`. The first run copies `.env.example` to `.env`; you can add your `DEEPSEEK_API_KEY` + `ANTHROPIC_API_KEY` in `.env` or directly in the app on the **AI & GPU Pipeline** page (on Windows they are encrypted with your Windows login (DPAPI); on Linux and macOS they are kept in a file that only your user can read (mode `0600`), which is not encrypted; keys in `.env` are plain text. None of these is committed).
2. Run `.\create-shortcut.ps1` once for a **Solid Engine (folder copy)** desktop shortcut with the app logo (run it again if the folder moves), or double-click `SolidEngine.bat`, which always starts the folder copy. The installed app's shortcut is named **Solid Engine**: installing replaces a shortcut of that name made earlier for a folder copy.
   - First run automatically creates `backend/.venv` with Python 3.12 or 3.11. Python 3.13 and newer are not supported yet (the database files used before the current ones have no build for them); the launcher says so and stops. A `backend/.venv` that already works is kept.
   - **Libraries:** the first start, and the first start after an update that changes them, installs the Python and screen libraries (this needs internet). The screens are then built into `frontend/dist`, and built again only when an update changes them. Other starts install nothing and work offline. Add-ons you installed stay. If an update cannot finish, the app says so and does not start; start again once online.
   - Starts PostgreSQL (`pgvector`) + Redis natively in `.solid_runtime/`, updates the database when a new version needs it (see **A copy before each database update** below), and starts FastAPI (which also serves the screens), the ARQ worker and the `watchdog` daemon.
   - **Zero Docker required:** the first start downloads PostgreSQL 16 with pgvector (one pinned, fingerprint-checked build, about 30 MB) and a pinned, fingerprint-checked Redis build from the community `redis-windows` project. Data stays locally in `.solid_runtime/` (back up with the app, do not delete), listening on localhost only.
   - Opens a **borderless standalone app window** via Edge or Chrome once the server answers.
   - Opening it again while the app runs only shows the window. A message appears if startup fails.
   - Folder and user names with other letters (Zoë, Urdu) work where Windows keeps short folder names, which it does on drive C: by default. On a drive without them, put the folder where its full name has English letters only; the launcher says so.
3. To stop cleanly, click **Stop app** on the dashboard (Command Center). `Ctrl+C` in the launcher window, closing that window, or **`StopSolidEngine.bat`** also work, and are needed if the app window will not load. A part that crashes is started again; logs are in `.solid_logs/`.
4. If the drive the app writes to gets nearly full you are warned; when it is full, reading and sorting stop until you make room, then go on by themselves.

## Windows installer (not released yet)

Stop the app before uninstalling it: uninstalling ends it at once. The data in `%LOCALAPPDATA%\SolidEngineData` is kept.

The installer and the app's own `SolidEngine.exe` are not signed.

- Windows SmartScreen may warn about the downloaded `Setup.exe`.
- Smart App Control (Windows 11) blocks an unsigned app that its online service does not already trust, and [has no way to allow one app](https://support.microsoft.com/en-us/topic/what-is-smart-app-control-285ea03d-fa88-4d56-882e-6698afdb7003). On a PC where it is on, the installer is likely not to run unless it is signed.

## Ports and passwords

- **Ports:** the app normally uses 8000 (the app window and its API), 5432 (database) and 6379 (Redis); 5173 is used only by the development server. If another program holds one, the launcher takes the next free one and says so. The app and development ports are chosen at each start (`API_PORT` / `UI_PORT` in `.env` are the ones tried first) and written to `.solid_logs/ports.json`; a new database or Redis port is saved in `.env`. The app only accepts its own screen's address. Another copy of the app's Redis is never shared or stopped. An install whose `REDIS_URL` has no password still uses a password-free Redis it finds already running on its port.
- **Passwords:** a new install generates its own database and Redis passwords and saves them in `.env`; they are never shown. An install that already has a database keeps its password and needs no step.

## Linux / macOS (one command)

Needs Python 3.12 or 3.11, Node.js 24 (or 22.12 or newer) and `redis-server`.

```bash
chmod +x start.sh
./start.sh
```

Opens a borderless standalone app window automatically. A part that crashes is started again. **Stop app** on the dashboard or `Ctrl+C` stops all services (including the native database and Redis) cleanly; from another terminal, run `backend/.venv/bin/python backend/scripts/run_app.py stop`. Logs are in `.solid_logs/`.

## Database place, restore check and move

- **Where the database lives:** `DATA_DIR` in `.env` (empty = inside the app, in `.solid_runtime/`). The Dashboard shows a card when the database is inside the app folder or a cloud-synced folder; a synced one is also reported as an incident and on System Check. The launcher warns when the app folder itself is in OneDrive, Dropbox or Google Drive.
- **The database folder was moved or renamed:** the start shows a window naming the missing folder. **Try again** after connecting its drive, or **Show me where it is** and choose the folder that holds `pgdata`. Only the same database is taken (an older copy, or one the app cannot check, needs your yes), only the `DATA_DIR` line of `.env` changes, and no empty database is made. The Dashboard also shows a card when the database sits in Desktop, Documents, Downloads or the like.
- **Who can open the database (Windows):** the app's own data folders are left to your account, Windows itself and administrators; the Dashboard says when an existing one is open to other accounts. A backup place keeps the rights it has, so it can be restored on another computer: anyone who can open it can read the plain database copy in it. Scans skip any database folder (an old copy, for example) and say so.
- **Database in a cloud backup:** it is inside the restic repository only. Get it back with `restic -r <repository> restore latest --include "solid_engine_*.dump" --target <empty folder>` (restic asks for the recovery key). The Backups page shows `<repository>` under **Backup place**; without the app, look in the backup place for `<computer name>-<6 characters>/solid-engine-restic`, or `solid-engine-restic` at its top for one set up before each computer had its own folder, then check it with the command below. The restore test on the Backups page checks the copy on this computer and lists the snapshot, not the copy inside restic.
- **Check a backup can be restored** (never touches the live database; makes a throwaway copy and drops it):
  ```powershell
  cd backend
  .\.venv\Scripts\python.exe scripts\local_services.py restore-check <path to .dump file>
  ```
- **Move the database** to an empty folder outside the app, on another drive. Close Solid Engine first: the command refuses while it runs. It makes a safety dump, copies the database, Redis data and database copies with a hash check, updates `DATA_DIR`, and keeps each old folder renamed `<name>.moved-<date>` (never deleted). At the end it names everything left in the old folder. Run it only after the owner says yes:
  ```powershell
  cd backend
  .\.venv\Scripts\python.exe scripts\local_services.py move-data D:\SolidDatabase
  ```

## A copy before each database update

When a new version changes the database, the launcher first makes a copy of it and checks that the copy can be read (`backend/scripts/migrate.py`). A new, empty database and a start with nothing to update make no copy. A large database can take several minutes; the copy is given up to an hour.

- The copies are in `before-update` inside the data folder (`.solid_runtime/`, or `DATA_DIR`). They are not in Git, your watched folders or the daily backups. The newest three are kept; System Check shows the folder and its size.
- **If the copy fails** (most often no free space), the app does not start and the database is unchanged. Fix what the launcher window says and start again.
- To update without a copy (not advised), type this in `backend/`, then start again: `.venv\Scripts\python.exe scripts\migrate.py --without-copy` (Linux/macOS: `.venv/bin/python scripts/migrate.py --without-copy`).

### Going back after an update (git install)

If the new version does not work for you, close the app and type this in `backend/`: `.venv\Scripts\python.exe scripts\go_back.py` (Linux/macOS: `.venv/bin/python scripts/go_back.py`).

- It restores the newest copy from before an update, says what would be gone, and changes nothing until you type `go back`.
- The older database is never looser than the one you have: private and switched-off stay so, private folders and categories added since are carried into it (the folders switched off), waiting approvals and cloud sends are withdrawn, and everything comes back paused with manual approvals.
- The backup place and the backup schedules stay as they are now.
- No file is moved back. The list of files moved since, with old and new places, is written into the data folder.
- The newer database is kept under its own name. The command then prints the `git checkout` line for the matching version.
- To go forward again: `git switch main`, `git pull`, start the app. The update then starts from the older database: what was added only in the newer one stays in the kept database.

## Moving to another computer

On a new installation with no watched folder and no file, the Dashboard offers **Use a backup from another computer**. Pick the folder the old computer backed up to; for an encrypted backup type its recovery key; pick a copy and confirm. The app restarts itself and loads it, which can take several minutes. This works only when the app was started with `SolidEngine.bat`, `start.sh` or the installed app.

What comes over is the list of files, projects, categories and rules. Your files themselves do not: copy them yourself. All folders arrive paused and private, rules and backup schedules off, and no backup place is set. Type your API keys and cloud logins again. Then copy each watched folder to this computer and, on the Dashboard under **Find your folders on this computer**, pick it and press **Compare**. It shows how many files match, changed, are not there or are new, and changes nothing. After **Yes, this is the folder** (offered when at least half match) the folder is watched again, still private.

## Database files

The PostgreSQL and pgvector programs are downloaded once into `.solid_runtime/postgres/` (the pin is in `app/services/local_runtime.py`). Your data is not in that folder.

- **A database made before** is opened unchanged. Before the new files open it for the first time, the app stops the database, copies its folder to `pgdata.before-4a` beside it and checks every file of the copy. If there is no room for the copy or the download fails, the earlier files stay in use and the launcher says why.
- **The copy holds your data.** It is not in Git, in your watched folders or in backups. The app never deletes it; System Check shows where it is and how big it is, so you can delete it once you are happy.
- **If the database does not start**, or you want the earlier files back, add the line `DB_FILES=pgserver` to `.env` and start again. This uses your database folder as it is now. Do not put the copy in its place: the copy lacks everything added since it was made. This works only for a database that existed before, with Python 3.12 or 3.11. Remove the line to go forward again.

## Setup on each computer

Some steps are done once per computer and stay on it (`.env`, API keys, backup folder, optional tools), so `STATUS.md` cannot see them.
Track them with the setup checklist, from the repo folder (PowerShell; on Linux/macOS use `python3`):

```powershell
python -m tools.machine_setup            # what is done on this computer (nothing leaves it)
python -m tools.machine_setup report     # share the result with the other computers and agents
python -m tools.machine_setup list       # every computer's last shared result
python -m tools.machine_setup mark backup-folder   # confirm a step the tool cannot check right now
```

- Each computer reports under its Windows computer name. To use another label, set `MACHINE_NAME` in `.env`. The app shows the same name under its own, in the window's title and on System Check, so you know which computer you are on.
- `report` writes one small file per computer, `machines/<name>.json`, to the `machine-setup` branch (never `main`). It holds only done / missing / unknown for each step: never a key, a path or any other value. The repo is public, so pick a `MACHINE_NAME` you are happy to show.
- The backup folder lives in the app's database, so the tool asks the running app. With the app stopped it shows "unknown" unless you confirmed it with `mark`.
- Run `report` again after finishing a step. The Notion page mirrors these reports per computer.

## What is checked by its fingerprint

- The screen's packages (`package-lock.json`), the installed app's libraries
  (`requirements-bundle.txt`) and the database download each carry a fingerprint.
- One exception: setting up from the source code installs Python libraries at the exact versions in
  `backend/constraints.txt`, without fingerprints. `backend/uv.lock` holds them.

## Optional NVIDIA GPU Extras

If your PC has an NVIDIA GPU, the Command Center **Recommended Setup** card and **System Check** page detect it and offer an in-app **Install** button (`gpu` add-on) that asks before downloading. Or install manually inside `backend/`:

```bash
# Windows
.\.venv\Scripts\pip install torch --index-url https://download.pytorch.org/whl/cu124
.\.venv\Scripts\pip install -e ".[gpu]"
```

## Manual setup (four processes, for development)

1. **Start Native PostgreSQL (`pgvector`) & Redis**:
   - After step 2's install (`pip install -e ".[dev,local]"`), run `python scripts/local_services.py start` in `backend/` before `alembic upgrade head` (`stop` / `status` also work). Data stays locally in `.solid_runtime/` (no Docker required). Optional AI models you install from the System Check / Setup Guide go to `.solid_models/` (both stay out of Git).
   - Configure your API keys (`DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`) on the in-app **AI & GPU Pipeline** page (saved encrypted locally) or in `.env` (already initialized from `.env.example`). Placeholder keys count as not configured: nothing is sent to the cloud.

2. **Install & Migrate Backend (`backend/`)**:
   ```bash
   cd backend
   python -m venv .venv   # Python 3.12 or 3.11 (3.13 and newer are not supported yet)
   # Windows PowerShell: .venv\Scripts\Activate.ps1 | Linux/macOS: source .venv/bin/activate
   pip install -e ".[dev,local]"   # Any PC (native PostgreSQL + Redis in .solid_runtime/)
   # Optional — or click Install on the in-app Setup Guide / System Check if an NVIDIA GPU is detected:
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
   npm run dev   # set API_PORT / UI_PORT first if you use other ports than 8000 / 5173
   ```
   Open `http://localhost:5173`. This is for development: the launchers instead run `npm run build`, and the API serves the result at `http://localhost:8000`. The API is described in `backend/openapi.json`.

## Hardware & OS Requirements

| Tier | CPU / RAM | GPU / VRAM | Disk & OS |
| :--- | :--- | :--- | :--- |
| **Any PC (Standard / CPU-Only / AMD / Intel / Low RAM)** | 4+ core CPU, 8–16 GB RAM | None required (no CUDA or `torch` needed; automatically uses Windows OCR / Tesseract, `small` or `base` Whisper on CPU, ONNX E5 small or keyword search, and `qwen2.5:3b` or heuristics) | Windows 10/11, Linux, or macOS; ~2 GB+ free SSD space |
| **Optional NVIDIA GPU (Accelerated Local AI)** | 6+ core x86_64 CPU, 16 GB+ system RAM | NVIDIA GPU with **>= 8 GB VRAM** + CUDA 12.4 drivers (`[gpu]` extra) | Windows 10/11, Linux, or macOS; ~10 GB+ free SSD space for model weights and `.solid_cache/thumbnails` |

### Local GPU VRAM Budget (Optional 8 GB+ NVIDIA Card)
- **Resident (`~1.5 GB` FP16):** `BAAI/bge-m3` via `sentence-transformers` (1024-dim L2-normalized embeddings).
- **Exclusive On-Demand (`~2.5–3.5 GB`, guarded by `asyncio.Lock`):** `Docling` OCR **or** `faster-whisper:medium` (`int8_float16`), never loaded simultaneously, automatically evicted after `GPU_IDLE_UNLOAD_SECONDS=120`.

## Core System Prerequisites

| Tool | Required Version | Purpose |
| :--- | :--- | :--- |
| **Python** | `3.11` or `3.12` | Backend API, ARQ worker, LangGraph workflow, and `watchdog` daemon |
| **Node.js & npm** | Node 24 LTS + `npm`. Running the app needs 22.12 or newer (Vite's minimum; the launchers warn below it); the screen tests need 22.22.2 or 24.15 or newer (`engines` in `frontend/package.json`) | Frontend React/Vite toolchain (`tsc`, `vite`) |
| **Browser** | Edge or Chrome 111+, Firefox 128+ or Safari 16.4+ (Tailwind CSS 4 needs these) | Shows the Control Center |
| **CUDA Toolkit / Driver** *(Optional GPU)* | CUDA 12.x driver (PyTorch `cu124` wheel) | Enables GPU acceleration via the in-app `gpu` add-on (`torch`, `sentence-transformers`, `docling`, `faster-whisper`) |

## Native Infrastructure Services (`app/services/local_runtime.py`)

| Service | Native Runtime | Port | Persistence / Config |
| :--- | :--- | :--- | :--- |
| **Database + Vector Store + LangGraph Checkpoints** | `PostgreSQL 16` + `pgvector` (downloaded and SHA-256 pinned; `pgserver` from the `local` extra only with `DB_FILES=pgserver`) | `5432` (or the next free) | `.solid_runtime/pgdata/`; extension `vector` enabled; HNSW index on `assets.embedding` (`1024` dims, `vector_cosine_ops`) |
| **Task Queue Broker** | Redis `7.4.11` (`redis-windows`, SHA-256 pinned on Windows; system `redis-server` on Linux/macOS) | `6379` (or the next free) | `.solid_runtime/redis-data/`; `--appendonly yes` |

Everything listens on localhost only (`DATABASE_URL` / `REDIS_URL` in `.env`, so pointing to an external PostgreSQL server also works).

## External Cloud APIs & Local Model Weights

The search, scan-reading and speech models are downloaded at one fixed version each (`backend/app/services/model_pins.py`), so a change on the download site changes nothing until the app is updated. A copy an earlier version downloaded keeps working. Ollama models are fetched by name and tag.

| Provider / Model | Default Identifier | Purpose | Notes |
| :--- | :--- | :--- | :--- |
| **DeepSeek** *(Cloud Tier 2)* | `deepseek-flash` | Bulk JSON classification of non-sensitive text assets | Requires `DEEPSEEK_API_KEY`; cost tracked at `$0.30 / $1.20` (peak rate) per 1M input/output tokens |
| **Anthropic Claude** *(Cloud Tier 3)* | `claude-haiku-5-5` | Second opinion on medium-confidence (`0.55–0.85`) files, image vision classification, first pass when only a Claude key is set, & near-duplicate diff summaries | Requires `ANTHROPIC_API_KEY`; cost tracked at `$0.10 / $0.50` per 1M input/output tokens; no `temperature` parameter, `effort: low` |
| **BAAI/bge-m3** *(Local)* | `BAAI/bge-m3` | 1024-dim multilingual semantic embeddings (NVIDIA) | Downloaded only with the GPU add-on's Install button (about 2300 MB) into `.solid_models/` |
| **Multilingual E5 small** *(Local)* | `Xenova/multilingual-e5-small` (int8 ONNX) | 384-dim multilingual search vectors on the processor (zero-padded to 1024) | Downloaded only with the System Check Install button (about 135 MB) into `.solid_models/` |
| **Docling** *(Local)* | `DocumentConverter` | Scanned PDF & image OCR (best: tables and layout) | Docling `2.159.2`; its layout and table models download only with the GPU add-on's Install button (about 530 MB) |
| **Windows built-in OCR** *(Local)* | `Windows.Media.Ocr` | Scan & photo OCR when Docling is absent | Part of Windows 10/11; needs a Windows language with text recognition |
| **Tesseract** *(Local, optional)* | `tesseract` program | Scan & photo OCR on Linux/macOS (or Windows without OCR languages) | `apt install tesseract-ocr` / `brew install tesseract` |
| **Faster-Whisper** *(Local)* | `medium` (NVIDIA), `small` (8 GB+ memory) or `base` (processor) | Audio/video transcription | Downloaded only with the System Check Install button (148 / 486 / 1531 MB) into `.solid_models/` in the app folder |
| **Ollama `qwen2.5vl:7b`** *(Optional Local VLM)* | `qwen2.5vl:7b` | Offline classification & vision for sensitive files, on an NVIDIA card with about 8 GB only | Optional: `ollama pull qwen2.5vl:7b`; falls back to the quick guess if Ollama is stopped |
| **Ollama `qwen2.5:3b`** *(Optional local text model)* | `qwen2.5:3b` (~1.9 GB) | Offline text classification on every other computer (suggest-only) | Installed by the Install button (Ollama about 1 GB via winget on Windows, then the model); `LOCAL_TEXT_MODEL` |

Local AI runs on this computer only: `OLLAMA_BASE_URL` must be `localhost`, `127.0.0.1` or `::1`, and a model name that Ollama runs in its cloud (`…:cloud`, `…-cloud`) is refused. Otherwise local AI is off and System Check says why.

> **Offline / Zero-Cloud Mode:** Omit `DEEPSEEK_API_KEY` and `ANTHROPIC_API_KEY` (or mark roots `local_only=true`) to keep 100% of processing local via `local_classify_node`.

### Optional External CLIs & Add-ons

The app's **System Check** page (`GET /api/system/check`) shows which of these this computer has and what each would unlock.
- **`restic`** *(optional, Install button on Backups / System Check; winget `restic.restic`, about 30 MB; Windows only, other systems install it themselves)* — versioned, encrypted backups; the app creates the repository `<backup place>/<this computer's folder>/solid-engine-restic` (after the backup folder changes, set it up again on Backups: it keeps the same recovery key) and keeps its password protected with the Windows login (DPAPI via `ctypes`, no new dependency). Without it backups to a local or external drive use robocopy (Windows) / rsync and keep only the latest version. A cloud place (an rclone remote or a folder a cloud drive uploads) receives nothing without restic.
- **`rclone`** *(optional, Install button; winget `Rclone.Rclone`, about 60 MB; `rclone config` is still needed to connect a cloud account)* — Needed, with restic, for cloud remote backups (`module-automated-backup-runner`) and multi-provider checksum reconciliation (`module-cloud-reconciliation-connector`).
- **`age` CLI** — Optional alongside built-in `AES-256-GCM` for `AGE_CLI` vault encryption (`module-encrypted-personal-vault`).
- **`google-api-python-client` + `google-auth-oauthlib`** — Optional if using direct Google Drive API v3 instead of `rclone`.
