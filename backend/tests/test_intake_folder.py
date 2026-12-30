# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""The intake folder: always private, nothing filed without a yes, and a file is read only
once it has finished arriving."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.api import routes
from app.db import models
from app.db.session import AsyncSessionLocal
from app.modules.chat import rag
from app.modules.cloud_storage.routes_cloud import _upload_block_reason
from app.modules.sorting import nodes
from app.modules.sorting.send_gate import _folder_now_private
from app.services import intake
from app.services.approvals import carry_out_decision
from app.services.read_result import read_note
from app.services.workload import load_settings, save_settings
from app.workers import arq_worker


def test_a_file_waits_until_it_stays_the_same(tmp_path: Path) -> None:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"first half")

    assert not intake.settled(scan, now=100.0)
    assert not intake.settled(scan, now=129.0)
    scan.write_bytes(b"first half, second half")
    assert not intake.settled(scan, now=131.0)  # it grew: the wait starts again
    assert not intake.settled(scan, now=160.0)
    assert intake.settled(scan, now=161.0)


def test_a_file_still_held_by_its_writer_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"x")
    assert not intake.settled(scan, now=100.0)

    def locked(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("in use by another program")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "open", locked)
        assert not intake.settled(scan, now=200.0)
    assert not intake.settled(scan, now=201.0)  # released: watched again from here
    assert intake.settled(scan, now=231.0)


def test_a_file_that_keeps_not_arriving_is_asked_less_often(tmp_path: Path) -> None:
    held = tmp_path / "held.pdf"
    held.write_bytes(b"x")
    assert [intake.retry_delay(held) for _ in range(6)] == [30, 60, 120, 300, 300, 300]
    assert not intake.settled(held, now=100.0)
    assert intake.settled(held, now=130.0)
    assert intake.retry_delay(held) == 30  # it arrived: the next wait starts short again


def test_a_file_that_is_gone_is_not_settled(tmp_path: Path) -> None:
    assert not intake.settled(tmp_path / "nothing.pdf", now=1.0)


def test_folders_inside_one_another_are_told(tmp_path: Path) -> None:
    other = str(tmp_path / "Documents")
    assert intake.overlaps(tmp_path / "Documents" / "Intake", [other]) == other
    assert intake.overlaps(tmp_path, [other]) == other
    assert intake.overlaps(tmp_path / "Intake", [other]) is None


async def _add(client: httpx.AsyncClient, folder: Path, **extra: object) -> httpx.Response:
    folder.mkdir(parents=True, exist_ok=True)
    body = {"name": folder.name, "root_path": str(folder), **extra}
    return await client.post("/api/roots", json=body)


@needs_database
async def test_an_intake_folder_is_private_and_stays_so(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    public = await _add(client, tmp_path / "Public", is_intake=True, local_only=False)
    created = await _add(client, tmp_path / "Scans", is_intake=True)

    assert public.status_code == 422
    assert created.status_code == 201
    assert created.json()["is_intake"] and created.json()["local_only"]
    changed = await client.patch(f"/api/roots/{created.json()['id']}", json={"local_only": False})
    assert changed.status_code == 422


@needs_database
async def test_an_intake_folder_lies_apart_from_the_others(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    assert (await _add(client, tmp_path / "Docs")).status_code == 201
    assert (await _add(client, tmp_path / "Scans", is_intake=True)).status_code == 201

    inside = await _add(client, tmp_path / "Docs" / "New", is_intake=True)
    into = await _add(client, tmp_path / "Scans" / "Old")
    around = await _add(client, tmp_path)

    assert [inside.status_code, into.status_code, around.status_code] == [422, 422, 422]
    assert "intake folder" in inside.json()["detail"]


@needs_database
async def test_a_cloud_drive_needs_a_second_yes(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "cloud_folder_name", lambda folder: "OneDrive")

    asked = await _add(client, tmp_path / "Scans", is_intake=True)
    confirmed = await _add(client, tmp_path / "Scans", is_intake=True, confirm_synced=True)

    assert asked.status_code == 409 and "OneDrive" in asked.json()["detail"]
    assert confirmed.status_code == 201


@needs_database
async def test_a_file_still_arriving_is_not_read(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = await _add(client, tmp_path / "Scans", is_intake=True)
    (tmp_path / "Scans" / "note.txt").write_text("half of a", encoding="utf-8")
    await client.post(f"/api/roots/{created.json()['id']}/reconcile")
    asset_id = (await client.get("/api/assets")).json()[0]["id"]

    first = await arq_worker.extract_and_embed_job({}, asset_id)
    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, uuid.UUID(asset_id))
        assert asset.status == models.AssetStatus.NEW and not asset.extracted_text_preview
        waiting = read_note(asset)
    monkeypatch.setattr(intake, "SETTLE_SECONDS", 0.0)
    second = await arq_worker.extract_and_embed_job({}, asset_id)

    assert first["reason"] == "still_arriving"
    assert waiting == "Not read yet: still arriving, or open in another program."
    assert second.get("reason") != "still_arriving"
    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, uuid.UUID(asset_id))
        assert asset.extracted_text_preview == "half of a"


async def _dropped_file(
    client: httpx.AsyncClient, tmp_path: Path, *, into: Path, suggested: Path | None = None
) -> tuple[uuid.UUID, models.ActionProposal]:
    """A file in an intake folder, sorted with full confidence into a project at `into`."""
    created = await _add(client, tmp_path / "Scans", is_intake=True)
    file = tmp_path / "Scans" / "letter.txt"
    file.write_text("words", encoding="utf-8")
    await client.post(f"/api/roots/{created.json()['id']}/reconcile")
    asset_id = uuid.UUID((await client.get("/api/assets")).json()[0]["id"])
    async with AsyncSessionLocal() as db:
        project = models.Project(name="Site", slug="site", canonical_folder=str(into))
        db.add(project)
        await db.commit()
    # A switched-on rule in automatic mode: elsewhere this files by itself.
    await nodes.apply_or_propose_node(
        {
            "asset_id": str(asset_id),
            "filename": "letter.txt",
            "thread_id": f"intake-{uuid.uuid4().hex}",
            "classification": {
                "target_type": "PROJECT",
                "target_id": str(project.id),
                "confidence": 0.99,
                "suggested_move_folder": str(suggested or into),
                "rationale": "A rule.",
            },
            "classification_source": "RULE",
            "sort_method": "rule",
        }
    )
    async with AsyncSessionLocal() as db:
        assert not (await db.scalars(select(models.AssetLink))).all()  # nothing filed yet
        proposal = (await db.scalars(select(models.ActionProposal))).one()
    return asset_id, proposal


@needs_database
async def test_it_only_proposes_and_the_file_stays_private_after_the_move(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    site = tmp_path / "Site"
    assert (await _add(client, site, local_only=False)).status_code == 201
    async with AsyncSessionLocal() as db:
        await save_settings(db, {"approval_mode": "auto"})
        assert (await load_settings(db)).approval_mode == "auto"

    asset_id, proposal = await _dropped_file(client, tmp_path, into=site)

    assert proposal.action_type == models.ProposalActionType.MOVE
    assert nodes.IT_STAYS_PRIVATE in proposal.reason
    result = await carry_out_decision(str(proposal.id), {"approved": True})
    assert result["final_status"] == "EXECUTED" and (site / "letter.txt").exists()
    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, asset_id)
        assert "local_only" in await _upload_block_reason(db, asset)
        assert rag.context_is_private(
            [("", asset)],
            scope_sensitive=False,
            local_only_roots={asset.root_id},
            sensitive_asset_ids=set(),
        )
    assert await _folder_now_private(str(asset_id))

    # The next looks at both folders find the file where it is and leave it in the intake folder.
    for root in (await client.get("/api/roots")).json():
        assert (await client.post(f"/api/roots/{root['id']}/reconcile")).status_code == 200
    intake_id = next(r["id"] for r in (await client.get("/api/roots")).json() if r["is_intake"])
    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, asset_id)
        assert str(asset.root_id) == intake_id
        assert asset.status != models.AssetStatus.MISSING
        assert "local_only" in await _upload_block_reason(db, asset)
        assert len((await db.scalars(select(models.Asset))).all()) == 1


@needs_database
async def test_nothing_is_moved_into_an_intake_folder(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    drop = tmp_path / "Drop"
    assert (await _add(client, drop, is_intake=True)).status_code == 201
    mine = tmp_path / "Mine"
    created = await _add(client, mine)
    (mine / "plan.txt").write_text("words", encoding="utf-8")
    await client.post(f"/api/roots/{created.json()['id']}/reconcile")
    asset_id = (await client.get("/api/assets")).json()[0]["id"]
    async with AsyncSessionLocal() as db:
        project = models.Project(name="Site", slug="site", canonical_folder=str(drop))
        db.add(project)
        await db.commit()
        await save_settings(db, {"approval_mode": "manual"})

    await nodes.apply_or_propose_node(
        {
            "asset_id": asset_id,
            "filename": "plan.txt",
            "thread_id": f"intake-{uuid.uuid4().hex}",
            "classification": {
                "target_type": "PROJECT",
                "target_id": str(project.id),
                "confidence": 0.99,
                "suggested_move_folder": str(drop),
                "rationale": "Looks like it.",
            },
            "classification_source": "DEEPSEEK",
            "sort_method": "deepseek",
        }
    )

    async with AsyncSessionLocal() as db:
        proposal = (await db.scalars(select(models.ActionProposal))).one()
    assert proposal.action_type == models.ProposalActionType.LINK
    assert "destination_path" not in proposal.payload
