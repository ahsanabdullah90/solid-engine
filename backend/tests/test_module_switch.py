"""A switched-off module is not called, and nothing assumes a module is on.

One test per row of SWITCHED_CALLS. Needs a disposable database: RUN_DB_TESTS=1 and a
DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from arq.worker import Retry
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from test_approval_truth import _proposed_move, _status

from app import links
from app.api import routes_ops, routes_proposals
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Base,
    LinkSource,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_incidents import SystemIncident
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.module_registry import ALWAYS_ON_ROUTES, MODULES, SWITCHED_CALLS
from app.modules.sorting import rule_fastpath
from app.services import job_queue, module_state, rclone
from app.services import quarantine_purge as sa
from app.watcher import reconciler
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _set_off(value: Any) -> None:
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value=value))
        await db.commit()


async def _allow_cloud() -> None:
    """A cloud send can only be approved for a folder that allows cloud AI."""
    async with AsyncSessionLocal() as db:
        await db.execute(update(WatchedRoot).values(local_only=False))
        await db.commit()


async def _two_identical_files(tmp_path: Path) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    (watched / "a.txt").write_text("The same words", encoding="utf-8")
    (watched / "b.txt").write_text("The same words", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(watched.resolve()))
        db.add(root)
        await db.commit()
        await reconciler.reconcile_root(db, root)


async def test_no_row_means_on_and_an_unreadable_row_is_never_read_as_on() -> None:
    async with AsyncSessionLocal() as db:
        assert await module_state.is_on(db, "duplicates")
    await _set_off(["duplicates"])
    async with AsyncSessionLocal() as db:
        assert not await module_state.is_on(db, "duplicates")
        assert await module_state.is_on(db, "rules")
    for broken in ("duplicates", {"duplicates": True}, [1]):
        await _set_off(broken)
        async with AsyncSessionLocal() as db:
            with pytest.raises(module_state.ModuleStateUnreadable):
                await module_state.is_on(db, "duplicates")


@pytest.mark.parametrize(("off", "calls"), [([], True), (["duplicates"], False)])
async def test_a_scan_compares_exact_copies_only_with_duplicates_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: list[str], calls: bool
) -> None:
    compare = AsyncMock(return_value=None)
    monkeypatch.setattr(reconciler, "detect_exact_duplicates", compare)
    await _set_off(off)
    await _two_identical_files(tmp_path)
    assert compare.called is calls
    async with AsyncSessionLocal() as db:
        assert len((await db.scalars(select(Asset.id))).all()) == 2  # listed either way


@pytest.mark.parametrize(("off", "learned"), [([], True), (["rules"], False)])
async def test_removing_a_link_learns_the_project_again_only_with_rules_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: list[str], learned: bool
) -> None:
    learn = AsyncMock()
    monkeypatch.setattr(routes_ops, "recompute_project_centroid", learn)
    await _two_identical_files(tmp_path)
    await _set_off(off)
    async with AsyncSessionLocal() as db:
        project = Project(name="Renovation", slug="renovation")
        db.add(project)
        await db.commit()
        asset_id = await db.scalar(select(Asset.id).limit(1))
        kind = LinkTargetType.PROJECT
        db.add(
            AssetLink(
                asset_id=asset_id, target_type=kind, target_id=project.id, source=LinkSource.USER
            )
        )
        await db.commit()
        await routes_ops.remove_link(asset_id, kind, project.id, db=db)
        assert await db.scalar(select(AssetLink.id)) is None  # removed either way
    assert learn.called is learned


async def test_linking_by_hand_works_and_learns_nothing_with_rules_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    learn = AsyncMock()
    monkeypatch.setattr(routes_ops, "record_user_feedback", learn)
    await _two_identical_files(tmp_path)
    await _set_off(["rules"])
    async with AsyncSessionLocal() as db:
        project = Project(name="Renovation", slug="renovation")
        db.add(project)
        await db.commit()
        asset_id = await db.scalar(select(Asset.id).limit(1))
        result = await routes_ops.link_asset_manually(
            asset_id,
            routes_ops.ManualLinkRequest(target_type=LinkTargetType.PROJECT, target_id=project.id),
            db,
        )
    assert result["status"] == AssetStatus.LINKED.value
    assert result["feedback"]["learned_rule_id"] is None
    learn.assert_not_called()


async def test_sorting_runs_without_rules_when_rules_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = AsyncMock(return_value=None)
    monkeypatch.setattr(links.match_rules, "_value", match)
    await _set_off(["rules"])
    assert await rule_fastpath.rule_fastpath_node({"filename": "a.txt"}) == {}
    match.assert_not_called()


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"x-solid-request": "1"}
    ) as client:
        return await client.request(method, path, **kwargs)


async def test_with_sorting_off_a_waiting_approval_can_be_approved_and_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, watched, _ = await _proposed_move(tmp_path, monkeypatch)
    learn = AsyncMock()
    monkeypatch.setattr(links.learn_from_approval, "_value", learn)
    await _set_off(["sorting", "rules"])

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})

    assert decided.json()["result"] == "EXECUTED"
    assert (watched / "project" / "plan.txt").exists()
    learn.assert_not_called()  # the approval works and teaches nothing
    async with AsyncSessionLocal() as db:
        audit_id = await db.scalar(select(AuditLog.id).where(AuditLog.proposal_id == proposal_id))
    assert (await _call("POST", f"/api/audit/{audit_id}/rollback")).status_code == 200
    assert source.exists()


async def test_with_sorting_off_a_waiting_approval_can_be_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    await _set_off(["sorting"])
    refused = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": False})
    assert refused.status_code == 200
    assert await _status(proposal_id) == ProposalStatus.REJECTED
    assert source.exists()


def _url(route: str) -> tuple[str, str]:
    method, path = route.split(" ", 1)
    while "{" in path:
        start = path.index("{")
        path = path[:start] + str(uuid.uuid4()) + path[path.index("}") + 1 :]
    return method, path


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.key)
async def test_every_route_of_a_switched_off_module_is_refused(module: Any) -> None:
    await _set_off([module.key])
    for route in module.routes:
        method, path = _url(route)
        answer = await _call(method, path, json={})
        assert answer.status_code == 409, route
        assert answer.json() == {
            "detail": "This feature is switched off.",
            "module": module.key,
        }, route


@pytest.mark.parametrize("off", MODULES, ids=lambda m: m.key)
async def test_switching_one_module_off_refuses_no_other_module(off: Any) -> None:
    await _set_off([off.key])
    for route in (r for m in MODULES if m.key != off.key for r in m.routes):
        method, path = _url(route)
        if method == "GET":  # a GET changes nothing and needs no body
            answer = await _call(method, path)
            assert "switched off" not in answer.text, route


async def test_switching_a_module_on_again_brings_its_data_back(tmp_path: Path) -> None:
    await _two_identical_files(tmp_path)
    before = (await _call("GET", "/api/duplicates")).json()
    assert len(before) == 1
    await _set_off(["duplicates"])
    assert (await _call("GET", "/api/duplicates")).status_code == 409
    await _set_off([])
    assert (await _call("GET", "/api/duplicates")).json() == before


async def test_the_app_starts_with_every_module_off() -> None:
    await _set_off([m.key for m in MODULES])
    async with app.router.lifespan_context(app):
        assert (await _call("GET", "/api/modules")).status_code == 200


async def test_the_other_routes_answer_with_every_module_off() -> None:
    await _set_off([m.key for m in MODULES])
    for route in ("GET /api/proposals", "GET /api/assets", "GET /api/audit", "GET /api/modules"):
        assert route in ALWAYS_ON_ROUTES
        assert (await _call(*_url(route))).status_code == 200, route


async def test_an_unreadable_switch_refuses_the_route() -> None:
    await _set_off("nonsense")
    with pytest.raises(module_state.ModuleStateUnreadable):
        await _call("GET", "/api/duplicates")
    assert (await _call("GET", "/api/assets")).status_code == 200  # no switch to read


JOBS = [(job, module.key) for module in MODULES for job in module.jobs]


@pytest.mark.parametrize(("job", "module"), JOBS, ids=[job for job, _ in JOBS])
async def test_a_job_of_a_switched_off_module_does_nothing(
    monkeypatch: pytest.MonkeyPatch, job: str, module: str
) -> None:
    called = Mock(side_effect=AssertionError("a switched-off module was called"))
    for name in (
        "run_duplicate_sweep",
        "suggest_and_check",
        "run_file_workflow",
        "run_expiry_reminders",
        "run_due_schedules",
        "run_due_drill",
        "seed_default_schedules",
        "run_restic_check",
    ):
        monkeypatch.setattr(arq_worker, name, called)
    monkeypatch.setattr(settings, "restic_repository", "somewhere")
    await _set_off([module])
    args = (str(uuid.uuid4()),) if job == "classify_asset_job" else ()
    result = await getattr(arq_worker, job)({}, *args)
    assert result == {"status": "skipped", "reason": "module_off"}
    called.assert_not_called()


async def test_a_job_never_assumes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    workflow_run = AsyncMock()
    monkeypatch.setattr(arq_worker, "run_file_workflow", workflow_run)
    monkeypatch.setattr(arq_worker, "record_incident", AsyncMock())
    await _set_off("nonsense")
    with pytest.raises(Retry):
        await arq_worker.classify_asset_job({}, str(uuid.uuid4()))
    workflow_run.assert_not_called()


async def test_changed_settings_reach_the_worker_with_backups_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apply, run_due = AsyncMock(), AsyncMock()
    monkeypatch.setattr(arq_worker, "apply_overrides_to_process", apply)
    monkeypatch.setattr(arq_worker, "run_due_schedules", run_due)
    await _set_off(["backups"])
    result = await arq_worker.run_backup_schedules_job({})
    assert result == {"status": "skipped", "reason": "module_off"}
    apply.assert_awaited_once()
    run_due.assert_not_called()


async def test_a_broken_list_makes_one_incident_and_no_extra_jobs(tmp_path: Path) -> None:
    await _two_identical_files(tmp_path)
    await _set_off("nonsense")
    redis = AsyncMock()
    redis.get.return_value = None

    for _ in range(2):
        read = await arq_worker.read_new_files_job({"redis": redis})
        assert read == {"status": "waiting", "reason": "module_state_unreadable", "waiting": 2}
        with pytest.raises(Retry):
            await arq_worker.classify_asset_job({"redis": redis}, str(uuid.uuid4()))

    redis.enqueue_job.assert_not_called()
    async with AsyncSessionLocal() as db:
        codes = (await db.scalars(select(SystemIncident.error_code))).all()
    assert codes == ["MODULE_STATE_UNREADABLE"]


async def test_a_broken_list_does_not_break_what_is_already_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compare, enqueue, learn = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(reconciler, "detect_exact_duplicates", compare)
    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    monkeypatch.setattr(routes_ops, "record_user_feedback", learn)
    await _set_off("nonsense")

    await _two_identical_files(tmp_path)  # the scan finishes
    await _allow_cloud()
    async with AsyncSessionLocal() as db:
        assets = (await db.scalars(select(Asset.id))).all()
        project = Project(name="Renovation", slug="renovation")
        proposal = ActionProposal(
            asset_id=assets[0],
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.PROPOSED,
            payload={},
        )
        db.add_all([project, proposal])
        await db.commit()
        link = {"target_type": "PROJECT", "target_id": str(project.id)}
        proposal_id = proposal.id
    linked = await _call("POST", f"/api/assets/{assets[1]}/link", json=link)
    sent = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})

    assert len(assets) == 2
    assert linked.status_code == 200 and sent.status_code == 200
    assert await _status(proposal_id) == ProposalStatus.APPROVED
    compare.assert_not_called()
    learn.assert_not_called()
    enqueue.assert_not_called()


@pytest.mark.parametrize(
    ("off", "expiry", "near", "queued"),
    [
        ([], True, True, True),
        (["expiry-dates"], False, True, True),
        (["duplicates"], True, False, True),
        (["sorting"], True, True, False),
    ],
)
async def test_reading_a_file_calls_only_modules_that_are_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    off: list[str],
    expiry: bool,
    near: bool,
    queued: bool,
) -> None:
    detect = AsyncMock()
    text, image = AsyncMock(return_value=None), AsyncMock(return_value=None)
    monkeypatch.setattr(arq_worker, "detect_expiry_for_asset", detect)
    monkeypatch.setattr(arq_worker, "detect_near_text_duplicates", text)
    monkeypatch.setattr(arq_worker, "detect_near_image_duplicates", image)
    await _two_identical_files(tmp_path)
    async with AsyncSessionLocal() as db:
        asset_id = str(await db.scalar(select(Asset.id).limit(1)))
    await _set_off(off)
    redis = AsyncMock()
    redis.get.return_value = None

    result = await arq_worker.extract_and_embed_job({"redis": redis}, asset_id)

    assert result["status"] == "indexed"
    assert detect.called is expiry
    assert text.called is near and image.called is near
    jobs = [c.args[0] for c in redis.enqueue_job.await_args_list]
    assert ("classify_asset_job" in jobs) is queued


async def test_reading_waits_when_the_switch_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arq_worker, "record_incident", AsyncMock())
    await _two_identical_files(tmp_path)
    async with AsyncSessionLocal() as db:
        asset_id = str(await db.scalar(select(Asset.id).limit(1)))
    await _set_off("nonsense")
    redis = AsyncMock()
    redis.get.return_value = None

    result = await arq_worker.extract_and_embed_job({"redis": redis}, asset_id)

    assert result["status"] == "deferred"
    async with AsyncSessionLocal() as db:
        assert (await db.get(Asset, uuid.UUID(asset_id))).status == AssetStatus.NEW


@pytest.mark.parametrize(("off", "requeued"), [([], 1), (["sorting"], 0)])
async def test_the_stale_sweep_leaves_indexed_files_alone_with_sorting_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: list[str], requeued: int
) -> None:
    await _two_identical_files(tmp_path)
    async with AsyncSessionLocal() as db:
        first = (await db.scalars(select(Asset).order_by(Asset.filename))).all()
        old = datetime.now(UTC) - timedelta(days=2)
        first[0].status, first[0].work_level = AssetStatus.INDEXED, "full"
        first[0].updated_at, first[1].status = old, AssetStatus.LINKED
        await db.commit()
    await _set_off(off)
    redis = AsyncMock()

    result = await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert result == {"requeued": requeued, "failed": 0}


@pytest.mark.parametrize(("off", "queued"), [([], 1), (["sorting"], 0)])
async def test_an_approved_cloud_send_is_queued_only_with_sorting_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: list[str], queued: int
) -> None:
    enqueue = AsyncMock()
    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    await _two_identical_files(tmp_path)
    await _allow_cloud()
    async with AsyncSessionLocal() as db:
        proposal = ActionProposal(
            asset_id=await db.scalar(select(Asset.id).limit(1)),
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.PROPOSED,
            payload={},
        )
        db.add(proposal)
        await db.commit()
        proposal_id = proposal.id
    await _set_off(off)
    async with AsyncSessionLocal() as db:
        await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
        )
    assert await _status(proposal_id) == ProposalStatus.APPROVED  # kept either way
    assert enqueue.await_count == queued


async def test_with_cloud_storage_off_an_offloaded_file_is_not_purged_or_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = Mock()
    monkeypatch.setattr(rclone, "fetch_rclone_inventory", fetch)
    monkeypatch.setattr(sa, "purge_block_reason", lambda *_: None)
    path = tmp_path / settings.quarantine_dir_name / "cloud_offload" / "old.txt"
    asset = Asset(id=uuid.uuid4(), full_path=str(path))
    await _set_off(["cloud-storage"])
    async with AsyncSessionLocal() as db:
        reason = await sa.purge_check(db, asset, str(tmp_path), None)
    assert reason == "Cloud storage is switched off, so the cloud copy cannot be checked"
    fetch.assert_not_called()


def test_every_switched_call_has_a_test_above() -> None:
    covered = {
        "detect_expiry_for_asset",
        "detect_near_text_duplicates",
        "detect_near_image_duplicates",
        "detect_exact_duplicates",
        "classify_asset_job",
        "run_file_workflow",
        "match_smart_rules",
        "learn_from_approval",
        "record_user_feedback",
        "recompute_project_centroid",
        "fetch_rclone_inventory",
        "run_duplicate_sweep",
        "suggest_and_check",
        "run_expiry_reminders",
        "run_due_schedules",
        "run_due_drill",
        "seed_default_schedules",
        "run_restic_check",
        "duplicate_sweep_job",
        "expiry_reminder_job",
    }
    assert {c.call for c in SWITCHED_CALLS} == covered, "add a test for the new switched call"
