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
    NO_MEMORY = "no_memory"  # the reader ran out of memory on it, three times
    CUT = "cut"
    TIMEOUT = "timeout"
    NO_READER = "no_reader"
    WRONG_TYPE = "wrong_type"  # the content is not what the name says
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
    read_by: str | None = None  # the text reader that read it from a page's picture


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
    ocr_pages: int = 20  # pages of one file read from their picture
    ocr_seconds: float = 150.0  # no further page is started after this long
    ocr_page_seconds: float = 30.0


class WrongKind(Exception):
    """An Office file of another kind than its name says."""


class TooLarge(Exception):
    """The file is bigger than the limits allow."""


class Locked(Exception):
    """The file needs a password."""


class Damaged(Exception):
    """The file, or a part of it, cannot be read safely."""
