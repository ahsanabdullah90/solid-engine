"""A better reader or private-content check must read files again: READER_VERSION says so."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.read_result import READER_VERSION

SERVICES = Path(__file__).resolve().parents[1] / "app" / "services"

# The fingerprint of what decides a reading, and the version it belongs to.
KNOWN = ("10", "4ac842a8ccc6ac6f")


def _fingerprint() -> str:
    digest = hashlib.sha256()
    for file in [SERVICES / "privacy.py", *sorted((SERVICES / "readers").glob("*.py"))]:
        digest.update(file.name.encode())
        digest.update(file.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:16]


def test_a_change_to_reading_raises_the_version() -> None:
    assert (READER_VERSION, _fingerprint()) == KNOWN, (
        "The readers or the private-content check changed: raise READER_VERSION in "
        "app/services/read_result.py if a file could now read differently, then set KNOWN "
        f"to {(READER_VERSION, _fingerprint())}."
    )
