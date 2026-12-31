"""FastAPI route integration tests against a real PostgreSQL + pgvector database.

Opt-in: set RUN_DB_TESTS=1 and point DATABASE_URL at a *disposable* database whose
name contains "test" (all tables are dropped and recreated). CI runs these against
a pgvector service container. Redis and cloud LLMs are not needed.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Base
from app.db.session import create_tables_dev, engine
from app.main import app

_DB_NAME = make_url(settings.database_url).database or ""
_ENABLED = os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()

pytestmark = pytest.mark.skipif(
    not _ENABLED,
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Fresh schema per test; engine disposed so pooled connections never cross event loops."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as c:
        yield c
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def test_health_reports_database_and_pgvector(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/health")).json()
    assert body["database"] == "ok"
    assert body["pgvector"] == "ok"


async def test_roots_reconcile_dedup_quarantine_and_rollback(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    payload = b"zero-loss route test payload\n" * 500
    orig = tmp_path / "report.txt"
    dup = tmp_path / "report (1).txt"
    orig.write_bytes(payload)
    dup.write_bytes(payload)
    (tmp_path / "unique.txt").write_text("unique", encoding="utf-8")

    created = await client.post(
        "/api/roots", json={"name": "routes", "root_path": str(tmp_path), "local_only": True}
    )
    assert created.status_code == 201
    root_id = created.json()["id"]

    again = await client.post("/api/roots", json={"name": "dup", "root_path": str(tmp_path)})
    assert again.status_code == 409
    assert [r["id"] for r in (await client.get("/api/roots")).json()] == [root_id]

    patched = await client.patch(f"/api/roots/{root_id}", json={"use_polling": True})
    assert patched.status_code == 200
    assert patched.json()["use_polling"] is True

    rec = await client.post(f"/api/roots/{root_id}/reconcile")
    assert rec.status_code == 200
    assert rec.json()["stats"]["scanned"] == 3

    assets = (await client.get(f"/api/assets?root_id={root_id}")).json()
    assert {a["filename"] for a in assets} == {"report.txt", "report (1).txt", "unique.txt"}

    groups = (await client.get("/api/duplicates")).json()
    assert len(groups) == 1
    group = groups[0]
    assert group["match_type"] == "EXACT"
    assert group["reclaimable_bytes"] == len(payload)

    keep_id = next(m["asset_id"] for m in group["members"] if m["filename"] == "report.txt")
    resolved = await client.post(
        f"/api/duplicates/{group['id']}/resolve", json={"canonical_asset_id": keep_id}
    )
    assert resolved.status_code == 200
    assert orig.exists() and not dup.exists()
    assert any((tmp_path / ".solid_quarantine").rglob("*report (1).txt"))
    assert (await client.get("/api/duplicates")).json() == []

    logs = (await client.get("/api/audit?limit=10")).json()
    q_log = next(lg for lg in logs if lg["action_type"] == "QUARANTINE")
    rolled = await client.post(f"/api/audit/{q_log['id']}/rollback")
    assert rolled.status_code == 200
    assert dup.read_bytes() == payload

    summary = await client.get("/api/dashboard/summary")
    assert summary.status_code == 200


async def test_projects_categories_and_link_validation(client: httpx.AsyncClient) -> None:
    proj = await client.post("/api/projects", json={"name": "Alpha Launch"})
    assert proj.status_code == 201
    assert proj.json()["slug"] == "alpha-launch"
    assert (await client.post("/api/projects", json={"name": "Alpha Launch"})).status_code == 409
    assert len((await client.get("/api/projects")).json()) == 1

    cat = await client.post("/api/categories", json={"name": "Finance"})
    assert cat.status_code == 201
    assert (await client.post("/api/categories", json={"name": " finance "})).status_code == 409
    orphan = await client.post(
        "/api/categories", json={"name": "Tax", "parent_id": str(uuid.uuid4())}
    )
    assert orphan.status_code == 404

    link = await client.post(
        f"/api/assets/{uuid.uuid4()}/link",
        json={"target_type": "PROJECT", "target_id": proj.json()["id"]},
    )
    assert link.status_code == 404


async def test_unknown_ids_return_404(client: httpx.AsyncClient) -> None:
    missing = uuid.uuid4()
    assert (
        await client.patch(f"/api/roots/{missing}", json={"use_polling": True})
    ).status_code == 404
    assert (await client.delete(f"/api/roots/{missing}")).status_code == 404
    assert (await client.post(f"/api/roots/{missing}/reconcile")).status_code == 404
    assert (await client.post(f"/api/duplicates/{missing}/ignore")).status_code == 404
    assert (await client.get("/api/incidents")).status_code == 200


async def test_runtime_settings_drive_spend_cap(client: httpx.AsyncClient) -> None:
    current = (await client.get("/api/settings/runtime")).json()
    assert current["daily_api_spend_cap_usd"]["overridden"] is False

    ok = await client.patch(
        "/api/settings/runtime", json={"values": {"daily_api_spend_cap_usd": 5}}
    )
    assert ok.status_code == 200
    assert ok.json()["daily_api_spend_cap_usd"]["value"] == 5.0
    assert (await client.get("/api/usage/today")).json()["daily_cap_usd"] == 5.0
    assert (await client.get("/api/usage/breakdown")).json()["daily_cap_usd"] == 5.0

    bad = await client.patch(
        "/api/settings/runtime", json={"values": {"daily_api_spend_cap_usd": 500}}
    )
    assert bad.status_code == 422
    unknown = await client.patch("/api/settings/runtime", json={"values": {"enable_local_gpu": 0}})
    assert unknown.status_code == 422

    reset = await client.patch(
        "/api/settings/runtime", json={"values": {"daily_api_spend_cap_usd": None}}
    )
    assert reset.json()["daily_api_spend_cap_usd"]["overridden"] is False


async def test_drives_detail_and_hash_verification(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from app.db.session import AsyncSessionLocal
    from app.services.storage_volumes import verify_volume

    good = tmp_path / "good.txt"
    rotten = tmp_path / "rotten.txt"
    good.write_bytes(b"stable bytes")
    rotten.write_bytes(b"original bytes")
    root_id = (
        await client.post("/api/roots", json={"name": "vol", "root_path": str(tmp_path)})
    ).json()["id"]
    await client.post(f"/api/roots/{root_id}/reconcile")

    drives = (await client.get("/api/drives?refresh=true")).json()
    detail = None
    for d in drives:
        body = (await client.get(f"/api/drives/{d['id']}")).json()
        if any(r["id"] == root_id for r in body.get("roots", [])):
            detail = body
    assert detail is not None and detail["is_online"]
    root_row = next(r for r in detail["roots"] if r["id"] == root_id)
    assert root_row["files"] == 2

    async with AsyncSessionLocal() as db:
        first = await verify_volume(db, uuid.UUID(detail["id"]))
    assert first["baselined"] + first["ok"] == 2

    # Same timestamp, different bytes = silent corruption.
    stat = rotten.stat()
    rotten.write_bytes(b"bitrot  bytes!")
    os.utime(rotten, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    async with AsyncSessionLocal() as db:
        report = await verify_volume(db, uuid.UUID(detail["id"]))
    assert report["ok"] == 1
    assert report["corrupt"] == 1
    assert any(p.endswith("rotten.txt") for p in report["corrupt_paths"])
    incidents = (await client.get("/api/incidents")).json()
    assert any(i["error_code"] == "SHA256_MISMATCH" for i in incidents)


async def test_backup_schedules_snapshots_and_restore_drill(client: httpx.AsyncClient) -> None:
    schedules = (await client.get("/api/backup/schedules")).json()
    assert {s["kind"] for s in schedules} == {"FULL_BACKUP", "RESTIC_CHECK", "RESTIC_SNAPSHOT"}
    nightly = next(s for s in schedules if s["kind"] == "FULL_BACKUP")
    assert nightly["enabled"] and nightly["next_run_at"]

    off = await client.patch(
        f"/api/backup/schedules/{nightly['id']}", json={"enabled": False, "hour": 23}
    )
    assert off.json()["enabled"] is False and off.json()["hour"] == 23
    assert off.json()["next_run_at"] is None
    bad = await client.patch(f"/api/backup/schedules/{nightly['id']}", json={"hour": 24})
    assert bad.status_code == 422

    assert (await client.get("/api/backup/snapshots")).json() == []
    missing = await client.post(f"/api/backup/snapshots/{uuid.uuid4()}/restore-test")
    assert missing.status_code == 404


async def test_backup_place_setting_suggestions_keep_setting_and_restic_setup(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.backups import runner as backup_runner

    watched = tmp_path / "watched"
    watched.mkdir()
    place = tmp_path / "place"
    place.mkdir()
    await client.post("/api/roots", json={"name": "w", "root_path": str(watched)})
    monkeypatch.setattr(backup_runner, "has_secret", lambda name: False)

    status = (await client.get("/api/backup/status")).json()
    assert status["configured_target"] is None and status["method"]["method"] == "off"
    assert status["keep_db_copies"] == 14

    assert (
        await client.patch("/api/backup/target", json={"path": str(tmp_path / "no")})
    ).status_code == 422
    inside = await client.patch("/api/backup/target", json={"path": str(watched)})
    assert inside.status_code == 422 and "watched folder" in inside.json()["detail"]
    ok = await client.patch("/api/backup/target", json={"path": str(place)})
    assert ok.status_code == 200 and ok.json()["configured_target"] == str(place.resolve())
    cleared = await client.patch("/api/backup/target", json={"path": ""})
    assert cleared.json()["configured_target"] is None

    sugg = (await client.get("/api/backup/target/suggestions")).json()
    assert "drives" in sugg and "cloud_folders" in sugg

    assert (
        await client.patch("/api/backup/settings", json={"keep_db_copies": 0})
    ).status_code == 422
    assert (
        await client.patch("/api/backup/settings", json={"keep_db_copies": 366})
    ).status_code == 422
    assert (await client.patch("/api/backup/settings", json={"keep_db_copies": 30})).json() == {
        "keep_db_copies": 30
    }
    assert (await client.get("/api/backup/status")).json()["keep_db_copies"] == 30

    # restic setup needs the confirm header and a backup place.
    assert (await client.post("/api/backup/restic/setup")).status_code == 422
    no_place = await client.post("/api/backup/restic/setup", headers={"X-Solid-Confirm": "setup"})
    assert no_place.status_code == 400
    await client.patch("/api/backup/target", json={"path": str(place)})
    monkeypatch.setattr(
        "app.modules.backups.routes.setup_restic",
        lambda target, install: {
            "status": "ok",
            "repository": backup_runner.restic_repo_for_target(target, install),
            "recovery_key": "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE-FFFFF",
        },
    )
    monkeypatch.setattr("app.modules.backups.routes.shutil.which", lambda n: "/bin/restic")
    done = await client.post("/api/backup/restic/setup", headers={"X-Solid-Confirm": "setup"})
    assert done.status_code == 200 and done.json()["recovery_key"].count("-") == 5
    monkeypatch.setattr(backup_runner.settings, "restic_repository", "elsewhere")
    named = await client.post("/api/backup/restic/setup", headers={"X-Solid-Confirm": "setup"})
    assert named.status_code == 409


async def test_vault_seal_rejects_shred_requests(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/vault/seal",
        json={"asset_id": str(uuid.uuid4()), "shred_original": True, "confirm_token": "x"},
    )
    assert resp.status_code == 422 and "Shredding was removed" in resp.json()["detail"]


async def test_ingestion_drop_and_global_watcher_pause(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    root_id = (
        await client.post("/api/roots", json={"name": "drop", "root_path": str(tmp_path)})
    ).json()["id"]
    (tmp_path / "memo.txt").write_text("existing", encoding="utf-8")

    dropped = await client.post(
        f"/api/roots/{root_id}/drop", files={"file": ("memo.txt", b"dropped bytes", "text/plain")}
    )
    assert dropped.status_code == 201
    assert dropped.json()["filename"] == "memo_1.txt"
    assert (tmp_path / "memo.txt").read_text(encoding="utf-8") == "existing"
    assert (tmp_path / "memo_1.txt").read_bytes() == b"dropped bytes"

    await client.post(f"/api/roots/{root_id}/reconcile")
    days = (await client.get("/api/analytics/ingestion?days=7")).json()
    assert len(days) == 7 and days[-1]["files"] == 2

    paused = (await client.post("/api/watcher/pause-all", json={"paused": True})).json()
    assert paused["paused"] is True and paused["enabled_roots"] == 0
    blocked = await client.post(f"/api/roots/{root_id}/drop", files={"file": ("x.txt", b"x")})
    assert blocked.status_code == 400
    resumed = (await client.post("/api/watcher/pause-all", json={"paused": False})).json()
    assert resumed["paused"] is False and resumed["enabled_roots"] == 1


async def test_approval_workflow_storage_opens_on_server_loop(client: httpx.AsyncClient) -> None:
    """The LangGraph checkpointer (psycopg) must connect on the loop the server and worker use."""
    from app.event_loop import new_event_loop
    from app.modules.sorting.workflow import compiled_graph_session

    async def open_session() -> None:
        async with compiled_graph_session():
            pass

    def run() -> None:
        with asyncio.Runner(loop_factory=new_event_loop) as runner:
            runner.run(open_session())

    await asyncio.to_thread(run)


async def test_first_workflow_runs_can_start_together(client: httpx.AsyncClient) -> None:
    """Several files indexed at once must not collide while creating the checkpoint tables."""
    from app.event_loop import new_event_loop
    from app.modules.sorting import workflow

    async def open_session() -> None:
        async with workflow.compiled_graph_session():
            pass

    async def open_many() -> None:
        import psycopg

        async with await psycopg.AsyncConnection.connect(
            workflow._psycopg_dsn(), autocommit=True
        ) as conn:
            await conn.execute(
                "DROP TABLE IF EXISTS checkpoints, checkpoint_blobs, "
                "checkpoint_writes, checkpoint_migrations"
            )
        workflow._checkpoint_ready.clear()
        await asyncio.wait_for(asyncio.gather(*(open_session() for _ in range(5))), 60)

    def run() -> None:
        with asyncio.Runner(loop_factory=new_event_loop) as runner:
            runner.run(open_many())

    await asyncio.to_thread(run)


async def _add_root(client: httpx.AsyncClient, folder: Path) -> str:
    created = await client.post(
        "/api/roots", json={"name": folder.name, "root_path": str(folder), "local_only": True}
    )
    assert created.status_code == 201
    root_id = created.json()["id"]
    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200
    return root_id


async def test_removing_a_folder_with_history_keeps_files_and_history(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from datetime import date

    from sqlalchemy import select

    from app.db.models import ActionProposal, Asset, AssetLink, AuditLog, ProposalActionType
    from app.db.models_expiry import TrackedExpiry
    from app.db.session import AsyncSessionLocal
    from app.services.executor import SafeExecutor

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "passport.txt").write_text("same bytes " * 100, encoding="utf-8")
    (folder / "passport (1).txt").write_text("same bytes " * 100, encoding="utf-8")
    root_id = await _add_root(client, folder)
    assert len((await client.get("/api/duplicates")).json()) == 1

    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.filename == "passport.txt"))
        assert asset is not None
        proposal = ActionProposal(asset_id=asset.id, action_type=ProposalActionType.MOVE)
        db.add_all(
            [
                proposal,
                AssetLink(asset_id=asset.id, target_type="CATEGORY", target_id=uuid.uuid4()),
                TrackedExpiry(asset_id=asset.id, title="Passport", expires_on=date(2030, 1, 1)),
            ]
        )
        await db.commit()
        proposal_id = proposal.id
        moved = await SafeExecutor.move_asset(
            db, asset, folder / "filed" / "passport.txt", proposal_id=proposal_id
        )
        moved_id = moved.id

    assert (await client.delete(f"/api/roots/{root_id}")).status_code == 204

    assert (await client.get("/api/roots")).json() == []
    assert (await client.get("/api/assets")).json() == []
    assert (await client.get("/api/duplicates")).json() == []
    assert (folder / "filed" / "passport.txt").exists()
    assert (folder / "passport (1).txt").exists()
    async with AsyncSessionLocal() as db:
        entry = await db.get(AuditLog, moved_id)
        assert entry is not None and entry.details["removed_proposal_id"] == str(proposal_id)
        expiry = await db.scalar(select(TrackedExpiry))
        assert expiry is not None and expiry.asset_id is None

    # The history is still usable: the move can be undone after the folder was removed.
    assert (await client.post(f"/api/audit/{moved_id}/rollback")).status_code == 200
    assert (folder / "passport.txt").exists()


async def test_removing_a_folder_keeps_files_that_another_folder_watches(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    parent, child, other = tmp_path / "parent", tmp_path / "parent" / "child", tmp_path / "other"
    child.mkdir(parents=True)
    other.mkdir()
    (child / "kept.txt").write_text("kept " * 100, encoding="utf-8")
    (parent / "gone.txt").write_text("twin " * 100, encoding="utf-8")
    (other / "twin.txt").write_text("twin " * 100, encoding="utf-8")
    parent_id = await _add_root(client, parent)
    child_id = await _add_root(client, child)
    other_id = await _add_root(client, other)
    assert len((await client.get("/api/duplicates")).json()) == 1

    assert (await client.delete(f"/api/roots/{parent_id}")).status_code == 204

    names = {
        root: {a["filename"] for a in (await client.get(f"/api/assets?root_id={root}")).json()}
        for root in (child_id, other_id)
    }
    assert names == {child_id: {"kept.txt"}, other_id: {"twin.txt"}}
    assert len((await client.get("/api/assets")).json()) == 2
    assert (await client.get("/api/duplicates")).json() == []  # only one copy still tracked


async def _link_to_project(client: httpx.AsyncClient, folder: Path, names: list[str]) -> list[dict]:
    """Create files, watch the folder, and file each one into one project from the Inbox."""
    folder.mkdir()
    for number, name in enumerate(names):
        (folder / name).write_text(f"file {number} " * (number + 5), encoding="utf-8")
    await _add_root(client, folder)
    project = (await client.post("/api/projects", json={"name": "Home"})).json()
    for asset in (await client.get("/api/assets")).json():
        linked = await client.post(
            f"/api/assets/{asset['id']}/link",
            json={"target_type": "PROJECT", "target_id": project["id"]},
        )
        assert linked.status_code == 200
    return (await client.get("/api/rules")).json()


async def test_shared_word_suggests_a_rule_that_waits_to_be_switched_on(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from app.db.session import AsyncSessionLocal
    from app.modules.rules import suggest

    folder = tmp_path / "Downloads"
    rules = await _link_to_project(
        client, folder, ["invoice_01.txt", "invoice_02.txt", "invoice_03.txt"]
    )

    assert [(r["keyword_any"], r["enabled"]) for r in rules] == [(["invoice"], False)]

    (folder / "invoice_04.txt").write_text("fourth " * 50, encoding="utf-8")
    (folder / "holiday.txt").write_text("unrelated " * 40, encoding="utf-8")
    root_id = (await client.get("/api/roots")).json()[0]["id"]
    await client.post(f"/api/roots/{root_id}/reconcile")
    before = (await client.post("/api/rules/simulate", json={})).json()
    assert before["matched_count"] == 0

    async with AsyncSessionLocal() as db:
        await suggest.suggest_and_check(db)  # no switching on before it was checked
    assert (await client.patch(f"/api/rules/{rules[0]['id']}/toggle")).json()["enabled"] is True
    after = (await client.post("/api/rules/simulate", json={})).json()
    assert {m["filename"] for m in after["matches"]} == {
        "invoice_01.txt",
        "invoice_02.txt",
        "invoice_03.txt",
        "invoice_04.txt",
    }


async def test_files_without_a_shared_word_suggest_nothing(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    names = ["holiday.txt", "budget.txt", "scan_01.txt", "scan_02.txt"]
    assert await _link_to_project(client, tmp_path / "Downloads", names) == []


async def test_approving_moves_teaches_from_the_folder_the_files_arrived_in(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from sqlalchemy import select

    from app.db.models import ActionProposal, Asset, ProposalActionType
    from app.db.session import AsyncSessionLocal
    from app.modules.sorting.nodes import execute_approved_node
    from app.services.approvals import file_fingerprint

    folder = tmp_path / "Downloads"
    folder.mkdir()
    (folder / "water bill 1.txt").write_text("one " * 30, encoding="utf-8")
    (folder / "water bill 2.txt").write_text("two " * 40, encoding="utf-8")
    (folder / "water bill 3.txt").write_text("three " * 50, encoding="utf-8")
    await _add_root(client, folder)
    project = (await client.post("/api/projects", json={"name": "Home"})).json()

    async with AsyncSessionLocal() as db:
        for asset in (await db.scalars(select(Asset).order_by(Asset.filename))).all():
            proposal = ActionProposal(
                asset_id=asset.id,
                action_type=ProposalActionType.MOVE,
                payload={
                    "source_path": asset.full_path,
                    "destination_path": str(folder / "Filed" / asset.filename),
                    "target_type": "PROJECT",
                    "target_id": project["id"],
                    **await file_fingerprint(asset),  # approval refuses a file it cannot recognise
                },
            )
            db.add(proposal)
            await db.commit()
            result = await execute_approved_node(
                {"proposal_id": str(proposal.id), "human_decision": {"approved": True}}
            )
            assert result["final_status"] == "EXECUTED"

    rules = (await client.get("/api/rules")).json()
    assert [(r["path_prefix"], r["keyword_any"], r["enabled"]) for r in rules] == [
        (str(folder.resolve()), ["bill", "water"], False)
    ]


async def test_scans_wait_for_a_reader_then_are_read_without_changing_status(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    from app.services import ocr
    from app.workers import arq_worker

    folder = tmp_path / "Scans"
    folder.mkdir()
    Image.new("RGB", (1200, 800), "white").save(folder / "receipt.png")
    (folder / "notes.txt").write_text("plain notes " * 20, encoding="utf-8")
    await _add_root(client, folder)
    assets = {a["filename"]: a["id"] for a in (await client.get("/api/assets")).json()}

    class Reader:
        name, label = "fake", "Fake reader"

        def read(self, images: list[Path]) -> list[str]:
            return ["Receipt total 12.40"]

    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: None)
    for asset_id in assets.values():
        await arq_worker.extract_and_embed_job({}, asset_id)

    async def details(name: str) -> dict:
        from app.db.models import Asset
        from app.db.session import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            asset = await db.get(Asset, uuid.UUID(assets[name]))
            return {
                "source": asset.text_source,
                "text": asset.extracted_text_preview,
                "status": asset.status.value,
            }

    assert (await details("receipt.png"))["source"] == ocr.SOURCE_WAITING
    assert (await details("notes.txt"))["source"] == ocr.SOURCE_FILE
    assert (await arq_worker.read_waiting_files_job({}))["status"] == "skipped"

    monkeypatch.setattr(ocr, "light_engine", Reader)
    monkeypatch.setattr(arq_worker, "can_read_scans", lambda: True)
    assert (await arq_worker.read_waiting_files_job({}))["read"] == 1
    assert await details("receipt.png") == {
        "source": "fake",
        "text": "Receipt total 12.40",
        "status": "INDEXED",
    }


async def test_audio_waits_for_the_transcriber_then_is_transcribed_one_at_a_time(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.models import Asset
    from app.db.session import AsyncSessionLocal
    from app.services.ocr import OcrOutcome
    from app.services.transcription import SOURCE_WAITING
    from app.workers import arq_worker

    folder = tmp_path / "Recordings"
    folder.mkdir()
    (folder / "meeting.mp3").write_bytes(b"ID3" + b"\0" * 64)
    await _add_root(client, folder)
    asset_id = (await client.get("/api/assets")).json()[0]["id"]

    monkeypatch.setattr(arq_worker, "transcriber_ready", lambda: False)
    await arq_worker.extract_and_embed_job({}, asset_id)

    async def details() -> dict:
        async with AsyncSessionLocal() as db:
            asset = await db.get(Asset, uuid.UUID(asset_id))
            return {
                "source": asset.text_source,
                "text": asset.extracted_text_preview,
                "status": asset.status.value,
            }

    assert (await details())["source"] == SOURCE_WAITING
    assert (await arq_worker.transcribe_waiting_files_job({}))["reason"] == "no_transcriber"

    heard: list[str] = []

    async def fake_transcribe(path: str) -> OcrOutcome:
        heard.append(Path(path).name)
        return OcrOutcome("Budget meeting about the new roof", "whisper")

    monkeypatch.setattr(arq_worker, "transcriber_ready", lambda: True)
    monkeypatch.setattr(arq_worker, "transcribe", fake_transcribe)
    assert (await arq_worker.transcribe_waiting_files_job({}))["transcribed"] == 1
    assert await details() == {
        "source": "whisper",
        "text": "Budget meeting about the new roof",
        "status": "INDEXED",
    }
    assert (await arq_worker.transcribe_waiting_files_job({}))["transcribed"] == 0
    assert heard == ["meeting.mp3"]


async def test_search_by_meaning_compares_only_one_model_and_rebuilds_old_vectors(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import select

    from app.db.models import Asset, AssetChunk
    from app.db.session import AsyncSessionLocal
    from app.services import embeddings
    from app.workers import arq_worker

    folder = tmp_path / "Papers"
    folder.mkdir()
    (folder / "power_invoice.txt").write_text(
        "Energy company invoice, total 91 euros. " * 5, encoding="utf-8"
    )
    (folder / "pasta.txt").write_text("Tomato and basil pasta with garlic. " * 5, encoding="utf-8")
    await _add_root(client, folder)
    for asset in (await client.get("/api/assets")).json():
        await arq_worker.extract_and_embed_job({}, asset["id"])  # no search model yet

    async def search(query: str) -> list[str]:
        hits = await client.post("/api/search", json={"query": query})
        return [hit["filename"] for hit in hits.json()]

    assert await search("electricity bill") == []  # keywords only: no shared words

    def fake_small_model(texts: list[str], *, query: bool) -> list[list[float]]:
        """Money texts point one way, everything else another."""
        money = ("invoice", "bill", "euros")
        return [
            embeddings.pad([1.0, 0.0] if any(w in t.lower() for w in money) else [0.0, 1.0])
            for t in texts
        ]

    monkeypatch.setattr(embeddings, "_choose", lambda: embeddings.SMALL_MODEL)
    monkeypatch.setattr(embeddings, "_active", {})
    monkeypatch.setattr(embeddings.small_embedder, "embed", fake_small_model)
    # Before the rebuild no file has small-model vectors, so meaning search finds nothing.
    assert await search("electricity bill") == []

    result = await arq_worker.refresh_search_index_job({})
    assert result == {"status": "ok", "updated": 2, "model": embeddings.SMALL_MODEL}
    assert (await search("electricity bill"))[0] == "power_invoice.txt"
    assert (await arq_worker.refresh_search_index_job({}))["updated"] == 0

    async with AsyncSessionLocal() as db:
        models = set((await db.scalars(select(Asset.embedding_model))).all())
        chunk_models = set((await db.scalars(select(AssetChunk.embedding_model))).all())
    assert models == chunk_models == {embeddings.SMALL_MODEL}

    # A vector from another model is never compared with small-model questions.
    async with AsyncSessionLocal() as db:
        invoice = await db.scalar(select(Asset).where(Asset.filename == "power_invoice.txt"))
        invoice.embedding_model = embeddings.GPU_MODEL
        for chunk in await db.scalars(select(AssetChunk).where(AssetChunk.asset_id == invoice.id)):
            chunk.embedding_model = embeddings.GPU_MODEL
        await db.commit()
    assert "power_invoice.txt" not in await search("electricity bill")


class _WorkerRedis:
    """Enough of ARQ's Redis for the reading job: no GPU pause, records jobs and status."""

    def __init__(self) -> None:
        self.enqueued: list[tuple] = []
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> bytes | None:
        value = self.values.get(key)
        return value.encode() if value else None

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.values[key] = value

    async def enqueue_job(self, *args, **kwargs) -> None:
        self.enqueued.append(args)


async def _assets_by_name(client: httpx.AsyncClient) -> dict[str, dict]:
    return {a["filename"]: a for a in (await client.get("/api/assets?limit=500")).json()}


async def test_folder_levels_decide_how_much_work_each_file_gets(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.workers import arq_worker

    monkeypatch.setattr(settings, "max_read_file_mb", 1)
    folder = tmp_path / "Docs"
    files = {
        "letter.txt": "Dear landlord",
        "Archive/old.txt": "Minutes from 2019",
        "Junk/cache.txt": "temporary",
        "Apps/setup.exe": "MZ binary",
        "huge.log": "x" * (2 * 1024 * 1024),
    }
    for rel, body in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(body, encoding="utf-8")

    created = await client.post(
        "/api/roots",
        json={
            "name": "Docs",
            "root_path": str(folder),
            "local_only": True,
            "folder_levels": {"Archive": "read", str(folder / "Junk"): "skip"},
        },
    )
    assert created.status_code == 201
    root = created.json()
    assert root["processing_level"] == "full"
    assert root["folder_levels"] == {"Archive": "read", "Junk": "skip"}
    assert root["system_folder"] is False
    outside = await client.patch(
        f"/api/roots/{root['id']}", json={"folder_levels": {str(tmp_path / "Other"): "read"}}
    )
    assert outside.status_code == 422

    assert (await client.post(f"/api/roots/{root['id']}/reconcile")).json()["stats"]["scanned"] == 4
    assets = await _assets_by_name(client)
    assert "cache.txt" not in assets  # skipped folder
    assert {n: (a["work_level"], a["status"]) for n, a in assets.items()} == {
        "letter.txt": ("full", "NEW"),
        "old.txt": ("read", "NEW"),
        "setup.exe": ("list", "INDEXED"),  # programs are listed, never opened
        "huge.log": ("list", "INDEXED"),  # bigger than the limit
    }

    # Reading happens in a background batch; only "full" files go on to AI sorting.
    redis = _WorkerRedis()
    result = await arq_worker.read_new_files_job({"redis": redis})
    assert result == {"status": "ok", "read": 2, "waiting": 0}
    classify = [args[1] for args in redis.enqueued if args[0] == "classify_asset_job"]
    assert classify == [assets["letter.txt"]["id"]]
    assets = await _assets_by_name(client)
    assert assets["letter.txt"]["status"] == assets["old.txt"]["status"] == "INDEXED"

    # Raising a level reads what was only listed; skipping a folder keeps what it had.
    monkeypatch.setattr(settings, "max_read_file_mb", 500)
    await client.patch(
        f"/api/roots/{root['id']}",
        json={"folder_levels": {"Archive": "list", "Junk": "full", "Apps": "skip"}},
    )
    await client.post(f"/api/roots/{root['id']}/reconcile")
    assets = await _assets_by_name(client)
    assert (assets["huge.log"]["work_level"], assets["huge.log"]["status"]) == ("full", "NEW")
    assert (assets["old.txt"]["work_level"], assets["old.txt"]["status"]) == ("list", "INDEXED")
    assert assets["cache.txt"]["status"] == "NEW"
    assert assets["setup.exe"]["status"] == "INDEXED"  # still on disk: not marked missing

    # A file listed before its folder was skipped is not read afterwards.
    await client.patch(f"/api/roots/{root['id']}", json={"folder_levels": {"Junk": "skip"}})
    result = await arq_worker.read_new_files_job({"redis": _WorkerRedis()})
    assets = await _assets_by_name(client)
    assert (assets["cache.txt"]["work_level"], assets["cache.txt"]["status"]) == ("list", "INDEXED")
    assert assets["huge.log"]["status"] == "INDEXED"


async def test_background_work_waits_for_the_schedule_and_pause(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from app.api import routes_workload
    from app.services import workload
    from app.workers import arq_worker

    redis = _WorkerRedis()

    async def last_check() -> dict | None:
        raw = redis.values.get(workload.WORKLOAD_STATUS_KEY)
        return json.loads(raw) if raw else None

    async def no_pool(*_a, **_k):
        raise ConnectionError("no worker in tests")

    monkeypatch.setattr(routes_workload, "_last_check", last_check)
    monkeypatch.setattr("app.services.job_queue.create_pool", no_pool)

    status = (await client.get("/api/workload")).json()
    assert (status["schedule"], status["approval_mode"], status["state"]) == (
        "idle",
        "auto",
        "up_to_date",
    )
    bad = await client.patch("/api/workload", json={"schedule": "sometimes"})
    assert bad.status_code == 422
    changed = await client.patch("/api/workload", json={"schedule": "night"})
    assert changed.json()["schedule"] == "night"

    folder = tmp_path / "Notes"
    folder.mkdir()
    (folder / "note.txt").write_text("call the plumber", encoding="utf-8")
    await _add_root(client, folder)
    assert (await client.get("/api/workload")).json()["waiting_to_read"] == 1

    monkeypatch.setattr(settings, "workload_guard_enabled", True)
    monkeypatch.setattr(workload, "on_battery", lambda: False)
    monkeypatch.setattr(workload, "is_night", lambda now=None: False)
    monkeypatch.setattr(workload, "others_cpu_percent", lambda _s=1.0: 1.0)
    # Past the first hours of a folder, when nothing of it is read ahead of the schedule.
    monkeypatch.setattr(arq_worker, "FIRST_HOURS", 0)
    waiting = await arq_worker.read_new_files_job({"redis": redis})
    assert waiting == {"status": "waiting", "reason": "night", "waiting": 1}
    status = (await client.get("/api/workload")).json()
    assert status["state"] == "waiting"
    assert status["reason"] == "Waiting for night (10 PM to 7 AM)."

    # Pausing everything wins even over "Run now".
    await client.post("/api/watcher/pause-all", json={"paused": True})
    assert (await client.post("/api/workload/run-now")).json()["run_now_until"]
    assert (await client.get("/api/workload")).json()["state"] == "paused"
    paused = await arq_worker.read_new_files_job({"redis": redis})
    assert paused["reason"] == "paused"

    await client.post("/api/watcher/pause-all", json={"paused": False})
    done = await arq_worker.read_new_files_job({"redis": redis})  # "Run now" is still on
    assert done == {"status": "ok", "read": 1, "waiting": 0}
    status = (await client.get("/api/workload")).json()
    assert (status["state"], status["waiting_to_read"], status["read"]) == ("up_to_date", 0, 1)


async def test_two_reading_rounds_at_once_read_and_sort_a_file_once(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Run now" can start a second round beside the scheduled one: both list the same files."""
    from app.workers import arq_worker

    folder = tmp_path / "Notes"
    folder.mkdir()
    (folder / "note.txt").write_text("call the plumber", encoding="utf-8")
    await _add_root(client, folder)
    redis = _WorkerRedis()
    publish = arq_worker._publish_status

    async def slow_publish(*args) -> None:  # both have listed the files before either reads
        await asyncio.sleep(0.3)
        await publish(*args)

    monkeypatch.setattr(arq_worker, "_publish_status", slow_publish)

    rounds = await asyncio.gather(
        arq_worker.read_new_files_job({"redis": redis}),
        arq_worker.read_new_files_job({"redis": redis}),
    )

    assert sorted(r.get("read", 0) for r in rounds) == [0, 1]
    assert [args[0] for args in redis.enqueued].count("classify_asset_job") == 1


async def test_manual_mode_waits_for_approval_and_approves_links_in_bulk(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.event_loop import new_event_loop
    from app.modules.sorting import workflow

    folder = tmp_path / "Bills"
    folder.mkdir()
    for name in ("gas.txt", "water.txt", "phone.txt"):
        (folder / name).write_text(f"{name} bill", encoding="utf-8")
    await _add_root(client, folder)
    project = (await client.post("/api/projects", json={"name": "Home"})).json()
    mode = await client.patch("/api/workload", json={"approval_mode": "manual"})
    assert mode.json()["approval_mode"] == "manual"
    assets = list((await _assets_by_name(client)).values())

    async def confident(state: dict) -> dict:
        return {
            "classification": {
                "target_type": "PROJECT",
                "target_id": project["id"],
                "confidence": 0.95,
                "summary": "A household bill",
                "tags": ["bill"],
                "rationale": "Household bills belong to Home",
            },
            "classification_source": "LOCAL_GPU",
        }

    monkeypatch.setattr(workflow, "local_vlm_classify_node", confident)

    def on_server_loop(coro_fn) -> object:
        """LangGraph's checkpoint store needs the loop the server and worker use."""

        async def wrapped() -> object:
            try:
                return await coro_fn()
            finally:
                await engine.dispose()

        with asyncio.Runner(loop_factory=new_event_loop) as runner:
            return runner.run(wrapped())

    async def classify_all() -> list[dict]:
        return [await workflow.run_file_workflow(a["id"]) for a in assets]

    await engine.dispose()
    results = await asyncio.to_thread(on_server_loop, classify_all)
    assert {r["final_status"] for r in results} == {"AWAITING_APPROVAL"}

    proposals = (await client.get("/api/proposals")).json()
    assert len(proposals) == 3
    assert {p["action_type"] for p in proposals} == {"LINK"}
    assert {p["payload"]["target_name"] for p in proposals} == {"Home"}
    assert {a["status"] for a in (await _assets_by_name(client)).values()} == {"INBOX"}

    keep_out = proposals[0]["id"]
    ids = [p["id"] for p in proposals[1:]]

    async def decide() -> tuple[dict, dict]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"X-Solid-Request": "1"},
        ) as c:
            approved = await c.post(
                "/api/proposals/decide-batch", json={"proposal_ids": ids, "approved": True}
            )
            rejected = await c.post(
                "/api/proposals/decide-batch", json={"proposal_ids": [keep_out], "approved": False}
            )
            return approved.json(), rejected.json()

    await engine.dispose()
    approved, rejected = await asyncio.to_thread(on_server_loop, decide)
    assert approved["decided"] == 2 and approved["skipped"] == []
    assert rejected["decided"] == 1
    statuses = {a["id"]: a["status"] for a in (await _assets_by_name(client)).values()}
    assert sorted(statuses.values()) == ["INBOX", "LINKED", "LINKED"]
    rejected_asset = next(p["asset_id"] for p in proposals if p["id"] == keep_out)
    assert statuses[rejected_asset] == "INBOX"
    assert (await client.get("/api/proposals")).json() == []


async def test_similar_photos_are_compared_inside_postgres(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from sqlalchemy import select

    from app.db.models import Asset
    from app.db.session import AsyncSessionLocal
    from app.modules.duplicates import near as near_dedup

    folder = tmp_path / "Photos"
    folder.mkdir()
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        (folder / name).write_text(f"photo stand-in {name}", encoding="utf-8")
    await _add_root(client, folder)

    hashes = {
        "a.txt": "ffffffffffffffff",
        "b.txt": "fffffffffffffff0",  # 4 bits away: similar
        "c.txt": "0000000000000000",  # 64 bits away: different
        "d.txt": "not-a-hash",  # malformed: ignored, never an error
    }
    async with AsyncSessionLocal() as db:
        assets = {a.filename: a for a in (await db.scalars(select(Asset))).all()}
        for name, value in hashes.items():
            assets[name].perceptual_hash = value
        await db.commit()
        matches = await near_dedup._sql_near_images(db, assets["a.txt"], 4, 5)
    assert [(m.filename, round(score, 4)) for m, score in matches] == [("b.txt", 0.9375)]


async def test_project_chat_keeps_private_files_off_the_cloud(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.chat import rag as project_rag
    from app.workers import arq_worker

    private = tmp_path / "Private"
    private.mkdir()
    (private / "statement.txt").write_text(
        "Quarterly bank statement, account balance 4411 euros. " * 4, encoding="utf-8"
    )
    await _add_root(client, private)  # local_only
    normal = tmp_path / "Garden"
    normal.mkdir()
    (normal / "plan.txt").write_text(
        "Garden plan: tomatoes along the south fence, basil between them. " * 4,
        encoding="utf-8",
    )
    created = await client.post(
        "/api/roots", json={"name": "Garden", "root_path": str(normal), "local_only": False}
    )
    root_id = created.json()["id"]
    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200
    for asset in (await client.get("/api/assets")).json():
        await arq_worker.extract_and_embed_job({}, asset["id"])

    asked: list[str] = []

    async def fake_claude(question: str, context: str, answer, files, about) -> tuple[str, str]:
        asked.append(context)
        return "Tomatoes go along the south fence [1].", "claude-haiku-5-5"

    async def no_local_ai(model: str) -> bool:
        return False

    monkeypatch.setattr(project_rag.settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(project_rag, "_ask_claude", fake_claude)
    monkeypatch.setattr(project_rag, "local_ai_ready", no_local_ai)

    garden = (
        await client.post("/api/chat/ask", json={"question": "where do the tomatoes go"})
    ).json()
    assert garden["method"] == "claude" and garden["is_private_local"] is False
    assert [c["filename"] for c in garden["citations"]] == ["plan.txt"]
    assert len(asked) == 1 and "4411" not in asked[0]

    bank = (await client.post("/api/chat/ask", json={"question": "bank account balance"})).json()
    assert bank["method"] == "passages" and bank["is_private_local"] is True
    assert bank["note"] and "statement.txt" in [c["filename"] for c in bank["citations"]]
    assert len(asked) == 1  # the private question never reached the cloud


async def test_correcting_an_expiry_marks_it_checked_and_scans_keep_it(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from sqlalchemy import select

    from app.db.models import Asset
    from app.db.session import AsyncSessionLocal

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "car_insurance.txt").write_text("Policy End: 2027-03-01\n" * 5, encoding="utf-8")
    await _add_root(client, folder)
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.filename == "car_insurance.txt"))
        assert asset is not None
        asset.extracted_text_preview = "Car insurance policy.\nPolicy End: 2027-03-01"
        await db.commit()
        asset_id = str(asset.id)

    scanned = await client.post(f"/api/expiries/scan/{asset_id}?use_ai=false")
    assert scanned.status_code == 200
    assert scanned.json()["found"] is True and scanned.json()["method"] == "patterns"
    assert scanned.json()["expires_on"] == "2027-03-01"
    row_id = scanned.json()["id"]
    row = (await client.get("/api/expiries?include_all=true")).json()[0]
    assert row["verified_by_user"] is False

    fixed = await client.patch(
        f"/api/expiries/{row_id}", json={"expires_on": "2027-04-15", "reminder_days_before": 30}
    )
    assert fixed.status_code == 200
    assert fixed.json()["verified_by_user"] is True
    assert fixed.json()["reminder_days_before"] == 30

    again = await client.post(f"/api/expiries/scan/{asset_id}?use_ai=false")
    assert again.json()["expires_on"] == "2027-04-15"  # the user's date was not overwritten
    rows = (await client.get("/api/expiries?include_all=true")).json()
    assert len(rows) == 1 and rows[0]["verified_by_user"] is True

    missing = await client.patch(f"/api/expiries/{uuid.uuid4()}", json={"title": "x"})
    assert missing.status_code == 404


async def _statuses(client: httpx.AsyncClient) -> dict[str, tuple[str, str | None]]:
    from sqlalchemy import select

    from app.db.models import Asset
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return {
            a.filename: (a.status.value, a.fast_hash) for a in (await db.scalars(select(Asset)))
        }


async def test_files_in_a_folder_that_cannot_be_read_are_not_marked_missing(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.watcher import reconciler

    private = tmp_path / "private"
    private.mkdir()
    (private / "inside.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("gone", encoding="utf-8")
    root_id = await _add_root(client, tmp_path)

    # The folder can no longer be opened, so its file looks as if it were not there.
    (tmp_path / "gone.txt").unlink()
    private.rename(tmp_path.parent / f"{tmp_path.name}-hidden")
    monkeypatch.setattr(
        reconciler, "_walk_root_files", _walk_with_unreadable(reconciler._walk_root_files, private)
    )
    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200
    statuses = await _statuses(client)
    assert statuses["gone.txt"][0] == "MISSING"
    assert statuses["inside.txt"][0] != "MISSING"
    codes = [i["error_code"] for i in (await client.get("/api/incidents")).json()]
    assert codes.count("SCAN_FOLDERS_SKIPPED") == 1


def _walk_with_unreadable(real: Any, folder: Path) -> Any:
    def walk(*args: Any) -> Any:
        args[4].append((folder, "access denied"))
        return real(*args)

    return walk


async def test_a_locked_file_is_read_on_a_later_scan(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.watcher import reconciler

    (tmp_path / "open.txt").write_text("open in another program", encoding="utf-8")
    with monkeypatch.context() as locked:
        locked.setattr(reconciler, "compute_fast_hash", lambda path: None)
        root_id = await _add_root(client, tmp_path)
        assert (await _statuses(client))["open.txt"][1] is None
    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200
    status, fast_hash = (await _statuses(client))["open.txt"]
    assert status == "NEW" and fast_hash


async def test_cleanup_keeps_incidents_that_are_open_or_recent(client: httpx.AsyncClient) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from app.db.models_incidents import IncidentSeverity, SystemIncident
    from app.db.session import AsyncSessionLocal
    from app.services.retention import delete_old_incidents

    now = datetime.now(UTC)
    async with AsyncSessionLocal() as db:
        for code, resolved in (
            ("OLD", now - timedelta(days=91)),
            ("RECENT", now - timedelta(days=89)),
            ("OPEN", None),
        ):
            db.add(
                SystemIncident(
                    service="worker",
                    severity=IncidentSeverity.ERROR,
                    error_code=code,
                    message=code,
                    created_at=now - timedelta(days=200),
                    resolved_at=resolved,
                )
            )
        await db.commit()
        assert await delete_old_incidents(db) == 1
        left = set((await db.scalars(select(SystemIncident.error_code))).all())
    assert left == {"RECENT", "OPEN"}


async def test_old_cloud_calls_become_monthly_totals_without_losing_cost(
    client: httpx.AsyncClient,
) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select

    from app.db.models import ApiUsageLog, ApiUsageMonthly
    from app.db.session import AsyncSessionLocal
    from app.services.retention import summarise_old_usage, usage_detail_cutoff

    cutoff = usage_detail_cutoff(datetime.now(UTC))
    last_old = cutoff - timedelta(seconds=1)

    def call(when: datetime, model: str = "deepseek-flash") -> ApiUsageLog:
        return ApiUsageLog(
            provider="deepseek",
            model=model,
            input_tokens=100,
            output_tokens=10,
            estimated_cost_usd=0.25,
            created_at=when,
        )

    async with AsyncSessionLocal() as db:
        db.add_all([call(last_old), call(last_old), call(last_old, "other"), call(cutoff)])
        await db.commit()
        assert await summarise_old_usage(db) == 3
        # A late row for a month that already has a total is added to it, not lost.
        db.add(call(last_old))
        await db.commit()
        assert await summarise_old_usage(db) == 1
        assert await summarise_old_usage(db) == 0

        assert (await db.scalars(select(ApiUsageLog.created_at))).all() == [cutoff]
        rows = (await db.scalars(select(ApiUsageMonthly).order_by(ApiUsageMonthly.model))).all()
        assert [(r.month, r.model, r.calls, r.input_tokens, r.output_tokens) for r in rows] == [
            (last_old.date().replace(day=1), "deepseek-flash", 3, 300, 30),
            (last_old.date().replace(day=1), "other", 1, 100, 10),
        ]
        assert await db.scalar(select(func.sum(ApiUsageMonthly.estimated_cost_usd))) == 1.0


async def test_cleanup_removes_only_thumbnails_of_files_that_are_gone(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import select

    from app.db.models import Asset, AssetStatus
    from app.db.session import AsyncSessionLocal
    from app.services.retention import delete_orphan_thumbnails

    folder, cache = tmp_path / "photos", tmp_path / "thumbnails"
    folder.mkdir()
    cache.mkdir()
    for name in ("listed", "missing", "purged"):
        (folder / f"{name}.txt").write_text(name, encoding="utf-8")
    await _add_root(client, folder)
    monkeypatch.setattr(settings, "thumbnail_cache_dir", str(cache))

    async with AsyncSessionLocal() as db:
        assets = {Path(a.filename).stem: a for a in (await db.scalars(select(Asset))).all()}
        assets["missing"].status = AssetStatus.MISSING
        assets["purged"].status = AssetStatus.ARCHIVED
        await db.commit()
        thumbs = {name: cache / f"{asset.id}.png" for name, asset in assets.items()}
        thumbs["removed"] = cache / f"{uuid.uuid4()}.png"
        thumbs["not ours"] = cache / "holiday.png"
        for path in thumbs.values():
            path.write_bytes(b"png")

        # A cache folder inside a watched folder could hold the owner's own pictures.
        monkeypatch.setattr(settings, "thumbnail_cache_dir", str(folder))
        own = folder / f"{uuid.uuid4()}.png"
        own.write_bytes(b"png")
        assert await delete_orphan_thumbnails(db) == 0
        assert own.exists()

        monkeypatch.setattr(settings, "thumbnail_cache_dir", str(cache))
        assert await delete_orphan_thumbnails(db) == 2
    assert {n for n, p in thumbs.items() if p.exists()} == {"listed", "missing", "not ours"}


async def test_cleanup_never_removes_a_sorting_run_that_can_still_resume(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from datetime import UTC, datetime, timedelta

    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from sqlalchemy import select, text

    from app.db.models import ActionProposal, Asset, ProposalActionType, ProposalStatus
    from app.db.session import AsyncSessionLocal
    from app.event_loop import new_event_loop
    from app.modules.sorting.workflow import _psycopg_dsn, compiled_graph_session
    from app.services.retention import CHECKPOINT_TABLES, delete_finished_checkpoints

    now = datetime.now(UTC)
    old, recent = now - timedelta(days=31), now - timedelta(days=29)
    # run name -> (last step, proposal status, decided at)
    runs = {
        "no proposal": (old, None, None),
        "done": (old, ProposalStatus.EXECUTED, old),
        "recent": (recent, ProposalStatus.EXECUTED, recent),
        "open": (old, ProposalStatus.PROPOSED, None),
        "being carried out": (old, ProposalStatus.APPROVED, old),
        "expired yesterday": (old, ProposalStatus.EXPIRED, now - timedelta(days=1)),
    }

    async def save_runs() -> None:
        async with compiled_graph_session():
            pass  # creates LangGraph's tables
        async with AsyncPostgresSaver.from_conn_string(_psycopg_dsn()) as saver:
            for table in CHECKPOINT_TABLES:
                await saver.conn.execute(f"DELETE FROM {table}")
            for name, (last_step, _, _) in runs.items():
                checkpoint = {**empty_checkpoint(), "ts": last_step.isoformat()}
                checkpoint["channel_values"] = {"state": {"run": name}}
                checkpoint["channel_versions"] = {"state": "1"}
                config = {"configurable": {"thread_id": name, "checkpoint_ns": ""}}
                saved = await saver.aput(config, checkpoint, {}, {"state": "1"})
                await saver.aput_writes(saved, [("state", name)], "task")

    def run() -> None:
        with asyncio.Runner(loop_factory=new_event_loop) as runner:
            runner.run(save_runs())

    await asyncio.to_thread(run)

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "note.txt").write_text("note", encoding="utf-8")
    await _add_root(client, folder)
    async with AsyncSessionLocal() as db:
        asset_id = await db.scalar(select(Asset.id))
        for name, (_, status, decided_at) in runs.items():
            if status is not None:
                db.add(
                    ActionProposal(
                        langgraph_thread_id=name,
                        asset_id=asset_id,
                        action_type=ProposalActionType.LINK,
                        status=status,
                        decided_at=decided_at,
                    )
                )
        await db.commit()
        assert await delete_finished_checkpoints(db) == 2
        for table in CHECKPOINT_TABLES:
            left = set((await db.scalars(text(f"SELECT thread_id FROM {table}"))).all())
            assert left == {"recent", "open", "being carried out", "expired yesterday"}, table
