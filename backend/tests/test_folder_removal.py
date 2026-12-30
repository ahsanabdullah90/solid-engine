"""Removing a private folder: refused while files it covers are elsewhere."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from test_api_routes import client, pytestmark  # noqa: F401  (the fixture, the database skip)

from app.db.models import Asset, AssetStatus
from app.db.session import AsyncSessionLocal


async def _folder(client: httpx.AsyncClient, path: Path, *, private: bool) -> str:  # noqa: F811
    path.mkdir(parents=True, exist_ok=True)
    created = await client.post(
        "/api/roots", json={"name": path.name, "root_path": str(path), "local_only": private}
    )
    assert created.status_code == 201
    return created.json()["id"]


async def _file_that_moved(
    client: httpx.AsyncClient,  # noqa: F811
    root_id: str,
    folder: Path,
    now_at: Path,
    status: AssetStatus = AssetStatus.INDEXED,
) -> str:
    (folder / "letter.txt").write_text("words", encoding="utf-8")
    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200
    asset_id = (await client.get("/api/assets")).json()[0]["id"]
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        asset.full_path, asset.status = str(now_at), status
        await db.commit()
    return asset_id


@pytest.mark.parametrize("target", [None, False], ids=["no_folder", "open_folder"])
async def test_a_private_folder_stays_while_its_files_are_elsewhere(
    client: httpx.AsyncClient,  # noqa: F811
    tmp_path: Path,
    target: bool | None,
) -> None:
    mine, other = tmp_path / "Mine", tmp_path / "Other"
    root_id = await _folder(client, mine, private=True)
    other.mkdir()
    if target is not None:
        await _folder(client, other, private=target)
    asset_id = await _file_that_moved(client, root_id, mine, other / "letter.txt")

    refused = await client.delete(f"/api/roots/{root_id}")

    assert refused.status_code == 409
    assert refused.json()["detail"].startswith("1 file that came from this private folder is")
    assert "Pause it instead" in refused.json()["detail"]
    async with AsyncSessionLocal() as db:
        assert str((await db.get(Asset, uuid.UUID(asset_id))).root_id) == root_id


@pytest.mark.parametrize(
    ("private", "target", "status"),
    [
        (True, True, AssetStatus.INDEXED),  # handed to another private folder
        (True, None, AssetStatus.ARCHIVED),  # deleted for good: nothing left to keep
        (False, None, AssetStatus.INDEXED),  # the folder was never private
    ],
)
async def test_a_folder_is_removed_when_nothing_loses_its_privacy(
    client: httpx.AsyncClient,  # noqa: F811
    tmp_path: Path,
    private: bool,
    target: bool | None,
    status: AssetStatus,
) -> None:
    mine, other = tmp_path / "Mine", tmp_path / "Other"
    root_id = await _folder(client, mine, private=private)
    other.mkdir()
    if target is not None:
        await _folder(client, other, private=target)
    await _file_that_moved(client, root_id, mine, other / "letter.txt", status)

    assert (await client.delete(f"/api/roots/{root_id}")).status_code == 204


@pytest.mark.parametrize(("outer_private", "status"), [(False, 409), (True, 204)])
async def test_a_private_folder_inside_another(
    client: httpx.AsyncClient,  # noqa: F811
    tmp_path: Path,
    outer_private: bool,
    status: int,
) -> None:
    outer, inner = tmp_path / "Outer", tmp_path / "Outer" / "Inner"
    await _folder(client, outer, private=outer_private)
    root_id = await _folder(client, inner, private=True)
    for name in ("one.txt", "two.txt"):
        (inner / name).write_text(name, encoding="utf-8")
    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200

    answer = await client.delete(f"/api/roots/{root_id}")

    assert answer.status_code == status
    if status == 409:
        assert "lies inside a folder that is not private" in answer.json()["detail"]
        assert "the privacy of its 2 files" in answer.json()["detail"]
