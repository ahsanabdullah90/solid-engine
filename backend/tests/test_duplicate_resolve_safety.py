"""Resolving duplicates never sets aside the last good copy: every check runs before a file moves."""

# ruff: noqa: F811  (the tests take the imported "client" fixture by name)

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_api_routes import client, pytestmark  # noqa: F401

from app.db.models import DuplicateGroup, DuplicateMatchType
from app.db.session import AsyncSessionLocal

TEXT = b"the same bytes in every copy\n" * 500


async def _group(
    client: httpx.AsyncClient, folder: Path, names: tuple[str, ...]
) -> tuple[dict[str, Any], dict[str, str]]:
    for name in names:
        (folder / name).write_bytes(TEXT)
    root = await client.post(
        "/api/roots", json={"name": "dups", "root_path": str(folder), "local_only": True}
    )
    await client.post(f"/api/roots/{root.json()['id']}/reconcile")
    group = (await client.get("/api/duplicates")).json()[0]
    return group, {m["filename"]: m["asset_id"] for m in group["members"]}


def _files(folder: Path) -> dict[str, bytes]:
    """Every user file under the folder, quarantine included, so that a move shows."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and p.suffix == ".txt"
    }


async def _refused(
    client: httpx.AsyncClient, folder: Path, group_id: str, keep_id: str, status: int
) -> str:
    before = _files(folder)
    answer = await client.post(
        f"/api/duplicates/{group_id}/resolve", json={"canonical_asset_id": keep_id}
    )
    assert answer.status_code == status, answer.text
    assert _files(folder) == before, "a refused request moved a file"
    return answer.json()["detail"]


@pytest.mark.parametrize("which", ["unknown", "another file"])
async def test_the_kept_file_must_be_a_copy_in_the_group(
    client: httpx.AsyncClient, tmp_path: Path, which: str
) -> None:
    (tmp_path / "other.txt").write_text("something else entirely", encoding="utf-8")
    group, _ = await _group(client, tmp_path, ("a.txt", "b.txt"))
    assets = (await client.get("/api/assets")).json()
    other = next(a["id"] for a in assets if a["filename"] == "other.txt")

    keep = other if which == "another file" else str(uuid.uuid4())
    await _refused(client, tmp_path, group["id"], keep, 400)


async def test_a_closed_group_is_not_resolved_again(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt"))
    await client.post(f"/api/duplicates/{group['id']}/ignore")
    await _refused(client, tmp_path, group["id"], ids["a.txt"], 409)


async def test_a_second_choice_cannot_set_aside_what_the_first_one_kept(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt"))
    answers = await asyncio.gather(
        *(
            client.post(
                f"/api/duplicates/{group['id']}/resolve", json={"canonical_asset_id": ids[name]}
            )
            for name in ("a.txt", "b.txt")
        )
    )
    assert sorted(a.status_code for a in answers) == [200, 409]
    assert len([name for name in ("a.txt", "b.txt") if (tmp_path / name).exists()]) == 1


async def test_a_kept_file_that_is_gone_keeps_the_other_copies(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt"))
    (tmp_path / "a.txt").rename(tmp_path / "moved away.txt")
    assert "a.txt" in await _refused(client, tmp_path, group["id"], ids["a.txt"], 409)


@pytest.mark.parametrize("edited", ["a.txt", "b.txt", "c.txt"])
async def test_a_copy_edited_since_the_scan_stops_the_whole_request(
    client: httpx.AsyncClient, tmp_path: Path, edited: str
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt", "c.txt"))
    (tmp_path / edited).write_bytes(TEXT.replace(b"same", b"new!"))  # same size
    detail = await _refused(client, tmp_path, group["id"], ids["a.txt"], 409)
    assert "no longer the same" in detail and (edited == "a.txt" or edited in detail)


async def test_a_copy_that_vanished_since_the_scan_stops_the_whole_request(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt", "c.txt"))
    (tmp_path / "c.txt").rename(tmp_path / "moved away.txt")
    assert "c.txt" in await _refused(client, tmp_path, group["id"], ids["a.txt"], 409)


async def test_two_entries_for_one_file_on_disk_move_nothing(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt"))
    (tmp_path / "b.txt").rename(tmp_path / "spare.txt")
    try:
        (tmp_path / "b.txt").hardlink_to(tmp_path / "a.txt")
    except OSError:
        pytest.skip("this file system has no hard links")
    detail = await _refused(client, tmp_path, group["id"], ids["a.txt"], 409)
    assert "one file on disk" in detail


async def test_near_duplicates_may_differ_but_the_kept_one_must_be_there(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, ids = await _group(client, tmp_path, ("a.txt", "b.txt"))
    async with AsyncSessionLocal() as db:
        row = await db.get(DuplicateGroup, uuid.UUID(group["id"]))
        row.match_type = DuplicateMatchType.NEAR_TEXT
        await db.commit()
    (tmp_path / "b.txt").write_bytes(b"a near copy says something a little different")

    answer = await client.post(
        f"/api/duplicates/{group['id']}/resolve", json={"canonical_asset_id": ids["a.txt"]}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["quarantined"] == [ids["b.txt"]]
    assert (tmp_path / "a.txt").read_bytes() == TEXT


async def test_a_missing_file_is_marked_and_a_group_of_one_is_not_listed(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group, _ = await _group(client, tmp_path, ("a.txt", "b.txt", "c.txt"))
    root_id = (await client.get("/api/roots")).json()[0]["id"]
    assert not any(m["gone"] for m in group["members"])

    (tmp_path / "a.txt").unlink()
    await client.post(f"/api/roots/{root_id}/reconcile")
    [listed] = (await client.get("/api/duplicates")).json()
    assert {m["filename"]: m["gone"] for m in listed["members"]} == {
        "a.txt": True,
        "b.txt": False,
        "c.txt": False,
    }
    assert listed["reclaimable_bytes"] == len(TEXT)

    (tmp_path / "b.txt").unlink()
    await client.post(f"/api/roots/{root_id}/reconcile")
    assert (await client.get("/api/duplicates")).json() == []
