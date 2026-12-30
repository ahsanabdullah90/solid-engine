"""Plain text and code files: all of it, up to the limit.

Files that hold keys and passwords (.env and the like) are checked, never kept.
"""

from __future__ import annotations

import re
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


_CODE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _decoded(text: str) -> str:
    plain = _CODE.sub(lambda found: chr(int(found[1], 16)), text)
    # Two codes make one letter outside the first plane; a lone half is left as a mark.
    return plain.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def read(path: Path, limits: Limits) -> Iterator[Item]:
    most = limits.chars * 4  # no character is longer than four bytes
    with path.open("rb") as handle:
        data = handle.read(most + 1)
    whole = len(data) <= most
    text, sound = web.decode(data[:most], whole=whole)
    if not sound:
        yield Skipped(Part.BODY, Reason.DAMAGED)
    yield Segment(Part.BODY, text, keep=not holds_secrets(path))
    if path.suffix.lower() == ".json" and "\\u" in text:
        # Written as codes, private words cannot be seen: they are checked decoded as well.
        yield Segment(Part.BODY, _decoded(text), keep=False)
    if not whole:
        yield Skipped(Part.BODY, Reason.CUT)
