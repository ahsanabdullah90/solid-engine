"""Web pages: the words on them, and everything else that is written into them."""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

from app.services.readers.items import Item, Limits, Part, Reason, Segment, Skipped, TooLarge

_LINES = frozenset(
    "address article aside blockquote br caption dd div dl dt figure footer h1 h2 h3 h4 h5 h6 "
    "header hr li main nav ol p pre section table title tr ul".split()
)
_CELLS = frozenset({"td", "th"})
_HIDDEN_ELEMENTS = frozenset({"script", "style", "template"})
# The start of a "data:" address: a kind of file, perhaps, and then the file itself.
_DATA_ADDRESS = re.compile(
    r"""data:(?P<kind>[\w.+-]+/[\w.+-]+)?(?:;[^;,"'()\s]*)*,[^"'()\s]*""", re.IGNORECASE
)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.shown: list[str] = []
        self.hidden: list[str] = []
        self.embedded: set[Reason] = set()
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN_ELEMENTS:
            self._depth += 1
        if tag in _LINES:
            self.shown.append("\n")
        elif tag in _CELLS:
            self.shown.append(" ")
        for key, raw in attrs:
            value = self._without_files(raw) if raw else ""
            if not value:
                continue
            if key in ("alt", "title"):
                self.shown.append(f"\n{value}\n")
            else:
                self.hidden.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN_ELEMENTS and self._depth:
            self._depth -= 1
        if tag in _LINES:
            self.shown.append("\n")

    def _without_files(self, words: str) -> str:
        """Note each file written into the page, and take it out of the words."""

        def note(found: re.Match[str]) -> str:
            image = (found["kind"] or "").lower().startswith("image/")
            self.embedded.add(Reason.PICTURE if image else Reason.ATTACHMENT)
            return ""

        return _DATA_ADDRESS.sub(note, words).strip()

    def handle_data(self, data: str) -> None:
        if self._depth:
            self.hidden.append(self._without_files(data))
        else:
            self.shown.append(data)

    def handle_comment(self, data: str) -> None:
        self.hidden.append(data)

    def handle_decl(self, decl: str) -> None:
        self.hidden.append(decl)

    def handle_pi(self, data: str) -> None:
        self.hidden.append(data)

    def unknown_decl(self, data: str) -> None:
        self.hidden.append(data)


def read_html(markup: str, *, keep: bool = True) -> Iterator[Item]:
    page = _Page()
    page.feed(markup)
    page.close()
    shown = re.sub(r"\n\s*\n+", "\n", "".join(page.shown)).strip()
    if shown:
        yield Segment(Part.BODY, shown, keep=keep)
    if page.hidden:
        yield Segment(Part.METADATA, "\n".join(page.hidden), keep=False)
    for reason in sorted(page.embedded):
        part = Part.PICTURE if reason is Reason.PICTURE else Part.ATTACHMENT
        yield Skipped(part, reason)


def decode(data: bytes, declared: str | None = None, *, whole: bool = True) -> tuple[str, bool]:
    """The text of a file, and False when it cannot be trusted to be all of it.

    `whole` is False when `data` is only the start of the file, so it may end mid-character.
    """
    for mark, name in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if data.startswith(mark):
            declared = name
    try:
        text = codecs.getincrementaldecoder(declared or "utf-8")().decode(data, final=whole)
    except (LookupError, UnicodeError):
        # A guess, so that what is plain in it is still checked. Words in another script
        # would come out as rubbish, so it does not count as read.
        return data.decode("utf-8" if declared else "cp1252", errors="replace"), False
    # NUL characters mean the wrong encoding, so words would go unseen.
    return text, "\x00" not in text


def read(path: Path, limits: Limits) -> Iterator[Item]:
    if path.stat().st_size > limits.file_bytes:
        raise TooLarge
    data = path.read_bytes()
    named = re.search(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", data[:4096], re.IGNORECASE)
    markup, sound = decode(data, named.group(1).decode("ascii") if named else None)
    if not sound:
        yield Skipped(Part.BODY, Reason.DAMAGED)
    yield from read_html(markup)
