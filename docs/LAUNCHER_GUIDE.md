# Zero-Complexity App Launcher Guide

No Tauri, no Rust toolchain, and no four-terminal juggling.

## Windows (Double-Click App Mode)

1. Install Git, Python 3.11+ (with **Add python.exe to PATH**) and Node.js 22 LTS, then clone the repo into any folder: `git clone https://github.com/ahsanabdullah90/solid-engine.git`. The first run copies `.env.example` to `.env`; add your `DEEPSEEK_API_KEY` + `ANTHROPIC_API_KEY` there (`.env` is git-ignored and stays on this computer).
2. Run `.\create-shortcut.ps1` once for a **Solid Engine** desktop shortcut with the app logo (run it again if the folder moves), or double-click `SolidEngine.bat`.
   - First run automatically creates `backend/.venv` (selecting Python 3.12/3.11 when available) and runs `npm.cmd install` if missing.
   - Starts PostgreSQL (`pgvector`) + Redis natively in `.solid_runtime/`, applies pending database migrations (`alembic upgrade head`), and starts FastAPI, ARQ worker, `watchdog` daemon, and Vite.
   - **Zero Docker required:** the first run installs the `pgserver` package (PostgreSQL 16 + pgvector) from PyPI and a pinned, fingerprint-checked Redis build from the community `redis-windows` project. Data stays locally in `.solid_runtime/` (back up with the app, do not delete), listening on localhost only.
   - Opens a **borderless standalone app window** (`--app=http://localhost:5173`) via Edge or Chrome once the server and UI answer.
   - Opening it again while the app runs only shows the window. A message appears if startup fails or ports 8000 / 5173 are taken.
3. To stop cleanly, click **Stop app** on the dashboard (Command Center). `Ctrl+C` in the launcher window or **`StopSolidEngine.bat`** also work, and are needed if the app window will not load.

## Linux / macOS (Single Command)

```bash
chmod +x start.sh
./start.sh
```

Opens a borderless standalone app window automatically and stops all services (including the native database and Redis) cleanly on `Ctrl+C`.

## Optional NVIDIA GPU Extras

If your PC has an NVIDIA GPU, the Command Center **Recommended Setup** card and **System Check** page detect it and offer an in-app **Install** button (`gpu` add-on) that asks before downloading. Or install manually inside `backend/`:

```bash
# Windows
.\.venv\Scripts\pip install torch --index-url https://download.pytorch.org/whl/cu124
.\.venv\Scripts\pip install -e ".[gpu]"
```
