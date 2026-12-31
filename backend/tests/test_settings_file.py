# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""The settings file: what is in it, what is never in it, and where it may be written."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models
from app.db.models_rules import SmartRule
from app.db.session import AsyncSessionLocal
from app.services import settings_file, settings_import

SECRET = "Finance / password: hunter2"


def _root(path: Path, **kwargs: object) -> models.WatchedRoot:
    return models.WatchedRoot(name="Docs", root_path=str(path), **kwargs)


@pytest.mark.parametrize(
    "text",
    [
        "see C:\\Users\\someone\\Desktop",
        "/home/someone/letters",
        "password: hunter2",
        "PIN=4411",
        "/srv/family/scans",
        "kept in ~/Documents/x",
        "D:/Work",
        "\\\\server\\share",
        "card 4111 1111 1111 1111",
    ],
)
def test_paths_and_secrets_are_seen(text: str) -> None:
    assert settings_file.unsafe(text)


@pytest.mark.parametrize(
    "text", ["Passport", "Medical", "Old/Taxes", "2025/2026", "*.tmp", "a / b", "**/cache/*"]
)
def test_ordinary_names_are_kept(text: str) -> None:
    assert not settings_file.unsafe(text)


def test_places_that_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    watched = tmp_path / "watched"
    synced = tmp_path / "Dropbox" / "x"
    good = tmp_path / "out"
    for folder in (watched / "inner", synced, good):
        folder.mkdir(parents=True)
    roots = [_root(watched)]
    for bad, why in (
        ("", "full folder path"),
        ("remote:backups", "full folder path"),
        ("//server/share", "another computer"),
        (str(tmp_path / "nowhere"), "does not exist"),
        (str(synced), "not encrypted"),
        (str(watched), "watched folder"),
        (str(watched / "inner"), "watched folder"),
        (str(settings_file.PROGRAM_ROOT), "own folders"),
    ):
        with pytest.raises(settings_file.CannotWrite, match=why):
            settings_file.check_place(bad, roots)
    assert settings_file.check_place(f'"{good}"', roots) == good.resolve()


def test_nothing_is_overwritten(tmp_path: Path) -> None:
    content = {"solid_engine_settings": 1, "written": "2026-01-01"}
    first = settings_file.write(tmp_path, content)
    first.write_text("kept")
    second = settings_file.write(tmp_path, content)
    assert first != second and first.read_text() == "kept"
    assert json.loads(second.read_text()) == content


@pytest.mark.parametrize("failing", ["fsync", "replace"])
def test_a_write_that_fails_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    (tmp_path / "theirs.json.part").write_text("not ours")

    def full(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(settings_file.os, failing, full)
    with pytest.raises(settings_file.CannotWrite, match="could not be written"):
        settings_file.write(tmp_path, {"written": "2026-01-01"})
    assert [p.name for p in tmp_path.iterdir()] == ["theirs.json.part"]


@needs_database
async def test_everything_written_can_be_read(client: httpx.AsyncClient, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    most = settings_file
    levels = {f"s{n}": "list" for n in range(most.MAX_PER_FOLDER + 1)}
    async with AsyncSessionLocal() as db:
        root = _root(
            tmp_path / "w",
            local_only=False,
            folder_levels=levels,
            ignore_globs=["x" * most.MAX_PATTERN, "y" * (most.MAX_PATTERN + 1)],
        )
        db.add(root)
        db.add_all(models.Category(name=f"c{n:03}") for n in range(most.MAX_CATEGORIES + 1))
        db.add(
            models.Project(
                name="at",
                slug="at",
                description="a\r\n" + "d" * (most.MAX_PROJECT_TEXT - 3),
                keywords=["k" * most.MAX_WORD] + [f"w{n}" for n in range(most.MAX_KEYWORDS)],
            )
        )
        db.add(
            models.Project(
                name="over",
                slug="over",
                description="d" * (most.MAX_PROJECT_TEXT + 1),
                keywords=["k" * (most.MAX_WORD + 1)],
            )
        )
        await db.commit()

    reply = await client.post("/api/settings-file", json={"folder": str(out)})
    assert reply.status_code == 200, reply.text
    file = settings_import.parse(Path(reply.json()["path"]).read_text())

    assert len(file.categories) == most.MAX_CATEGORIES
    at, over = file.projects
    assert len(at.description) == most.MAX_PROJECT_TEXT and len(at.keywords) == most.MAX_KEYWORDS
    assert over.description is None and over.keywords == []
    assert file.folders[0].ignore == ["x" * most.MAX_PATTERN]
    assert len(file.folders[0].folder_levels) == most.MAX_PER_FOLDER
    left = " | ".join(note["name"] for note in reply.json()["left_out"])
    for said in ("Categories: 1 more", '"over": description', '"over": a keyword', "1 more"):
        assert said in left


@needs_database
async def test_what_is_written_and_what_never_is(client: httpx.AsyncClient, tmp_path: Path) -> None:
    watched, out = tmp_path / "watched", tmp_path / "out"
    (watched / "Trip").mkdir(parents=True)
    out.mkdir()
    async with AsyncSessionLocal() as db:
        root = _root(watched, local_only=False, ignore_globs=["*.tmp", str(watched / "x")])
        health = models.Category(name="Medical", is_sensitive=True, description=SECRET)
        db.add_all([root, health])
        await db.flush()
        trip = models.Project(
            name="Trip",
            slug="trip",
            keywords=["visa", "password: hunter2"],
            canonical_folder=str(watched / "Trip"),
        )
        quiet = models.Project(
            name="Quiet", slug="quiet", canonical_folder=str(tmp_path / "elsewhere")
        )
        db.add_all([trip, quiet])
        await db.flush()
        db.add(
            SmartRule(
                name="visas",
                keyword_any=["visa"],
                target_type=models.LinkTargetType.PROJECT,
                target_id=trip.id,
            )
        )
        db.add(
            models.Asset(
                filename="secretname.pdf",
                ext=".pdf",
                full_path=str(watched / "secretname.pdf"),
                size_bytes=1,
                sha256="ab" * 32,
                root_id=root.id,
                summary="a summary nobody should see",
            )
        )
        await db.commit()

    reply = await client.post("/api/settings-file", json={"folder": str(out)})
    assert reply.status_code == 200, reply.text
    written = Path(reply.json()["path"])
    text = written.read_text()
    content = json.loads(text)

    for never in ("hunter2", "secretname", "nobody should see", "ab" * 32, str(tmp_path)):
        assert never not in text
    assert str(tmp_path.as_posix()) not in text
    assert content["projects"][1] == {
        "name": "Trip",
        "status": "ACTIVE",
        "description": None,
        "keywords": ["visa"],
        "folder": {"watched_folder": "Docs", "inside": "Trip"},
        "folder_template": None,
        "name_template": None,
        # Its words name a password, so it is private here and must arrive so.
        "private": True,
    }
    assert content["categories"] == [
        {"path": ["Medical"], "description": None, "sensitive": True, "private": True}
    ]
    assert content["folders"][0]["ignore"] == ["*.tmp"]
    assert content["rules"]["rules"][0]["name"] == "visas"
    assert content["preferences"]["approval_mode"] in ("manual", "auto")
    left = {note["name"] for note in reply.json()["left_out"]}
    assert 'Project "Trip": a keyword' in left
    assert 'Project "Quiet": folder' in left
    assert 'Category "Medical": description' in left

    assert (
        await client.post("/api/settings-file", json={"folder": str(watched)})
    ).status_code == 400


def test_a_pattern_comes_through_and_a_full_path_is_still_refused() -> None:
    assert not settings_file.unsafe("**/cache/*")
    assert settings_file.unsafe("/home/a/b")
