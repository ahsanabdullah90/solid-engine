# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""The map of where files live: what is in it, what is left out, and the search."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models
from app.db.models_system import StorageVolume, VolumeKind
from app.db.session import AsyncSessionLocal
from app.services import file_map, storage_volumes

pytestmark = needs_database


async def _seed(tmp_path: Path) -> str:
    """An open folder and a private one; returns the private one's id."""
    async with AsyncSessionLocal() as db:
        docs = models.WatchedRoot(name="Docs", root_path=str(tmp_path / "docs"), local_only=False)
        quiet = models.WatchedRoot(name="Quiet", root_path=str(tmp_path / "quiet"), local_only=True)
        health = models.Category(name="Health", is_sensitive=True)
        db.add_all([docs, quiet, health])
        for root in (docs, quiet):
            root.drive_label, root.drive_serial = "Archive", "AAAA1111"
        db.add(
            StorageVolume(
                mount_point=str(tmp_path),
                label="Archive",
                kind=VolumeKind.REMOVABLE,
                serial="AAAA1111",
                is_online=False,
            )
        )
        await db.flush()

        def asset(root: models.WatchedRoot, name: str, **more: Any) -> models.Asset:
            row = models.Asset(
                filename=Path(name).name,
                ext=".pdf",
                full_path=str(Path(root.root_path, name)),
                size_bytes=7,
                sha256="ab" * 32,
                root_id=root.id,
                summary="words from inside",
                **more,
            )
            db.add(row)
            return row

        asset(docs, "a/report.pdf")
        asset(docs, "flagged.pdf", private_found=True)
        asset(docs, "passport.pdf")
        sick = asset(docs, "scan.pdf")
        asset(docs, "gone.pdf", status=models.AssetStatus.QUARANTINED)
        asset(quiet, "diary.pdf")
        await db.flush()
        db.add(
            models.AssetLink(
                asset_id=sick.id,
                target_type=models.LinkTargetType.CATEGORY,
                target_id=health.id,
                confidence=1.0,
            )
        )
        await db.commit()
        return str(quiet.id)


def _lines(path: str) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as file:
        return [json.loads(line) for line in file]


async def _export(client: httpx.AsyncClient, out: Path, **more: Any) -> dict:
    reply = await client.post("/api/file-map/export", json={"folder": str(out), **more})
    assert reply.status_code == 200, reply.text
    return reply.json()


async def test_private_is_left_out_unless_ticked(client: httpx.AsyncClient, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    quiet = await _seed(tmp_path)

    plain = await _export(client, out)
    assert plain["files"] == 1
    assert plain["left_out"] == {
        "private_folder": 1,
        "private_file": 3,
        "unsafe_name": 0,
        "over_limit": 0,
    }
    head, folder, entry = _lines(plain["path"])
    assert head["solid_engine_map"] == 1 and folder["folder"]["name"] == "Docs"
    assert folder["folder"]["drive"] == "Archive"
    assert entry["f"] == "a/report.pdf" and entry["private"] is False
    text = gzip.decompress(Path(plain["path"]).read_bytes()).decode()
    for never in (str(tmp_path), "words from inside", "Health", "diary", "passport", "scan.pdf"):
        assert never not in text

    ticked = await _export(client, out, private_folder_ids=[quiet])
    assert ticked["files"] == 2 and ticked["path"] != plain["path"]
    assert {e["f"] for e in _lines(ticked["path"]) if "f" in e} == {"a/report.pdf", "diary.pdf"}

    all_of_it = await _export(client, out, private_folder_ids=[quiet], private_files=True)
    entries = {e["f"]: e["private"] for e in _lines(all_of_it["path"]) if "f" in e}
    assert entries == {
        "a/report.pdf": False,
        "diary.pdf": True,
        "flagged.pdf": True,
        "passport.pdf": True,
        "scan.pdf": True,
    }
    assert [p for p in out.iterdir() if p.name.endswith(".part")] == []


async def test_the_limit_is_kept_and_said(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    quiet = await _seed(tmp_path)
    monkeypatch.setattr(file_map, "MAX_ENTRIES", 1)
    written = await _export(client, out, private_folder_ids=[quiet], private_files=True)
    assert written["files"] == 1 and written["left_out"]["over_limit"] == 4


async def test_a_place_that_uploads_or_watches_is_refused(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    await _seed(tmp_path)
    for folder in (tmp_path / "docs", tmp_path / "Dropbox"):
        folder.mkdir(exist_ok=True)
        reply = await client.post("/api/file-map/export", json={"folder": str(folder)})
        assert reply.status_code == 400
        assert list(folder.iterdir()) == []


async def test_search_says_where_and_how_old(client: httpx.AsyncClient, tmp_path: Path) -> None:
    await _seed(tmp_path)
    found = (await client.get("/api/file-map/search", params={"q": "REPORT"})).json()
    (hit,) = found["hits"]
    assert (hit["folder"], hit["inside"], hit["drive"]) == ("Docs", "a/report.pdf", "Archive")
    assert hit["drive_connected"] is False and hit["seen_at"] and not found["more"]
    for words in ("gone", "%%"):
        assert (await client.get("/api/file-map/search", params={"q": words})).json()["hits"] == []


async def test_another_disk_on_the_same_letter_is_not_this_one(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "beach.jpg").write_bytes(b"sea")
    disk = {"is": ("Holidays", "AAAA1111")}
    monkeypatch.setattr(storage_volumes, "drive_identity", lambda path: disk["is"])
    async with AsyncSessionLocal() as db:
        root = models.WatchedRoot(name="Photos", root_path=str(folder), local_only=False)
        volume = StorageVolume(
            mount_point=str(tmp_path), label="Holidays", kind=VolumeKind.REMOVABLE, is_online=True
        )
        db.add_all([root, volume])
        await db.commit()
        root_id = root.id

    async def hit() -> dict:
        found = await client.get("/api/file-map/search", params={"q": "beach"})
        return found.json()["hits"][0]

    async def on_the_letter(label: str, serial: str) -> None:
        async with AsyncSessionLocal() as db:
            row = await db.scalar(select(StorageVolume))
            row.label, row.serial = label, serial
            await db.commit()

    assert (await client.post(f"/api/roots/{root_id}/reconcile")).status_code == 200
    await on_the_letter("Holidays", "AAAA1111")
    assert (await hit())["drive_connected"] is True

    await on_the_letter("Work", "BBBB2222")  # another USB disk got the same letter
    found = await hit()
    assert (found["drive"], found["drive_connected"]) == ("Holidays", False)

    # A scan that does not recognise the folder's marker changes nothing about its disk.
    (folder / ".solid_root").write_text("not ours")
    disk["is"] = ("Work", "BBBB2222")
    await client.post(f"/api/roots/{root_id}/reconcile")
    assert (await hit())["drive"] == "Holidays"


async def test_private_by_any_category_above_and_by_every_folder(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    async with AsyncSessionLocal() as db:
        outer = models.WatchedRoot(name="Outer", root_path=str(tmp_path / "o"), local_only=True)
        inner = models.WatchedRoot(
            name="Inner", root_path=str(tmp_path / "o" / "i"), local_only=True
        )
        docs = models.WatchedRoot(name="Docs", root_path=str(tmp_path / "d"), local_only=False)
        top = models.Category(name="Papers", is_sensitive=True)
        words = models.Category(name="Medical")
        db.add_all([outer, inner, docs, top, words])
        await db.flush()
        middle = models.Category(name="Mid", parent_id=top.id)
        db.add(middle)
        await db.flush()
        leaf = models.Category(name="Leaf", parent_id=middle.id)
        db.add(leaf)
        await db.flush()

        def asset(root: models.WatchedRoot, name: str) -> models.Asset:
            row = models.Asset(
                filename=name,
                ext=".txt",
                full_path=str(Path(root.root_path, name)),
                size_bytes=1,
                root_id=root.id,
            )
            db.add(row)
            return row

        rows = [asset(docs, "grandchild.txt"), asset(docs, "bywords.txt")]
        asset(inner, "twice.txt")
        await db.flush()
        for row, category in zip(rows, (leaf, words), strict=True):
            db.add(
                models.AssetLink(
                    asset_id=row.id,
                    target_type=models.LinkTargetType.CATEGORY,
                    target_id=category.id,
                    confidence=1.0,
                )
            )
        await db.commit()
        outer_id, inner_id = str(outer.id), str(inner.id)

    plain = await _export(client, out)
    assert plain["files"] == 0 and plain["left_out"]["private_file"] == 2
    assert (await _export(client, out, private_folder_ids=[inner_id]))["files"] == 0
    assert (await _export(client, out, private_folder_ids=[inner_id, outer_id]))["files"] == 1
    for name in ("grandchild", "bywords", "twice"):
        found = await client.get("/api/file-map/search", params={"q": name})
        assert found.json()["hits"][0]["private"] is True
