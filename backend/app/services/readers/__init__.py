"""File readers (phase 6A): one per kind of file, with a common answer.

`read_parts` streams the pieces of a file and what had to be left out; `collect` checks every
piece for private content and says whether the file was read in full. Not used by the app yet.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

from app.services.readers import archive, excel, mail, pdf, slides, text, web, word
from app.services.readers.items import (
    TEXT_NOT_AFFECTED,
    Item,
    Limits,
    Locked,
    Part,
    Reason,
    Segment,
    Skipped,
    TooLarge,
    WrongKind,
)
from app.services.readers.kinds import other_than_named
from app.services.readers.result import ReadResult, collect

__all__ = [
    "READABLE_SUFFIXES",
    "TEXT_NOT_AFFECTED",
    "Item",
    "Limits",
    "Part",
    "ReadResult",
    "Reason",
    "Segment",
    "Skipped",
    "collect",
    "read_parts",
    "supported",
]

logger = logging.getLogger("solid_engine.readers")

_BLOCK = 10_000
_READERS: dict[str, Callable[[Path, Limits], Iterator[Item]]] = {
    ".docx": word.read,
    ".docm": word.read,
    ".xlsx": excel.read,
    ".xlsm": excel.read,
    ".pptx": slides.read,
    ".pptm": slides.read,
    ".eml": mail.read,
    ".zip": archive.read,
    ".html": web.read,
    ".htm": web.read,
    ".pdf": pdf.read,
    **dict.fromkeys(text.SUFFIXES, text.read),
}


def _reader_for(path: Path) -> Callable[[Path, Limits], Iterator[Item]] | None:
    # Key files are read as text whatever their name: ".env" alone has no suffix.
    return text.read if text.holds_secrets(path) else _READERS.get(path.suffix.lower())


# Suffixes with a reader (key files are read too, whatever their name).
READABLE_SUFFIXES = frozenset(_READERS)


def supported(path: Path) -> bool:
    return _reader_for(path) is not None


def _blocks(segment: Segment) -> Iterator[Segment]:
    """Long pieces in smaller ones, which `collect` joins back with nothing in between."""
    if len(segment.text) <= _BLOCK:
        yield segment
        return
    for start in range(0, len(segment.text), _BLOCK):
        yield replace(
            segment,
            text=segment.text[start : start + _BLOCK],
            continues=segment.continues or start > 0,
        )


def read_parts(path: Path, *, limits: Limits | None = None) -> Iterator[Item]:
    """The pieces of one file. Never raises for a bad file: it says what was skipped."""
    limits = limits or Limits()
    reader = _reader_for(path)
    if reader is None:
        yield Skipped(Part.BODY, Reason.NO_READER)
        return
    chars = 0
    if other_than_named(path):  # never opened as what its name claims
        yield Skipped(Part.BODY, Reason.WRONG_TYPE)
        return
    try:
        for item in reader(path, limits):
            if isinstance(item, Segment):
                room = limits.chars - chars
                chars += len(item.text)
                if chars > limits.chars:
                    yield from _blocks(replace(item, text=item.text[:room]))
                    yield Skipped(item.part, Reason.CUT, item.number)
                    return
                yield from _blocks(item)
            else:
                yield item
    except TooLarge:
        yield Skipped(Part.BODY, Reason.TOO_LARGE)
    except Locked:
        yield Skipped(Part.BODY, Reason.PASSWORD)
    except MemoryError:
        raise  # not the file's fault: it is tried again with a new process
    except WrongKind:
        yield Skipped(Part.BODY, Reason.WRONG_TYPE)
    except Exception as exc:  # no file may stop the worker
        logger.warning("Could not read a %s file: %s", path.suffix.lower(), type(exc).__name__)
        yield Skipped(Part.BODY, Reason.DAMAGED)
