# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""Earlier readable copies of a sealed file are removed from the backup only when asked."""

from __future__ import annotations

import os
import shutil
import stat
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from contract import assert_answer
from sqlalchemy import select
from test_contract_quarantine import _watched, client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.api import routes_sealed_backups as routes
from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_vault import VaultItem
from app.db.session import AsyncSessionLocal
from app.modules.backups import runner
from app.modules.backups.mark import MARK_FILE
from app.modules.vault.personal_vault import vault_session

PASSPHRASE = "a test passphrase"
SECRET = "passport number 123"


@pytest.fixture(autouse=True)
def locked() -> Iterator[None]:
    vault_session.lock()
    yield
    vault_session.lock()


@dataclass
class Sealed:
    folder: Path
    place: Path
    own: Path
    copy: Path  # the backup of the watched folder
    old: Path  # the readable copy at the old path
    earlier: Path  # an earlier version with other content
    aside: Path  # the readable copy in the set-aside folder
    item: str


def _put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


async def _where(folder: Path) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        folders = await runner.collect_backup_folders(db)
    return next(f for f in folders if Path(f["path"]) == folder)


async def _sealed_and_backed_up(client: httpx.AsyncClient, tmp_path: Path) -> Sealed:
    folder, place = tmp_path / "watched", tmp_path / "place"
    folder.mkdir()
    place.mkdir()
    ids = await _watched(client, folder, "passport.txt")
    (folder / "passport.txt").write_text(SECRET)
    async with AsyncSessionLocal() as db:
        (await db.get(Asset, uuid.UUID(ids["passport.txt"]))).status = AssetStatus.INBOX
        await db.commit()
    chosen = await client.patch("/api/backup/target", json={"path": str(place)})
    assert chosen.status_code == 200, chosen.text
    async with AsyncSessionLocal() as db:
        own = Path(runner.own_target(str(place), await runner.get_install(db)))
    entry = await _where(folder)
    copy = own / entry["section"] / entry["slug"]
    old = _put(copy / "passport.txt", SECRET)  # as a backup before the seal left it
    earlier = _put(
        own / "earlier" / "2026-01-01_000000" / entry["section"] / entry["slug"] / "passport.txt",
        "an older passport number",
    )
    await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})
    answer = await client.post(
        "/api/vault/seal",
        json={"asset_id": ids["passport.txt"], "passphrase_again": PASSPHRASE},
    )
    assert answer.status_code == 200, answer.text
    sealed = answer.json()
    original = Path(sealed["quarantined_original_path"])
    aside = copy / original.relative_to(folder)
    _put(aside, SECRET)  # as a backup of an earlier version of the app left it
    vault = Path(sealed["vault_path"])
    (copy / vault.parent.name).mkdir(parents=True, exist_ok=True)
    shutil.copy2(vault, copy / vault.relative_to(folder))
    return Sealed(folder, place, own, copy, old, earlier, aside, sealed["vault_item_id"])


async def _list(client: httpx.AsyncClient) -> dict[str, Any]:
    answer = await client.get("/api/vault/backup-copies")
    assert answer.status_code == 200, answer.text
    assert_answer(routes.BackupCopies, answer.json())
    return answer.json()


async def _remove(client: httpx.AsyncClient, copies: list[dict[str, Any]], item: str) -> Any:
    chosen = [{"vault_item_id": item, "at": c["at"], "sha256": c["sha256"]} for c in copies]
    return await client.post("/api/vault/backup-copies/remove", json={"copies": chosen})


def _readable(place: Path) -> list[str]:
    return sorted(
        p.relative_to(place).as_posix()
        for p in place.rglob("*")
        if p.is_file() and b"passport number" in p.read_bytes()
    )


async def test_the_copies_are_listed_and_removed_after_a_yes(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    s.old.chmod(stat.S_IREAD)
    listed = await _list(client)
    assert listed["problem"] is None
    (file,) = listed["files"]
    assert file["filename"] == "passport.txt"
    kinds = {c["kind"]: c for c in file["copies"]}
    assert set(kinds) == {"old_place", "set_aside", "earlier"}
    assert not kinds["earlier"]["same_content"] and kinds["old_place"]["same_content"]
    assert len(_readable(s.place)) == 3  # listing deletes nothing

    ticked = [c for c in file["copies"] if c["same_content"]]
    answer = await _remove(client, ticked, s.item)

    assert answer.status_code == 200, answer.text
    assert_answer(routes.RemovedCopies, answer.json())
    assert (answer.json()["removed"], answer.json()["kept"]) == (2, [])
    assert not s.old.exists() and not s.aside.exists()
    assert s.earlier.exists()  # not chosen
    assert list(s.copy.rglob("*.sldvlt"))
    async with AsyncSessionLocal() as db:
        actions = await db.scalars(
            select(AuditLog.action_type).where(AuditLog.action_type.like("SEALED_BACKUP%"))
        )
        assert sorted(actions) == sorted([routes.REMOVE_STARTED, routes.REMOVED] * 2)
    assert [c["kind"] for c in (await _list(client))["files"][0]["copies"]] == ["earlier"]


@pytest.mark.parametrize(
    "spoil",
    ["sealed_copy_missing_in_backup", "sealed_copy_changed_here", "no_mark", "other_passphrase"],
)
async def test_nothing_is_removed_unless_the_sealed_copy_is_safe(
    client: httpx.AsyncClient, tmp_path: Path, spoil: str
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    copies = (await _list(client))["files"][0]["copies"]
    if spoil == "sealed_copy_missing_in_backup":
        next(s.copy.rglob("*.sldvlt")).unlink()
    elif spoil == "sealed_copy_changed_here":
        next(s.folder.rglob("*.sldvlt")).write_bytes(b"broken")
    elif spoil == "no_mark":
        (s.place / MARK_FILE).unlink()
    else:
        vault_session.lock()
        await client.post("/api/vault/unlock", json={"passphrase": "some other phrase"})
    before = _readable(s.place)

    answer = await _remove(client, copies, s.item)

    assert answer.status_code == 200, answer.text
    assert answer.json()["removed"] == 0 and answer.json()["kept"]
    assert _readable(s.place) == before


async def test_a_file_there_again_keeps_the_copy_at_its_place(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    copies = (await _list(client))["files"][0]["copies"]
    (s.folder / "passport.txt").write_text("new work")
    # The next backup set the sealed content aside and copied the new work.
    stamp = s.earlier.parents[2]  # earlier/<run time>/<section>/<folder>/<file>
    same = stamp.with_name("2026-02-01_000000") / s.earlier.relative_to(stamp)
    _put(same, SECRET)

    listed = await _list(client)

    kinds = sorted((c["kind"], c["same_content"]) for c in listed["files"][0]["copies"])
    assert kinds == [("earlier", True), ("set_aside", True)]
    assert "a file is at its old place again" in listed["left_out"][0]
    answer = await _remove(client, copies, s.item)
    assert answer.json()["removed"] == 1 and answer.json()["kept"]
    assert s.old.exists() and s.earlier.exists() and same.exists() and not s.aside.exists()
    assert answer.json()["removed"] == 1


async def test_what_is_not_looked_for_is_said(client: httpx.AsyncClient, tmp_path: Path) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    async with AsyncSessionLocal() as db:
        (await db.scalars(select(WatchedRoot))).one().processing_level = "skip"
        await db.commit()

    listed = await _list(client)

    assert listed["files"] == []
    assert "not backed up now" in listed["left_out"][0]
    assert s.old.exists()


async def test_other_content_and_other_names_are_not_offered(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    s.old.write_text("new work saved under the old name")
    twin = _put(s.copy / "a copy.txt", SECRET)

    listed = (await _list(client))["files"][0]["copies"]

    assert sorted(c["kind"] for c in listed) == ["earlier", "set_aside"]
    stolen = [{"at": twin.relative_to(s.own).as_posix(), "sha256": listed[0]["sha256"]}]
    answer = await _remove(client, stolen, s.item)
    assert answer.json()["removed"] == 0
    assert twin.exists() and s.old.exists()


@pytest.mark.skipif(os.name == "nt", reason="making a link needs a right on Windows")
async def test_a_link_out_of_the_place_is_left_alone(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    outside = _put(tmp_path / "elsewhere" / "passport.txt", SECRET)
    s.old.unlink()
    s.old.symlink_to(outside)

    listed = (await _list(client))["files"][0]["copies"]

    assert "old_place" not in [c["kind"] for c in listed]


async def test_nothing_while_a_backup_runs_or_the_vault_is_locked(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    copies = (await _list(client))["files"][0]["copies"]
    async with runner.backup_run_slot():
        busy = await _remove(client, copies, s.item)
    assert busy.status_code == 409 and len(_readable(s.place)) == 3
    vault_session.lock()
    assert (await client.get("/api/vault/backup-copies")).status_code == 409
    assert (await _remove(client, copies, s.item)).status_code == 409


async def test_a_delete_that_fails_is_not_recorded_as_done(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await _sealed_and_backed_up(client, tmp_path)
    copies = (await _list(client))["files"][0]["copies"]

    def held(*_: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(routes.sealed_copies, "remove", held)
    answer = await _remove(client, copies, s.item)

    assert answer.json()["removed"] == 0 and answer.json()["kept"]
    async with AsyncSessionLocal() as db:
        actions = await db.scalars(select(AuditLog.action_type))
        assert routes.REMOVED not in actions.all()
        assert await db.scalar(select(WatchedRoot.id).limit(1))
        assert await db.scalar(select(VaultItem.id).limit(1))
