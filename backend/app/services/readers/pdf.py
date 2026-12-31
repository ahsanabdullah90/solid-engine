"""PDF files: each page's text, and what on a page could not be read.

A page with no text, or with a picture larger than a logo, is rendered and read by this
computer's text reader (`scan.py`); a page it cannot read, or is not sure of, counts as text
missing. A picture, read or not, keeps the file from counting as read in full: it can show
more than its words.
Notes, form values, bookmarks and properties are checked but not kept.

Known limit: words drawn as lines, as some CAD programs export them, are not seen when the page
also has real text.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pypdf import PageObject, PdfReader

from app.services.readers import scan
from app.services.readers.items import (
    Item,
    Limits,
    Locked,
    Part,
    Reason,
    Segment,
    Skipped,
    TooLarge,
)

# All the pictures on one page together, in pixels. Below this is a logo or a rule.
LOGO_PIXELS = 50_000
_MAX_DEPTH = 10
# What on a page puts something on the paper.
_PAINTS = re.compile(rb"(?:^|[\s\])>])(?:Tj|TJ|'|\"|Do|S|s|f|F|f\*|B|B\*|b|b\*|sh|BI)(?=\s|$)")
_INLINE_IMAGE = re.compile(rb"(?:^|\s)BI\s(.{0,500}?)\sID\s", re.DOTALL)
_DRAWN = re.compile(rb"/([^\s/\[\]<>()]+)\s+Do(?=\s|$)")


def _get(value: Any) -> Any:
    """What a reference points at."""
    return value.get_object() if hasattr(value, "get_object") else value


def _may_hold_an_earlier_version(data: bytes) -> bool:
    """A PDF saved by adding changes at its end keeps what was there before.

    Each save leaves an end mark. One made for fast web view has two without any change; its
    stated length then still is the length of the file.
    """
    marks = [found.end() for found in re.finditer(rb"%%EOF", data)]
    if not marks or data[marks[-1] :].strip(b"\x00\t\n\x0c\r "):
        return True
    if b"/Linearized" not in data[:1024]:
        return len(marks) != 1
    length = re.search(rb"/L\s+(\d+)", data[:1024])
    return len(marks) > 2 or length is None or int(length.group(1)) != len(data)


def _garbled(text: str) -> bool:
    """A font that does not say which letters it draws gives rubbish, not the words."""
    odd = sum(
        1
        for c in text
        if c == "\ufffd" or "\ue000" <= c <= "\uf8ff" or (c < " " and c not in "\t\n\r\f")
    )
    return odd > len(text) * 0.05


def _unescape(name: bytes) -> str:
    plain = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), name)
    return plain.decode("utf-8", errors="replace")


def _pixels(holder: Any, content: bytes, seen: set[int], depth: int = 0) -> int:
    """The pixels of every picture that `content` draws, through forms and patterns."""
    total = 0
    for block in _INLINE_IMAGE.findall(content):
        width = re.search(rb"/W(?:idth)?\s+(\d+)", block)
        height = re.search(rb"/H(?:eight)?\s+(\d+)", block)
        if width and height:
            total += int(width.group(1)) * int(height.group(1))
    resources = _get(holder.get("/Resources")) or {}
    drawn = {_unescape(name) for name in _DRAWN.findall(content)}
    for group in ("/XObject", "/Pattern"):
        for name, reference in (_get(resources.get(group)) or {}).items():
            # A page often lists pictures that only other pages draw.
            if group == "/XObject" and str(name)[1:] not in drawn:
                continue
            thing = _get(reference)
            if id(thing) in seen or depth > _MAX_DEPTH:
                continue
            seen.add(id(thing))
            if thing.get("/Subtype") == "/Image":
                total += int(_get(thing.get("/Width", 0))) * int(_get(thing.get("/Height", 0)))
            elif hasattr(thing, "get_data"):
                total += _pixels(thing, thing.get_data(), seen, depth + 1)
    return total


def _words(*values: Any) -> str:
    return "\n".join(str(_get(v)) for v in values if v not in (None, ""))


def _new_lines(read: str, text: str) -> str:
    """What the picture says that the page's own text does not."""
    known = {" ".join(line.split()) for line in text.splitlines()}
    return "\n".join(line for line in read.splitlines() if " ".join(line.split()) not in known)


def _page(page: PageObject, number: int, scans: scan.Pages) -> Iterator[Item]:
    text = page.extract_text() or ""
    if text.strip():
        yield Segment(Part.BODY, text, number)
    contents = page.get_contents()
    content = contents.get_data() if contents is not None else b""
    pixels = _pixels(page, content, set())
    large = pixels > LOGO_PIXELS
    # The "Do" that draws a small picture is not a sign of missing text by itself.
    painted = _PAINTS.search(_DRAWN.sub(b"", content) if pixels else content)
    unread = large or _garbled(text) or (not text.strip() and bool(painted))
    if not unread:
        if pixels:  # even a small picture can show a number: the file is not read in full
            yield Skipped(Part.PICTURE, Reason.PICTURE, number)
        return
    read = scans.read(number)
    missing = Part.PICTURE if large else Part.BODY
    # A page read from its picture is never read in full: a signature, a stamp, a face.
    if (pixels and not large) or (read is not None and read.sure):
        yield Skipped(Part.PICTURE, Reason.PICTURE, number)
    if read is not None and read.text:
        yield Segment(
            Part.BODY,
            _new_lines(read.text, text),
            number,
            keep=read.words,
            read_by=scans.engine_name if read.words else None,
        )
    if read is None or not read.sure:
        yield Skipped(missing, Reason.NEEDS_OCR, number)


def _notes(page: PageObject, number: int) -> Iterator[Item]:
    """Notes and links laid over a page."""
    for reference in _get(page.get("/Annots")) or []:
        note = _get(reference)
        kind = note.get("/Subtype")
        action = _get(note.get("/A")) or {}
        words = _words(
            *(note.get(key) for key in ("/Contents", "/T", "/Subj", "/RC", "/V", "/DV", "/TU")),
            action.get("/URI"),
            action.get("/JS"),
        )
        if words:
            yield Segment(Part.COMMENT, words, number, keep=False)
        if kind == "/FileAttachment":
            yield Skipped(Part.ATTACHMENT, Reason.ATTACHMENT, number)
        elif kind in ("/Screen", "/Movie", "/Sound", "/RichMedia", "/3D"):
            yield Skipped(Part.ATTACHMENT, Reason.ATTACHMENT, number)
        elif kind == "/Ink":
            yield Skipped(Part.PICTURE, Reason.PICTURE, number)
        appearance = _get((_get(note.get("/AP")) or {}).get("/N"))
        if hasattr(appearance, "get_data"):  # a stamp can be a picture
            if _pixels(appearance, appearance.get_data(), set()) > LOGO_PIXELS:
                yield Skipped(Part.PICTURE, Reason.NEEDS_OCR, number)


def _about(reader: PdfReader) -> Iterator[Item]:
    """What the file says beside its pages: checked, never kept."""
    found: list[str] = []
    for key, value in (reader.metadata or {}).items():
        found.append(_words(key, value))
    xmp = reader.root_object.get("/Metadata")
    if xmp is not None:
        found.append(_get(xmp).get_data().decode("utf-8", errors="replace"))
    for field in (reader.get_fields() or {}).values():
        found.append(_words(*(field.get(key) for key in ("/T", "/TU", "/V", "/DV", "/Opt"))))
    pending: list[Any] = list(reader.outline)
    while pending:  # bookmarks, nested as deep as they go
        entry = pending.pop()
        if isinstance(entry, list):
            pending += entry
        else:
            found.append(str(entry.title))
    names = list(reader.attachments)
    found += names
    words = "\n".join(filter(None, found))
    if words:
        yield Segment(Part.METADATA, words, keep=False)
    if names:
        yield Skipped(Part.ATTACHMENT, Reason.ATTACHMENT)
    scripts = _get((_get(reader.root_object.get("/Names")) or {}).get("/JavaScript"))
    opening = _get(reader.root_object.get("/OpenAction"))
    if scripts or (isinstance(opening, dict) and opening.get("/S") == "/JavaScript"):
        yield Skipped(Part.MACRO, Reason.MACROS)


def read(path: Path, limits: Limits) -> Iterator[Item]:
    if path.stat().st_size > limits.pdf_bytes:
        raise TooLarge
    data = path.read_bytes()
    reader = PdfReader(io.BytesIO(data))
    # Many files are only protected against changes and open with no password.
    if reader.is_encrypted and not reader.decrypt(""):
        raise Locked
    if _may_hold_an_earlier_version(data):
        yield Skipped(Part.METADATA, Reason.EARLIER_VERSION)
    try:
        yield from _about(reader)
    except Exception:  # a broken bookmark or field must not stop the pages being read
        yield Skipped(Part.METADATA, Reason.DAMAGED)
    scans = scan.Pages(data, limits)
    try:
        for number, page in enumerate(reader.pages, start=1):
            if number > limits.pages:
                yield Skipped(Part.BODY, Reason.CUT)
                return
            try:
                yield from _page(page, number, scans)
                yield from _notes(page, number)
            except MemoryError:
                raise
            except Exception:
                yield Skipped(Part.BODY, Reason.DAMAGED, number)
    finally:
        scans.close()
