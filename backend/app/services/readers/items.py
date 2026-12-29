"""What a file reader gives back: pieces of text, and what it had to leave out."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Part(StrEnum):
    BODY = "body"
    HEADER = "header"
    FOOTER = "footer"
    COMMENT = "comment"
    NOTE = "note"
    SHEET = "sheet"
    SLIDE = "slide"
    METADATA = "metadata"
    PICTURE = "picture"
    ATTACHMENT = "attachment"
    MACRO = "macro"


class Reason(StrEnum):
    PICTURE = "picture"
    ATTACHMENT = "attachment"
    MACROS = "macros"
    NEEDS_OCR = "needs_ocr"
    PASSWORD = "password"  # noqa: S105 - why a file was not read
    DAMAGED = "damaged"
    TOO_LARGE = "too_large"
    CUT = "cut"
    TIMEOUT = "timeout"
    NO_READER = "no_reader"
    EARLIER_VERSION = "earlier_version"  # a PDF that still holds what was there before


# Skipping these leaves none of the text that would be sent for sorting unread. A whole-file
# upload needs `complete`, which any skipped part denies.
TEXT_NOT_AFFECTED = frozenset(
    {Reason.PICTURE, Reason.ATTACHMENT, Reason.MACROS, Reason.EARLIER_VERSION}
)


@dataclass(frozen=True)
class Segment:
    part: Part
    text: str
    number: int | None = None  # which sheet or slide
    keep: bool = True  # False: checked for private content, never stored or sent
    continues: bool = False  # follows the segment before it with nothing in between


@dataclass(frozen=True)
class Skipped:
    part: Part
    reason: Reason
    number: int | None = None


Item = Segment | Skipped


@dataclass(frozen=True)
class Limits:
    unpacked_bytes: int = 200 * 1024 * 1024  # an Office file, all parts together
    part_bytes: int = 50 * 1024 * 1024  # one part of an Office file
    parts: int = 2_000
    file_bytes: int = 50 * 1024 * 1024  # an email or web page file
    pdf_bytes: int = 200 * 1024 * 1024  # scans make large files
    pages: int = 2_000
    chars: int = 2_000_000  # text read from one file


class TooLarge(Exception):
    """The file is bigger than the limits allow."""


class Locked(Exception):
    """The file needs a password."""


class Damaged(Exception):
    """The file, or a part of it, cannot be read safely."""
