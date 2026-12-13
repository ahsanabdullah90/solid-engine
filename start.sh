#!/usr/bin/env bash
set -euo pipefail

# Zero-complexity launcher for Solid Engine v2 on Linux / macOS.
# Auto-bootstraps venv/npm if needed, starts all services, and opens a borderless app window.
# Usage: ./start.sh [--no-app] [--stop-docker]

OPEN_APP=true
STOP_DOCKER=false
for arg in "$@"; do
  [[ "$arg" == "--no-app" ]] && OPEN_APP=false
  [[ "$arg" == "--stop-docker" ]] && STOP_DOCKER=true
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
LOG_DIR="$ROOT_DIR/.solid_logs"
mkdir -p "$LOG_DIR"

if [[ ! -f "$ROOT_DIR/.env" ]]; then
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
  echo "[WARN] Created .env from .env.example. Add DEEPSEEK_API_KEY and ANTHROPIC_API_KEY when ready."
fi

VENV_BIN="$BACKEND_DIR/.venv/bin"
if [[ ! -x "$VENV_BIN/python" ]]; then
  PY_BIN=""
  for candidate in python3.12 python3.11 python3.13 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      PY_BIN="$candidate"
      break
    fi
  done
  if [[ -z "$PY_BIN" ]]; then
    echo "[ERROR] Python 3.11+ was not found. Install Python 3.11 or 3.12 and try again." >&2
    exit 1
  fi
  echo "[Setup] Creating Python virtual environment using $PY_BIN..."
  (cd "$BACKEND_DIR" && "$PY_BIN" -m venv .venv && .venv/bin/python -m pip install --upgrade pip && .venv/bin/python -m pip install -e ".[dev]")
fi

if [[ ! -d "$FRONTEND_DIR/node_modules" ]]; then
  echo "[Setup] Installing frontend packages..."
  (cd "$FRONTEND_DIR" && npm install)
fi

echo "[1/5] Starting PostgreSQL (pgvector) and Redis..."
(cd "$ROOT_DIR" && docker compose up -d)
DB_STATUS="starting"
for _ in $(seq 1 30); do
  DB_STATUS="$(docker inspect --format '{{.State.Health.Status}}' solid_engine_db 2>/dev/null || echo 'starting')"
  REDIS_STATUS="$(docker inspect --format '{{.State.Health.Status}}' solid_engine_redis 2>/dev/null || echo 'starting')"
  if [[ "$DB_STATUS" == "healthy" && "$REDIS_STATUS" == "healthy" ]]; then break; fi
  sleep 2
done
if [[ "$DB_STATUS" != "healthy" ]]; then
  echo "[ERROR] PostgreSQL container (solid_engine_db) did not become healthy. Check 'docker compose logs db'." >&2
  exit 1
fi

echo "[2/5] Applying database migrations (alembic upgrade head)..."
(cd "$BACKEND_DIR" && "$VENV_BIN/alembic" upgrade head)

PIDS=()
cleanup() {
  echo ""
  echo "Stopping Solid Engine v2 services..."
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  if [[ "$STOP_DOCKER" == "true" ]]; then
    (cd "$ROOT_DIR" && docker compose down)
  fi
  echo "Stopped cleanly."
}
trap cleanup INT TERM EXIT

echo "[3/5] Starting FastAPI server..."
(cd "$BACKEND_DIR" && "$VENV_BIN/uvicorn" app.main:app --port 8000 >"$LOG_DIR/fastapi.log" 2>&1) &
PIDS+=($!)

echo "[4/5] Starting ARQ Worker & Watchdog Monitor..."
(cd "$BACKEND_DIR" && "$VENV_BIN/arq" app.workers.arq_worker.WorkerSettings >"$LOG_DIR/arq.log" 2>&1) &
PIDS+=($!)

(cd "$BACKEND_DIR" && "$VENV_BIN/python" -m app.watcher.daemon >"$LOG_DIR/watcher.log" 2>&1) &
PIDS+=($!)

echo "[5/5] Starting Control Center UI..."
(cd "$FRONTEND_DIR" && npm run dev >"$LOG_DIR/frontend.log" 2>&1) &
PIDS+=($!)

sleep 3
APP_URL="http://localhost:5173"
if [[ "$OPEN_APP" == "true" ]]; then
  if command -v google-chrome >/dev/null 2>&1; then
    google-chrome --app="$APP_URL" >/dev/null 2>&1 &
  elif command -v chromium >/dev/null 2>&1; then
    chromium --app="$APP_URL" >/dev/null 2>&1 &
  elif command -v microsoft-edge >/dev/null 2>&1; then
    microsoft-edge --app="$APP_URL" >/dev/null 2>&1 &
  elif [[ -d "/Applications/Google Chrome.app" ]]; then
    open -na "Google Chrome" --args --app="$APP_URL"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$APP_URL" >/dev/null 2>&1 &
  fi
fi

echo ""
echo "Solid Engine v2 is running at $APP_URL (Swagger: http://localhost:8000/docs)"
echo "Press Ctrl+C to stop all services cleanly."
wait
