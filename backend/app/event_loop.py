"""Event loop choice for Windows.

psycopg (used by the LangGraph approval checkpointer) cannot run on Windows' default
``ProactorEventLoop``. The API gets the right loop from ``--loop app.event_loop:new_event_loop``;
the ARQ worker calls ``use_selector_loop_on_windows()`` at import. Elsewhere nothing changes.
"""

from __future__ import annotations

import asyncio
import sys

UVICORN_LOOP = "app.event_loop:new_event_loop"


def new_event_loop() -> asyncio.AbstractEventLoop:
    """Loop factory passed to uvicorn's ``--loop``."""
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop()
    return asyncio.new_event_loop()


def use_selector_loop_on_windows() -> None:
    """For runners that create the loop through the policy (the ``arq`` command)."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def loop_supports_psycopg() -> bool:
    """False when the running loop would make the approval workflow fail."""
    if sys.platform != "win32":
        return True
    return not isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop)
