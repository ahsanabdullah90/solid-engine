"""Read a settings file from another computer: what it would change here, and doing that.

The file is untrusted. It is read into a fixed shape, and nothing outside that shape is
accepted. `plan` only reads. Nothing is deleted or renamed, no watched folder is added, and a
change is offered only where it cannot make this computer less careful: privacy only goes on,
reading only goes down, the spend cap only goes down, and a project or category that is private
here stays private. A person ticks what to take; the ticks count only for the plan they saw.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Asset,
    AssetStatus,
    Category,
    Project,
    ProjectStatus,
    WatchedRoot,
)
from app.db.models_system import AppSetting
from app.services import settings_file as limits
from app.services.folder_guard import project_folder_refusal, protected_places
from app.services.hashing import should_ignore
from app.services.naming import template_error
from app.services.privacy import is_text_sensitive, private_targets, revoke_cloud_sends
from app.services.runtime_settings import get_runtime_value, validate_runtime_value
from app.services.settings_file import FORMAT, MAX_FILE
from app.services.similar_names import DIFFERENT_KEY
from app.services.workload import (
    WORKLOAD_KEY,
    folder_level,
    load_settings,
    normalize_folder_key,
)

Level = Literal["skip", "list", "read", "full"]
_RANK = {"skip": 0, "list": 1, "read": 2, "full": 3}
_NOT_BACKED_UP = ("skip", "list")
STOPS = "Files here will no longer be read or backed up."
NOT_LOOSER = "Not offered: it would allow more than this computer does now."
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


class NotASettingsFile(ValueError):
    """The message is shown to the person as is."""


class _Written(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*")
    @classmethod
    def _plain_text(cls, value: object) -> object:
        items: list[object] = list(value) if isinstance(value, (list, dict)) else [value]
        for text in items:
            if isinstance(text, str) and _CONTROL.search(text):
                raise ValueError("Not plain text.")
        return value


_PathNames = Field(min_length=1, max_length=limits.MAX_DEPTH)
_Word = Annotated[str, Field(max_length=limits.MAX_WORD)]


class _Place(_Written):
    watched_folder: str = Field(min_length=1, max_length=200)
    inside: str = Field(default="", max_length=limits.MAX_INSIDE)


class _Category(_Written):
    path: list[str] = _PathNames
    description: str | None = Field(default=None, max_length=limits.MAX_CATEGORY_TEXT)
    sensitive: bool = False
    private: bool = False


class _Project(_Written):
    name: str = Field(min_length=1, max_length=200)
    status: ProjectStatus = ProjectStatus.ACTIVE
    description: str | None = Field(default=None, max_length=limits.MAX_PROJECT_TEXT)
    keywords: list[_Word] = Field(default_factory=list, max_length=limits.MAX_KEYWORDS)
    folder: _Place | None = None
    folder_template: str | None = Field(default=None, max_length=limits.MAX_TEMPLATE)
    name_template: str | None = Field(default=None, max_length=limits.MAX_TEMPLATE)
    private: bool = False


class _Folder(_Written):
    name: str = Field(min_length=1, max_length=200)
    private: bool = False
    intake: bool = False
    project_container: bool = False
    level: Level = "full"
    folder_levels: dict[str, Level] = Field(default_factory=dict, max_length=limits.MAX_PER_FOLDER)
    ignore: list[str] = Field(default_factory=list, max_length=limits.MAX_PER_FOLDER)


class _Preferences(_Written):
    approval_mode: Literal["manual", "auto"] | None = None
    work_schedule: Literal["anytime", "idle", "night"] | None = None
    daily_api_spend_cap_usd: float | None = None
    private_categories_stay_local: bool | None = None


class _Pair(_Written):
    kind: Literal["project", "category"]
    a: list[str] = _PathNames
    b: list[str] = _PathNames


class _Rules(_Written):
    solid_engine_rules: Literal[1]
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=limits.MAX_RULES)


class SettingsContent(_Written):
    solid_engine_settings: Literal[1]
    written: str = Field(default="", max_length=20)
    categories: list[_Category] = Field(default_factory=list, max_length=limits.MAX_CATEGORIES)
    projects: list[_Project] = Field(default_factory=list, max_length=limits.MAX_PROJECTS)
    rules: _Rules = Field(default_factory=lambda: _Rules(solid_engine_rules=1))
    folders: list[_Folder] = Field(default_factory=list, max_length=limits.MAX_FOLDERS)
    preferences: _Preferences = Field(default_factory=_Preferences)
    different_names: list[_Pair] = Field(default_factory=list, max_length=limits.MAX_PAIRS)


def parse(content: str) -> SettingsContent:
    why = "This is not a settings file this version can read. Nothing was changed."
    if len(content) > MAX_FILE:
        raise NotASettingsFile("A settings file is at most 1 MB. Nothing was changed.")
    try:
        data = json.loads(content)
        if data["solid_engine_settings"] != FORMAT:
            raise NotASettingsFile(why)
        return SettingsContent.model_validate(data)
    except (ValueError, KeyError, TypeError, RecursionError, ValidationError) as exc:
        raise NotASettingsFile(why) from exc


@dataclass
class Change:
    id: str
    section: str
    title: str
    before: str
    after: str
    warning: str | None = None
    needs: list[str] = field(default_factory=list)
    do: Callable[[], Awaitable[None]] | None = None
    details: list[dict[str, str]] = field(default_factory=list)  # what, yours, theirs


def _shown(value: object) -> str:
    if value is None or value == "" or value == []:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(getattr(value, "value", value))


_LABELS = {"canonical_folder": "folder", "is_sensitive": "private"}


def _details(values: dict[str, Any], mine: object = None) -> list[dict[str, str]]:
    return [
        {
            "what": _LABELS.get(key, key.replace("_", " ")),
            "yours": _shown(getattr(mine, key)) if mine is not None else "",
            "theirs": _shown(value),
        }
        for key, value in values.items()
        if mine is not None or _shown(value)
    ]


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    notes: list[dict[str, str]] = field(default_factory=list)
    # (kind, path of names) of what the file would add, with the id it is given and its change.
    added: dict[tuple[str, tuple[str, ...]], tuple[uuid.UUID, str]] = field(default_factory=dict)

    def note(self, name: str, reason: str) -> None:
        self.notes.append({"name": name, "reason": reason})


def _key(*parts: object) -> str:
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def token(content: str, changes: list[Change]) -> str:
    """Names one file and one state of this computer: what the person said yes to."""
    seen = _key([[c.id, c.before, c.after] for c in changes])
    return hashlib.sha256(f"{_key(content)}{seen}".encode("utf-8", "replace")).hexdigest()


def _inside(inside: str) -> list[str] | None:
    """The parts of a path inside a watched folder, or None if it leads anywhere else."""
    written = inside.replace("\\", "/")
    parts = PurePosixPath(written).parts
    if PurePosixPath(written).is_absolute() or PureWindowsPath(inside).anchor:
        return None
    return None if ".." in parts or ":" in written else list(parts)


def _by_name(roots: list[WatchedRoot], name: str) -> WatchedRoot | None:
    found = [r for r in roots if r.name == name]
    return found[0] if len(found) == 1 else None


def _words_private(words: list[str | None], folder: str | None, local: list[Path]) -> bool:
    """As `private_targets` judges a project by what is written on it."""
    return is_text_sensitive("\n".join(str(w) for w in words if w)) or bool(
        folder and any(Path(folder).is_relative_to(root) for root in local)
    )


async def plan(db: AsyncSession, file: SettingsContent) -> Plan:
    """What the file would change here. Reads only."""
    found = Plan()
    roots = list((await db.scalars(select(WatchedRoot).order_by(WatchedRoot.name))).all())
    private = await private_targets(db)
    ids = await _categories(db, file, found, private)
    await _projects(db, file, found, roots, private, ids)
    await _folders(db, file, found, roots)
    await _preferences(db, file, found)
    await _pairs(db, file, found, ids)
    return found


async def _categories(
    db: AsyncSession, file: SettingsContent, found: Plan, private: set[uuid.UUID]
) -> dict[tuple[str, tuple[str, ...]], uuid.UUID]:
    """Offers the categories, and returns the id of every category and project here by name."""
    categories = list((await db.scalars(select(Category))).all())
    by_id = {c.id: c for c in categories}
    here: dict[tuple[str, ...], Category] = {}
    ids: dict[tuple[str, tuple[str, ...]], uuid.UUID] = {}
    for category in categories:
        path: list[str] = []
        at: Category | None = category
        seen: set[uuid.UUID] = set()
        while at is not None and at.id not in seen:
            seen.add(at.id)
            path.insert(0, at.name)
            at = by_id.get(at.parent_id) if at.parent_id else None
        here[tuple(n.lower() for n in path)] = category
        ids[("category", tuple(path))] = category.id

    for item in sorted(file.categories, key=lambda c: len(c.path)):
        names = [n.strip() for n in item.path]
        label = " / ".join(names)
        if not all(0 < len(n) <= 120 for n in names):
            found.note(f'Category "{label}"', "Its name is empty or too long.")
            continue
        low = tuple(n.lower() for n in names)
        mine = here.get(low)
        sensitive = item.sensitive or item.private  # private there arrives private here
        change_id = _key("category", low)
        if any(c.id == change_id for c in found.changes):
            continue
        if mine is None:
            parent = here.get(low[:-1]) if low[:-1] else None
            added_parent = found.added.get(("category", low[:-1]))
            if low[:-1] and parent is None and added_parent is None:
                found.note(f'Category "{label}"', "The category above it is not in the file.")
                continue
            new_id = uuid.uuid4()
            parent_id = parent.id if parent else (added_parent[0] if added_parent else None)
            found.added[("category", low)] = (new_id, change_id)
            found.changes.append(
                Change(
                    change_id,
                    "Categories",
                    f"Add {label}",
                    "",
                    _key(item.description, sensitive),
                    warning="Marked private." if sensitive else None,
                    details=_details({"description": item.description}),
                    needs=[added_parent[1]] if added_parent else [],
                    do=_add(
                        db,
                        Category(
                            id=new_id,
                            parent_id=parent_id,
                            name=names[-1],
                            description=item.description,
                            is_sensitive=sensitive,
                        ),
                    ),
                )
            )
            continue
        values: dict[str, Any] = {}
        if sensitive and not mine.is_sensitive:
            values["is_sensitive"] = True
        if item.description and item.description != mine.description:
            still = (
                mine.is_sensitive or mine.id not in private or is_text_sensitive(item.description)
            )
            if still:
                values["description"] = item.description
            else:
                found.note(f'Category "{label}": description', "It is private here; yours stays.")
        if values:
            found.changes.append(
                Change(
                    change_id,
                    "Categories",
                    f"Change {label}: {', '.join(sorted(values)).replace('is_sensitive', 'private')}",
                    _key([getattr(mine, k) for k in sorted(values)]),
                    _key([values[k] for k in sorted(values)]),
                    do=_set(mine, values),
                    details=_details(values, mine),
                )
            )
    return ids


async def _projects(
    db: AsyncSession,
    file: SettingsContent,
    found: Plan,
    roots: list[WatchedRoot],
    private: set[uuid.UUID],
    ids: dict[tuple[str, tuple[str, ...]], uuid.UUID],
) -> None:
    projects = list((await db.scalars(select(Project))).all())
    by_name = {p.name: p for p in projects}
    slugs = {p.slug for p in projects}
    local = [Path(r.root_path) for r in roots if r.local_only]
    protected = await protected_places(db)
    for p in projects:
        ids[("project", (p.name,))] = p.id

    for item in file.projects:
        label = f'Project "{item.name}"'
        change_id = _key("project", item.name)
        if any(c.id == change_id for c in found.changes):
            continue
        folder = None
        if item.folder:
            parts = _inside(item.folder.inside)
            root = _by_name(roots, item.folder.watched_folder)
            if parts is None:
                found.note(f"{label}: folder", "It leads outside the watched folder.")
            elif root is None:
                found.note(f"{label}: folder", "There is no watched folder of that name here.")
            else:
                folder = str(Path(root.root_path, *parts))
                if refused := project_folder_refusal(folder, protected):
                    found.note(f"{label}: folder", f"Not used: {refused}.")
                    folder = None
        theirs: dict[str, Any] = {
            "description": item.description,
            "keywords": item.keywords or None,
            "canonical_folder": folder,
            "folder_template": item.folder_template,
            "name_template": item.name_template,
        }
        bad = [
            why
            for template, is_folder in (
                (item.folder_template, True),
                (item.name_template, False),
            )
            if template and (why := template_error(template, folder=is_folder))
        ]
        if bad:
            found.note(label, bad[0])
            continue
        mine = by_name.get(item.name)
        if mine is None:
            slug = re.sub(r"[^a-z0-9]+", "-", item.name.lower()).strip("-") or "project"
            if slug in slugs:
                found.note(label, "A project with almost this name is already here.")
                continue
            words = [item.name, item.description, folder, *item.keywords]
            if item.private and not _words_private(words, folder, local):
                found.note(label, "It is private on the other computer and would not be here.")
                continue
            new_id = uuid.uuid4()
            slugs.add(slug)
            found.added[("project", (item.name,))] = (new_id, change_id)
            found.changes.append(
                Change(
                    change_id,
                    "Projects",
                    f"Add {item.name}",
                    "",
                    _key(item.status.value, theirs),
                    details=_details({"status": item.status, **theirs}),
                    do=_add(
                        db,
                        Project(
                            id=new_id,
                            name=item.name,
                            slug=slug,
                            status=item.status,
                            **{**theirs, "keywords": item.keywords},
                        ),
                    ),
                )
            )
            continue
        values = {k: v for k, v in theirs.items() if v is not None and v != getattr(mine, k)}
        if item.status != mine.status:
            values["status"] = item.status
        if values.keys() & {"description", "keywords", "canonical_folder"} and (
            item.private or mine.id in private
        ):
            after = {k: values.get(k, getattr(mine, k)) for k in theirs}
            words = [
                mine.name,
                after["description"],
                after["canonical_folder"],
                *(after["keywords"] or []),
            ]
            if not _words_private(words, after["canonical_folder"], local):
                for key in ("description", "keywords", "canonical_folder"):
                    values.pop(key, None)
                found.note(
                    label,
                    "It is private on one of the computers, so its words and folder stay yours.",
                )
        if item.private and mine.id not in private:
            found.note(label, "Private on the other computer, open here.")
        if values:
            found.changes.append(
                Change(
                    change_id,
                    "Projects",
                    f"Take theirs for {item.name}: "
                    + ", ".join(k.replace("canonical_", "").replace("_", " ") for k in values),
                    _key([str(getattr(mine, k)) for k in values]),
                    _key([str(v) for v in values.values()]),
                    do=_set(mine, values),
                    details=_details(values, mine),
                )
            )


def _counts(
    base: Path, files: list[Path], keys: list[str], ignore: list[str]
) -> tuple[dict[str, int], int]:
    """How many listed files lie under each subfolder, and how many the new patterns match.

    One pass over the files, for a thread: a big folder must not hold up the app.
    """
    under: Counter[str] = Counter()
    for file in files:
        if keys and file.is_relative_to(base):
            for parent in file.relative_to(base).parents:
                under[os.path.normcase(parent.as_posix())] += 1
    ignored = sum(1 for f in files if should_ignore(f, base, ignore)) if ignore else 0
    return {key: under[os.path.normcase(key)] for key in keys}, ignored


async def _folders(
    db: AsyncSession, file: SettingsContent, found: Plan, roots: list[WatchedRoot]
) -> None:
    done: set[str] = set()
    for item in file.folders:
        root = _by_name(roots, item.name)
        label = f'Folder "{item.name}"'
        if root is None or item.name in done:
            if item.name not in done:
                found.note(label, "There is no watched folder of that name here. None is added.")
            continue
        done.add(item.name)
        if item.intake and not root.is_intake:
            found.note(label, "It is an intake folder on the other computer. Not changed here.")
        files = [
            Path(p)
            for p in await db.scalars(
                select(Asset.full_path).where(
                    Asset.root_id == root.id, Asset.status != AssetStatus.ARCHIVED
                )
            )
        ]
        base = Path(root.root_path)

        levels: list[tuple[str, Level]] = []
        for written, level in item.folder_levels.items():
            parts = _inside(written)
            try:
                if not parts:
                    raise ValueError
                key = await asyncio.to_thread(normalize_folder_key, root.root_path, "/".join(parts))
            except (ValueError, OSError):
                found.note(f"{label}: a subfolder", "It leads outside the watched folder.")
                continue
            levels.append((key, level))
        new = [g for g in dict.fromkeys(item.ignore) if g not in (root.ignore_globs or [])]
        if any(
            len(g) > limits.MAX_PATTERN or PureWindowsPath(g).anchor or ".." in g.split("/")
            for g in new
        ):
            found.note(f"{label}: ignore patterns", "One of them is a full path or too long.")
            new = []
        under, ignored = await asyncio.to_thread(
            _counts, base, files, [key for key, _ in levels], new
        )

        def offer(what, title, before, after, do, count=None, name=root.name):
            warning = None if count is None else f"{STOPS} {count} files are listed there now."
            found.changes.append(
                Change(
                    _key("folder", name, what),
                    "Watched folders",
                    f"{name}: {title}",
                    before,
                    after,
                    warning=warning,
                    do=do,
                )
            )

        if item.private and not root.local_only:
            offer("private", "make private", "open", "private", _make_private(db, root))
        if item.project_container and not root.is_project_container:
            offer(
                "container",
                "each folder in it is a project",
                "no",
                "yes",
                _set(root, {"is_project_container": True}),
            )
        if _RANK[item.level] < _RANK.get(root.processing_level, 3):
            offer(
                "level",
                f"read less ({root.processing_level} to {item.level})",
                root.processing_level,
                item.level,
                _set(root, {"processing_level": item.level}),
                len(files) if item.level in _NOT_BACKED_UP else None,
            )
        for key, level in levels:
            now = folder_level(
                root.root_path, root.processing_level, root.folder_levels, Path(base, key)
            ).value
            if _RANK[level] >= _RANK[now]:
                continue
            offer(
                _key("sub", key),
                f"{key}: read less ({now} to {level})",
                now,
                level,
                _set_level(root, key, level),
                under[key] if level in _NOT_BACKED_UP else None,
            )
        if new:
            offer(
                "ignore",
                f"ignore {', '.join(new)}",
                _key(root.ignore_globs),
                _key(new),
                _add_ignore(root, new),
                ignored,
            )


async def _preferences(db: AsyncSession, file: SettingsContent, found: Plan) -> None:
    theirs = file.preferences
    workload = await load_settings(db)

    def offer(what: str, title: str, before: object, after: object, do) -> None:
        found.changes.append(
            Change(_key("preference", what), "Preferences", title, str(before), str(after), do=do)
        )

    if theirs.approval_mode and theirs.approval_mode != workload.approval_mode:
        if theirs.approval_mode == "manual":
            offer(
                "approval",
                "Ask before filing anything",
                workload.approval_mode,
                "manual",
                _set_workload(db, "approval_mode", "manual"),
            )
        else:
            found.note("Approval mode", NOT_LOOSER)
    if theirs.work_schedule and theirs.work_schedule != workload.schedule:
        offer(
            "schedule",
            f"Read files: {theirs.work_schedule} (now: {workload.schedule})",
            workload.schedule,
            theirs.work_schedule,
            _set_workload(db, "schedule", theirs.work_schedule),
        )
    cap = theirs.daily_api_spend_cap_usd
    if cap is not None:
        mine = await get_runtime_value(db, "daily_api_spend_cap_usd")
        if 0 <= cap < mine:
            offer(
                "cap",
                f"Daily cloud AI spend cap: {cap:g} USD (now: {mine:g})",
                mine,
                cap,
                _set_runtime(db, "daily_api_spend_cap_usd", cap),
            )
        elif cap != mine:
            found.note("Daily spend cap", NOT_LOOSER)
    stays = theirs.private_categories_stay_local
    mine_stays = await get_runtime_value(db, "private_categories_stay_local")
    if stays and not mine_stays:
        offer(
            "stays",
            "Files in private categories stay on this computer",
            mine_stays,
            True,
            _set_runtime(db, "private_categories_stay_local", True),
        )
    elif stays is False and mine_stays:
        found.note("Private categories stay on this computer", NOT_LOOSER)


async def _pairs(
    db: AsyncSession,
    file: SettingsContent,
    found: Plan,
    ids: dict[tuple[str, tuple[str, ...]], uuid.UUID],
) -> None:
    kept = await db.scalar(select(AppSetting.value).where(AppSetting.key == DIFFERENT_KEY)) or []
    known = {tuple(pair) for pair in kept}

    def side(kind: str, names: list[str]) -> tuple[uuid.UUID, str | None] | None:
        if (mine := ids.get((kind, tuple(names)))) is not None:
            return mine, None
        key = tuple(n.lower() for n in names) if kind == "category" else tuple(names)
        return found.added.get((kind, key))

    for item in file.different_names:
        a, b = side(item.kind, item.a), side(item.kind, item.b)
        if a is None or b is None or a[0] == b[0]:
            continue
        pair = sorted((str(a[0]), str(b[0])))
        change_id = _key("pair", item.kind, sorted([item.a, item.b]))
        if tuple(pair) in known or any(c.id == change_id for c in found.changes):
            continue
        found.changes.append(
            Change(
                change_id,
                "These are different",
                f"{' / '.join(item.a)} and {' / '.join(item.b)}",
                "",
                "different",
                needs=[need for need in (a[1], b[1]) if need],
                do=_add_pair(db, pair),
            )
        )


def _add(db: AsyncSession, row: object) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        db.add(row)
        await db.flush()

    return do


def _set(row: object, values: dict[str, Any]) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        for key, value in values.items():
            setattr(row, key, value)

    return do


def _make_private(db: AsyncSession, root: WatchedRoot) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        root.local_only = True
        await revoke_cloud_sends(db, root.id)  # as on the screen; does not commit

    return do


def _set_level(root: WatchedRoot, key: str, level: str) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        root.folder_levels = {**(root.folder_levels or {}), key: level}

    return do


def _add_ignore(root: WatchedRoot, new: list[str]) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        root.ignore_globs = [*(root.ignore_globs or []), *new]

    return do


async def _setting(db: AsyncSession, key: str, value: object) -> None:
    row = await db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    await db.flush()


def _set_workload(db: AsyncSession, key: str, value: str) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        row = await db.get(AppSetting, WORKLOAD_KEY)
        now = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
        await _setting(db, WORKLOAD_KEY, {**now, key: value})

    return do


def _set_runtime(db: AsyncSession, key: str, value: object) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        await _setting(db, key, validate_runtime_value(key, value))

    return do


def _add_pair(db: AsyncSession, pair: list[str]) -> Callable[[], Awaitable[None]]:
    async def do() -> None:
        kept = await db.scalar(select(AppSetting.value).where(AppSetting.key == DIFFERENT_KEY))
        await _setting(db, DIFFERENT_KEY, [*(kept or []), pair])

    return do
