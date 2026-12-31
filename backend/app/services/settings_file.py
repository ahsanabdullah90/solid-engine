"""This computer's setup as one file, to carry to another computer.

Projects, categories and watched folders are named, never numbered, and no full path is written.
The file is not encrypted and holds names from the person's work, so it is written by the app
into a folder that nothing uploads and nothing watches. Keys, passwords, file names, contents
and accounts are never in it: only the fields built here are written, and a written value that
looks like a full path, a key or a private number is left out and named.
"""

from __future__ import annotations

import json
import os
import platform
import re
import uuid
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Category, Project, WatchedRoot
from app.db.models_system import AppSetting
from app.services.folder_guard import DATA_HOME, PROGRAM_ROOT, data_root
from app.services.incidents import redact_for_sharing
from app.services.privacy import private_targets
from app.services.runtime_settings import get_runtime_value
from app.services.similar_names import DIFFERENT_KEY
from app.services.storage_places import cloud_folder_name, is_inside, is_network_path
from app.services.workload import load_settings

FORMAT = 1
MAX_FILE = 1_000_000  # bytes; the reading side refuses a larger one
# What the reading side takes. The writing side leaves out, and names, what is over one.
MAX_CATEGORIES = MAX_PROJECTS = MAX_RULES = 500
MAX_FOLDERS = MAX_PER_FOLDER = MAX_WORD = 200
MAX_KEYWORDS = 100
MAX_DEPTH = 10
MAX_PAIRS = 2000
MAX_CATEGORY_TEXT = 2000
MAX_PROJECT_TEXT = 5000
MAX_TEMPLATE = 500
MAX_INSIDE = 1000
MAX_PATTERN = 300
OVER = "It is longer, or there are more, than a settings file takes."
# "password: ..." and the like: the word alone is fine as a name, a value written after it is not.
_WRITTEN_SECRET = re.compile(
    r"(?i)(password|passwd|pwd|passphrase|passcode|pin|secret|token|recovery.?key)\s*[:=]\s*\S"
)
# Any full path, also one the sharing redaction does not know: a drive, a server share, or a
# "/a/..." or "~/..." that starts a word. "a / b", "and/or" and "**/name/" are not paths.
_FULL_PATH = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\\w|(?:^|(?<=[\s'\"(=,;]))(?:~|/[^/\s*?]+)/[^\s]"
)
Note = dict[str, str]


class CannotWrite(ValueError):
    """The place or the file cannot be used; the message is shown to the person as is."""


def unsafe(text: str) -> bool:
    """True for a full path, a key, a password that is written out, or a private number."""
    return (
        redact_for_sharing(text) != text
        or bool(_FULL_PATH.search(text))
        or bool(_WRITTEN_SECRET.search(text))
    )


WHY = "It looks like it holds a full path, a password, a key or a private number."


def _place(path: str, roots: list[WatchedRoot]) -> dict[str, str] | None:
    folder = Path(path)
    if ".." in folder.parts:
        return None
    for root in sorted(roots, key=lambda r: len(r.root_path), reverse=True):
        if folder.is_relative_to(root.root_path):
            inside = folder.relative_to(root.root_path).as_posix()
            return {"watched_folder": root.name, "inside": "" if inside == "." else inside}
    return None


def _category_paths(categories: list[Category]) -> dict[uuid.UUID, list[str]]:
    by_id = {c.id: c for c in categories}
    paths = {}
    for category in categories:
        path: list[str] = []
        at: Category | None = category
        seen: set[uuid.UUID] = set()
        while at is not None and at.id not in seen:
            seen.add(at.id)
            path.insert(0, at.name)
            at = by_id.get(at.parent_id) if at.parent_id else None
        paths[category.id] = path
    return paths


class _Writer:
    def __init__(self) -> None:
        self.left_out: list[Note] = []

    def leave_out(self, what: str, reason: str = WHY) -> None:
        self.left_out.append({"name": what, "reason": reason})

    def text(self, value: str | None, what: str, most: int) -> str | None:
        if value and (unsafe(value) or len(value) > most):
            self.leave_out(what, OVER if len(value) > most else WHY)
            return None
        return value

    def texts(self, values: list[str] | None, what: str, most: int, longest: int) -> list[str]:
        safe = [v for v in values or [] if not unsafe(v)]
        if len(safe) != len(values or []):
            self.leave_out(what)
        kept = [v for v in safe if len(v) <= longest]
        if len(kept) != len(safe):
            self.leave_out(what, OVER)
        return self.first(kept, most, what)

    def first(self, entries: list[Any], most: int, what: str) -> list[Any]:
        if len(entries) > most:
            self.leave_out(f"{what}: {len(entries) - most} more", OVER)
        return entries[:most]


async def build(db: AsyncSession, rules: list[dict[str, Any]]) -> tuple[dict[str, Any], list[Note]]:
    """The file's content and what was left out. `rules` are as a rules file writes them."""
    out = _Writer()
    roots = list((await db.scalars(select(WatchedRoot).order_by(WatchedRoot.name))).all())
    projects = list((await db.scalars(select(Project).order_by(Project.name))).all())
    categories = list((await db.scalars(select(Category).order_by(Category.name))).all())
    private = await private_targets(db)
    paths = _category_paths(categories)

    written_categories = []
    for category in categories:
        path = paths[category.id]
        label = f'Category "{" / ".join(path)}"'
        if any(unsafe(name) for name in path):
            out.leave_out(label)
            continue
        if len(path) > MAX_DEPTH:
            out.leave_out(label, OVER)
            continue
        written_categories.append(
            {
                "path": path,
                "description": out.text(
                    category.description, f"{label}: description", MAX_CATEGORY_TEXT
                ),
                "sensitive": category.is_sensitive,
                # It must arrive as private as it is here, or not at all.
                "private": category.is_sensitive or category.id in private,
            }
        )

    written_projects = []
    for project in projects:
        label = f'Project "{project.name}"'
        if unsafe(project.name):
            out.leave_out(label)
            continue
        folder = None
        if project.canonical_folder:
            folder = _place(project.canonical_folder, roots)
            if folder is None:
                out.leave_out(f"{label}: folder", "It is not inside a watched folder.")
            elif unsafe(folder["inside"]) or unsafe(folder["watched_folder"]):
                out.leave_out(f"{label}: folder")
                folder = None
            elif len(folder["inside"]) > MAX_INSIDE:
                out.leave_out(f"{label}: folder", OVER)
                folder = None
        written_projects.append(
            {
                "name": project.name,
                "status": project.status.value,
                "description": out.text(
                    project.description, f"{label}: description", MAX_PROJECT_TEXT
                ),
                "keywords": out.texts(
                    project.keywords, f"{label}: a keyword", MAX_KEYWORDS, MAX_WORD
                ),
                "folder": folder,
                "folder_template": out.text(
                    project.folder_template, f"{label}: folder template", MAX_TEMPLATE
                ),
                "name_template": out.text(
                    project.name_template, f"{label}: name template", MAX_TEMPLATE
                ),
                "private": project.id in private,
            }
        )

    folders = []
    named = Counter(root.name for root in roots)
    for root in roots:
        label = f'Watched folder "{root.name}"'
        if unsafe(root.name):
            out.leave_out(label)
            continue
        if named[root.name] > 1:
            out.leave_out(label, "Two watched folders have this name.")
            continue
        levels = {k: v for k, v in (root.folder_levels or {}).items() if not unsafe(k)}
        if len(levels) != len(root.folder_levels or {}):
            out.leave_out(f"{label}: a folder's reading level")
        levels = dict(out.first(list(levels.items()), MAX_PER_FOLDER, f"{label}: reading levels"))
        folders.append(
            {
                "name": root.name,
                "private": root.local_only,
                "intake": root.is_intake,
                "project_container": root.is_project_container,
                "level": root.processing_level,
                "folder_levels": levels,
                "ignore": out.texts(
                    root.ignore_globs, f"{label}: an ignore pattern", MAX_PER_FOLDER, MAX_PATTERN
                ),
            }
        )

    kept_rules = []
    for rule in rules:
        values = [rule.get("name"), rule.get("filename_glob"), rule.get("ext")]
        values += rule.get("words", []) + rule.get("target", [])
        for place in (rule.get("folder"), rule.get("move_to")):
            values += [place["watched_folder"], place["inside"]] if place else []
        if any(unsafe(v) for v in values if v):
            out.leave_out(f'Rule "{rule.get("name")}"')
        else:
            kept_rules.append(rule)

    workload = await load_settings(db)
    content = {
        "solid_engine_settings": FORMAT,
        "written": date.today().isoformat(),
        "categories": out.first(written_categories, MAX_CATEGORIES, "Categories"),
        "projects": out.first(written_projects, MAX_PROJECTS, "Projects"),
        "rules": {"solid_engine_rules": 1, "rules": out.first(kept_rules, MAX_RULES, "Rules")},
        "folders": out.first(folders, MAX_FOLDERS, "Watched folders"),
        "preferences": {
            "approval_mode": workload.approval_mode,
            "work_schedule": workload.schedule,
            "daily_api_spend_cap_usd": await get_runtime_value(db, "daily_api_spend_cap_usd"),
            "private_categories_stay_local": await get_runtime_value(
                db, "private_categories_stay_local"
            ),
        },
        "different_names": out.first(
            await _different(db, projects, paths), MAX_PAIRS, '"These are different" answers'
        ),
    }
    return content, out.left_out


async def _different(
    db: AsyncSession, projects: list[Project], categories: dict[uuid.UUID, list[str]]
) -> list[dict[str, Any]]:
    """The "These are different" answers, by name."""
    names = {str(p.id): ("project", [p.name]) for p in projects}
    names |= {str(k): ("category", path) for k, path in categories.items()}
    pairs = await db.scalar(select(AppSetting.value).where(AppSetting.key == DIFFERENT_KEY)) or []
    written = []
    for a, b in pairs:
        first, second = names.get(a), names.get(b)
        if first is None or second is None or any(unsafe(n) for n in first[1] + second[1]):
            continue
        if max(len(first[1]), len(second[1])) > MAX_DEPTH:
            continue
        written.append({"kind": first[0], "a": first[1], "b": second[1]})
    return written


def check_place(raw: str, watched: list[WatchedRoot]) -> Path:
    """The folder to write into, or CannotWrite with why not."""
    value = (raw or "").strip().strip('"')
    path = Path(value).expanduser()
    if not value or not path.is_absolute():
        raise CannotWrite("Use the full folder path, for example D:\\Solid Engine settings.")
    if is_network_path(path):
        raise CannotWrite("That folder is on another computer. Choose a drive of this one.")
    if not path.is_dir():
        raise CannotWrite("That folder does not exist. Create it first, then try again.")
    folder = path.resolve()
    if is_network_path(folder):
        raise CannotWrite("That folder is on another computer. Choose a drive of this one.")
    if drive := cloud_folder_name(folder):
        raise CannotWrite(f"{drive} uploads that folder, and the file is not encrypted.")
    if any(is_inside(folder, place) for place in (PROGRAM_ROOT, DATA_HOME, data_root())):
        raise CannotWrite("Choose a folder outside Solid Engine's own folders.")
    for root in watched:
        if is_inside(folder, Path(root.root_path)):
            raise CannotWrite(f"That folder is inside the watched folder '{root.name}'.")
    return folder


def pc_name() -> str:
    return re.sub(r"[^A-Za-z0-9-]+", "-", platform.node())[:40].strip("-") or "pc"


def write(folder: Path, content: dict[str, Any]) -> Path:
    """A new file in `folder`. Nothing that is there is overwritten."""
    data = json.dumps(content, indent=2, ensure_ascii=False).encode()
    if len(data) > MAX_FILE:
        raise CannotWrite("Your setup is too large for one settings file (over 1 MB).")
    stem = f"solid-engine-settings-{pc_name()}-{content['written']}"
    part = new_part(folder, stem, ".json")
    try:
        _write_whole(part, data)
        return keep(part, folder, stem, ".json")
    except OSError as exc:
        raise could_not_write(exc) from exc
    finally:
        part.unlink(missing_ok=True)  # our own half or spare file, never anyone else's


def new_part(folder: Path, stem: str, suffix: str) -> Path:
    """The name a file is written under first: a full or pulled drive never leaves a half
    file that looks like a good one."""
    return folder / f"{stem}-{uuid.uuid4().hex}{suffix}.part"


def keep(part: Path, folder: Path, stem: str, suffix: str) -> Path:
    """Give a fully written part its name, never one that is taken."""
    for number in range(1, 100):
        path = folder / (f"{stem}{suffix}" if number == 1 else f"{stem}-{number}{suffix}")
        try:
            path.open("xb").close()  # the name is ours, so nothing else is replaced
        except FileExistsError:
            continue
        try:
            os.replace(part, path)
        except OSError:
            path.unlink(missing_ok=True)  # our own empty file
            raise
        return path
    raise CannotWrite("That folder already holds too many of these files. Choose another.")


def could_not_write(exc: OSError) -> CannotWrite:
    return CannotWrite(f"The file could not be written ({exc.strerror}).")


def _write_whole(path: Path, data: bytes) -> None:
    with path.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
