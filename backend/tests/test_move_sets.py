"""The list of waiting moves (8E PR 2): every waiting move, each marked, and nothing moves."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.db.models import (
    ActionProposal,
    Asset,
    MoveSet,
    MoveSetLine,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.main import app
from app.services import llm_clients, move_sets
from app.services.approvals import file_fingerprint


@pytest.fixture
def watched(tmp_path: Path) -> Path:
    folder = tmp_path / "watched"
    folder.mkdir()
    return folder.resolve()


async def _root(watched: Path, **more: Any) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(watched), **more)
        db.add(root)
        await db.commit()
        return root.id


async def _wanted(
    root_id: uuid.UUID,
    source: Path,
    destination: Path | str | None,
    *,
    text: str | None = None,
    status: ProposalStatus = ProposalStatus.PROPOSED,
    action: ProposalActionType = ProposalActionType.MOVE,
    more: dict[str, str] | None = None,
) -> uuid.UUID:
    """A file and a move of it waiting for an answer."""
    source.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        source.write_text(text or source.name, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.full_path == str(source)))
        if asset is None:
            asset = Asset(root_id=root_id, full_path=str(source), filename=source.name)
            db.add(asset)
            await db.flush()
        payload = {"source_path": str(source), **await file_fingerprint(asset), **(more or {})}
        if destination is not None:
            payload["destination_path"] = str(destination)
        proposal = ActionProposal(
            asset_id=asset.id, action_type=action, payload=payload, status=status
        )
        db.add(proposal)
        await db.commit()
        return proposal.id


async def _build() -> MoveSet:
    async with AsyncSessionLocal() as db:
        return await move_sets.build_move_set(db)


def _notes(built: MoveSet) -> dict[str, str | None]:
    return {Path(line.source_path).name: line.note for line in built.lines}


async def test_each_line_says_what_is_wrong_and_nothing_moves(watched: Path) -> None:
    root = await _root(watched)
    out = watched / "filed"
    out.mkdir()
    (out / "taken.txt").write_text("there first")
    await _wanted(root, watched / "fine.txt", out / "fine.txt")
    await _wanted(root, watched / "taken.txt", out / "taken.txt")
    await _wanted(root, watched / "gone.txt", out / "gone.txt")
    await _wanted(root, watched / "edited.txt", out / "edited.txt")
    await _wanted(root, watched / "outside.txt", watched.parent / "elsewhere" / "outside.txt")
    await _wanted(root, watched / "nowhere.txt", None)
    await _wanted(root, watched / "home.txt", watched / "home.txt")
    (watched / "gone.txt").unlink()
    (watched / "edited.txt").write_text("edited, and longer than before")
    before = sorted(watched.rglob("*"))

    built = await _build()

    assert _notes(built) == {
        "fine.txt": None,
        "taken.txt": move_sets.EXISTS,
        "gone.txt": move_sets.FILE_MISSING,
        "edited.txt": move_sets.FILE_CHANGED,
        "outside.txt": move_sets.NOT_ALLOWED,
        "nowhere.txt": move_sets.NOT_ALLOWED,
        "home.txt": move_sets.ALREADY_THERE,
    }
    assert sorted(watched.rglob("*")) == before
    async with AsyncSessionLocal() as db:
        statuses = set((await db.scalars(select(ActionProposal.status))).all())
    assert statuses == {ProposalStatus.PROPOSED}


async def test_a_renamed_file_and_one_never_fingerprinted_count_as_changed(watched: Path) -> None:
    root = await _root(watched)
    renamed = await _wanted(root, watched / "old.txt", watched / "filed" / "old.txt")
    unread = await _wanted(root, watched / "unread.txt", watched / "filed" / "unread.txt")
    async with AsyncSessionLocal() as db:
        first = await db.get(ActionProposal, renamed)
        (watched / "old.txt").rename(watched / "new.txt")
        (await db.get(Asset, first.asset_id)).full_path = str(watched / "new.txt")
        second = await db.get(ActionProposal, unread)
        second.payload = {k: v for k, v in second.payload.items() if k != "file_sha256"}
        await db.commit()

    assert set(_notes(await _build()).values()) == {move_sets.FILE_CHANGED}


@pytest.mark.parametrize("same", ["size", "time"])
async def test_size_and_time_each_show_an_edit(watched: Path, same: str) -> None:
    root = await _root(watched)
    path = watched / "a.txt"
    await _wanted(root, path, watched / "filed" / "a.txt", text="0123456789")
    seen = path.stat()
    path.write_text("abcdefghij" if same == "size" else "longer than it was before")
    later = seen.st_mtime_ns + (10**9 if same == "size" else 0)
    os.utime(path, ns=(seen.st_atime_ns, later))

    assert _notes(await _build()) == {"a.txt": move_sets.FILE_CHANGED}


@pytest.mark.parametrize("second", ["Report.txt", "report.txt.", "report.txt "])
async def test_two_lines_that_want_one_name_are_both_marked(watched: Path, second: str) -> None:
    root = await _root(watched)
    await _wanted(root, watched / "a" / "report.txt", watched / "filed" / "report.txt")
    await _wanted(root, watched / "b" / "other.txt", watched / "filed" / second)

    assert set(_notes(await _build()).values()) == {move_sets.SAME_DESTINATION}


async def test_two_ways_to_one_folder_are_the_same_place(watched: Path) -> None:
    root = await _root(watched)
    (watched / "filed").mkdir()
    (watched / "link").symlink_to(watched / "filed", target_is_directory=True)
    await _wanted(root, watched / "a.txt", watched / "filed" / "new" / "same.txt")
    await _wanted(root, watched / "b.txt", watched / "link" / "New" / "same.txt")

    assert set(_notes(await _build()).values()) == {move_sets.SAME_DESTINATION}


async def test_a_name_where_another_lines_file_still_lies_counts_as_taken(watched: Path) -> None:
    root = await _root(watched)
    await _wanted(root, watched / "a.txt", watched / "b.txt")
    await _wanted(root, watched / "b.txt", watched / "filed" / "b.txt")

    assert _notes(await _build()) == {"a.txt": move_sets.EXISTS, "b.txt": None}


async def test_only_waiting_moves_are_listed(watched: Path) -> None:
    root = await _root(watched)
    await _wanted(root, watched / "waiting.txt", watched / "filed" / "waiting.txt")
    await _wanted(
        root, watched / "done.txt", watched / "filed" / "done.txt", status=ProposalStatus.EXECUTED
    )
    await _wanted(root, watched / "link.txt", None, action=ProposalActionType.LINK)

    assert list(_notes(await _build())) == ["waiting.txt"]


async def test_the_list_stops_at_its_limit_and_says_how_many_are_left(
    watched: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert move_sets.MAX_LINES == 500
    monkeypatch.setattr(move_sets, "MAX_LINES", 200)
    root = await _root(watched)
    async with AsyncSessionLocal() as db:
        for number in range(201):
            asset = Asset(root_id=root, full_path=str(watched / f"{number}.txt"), filename="x")
            db.add(asset)
            await db.flush()
            db.add(
                ActionProposal(asset_id=asset.id, action_type=ProposalActionType.MOVE, payload={})
            )
        await db.commit()

    async with _client() as client:
        listed = (await client.post("/api/move-sets")).json()
        again = (await client.get(f"/api/move-sets/{listed['id']}")).json()

    assert (len(listed["lines"]), listed["left_out"]) == (200, 1)
    assert again == listed


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    )


async def test_a_new_list_removes_the_older_unanswered_one(watched: Path) -> None:
    root = await _root(watched)
    await _wanted(root, watched / "a.txt", watched / "filed" / "a.txt")
    first = await _build()
    second = await _build()

    async with AsyncSessionLocal() as db:
        kept = await move_sets.read_move_set(db, second.id)
        assert len((await db.scalars(select(MoveSetLine))).all()) == 1
    assert kept.status == move_sets.OPEN
    async with _client() as client:
        old = await client.get(f"/api/move-sets/{first.id}")
    assert (old.status_code, old.json()["detail"]) == (
        404,
        "This list is out of date. Load it again.",
    )


async def test_an_answered_list_stays(watched: Path) -> None:
    root = await _root(watched)
    await _wanted(root, watched / "a.txt", watched / "filed" / "a.txt")
    first = await _build()
    async with AsyncSessionLocal() as db:
        (await db.get(MoveSet, first.id)).status = "DONE"
        await db.commit()
    await _build()

    async with AsyncSessionLocal() as db:
        assert await move_sets.read_move_set(db, first.id) is not None


async def test_each_line_says_what_the_file_would_be_filed_under(watched: Path) -> None:
    root = await _root(watched)
    async with AsyncSessionLocal() as db:
        project = Project(name="Taxes", slug="taxes")
        db.add(project)
        await db.commit()
    kept = {"target_type": "PROJECT", "target_id": str(project.id), "target_name": "Old name"}
    gone = {"target_type": "CATEGORY", "target_id": str(uuid.uuid4()), "target_name": "Bills"}
    await _wanted(root, watched / "a.txt", watched / "filed" / "a.txt", more=kept)
    await _wanted(root, watched / "b.txt", watched / "filed" / "b.txt", more=gone)
    first = await _build()

    assert [(x.target_type, x.target_name, x.note) for x in first.lines] == [
        ("PROJECT", "Taxes", None),  # the name it has now
        ("CATEGORY", None, move_sets.TARGET_GONE),
    ]
    async with AsyncSessionLocal() as db:
        (await db.get(Project, project.id)).name = "Renamed"
        await db.commit()
    again = await _build()
    for line, other in zip(again.lines, first.lines, strict=True):
        line.id = other.id  # compare what is shown, not the new line ids
    assert move_sets._fingerprint(again.lines) != first.fingerprint


async def test_a_file_that_cannot_be_looked_at_gets_its_own_note(
    watched: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await _root(watched)
    await _wanted(root, watched / "locked.txt", watched / "filed" / "locked.txt")
    await _wanted(root, watched / "fine.txt", watched / "filed" / "fine.txt")
    real = Path.is_file

    def refused(self: Path) -> bool:
        if self.name == "locked.txt":
            raise PermissionError("not allowed to look")
        return real(self)

    monkeypatch.setattr(Path, "is_file", refused)

    assert _notes(await _build()) == {"locked.txt": move_sets.NOT_READABLE, "fine.txt": None}


async def test_a_private_file_is_listed_without_any_cloud_call(
    watched: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("a cloud model was called")

    for name in ("classify_with_deepseek", "review_with_claude"):
        monkeypatch.setattr(llm_clients, name, never)
    root = await _root(watched, local_only=True)
    private = watched / "passport scan.txt"
    await _wanted(root, private, watched / "filed" / private.name)

    built = await _build()

    assert [(line.source_path, line.note) for line in built.lines] == [(str(private), None)]
