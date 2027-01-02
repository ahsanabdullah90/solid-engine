"""A plain folder backup keeps what a new copy would replace.

Before robocopy or rsync runs, each backed-up file that the run would overwrite is moved to
`<install folder>/earlier/<run time>/<section>/<name>/<path>`. The app never deletes anything
there. A file whose new copy does not arrive goes back to its place. Each move is written down
on the backup drive before it happens, so this also works after a run that was cut.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.config import settings
from app.services import long_run
from app.services.hashing import compute_sha256, openable_path

logger = logging.getLogger("solid_engine.backup")

EARLIER = "earlier"
_PENDING = "pending"
COMMAND_LIMIT = 32_000  # about the longest command line Windows takes
_OFFLINE = 0x1000  # FILE_ATTRIBUTE_OFFLINE: robocopy /XA:O leaves these out


class NoRoom(OSError):
    def __init__(self, need: int, free: int) -> None:
        short = max(1, round((need - free) / 1024**2))
        super().__init__(
            f"Not enough room at the backup place: about {short} MB more is needed, because "
            "earlier versions are kept. Nothing was moved or copied."
        )


@dataclass
class Plan:
    """What must not be overwritten, and what cannot be kept and so is not copied."""

    changed: list[str] = field(default_factory=list)  # relative, '/'-separated
    left_files: list[str] = field(default_factory=list)
    left_folders: list[str] = field(default_factory=list)
    need: int = 0

    @property
    def left_out(self) -> list[str]:
        return sorted(self.left_files + self.left_folders)


def _identity(folder: str | Path) -> list[tuple[int, int]]:
    """(device, inode) of a folder, links followed; nothing where the drive gives no number."""
    try:
        found = os.stat(folder)
    except OSError:
        return []
    return [(found.st_dev, found.st_ino)] if found.st_ino else []


SEALED_ORIGINALS = "vault_originals"


def sealed_originals_pattern() -> str:
    """The same folder as a pattern for rsync and restic: it matches at any depth."""
    return f"{settings.quarantine_dir_name}/{SEALED_ORIGINALS}"


def holds_sealed_originals(folder: str | Path, name: str) -> bool:
    """Whether `folder/name` is where sealing puts the readable original. No backup takes it:
    the sealed copy is what is backed up. Never decided by the name `vault_originals` alone,
    which may be a folder of the owner's."""
    parent = os.path.basename(os.fspath(folder))
    return os.path.normcase(name) == SEALED_ORIGINALS and os.path.normcase(
        parent
    ) == os.path.normcase(settings.quarantine_dir_name)


def sealed_original_folders(src: Path, excluded: list[str]) -> list[str]:
    """Each such folder under `src`, relative and '/'-separated, for a tool that takes no pattern
    of two names (robocopy). Links are followed, as robocopy does."""
    names = {n.casefold() for n in excluded}
    seen = set(_identity(src))
    found: list[str] = []
    for folder, dirs, _ in os.walk(openable_path(src, always=True), followlinks=True):
        if long_run.closing():
            raise long_run.Ended(long_run.CLOSING)
        rel = Path(folder).relative_to(openable_path(src, always=True))
        keep = []
        for name in dirs:
            if name.casefold() in names:
                continue
            if holds_sealed_originals(folder, name):
                found.append((rel / name).as_posix())
                continue
            own_id = _identity(os.path.join(folder, name))
            if seen.intersection(own_id):
                continue
            seen.update(own_id)
            keep.append(name)
        dirs[:] = keep
    return found


def _walk(
    src: Path, dest: Path, plan: Plan, *, method: str, excluded: set[str], skipped: set[str]
) -> Iterator[tuple[str, os.stat_result]]:
    """The files the copy tool will look at. robocopy follows links, rsync -a does not."""
    follow = method == "robocopy"
    above: dict[str, frozenset[tuple[int, int]]] = {os.fspath(src): frozenset(_identity(src))}
    for folder, dirs, files in os.walk(src, followlinks=follow):
        # The look can read the whole backup: it stops when the app closes, as the copy does.
        if long_run.closing():
            raise long_run.Ended(long_run.CLOSING)
        rel = Path(folder).relative_to(src)
        parents = above.pop(folder, frozenset())
        keep = []
        for name in dirs:
            inner = (rel / name).as_posix()
            if name.casefold() in excluded or inner.casefold() in skipped:
                continue
            if holds_sealed_originals(folder, name):
                continue
            if (dest / inner).is_file():  # a file there, a folder here
                plan.left_folders.append(inner)
                continue
            child = os.path.join(folder, name)
            own_id = _identity(child)
            if follow and parents.intersection(own_id):  # a junction back to a parent
                plan.left_folders.append(inner)
                continue
            above[child] = parents.union(own_id)
            keep.append(name)
        dirs[:] = keep
        for name in files:
            if long_run.closing():
                raise long_run.Ended(long_run.CLOSING)
            path = Path(folder) / name
            try:
                if not follow and path.is_symlink():
                    continue
                found = path.stat()
            except OSError:
                continue  # the copy tool will say so
            if follow and getattr(found, "st_file_attributes", 0) & _OFFLINE:
                continue
            yield (rel / name).as_posix(), found


def _replaces(
    source: Path, made: os.stat_result, copy: Path, held: os.stat_result, method: str
) -> bool:
    """Whether the copy tool would put other content over `copy`."""
    if made.st_size != held.st_size:
        return True
    apart = abs(made.st_mtime - held.st_mtime)
    if apart == 0 and method == "robocopy":
        return False  # robocopy leaves a file of the same size and time alone
    # A touched file, or a stick's clock shifted by an hour, is not a new version.
    theirs, ours = compute_sha256(source), compute_sha256(copy)
    return theirs is None or theirs != ours


def look(src: Path, dest: Path, *, method: str, excluded: list[str], skipped: list[str]) -> Plan:
    src, dest = openable_path(src, always=True), openable_path(dest, always=True)
    plan = Plan()
    names = {n.casefold() for n in excluded}
    rels = {k.casefold() for k in skipped}
    for rel, made in _walk(src, dest, plan, method=method, excluded=names, skipped=rels):
        copy = dest / rel
        try:
            held = copy.stat()
        except FileNotFoundError:
            plan.need += made.st_size
            continue
        except OSError:
            plan.left_files.append(rel)
            continue
        if stat.S_ISDIR(held.st_mode):  # a folder there, a file here
            plan.left_files.append(rel)
        elif _replaces(src / rel, made, copy, held, method):
            plan.changed.append(rel)
            plan.need += made.st_size
    return plan


def _pending(own: Path, section: str, slug: str) -> Path:
    return openable_path(own / EARLIER / _PENDING / f"{section}--{slug}.jsonl", always=True)


def put_back(own: Path, section: str, slug: str) -> None:
    """Each file that was moved aside and has no new copy goes back to its place."""
    record = _pending(own, section, slug)
    try:
        lines = record.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    unsolved = []
    for line in lines:
        try:
            move = json.loads(line)
            place = openable_path(own / section / slug / move["at"], always=True)
            kept = openable_path(own / EARLIER / move["kept"], always=True)
        except (ValueError, KeyError, TypeError):
            continue  # a line cut in the middle: its file was not moved
        try:
            if not os.path.lexists(place) and kept.is_file():
                place.parent.mkdir(parents=True, exist_ok=True)
                os.rename(kept, place)  # nothing is there, so nothing is overwritten
        except OSError:
            logger.warning("A file kept in %s could not be put back yet.", EARLIER)
            unsolved.append(line)
    if unsolved:
        record.write_text("\n".join(unsolved) + "\n", encoding="utf-8")
    else:
        record.unlink()  # the app's own note of moves, not a backed-up file


def move_aside(own: Path, section: str, slug: str, plan: Plan) -> list[Path]:
    """Move what would be overwritten. What cannot be moved is left out of the copy."""
    if not plan.changed:
        return []
    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    record = _pending(own, section, slug)
    record.parent.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    with record.open("a", encoding="utf-8") as notes:
        for rel in plan.changed:
            kept_rel = f"{stamp}/{section}/{slug}/{rel}"
            kept = openable_path(own / EARLIER / kept_rel, always=True)
            number = 2
            while os.path.lexists(kept):
                kept_rel = f"{stamp}.{number}/{section}/{slug}/{rel}"
                kept = openable_path(own / EARLIER / kept_rel, always=True)
                number += 1
            # Written down first: after a cut, this is how the file finds its way back.
            notes.write(json.dumps({"at": rel, "kept": kept_rel}) + "\n")
            notes.flush()
            os.fsync(notes.fileno())
            try:
                kept.parent.mkdir(parents=True, exist_ok=True)
                os.rename(openable_path(own / section / slug / rel, always=True), kept)
                moved.append(kept)
            except OSError:
                plan.left_files.append(rel)
    return moved


def check_room(own: Path, plan: Plan) -> None:
    """Old and new versions both stay, so every new and changed file counts in full."""
    free = shutil.disk_usage(own).free
    if plan.need > free:
        raise NoRoom(plan.need, free)


def leave_out_args(method: str, src: Path, plan: Plan) -> list[str]:
    """What tells the copy tool not to touch what could not be kept."""
    if method == "robocopy":
        args: list[str] = []
        if plan.left_files:
            args += ["/XF", *[str(src / Path(k)) for k in plan.left_files]]
        if plan.left_folders:
            args += ["/XD", *[str(src / Path(k)) for k in plan.left_folders]]
        return args
    args = []
    for rel in plan.left_out:
        # rsync reads a backslash as an escape only in a pattern that has a wildcard.
        name = re.sub(r"([*?\[\\])", r"\\\1", rel) if any(c in rel for c in "*?[") else rel
        args += ["--exclude", f"/{name}"]
    return args
