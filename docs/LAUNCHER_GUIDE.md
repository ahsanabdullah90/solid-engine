# Zero-Complexity App Launcher Guide

No Tauri, no Rust toolchain, and no four-terminal juggling.

## Windows (Double-Click App Mode)

1. Unzip `solid-engine-v2-complete.zip` and add your `DEEPSEEK_API_KEY` + `ANTHROPIC_API_KEY` to `.env` (copied from `.env.example`).
2. **Double-click `SolidEngine.bat`** (you can right-click -> *Send to -> Desktop* for a desktop icon).
   - First run automatically creates `backend/.venv` and runs `npm install` if missing.
   - Starts Docker (`pgvector` + Redis), applies pending database migrations (`alembic upgrade head`), and starts FastAPI, ARQ worker, `watchdog` daemon, and Vite.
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
