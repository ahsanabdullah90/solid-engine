"""Shared by the adapters: keeps secrets out of what a failed outside tool shows."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from typing import Any

# `user:password@` inside an address, up to the last "@": a password may hold one itself
_ADDRESS_LOGIN = re.compile(r"(?<=://)[^/\s]*@")


def hide_logins(text: str) -> str:
    return _ADDRESS_LOGIN.sub("***@", text)


def _clean(output: str | bytes | None, hide: Callable[[str], str]) -> str | None:
    if output is None:
        return None
    text = output.decode(errors="replace") if isinstance(output, bytes) else output
    return hide(text)


def run(
    command: list[str], *, hide: Callable[[str], str], **options: Any
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run` for a tool, with `hide` applied to all a failure shows.

    A good run is returned as it is, because the caller parses it.
    """
    timed_out: subprocess.TimeoutExpired | None = None
    try:
        proc = subprocess.run(command, check=False, capture_output=True, text=True, **options)
    except subprocess.TimeoutExpired as exc:
        timed_out = subprocess.TimeoutExpired(
            [hide(part) for part in command],
            exc.timeout,
            output=_clean(exc.output, hide),
            stderr=_clean(exc.stderr, hide),
        )
    if timed_out is not None:  # raised out here, so the original is not attached to it
        raise timed_out
    if proc.returncode != 0:
        proc.stdout = hide(proc.stdout or "")
        proc.stderr = hide(proc.stderr or "")
    return proc
