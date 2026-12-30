"""Rules as a file, to keep or to carry to another PC.

Projects and categories are named, not numbered, and folders are written as a watched folder's
name plus the path inside it, so the file means the same on another computer. It holds folder
names and words from the person's files: it is never sent anywhere.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Category, LinkTargetType, Project, WatchedRoot
from app.db.models_rules import SmartRule

FORMAT = 1
MAX_FILE = 1_000_000  # characters
MAX_RULES = 500
Name = str


class _Written(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*")
    @classmethod
    def _text_the_database_takes(cls, value: object) -> object:
        for text in value if isinstance(value, list) else [value]:
            if isinstance(text, str) and (
                "\x00" in text or any(0xD800 <= ord(c) <= 0xDFFF for c in text)
            ):
                raise ValueError("Not text.")
        return value


class Place(_Written):
    watched_folder: str = Field(min_length=1, max_length=200)
    inside: str = Field(default="", max_length=1000)  # "" is the watched folder itself


class FiledRule(_Written):
    name: str = Field(min_length=1, max_length=200)
    priority: int = Field(default=100, ge=-(2**31), le=2**31 - 1)
    folder: Place | None = None
    filename_glob: str | None = Field(default=None, max_length=256)
    ext: str | None = Field(default=None, max_length=32)
    words: list[str] = Field(default_factory=list, max_length=50)
    all_words: bool = False  # a learned rule: every word, as whole words in the name
    target_type: LinkTargetType
    target: list[str] = Field(min_length=1, max_length=20)  # a category with its parents
    move_to: Place | None = None


class _Skip(Exception):
    pass


async def _targets(db: AsyncSession) -> dict[tuple[LinkTargetType, uuid.UUID], list[Name]]:
    """Every project and category, by what a file calls it."""
    names = {
        (LinkTargetType.PROJECT, p.id): [p.name] for p in (await db.scalars(select(Project))).all()
    }
    categories = {c.id: c for c in (await db.scalars(select(Category))).all()}
    for category in categories.values():
        path: list[str] = []
        at: Category | None = category
        seen: set[uuid.UUID] = set()
        while at is not None and at.id not in seen:
            seen.add(at.id)
            path.insert(0, at.name)
            at = categories.get(at.parent_id) if at.parent_id else None
        names[(LinkTargetType.CATEGORY, category.id)] = path
    return names


def _place(path: str, roots: list[WatchedRoot]) -> Place:
    folder = Path(path)
    for root in sorted(roots, key=lambda r: len(r.root_path), reverse=True):
        if folder.is_relative_to(root.root_path):
            inside = folder.relative_to(root.root_path).as_posix()
            if ".." in folder.parts:
                break
            return Place(watched_folder=root.name, inside="" if inside == "." else inside)
    raise _Skip("Its folder is not inside a watched folder.")


async def export_rules(db: AsyncSession) -> dict[str, Any]:
    """The file's content, and the rules that cannot be written in it with why."""
    roots = list((await db.scalars(select(WatchedRoot))).all())
    targets = await _targets(db)
    rules, left_out = [], []
    kept = select(SmartRule).where(SmartRule.dismissed_at.is_(None))  # deleted suggestions stay out
    for rule in (await db.scalars(kept.order_by(SmartRule.priority.desc()))).all():
        try:
            target = targets.get((rule.target_type, rule.target_id))
            if target is None:
                raise _Skip("What it files into is no longer there.")
            # A rule without its folder would match more files, so it is left out whole.
            filed = FiledRule(
                name=rule.name,
                priority=rule.priority,
                folder=_place(rule.path_prefix, roots) if rule.path_prefix else None,
                filename_glob=rule.filename_glob,
                ext=rule.ext,
                words=rule.keyword_any,
                all_words=rule.created_from_feedback,
                target_type=rule.target_type,
                target=target,
                move_to=_place(rule.auto_move_folder, roots) if rule.auto_move_folder else None,
            )
        except _Skip as why:
            left_out.append({"name": rule.name, "reason": str(why)})
        except ValidationError:
            left_out.append({"name": rule.name, "reason": "It is too large for a rules file."})
        else:
            rules.append(filed.model_dump(mode="json"))
    return {"file": {"solid_engine_rules": FORMAT, "rules": rules}, "left_out": left_out}


def _folder(place: Place, roots: list[WatchedRoot]) -> str:
    inside = place.inside.replace("\\", "/")
    parts = PurePosixPath(inside).parts
    if PurePosixPath(inside).is_absolute() or PureWindowsPath(place.inside).anchor:
        raise _Skip("Its folder is a full path, not one inside a watched folder.")
    if ".." in parts or ":" in inside:
        raise _Skip("Its folder leads outside the watched folder.")
    found = [r for r in roots if r.name == place.watched_folder]
    if len(found) != 1:
        many = "Two watched folders are" if found else "No watched folder is"
        raise _Skip(f'{many} called "{place.watched_folder}".')
    return str(Path(found[0].root_path, *parts))


def _same(rule: SmartRule) -> tuple:
    return (
        rule.path_prefix,
        rule.filename_glob,
        rule.ext,
        tuple(rule.keyword_any or []),
        rule.created_from_feedback,
        rule.target_type,
        rule.target_id,
        rule.auto_move_folder,
    )


class NotARulesFile(ValueError):
    pass


async def read_rules(
    db: AsyncSession,
    content: str,
    check: Callable[[AsyncSession, SmartRule], Awaitable[None]],
    also: dict[tuple[LinkTargetType, tuple[str, ...]], uuid.UUID] | None = None,
) -> tuple[list[SmartRule], list[dict[str, str]]]:
    """The rules a file would add, each switched off, and those it cannot with why. Adds nothing."""
    try:
        data = json.loads(content)
        if data["solid_engine_rules"] != FORMAT or not isinstance(data["rules"], list):
            raise NotARulesFile("This is not a rules file this version can read.")
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise NotARulesFile("This is not a rules file this version can read.") from exc
    if len(data["rules"]) > MAX_RULES:
        raise NotARulesFile(f"A rules file holds at most {MAX_RULES} rules.")
    roots = list((await db.scalars(select(WatchedRoot))).all())
    targets: dict[tuple[LinkTargetType, tuple[str, ...]], list[uuid.UUID]] = {}
    for (kind, target_id), path in (await _targets(db)).items():
        targets.setdefault((kind, tuple(path)), []).append(target_id)
    # Projects and categories not made yet, for showing what a settings file would add.
    for key, target_id in (also or {}).items():
        targets.setdefault(key, []).append(target_id)
    shown = select(SmartRule).where(SmartRule.dismissed_at.is_(None))
    known = {_same(rule) for rule in (await db.scalars(shown)).all()}
    add: list[SmartRule] = []
    skip: list[dict[str, str]] = []
    for number, item in enumerate(data["rules"], 1):
        name = str(item.get("name") or "")[:200] if isinstance(item, dict) else ""
        name = name.encode("utf-8", "replace").decode().replace("\x00", "")
        try:
            try:
                filed = FiledRule.model_validate(item)
            except ValidationError as exc:
                raise _Skip("It is not written the way a rule is.") from exc
            found = targets.get((filed.target_type, tuple(filed.target)), [])
            if len(found) != 1:
                sort = filed.target_type.value.lower()
                many = f"More than one {sort} is" if found else f"There is no {sort}"
                raise _Skip(f'{many} called "{" / ".join(filed.target)}".')
            rule = SmartRule(
                name=filed.name,
                priority=filed.priority,
                enabled=False,  # whatever the file says
                path_prefix=_folder(filed.folder, roots) if filed.folder else None,
                filename_glob=filed.filename_glob,
                ext=filed.ext,
                keyword_any=filed.words,
                target_type=filed.target_type,
                target_id=found[0],
                auto_move_folder=_folder(filed.move_to, roots) if filed.move_to else None,
                created_from_feedback=filed.all_words,
            )
            try:
                await check(db, rule)  # the same check as for a rule made on the screen
            except HTTPException as exc:
                raise _Skip(exc.detail) from exc
            if _same(rule) in known:
                raise _Skip("The same rule is already here.")
        except _Skip as why:
            skip.append({"name": name or f"Rule {number}", "reason": str(why)})
        else:
            known.add(_same(rule))
            add.append(rule)
    return add, skip
