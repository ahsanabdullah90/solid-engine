# Zero-Complexity App Launcher Guide

No Tauri, no Rust toolchain, and no four-terminal juggling.

## Windows (Double-Click App Mode)

1. Install Git, Python 3.11+ (with **Add python.exe to PATH**) and Node.js 22 LTS, then clone the repo into any folder: `git clone https://github.com/ahsanabdullah90/solid-engine.git`. The first run copies `.env.example` to `.env`; add your `DEEPSEEK_API_KEY` + `ANTHROPIC_API_KEY` there (`.env` is git-ignored and stays on this computer).
2. Run `.\create-shortcut.ps1` once for a **Solid Engine** desktop shortcut with the app logo (run it again if the folder moves), or double-click `SolidEngine.bat`.
   - First run automatically creates `backend/.venv` and runs `npm install` if missing.
   - Starts PostgreSQL (`pgvector`) + Redis, applies pending database migrations (`alembic upgrade head`), and starts FastAPI, ARQ worker, `watchdog` daemon, and Vite.
   - **Docker is optional.** Without it, the database and Redis run directly on the computer and keep their data in `.solid_runtime/` (back up with the app, do not delete). With Docker installed and no local data yet, Docker is used. Force either with `.\start.ps1 -Local` or `-Docker`. Data is not copied between the two.
   - Without Docker, the first run downloads the `pgserver` package (PostgreSQL 16 + pgvector) from PyPI and a pinned, fingerprint-checked Redis build from the community `redis-windows` project. Both listen on this computer only.
   - Opens a **borderless standalone app window** (`--app=http://localhost:5173`) via Edge or Chrome once the server and UI answer.
   - Opening it again while the app runs only shows the window. A message appears if startup fails or ports 8000 / 5173 are taken.
3. To stop cleanly, click **Stop app** on the dashboard (Command Center). `Ctrl+C` in the launcher window or **`StopSolidEngine.bat`** also work, and are needed if the app window will not load.

## Linux / macOS (Single Command)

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
