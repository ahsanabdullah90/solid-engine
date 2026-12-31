"""Turn a reader's pieces into one result, checking every piece for private content.

The readers never decide what is private or what is complete: this one function does.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from app.services.readers.items import (
    TEXT_NOT_AFFECTED,
    Item,
    Part,
    Reason,
    Segment,
    Skipped,
)

KEEP_CHARS = 420_000
MAX_SKIPPED = 50
_CHECK_AT = 8_000
# Kept from one check to the next, so words split between two pieces are still found.
_OVERLAP = 200


@dataclass(frozen=True)
class ReadResult:
    text: str  # what may be stored: the first KEEP_CHARS characters of the kept pieces
    private_found: bool
    skipped: tuple[Skipped, ...]  # one for each reason and page, see `_noted`
    complete: bool  # nothing was left out
    text_complete: bool  # only pictures, attachments or macros were left out
    sha256: str | None = None  # of the bytes read; None when the reading did not get that far
    read_by: str | None = None  # set when a page was read from its picture
    # `text` again, cut where the part, sheet or slide changes, so search can say where.
    sections: tuple[Section, ...] = ()


@dataclass(frozen=True)
class Section:
    part: Part
    number: int | None  # which sheet or slide
    text: str


def collect(
    items: Iterable[Item], is_private: Callable[[str], bool], *, keep_chars: int = KEEP_CHARS
) -> ReadResult:
    kept: list[str] = []
    places: list[tuple[Part, int | None]] = []  # of each kept piece
    kept_length = 0
    pending: list[str] = []
    pending_length = 0
    tail = ""
    private = False
    read_by: str | None = None
    skipped: dict[tuple[Reason, int | None], Skipped] = {}
    cut = False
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
            _note(skipped, item)
            continue
        read_by = item.read_by or read_by
        text = item.text.replace("\x00", "")  # the database takes none
        piece = text if item.continues else f"\n{text}"
        pending.append(piece)
        pending_length += len(piece)
        if pending_length >= _CHECK_AT:
            check()
        if item.keep and kept_length < keep_chars:
            kept.append(piece)
            places.append((item.part, item.number))
            kept_length += len(piece)
            cut = cut or kept_length > keep_chars
        elif item.keep and piece.strip():
            cut = True
    if pending:
        check()
    if cut:  # all of it was checked; only search knows less, so the file still counts as read
        _note(skipped, Skipped(Part.BODY, Reason.CUT))
    return ReadResult(
        text="".join(kept).strip()[:keep_chars],
        private_found=private,
        skipped=tuple(skipped.values()),
        complete=complete,
        text_complete=text_complete,
        read_by=read_by,
        sections=_sections(places, kept, keep_chars),
    )


def _note(notes: dict[tuple[Reason, int | None], Skipped], item: Skipped) -> None:
    """One note for each reason and page. Pictures left out share one note, however many there
    are. A page whose picture must still be read is never dropped."""
    # The one note about pictures names the first page that had one.
    number = None if item.reason is Reason.PICTURE else item.number
    if item.reason is not Reason.NEEDS_OCR and len(notes) >= MAX_SKIPPED:
        if any(reason is item.reason for reason, _ in notes):
            return
    notes.setdefault((item.reason, number), item)


def _sections(
    places: list[tuple[Part, int | None]], pieces: list[str], keep_chars: int
) -> tuple[Section, ...]:
    found: list[tuple[tuple[Part, int | None], list[str]]] = []
    room = keep_chars
    for place, piece in zip(places, pieces, strict=True):
        if room <= 0:
            break
        if not found or found[-1][0] != place:
            found.append((place, []))
        found[-1][1].append(piece[:room])
        room -= len(piece)
    return tuple(
        Section(part, number, joined)
        for (part, number), texts in found
        if (joined := "".join(texts).strip())
    )
