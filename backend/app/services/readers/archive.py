"""ZIP files: the names inside, for search. Nothing is unpacked."""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from pathlib import Path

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

# The list of names at the end of the archive is read into memory as a whole. The archive
# itself may be any size.
NAME_LIST_BYTES = 50 * 1024 * 1024


def _name_list_bytes(path: Path) -> int:
    """The size of that list, from the end record, as `zipfile` itself reads it (ZIP64 too)."""
    with path.open("rb") as handle:
        record = zipfile._EndRecData(handle)  # type: ignore[attr-defined]
    return record[zipfile._ECD_SIZE] if record else 0  # type: ignore[attr-defined]


def read(path: Path, limits: Limits) -> Iterator[Item]:
    if _name_list_bytes(path) > NAME_LIST_BYTES:
        raise TooLarge
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        for entry in entries[: limits.parts]:
            yield Segment(Part.ATTACHMENT, entry.filename)
        if archive.comment:
            yield Segment(Part.METADATA, archive.comment.decode("utf-8", "replace"), keep=False)
        if any(entry.flag_bits & 0x1 for entry in entries):
            raise Locked
    # What the files hold is not read, so nothing of the archive counts as read for a send.
    yield Skipped(Part.ATTACHMENT, Reason.NO_READER)
    if len(entries) > limits.parts:
        yield Skipped(Part.ATTACHMENT, Reason.CUT)
