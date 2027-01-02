from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy.exc import IntegrityError

from app.api.routes import create_category
from app.api.routes_ops import ManualLinkRequest, link_asset_manually, trigger_reconcile
from app.api.schemas import CategoryCreate
from app.config import Settings, settings
from app.db.models import (
    Asset,
    AssetStatus,
    Category,
    LinkTargetType,
    Project,
    ProjectStatus,
    WatchedRoot,
)
from app.modules.sorting import nodes
from app.modules.sorting.nodes import apply_or_propose_node
from app.modules.sorting.workflow import make_workflow_thread_id
from app.services.extractors import extract_content_cpu
from app.watcher.reconciler import _walk_root_files

# ---------------------------------------------------------------------------
# P1-2: Async reconciliation walk & background ARQ enqueue
# ---------------------------------------------------------------------------


def test_walk_root_files_prunes_ignored_and_repo_subtrees(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    repo = root / "my_repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "README.md").write_text("# Repo", encoding="utf-8")
    (repo / "src" / "main.py").write_text("print('skip')", encoding="utf-8")
    (root / "notes.md").write_text("top level", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "pkg.js").write_text("ignore", encoding="utf-8")

    discovered, skipped_repos = _walk_root_files(root, [".git", "node_modules"], True)
    names = {p.name for p, _level in discovered}

    assert skipped_repos == 1
    assert "README.md" in names
    assert "notes.md" in names
    assert "main.py" not in names
    assert "pkg.js" not in names


@pytest.mark.asyncio
async def test_trigger_reconcile_background_enqueues_arq_job() -> None:
    root_id = uuid.uuid4()
    db = AsyncMock()
    db.get = AsyncMock(return_value=SimpleNamespace(id=root_id, root_path="/tmp/root"))

    fake_pool = AsyncMock()
    fake_pool.enqueue_job = AsyncMock(return_value=SimpleNamespace(job_id="arq-job-42"))
    fake_pool.aclose = AsyncMock()

    with patch("app.services.job_queue.create_pool", AsyncMock(return_value=fake_pool)):
        res = await trigger_reconcile(root_id, background=True, db=db)

    assert res == {
        "root_id": str(root_id),
        "status": "queued",
        "enqueued": True,
        "job_id": "arq-job-42",
    }
    fake_pool.enqueue_job.assert_awaited_once_with("reconcile_root_job", str(root_id))
    fake_pool.aclose.assert_awaited_once()


# ---------------------------------------------------------------------------
# P1-3: Unique per-run LangGraph thread_id on re-classification
# ---------------------------------------------------------------------------


def test_make_workflow_thread_id_is_unique_per_run() -> None:
    aid = str(uuid.uuid4())
    t1 = make_workflow_thread_id(aid)
    t2 = make_workflow_thread_id(aid)
    assert t1.startswith(f"asset-{aid}-")
    assert t2.startswith(f"asset-{aid}-")
    assert t1 != t2


@pytest.mark.asyncio
async def test_apply_or_propose_stores_state_thread_id_on_proposal(tmp_path: Path) -> None:
    root_dir = tmp_path / "Root"
    dest_dir = root_dir / "Sorted"
    root_dir.mkdir()
    dest_dir.mkdir()
    src_file = root_dir / "contract.txt"
    src_file.write_text("agreement", encoding="utf-8")

    asset_id = uuid.uuid4()
    project_id = uuid.uuid4()
    asset = SimpleNamespace(
        id=asset_id,
        skipped_steps=[],
        full_path=str(src_file),
        filename="contract.txt",
        summary=None,
        sha256=None,
        tags=[],
        status=AssetStatus.INDEXED,
    )
    project = SimpleNamespace(
        id=project_id, status=ProjectStatus.ACTIVE, canonical_folder=str(dest_dir)
    )
    added_objects: list[object] = []

    class FakeSessionCM:
        def __init__(self, session) -> None:
            self._session = session

        async def __aenter__(self):
            return self._session

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def fake_get(model, obj_id):
        if model is Asset:
            return asset
        if model is Project:
            return project
        return None

    db = AsyncMock()
    db.get = AsyncMock(side_effect=fake_get)
    db.scalar = AsyncMock(return_value=None)
    db.scalars = AsyncMock(
        side_effect=[
            SimpleNamespace(all=lambda: [str(root_dir)]),
            SimpleNamespace(all=lambda: [str(dest_dir)]),
            SimpleNamespace(all=lambda: []),  # moves of this file the owner undid (none)
            SimpleNamespace(all=lambda: []),  # older open proposals for this file (none)
        ]
    )
    db.add = MagicMock(side_effect=added_objects.append)
    db.commit = AsyncMock()

    async def fake_refresh(obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()

    db.refresh = AsyncMock(side_effect=fake_refresh)

    custom_thread = f"asset-{asset_id}-deadbeef"
    with (
        patch.object(nodes, "AsyncSessionLocal", return_value=FakeSessionCM(db)),
        patch.object(nodes, "publish_event", AsyncMock()),
    ):
        res = await apply_or_propose_node(
            {
                "asset_id": str(asset_id),
                "thread_id": custom_thread,
                "classification_source": "DEEPSEEK",
                "classification": {
                    "confidence": 0.95,
                    "target_type": "PROJECT",
                    "target_id": str(project_id),
                    "suggested_move_folder": str(dest_dir),
                },
            }
        )

    assert res["final_status"] == "AWAITING_APPROVAL"
    proposals = [obj for obj in added_objects if hasattr(obj, "langgraph_thread_id")]
    assert len(proposals) == 1
    assert proposals[0].langgraph_thread_id == custom_thread


# ---------------------------------------------------------------------------
# P1-4: CWD-independent .env & thumbnail_cache_dir
# ---------------------------------------------------------------------------


def test_config_and_extractor_paths_are_cwd_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = Path(str(Settings.model_config["env_file"]))
    assert env_path.is_absolute()
    assert env_path.name == ".env"
    assert env_path.parent == Path(__file__).resolve().parents[2]  # whatever the folder is called

    thumb_cfg = Path(settings.thumbnail_cache_dir)
    assert thumb_cfg.is_absolute()
    assert thumb_cfg.parts[-2:] == (".solid_cache", "thumbnails")

    # Even from a different working directory, default thumbnail cache uses settings.thumbnail_cache_dir
    img_path = tmp_path / "photo.png"
    Image.new("RGB", (64, 64), color=(10, 120, 220)).save(img_path)

    custom_cache = tmp_path / "abs_cache"
    monkeypatch.setattr(settings, "thumbnail_cache_dir", str(custom_cache))
    monkeypatch.chdir(tmp_path)

    res = extract_content_cpu(img_path, asset_id="cwd-check-1")
    assert res.thumbnail_path is not None
    assert Path(res.thumbnail_path).parent == custom_cache
    assert Path(res.thumbnail_path).exists()


# ---------------------------------------------------------------------------
# P1-5: Hardened Category duplicate (409) & Manual Link target (404) checks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_category_returns_404_missing_parent_and_409_on_duplicate() -> None:
    # Missing parent_id -> 404
    db_missing_parent = AsyncMock()
    db_missing_parent.get = AsyncMock(return_value=None)
    with pytest.raises(HTTPException) as exc404:
        await create_category(
            CategoryCreate(name="Receipts", parent_id=uuid.uuid4()), db=db_missing_parent
        )
    assert exc404.value.status_code == 404

    # Existing duplicate -> 409
    db_dup = AsyncMock()
    db_dup.scalar = AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4(), name="Finance"))
    with pytest.raises(HTTPException) as exc409:
        await create_category(CategoryCreate(name="finance"), db=db_dup)
    assert exc409.value.status_code == 409

    # Race IntegrityError fallback -> 409
    db_race = AsyncMock()
    db_race.scalar = AsyncMock(return_value=None)
    db_race.add = MagicMock()
    db_race.commit = AsyncMock(side_effect=IntegrityError("stmt", {}, Exception("dup")))
    db_race.rollback = AsyncMock()
    with pytest.raises(HTTPException) as exc_race:
        await create_category(CategoryCreate(name="Finance"), db=db_race)
    assert exc_race.value.status_code == 409
    db_race.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_link_asset_manually_returns_404_when_target_missing() -> None:
    asset_id = uuid.uuid4()
    missing_project_id = uuid.uuid4()
    asset = SimpleNamespace(id=asset_id, root_id=uuid.uuid4(), status=AssetStatus.INBOX)

    async def fake_get(model, obj_id):
        if model is Asset:
            return asset
        if model in (Project, Category, WatchedRoot):
            return None
        return None

    db = AsyncMock()
    db.get = AsyncMock(side_effect=fake_get)

    with pytest.raises(HTTPException) as exc_info:
        await link_asset_manually(
            asset_id,
            ManualLinkRequest(target_type=LinkTargetType.PROJECT, target_id=missing_project_id),
            db=db,
        )
    assert exc_info.value.status_code == 404
