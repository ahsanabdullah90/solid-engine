"""Pages that are pictures: rendered and read with this computer's own text reader.

Only in the reader's process, one page at a time (PDFium is not safe from two threads).

A page counts as read only when the reader says how sure it is and is sure of every word:
a misread private word would pass the private check. Text of a page it is not sure of is still
searched and checked, but the page counts as missing, so nothing of the file is sent. Windows'
reader does not say how sure it is, so its pages always count as missing.

The limits were measured with Tesseract 5.3 on made-up pages (mean, lowest word, words right):
clean, faint, soft or lightly turned pages 92 to 96, 63 or more, 66 or 67 of 67; very small
print 79, 18, 54; specks 88, 6, 61; turned 6 degrees 88, 24, 25; upside down, mirrored, Urdu,
Russian or Greek read as English 40 to 53, 0, none. So: mean 90 or more, no word under 60.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.paths import PAGES_DIR
from app.services.readers.items import Limits

logger = logging.getLogger("solid_engine.readers")

MAX_SIDE = 4000  # pixels, the longest side of a rendered page
DPI = 300
SURE_MEAN = 90.0
SURE_LOWEST = 60.0
# A page the reader is less sure of than this, on average, is not kept as words. Measured: a
# page read with the wrong language averages 18 to 45, a rightly read one 57 or more.
UNREADABLE_MEAN = 50.0
# A page whose lightest and darkest points differ by less is blank: nothing on it at all.
# Small, so that pale print is read or counts as missing, never as blank.
_BLANK_RANGE = 8
_FOLDER_PREFIX = "page-"
_VOWELS = frozenset("aeiouyàáâãäåæèéêëìíîïòóôõöøùúûüýœ")


@dataclass(frozen=True)
class PageRead:
    text: str  # "" for a blank page
    sure: bool  # nothing on the page is missing from the text
    words: bool  # the text looks like words, worth keeping for search


def engine() -> Any:
    """This computer's text reader that needs no graphics card, or None."""
    from app.services.ocr import light_engine

    return light_engine()


def reads_as_text(text: str) -> bool:
    """Most pieces are words or numbers, not the scraps a reader makes of letters it
    does not know."""
    tokens = text.split()
    words = []
    for token in tokens:
        bare = token.strip(".,;:!?()[]{}<>\"'`*-_|/\\=+~#%&@€$£")
        if len(bare) >= 2 and sum(c.isalnum() for c in bare) >= 0.7 * len(bare):
            words.append(bare)
    if len(words) < 2 or len(words) < 0.6 * len(tokens):
        return False
    latin = [w.lower() for w in words if len(w) >= 3 and w.isalpha() and w[0].isascii()]
    return not latin or sum(bool(_VOWELS & set(w)) for w in latin) >= 0.6 * len(latin)


def too_unclear(certainty: list[float] | None) -> bool:
    """The reader says how sure it is, and on average it is too unsure to keep the text."""
    return (
        certainty is not None
        and len(certainty) > 0
        and sum(certainty) / len(certainty) < UNREADABLE_MEAN
    )


@contextmanager
def picture_folder() -> Iterator[Path]:
    """A folder for this process's pictures, removed afterwards. Always in the app's own
    cache, never the system's temporary folder or a place a setting names."""
    own = PAGES_DIR / str(os.getpid())
    own.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=own, prefix=_FOLDER_PREFIX) as folder:
        yield Path(folder)


def _plain_folder(folder: Path) -> bool:
    """A folder lying where it is named, not a link or junction to another place.

    Said with realpath: Path.is_junction needs Python 3.12, and the app runs on 3.11 too.
    """
    named = os.path.join(os.path.realpath(folder.parent), folder.name)
    return folder.is_dir() and os.path.normcase(os.path.realpath(folder)) == os.path.normcase(named)


def clear_pictures(pid: int | None = None) -> None:
    """Remove what a stopped process left behind; with no `pid`, all that was ever left.

    Only what this module makes is touched: numbered folders, their picture folders and the
    page pictures in those. Anything else stays.
    """
    if pid is not None:
        owners = [PAGES_DIR / str(pid)]
    elif PAGES_DIR.is_dir():
        owners = [p for p in PAGES_DIR.iterdir() if p.name.isdigit()]
    else:
        return
    for owner in owners:
        if not _plain_folder(owner):
            continue
        for folder in owner.glob(f"{_FOLDER_PREFIX}*"):
            if not _plain_folder(folder):
                continue
            for picture in folder.glob("page*.png"):
                with suppress(OSError):
                    picture.unlink()  # a copy the app made, never a person's file
            with suppress(OSError):
                folder.rmdir()  # only when empty
        with suppress(OSError):
            owner.rmdir()


class Pages:
    """The pages of one PDF that have to be read from their picture."""

    def __init__(self, data: bytes, limits: Limits) -> None:
        self._data = data
        self._limits = limits
        self._document: Any = None
        self._tried = 0
        self._started: float | None = None
        self.engine_name: str | None = None

    def read(self, number: int) -> PageRead | None:
        """What page `number` (from 1) says, or None when it could not be read."""
        if self._tried >= self._limits.ocr_pages:
            return None
        if self._started is not None:
            if time.monotonic() - self._started > self._limits.ocr_seconds:
                return None
        try:
            reader = engine()
            if reader is None:
                return None
            self._started = self._started or time.monotonic()
            self._tried += 1
            with picture_folder() as folder:
                picture = folder / "page.png"
                if self._render(number, picture):
                    return PageRead("", sure=True, words=False)
                text, certainty = reader.read_page(picture, self._limits.ocr_page_seconds)
        except Exception as exc:  # this page stays "not read"; the file is still read
            logger.warning("Could not read a scanned page: %s", type(exc).__name__)
            return None
        if not text.strip():
            return None
        words = reads_as_text(text) and not too_unclear(certainty)
        if words:
            self.engine_name = reader.name
        sure = (
            words
            and bool(certainty)
            and min(certainty) >= SURE_LOWEST
            and sum(certainty) / len(certainty) >= SURE_MEAN
        )
        return PageRead(text, sure=sure, words=words)

    def _render(self, number: int, picture: Path) -> bool:
        """Draws the page into `picture`. True when the page is blank."""
        import pypdfium2

        if self._document is None:
            self._document = pypdfium2.PdfDocument(self._data)
        page = self._document[number - 1]
        longest = max(page.get_size()) or 1.0  # in points, 72 to the inch
        bitmap = page.render(scale=min(DPI / 72, MAX_SIDE / longest), grayscale=True)
        try:
            image = bitmap.to_pil().convert("L")  # its own copy of the pixels
        finally:
            bitmap.close()
            page.close()  # PDFium keeps a page's decoded pictures while it is open
        low, high = image.getextrema()
        if high - low < _BLANK_RANGE:
            return True
        image.save(picture)
        return False

    def close(self) -> None:
        if self._document is not None:
            self._document.close()
            self._document = None
