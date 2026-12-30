"""The text of one file, for comparing two on this computer: the whole of it, or it says what is not there.

Nothing is stored and nothing is sent anywhere. A file with a reader is read now, so the words are
those of the file as it is; a picture or a recording shows the text read from it earlier.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from pathlib import Path

from app.answer import Answer
from app.db.models import Asset
from app.services.asset_files import TEXT_PREVIEW_EXTS
from app.services.read_result import LEFT_OUT
from app.services.readers import read_parts, supported
from app.services.readers.items import Limits, Reason
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult, collect

COMPARE_CHARS = 200_000  # of each file, shown and compared
_STORED_CHARS = 4_000  # what is kept of a file's text for search (arq_worker.store_text)


class SideText(Answer):
    text: str
    complete: bool  # all of the file's text is here
    notes: list[str]  # what is missing and why, in plain words


def read_for_compare(path: Path, limits: Limits) -> ReadResult:
    """In the reader's own process: a file that hangs or crashes a reader costs only that process."""
    # A little more than is shown, so that a longer file is known to be longer.
    result = collect(
        read_parts(path, limits=limits), lambda _: False, keep_chars=COMPARE_CHARS + 1_000
    )
    return replace(result, sha256=None)


compare_reader = ReaderProcess(read_for_compare)
# The person is waiting: no page is read from its picture here.
_NO_PAGES = Limits(ocr_pages=0)


def _cut(text: str, notes: list[str]) -> str:
    if len(text) <= COMPARE_CHARS:
        return text
    notes.append(f"Only the first {COMPARE_CHARS:,} characters are shown and compared.")
    return text[:COMPARE_CHARS]


def _plain_file(path: Path) -> SideText:
    with path.open("rb") as handle:
        raw = handle.read(COMPARE_CHARS * 4 + 1)
    notes: list[str] = []
    text = _cut(raw.decode("utf-8-sig", errors="replace"), notes)
    if not text.strip():
        notes.append("This file has no text in it.")
    cut = any(note.startswith("Only the first") for note in notes)
    return SideText(text=text, complete=not cut, notes=notes)


def _stored(asset: Asset) -> SideText:
    text = asset.extracted_text_preview or ""
    if not text.strip():
        return SideText(
            text="",
            complete=False,
            notes=["The app has no text for this kind of file, so only its look can be compared."],
        )
    notes = ["This text was read from the picture or sound: words may be missed or wrong."]
    if len(text) >= _STORED_CHARS:
        notes.append("Only its beginning is kept.")
    return SideText(text=text, complete=False, notes=notes)


async def side_text(asset: Asset, path: Path) -> SideText:
    if path.suffix.lower() in TEXT_PREVIEW_EXTS:
        return await asyncio.to_thread(_plain_file, path)
    if not supported(path):
        return _stored(asset)
    result = await asyncio.to_thread(compare_reader.read, path, limits=_NO_PAGES)
    if result is None:
        return SideText(text="", complete=False, notes=["The file could not be read. Try again."])
    notes: list[str] = []
    text = _cut(result.text, notes)
    complete = result.text_complete and len(result.text) <= COMPARE_CHARS
    reasons = sorted({str(skip.reason) for skip in result.skipped})
    if Reason.PASSWORD in reasons and not text:
        notes.append("This file is locked with a password, so its text cannot be read.")
    elif reasons:
        named = ", ".join(LEFT_OUT.get(Reason(reason), reason) for reason in reasons)
        notes.append(f"Not read: {named}.")
    if not text.strip() and not reasons:
        notes.append("No text was found in this file.")
    return SideText(text=text, complete=complete, notes=notes)


def as_sentences(text: str) -> str:
    """For two kinds of file, whose lines break in different places: one sentence to a line."""
    return "\n".join(re.split(r"(?<=[.!?;:])\s+", " ".join(text.split())))
