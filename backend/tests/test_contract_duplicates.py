"""The Duplicates screen's answers match their response models."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from contract import assert_answer
from sqlalchemy import select, update

from app.api.schemas import (
    TextDiff,
)
from app.config import settings
from app.db.models import Asset, Base, DuplicateGroup, DuplicateMatchType, DuplicateMember
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.modules.duplicates import compare as duplicate_compare
from app.modules.duplicates.routes import (
    DuplicateGroupRead,
    GroupComparison,
    IgnoredGroup,
    ResolvedGroup,
)
from app.modules.system_check import cli_audits
from app.modules.system_check.routes import CliAuditReport, CliTools

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1", reason="needs a disposable PostgreSQL (RUN_DB_TESTS=1)"
)


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    """Fresh schema per test; no AI, so a comparison is the plain one on every computer."""

    async def no_local_ai(model: str) -> bool:
        return False

    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(duplicate_compare, "local_ai_ready", no_local_ai)
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as http:
        yield http
    await engine.dispose()


async def _two_copies(client: httpx.AsyncClient, folder: Path) -> dict:
    """Watch a folder holding the same file twice, and return the group found."""
    for name in ("report.txt", "report (1).txt"):
        (folder / name).write_text("the same words\nin both files\n", encoding="utf-8")
    root = await client.post("/api/roots", json={"name": "copies", "root_path": str(folder)})
    await client.post(f"/api/roots/{root.json()['id']}/reconcile")
    (group,) = (await client.get("/api/duplicates")).json()
    return group


async def test_a_group_its_summaries_and_keeping_one_copy(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group = await _two_copies(client, tmp_path)
    assert_answer(DuplicateGroupRead, group)
    assert group["diff_summary"] is None and group["diff_method"] is None

    first = (await client.post(f"/api/duplicates/{group['id']}/diff")).json()
    assert_answer(GroupComparison, first)
    assert first["method"] == "plain" and "original_method" not in first
    saved = (await client.post(f"/api/duplicates/{group['id']}/diff")).json()
    assert_answer(GroupComparison, saved)
    assert (saved["method"], saved["original_method"]) == ("saved", "plain")

    ids = [m["asset_id"] for m in group["members"]]
    diff = (await client.get(f"/api/assets/diff?left_id={ids[0]}&right_id={ids[1]}")).json()
    assert_answer(TextDiff, diff)

    keep = group["canonical_asset_id"] or ids[0]
    resolved = (
        await client.post(
            f"/api/duplicates/{group['id']}/resolve",
            json={"canonical_asset_id": keep, "shown_asset_ids": ids},
        )
    ).json()
    assert_answer(ResolvedGroup, resolved)
    assert len(resolved["quarantined"]) == 1
    assert (await client.get("/api/duplicates")).json() == []


async def test_an_old_summary_and_ignoring_a_group(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    group = await _two_copies(client, tmp_path)
    async with AsyncSessionLocal() as db:  # as stored before summaries carried their footer
        await db.execute(update(DuplicateGroup).values(diff_summary="Same text."))
        await db.commit()
    (old,) = (await client.get("/api/duplicates")).json()
    assert_answer(DuplicateGroupRead, old)
    assert (old["diff_summary"], old["diff_method"]) == ("Same text.", None)

    ignored = (await client.post(f"/api/duplicates/{group['id']}/ignore")).json()
    assert_answer(IgnoredGroup, ignored)
    assert ignored["status"] == "IGNORED"


async def test_a_group_that_grew_since_it_was_shown_is_not_resolved(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    # A near match: its files differ, so no hash check would stop an unseen one being moved.
    (tmp_path / "draft 3.txt").write_text("the same words\nand one more line\n", encoding="utf-8")
    group = await _two_copies(client, tmp_path)
    shown = [m["asset_id"] for m in group["members"]]
    async with AsyncSessionLocal() as db:  # a third file joins after the screen loaded
        await db.execute(update(DuplicateGroup).values(match_type=DuplicateMatchType.NEAR_TEXT))
        third = await db.scalar(select(Asset).where(Asset.filename == "draft 3.txt"))
        db.add(
            DuplicateMember(group_id=uuid.UUID(group["id"]), asset_id=third.id, canonical_score=1.0)
        )
        await db.commit()

    body = {"canonical_asset_id": shown[0], "shown_asset_ids": shown}
    refused = await client.post(f"/api/duplicates/{group['id']}/resolve", json=body)
    assert refused.status_code == 409
    assert "Another copy joined this group" in refused.json()["detail"]
    assert len(list(tmp_path.glob("*.txt"))) == 3  # nothing was moved

    body["shown_asset_ids"] = [*shown, str(third.id)]
    resolved = await client.post(f"/api/duplicates/{group['id']}/resolve", json=body)
    assert resolved.status_code == 200
    assert len(resolved.json()["quarantined"]) == 2
    assert len(list(tmp_path.glob("*.txt"))) == 1


async def test_the_extra_audit_answers(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> dict:
        response = await client.post("/api/audits/cli/run", json={"mode": "broken_files"})
        answer = response.json()
        assert_answer(CliAuditReport, answer)
        return answer

    monkeypatch.setattr(cli_audits.shutil, "which", lambda name: None)
    assert_answer(CliTools, (await client.get("/api/audits/cli/status")).json())
    assert (await run())["status"] == "unavailable"

    monkeypatch.setattr(cli_audits.shutil, "which", lambda name: name)
    assert (await run())["status"] == "skipped"  # no watched folder yet

    await client.post("/api/roots", json={"name": "media", "root_path": str(tmp_path)})
    findings = [{"path": "broken.mp4", "size": 1, "error_string": "cut short"}]

    def found(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        Path(cmd[-1]).write_text(json.dumps(findings), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(cli_audits.subprocess, "run", found)
    answer = await run()
    assert (answer["status"], answer["count"]) == ("ok", 1) and "reason" not in answer

    def failed(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, "", "it stopped")

    monkeypatch.setattr(cli_audits.subprocess, "run", failed)
    assert (await run())["reason"] == "it stopped"
