"""The diagnostics file for an app that does not start: the same list as the screen's button.

Run it with the app's own Python (``CollectDiagnostics.bat`` does so for a folder copy). It
writes the file beside the app's logs and sends nothing. What cannot be read while the app is
stopped says so.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import date
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))


async def _collect() -> str:
    from app.db.session import AsyncSessionLocal, engine
    from app.module_registry import MODULES
    from app.services.diagnostics import diagnostics_text

    try:
        async with AsyncSessionLocal() as db:
            return await diagnostics_text(db, tuple(module.key for module in MODULES))
    finally:
        await engine.dispose()


def main() -> int:
    logging.disable(logging.CRITICAL)  # a part that cannot be read is named in the file
    try:
        from app.paths import LOG_DIR

        said = asyncio.run(_collect())
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        file = LOG_DIR / f"solid-engine-diagnostics-{date.today().isoformat()}.txt"
        file.write_text(said, encoding="utf-8")
    except (ImportError, SyntaxError) as exc:  # a library is missing or damaged
        name = getattr(exc, "name", None)
        print(f"The diagnostics could not be collected ({type(exc).__name__}).")
        if name:  # on the owner's own screen only: nothing is written
            print(f"The part that could not be loaded: {name}")
        print("Start SolidEngine.bat to repair the setup.")
        return 1
    except Exception as exc:  # its words may name folders or a key: the kind is enough
        print(f"The diagnostics could not be collected ({type(exc).__name__}).")
        return 1
    print(f"Written to {file}\nNothing was sent. Read it, then give it to who helps you.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
