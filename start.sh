#!/usr/bin/env bash
set -euo pipefail

# The library that runs small models reports its use unless told not to (as backend/app/config.py).
export ORT_DISABLE_TELEMETRY=1

# Zero-complexity launcher for Solid Engine v2 on Linux / macOS.
# Makes the venv and .env if needed, then hands over to the supervisor (backend/scripts/run_app.py),
# which installs, starts, watches and stops everything. Stop it with Ctrl+C or the Stop button.
# Usage: ./start.sh [--no-app]

WINDOW=()
for arg in "$@"; do
  [[ "$arg" == "--no-app" ]] && WINDOW=(--no-window)
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"

if [[ ! -f "$ROOT_DIR/.env" ]]; then
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
  echo "[WARN] Created .env from .env.example. Add DEEPSEEK_API_KEY and ANTHROPIC_API_KEY when ready."
fi

VENV_BIN="$BACKEND_DIR/.venv/bin"
if [[ ! -x "$VENV_BIN/python" ]]; then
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

# A first start that was cut off can leave the environment without pip, which every later step needs.
if "$VENV_BIN/python" -c 'pass' 2>/dev/null &&
  ! "$VENV_BIN/python" -c 'import importlib.util, sys; sys.exit(0 if importlib.util.find_spec("pip") else 1)'; then
  "$VENV_BIN/python" -m ensurepip --upgrade || {
    echo "[ERROR] The Python environment is incomplete. Delete the folder backend/.venv and start again." >&2
    exit 1
  }
fi

if command -v node >/dev/null 2>&1; then
  node_ver=$(node -v | sed 's/^v//')
  if [ "$(printf '%s\n22.12.0\n' "$node_ver" | sort -V | head -n1)" != "22.12.0" ]; then
    echo "WARNING: Node.js $node_ver found. Node.js 22.12 or newer is needed to run the screens (24 LTS recommended)." >&2
  fi
fi

cd "$BACKEND_DIR"
exec "$VENV_BIN/python" scripts/run_app.py start ${WINDOW[@]+"${WINDOW[@]}"}
