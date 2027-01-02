"""What leaves the computer: no folder paths or private files to the cloud, and every call counted.

The tests that need rows use a disposable database (RUN_DB_TESTS=1, name contains "test").
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fresh_database import empty_tables
from read_state import READ_CLEAN, mark_read
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import (
    ApiUsageLog,
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    DuplicateGroup,
    DuplicateMatchType,
    LinkSource,
    LinkTargetType,
    WatchedRoot,
)
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.session import AsyncSessionLocal, engine
from app.main import app
from app.modules.chat import rag as project_rag
from app.modules.cloud_storage import cloud_reconciliation
from app.modules.duplicates import compare as duplicate_compare
from app.modules.expiry_dates import tracker as expiry_tracker
from app.modules.timeline import timeline
from app.services import cloud_door, executor, llm_clients, runtime_settings
from app.services.executor import SafeExecutor
from app.services.passage_search import find_files, find_passages
from app.services.privacy import GateAnswer
from app.services.quarantine_purge import purge_block_reason

_DB_NAME = make_url(settings.database_url).database or ""
needs_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

HOME_FOLDER = "/srv/owner-folder/Clients/Acme"


def _asset(name: str = "plan.pdf", preview: str = "Roof plan and timber list.") -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        filename=name,
        ext=Path(name).suffix,
        full_path=f"{HOME_FOLDER}/{name}",
        extracted_text_preview=preview,
        summary="",
        **READ_CLEAN,
    )


def _chunk(content: str = "The roof is timber.", heading: str | None = "Roof") -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(), content=content, page_number=1, heading=heading, chunk_index=0
    )


# --------------------------------------------------------------------------- A1: chat prompts
def test_chat_prompt_has_the_file_name_only() -> None:
    asset = _asset()
    for context, citations in (
        project_rag.build_rag_context([asset]),
        project_rag.build_chunk_rag_context([(_chunk(), asset)]),
    ):
        assert "plan.pdf" in context
        assert "owner-folder" not in context and "Acme" not in context
        assert citations[0]["full_path"] == asset.full_path  # the screen still shows where it is


async def test_chat_checks_the_heading_that_it_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    row = (_chunk("Renew it early.", heading="Passport renewal"), _asset("notes.md", "To do"))

    async def chunks(*_a: Any, **_k: Any):
        return [row], False

    async def facts(*_a: Any):
        return set(), set()

    async def cloud(*_a: Any):
        calls.append("cloud")
        return "answer", "model"

    async def nothing(*_a: Any, **_k: Any):
        return None

    async def not_ready(_model: str) -> bool:
        return False

    async def budget(_db: Any) -> bool:
        return True

    async def model() -> str:
        return settings.local_text_model

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", chunks)
    monkeypatch.setattr(project_rag, "_load_privacy_facts", facts)
    monkeypatch.setattr(project_rag, "_ask_claude", cloud)
    monkeypatch.setattr(project_rag, "local_ai_ready", not_ready)
    monkeypatch.setattr(project_rag, "current_model", model)
    monkeypatch.setattr(project_rag, "can_spend_cloud", budget)
    monkeypatch.setattr(project_rag.chat_cache, "get_cached", nothing)
    monkeypatch.setattr(project_rag.chat_cache, "put_cached", nothing)
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")

    out = await project_rag.answer_scoped_question(None, question="When?")  # type: ignore[arg-type]
    assert calls == [] and out["is_private_local"] is True


# --------------------------------------------------------------------------- A2: sorting calls
def _candidates() -> list[dict[str, Any]]:
    return [
        {
            "target_type": "PROJECT",
            "target_id": "p1",
            "name": "Roof",
            "canonical_folder": f"{HOME_FOLDER}/Roof",
        },
        {
            "target_type": "PROJECT",
            "target_id": "p2",
            "name": "Garden",
            "canonical_folder": f"{HOME_FOLDER}/Garden",
        },
        {"target_type": "CATEGORY", "target_id": "c1", "name": "Home"},
    ]


class _FakeCloud:
    """Stands in for both SDK clients: keeps what was sent and answers with `reply`."""

    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.sent: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._claude)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._deepseek))

    def __call__(self, **_k: Any) -> _FakeCloud:
        return self

    async def _claude(self, **kwargs: Any) -> Any:
        self.sent.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(self.reply))],
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            stop_reason="end_turn",
        )

    async def _deepseek(self, **kwargs: Any) -> Any:
        self.sent.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(self.reply)))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )


async def _sort(provider: str, cloud: _FakeCloud, **kwargs: Any) -> dict[str, Any]:
    call = (
        llm_clients.classify_with_deepseek
        if provider == "deepseek"
        else llm_clients.review_with_claude
    )
    result, _in, _out = await call(
        filename="quote.pdf",
        full_path=f"{HOME_FOLDER}/quote.pdf",
        preview="Timber quote",
        candidates=_candidates(),
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
        **kwargs,
    )
    return result


def _fake_cloud(monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any]) -> _FakeCloud:
    cloud = _FakeCloud(reply)
    llm_clients.circuit_breakers.reset()
    monkeypatch.setattr(cloud_door, "AsyncAnthropic", cloud)
    monkeypatch.setattr(cloud_door, "AsyncOpenAI", cloud)
    return cloud


@pytest.mark.usefixtures("free_to_spend")
@pytest.mark.parametrize("provider", ["deepseek", "claude"])
async def test_sorting_sends_no_project_folder(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = _fake_cloud(monkeypatch, {"target_id": "p1", "suggested_move_folder": None})
    await _sort(provider, cloud)
    sent = json.dumps(cloud.sent)
    assert "Roof" in sent
    assert "owner-folder" not in sent and "Acme" not in sent


@pytest.mark.usefixtures("free_to_spend")
@pytest.mark.parametrize("provider", ["deepseek", "claude"])
async def test_a_suggested_move_is_turned_back_into_the_real_folder(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _fake_cloud(monkeypatch, {})
    await _sort(provider, probe)
    message = probe.sent[0]["messages"][-1]["content"]
    payload = json.loads(message if isinstance(message, str) else message[-1]["text"])
    stand_in = payload["candidates"][1]["canonical_folder"]

    cloud = _fake_cloud(monkeypatch, {"target_id": "p2", "suggested_move_folder": stand_in})
    result = await _sort(provider, cloud)
    assert result["suggested_move_folder"] == f"{HOME_FOLDER}/Garden"

    cloud = _fake_cloud(monkeypatch, {"suggested_move_folder": "/made/up/place"})
    assert (await _sort(provider, cloud))["suggested_move_folder"] is None


@pytest.mark.usefixtures("free_to_spend")
@pytest.mark.parametrize("provider", ["deepseek", "claude"])
async def test_the_prompt_asks_for_a_candidate_folder_copied_exactly(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = _fake_cloud(monkeypatch, {})
    await _sort(provider, cloud)
    request = cloud.sent[0]
    system = request.get("system") or request["messages"][0]["content"]
    assert (
        "suggested_move_folder (one candidate's canonical_folder value copied exactly, or null)"
        in system
    )


@pytest.mark.usefixtures("free_to_spend")
async def test_a_first_pass_folder_is_not_passed_on_to_claude(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = _fake_cloud(monkeypatch, {})
    await _sort(
        "claude",
        cloud,
        prior_result={"target_id": "p1", "suggested_move_folder": f"{HOME_FOLDER}/Roof"},
    )
    assert "owner-folder" not in json.dumps(cloud.sent)


# --------------------------------------------------------------------------- database fixtures
@pytest.fixture
async def database() -> AsyncIterator[None]:
    await empty_tables()
    yield
    await engine.dispose()


@pytest.fixture
async def client(database: None) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as c:
        yield c


async def _file(
    folder: Path,
    name: str,
    text: str = "An ordinary note about timber prices and delivery days.",
    *,
    local_only: bool = False,
    status: AssetStatus = AssetStatus.INDEXED,
) -> Asset:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot).where(WatchedRoot.root_path == str(folder)))
        if root is None:
            root = WatchedRoot(name=folder.name, root_path=str(folder), local_only=local_only)
            db.add(root)
            await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(path),
            filename=name,
            ext=path.suffix.lower(),
            size_bytes=path.stat().st_size,
            extracted_text_preview=text,
            text_source="file",
            status=status,
        )
        mark_read(asset)
        db.add(asset)
        await db.commit()
    return asset


async def _link_private_child(asset_id: uuid.UUID) -> uuid.UUID:
    """Link the file to a category that is not itself marked private, but whose parent is."""
    async with AsyncSessionLocal() as db:
        parent = Category(name="Health", is_sensitive=True)
        db.add(parent)
        await db.flush()
        child = Category(name="Visits", parent_id=parent.id, is_sensitive=False)
        db.add(child)
        await db.flush()
        db.add(
            AssetLink(asset_id=asset_id, target_type=LinkTargetType.CATEGORY, target_id=child.id)
        )
        await db.commit()
        return child.id


async def _record(asset: Asset, state: CloudSyncState) -> uuid.UUID:
    md5, sha = cloud_reconciliation.compute_local_hashes(Path(asset.full_path))
    async with AsyncSessionLocal() as db:
        rec = CloudReconciliationRecord(
            remote_name="drive",
            asset_id=asset.id,
            state=state,
            local_path=asset.full_path,
            remote_path=asset.filename,
            filename=asset.filename,
            local_md5=md5,
            local_sha256=sha,
            remote_md5=md5,
            remote_sha256=sha,
            safe_to_offload=state == CloudSyncState.SYNCED_VERIFIED,
        )
        db.add(rec)
        await db.commit()
        return rec.id


async def _usage() -> list[ApiUsageLog]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(ApiUsageLog))).all())


# --------------------------------------------------------------------------- A3: chat privacy
@needs_db
async def test_chat_treats_a_child_of_a_private_category_as_private(
    database: None, tmp_path: Path
) -> None:
    asset = await _file(tmp_path / "docs", "visit.txt")
    child_id = await _link_private_child(asset.id)
    async with AsyncSessionLocal() as db:
        _roots, private_ids = await project_rag._load_privacy_facts(db, [asset])
        assert private_ids == {asset.id}
        for retrieve in (project_rag._retrieve_scoped_chunks, project_rag._retrieve_scoped_assets):
            _rows, scope_private = await retrieve(
                db, question="timber", scope_type="CATEGORY", scope_id=child_id, top_k=5
            )
            assert scope_private is True


# --------------------------------------------------------------------------- A4: cloud upload
@needs_db
async def test_a_private_or_unchecked_file_is_never_uploaded(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.cloud_storage import routes_cloud

    sent: list[str] = []

    def fake_upload(
        local_path: Path, remote_name: str, remote_rel_path: str, expected_sha256: str, **_: Any
    ) -> dict[str, Any]:
        sent.append(local_path.name)
        return {
            "verified": True,
            "remote_path": remote_rel_path,
            "local_md5": "a" * 32,
            "local_sha256": expected_sha256,
            "remote_md5": "a" * 32,
            "remote_sha256": "b" * 64,
            "remote_size_bytes": 1,
        }

    monkeypatch.setattr(routes_cloud, "upload_and_verify_via_rclone", fake_upload)
    monkeypatch.setattr(routes_cloud, "cloud_files_named", lambda *_: [])  # an empty cloud

    folder = tmp_path / "docs"
    words = await _file(folder, "scan.txt", "Passport number X1234567 of the holder.")
    linked = await _file(folder, "visit.txt")
    await _link_private_child(linked.id)
    photo = await _file(folder, "photo.jpg", "")
    scan = await _file(folder, "letter.pdf", "")
    unread = await _file(folder, "new.txt", status=AssetStatus.NEW)
    deep = await _file(folder, "long.txt", "A long ordinary report. " * 10)
    async with AsyncSessionLocal() as db:
        from app.db.models import AssetChunk

        db.add(AssetChunk(asset_id=deep.id, chunk_index=1, content="Bank statement attached."))
        await db.commit()

    for asset in (words, linked, photo, scan, unread, deep):
        rec_id = await _record(asset, CloudSyncState.NEEDS_UPLOAD)
        blocked = await client.post(f"/api/cloud/upload/{rec_id}")
        assert blocked.status_code == 403, asset.filename
        assert sent == []
        # A switch that an older screen sent makes no difference: there is no way round.
        again = await client.post(
            f"/api/cloud/upload/{rec_id}", json={"allow_local_only_upload": True}
        )
        assert again.status_code == 403, asset.filename
        assert sent == []

    # its own words: a copy of one of the private files above would stay here too
    plain = await _file(folder, "prices.txt", "Prices of sand and gravel this week.")
    rec_id = await _record(plain, CloudSyncState.NEEDS_UPLOAD)
    assert (await client.post(f"/api/cloud/upload/{rec_id}")).status_code == 200
    assert sent == ["prices.txt"]


@needs_db
async def test_upload_refuses_a_record_whose_file_has_moved(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt")
    rec_id = await _record(asset, CloudSyncState.NEEDS_UPLOAD)
    async with AsyncSessionLocal() as db:
        row = await db.get(Asset, asset.id)
        assert row is not None
        row.full_path = str(tmp_path / "docs" / "elsewhere.txt")
        await db.commit()
    refused = await client.post(f"/api/cloud/upload/{rec_id}")
    assert refused.status_code == 409


# --------------------------------------------------------------------------- A5: offload move
def _offload(root: Path, path: Path) -> dict[str, Any]:
    md5, sha = cloud_reconciliation.compute_local_hashes(path)
    plan = cloud_reconciliation.check_offload(path, root, md5, sha)
    cloud_reconciliation.move_offloaded(plan)
    return plan


def test_offload_is_undone_when_the_file_changes_during_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "report.txt"
    path.write_text("cloud copy", encoding="utf-8")
    md5, sha = cloud_reconciliation.compute_local_hashes(path)
    real = cloud_reconciliation.compute_local_hashes

    def hash_then_edit(p: Path) -> tuple[str, str]:
        result = real(p)
        path.write_text("edited just now", encoding="utf-8")
        return result

    monkeypatch.setattr(cloud_reconciliation, "compute_local_hashes", hash_then_edit)
    with pytest.raises(cloud_reconciliation.OffloadSafetyError):
        cloud_reconciliation.move_offloaded(
            cloud_reconciliation.check_offload(path, tmp_path, md5, sha)
        )
    assert path.read_text(encoding="utf-8") == "edited just now"
    assert not list((tmp_path / ".solid_quarantine").rglob("*.txt"))


def test_offload_of_a_locked_file_is_refused_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "report.txt"
    path.write_text("cloud copy", encoding="utf-8")

    def locked(*_a: Any, **_k: Any) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(executor, "rename_new", locked)
    with pytest.raises(cloud_reconciliation.OffloadSafetyError):
        _offload(tmp_path, path)
    assert path.read_text(encoding="utf-8") == "cloud copy"


# --------------------------------------------------------------------------- A6: offload record
@needs_db
async def test_offloaded_file_points_to_quarantine_and_can_be_restored(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.cloud_storage import routes_cloud

    monkeypatch.setattr(routes_cloud, "cloud_copy_problem", lambda *_: None)  # unchanged
    folder = tmp_path / "docs"
    asset = await _file(folder, "report.txt", status=AssetStatus.LINKED)
    rec_id = await _record(asset, CloudSyncState.SYNCED_VERIFIED)
    async with AsyncSessionLocal() as db:  # a file shows as filed only while it has a link
        home = Category(name="Reports")
        db.add(home)
        await db.flush()
        db.add(
            AssetLink(
                asset_id=asset.id,
                target_type=LinkTargetType.CATEGORY,
                target_id=home.id,
                confidence=1.0,
                source=LinkSource.USER,
            )
        )
        await db.commit()

    done = await client.post(f"/api/cloud/offload/{rec_id}")
    assert done.status_code == 200, done.text
    quarantined = done.json()["quarantine_path"]

    async with AsyncSessionLocal() as db:
        row = await db.get(Asset, asset.id)
        assert row is not None and row.status == AssetStatus.QUARANTINED
        assert row.full_path == quarantined
        assert purge_block_reason(row, str(folder), row.updated_at) != "outside_quarantine_vault"
        log = await db.scalar(select(AuditLog).where(AuditLog.action_type == "CLOUD_SAFE_OFFLOAD"))
        assert log is not None
        await SafeExecutor.rollback_audit_log(db, log.id)
        await db.refresh(row)
        assert row.full_path == asset.full_path and row.status == AssetStatus.LINKED
    assert Path(asset.full_path).is_file()


@needs_db
async def test_offload_refuses_a_record_whose_file_has_moved(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset = await _file(tmp_path / "docs", "report.txt")
    rec_id = await _record(asset, CloudSyncState.SYNCED_VERIFIED)
    async with AsyncSessionLocal() as db:
        row = await db.get(Asset, asset.id)
        assert row is not None
        row.full_path = str(tmp_path / "docs" / "renamed.txt")
        await db.commit()
    assert (await client.post(f"/api/cloud/offload/{rec_id}")).status_code == 409
    assert Path(asset.full_path).is_file()


# --------------------------------------------------------------------------- A7: spend
class _Failing:
    """An SDK client whose every call fails after being sent."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.options: dict[str, Any] = {}
        self.messages = SimpleNamespace(create=self._fail)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._fail))

    def __call__(self, **kwargs: Any) -> _Failing:
        self.options = kwargs
        return self

    async def _fail(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        raise TimeoutError("no answer")


@pytest.fixture
def failing(monkeypatch: pytest.MonkeyPatch) -> _Failing:
    cloud = _Failing()
    llm_clients.circuit_breakers.reset()
    for name in ("AsyncAnthropic", "AsyncOpenAI"):
        monkeypatch.setattr(cloud_door, name, cloud)
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "deepseek_api_key", "test-key")
    return cloud


async def _set_cap(monkeypatch: pytest.MonkeyPatch, usd: float) -> None:
    monkeypatch.setitem(runtime_settings._ENV_DEFAULTS, "daily_api_spend_cap_usd", usd)


async def _digest(db: Any) -> None:
    out = await timeline.generate_weekly_digest(db, use_ai_summary=True)
    assert out["ai_recap"] is None and out["markdown"]


async def _chat_claude(db: Any) -> None:
    with pytest.raises(project_rag._Skip):
        await project_rag._ask_claude("question", "context", GateAnswer(private=False), [], [])


async def _chat_deepseek(db: Any) -> None:
    with pytest.raises(project_rag._Skip):
        await project_rag._ask_deepseek("question", "context", GateAnswer(private=False), [], [])


async def _expiry(db: Any) -> None:
    asset = _asset("policy.txt")
    root = WatchedRoot(name="r", root_path=f"/r/{uuid.uuid4().hex}", local_only=False)
    db.add(root)
    await db.flush()
    db.add(
        Asset(
            id=asset.id,
            root_id=root.id,
            full_path=f"{root.root_path}/policy.txt",
            filename="policy.txt",
            ext=".txt",
        )
    )
    await db.commit()
    status, _answer = await expiry_tracker._ask_claude(
        asset, "text", {"text": "text"}, GateAnswer(private=False)
    )
    assert status == "unavailable"


_CALLS = [_digest, _chat_claude, _chat_deepseek, _expiry]


@needs_db
@pytest.mark.parametrize("call", _CALLS)
async def test_a_failed_cloud_call_is_still_counted(
    database: None, failing: _Failing, call: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _set_cap(monkeypatch, 5.0)
    async with AsyncSessionLocal() as db:
        await call(db)
    assert len(failing.calls) == 1
    rows = await _usage()
    assert len(rows) == 1 and rows[0].estimated_cost_usd > 0 and rows[0].reserved is False


@needs_db
@pytest.mark.parametrize("call", _CALLS)
async def test_no_cloud_call_past_the_spending_limit(
    database: None, failing: _Failing, call: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _set_cap(monkeypatch, 0.0000001)
    async with AsyncSessionLocal() as db:
        await call(db)
    assert failing.calls == [] and await _usage() == []


@needs_db
async def test_the_digest_call_has_a_limit_and_a_timeout(
    database: None, failing: _Failing, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _set_cap(monkeypatch, 5.0)
    async with AsyncSessionLocal() as db:
        await _digest(db)
    assert failing.calls[0]["max_tokens"] > 0 and failing.options["timeout"] > 0


@needs_db
@pytest.mark.parametrize(("cap", "calls"), [(5.0, 1), (0.0000001, 0)])
async def test_duplicate_compare_counts_failures_and_keeps_to_the_limit(
    database: None,
    failing: _Failing,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cap: float,
    calls: int,
) -> None:
    from app.db.models import DuplicateMember

    await _set_cap(monkeypatch, cap)

    async def no_local(*_a: Any) -> None:
        return None

    monkeypatch.setattr(duplicate_compare, "_compare_with_local_ai", no_local)
    first = await _file(tmp_path / "docs", "a.txt", "Budget for the roof: 4000 in total.")
    second = await _file(tmp_path / "docs", "b.txt", "Budget for the roof: 4500 in total.")
    async with AsyncSessionLocal() as db:
        group = DuplicateGroup(match_type=DuplicateMatchType.NEAR_TEXT)
        group.members = [
            DuplicateMember(asset_id=first.id),
            DuplicateMember(asset_id=second.id),
        ]
        db.add(group)
        await db.commit()
        out = await duplicate_compare.compare_group(db, group.id)
    assert out is not None and out["method"] == "plain"
    assert len(failing.calls) == calls
    assert len(await _usage()) == calls


# --------------------------------------------------------------------------- A5: passage search
async def _passage(asset: Asset, content: str, heading: str | None = None) -> None:
    async with AsyncSessionLocal() as db:
        db.add(
            AssetChunk(
                asset_id=asset.id, chunk_index=0, page_number=3, heading=heading, content=content
            )
        )
        await db.commit()


async def _ask_with_a_cloud(
    monkeypatch: pytest.MonkeyPatch, question: str
) -> tuple[list[str], Any]:
    """One chat question with a cloud AI set up and no local AI: (what was sent, the answer)."""
    sent: list[str] = []

    async def cloud(_question: str, context: str, *_a: Any):
        sent.append(context)
        return "answer [1].", "model"

    async def no_model(*_a: Any, **_k: Any):
        return None, []

    async def not_ready(_model: str) -> bool:
        return False

    async def yes(_db: Any) -> bool:
        return True

    async def model() -> str:
        return settings.local_text_model

    async def nothing(*_a: Any, **_k: Any):
        return None

    monkeypatch.setattr(project_rag, "embed", no_model)
    monkeypatch.setattr(project_rag, "_ask_claude", cloud)
    monkeypatch.setattr(project_rag, "local_ai_ready", not_ready)
    monkeypatch.setattr(project_rag, "current_model", model)
    monkeypatch.setattr(project_rag, "can_spend_cloud", yes)
    monkeypatch.setattr(project_rag.chat_cache, "get_cached", nothing)
    monkeypatch.setattr(project_rag.chat_cache, "put_cached", nothing)
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    async with AsyncSessionLocal() as db:
        out = await project_rag.answer_scoped_question(db, question=question)
    return sent, out


@needs_db
async def test_an_ordinary_passage_found_by_words_may_go_to_the_cloud(
    database: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for the test below: with nothing private, the passage is sent."""
    asset = await _file(tmp_path / "docs", "notes.txt", "Timber prices.")
    await _passage(asset, "The zanzibar timber arrives on Monday.")
    sent, out = await _ask_with_a_cloud(monkeypatch, "zanzibar")
    assert len(sent) == 1 and "zanzibar" in sent[0]
    assert out["citations"][0]["page_number"] == 3


@needs_db
@pytest.mark.parametrize(
    ("content", "heading", "question", "local_only"),
    [
        ("Zanzibar trip. CNIC 12345-1234567-1.", None, "zanzibar", False),
        # Found only by the new word matching: Urdu words and Urdu digits.
        ("زنجبار ۱۲۳۴۵-۱۲۳۴۵۶۷-۱", None, "زنجبار", False),  # noqa: RUF001
        ("میرا شناختی کارڈ زنجبار میں ہے", None, "زنجبار", False),
        ("Renew it before the zanzibar trip.", "Passport", "zanzibar", False),
        ("The zanzibar timber arrives on Monday.", None, "zanzibar", True),
    ],
)
async def test_a_private_passage_found_by_words_is_not_sent_to_the_cloud(
    database: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
    heading: str | None,
    question: str,
    local_only: bool,
) -> None:
    asset = await _file(tmp_path / "docs", "notes.txt", "Timber prices.", local_only=local_only)
    await _passage(asset, content, heading)
    sent, out = await _ask_with_a_cloud(monkeypatch, question)
    assert out["citations"], "the passage was not found, so the test proves nothing"
    assert sent == [] and out["is_private_local"] is True


@needs_db
async def test_nothing_close_enough_means_no_ai_is_asked(
    database: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = await _file(tmp_path / "docs", "notes.txt", "Timber prices.")
    await _passage(asset, "The timber arrives on Monday.")
    sent, out = await _ask_with_a_cloud(monkeypatch, "blood group")
    assert sent == [] and out["answer"] == project_rag.NOT_FOUND and out["citations"] == []


@needs_db
async def test_a_project_with_no_match_is_not_answered_from_its_newest_files(
    database: None, tmp_path: Path
) -> None:
    asset = await _file(tmp_path / "docs", "notes.txt", "Timber prices.")
    project = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(AssetLink(asset_id=asset.id, target_type=LinkTargetType.PROJECT, target_id=project))
        await db.commit()
        rows, _private = await project_rag._retrieve_scoped_assets(
            db, question="zanzibar", scope_type="PROJECT", scope_id=project, top_k=5
        )
    assert rows == []


@needs_db
async def test_files_that_are_not_there_are_never_found(database: None, tmp_path: Path) -> None:
    gone = (AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED)
    for status in gone:
        asset = await _file(tmp_path / "docs", f"zanzibar-{status.value}.txt", status=status)
        await _passage(asset, "The zanzibar timber arrives on Monday.")
        # One with no passages too: it can only be found by its name.
        await _file(tmp_path / "docs", f"zanzibar-{status.value}.jpg", "", status=status)
    async with AsyncSessionLocal() as db:
        assert await find_passages(db, "zanzibar", limit=10) == []
        assert await find_files(db, "zanzibar", limit=10) == []
        for retrieve in (project_rag._retrieve_scoped_chunks, project_rag._retrieve_scoped_assets):
            rows, _private = await retrieve(
                db, question="zanzibar", scope_type=None, scope_id=None, top_k=10
            )
            assert rows == []
