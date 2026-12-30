"""Rules as a file: named targets, folders inside watched folders, switched off on arrival."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.db.models import Category, LinkTargetType, Project, WatchedRoot
from app.db.models_rules import SmartRule
from app.db.session import AsyncSessionLocal
from app.main import app
from app.modules.rules import files
from app.modules.rules.routes import _screen_check


async def _setup(tmp_path: Path) -> Path:
    watched = tmp_path.resolve() / "Papers"
    async with AsyncSessionLocal() as db:
        db.add(WatchedRoot(name="Papers", root_path=str(watched)))
        project = Project(name="House", slug="house")
        money = Category(name="Money")
        db.add_all([project, money])
        await db.flush()
        tax = Category(name="Tax", parent_id=money.id)
        db.add(tax)
        await db.flush()
        db.add_all(
            [
                SmartRule(
                    name="bills",
                    path_prefix=str(watched / "in"),
                    ext=".pdf",
                    keyword_any=["bill"],
                    target_type=LinkTargetType.PROJECT,
                    target_id=project.id,
                    auto_move_folder=str(watched / "House" / "Bills"),
                ),
                SmartRule(
                    name="tax",
                    filename_glob="tax*",
                    target_type=LinkTargetType.CATEGORY,
                    target_id=tax.id,
                    created_from_feedback=True,
                ),
                SmartRule(
                    name="elsewhere",
                    path_prefix=str(tmp_path.resolve() / "other"),
                    target_type=LinkTargetType.PROJECT,
                    target_id=project.id,
                ),
            ]
        )
        await db.commit()
    return watched


async def _rules() -> dict[str, SmartRule]:
    async with AsyncSessionLocal() as db:
        return {rule.name: rule for rule in (await db.scalars(select(SmartRule))).all()}


async def _read(content: str) -> tuple[list[SmartRule], list[dict[str, str]]]:
    async with AsyncSessionLocal() as db:
        return await files.read_rules(db, content, _screen_check)


def _file(*rules: dict) -> str:
    return json.dumps({"solid_engine_rules": 1, "rules": list(rules)})


def _rule(**more: object) -> dict:
    return {"name": "r", "ext": ".txt", "target_type": "PROJECT", "target": ["House"], **more}


async def test_a_round_trip_through_the_routes_adds_the_same_rules_switched_off(
    tmp_path: Path,
) -> None:
    watched = await _setup(tmp_path)
    before = await _rules()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    ) as web:
        out = (await web.get("/api/rules/export")).json()
        assert [note["name"] for note in out["left_out"]] == ["elsewhere"]
        content = json.dumps(out["file"])
        assert str(tmp_path) not in content  # no full path leaves in the file
        async with AsyncSessionLocal() as db:
            await db.execute(delete(SmartRule))
            await db.commit()

        shown = (await web.post("/api/rules/import", json={"content": content})).json()
        assert sorted(shown["names"]) == ["bills", "tax"] and not shown["added"]
        assert await _rules() == {}  # showing adds nothing
        await web.post("/api/rules/import", json={"content": content, "add": True})
        again = (await web.post("/api/rules/import", json={"content": content})).json()

    after = await _rules()
    assert {name: files._same(rule) for name, rule in after.items()} == {
        name: files._same(before[name]) for name in ("bills", "tax")
    }
    assert not any(rule.enabled for rule in after.values())
    assert after["bills"].auto_move_folder == str(watched / "House" / "Bills")
    assert again["names"] == [] and len(again["skipped"]) == 2


async def test_a_deleted_suggestion_is_left_out_of_the_file(tmp_path: Path) -> None:
    await _setup(tmp_path)
    async with AsyncSessionLocal() as db:
        rule = await db.scalar(select(SmartRule).where(SmartRule.name == "tax"))
        rule.dismissed_at = datetime.now(UTC)
        await db.commit()
        out = await files.export_rules(db)

    named = [r["name"] for r in out["file"]["rules"] + out["left_out"]]
    assert "bills" in named and "tax" not in named


@pytest.mark.parametrize(
    "inside",
    ["../out", "a/../../out", "a\\..\\..\\out", "/etc", "C:\\Windows", "\\\\server\\x", "a:b"],
)
@pytest.mark.parametrize("field", ["folder", "move_to"])
async def test_a_folder_outside_the_watched_one_is_refused(
    tmp_path: Path, inside: str, field: str
) -> None:
    await _setup(tmp_path)
    place = {"watched_folder": "Papers", "inside": inside}

    add, skip = await _read(_file(_rule(**{field: place})))

    assert add == [] and skip[0]["name"] == "r"


async def test_what_is_not_here_is_listed_and_skipped(tmp_path: Path) -> None:
    await _setup(tmp_path)

    add, skip = await _read(
        _file(
            _rule(name="no project", target=["Nowhere"]),
            _rule(name="no parent", target_type="CATEGORY", target=["Tax"]),
            _rule(name="no folder", folder={"watched_folder": "Photos"}),
            _rule(name="matches all", ext=None),
            _rule(name="extra", enabled=True),
            _rule(name="unknown key", colour="red"),
        )
    )

    assert [note["name"] for note in skip] == [
        "no project",
        "no parent",
        "no folder",
        "matches all",
        "extra",
        "unknown key",
    ]
    assert add == []


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
@pytest.mark.parametrize(
    "more",
    [
        lambda bad: {"name": bad},
        lambda bad: {"words": [bad]},
        lambda bad: {"filename_glob": bad},
        lambda bad: {"target": [bad]},
        lambda bad: {"folder": {"watched_folder": "Papers", "inside": bad}},
        lambda bad: {"move_to": {"watched_folder": bad}},
    ],
)
async def test_text_the_database_cannot_hold_is_skipped(tmp_path: Path, more, bad: str) -> None:
    await _setup(tmp_path)

    add, skip = await _read(_file(_rule(**more(bad))))

    assert add == [] and skip[0]["reason"] == "It is not written the way a rule is."


@pytest.mark.parametrize(
    "content",
    ["", "[]", "{}", '{"solid_engine_rules": 2, "rules": []}', _file(*[{}] * 501), "[" * 100_000],
)
async def test_what_is_not_a_rules_file_is_refused(tmp_path: Path, content: str) -> None:
    with pytest.raises(files.NotARulesFile):
        await _read(content)
