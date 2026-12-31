"""Made-up files that keep changing, for a long endurance run of Solid Engine.

Safety rules:
- ``run`` starts only in an empty folder, or goes on in one that its own ledger belongs to.
- A file is removed, renamed or rewritten only if the ledger names it and its SHA-256 still matches.
- A link is never followed.
- Every change is written to the ledger before it is made (planned) and after it (done).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

MARKER = ".made-up-load.json"
TEMP_NAME = re.compile(r"\.madeup-[0-9a-f]{16}\.tmp")
APP_PREFIX = ".solid"
SUBFOLDERS = ("letters", "notes", "reports", "notes/older", "reports/drafts")
SYLLABLES = ("ba", "do", "ki", "lu", "me", "na", "po", "ru", "sa", "ti", "vo", "zem")
URDU = ("\u06a9\u062a\u0627\u0628", "\u062e\u0637", "\u067e\u0627\u0646\u06cc")
KINDS = ("add", "rename", "move", "rewrite", "remove")
# Windows refuses to rename or remove a file while another program has it open.
TRIES = 5
RETRY_SECONDS = 1.0


class LoadError(Exception):
    """A plain-language reason the program cannot go ahead."""


@dataclass
class History:
    run: str
    state: dict[str, str] = field(default_factory=dict)
    step: int = 0
    pending: dict[str, Any] | None = None


@dataclass
class Findings:
    expected: int
    found: int
    missing: list[str]
    changed: list[str]
    unexpected: list[str]

    @property
    def faults(self) -> int:
        return len(self.missing) + len(self.changed) + len(self.unexpected)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _digest(path: Path) -> str | None:
    """SHA-256 of a plain file, None if nothing is there, "" for a link or anything else."""
    if _is_link(path):
        return ""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        return ""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _append(ledger: Path, entry: dict[str, Any]) -> None:
    with ledger.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _write_temp(folder: Path, data: bytes) -> Path:
    temp = folder / f".madeup-{secrets.token_hex(8)}.tmp"
    with temp.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return temp


def _apply(state: dict[str, str], entry: dict[str, Any]) -> None:
    if entry["kind"] == "remove":
        state.pop(entry["path"], None)
        return
    if entry["from"]:
        state.pop(entry["from"], None)
    state[entry["path"]] = entry["sha256"]


def _safe_name(rel: object) -> bool:
    """A relative path that cannot lead out of the folder or into the app's own files."""
    if not isinstance(rel, str) or "\\" in rel or ":" in rel:
        return False
    return all(p not in ("", ".", "..") and not p.startswith(APP_PREFIX) for p in rel.split("/"))


def read_ledger(ledger: Path) -> History:
    try:
        data = ledger.read_bytes()
    except OSError as exc:
        raise LoadError(f"The ledger cannot be read ({type(exc).__name__}).") from exc
    # A last line without its end was cut off while being written, so it does not count.
    lines = data.split(b"\n")[:-1]
    if not lines:
        raise LoadError("The ledger holds no complete line.")
    damaged = "The ledger is damaged or is not one of this program's."
    try:
        entries = [json.loads(line) for line in lines]
        if entries[0]["kind"] != "start":
            raise LoadError(damaged)
        history = History(str(entries[0]["run"]))
        for entry in entries[1:]:
            state, pending = entry["state"], history.pending
            if state == "planned" and pending is None:
                earlier = entry["from"]
                if entry["kind"] not in KINDS or not _safe_name(entry["path"]):
                    raise LoadError(damaged)
                if earlier is not None and not _safe_name(earlier):
                    raise LoadError(damaged)
                history.pending = entry
            elif state in ("done", "dropped") and pending and pending["n"] == entry["n"]:
                if state == "done":
                    _apply(history.state, pending)
                history.pending = None
            else:
                raise LoadError(damaged)
            history.step = int(entry["n"])
    except (ValueError, KeyError, TypeError) as exc:
        raise LoadError(damaged) from exc
    return history


def _word(rng: random.Random) -> str:
    return "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 3)))


def _content(rng: random.Random, step: int) -> bytes:
    size = rng.randint(1024, 20 * 1024)
    parts = [f"made-up file {step}\n"]
    length = len(parts[0])
    while length < size:
        part = _word(rng) + rng.choice((" ", " ", " ", "\n"))
        parts.append(part)
        length += len(part)
    return "".join(parts)[:size].encode()


@dataclass
class Load:
    folder: Path
    ledger: Path
    seed: int
    files: int
    state: dict[str, str]
    step: int
    pause: Callable[[float], None]
    report: Callable[[str, str], None]
    done: int = 0
    left_alone: dict[str, str] = field(default_factory=dict)

    def _rng(self) -> random.Random:
        # One generator for each step, so a run that goes on after a cut picks the same way.
        return random.Random(f"{self.seed}:{self.step}")  # noqa: S311 - made-up data, not a secret

    def _leave(self, rel: str, why: str) -> None:
        if rel not in self.left_alone:
            self.left_alone[rel] = why
            self.report(rel, why)

    def _folders_ok(self, rel: str) -> bool:
        current = self.folder
        for part in rel.split("/")[:-1]:
            current = current / part
            if _is_link(current) or (current.exists() and not current.is_dir()):
                return False
        return True

    def _look(self, rel: str) -> str | None:
        return _digest(self.folder / rel) if self._folders_ok(rel) else ""

    def _unchanged(self, rel: str) -> bool:
        try:
            same = self._look(rel) == self.state[rel]
        except OSError:
            same = False
        if not same:
            self._leave(rel, "changed, gone or unreadable")
        return same

    def _record(self, state: str, entry: dict[str, Any]) -> None:
        _append(self.ledger, {"state": state, "time": _now(), **entry})

    def settle(self, pending: dict[str, Any]) -> None:
        """Close a change that an earlier run planned but did not finish."""
        entry = {key: pending[key] for key in ("n", "kind", "path", "from", "sha256")}
        after = dict(self.state)
        _apply(after, entry)
        paths = [p for p in (entry["path"], entry["from"]) if p]
        if all(self._look(p) == after.get(p) for p in paths):
            self._record("done", entry)
            self.state = after
            return
        self._record("dropped", entry)
        if not all(self._look(p) == self.state.get(p) for p in paths):
            self._leave(entry["path"], "not as before or after the change that was cut off")

    def _name(self, rng: random.Random) -> str:
        first, second = _word(rng), _word(rng)
        # One name in twenty of each special sort.
        sort = self.step % 20
        if sort == 1:
            return f"{rng.choice(URDU)} {first}-{self.step}.txt"
        if sort == 2:
            return f"{first} & {second}-{self.step}.txt"
        if sort == 3:
            return f"{first}, {second}-{self.step}.txt"
        if sort == 4:
            return f"{first}.{second}.{self.step}.txt"
        return f"{first}-{second}-{self.step}.txt"

    def _pick(self, rng: random.Random) -> str | None:
        candidates = sorted(self.state)
        while candidates:
            rel = candidates.pop(rng.randrange(len(candidates)))
            if self._unchanged(rel):
                return rel
        return None

    def _carry_out(
        self, kind: str, path: str, *, earlier: str | None = None, data: bytes | None = None
    ) -> None:
        old = earlier or (None if kind == "add" else path)  # the file of ours that is touched
        new = path if kind in ("add", "rename", "move") else None  # the name that must be free
        if not self._folders_ok(path) or (new and os.path.lexists(self.folder / new)):
            self._leave(path, "something else is in the way")
            return
        if kind == "remove":
            sha256 = None
        elif data is None:
            sha256 = self.state[old or path]
        else:
            sha256 = hashlib.sha256(data).hexdigest()
        entry = {"n": self.step, "kind": kind, "path": path, "from": earlier, "sha256": sha256}
        self._record("planned", entry)
        target = self.folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        source = self.folder / (old or path) if data is None else _write_temp(target.parent, data)
        for attempt in range(TRIES):
            # Looked at again before every try: the file may have changed during a pause.
            if old and not self._unchanged(old):
                break
            if new and os.path.lexists(self.folder / new):
                self._leave(new, "something else is in the way")
                break
            try:
                if kind == "remove":
                    target.unlink()  # our own made-up file, still as the ledger says
                else:
                    os.replace(source, target)
            except OSError as exc:
                if attempt == TRIES - 1:
                    self._leave(old or path, f"could not be changed ({type(exc).__name__})")
                else:
                    self.pause(RETRY_SECONDS)
                continue
            self._record("done", entry)
            _apply(self.state, entry)
            self.done += 1
            return
        self._record("dropped", entry)

    def _add(self, rng: random.Random) -> None:
        path = f"{rng.choice(SUBFOLDERS)}/{self._name(rng)}"
        self._carry_out("add", path, data=_content(rng, self.step))

    def add_one(self) -> None:
        self.step += 1
        self._add(self._rng())

    def change(self) -> None:
        self.step += 1
        rng = self._rng()
        kinds = ["rename", "move", "rewrite"]
        if len(self.state) < 2 * self.files:
            kinds.append("add")
        if len(self.state) > (self.files + 1) // 2:
            kinds.append("remove")
        kind = rng.choice(kinds)
        if kind == "add":
            self._add(rng)
            return
        old = self._pick(rng)
        if old is None:
            return
        folder, _, name = old.rpartition("/")
        if kind == "rename":
            self._carry_out(kind, f"{folder}/{self._name(rng)}", earlier=old)
        elif kind == "move":
            other = rng.choice([f for f in SUBFOLDERS if f != folder])
            self._carry_out(kind, f"{other}/{name}", earlier=old)
        elif kind == "rewrite":
            self._carry_out(kind, old, data=_content(rng, self.step))
        else:
            self._carry_out(kind, old)


def check_run_folder(folder: Path, ledger: Path) -> tuple[Path, Path]:
    """Resolve both paths and refuse unsafe places."""
    folder, ledger = folder.expanduser(), ledger.expanduser()
    if _is_link(folder) or _is_link(ledger):
        raise LoadError("The folder and the ledger must not be links.")
    root, book = folder.resolve(), ledger.resolve()
    if root.parent == root:
        raise LoadError("The folder is a drive root. Pick an empty folder.")
    if root == Path.home().resolve():
        raise LoadError("The folder is your home folder. Pick an empty folder.")
    if root.is_relative_to(REPO_ROOT) or REPO_ROOT.is_relative_to(root):
        raise LoadError("The folder contains or lies inside the repository.")
    if book.is_relative_to(root):
        raise LoadError("The ledger must lie outside the folder.")
    if root.exists() and not root.is_dir():
        raise LoadError("The folder path is a file, not a folder.")
    return root, book


def _marker_run(marker: Path) -> str | None:
    if _is_link(marker) or not marker.is_file():
        return None
    try:
        return str(json.loads(marker.read_bytes())["run"])
    except (ValueError, KeyError, TypeError):
        return None


def _open_run(root: Path, book: Path, seed: int, files: int) -> History:
    """Start a new ledger in an empty folder, or take up the one that belongs to the folder."""
    root.mkdir(parents=True, exist_ok=True)
    marker = root / MARKER
    if all(name.startswith(APP_PREFIX) for name in os.listdir(root)):
        if book.exists() and book.stat().st_size:
            raise LoadError("The ledger is already in use. Pick a new ledger file.")
        run = secrets.token_hex(16)
        book.parent.mkdir(parents=True, exist_ok=True)
        _append(book, {"kind": "start", "time": _now(), "run": run, "seed": seed, "files": files})
        os.replace(_write_temp(root, json.dumps({"run": run}).encode()), marker)
        return History(run)
    owner = _marker_run(marker)
    history = read_ledger(book) if owner and book.is_file() else None
    if history is None or history.run != owner:
        raise LoadError("The folder is not empty and this ledger does not belong to it.")
    data = book.read_bytes()
    if not data.endswith(b"\n"):
        os.truncate(book, data.rfind(b"\n") + 1)  # drop the cut-off line before writing on
    return history


def run_load(
    folder: Path,
    ledger: Path,
    *,
    minutes: float,
    seed: int,
    files: int = 200,
    every: float = 5.0,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
    report: Callable[[str, str], None],
) -> Load:
    if files < 1 or every <= 0 or minutes < 0:
        raise LoadError("--files must be 1 or more, --every above 0 and --minutes 0 or more.")
    root, book = check_run_folder(folder, ledger)
    history = _open_run(root, book, seed, files)
    load = Load(root, book, seed, files, history.state, history.step, pause, report)
    if history.pending:
        load.settle(history.pending)
    end = clock() + minutes * 60
    while load.step < files:
        load.add_one()
    while clock() + every <= end:
        pause(every)
        load.change()
    return load


def _scan(root: Path) -> dict[str, str]:
    """Every file below the folder with its SHA-256, without the app's and our own extras."""

    def fail(error: OSError) -> None:
        raise error

    found: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root, onerror=fail):
        here = Path(dirpath)
        links = [d for d in dirnames if _is_link(here / d)]
        dirnames[:] = [d for d in dirnames if d not in links and not d.startswith(APP_PREFIX)]
        for name in filenames + links:
            path = here / name
            rel = path.relative_to(root).as_posix()
            if name.startswith(APP_PREFIX) or rel == MARKER:
                continue
            if TEMP_NAME.fullmatch(name) and not _is_link(path):
                continue
            digest = _digest(path)
            if digest is not None:
                found[rel] = digest
    return found


def _compare(expected: dict[str, str], actual: dict[str, str]) -> Findings:
    return Findings(
        expected=len(expected),
        found=len(actual),
        missing=sorted(expected.keys() - actual.keys()),
        changed=sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p]),
        unexpected=sorted(actual.keys() - expected.keys()),
    )


def check(folder: Path, ledger: Path) -> Findings:
    """Compare the folder with what the ledger says must be there."""
    folder, ledger = folder.expanduser(), ledger.expanduser()
    if _is_link(folder) or not folder.is_dir():
        raise LoadError("The folder does not exist or is a link.")
    if ledger.resolve().is_relative_to(folder.resolve()):
        raise LoadError("The ledger must lie outside the folder.")
    history = read_ledger(ledger)
    actual = _scan(folder.resolve())
    findings = _compare(history.state, actual)
    if history.pending:
        # The last change may or may not have happened: the closer of the two states counts.
        after = dict(history.state)
        _apply(after, history.pending)
        other = _compare(after, actual)
        if other.faults < findings.faults:
            findings = other
    return findings
