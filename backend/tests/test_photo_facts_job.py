"""Photos read by an earlier version get their note later, without anything else changing."""

from __future__ import annotations

from pathlib import Path

from PIL import Image
from sqlalchemy import select
from test_module_catch_up import _database as _database
from test_rename_recovery import pytestmark as pytestmark

from app.db.models import Asset, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.workers import arq_worker


async def test_old_photos_are_looked_at_once(_database: None, tmp_path: Path) -> None:
    exif = Image.Exif()
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (31.0, 30.0, 0.0), "E", (74.0, 15.0, 0.0)
    Image.new("RGB", (20, 20)).save(tmp_path / "there.JPG", exif=exif)
    Image.new("RGB", (20, 20)).save(tmp_path / "plain.png")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(tmp_path), local_only=False)
        db.add(root)
        await db.flush()
        for name in ("there.JPG", "plain.png", "gone.jpg"):
            path = tmp_path / name
            db.add(
                Asset(
                    root_id=root.id,
                    full_path=str(path),
                    filename=name,
                    ext=path.suffix,
                    size_bytes=10,
                    status=AssetStatus.INDEXED,
                )
            )
        await db.commit()
        before = dict((await db.execute(select(Asset.filename, Asset.updated_at))).all())

    assert (await arq_worker.fill_photo_facts_job({}))["noted"] == 2
    assert (await arq_worker.fill_photo_facts_job({}))["noted"] == 0

    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(Asset.filename, Asset.photo_facts, Asset.updated_at))).all()
    assert {name: facts for name, facts, _ in rows} == {
        "there.JPG": {"place": [31.5, 74.25]},
        "plain.png": {},
        "gone.jpg": None,
    }
    assert {name: changed for name, _, changed in rows} == before
