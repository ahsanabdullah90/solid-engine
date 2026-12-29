"""Plain text and code files: all of it, up to the limit.

Files that hold keys and passwords (.env and the like) are checked, never kept.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from app.services.readers import web
from app.services.readers.items import Item, Limits, Part, Reason, Segment, Skipped

# The same list as `extractors.TEXT_EXTENSIONS` (a test keeps them equal); web pages have
# their own reader.
SUFFIXES = frozenset(
    ".txt .md .markdown .rst .csv .tsv .json .yaml .yml .toml .ini .env .log .py .js .ts .tsx "
    ".jsx .css .sql .sh .ps1 .bat .go .rs .java .c .cpp .h".split()
)

_SECRET_SUFFIXES = frozenset({".env", ".pem", ".key", ".ppk"})
_SECRET_NAMES = frozenset({".env", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"})


def holds_secrets(path: Path) -> bool:
    name = path.name.lower()
    return (
        path.suffix.lower() in _SECRET_SUFFIXES or name in _SECRET_NAMES or name.startswith(".env.")
    )


def read(path: Path, limits: Limits) -> Iterator[Item]:
    most = limits.chars * 4  # no character is longer than four bytes
    with path.open("rb") as handle:
        data = handle.read(most + 1)
    whole = len(data) <= most
    text, sound = web.decode(data[:most], whole=whole)
    if not sound:
        yield Skipped(Part.BODY, Reason.DAMAGED)
    yield Segment(Part.BODY, text, keep=not holds_secrets(path))
    if not whole:
        yield Skipped(Part.BODY, Reason.CUT)
