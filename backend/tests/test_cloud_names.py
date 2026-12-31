"""Names of private projects and categories are not part of any cloud request.

These tests need a disposable database, like test_approval_truth.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from read_state import READ_CLEAN
from sqlalchemy import select, update
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.config import settings
from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    Category,
    LinkTargetType,
    Project,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.modules.sorting import nodes, workflow
from app.modules.sorting.classification import candidates_fingerprint
from app.modules.timeline import timeline
from app.services import cloud_door, llm_clients, privacy
from app.services.privacy import GateAnswer, private_targets

PUBLIC = "Garden shed"
HIDDEN = "Zanzibar"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Both providers look set up; returns the whole text of every request that reached them."""
    requests: list[str] = []
    answer = json.dumps({"target_type": "NONE", "confidence": 0.1})

    class Claude:
        def __init__(self, **_: Any) -> None:
            self.messages = SimpleNamespace(create=self.create)

        async def create(self, **kwargs: Any) -> Any:
            requests.append("claude " + json.dumps(kwargs, default=str))
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text=answer)],
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            )

    class OpenAI:
        def __init__(self, **_: Any) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        async def create(self, **kwargs: Any) -> Any:
            requests.append("deepseek " + json.dumps(kwargs, default=str))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=answer))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "deepseek_api_key", "test-key")
    monkeypatch.setattr(cloud_door, "AsyncAnthropic", Claude)
    monkeypatch.setattr(cloud_door, "AsyncOpenAI", OpenAI)
    return requests


def _candidate(name: str, *, private: bool = False) -> dict[str, Any]:
    return {
        "target_type": "PROJECT",
        "target_id": str(uuid.uuid4()),
        "name": name,
        **({"private": True} if private else {}),
    }


@pytest.mark.usefixtures("free_to_spend")
@pytest.mark.parametrize(
    "send", [llm_clients.classify_with_deepseek, llm_clients.review_with_claude]
)
async def test_a_private_candidate_is_dropped_even_if_the_caller_forgets(
    sent: list[str], send: Any
) -> None:
    hidden = _candidate(HIDDEN, private=True)
    extra = {}
    if send is llm_clients.review_with_claude:
        extra["prior_result"] = {"target_id": hidden["target_id"], "summary": f"about {HIDDEN}"}

    await send(
        filename="a.txt",
        full_path="/x/a.txt",
        preview="words",
        candidates=[_candidate(PUBLIC), hidden],
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
        **extra,
    )
    await send(
        filename="a.txt",
        full_path="/x/a.txt",
        preview="words",
        candidates=[hidden],
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
    )

    assert len(sent) == 1  # with only private ones there is nothing to ask
    assert PUBLIC in sent[0] and HIDDEN not in sent[0]


def test_a_name_turning_private_makes_another_cached_question() -> None:
    open_one = _candidate(PUBLIC)

    assert candidates_fingerprint([open_one]) != candidates_fingerprint(
        [{**open_one, "private": True}]
    )


async def _file(db: Any, root: WatchedRoot, name: str, text: str = "words") -> Asset:
    asset = Asset(
        root_id=root.id,
        full_path=f"{root.root_path}/{name}",
        filename=name,
        ext=".txt",
        status=AssetStatus.INDEXED,  # a file not read yet is never sent
        extracted_text_preview=text,
        **READ_CLEAN,  # these rows have no real file to read
    )
    db.add(asset)
    await db.flush()
    return asset


async def _workspace() -> dict[str, Any]:
    """One project or category for each reason a name is private, and one of each that is not."""
    async with AsyncSessionLocal() as db:
        open_root = WatchedRoot(name="o", root_path="/open", local_only=False)
        closed_root = WatchedRoot(name="c", root_path="/closed", local_only=True)
        sensitive = Category(name="Secret things", is_sensitive=True)
        public_category = Category(name="Recipes")
        db.add_all([open_root, closed_root, sensitive, public_category])
        await db.flush()
        child = Category(name="Under secret", parent_id=sensitive.id)
        worded = Category(name="Old passport copies")
        db.add_all([child, worded])

        names = {
            "public": {},
            "from_private_folder": {},
            "private_file": {},
            "private_category_file": {},
            "words": {"keywords": ["bank statement"]},
            "folder": {"canonical_folder": "/closed/work"},
        }
        projects = {
            key: Project(name=f"{key} {PUBLIC if key == 'public' else HIDDEN}", slug=key, **extra)
            for key, extra in names.items()
        }
        db.add_all(projects.values())
        await db.flush()

        files = {
            "public": await _file(db, open_root, "plan.txt"),
            "from_private_folder": await _file(db, closed_root, "plan.txt"),
            "private_file": await _file(db, open_root, "cv.txt", "my passport number"),
            "private_category_file": await _file(db, open_root, "notes.txt"),
        }
        for key, asset in files.items():
            db.add(
                AssetLink(
                    asset_id=asset.id,
                    target_type=LinkTargetType.PROJECT,
                    target_id=projects[key].id,
                )
            )
        db.add(
            AssetLink(
                asset_id=files["private_category_file"].id,
                target_type=LinkTargetType.CATEGORY,
                target_id=child.id,
            )
        )
        loose = await _file(db, open_root, "new.txt", "planks and paint")
        await db.commit()
        return {
            "projects": {key: p.id for key, p in projects.items()},
            "categories": {
                "public": public_category.id,
                "sensitive": sensitive.id,
                "child": child.id,
                "worded": worded.id,
            },
            "asset": loose.id,
        }


async def test_which_names_stay_here() -> None:
    made = await _workspace()

    async with AsyncSessionLocal() as db:
        private = await private_targets(db)

    projects, categories = made["projects"], made["categories"]
    assert private == {i for key, i in projects.items() if key != "public"} | {
        i for key, i in categories.items() if key != "public"
    }


async def test_a_sort_sends_only_the_public_names(sent: list[str]) -> None:
    made = await _workspace()

    await workflow.run_file_workflow(str(made["asset"]))

    assert {r.split()[0] for r in sent} == {"claude"}
    assert PUBLIC in sent[0] and "Recipes" in sent[0]
    assert not any(w in sent[0] for w in (HIDDEN, "Secret things", "Under secret", "passport"))


async def test_the_digest_recap_does_not_name_a_private_project(sent: list[str]) -> None:
    await _workspace()

    async with AsyncSessionLocal() as db:
        digest = await timeline.generate_weekly_digest(db, use_ai_summary=True)

    assert len(sent) == 1 and PUBLIC in sent[0] and HIDDEN not in sent[0]
    assert "a private project" in sent[0]
    assert HIDDEN in digest["markdown"]  # on the screen the names stay


async def test_a_second_look_reads_no_file_again_unless_it_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = await _workspace()
    read: list[str] = []
    real = privacy.detect_sensitivity

    def counting(full_path: str, *args: Any) -> bool:
        read.append(full_path)
        return real(full_path, *args)

    monkeypatch.setattr(privacy, "detect_sensitivity", counting)
    public = made["projects"]["public"]
    async with AsyncSessionLocal() as db:
        first = await private_targets(db)
        assert read and public not in first
        read.clear()
        assert await private_targets(db) == first and read == []

    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.full_path == "/open/plan.txt"))
        asset.extracted_text_preview = "the IBAN is on page two"
        await db.commit()
        third = await private_targets(db)

    assert read == ["/open/plan.txt"] and public in third


@pytest.mark.parametrize("reason", ["private folder", "no cloud key"])
async def test_with_no_cloud_step_possible_nothing_is_worked_out_or_named(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    made = await _workspace()
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    if reason == "no cloud key":
        monkeypatch.setattr(settings, "anthropic_api_key", None)
    else:
        async with AsyncSessionLocal() as db:
            await db.execute(update(WatchedRoot).values(local_only=True))
            await db.commit()

    async def not_wanted(db: Any) -> set[uuid.UUID]:
        raise AssertionError("worked out though no cloud model could be asked")

    monkeypatch.setattr(nodes, "private_targets", not_wanted)
    state = await nodes.load_context_node({"asset_id": str(made["asset"])})

    assert state["candidates"] and all(c["private"] for c in state["candidates"])
