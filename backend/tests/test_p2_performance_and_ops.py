from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.routes_ops import get_dashboard_summary
from app.db.models import (
    AssetStatus,
    DuplicateGroupStatus,
    DuplicateMatchType,
)
from app.modules.duplicates import dedup
from app.modules.duplicates import near as near_dedup
from app.modules.duplicates.routes import ignore_duplicate_group, list_open_duplicates

# ---------------------------------------------------------------------------
# P2-1: Eliminate N+1 DB queries in Dashboard, Duplicates & Exact Dedup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_summary_batches_counts_and_sizes_without_db_get() -> None:
    keep_id = uuid.uuid4()
    dup1_id = uuid.uuid4()
    dup2_id = uuid.uuid4()

    grp = SimpleNamespace(
        id=uuid.uuid4(),
        canonical_asset_id=keep_id,
        members=[
            SimpleNamespace(asset_id=keep_id),
            SimpleNamespace(asset_id=dup1_id),
            SimpleNamespace(asset_id=dup2_id),
        ],
    )

    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[
            SimpleNamespace(
                all=lambda: [
                    (AssetStatus.LINKED, 10),
                    (AssetStatus.INBOX, 3),
                    (AssetStatus.MISSING, 1),
                    (AssetStatus.QUARANTINED, 2),
                ]
            ),
            SimpleNamespace(all=lambda: [(dup1_id, 1024), (dup2_id, 2048)]),
        ]
    )
    db.scalar = AsyncMock(side_effect=[4, 2, 1])  # pending_proposals, total_projects, total_roots
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [grp]))
    db.get = AsyncMock(side_effect=AssertionError("N+1 db.get should never be called"))

    summary = await get_dashboard_summary(db=db)
    assert summary.total_assets == 16
    assert summary.linked_count == 10
    assert summary.inbox_count == 3
    assert summary.missing_count == 1
    assert summary.quarantined_count == 2
    assert summary.open_duplicate_groups == 1
    assert summary.reclaimable_bytes == 3072
    assert summary.pending_proposals == 4
    assert summary.total_projects == 2
    assert summary.total_roots == 1
    db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_open_duplicates_batch_loads_assets_without_db_get() -> None:
    a1_id = uuid.uuid4()
    a2_id = uuid.uuid4()
    g_id = uuid.uuid4()
    grp = SimpleNamespace(
        id=g_id,
        match_type=DuplicateMatchType.EXACT,
        similarity_score=1.0,
        canonical_asset_id=a1_id,
        diff_summary=None,
        members=[
            SimpleNamespace(asset_id=a1_id, canonical_score=80.0),
            SimpleNamespace(asset_id=a2_id, canonical_score=50.0),
        ],
    )
    a1 = SimpleNamespace(
        id=a1_id,
        full_path="/proj/a.txt",
        filename="a.txt",
        size_bytes=500,
        status=AssetStatus.INDEXED,
    )
    a2 = SimpleNamespace(
        id=a2_id,
        full_path="/dl/a.txt",
        filename="a.txt",
        size_bytes=500,
        status=AssetStatus.INDEXED,
    )

    db = AsyncMock()
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [grp]))
    db.execute = AsyncMock(return_value=[a1, a2])  # one read for all the files
    db.get = AsyncMock(side_effect=AssertionError("N+1 db.get should never be called"))

    groups = await list_open_duplicates(db=db)
    assert len(groups) == 1
    assert groups[0].reclaimable_bytes == 500
    assert [m.asset_id for m in groups[0].members] == [a1_id, a2_id]
    db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_detect_exact_duplicates_preloads_scoring_context_once() -> None:
    a1 = SimpleNamespace(
        id=uuid.uuid4(),
        status=AssetStatus.NEW,
        size_bytes=100,
        fast_hash="fast1",
        sha256="sha1",
        full_path="/proj/alpha/file.txt",
        filename="file.txt",
        file_created_at=None,
    )
    a2 = SimpleNamespace(
        id=uuid.uuid4(),
        status=AssetStatus.INDEXED,
        size_bytes=100,
        fast_hash="fast1",
        sha256="sha1",
        full_path="/dl/file.txt",
        filename="file.txt",
        file_created_at=None,
    )
    a3 = SimpleNamespace(
        id=uuid.uuid4(),
        status=AssetStatus.INDEXED,
        size_bytes=100,
        fast_hash="fast1",
        sha256="sha1",
        full_path="/tmp/file (1).txt",
        filename="file (1).txt",
        file_created_at=None,
    )

    db = AsyncMock()
    # 1. same_size, 2. groups kept before, 3. project folders, 4. verified asset ids
    db.scalars = AsyncMock(
        side_effect=[
            SimpleNamespace(all=lambda: [a2, a3]),
            SimpleNamespace(all=lambda: []),
            SimpleNamespace(all=lambda: ["/proj/alpha"]),
            SimpleNamespace(all=lambda: [a1.id]),
        ]
    )
    db.scalar = AsyncMock(return_value=None)  # no existing group
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    with patch.object(dedup, "publish_event", AsyncMock()):
        grp = await dedup.detect_exact_duplicates(db, a1)

    assert grp is not None
    assert grp.canonical_asset_id == a1.id
    # Exactly 4 scalars calls total regardless of having 3 members (no per-member N+1 queries)
    assert db.scalars.await_count == 4


# ---------------------------------------------------------------------------
# P2-2: Projected Column Queries in detect_near_image_duplicates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_detect_near_image_duplicates_projects_columns_and_hydrates_only_matches() -> None:
    anchor = SimpleNamespace(
        id=uuid.uuid4(),
        status=AssetStatus.INDEXED,
        perceptual_hash="ffffffffffffffff",
        sha256="sha-anchor",
        full_path="/imgs/orig.png",
        filename="orig.png",
        file_created_at=None,
        size_bytes=2_000_000,
    )
    far_id = uuid.uuid4()
    close_id = uuid.uuid4()

    # Case 1: no pHash match -> zero ORM hydration calls
    db_no_match = AsyncMock()
    db_no_match.begin_nested = MagicMock(side_effect=RuntimeError("no savepoint"))  # Python loop
    db_no_match.execute = AsyncMock(
        return_value=SimpleNamespace(all=lambda: [(far_id, "0000000000000000", "sha-far")])
    )
    db_no_match.scalars = AsyncMock()

    res_none = await near_dedup.detect_near_image_duplicates(db_no_match, anchor)
    assert res_none is None
    db_no_match.scalars.assert_not_awaited()

    # Case 2: 1 close match -> hydrates only matched Asset(s) and creates NEAR_IMAGE group
    matched_asset = SimpleNamespace(
        id=close_id,
        status=AssetStatus.INDEXED,
        perceptual_hash="fffffffffffffffe",
        sha256="sha-close",
        full_path="/imgs/copy.png",
        filename="copy.png",
        file_created_at=None,
        size_bytes=1_000_000,
    )
    db_match = AsyncMock()
    db_match.begin_nested = MagicMock(side_effect=RuntimeError("no savepoint"))  # Python loop
    db_match.execute = AsyncMock(
        return_value=SimpleNamespace(
            all=lambda: [
                (far_id, "0000000000000000", "sha-far"),
                (close_id, "fffffffffffffffe", "sha-close"),
            ]
        )
    )
    db_match.scalars = AsyncMock(
        side_effect=[
            SimpleNamespace(all=lambda: [matched_asset]),  # the matched files
            SimpleNamespace(all=lambda: []),  # no group kept before
        ]
    )
    db_match.scalar = AsyncMock(return_value=None)
    db_match.add = MagicMock()
    db_match.flush = AsyncMock()
    db_match.commit = AsyncMock()
    db_match.refresh = AsyncMock()

    grp = await near_dedup.detect_near_image_duplicates(db_match, anchor)
    assert grp is not None
    assert grp.match_type == DuplicateMatchType.NEAR_IMAGE
    assert grp.canonical_asset_id == anchor.id


# ---------------------------------------------------------------------------
# P2-4: Ignore Duplicate Group Endpoint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ignore_duplicate_group_sets_ignored_and_404_when_missing() -> None:
    gid = uuid.uuid4()
    group = SimpleNamespace(
        id=gid,
        status=DuplicateGroupStatus.OPEN,
        resolved_at=None,
        members=[],
        diff_summary=None,
    )

    db = AsyncMock()
    db.scalar = AsyncMock(return_value=group)
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: []))
    db.commit = AsyncMock()

    res = await ignore_duplicate_group(gid, db=db)
    assert res == {"group_id": str(gid), "status": "IGNORED"}
    assert group.status == DuplicateGroupStatus.IGNORED
    assert group.resolved_at is not None

    db_missing = AsyncMock()
    db_missing.scalar = AsyncMock(return_value=None)
    with pytest.raises(HTTPException) as exc_info:
        await ignore_duplicate_group(uuid.uuid4(), db=db_missing)
    assert exc_info.value.status_code == 404
