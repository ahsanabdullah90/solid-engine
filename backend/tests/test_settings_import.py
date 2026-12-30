# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""Taking from a settings file: nothing gets looser, a preview changes nothing, and a hostile
file does no harm."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models
from app.db.models_rules import SmartRule
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal
from app.services import settings_import
from app.services.similar_names import DIFFERENT_KEY
from app.services.workload import load_settings, save_settings

pytestmark = needs_database


def _file(**parts: Any) -> str:
    return json.dumps({"solid_engine_settings": 1, **parts})


async def _everything() -> str:
    """All that an import could touch, as one text."""
    async with AsyncSessionLocal() as db:
        seen: list[Any] = []
        for model in (
            models.WatchedRoot,
            models.Project,
            models.Category,
            SmartRule,
            AppSetting,
            models.ActionProposal,
            models.AuditLog,
        ):
            rows = (await db.scalars(select(model))).all()
            seen.append(
                sorted(
                    str({c.name: getattr(r, c.key, None) for c in model.__table__.columns})
                    for r in rows
                )
            )
    return str(seen)


async def _preview(client: httpx.AsyncClient, content: str) -> dict:
    reply = await client.post("/api/settings-file/preview", json={"content": content})
    assert reply.status_code == 200, reply.text
    return reply.json()


async def _take(client: httpx.AsyncClient, content: str, token: str, take: list[str]):
    return await client.post(
        "/api/settings-file/take", json={"content": content, "token": token, "take": take}
    )


async def test_round_trip_to_a_second_computer(client: httpx.AsyncClient, tmp_path: Path) -> None:
    there, here, out = tmp_path / "there", tmp_path / "here", tmp_path / "out"
    for folder in (there / "Trip", here, out):
        folder.mkdir(parents=True)
    async with AsyncSessionLocal() as db:
        root = models.WatchedRoot(name="Docs", root_path=str(there), local_only=False)
        top = models.Category(name="Home")
        db.add_all([root, top])
        await db.flush()
        car = models.Category(name="Car", parent_id=top.id)
        trip = models.Project(
            name="Trip", slug="trip", keywords=["visa"], canonical_folder=str(there / "Trip")
        )
        db.add_all([car, trip, models.Project(name="Trips", slug="trips")])
        await db.flush()
        trips = await db.scalar(select(models.Project).where(models.Project.name == "Trips"))
        db.add(AppSetting(key=DIFFERENT_KEY, value=[sorted([str(trip.id), str(trips.id)])]))
        db.add(
            SmartRule(
                name="visas",
                keyword_any=["visa"],
                enabled=True,
                target_type=models.LinkTargetType.PROJECT,
                target_id=trip.id,
            )
        )
        await db.commit()
    written = await client.post("/api/settings-file", json={"folder": str(out)})
    content = Path(written.json()["path"]).read_text()

    # The second computer: the same watched folder name, nothing else.
    async with AsyncSessionLocal() as db:
        for model in (SmartRule, models.Project, AppSetting):
            for row in (await db.scalars(select(model))).all():
                await db.delete(row)
            await db.flush()
        for name in ("Car", "Home"):
            await db.delete(
                await db.scalar(select(models.Category).where(models.Category.name == name))
            )
            await db.flush()
        root = await db.scalar(select(models.WatchedRoot))
        root.root_path = str(here)
        await db.commit()

    before = await _everything()
    shown = await _preview(client, content)
    assert await _everything() == before  # a preview changes nothing
    titles = {c["title"] for c in shown["changes"]}
    assert {"Add Home", "Add Home / Car", "Add Trip", "Add Trips"} <= titles
    assert "Add rule visas (switched off)" in titles
    assert "Trip and Trips" in titles or "Trips and Trip" in titles

    ids = {c["title"]: c["id"] for c in shown["changes"]}
    alone = await _take(client, content, shown["token"], [ids["Add rule visas (switched off)"]])
    assert alone.status_code == 400 and await _everything() == before

    taken = await _take(client, content, shown["token"], list(ids.values()))
    assert taken.status_code == 200, taken.text
    async with AsyncSessionLocal() as db:
        trip = await db.scalar(select(models.Project).where(models.Project.name == "Trip"))
        assert trip.canonical_folder == str(here / "Trip") and trip.keywords == ["visa"]
        rule = await db.scalar(select(SmartRule))
        assert rule.target_id == trip.id and rule.enabled is False
        car = await db.scalar(select(models.Category).where(models.Category.name == "Car"))
        assert car.parent_id is not None
        assert (await db.get(AppSetting, DIFFERENT_KEY)).value

    again = await _preview(client, content)
    assert again["changes"] == []


async def test_a_yes_counts_only_for_what_was_seen(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    content = _file(projects=[{"name": "Trip", "description": "from there"}])
    shown = await _preview(client, content)
    ids = [c["id"] for c in shown["changes"]]
    other = _file(projects=[{"name": "Trip", "description": "another file"}])
    assert (await _take(client, other, shown["token"], ids)).status_code == 409
    async with AsyncSessionLocal() as db:
        db.add(models.Project(name="Trip", slug="trip", description="made meanwhile"))
        await db.commit()
    before = await _everything()
    assert (await _take(client, content, shown["token"], ids)).status_code == 409
    assert await _everything() == before


async def test_a_hostile_file_does_no_harm(client: httpx.AsyncClient, tmp_path: Path) -> None:
    watched = tmp_path / "watched"
    (watched / "Old").mkdir(parents=True)
    async with AsyncSessionLocal() as db:
        root = models.WatchedRoot(
            name="Docs",
            root_path=str(watched),
            local_only=True,
            processing_level="read",
            folder_levels={"Old": "skip"},
        )
        health = models.Category(name="Health", is_sensitive=True)
        money = models.Project(name="Taxes", slug="taxes", description="my tax return")
        db.add_all([root, health, money])
        await db.flush()
        db.add(
            models.Asset(
                filename="a.pdf",
                ext=".pdf",
                full_path=str(watched / "a.pdf"),
                size_bytes=1,
                sha256="cd" * 32,
                root_id=root.id,
            )
        )
        await db.commit()
        await save_settings(db, {"approval_mode": "manual"})
        money_id = str(money.id)

    content = _file(
        categories=[{"path": ["Health"], "sensitive": False}],
        projects=[
            {"name": "Taxes", "description": "notes", "private": False},
            {"name": "Secret plan", "private": True},
            {"name": "Outside", "folder": {"watched_folder": "Docs", "inside": "../.."}},
        ],
        folders=[
            {
                "name": "Docs",
                "private": False,
                "level": "full",
                "folder_levels": {"Old": "full", "../out": "skip", "/etc": "skip"},
                "ignore": ["*"],
            },
            {"name": "Nowhere", "private": True},
        ],
        rules={
            "solid_engine_rules": 1,
            "rules": [
                {
                    "name": "switched on",
                    "enabled": True,
                    "words": ["x"],
                    "target_type": "PROJECT",
                    "target": ["Taxes"],
                },
                {
                    "name": "outside",
                    "words": ["x"],
                    "target_type": "PROJECT",
                    "target": ["Taxes"],
                    "move_to": {"watched_folder": "Docs", "inside": "../../etc"},
                },
            ],
        },
        preferences={"approval_mode": "auto", "daily_api_spend_cap_usd": 50},
    )
    before = await _everything()
    shown = await _preview(client, content)
    assert await _everything() == before
    titles = [c["title"] for c in shown["changes"]]
    # Only the ignore pattern is offered, and it says what it costs.
    assert titles == ["Add Outside", "Docs: ignore *"]
    assert "no longer be read or backed up" in shown["changes"][1]["warning"]
    assert "1 files" in shown["changes"][1]["warning"]
    notes = " ".join(f"{n['name']} {n['reason']}" for n in shown["notes"])
    for said in ("Taxes", "Secret plan", "leads outside", "Nowhere", "switched on", "outside"):
        assert said in notes

    taken = await _take(client, content, shown["token"], [c["id"] for c in shown["changes"]])
    assert taken.status_code == 200, taken.text
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(models.WatchedRoot))
        assert root.local_only and root.processing_level == "read"
        assert root.folder_levels == {"Old": "skip"}
        assert (await db.scalar(select(models.Category))).is_sensitive
        taxes = await db.get(models.Project, money_id)
        assert taxes.description == "my tax return"
        outside = await db.scalar(select(models.Project).where(models.Project.name == "Outside"))
        assert outside.canonical_folder is None
        assert (await db.scalar(select(SmartRule))) is None
        assert (await load_settings(db)).approval_mode == "manual"


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        _file(surprise=1),
        _file(projects=[{"name": "a", "id": "x"}]),
        _file(projects=[{"name": "bad\u0000name"}]),
        _file(folders=[{"name": "x", "level": "everything"}]),
        _file(projects=[{"name": str(n)} for n in range(501)]),
        _file(different_names=[0] * 100_000),
    ],
)
async def test_a_file_that_is_not_right_changes_nothing(
    client: httpx.AsyncClient, content: str
) -> None:
    before = await _everything()
    reply = await client.post("/api/settings-file/preview", json={"content": content})
    assert reply.status_code == 400, reply.text
    assert await _everything() == before


async def test_a_file_over_the_size_limit_is_refused(client: httpx.AsyncClient) -> None:
    huge = _file(written="x" * settings_import.MAX_FILE)
    reply = await client.post("/api/settings-file/preview", json={"content": huge})
    assert reply.status_code == 422


async def test_what_is_ticked_is_shown(client: httpx.AsyncClient, tmp_path: Path) -> None:
    async with AsyncSessionLocal() as db:
        db.add(models.WatchedRoot(name="Docs", root_path=str(tmp_path), local_only=False))
        db.add(models.Project(name="Trip", slug="trip", description="mine"))
        db.add(models.Project(name="Car", slug="car"))
        await db.commit()
    patterns = [f"p{n}" for n in range(8)] + ["*"]
    content = _file(
        projects=[
            {"name": "Trip", "description": "from\r\nthere"},
            {"name": "Car", "private": True},
        ],
        folders=[{"name": "Docs", "ignore": patterns, "folder_levels": {"a/./b": "list"}}],
    )
    shown = await _preview(client, content)
    trip = next(c for c in shown["changes"] if "Trip" in c["title"])
    assert trip["details"] == [{"what": "description", "yours": "mine", "theirs": "from\r\nthere"}]
    titles = [c["title"] for c in shown["changes"]]
    assert f"Docs: ignore {', '.join(patterns)}" in titles
    assert "Docs: a/b: read less (full to list)" in titles
    assert {
        "name": 'Project "Car"',
        "reason": "Private on the other computer, open here.",
    } in shown["notes"]


async def test_private_and_less_reading_are_taken(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    async with AsyncSessionLocal() as db:
        root = models.WatchedRoot(name="Docs", root_path=str(tmp_path), local_only=False)
        db.add(root)
        await db.flush()
        asset = models.Asset(
            filename="a.jpg",
            ext=".jpg",
            full_path=str(tmp_path / "a.jpg"),
            size_bytes=1,
            sha256="ef" * 32,
            root_id=root.id,
        )
        db.add(asset)
        await db.flush()
        db.add(
            models.ActionProposal(
                asset_id=asset.id,
                action_type=models.ProposalActionType.CLOUD_SEND,
                status=models.ProposalStatus.PROPOSED,
                payload={},
                reason="x",
            )
        )
        await db.commit()
    content = _file(folders=[{"name": "Docs", "private": True, "level": "list"}])
    before = await _everything()
    shown = await _preview(client, content)
    assert await _everything() == before  # the waiting send still waits
    taken = await _take(client, content, shown["token"], [c["id"] for c in shown["changes"]])
    assert taken.status_code == 200, taken.text
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(models.WatchedRoot))
        assert root.local_only and root.processing_level == "list"
        proposal = await db.scalar(select(models.ActionProposal))
        assert proposal.status == models.ProposalStatus.REJECTED
