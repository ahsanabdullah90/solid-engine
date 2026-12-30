# ruff: noqa: F811  (the test takes the imported "client" fixture by name)
"""Suggested rules: switched off, checked against every file, and forgotten only in name."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models, suggestions
from app.db.models_rules import SmartRule
from app.db.session import AsyncSessionLocal, engine
from app.modules.rules import suggest
from app.modules.rules.feedback_learning import find_first_matching_rule

pytestmark = [needs_database, pytest.mark.usefixtures("client")]


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


class Made:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.files: list[uuid.UUID] = []


async def _files(
    tmp_path: Path, names: list[str], filed: int, *, folder: str = "bills", other: str | None = None
) -> tuple[uuid.UUID, uuid.UUID, Made]:
    """Listed files in one folder; the first `filed` are confirmed for a new project."""
    mark = uuid.uuid4().hex[:8]
    made = Made(tmp_path / folder)
    async with AsyncSessionLocal() as db:
        await db.execute(delete(SmartRule))
        await db.execute(delete(models.AssetLink))
        root = models.WatchedRoot(name=mark, root_path=str(tmp_path))
        project = models.Project(name=f"P {mark}", slug=f"p-{mark}")
        elsewhere = models.Project(name=f"Q {mark}", slug=f"q-{mark}")
        db.add_all([root, project, elsewhere])
        await db.flush()
        for number, name in enumerate(names):
            asset = models.Asset(
                root_id=root.id,
                full_path=str(made.folder / name),
                filename=name,
                ext=".pdf",
                size_bytes=1,
            )
            db.add(asset)
            await db.flush()
            made.files.append(asset.id)
            target = project.id if number < filed else None
            if other == name:
                target = elsewhere.id
            if target:
                db.add(
                    models.AssetLink(
                        asset_id=asset.id,
                        target_type=models.LinkTargetType.PROJECT,
                        target_id=target,
                        source=models.LinkSource.USER,
                        verified_by_user=True,
                    )
                )
        await db.commit()
        return project.id, elsewhere.id, made


async def _run() -> list[SmartRule]:
    suggest._seen.clear()
    async with AsyncSessionLocal() as db:
        await suggest.suggest_and_check(db)
        return list((await db.scalars(select(SmartRule))).all())


NAMES = ["gas 1.pdf", "gas 2.pdf", "gas 3.pdf", "gas 4.pdf"]


async def test_three_filed_files_give_a_rule_switched_off_and_counted(tmp_path: Path) -> None:
    project, _, _ = await _files(tmp_path, NAMES, 3)

    (rule,) = await _run()

    assert (rule.enabled, rule.check_pending, rule.target_id) == (False, False, project)
    assert rule.keyword_any == ["gas"] and rule.auto_move_folder is None
    assert (rule.matched_files, rule.filed_there) == (4, 3) and rule.checked_at
    async with AsyncSessionLocal() as db:
        linked = (await db.scalars(select(models.AssetLink))).all()
    assert len(linked) == 3  # nothing was linked by the check
    assert len(await _run()) == 1  # and it is not made twice


async def test_two_files_are_not_a_group(tmp_path: Path) -> None:
    await _files(tmp_path, NAMES, 2)

    assert await _run() == []


async def test_a_file_filed_somewhere_else_stops_the_suggestion(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    await _files(tmp_path, NAMES, 3, other="gas 4.pdf")

    (rule,) = await _run()

    assert rule.dismissed_at and not rule.enabled
    assert (await client.get("/api/rules")).json() == []


async def test_a_file_taken_from_the_target_stops_it_too(tmp_path: Path) -> None:
    project, _, made = await _files(tmp_path, NAMES, 3)
    async with AsyncSessionLocal() as db:
        db.add(
            models.Suggestion(
                asset_id=made.files[3],
                target_type=models.LinkTargetType.PROJECT,
                target_id=project,
                confidence=0.9,
                method="claude",
                outcome=suggestions.REJECTED,
            )
        )
        await db.commit()

    (rule,) = await _run()

    assert rule.dismissed_at


@pytest.mark.parametrize("outcome", [suggestions.UNLINKED, suggestions.UNDONE])
async def test_a_link_taken_back_stops_it(tmp_path: Path, outcome: str) -> None:
    project, _, made = await _files(tmp_path, NAMES, 3)
    async with AsyncSessionLocal() as db:
        db.add(
            models.Suggestion(
                asset_id=made.files[3],
                target_type=models.LinkTargetType.PROJECT,
                target_id=project,
                confidence=0.9,
                method="claude",
                outcome=outcome,
            )
        )
        await db.commit()

    (rule,) = await _run()

    assert rule.dismissed_at


async def test_the_check_counts_what_the_rule_would_match_and_no_more(tmp_path: Path) -> None:
    """A suggested rule needs all its words, whole, in the name: one word or text is no match."""
    names = ["gas bill 1.pdf", "gas bill 2.pdf", "gas bill 3.pdf", "gas 4.pdf", "note.pdf"]
    _, elsewhere, made = await _files(tmp_path, names, 3, other="gas 4.pdf")
    async with AsyncSessionLocal() as db:
        note = await db.get(models.Asset, made.files[4])
        note.extracted_text_preview = "gas bill"
        db.add(
            models.AssetLink(
                asset_id=note.id,
                target_type=models.LinkTargetType.PROJECT,
                target_id=elsewhere,
                source=models.LinkSource.USER,
                verified_by_user=True,
            )
        )
        await db.commit()

    (rule,) = await _run()

    assert rule.keyword_any == ["bill", "gas"] and not rule.dismissed_at
    assert (rule.matched_files, rule.filed_there) == (3, 3)
    async with AsyncSessionLocal() as db:
        for asset_id in made.files[3:]:
            asset = await db.get(models.Asset, asset_id)
            assert not find_first_matching_rule(
                [rule],
                full_path=asset.full_path,
                filename=asset.filename,
                ext=asset.ext,
                preview=asset.extracted_text_preview or "",
            )


async def test_a_rule_deleted_during_sorting_does_not_fail_the_step(tmp_path: Path) -> None:
    project, _, made = await _files(tmp_path, NAMES, 3)
    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, made.files[3])
        await suggestions.record(db, asset, "PROJECT", str(project), 0.98, "rule", uuid.uuid4())
        await db.commit()
        row = (
            await db.scalars(
                select(models.Suggestion).where(models.Suggestion.asset_id == asset.id)
            )
        ).one()

    assert row.rule_id is None


async def test_nothing_new_filed_means_no_new_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _files(tmp_path, NAMES, 3)
    await _run()
    offered = []
    monkeypatch.setattr(suggest, "offer_rule", lambda *args: offered.append(args))

    async with AsyncSessionLocal() as db:
        await suggest.find_groups(db, time.monotonic() + 60)

    assert offered == []


async def test_a_waiting_rule_cannot_be_switched_on_and_a_deleted_one_does_not_return(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    await _files(tmp_path, NAMES, 3)
    async with AsyncSessionLocal() as db:
        await suggest.find_groups(db, time.monotonic() + 60)
        rule = (await db.scalars(select(SmartRule))).one()

    early = await client.patch(f"/api/rules/{rule.id}/toggle")
    assert early.status_code == 409 and "Still checking" in early.json()["detail"]
    (listed,) = (await client.get("/api/rules")).json()
    assert listed["check_pending"] is True

    await _run()
    assert (await client.delete(f"/api/rules/{rule.id}")).status_code == 204

    (kept,) = await _run()
    assert kept.id == rule.id and kept.dismissed_at
    assert (await client.get("/api/rules")).json() == []
    assert (await client.patch(f"/api/rules/{rule.id}/toggle")).status_code == 404


async def test_a_private_folder_name_is_not_in_the_rules_name(tmp_path: Path) -> None:
    await _files(tmp_path, NAMES, 3, folder="Passport copies")

    (rule,) = await _run()

    assert rule.name == "Files in this folder (.pdf)"


async def test_no_time_leaves_it_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await _files(tmp_path, NAMES, 3)
    monkeypatch.setattr(suggest, "LOOK_SECONDS", -1)
    async with AsyncSessionLocal() as db:
        await suggest.find_groups(db, time.monotonic() + 60)

    (rule,) = await _run()

    assert rule.check_pending and not rule.enabled and rule.dismissed_at is None


async def test_a_rules_card_counts_how_often_it_was_wrong(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    project, _, made = await _files(tmp_path, NAMES, 3)
    (rule,) = await _run()
    async with AsyncSessionLocal() as db:
        for asset_id, outcome in zip(
            made.files,
            (suggestions.REJECTED, suggestions.UNLINKED, suggestions.APPROVED, None),
            strict=True,
        ):
            db.add(
                models.Suggestion(
                    asset_id=asset_id,
                    target_type=models.LinkTargetType.PROJECT,
                    target_id=project,
                    confidence=0.98,
                    method="rule",
                    rule_id=rule.id,
                    outcome=outcome,
                )
            )
        await db.commit()

    (listed,) = (await client.get("/api/rules")).json()

    assert (listed["right_count"], listed["wrong_count"]) == (1, 2)

    async with AsyncSessionLocal() as db:
        (await db.get(SmartRule, rule.id)).check_pending = False
        await db.commit()
    switched = (await client.patch(f"/api/rules/{rule.id}/toggle")).json()

    assert (switched["right_count"], switched["wrong_count"]) == (1, 2)
