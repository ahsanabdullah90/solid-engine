"""Stopping the app from the dashboard.

The launcher (start.ps1) names a file in SOLID_STOP_FILE and shuts everything down when it
appears. The API cannot stop the other processes itself: it would be killing its own tree.
"""

from __future__ import annotations

from pathlib import Path

from app.config import settings


def can_stop_app() -> bool:
    """True when a launcher is waiting to be told to stop."""
    return bool(settings.solid_stop_file)


def request_app_stop() -> bool:
    """Ask the launcher to stop the app. False when there is no launcher."""
    if not settings.solid_stop_file:
        return False
    Path(settings.solid_stop_file).write_text("stop", encoding="utf-8")
    return True
