"""Keep what a whole reading of a file found, and say what may be sent because of it.

A file with no current result (never read whole, read by an older reader, or changed since)
counts as not read: nothing of it may be sent on the strength of this.
"""

from __future__ import annotations

import asyncio

from app.config import settings
from app.db.models import Asset
from app.services.hashing import is_online_only, openable_path
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult

# Raise it when a reader or the private-content check gets better: files are then read again.
READER_VERSION = "1"

# One child for the whole worker: it reads one file at a time.
reader_process = ReaderProcess()


async def read_and_keep(asset: Asset) -> bool:
    """Read the whole file and store what was found. False when nothing was stored.

    A file that is only online is left alone: reading it would download it.
    """
    path = openable_path(asset.full_path)
    try:
        online_only = is_online_only(path.stat())
    except OSError:
        return False
    if online_only and not settings.read_online_only_files:
        return False
    result = await asyncio.to_thread(reader_process.read, path)
    if result is None:  # it changed while it was read
        return False
    # A reading that hung or crashed has no fingerprint of its own. It permits nothing, and is
    # kept under the file's known one so that the same file is not tried for ever.
    keep_read_result(asset, result, result.sha256 or asset.sha256)
    return True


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
