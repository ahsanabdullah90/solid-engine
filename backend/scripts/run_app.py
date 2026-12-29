"""Run Solid Engine, or one part of it.

    python scripts/run_app.py start [--no-window]
    python scripts/run_app.py stop
    python scripts/run_app.py part api|worker|watcher [--port N]     (the supervisor does this)

It is outside the ``app`` package so that a refusal to run, raised while the app is first
imported (a damaged installation), still reaches the person. Standard library only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REFUSED = "SOLID_REFUSED "  # before the words, for the supervisor (app/supervisor/process.py)
REFUSED_CODE = 4


def show(text: str) -> None:
    """A small window with the text: an installed app may have no console to read."""
    if sys.platform != "win32" or os.environ.get("SOLID_NO_POPUP") == "1":
        return
    import ctypes

    warning, in_front = 0x30, 0x10000  # MB_ICONWARNING, MB_SETFOREGROUND
    ctypes.windll.user32.MessageBoxW(None, text, "Solid Engine", warning | in_front)


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    part = argv[:1] == ["part"]
    try:
        if part:
            from app import run_part

            return run_part.main(argv[1:])
        from app.supervisor import run

        return run.main(argv, show=show)
    except SystemExit as said:
        if not isinstance(said.code, str):
            raise
        words = " ".join(said.code.split())
        print(f"{REFUSED}{words}" if part else words, file=sys.stderr, flush=True)
        if not part:
            show(said.code)
        return REFUSED_CODE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
