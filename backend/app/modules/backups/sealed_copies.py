"""Readable copies of sealed files that a plain folder backup still holds, and their removal.

Only this install's own folder at the chosen place is looked at, and only by the paths a sealed
file is known to have had. Nothing here decides to remove anything: the caller does, after the
owner's yes and after checking the sealed copy.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import settings
from app.modules.backups.earlier import EARLIER, SEALED_ORIGINALS
from app.services.hashing import compute_sha256, openable_path

OLD_PLACE, SET_ASIDE, EARLIER_VERSION = "old_place", "set_aside", "earlier"


@dataclass(frozen=True)
class Sealed:
    item_id: str
    original: Path  # where the file lay when it was sealed
    vault: Path  # its sealed copy, in <watched folder>/<vault folder>/
    plaintext_sha256: str
    ciphertext_sha256: str


@dataclass(frozen=True)
class Copy:
    at: str  # relative to this install's folder at the place, '/'-separated
    kind: str
    sha256: str
    size: int

    def same_content(self, sealed: Sealed) -> bool:
        return self.sha256 == sealed.plaintext_sha256


def _places(folders: Sequence[Mapping[str, Any]], path: Path) -> Iterator[tuple[str, Path]]:
    """Where a backup of these folders holds `path`: (its section and folder, the rest)."""
    for folder in folders:
        if not folder.get("slug"):
            continue
        try:
            rest = path.relative_to(folder["path"])
        except ValueError:
            continue
        yield f"{folder['section']}/{folder['slug']}", rest


def _open(path: Path) -> Path:
    return openable_path(path, always=True)


def _inside(own: Path, path: Path) -> bool:
    """A real file of this install's folder at the place: no link leads to it or out of it."""
    try:
        found = _open(path)
        return (
            not found.is_symlink()
            and found.is_file()
            and found.resolve().is_relative_to(_open(own).resolve())
        )
    except OSError:
        return False


def _copy(own: Path, path: Path, kind: str) -> Copy | None:
    if not _inside(own, path):
        return None
    sha = compute_sha256(_open(path))
    if sha is None:
        return None
    return Copy(path.relative_to(own).as_posix(), kind, sha, _open(path).stat().st_size)


def _listed(folder: Path) -> list[str]:
    try:
        return sorted(os.listdir(_open(folder)))
    except OSError:
        return []


def covered(folders: Sequence[Mapping[str, Any]], sealed: Sealed) -> bool:
    """Whether the folder the file lay in is one that is backed up now."""
    return next(_places(folders, sealed.original), None) is not None


def there_again(sealed: Sealed) -> bool:
    return os.path.lexists(_open(sealed.original))


def find(own: Path, folders: Sequence[Mapping[str, Any]], sealed: Sealed) -> list[Copy]:
    """The readable copies of one sealed file at the place.

    While a file is at the old path again, the copy at that place is left: the next backup would
    bring it back, and it may be wanted. An earlier version the backup set aside does not come
    back, so one with the sealed content is offered all the same; one with other content is
    offered only while nothing is there. Elsewhere only the sealed content counts.
    """
    found: dict[str, Copy] = {}

    def add(path: Path, kind: str, *, any_content: bool = False) -> None:
        copy = _copy(own, path, kind)
        if copy and (any_content or copy.same_content(sealed)):
            found.setdefault(copy.at, copy)

    again = there_again(sealed)
    for where, rest in _places(folders, sealed.original):
        if not again:
            add(own / where / rest, OLD_PLACE)
        for stamp in _listed(own / EARLIER):
            if stamp != "pending":
                add(own / EARLIER / stamp / where / rest, EARLIER_VERSION, any_content=not again)
    # The vault folder lies at the top of the watched folder, and so does the quarantine.
    aside = sealed.vault.parent.parent / settings.quarantine_dir_name / SEALED_ORIGINALS
    for where, rest in _places(folders, aside):
        for name in _listed(own / where / rest):
            if name.startswith(f"{sealed.item_id}_"):
                add(own / where / rest / name, SET_ASIDE)
    return sorted(found.values(), key=lambda c: c.at)


def sealed_copy_is_there(own: Path, folders: Sequence[Mapping[str, Any]], sealed: Sealed) -> bool:
    """Whether the backup holds the sealed copy as it was made."""
    return any(
        _inside(own, own / where / rest)
        and compute_sha256(_open(own / where / rest)) == sealed.ciphertext_sha256
        for where, rest in _places(folders, sealed.vault)
    )


def remove(own: Path, copy: Copy) -> None:
    """Delete one copy that was found just now. Raises OSError if it is not the same any more."""
    path = own / copy.at
    if not _inside(own, path) or compute_sha256(_open(path)) != copy.sha256:
        raise OSError("It changed since it was listed.")
    target = _open(path)
    mode = target.stat().st_mode
    if not mode & stat.S_IWRITE:  # robocopy keeps a read-only mark, which stops a delete
        os.chmod(target, mode | stat.S_IWRITE)
    target.unlink()  # a backup copy the owner said yes to, after the sealed copy was checked
