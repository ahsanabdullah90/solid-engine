# ruff: noqa: F811  (the test takes the imported "client" fixture by name)
"""A project's templates reach the owner as a proposal, and nothing is renamed before the yes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models
from app.db.session import AsyncSessionLocal, engine
from app.modules.sorting.nodes import apply_or_propose_node
from app.services.approvals import carry_out_decision
from app.services.executor import SafeExecutor

# The "client" fixture makes the tables.
pytestmark = [needs_database, pytest.mark.usefixtures("client")]
CHANGED = datetime(2025, 7, 14, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


async def _add(
    root_path: Path,
    file: Path,
    *,
    home: Path | None,
    folder_template: str | None = None,
    name_template: str | None = None,
    private: bool = False,
    text: str = "Invoice date: 5 March 2026",
) -> tuple[models.Asset, models.Project]:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    mark = uuid.uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        root = models.WatchedRoot(name=mark, root_path=str(root_path), local_only=private)
        project = models.Project(
            name=f"Site {mark}",
            slug=f"site-{mark}",
            canonical_folder=str(home) if home else None,
            folder_template=folder_template,
            name_template=name_template,
        )
        db.add_all([root, project])
        await db.flush()
        asset = models.Asset(
            root_id=root.id,
            full_path=str(file),
            filename=file.name,
            ext=file.suffix,
            size_bytes=file.stat().st_size,
            extracted_text_preview=file.read_text(encoding="utf-8"),
            file_modified_at=CHANGED,
        )
        db.add(asset)
        await db.commit()
    return asset, project


def _state(
    asset: models.Asset,
    project: models.Project,
    *,
    method: str = "local_ai",
    source: str = "DEEPSEEK",
    folder: str | None = None,
) -> dict[str, Any]:
    return {
        "asset_id": str(asset.id),
        "filename": asset.filename,
        "thread_id": f"naming-{uuid.uuid4().hex}",
        "classification": {
            "target_type": "PROJECT",
            "target_id": str(project.id),
            "confidence": 0.99,
            "suggested_move_folder": folder,
            "rationale": "Looks like this project.",
        },
        "classification_source": source,
        "sort_method": method,
    }


async def _propose(
    asset: models.Asset,
    project: models.Project,
    *,
    method: str = "local_ai",
    source: str = "DEEPSEEK",
    folder: str | None = None,
) -> models.ActionProposal:
    await apply_or_propose_node(_state(asset, project, method=method, source=source, folder=folder))
    async with AsyncSessionLocal() as db:
        return (
            await db.scalars(
                select(models.ActionProposal).where(models.ActionProposal.asset_id == asset.id)
            )
        ).one()


async def test_a_project_folder_and_name_are_only_proposed(tmp_path: Path) -> None:
    file = tmp_path / "in" / "scan.txt"
    asset, project = await _add(
        tmp_path,
        file,
        home=tmp_path / "site",
        folder_template="{year}/{type}",
        name_template="{date} {type} {name}",
    )

    proposal = await _propose(asset, project)

    wanted = tmp_path / "site" / "2026" / "Invoice" / "2026-03-05 Invoice scan.txt"
    assert proposal.action_type == models.ProposalActionType.MOVE
    assert proposal.payload["destination_path"] == str(wanted)
    assert "The date is from the document." in proposal.reason
    assert file.exists() and not (tmp_path / "site").exists()

    result = await carry_out_decision(str(proposal.id), {"approved": True})

    assert result["final_status"] == "EXECUTED"
    assert wanted.exists() and not file.exists()


async def test_without_a_project_folder_the_name_changes_in_place(tmp_path: Path) -> None:
    file = tmp_path / "in" / "scan.txt"
    asset, project = await _add(
        tmp_path, file, home=None, folder_template="{year}", name_template="{date} {name}"
    )

    proposal = await _propose(asset, project)

    assert proposal.payload["destination_path"] == str(file.parent / "2026-03-05 scan.txt")


async def test_a_taken_name_gets_the_next_free_one(tmp_path: Path) -> None:
    file = tmp_path / "scan.txt"
    asset, project = await _add(tmp_path, file, home=None, name_template="{type}")
    (tmp_path / "Invoice.txt").write_text("another", encoding="utf-8")

    proposal = await _propose(asset, project)

    assert proposal.payload["destination_path"] == str(tmp_path / "Invoice_1.txt")


async def test_a_file_already_where_the_template_puts_it_is_only_linked(tmp_path: Path) -> None:
    file = tmp_path / "site" / "2026" / "2026-03-05 scan.txt"
    asset, project = await _add(
        tmp_path,
        file,
        home=tmp_path / "site",
        folder_template="{year}",
        name_template="{date} {name}",
    )

    proposal = await _propose(asset, project)

    assert proposal.action_type == models.ProposalActionType.LINK
    assert "destination_path" not in proposal.payload


async def test_a_rules_own_folder_wins_and_still_waits(tmp_path: Path) -> None:
    file = tmp_path / "scan.txt"
    asset, project = await _add(
        tmp_path,
        file,
        home=tmp_path / "site",
        folder_template="{year}",
        name_template="{date} {name}",
    )

    proposal = await _propose(
        asset, project, method="rule", source="RULE", folder=str(tmp_path / "bills")
    )

    assert proposal.payload["destination_path"] == str(tmp_path / "bills" / "2026-03-05 scan.txt")
    assert file.exists()


async def test_saving_templates_moves_nothing(client: httpx.AsyncClient) -> None:
    mark = uuid.uuid4().hex[:8]
    made = await client.post(
        "/api/projects", json={"name": f"N {mark}", "name_template": "{date} {name}"}
    )
    assert made.status_code == 201, made.text
    assert made.json()["name_template"] == "{date} {name}"

    changed = await client.put(
        f"/api/projects/{made.json()['id']}/naming",
        json={"folder_template": " {year} ", "name_template": ""},
    )

    assert changed.status_code == 200, changed.text
    assert changed.json()["folder_template"] == "{year}"
    assert changed.json()["name_template"] is None


@pytest.mark.parametrize(
    "templates", [{"folder_template": "../out"}, {"name_template": "a/{name}"}]
)
async def test_a_template_that_leads_outside_is_refused(
    client: httpx.AsyncClient, templates: dict[str, str]
) -> None:
    made = await client.post("/api/projects", json={"name": uuid.uuid4().hex, **templates})

    assert made.status_code == 422, made.text
    assert isinstance(made.json()["detail"], str)  # a sentence the screen shows as it is

    example = await client.post("/api/projects/naming-example", json=templates)

    assert example.status_code == 422, example.text
    assert example.json()["detail"] == made.json()["detail"]


@pytest.mark.parametrize("home_is_private", [False, True])
async def test_a_file_does_not_leave_a_private_folder(
    tmp_path: Path, home_is_private: bool
) -> None:
    file = tmp_path / "private" / "scan.txt"
    home = tmp_path / "site"
    home.mkdir()
    asset, project = await _add(
        file.parent, file, home=home, name_template="{date} {name}", private=True
    )
    async with AsyncSessionLocal() as db:
        db.add(
            models.WatchedRoot(
                name=uuid.uuid4().hex[:8], root_path=str(home), local_only=home_is_private
            )
        )
        await db.commit()

    proposal = await _propose(asset, project)

    folder = home if home_is_private else file.parent
    assert proposal.payload["destination_path"] == str(folder / "2026-03-05 scan.txt")
    assert ("not private" in proposal.reason) is not home_is_private


async def test_a_file_in_the_project_keeps_its_place_when_the_date_is_the_files(
    tmp_path: Path,
) -> None:
    file = tmp_path / "site" / "2024" / "scan.txt"
    asset, project = await _add(
        tmp_path,
        file,
        home=tmp_path / "site",
        folder_template="{year}",
        name_template="{date} {name}",
        text="no date here",
    )

    proposal = await _propose(asset, project)

    assert proposal.payload["destination_path"] == str(file.parent / "2025-07-14 scan.txt")


async def test_the_example_comes_from_the_same_function(client: httpx.AsyncClient) -> None:
    answer = await client.post(
        "/api/projects/naming-example",
        json={
            "project_name": "House",
            "folder_template": "{year}/{type}",
            "name_template": "{date} {project}",
        },
    )

    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "before": "scan.pdf",
        "folder": "2026/Invoice",
        "filename": "2026-03-05 House.pdf",
        "keeps_old_name": False,
    }


@pytest.mark.parametrize("home_name", [None, "site"])
async def test_a_move_or_rename_taken_back_is_not_offered_again(
    tmp_path: Path, home_name: str | None
) -> None:
    file = tmp_path / "in" / "scan.txt"
    home = tmp_path / home_name if home_name else None
    asset, project = await _add(tmp_path, file, home=home, name_template="{date} {name}")
    proposal = await _propose(asset, project)
    await carry_out_decision(str(proposal.id), {"approved": True})
    async with AsyncSessionLocal() as db:
        entry = (
            await db.scalars(
                select(models.AuditLog).where(models.AuditLog.proposal_id == proposal.id)
            )
        ).one()
        await SafeExecutor.rollback_audit_log(db, entry.id)
        asset = await db.get(models.Asset, asset.id)
        assert asset.full_path == str(file)

    await apply_or_propose_node(_state(asset, project))

    async with AsyncSessionLocal() as db:
        again = (
            await db.scalars(
                select(models.ActionProposal).where(
                    models.ActionProposal.asset_id == asset.id,
                    models.ActionProposal.status == models.ProposalStatus.PROPOSED,
                )
            )
        ).one()
    assert again.action_type == models.ProposalActionType.LINK
