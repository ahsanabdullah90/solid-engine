"""Keep what a whole reading of a file found, and say what may be sent because of it.

A file with no current result (never read whole, read by an older reader, or changed since)
counts as not read: nothing of it may be sent on the strength of this.
"""

from __future__ import annotations

from app.db.models import Asset
from app.services.readers.result import ReadResult

# Raise it when a reader or the private-content check gets better: files are then read again.
READER_VERSION = "1"


def keep_read_result(asset: Asset, result: ReadResult, sha256: str | None) -> None:
    """Store the result on the file's row. `sha256` is the fingerprint of the bytes read."""
    asset.private_found = result.private_found
    asset.read_complete = result.complete
    asset.read_text_complete = result.text_complete
    asset.read_skipped = [
        {"part": str(s.part), "number": s.number, "reason": str(s.reason)} for s in result.skipped
    ]
    asset.reader_version = READER_VERSION
    asset.read_sha256 = sha256


def _current(asset: Asset) -> bool:
    return (
        asset.reader_version == READER_VERSION
        and asset.sha256 is not None
        and asset.read_sha256 == asset.sha256
    )


def may_send_whole(asset: Asset) -> bool:
    """The whole file may leave only if all of it was read and nothing private was found."""
    return _current(asset) and asset.private_found is False and asset.read_complete is True


def may_send_text(asset: Asset) -> bool:
    """Text taken from the file may leave only if no text was left unread."""
    return _current(asset) and asset.private_found is False and asset.read_text_complete is True
