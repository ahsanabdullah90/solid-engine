"""Turn a reader's pieces into one result, checking every piece for private content.

The readers never decide what is private or what is complete: this one function does.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from app.services.readers.items import TEXT_NOT_AFFECTED, Item, Segment, Skipped

KEEP_CHARS = 32_000
MAX_SKIPPED = 50
_CHECK_AT = 8_000
# Kept from one check to the next, so words split between two pieces are still found.
_OVERLAP = 200


@dataclass(frozen=True)
class ReadResult:
    text: str  # what may be stored: the first KEEP_CHARS characters of the kept pieces
    private_found: bool
    skipped: tuple[Skipped, ...]  # the first MAX_SKIPPED
    complete: bool  # nothing was left out
    text_complete: bool  # only pictures, attachments or macros were left out
    sha256: str | None = None  # of the bytes read; None when the reading did not get that far
    read_by: str | None = None  # set when a page was read from its picture


def collect(
    items: Iterable[Item], is_private: Callable[[str], bool], *, keep_chars: int = KEEP_CHARS
) -> ReadResult:
    kept: list[str] = []
    kept_length = 0
    pending: list[str] = []
    pending_length = 0
    tail = ""
    private = False
    read_by: str | None = None
    skipped: list[Skipped] = []
    complete = text_complete = True

    def check() -> None:
        nonlocal tail, private, pending_length
        window = tail + "".join(pending)
        # Also with the line breaks taken out: words can be split over two lines or pages.
        private = private or is_private(window) or is_private(window.replace("\n", " "))
        tail = window[-_OVERLAP:]
        pending.clear()
        pending_length = 0

    for item in items:
        if not isinstance(item, Segment):
            complete = False
            text_complete = text_complete and item.reason in TEXT_NOT_AFFECTED
            if len(skipped) < MAX_SKIPPED:
                skipped.append(item)
            continue
        read_by = item.read_by or read_by
        piece = item.text if item.continues else f"\n{item.text}"
        pending.append(piece)
        pending_length += len(piece)
        if pending_length >= _CHECK_AT:
            check()
        if item.keep and kept_length < keep_chars:
            kept.append(piece)
            kept_length += len(piece)
    if pending:
        check()
    return ReadResult(
        text="".join(kept).strip()[:keep_chars],
        private_found=private,
        skipped=tuple(skipped),
        complete=complete,
        text_complete=text_complete,
        read_by=read_by,
    )
