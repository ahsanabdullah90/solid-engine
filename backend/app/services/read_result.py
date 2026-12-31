"""Keep what a whole reading of a file found, and say what may be sent because of it.

A file with no current result (never read whole, read by an older reader, or changed since)
counts as not read: nothing of it may be sent on the strength of this.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.change_time import record_without_a_change
from app.db.models import Asset, AssetStatus
from app.services import intake
from app.services.extractors import STORED_CHUNKS, chunks_from_reading
from app.services.hashing import is_online_only, openable_path
from app.services.ocr import SCAN_CUT
from app.services.readers import kinds, supported
from app.services.readers.items import Limits, Part, Reason, Skipped
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult

# Raise it when a reader or the private-content check gets better: files are then read again.
READER_VERSION = "10"

# One child for the whole worker: it reads one file at a time.
reader_process = ReaderProcess()


NOT_THERE = (AssetStatus.ARCHIVED, AssetStatus.QUARANTINED, AssetStatus.MISSING)
READ_AGAIN = "this file has to be read again first"
LEFT_OUT: dict[str, str] = {
    Reason.PICTURE: "pictures",
    Reason.ATTACHMENT: "attachments",
    Reason.MACROS: "macros",
    Reason.NEEDS_OCR: "scanned pages the app cannot read yet",
    Reason.PASSWORD: "parts locked with a password",
    Reason.DAMAGED: "damaged parts",
    Reason.TOO_LARGE: "parts too large to read",
    Reason.NO_MEMORY: "a file too large for this computer's memory",
    Reason.CUT: "text beyond what the app reads",
    Reason.TIMEOUT: "what was not reached before the time limit",
    Reason.NO_READER: "parts of a kind the app cannot read",
    Reason.WRONG_TYPE: "its content, which is not what its name says",
    Reason.EARLIER_VERSION: "an earlier version kept inside the file",
}


def _left_out_of(result: ReadResult) -> list[Skipped]:
    """The reader's notes, and one more when search cannot keep every passage of the text."""
    skipped = list(result.skipped)
    if len(chunks_from_reading(result)) > STORED_CHUNKS:
        if not any(s.reason == Reason.CUT for s in skipped):
            skipped.append(Skipped(Part.BODY, Reason.CUT))
    return skipped


def _values(result: ReadResult, sha256: str | None) -> dict[str, Any]:
    return {
        "private_found": result.private_found,
        "read_complete": result.complete,
        "read_text_complete": result.text_complete,
        "read_skipped": [
            {"part": str(s.part), "number": s.number, "reason": str(s.reason)}
            for s in _left_out_of(result)
        ],
        "reader_version": READER_VERSION,
        "read_sha256": sha256,
    }


def keep_read_result(asset: Asset, result: ReadResult, sha256: str | None) -> None:
    """Store the result on the file's row. `sha256` is the fingerprint of the bytes read."""
    for name, value in _values(result, sha256).items():
        setattr(asset, name, value)


def _why_stays(asset: Asset, sha256: str | None, *, whole: bool) -> str | None:
    # A sealed, purged, quarantined or vanished file sends nothing, whatever its kind.
    if getattr(asset, "status", None) in NOT_THERE:
        return "file is no longer in your folders"
    # Text read from a picture can be private without being kept, so this counts for all kinds.
    if getattr(asset, "private_found", None):
        return "file looks private"
    if (getattr(asset, "extracted_text_preview", None) or "").startswith(SCAN_CUT):
        return "file was not read in full, so it cannot be checked for private content"
    # Pictures and sound have no reader here: the rules for text read by OCR or from speech apply.
    if not supported(Path(asset.full_path)):
        return None
    if asset.reader_version != READER_VERSION or not sha256 or asset.read_sha256 != sha256:
        return READ_AGAIN
    if asset.private_found is not False:
        return "file looks private"
    if not (asset.read_complete if whole else asset.read_text_complete):
        found = sorted({s["reason"] for s in asset.read_skipped or []})
        reasons = ", ".join(LEFT_OUT.get(reason, reason) for reason in found)
        return (
            "file was not read in full, so it cannot be checked for private content: "
            f"these were left out: {reasons}"
        )
    return None


def why_text_stays(asset: Asset) -> str | None:
    """Why text taken from the file may not go to the cloud, or None."""
    return _why_stays(asset, asset.sha256, whole=False)


def why_file_stays(asset: Asset, sha256_sent: str | None) -> str | None:
    """Why the file may not be uploaded, or None. `sha256_sent` is of the bytes that go out."""
    return _why_stays(asset, sha256_sent, whole=True)


# What a person can do something about. Pictures, attachments and macros are left out of most
# readings on purpose, so saying so on every such file would only be noise.
_WORTH_SAYING = (
    Reason.PASSWORD,
    Reason.DAMAGED,
    Reason.TOO_LARGE,
    Reason.NO_MEMORY,
    Reason.CUT,
    Reason.TIMEOUT,
    Reason.NEEDS_OCR,
    Reason.NO_READER,
)


def read_note(asset: Asset) -> str | None:
    """What to tell the person about the last reading of a file, or None. Looks at the file's
    first bytes only for one whose content is not what its name says, never downloading it.
    """
    if asset.status == AssetStatus.NEW and asset.text_source == intake.SOURCE_ARRIVING:
        return "Not read yet: still arriving, or open in another program."
    if asset.status in NOT_THERE or not is_read(asset):
        return None
    found = {s["reason"] for s in asset.read_skipped or []}
    if Reason.WRONG_TYPE in found:
        return _not_as_named(openable_path(asset.full_path))
    parts = [LEFT_OUT[reason] for reason in _WORTH_SAYING if reason in found]
    return f"Not read in full: {', '.join(parts)}." if parts else None


def _not_as_named(path: Path) -> str:
    try:
        other = None if is_online_only(path.stat()) else kinds.other_than_named(path)
    except OSError:
        other = None
    if other is None:
        return "Only its name can be found: this file is not what its name says."
    return f"Only its name can be found: this file is {other}, not {kinds.named_as(path)}."


def is_read(asset: Asset) -> bool:
    """True when a current reading exists, whatever it found."""
    return (
        asset.reader_version == READER_VERSION
        and asset.sha256 is not None
        and asset.read_sha256 == asset.sha256
    )


async def _read(
    asset: Asset, *, download: bool, pages: bool = True
) -> tuple[ReadResult, str | None] | None:
    path = openable_path(asset.full_path)
    try:
        online_only = is_online_only(path.stat())
    except OSError:
        return None
    if online_only and not (download and settings.read_online_only_files):
        return None
    limits = None if pages else Limits(ocr_pages=0)
    result = await asyncio.to_thread(reader_process.read, path, limits=limits)
    if result is None:  # it changed while it was read
        return None
    # A reading that hung or crashed has no fingerprint of its own. It permits nothing, and is
    # kept under the file's known one so that the same file is not tried for ever.
    return result, result.sha256 or asset.sha256


async def read_and_keep(asset: Asset, *, pages: bool = True) -> ReadResult | None:
    """Read the whole file and store what was found. None when nothing was stored.

    A file that is only online is left alone: reading it would download it. With `pages` False,
    no page is read from its picture.
    """
    found = await _read(asset, download=True, pages=pages)
    if found is None:
        return None
    keep_read_result(asset, *found)
    return found[0]


async def read_again(db: AsyncSession, asset: Asset, *, download: bool) -> ReadResult | None:
    """As `read_and_keep` for a file already indexed: its change time stays. Does not commit.

    `download` is False for background work: nobody asked for an online-only file to be fetched.
    """
    found = await _read(asset, download=download)
    if found is None:
        return None
    values = _values(*found)
    # A picture is not read again here, so what reading it found private stays.
    if asset.private_found and not supported(Path(asset.full_path)):
        values["private_found"] = True
    await record_without_a_change(db, asset, **values)
    return found[0]
