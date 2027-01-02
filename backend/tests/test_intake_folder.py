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
from app.services import cloud_check, intake
from app.services.approvals import carry_out_decision
from app.services.privacy import HELD_AS_COPY
from app.services.read_result import read_and_keep, read_note
from app.services.workload import load_settings, save_settings
from app.watcher.reconciler import reconcile_root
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


async def _filed(client: httpx.AsyncClient, tmp_path: Path) -> tuple[uuid.UUID, Path]:
    """A dropped file filed into an open folder with the owner's yes."""
    site = tmp_path / "Site"
    assert (await _add(client, site, local_only=False)).status_code == 201
    asset_id, proposal = await _dropped_file(client, tmp_path, into=site)
    assert (await carry_out_decision(str(proposal.id), {"approved": True}))[
        "final_status"
    ] == "EXECUTED"
    async with AsyncSessionLocal() as db:  # read in full, as the reading job would have
        asset = await db.get(models.Asset, asset_id)
        await read_and_keep(asset)
        asset.extracted_text_preview, asset.text_source = "words", "file"
        await db.commit()
    return asset_id, site / "letter.txt"


async def _row(client: httpx.AsyncClient, asset_id: uuid.UUID) -> dict:
    return next(r for r in (await client.get("/api/assets")).json() if r["id"] == str(asset_id))


def _note(action: str, **details: str) -> models.AuditLog:
    return models.AuditLog(action_type=action, reversible=False, details=details)


async def _block(asset_id: uuid.UUID) -> str | None:
    async with AsyncSessionLocal() as db:
        return await _upload_block_reason(db, await db.get(models.Asset, asset_id))


@needs_database
async def test_one_filed_file_can_be_released_and_taken_back(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset_id, filed = await _filed(client, tmp_path)
    before = filed.read_bytes()
    assert (await _row(client, asset_id))["cloud_release"] == "allow"
    async with AsyncSessionLocal() as db:
        db.add(
            models.ActionProposal(
                asset_id=asset_id,
                action_type=models.ProposalActionType.CLOUD_SEND,
                status=models.ProposalStatus.APPROVED,
                payload={},
                reason="x",
            )
        )
        await db.commit()

    assert (await client.post(f"/api/assets/{asset_id}/allow-cloud")).status_code == 204

    assert await _block(asset_id) is None
    assert not await _folder_now_private(str(asset_id))
    assert filed.read_bytes() == before  # nothing moved on disk
    assert (await _row(client, asset_id))["cloud_release"] == "private_again"
    for root in (await client.get("/api/roots")).json():
        assert (await client.post(f"/api/roots/{root['id']}/reconcile")).status_code == 200
    assert await _block(asset_id) is None
    async with AsyncSessionLocal() as db:
        assert len((await db.scalars(select(models.Asset))).all()) == 1
        sends = models.ActionProposal.action_type == models.ProposalActionType.CLOUD_SEND
        send = (await db.scalars(select(models.ActionProposal).where(sends))).one()
        assert send.status == models.ProposalStatus.REJECTED  # asked about again, never assumed

    assert (await client.post(f"/api/assets/{asset_id}/keep-private")).status_code == 204

    assert "local_only" in await _block(asset_id)
    assert await _folder_now_private(str(asset_id))
    assert (await _row(client, asset_id))["cloud_release"] == "allow"
    assert (await client.post(f"/api/assets/{asset_id}/keep-private")).status_code == 409


@needs_database
@pytest.mark.parametrize(
    "spoil",
    [
        "private_folder",
        "private_around",
        "found_private",
        "category",
        "changed",
        "not_read",
        "private_words",
        "private_properties",
        "held_as_copy",
        "opened_from_vault",
    ],
)
async def test_each_condition_alone_keeps_it_private(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spoil: str
) -> None:
    asset_id, filed = await _filed(client, tmp_path)
    async with AsyncSessionLocal() as db:
        asset = await db.get(models.Asset, asset_id)
        if spoil == "private_folder":
            roots = (await db.scalars(select(models.WatchedRoot))).all()
            next(r for r in roots if not r.is_intake).local_only = True
        elif spoil == "private_around":  # not the innermost folder: it still keeps it
            db.add(models.WatchedRoot(name="Around", root_path=str(tmp_path), local_only=True))
        elif spoil == "found_private":
            asset.private_found = True
        elif spoil == "category":
            category = models.Category(name="Medical", is_sensitive=True)
            db.add(category)
            await db.flush()
            db.add(
                models.AssetLink(
                    asset_id=asset_id,
                    target_type=models.LinkTargetType.CATEGORY,
                    target_id=category.id,
                    confidence=1.0,
                )
            )
        elif spoil == "not_read":
            asset.read_sha256 = None
        elif spoil == "private_words":
            asset.extracted_text_preview = "Passport number AB1234567"
        elif spoil == "held_as_copy":
            db.add(_note(HELD_AS_COPY, asset_id=str(asset_id)))
        elif spoil == "opened_from_vault":
            db.add(_note("VAULT_UNSEAL", opened_asset_id=str(asset_id)))
        await db.commit()
    if spoil == "changed":
        filed.write_bytes(b"something else now")

    if spoil == "private_properties":  # only a passport number, and only in the properties
        monkeypatch.setattr(cloud_check, "words_outside_text", lambda _: "AB1234567")
    if spoil not in (
        "changed",
        "private_properties",
    ):  # seen without opening the file, so no button is offered
        offered = (await _row(client, asset_id))["cloud_release"]
        assert offered == (
            None if spoil.startswith("private_a") or spoil == "private_folder" else "kept"
        )
    refused = await client.post(f"/api/assets/{asset_id}/allow-cloud")

    assert refused.status_code == 409, refused.text
    assert await _block(asset_id) is not None
    if spoil not in ("held_as_copy", "opened_from_vault"):
        assert "local_only" in await _block(asset_id)
    else:
        assert "copy of a private file" in refused.text
    if spoil == "private_properties":
        assert "properties" in refused.text
    async with AsyncSessionLocal() as db:
        actions = await db.scalars(select(models.AuditLog.action_type))
        assert "INTAKE_RELEASED" not in actions.all()


@needs_database
async def test_a_filed_file_on_a_drive_that_is_out_is_not_missing(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset_id, filed = await _filed(client, tmp_path)
    away = tmp_path / "Site_away"
    filed.parent.rename(away)  # the drive is out: the folder cannot be looked into
    async with AsyncSessionLocal() as db:
        intake_root = await db.scalar(
            select(models.WatchedRoot).where(models.WatchedRoot.is_intake.is_(True))
        )
        await reconcile_root(db, intake_root)
        status = (await db.get(models.Asset, asset_id, populate_existing=True)).status
        assert status != models.AssetStatus.MISSING

        away.rename(filed.parent)
        filed.unlink()  # gone from a folder that is there: that is known
        await reconcile_root(db, intake_root)
        status = (await db.get(models.Asset, asset_id, populate_existing=True)).status
    assert status == models.AssetStatus.MISSING
