# Zero-Complexity App Launcher Guide

No Tauri, no Rust toolchain, and no four-terminal juggling.

## Windows (Double-Click App Mode)

1. Unzip `solid-engine-v2-complete.zip` and add your `DEEPSEEK_API_KEY` + `ANTHROPIC_API_KEY` to `.env` (copied from `.env.example`).
2. **Double-click `SolidEngine.bat`** (you can right-click -> *Send to -> Desktop* for a desktop icon).
   - First run automatically creates `backend/.venv` and runs `npm install` if missing.
   - Starts PostgreSQL (`pgvector`) + Redis, applies pending database migrations (`alembic upgrade head`), and starts FastAPI, ARQ worker, `watchdog` daemon, and Vite.
   - **Docker is optional.** Without it, the database and Redis run directly on the computer and keep their data in `.solid_runtime/` (back up with the app, do not delete). With Docker installed and no local data yet, Docker is used. Force either with `.\start.ps1 -Local` or `-Docker`. Data is not copied between the two.
   - Without Docker, the first run downloads the `pgserver` package (PostgreSQL 16 + pgvector) from PyPI and a pinned, fingerprint-checked Redis build from the community `redis-windows` project. Both listen on this computer only.
   - Opens a **borderless standalone app window** (`--app=http://localhost:5173`) via Edge or Chrome.
3. To stop cleanly, press `Ctrl+C` in the launcher window or double-click **`StopSolidEngine.bat`**.

## Linux / macOS (Single Command)

```bash
chmod +x start.sh
./start.sh
```

Opens a borderless standalone app window automatically and stops all services cleanly on `Ctrl+C` (pass `--stop-docker` to also stop Docker containers on exit).

## Optional RTX 3070 Ti GPU Extras

After the first run creates `backend/.venv`, install CUDA PyTorch and the `[gpu]` extras once inside `backend/`:

```bash
# Windows
.\.venv\Scripts\pip install torch --index-url https://download.pytorch.org/whl/cu124
.\.venv\Scripts\pip install -e ".[gpu]"
```
