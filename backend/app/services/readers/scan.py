"""Pages that are pictures: rendered and read with this computer's own text reader.

Only in the reader's process, one page at a time (PDFium is not safe from two threads). A page
counts as read only when the text reader gave words that look like words: a language this PC
cannot read comes out as nothing or as scraps, and such a page is left "not read".

Known limit: a reader set to another language of the same letters can give words that are wrong.
"""

from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path
from typing import Any

from app.services.readers.items import Limits

logger = logging.getLogger("solid_engine.readers")

MAX_SIDE = 4000  # pixels, the longest side of a rendered page
DPI = 300
# A page whose lightest and darkest points differ by less is blank: nothing to read.
_BLANK_RANGE = 40
_VOWELS = frozenset("aeiouyàáâãäåæèéêëìíîïòóôõöøùúûüýœ")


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


class Pages:
    """The pages of one PDF that have to be read from their picture."""

    def __init__(self, data: bytes, limits: Limits) -> None:
        self._data = data
        self._limits = limits
        self._document: Any = None
        self._tried = 0
        self._started: float | None = None
        self.engine_name: str | None = None

    def read(self, number: int) -> str | None:
        """The words on page `number` (from 1); "" for a blank page; None: not read."""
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
            with tempfile.TemporaryDirectory() as folder:
                picture = Path(folder) / "page.png"
                if self._render(number, picture):
                    self.engine_name = reader.name
                    return ""
                text = reader.read([picture], timeout=self._limits.ocr_page_seconds)[0]
        except Exception as exc:  # this page stays "not read"; the file is still read
            logger.warning("Could not read a scanned page: %s", type(exc).__name__)
            return None
        if not reads_as_text(text):
            return None
        self.engine_name = reader.name
        return text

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
