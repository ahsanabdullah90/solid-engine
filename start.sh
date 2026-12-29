#!/usr/bin/env bash
set -euo pipefail

# The library that runs small models reports its use unless told not to (as backend/app/config.py).
export ORT_DISABLE_TELEMETRY=1

# Zero-complexity launcher for Solid Engine v2 on Linux / macOS.
# Auto-bootstraps venv/npm if needed, starts all services, and opens a borderless app window.
# Usage: ./start.sh [--no-app]

OPEN_APP=true
for arg in "$@"; do
  [[ "$arg" == "--no-app" ]] && OPEN_APP=false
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
FRESH_VENV=false
if [[ ! -x "$VENV_BIN/python" ]]; then
  FRESH_VENV=true
  PY_BIN=""
  # The local database package has wheels for Python 3.11 and 3.12 only (until it is replaced).
  for candidate in python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info < (3, 13) else 1)' >/dev/null 2>&1; then
      PY_BIN="$candidate"
      break
    fi
  done
  if [[ -z "$PY_BIN" ]]; then
    echo "[ERROR] Python 3.11 or 3.12 was not found (3.13 and newer do not work yet). Install Python 3.12 and try again." >&2
    exit 1
  fi
  echo "[Setup] Creating Python virtual environment using $PY_BIN..."
  (cd "$BACKEND_DIR" && "$PY_BIN" -m venv .venv && .venv/bin/python -m pip install --upgrade pip)
fi

if command -v node >/dev/null 2>&1; then
  node_ver=$(node -v | sed 's/^v//')
  if [ "$(printf '%s\n22.12.0\n' "$node_ver" | sort -V | head -n1)" != "22.12.0" ]; then
    echo "WARNING: Node.js $node_ver found. Node.js 22.12 or newer (22 LTS) is needed to run the screens." >&2
  fi
fi

# Install the libraries on the first start and after an update; nothing happens otherwise.
if [[ "$FRESH_VENV" == "false" ]]; then
  (cd "$BACKEND_DIR" && "$VENV_BIN/python" scripts/local_services.py check-running)
fi
(cd "$BACKEND_DIR" && "$VENV_BIN/python" scripts/refresh_libs.py)

echo "[1/4] Starting PostgreSQL (pgvector) and Redis locally..."
(cd "$BACKEND_DIR" && "$VENV_BIN/python" scripts/local_services.py start)

echo "[2/4] Checking the database (a copy is made before any change)..."
(cd "$BACKEND_DIR" && "$VENV_BIN/python" scripts/migrate.py)

# A busy port is skipped: the ports in use are written to .solid_logs/ports.json.
(cd "$BACKEND_DIR" && "$VENV_BIN/python" scripts/local_services.py ports)
read -r API_PORT UI_PORT < <("$VENV_BIN/python" -c 'import json,sys; p=json.load(open(sys.argv[1])); print(p["api_port"], p["ui_port"])' "$LOG_DIR/ports.json")
export API_PORT UI_PORT

PIDS=()
cleanup() {
  echo ""
  echo "Stopping Solid Engine v2 services..."
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  rm -f "$LOG_DIR/pids.json" "$LOG_DIR/ports.json"  # our own two state files
  (cd "$BACKEND_DIR" && "$VENV_BIN/python" scripts/local_services.py stop) || true
  echo "Stopped cleanly."
}
trap cleanup INT TERM EXIT

echo "[3/4] Starting the app server..."
(cd "$BACKEND_DIR" && exec "$VENV_BIN/uvicorn" app.main:app --port "$API_PORT" >"$LOG_DIR/fastapi.log" 2>&1) &
PIDS+=($!)

echo "[4/4] Starting ARQ Worker & Watchdog Monitor..."
(cd "$BACKEND_DIR" && exec "$VENV_BIN/arq" app.workers.arq_worker.WorkerSettings >"$LOG_DIR/arq.log" 2>&1) &
PIDS+=($!)

(cd "$BACKEND_DIR" && exec "$VENV_BIN/python" -m app.watcher.daemon >"$LOG_DIR/watcher.log" 2>&1) &
PIDS+=($!)

printf '[{"name":"fastapi","pid":%s},{"name":"arq","pid":%s},{"name":"watcher","pid":%s}]\n' "${PIDS[@]}" >"$LOG_DIR/pids.json"

# The API serves the screens too. Open the window only once it answers.
APP_URL="http://localhost:$API_PORT"
DEADLINE=$((SECONDS + 240))
until (cd "$BACKEND_DIR" && "$VENV_BIN/python" -c 'import sys,urllib.request; urllib.request.urlopen(sys.argv[1], timeout=3)' "$APP_URL/api/health") >/dev/null 2>&1; do
  kill -0 "${PIDS[0]}" 2>/dev/null || { echo "[ERROR] The app server stopped while starting. See $LOG_DIR/fastapi.log" >&2; exit 1; }
  if ((SECONDS >= DEADLINE)); then
    echo "[ERROR] The app did not answer within 4 minutes. See $LOG_DIR/fastapi.log" >&2
    exit 1
  fi
  sleep 1
done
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
echo "Solid Engine v2 is running at $APP_URL (Swagger: $APP_URL/docs)"
echo "Press Ctrl+C to stop all services cleanly."
wait
