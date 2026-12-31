# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""The map of where files live: what is in it, what is left out, and the search."""

from __future__ import annotations

import asyncio
import gzip
import io
import json
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from sqlalchemy import select
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.config import settings
from app.db import models
from app.db.models_system import StorageVolume, VolumeKind
from app.db.session import AsyncSessionLocal
from app.services import file_map, file_map_import, settings_file, storage_volumes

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


def _packed(*lines: object) -> bytes:
    return gzip.compress(b"".join(json.dumps(line).encode() + b"\n" for line in lines))


_HEAD = {"solid_engine_map": 1, "pc": "laptop", "written": "2026-01-02T03:04:05+00:00"}
_DIR = {"folder": {"name": "Photos", "private": False, "drive": "Blue"}}


def _file(path: str) -> dict:
    return {"f": path, "size": 5, "private": True}


async def _send(client: httpx.AsyncClient, data: bytes, **form: str) -> httpx.Response:
    return await client.post("/api/file-map/maps", files={"file": ("m.gz", data)}, data=form)


async def _done(client: httpx.AsyncClient) -> dict:
    for _ in range(200):
        answer = (await client.get("/api/file-map/maps")).json()
        if answer["reading"]["state"] != "reading":
            return answer
        await asyncio.sleep(0.05)
    raise AssertionError("the map was never read")


async def test_another_computers_map_is_found_replaced_and_forgotten(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    async with AsyncSessionLocal() as db:
        before = len((await db.scalars(select(models.Asset))).all())
    assert (await _send(client, _packed(_HEAD, _DIR, _file("a/beach.jpg")))).json()["started"]
    answer = await _done(client)
    assert answer["maps"][0]["entries"] == 1
    (hit,) = (await client.get("/api/file-map/search", params={"q": "beach"})).json()["hits"]
    assert (hit["pc"], hit["drive"], hit["private"]) == ("laptop", "Blue", True)
    assert hit["drive_connected"] is None and hit["as_of"].startswith("2026-01-02")
    async with AsyncSessionLocal() as db:
        assert len((await db.scalars(select(models.Asset))).all()) == before

    newer = _packed(_HEAD, _DIR, _file("b/city.jpg"), _file("c/hill.jpg"))
    asked = (await _send(client, newer)).json()
    assert asked["started"] is False and asked["ask"] == "replace"
    assert (await _send(client, newer, replace="true")).json()["started"]
    answer = await _done(client)
    assert [m["entries"] for m in answer["maps"]] == [2]

    # A map of this computer is never made of imported rows.
    out = tmp_path / "out"
    out.mkdir()
    written = await _export(client, out, private_files=True)
    assert written["files"] == 0

    assert (await client.delete(f"/api/file-map/maps/{answer['maps'][0]['id']}")).status_code == 204
    assert (await client.get("/api/file-map/search", params={"q": "city"})).json()["hits"] == []


async def test_this_computers_own_name_is_asked_about(client: httpx.AsyncClient) -> None:
    own = _packed({**_HEAD, "pc": settings_file.pc_name()}, _DIR, _file("x.txt"))
    asked = (await _send(client, own)).json()
    assert asked["started"] is False and asked["ask"] == "own_pc"


@pytest.mark.parametrize(
    "bad",
    [
        _file("../outside.txt"),
        _file("/etc/passwd"),
        _file("a\u0007b"),
        {**_file("a"), "open": True},
        {**_file("a"), "modified": "2026-01-02T00:00:00"},  # no time zone
        {**_file("a"), "modified": "9999-12-31T23:59:59+00:00"},  # outside any map
        {"folder": {"name": "x"}},
        [1],
    ],
)
async def test_a_bad_line_refuses_the_whole_map_and_keeps_the_old_one(
    client: httpx.AsyncClient, bad: object
) -> None:
    assert (await _send(client, _packed(_HEAD, _DIR, _file("old.txt")))).json()["started"]
    await _done(client)
    data = _packed(_HEAD, _DIR, _file("new.txt"), bad)
    assert (await _send(client, data, replace="true")).json()["started"]
    answer = await _done(client)
    assert answer["reading"]["state"] == "failed"
    names = (await client.get("/api/file-map/search", params={"q": ".txt"})).json()["hits"]
    assert [hit["name"] for hit in names] == ["old.txt"]


async def test_a_map_that_unpacks_too_large_stops(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_map, "MAX_UNPACKED", 2000)
    data = _packed(_HEAD, _DIR, *[_file(f"f{n}" + "x" * 100) for n in range(200)])
    assert len(data) < 2000  # small packed, large unpacked
    assert (await _send(client, data)).json()["started"]
    answer = await _done(client)
    assert answer["reading"]["state"] == "failed" and "limit" in answer["reading"]["message"]
    assert answer["maps"] == []


async def test_not_a_map_is_refused_at_once(client: httpx.AsyncClient) -> None:
    for data in (
        b"plain text",
        gzip.compress(b"[]\n"),
        _packed({**_HEAD, "solid_engine_map": 9}),
        _packed({**_HEAD, "written": "2026-01-02T00:00:00"}),
        _packed({**_HEAD, "written": "0001-01-01T00:00:00+01:00"}),
    ):
        assert (await _send(client, data)).status_code == 400


async def test_copies_left_by_a_power_cut_are_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_map_import, "COPY_DIR", tmp_path / "reading_maps")
    left = file_map_import._keep_copy(io.BytesIO(b"names"))
    assert left.parent == tmp_path / "reading_maps"
    file_map_import.clear_map_copies()
    assert not left.parent.exists()


async def test_an_answer_that_says_done_holds_the_new_map(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def done_now() -> dict[str, str]:
        """The reading commits its map and reports at the moment the state is asked for."""
        with psycopg.connect(settings.database_url.replace("+asyncpg", "")) as conn:
            conn.execute(
                "insert into file_maps (id, pc, written_at, imported_at, entries) "
                "values (gen_random_uuid(), 'laptop', now(), now(), 2)"
            )
        return {"state": "done", "pc": "laptop", "message": "Read: 2 files."}

    monkeypatch.setattr(file_map_import, "state", done_now)

    answer = (await client.get("/api/file-map/maps")).json()

    assert answer["reading"]["state"] == "done"
    assert [m["entries"] for m in answer["maps"]] == [2]
