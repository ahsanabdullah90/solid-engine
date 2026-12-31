"""What a file is, told by its first bytes, when that is not what its name says.

Only signatures that cannot be mistaken count: a file whose first bytes say nothing is left to
its reader. A file that is something else than its name says is never opened as what it claims.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

_HEAD = 1024
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif", ".gif"})
_OFFICE_SUFFIXES = frozenset({".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"})
_TEXT_SUFFIXES = frozenset(
    {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".html", ".htm", ".eml", ".xml"}
)
_WORDS = {
    "program": "a program",
    "pdf": "a PDF",
    "zip": "a ZIP or Office file",
    "old-office": "an older or locked Office file",
    "image": "a picture",
    "archive": "a packed archive",
}


def _kind(head: bytes) -> str | None:
    if head.startswith((b"MZ", b"\x7fELF")) and b"\x00" in head[:64]:
        return "program"
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "old-office"
    if head.startswith((b"\x89PNG\r\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
        return "image"
    if head.startswith((b"II*\x00", b"MM\x00*")) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    if head.startswith((b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c", b"\x1f\x8b\x08")):
        return "archive"
    return None


def is_not_a_picture(data: bytes) -> bool:
    """True when the first bytes say the file is something else than a picture."""
    return _kind(data[:_HEAD]) not in (None, "image")


# The main part of each kind of Office file, where every program puts it.
_OFFICE_KINDS = {
    ".doc": ("word/document.xml", "a Word file"),
    ".xls": ("xl/workbook.xml", "an Excel file"),
    ".ppt": ("ppt/presentation.xml", "a PowerPoint file"),
}


def _another_office_kind(path: Path) -> str | None:
    """The Office kind a package is, when that is not the one its name says."""
    try:
        with zipfile.ZipFile(path) as package:
            names = {name.lower() for name in package.namelist()}
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return None  # its reader says what is wrong with it
    own = _OFFICE_KINDS[path.suffix.lower()[:4]][0]
    if own in names:
        return None
    return next((words for part, words in _OFFICE_KINDS.values() if part in names), None)


def named_as(path: Path) -> str:
    """What a file's name says it is, in plain words."""
    suffix = path.suffix.lower()
    if suffix in _IMAGE_SUFFIXES:
        return "a picture"
    if suffix in _TEXT_SUFFIXES:
        return "a text file"
    return {
        ".pdf": "a PDF",
        ".zip": "a ZIP file",
        ".docx": "a Word file",
        ".docm": "a Word file",
        ".xlsx": "an Excel file",
        ".xlsm": "an Excel file",
        ".pptx": "a PowerPoint file",
        ".pptm": "a PowerPoint file",
    }.get(suffix, f"a {suffix} file")


def other_than_named(path: Path) -> str | None:
    """What the file is, in plain words, when its name says something else; else None.

    A file that cannot be opened gives None: its reader says what is wrong with it.
    """
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        expected = {"pdf"}
    elif suffix in _OFFICE_SUFFIXES:
        expected = {"zip", "old-office"}  # a locked Office file is the older kind
    elif suffix == ".zip":
        expected = {"zip"}
    elif suffix in _IMAGE_SUFFIXES:
        expected = {"image"}  # one kind of picture under another's name is common and harmless
    elif suffix in _TEXT_SUFFIXES:
        expected = set()
    else:
        return None
    try:
        with path.open("rb") as handle:
            head = handle.read(_HEAD)
    except OSError:
        return None
    found = _kind(head)
    if found == "zip" and suffix in _OFFICE_SUFFIXES:
        return _another_office_kind(path)
    if found is None or found in expected or (suffix == ".pdf" and b"%PDF-" in head):
        return None
    return _WORDS[found]
