"""Where the files the app writes live. Anything that needs one of these places asks here.

``PROGRAM_DIR`` holds the program: code, built screens, libraries. ``DATA_HOME`` holds what
belongs to the person using it: ``.env``, secrets, database, models, logs. A clone keeps both in
one folder. The installed app will point ``DATA_HOME`` outside the program, laid out the same way.
This module imports nothing from the app: ``app.config`` reads it first.
"""

from __future__ import annotations

from pathlib import Path

PROGRAM_DIR = Path(__file__).resolve().parents[2]
DATA_HOME = PROGRAM_DIR

ENV_FILE = DATA_HOME / ".env"
SECRETS_DIR = DATA_HOME / "backend" / ".solid_cache" / "secrets"
CRASH_LOG = DATA_HOME / "backend" / ".solid_cache" / "logs" / "crash_report.jsonl"
# The database (unless DATA_DIR says otherwise), Redis and the downloaded programs.
RUNTIME_DIR = DATA_HOME / ".solid_runtime"
STATUS_DIR = RUNTIME_DIR / "status"  # what each running part says about itself
LOG_DIR = DATA_HOME / ".solid_logs"
MODELS_DIR = DATA_HOME / ".solid_models"
THUMBNAILS_DIR = DATA_HOME / ".solid_cache" / "thumbnails"
