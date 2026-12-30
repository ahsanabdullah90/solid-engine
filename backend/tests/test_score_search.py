"""The search score script, and today's score on the made-up question set."""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anthropic
import openai
import pytest
from search_set.files import FILES, FILLERS
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetStatus, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services.extractors import chunk_plain_text
from app.workers.arq_worker import store_text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import score_search

QUESTIONS = Path(__file__).parent / "search_set" / "questions.json"

# Today's score on the made-up set. A better search raises these numbers; a change that lowers
# them fails the checks.
RECORDED_HITS = 20  # of 20
RECORDED_RANK_SCORE = 0.95

_DB_NAME = make_url(settings.database_url).database or ""
_NEEDS_DB = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)
_MARK = "Zebrafish 42"  # stands for private words


@pytest.fixture
def cloud_allowed_again(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """block_cloud() changes this process: put the clients, keys and variables back afterwards."""
    for module, names in ((anthropic, "Anthropic AsyncAnthropic"), (openai, "OpenAI AsyncOpenAI")):
        for name in names.split():
            client = getattr(module, name)
            monkeypatch.setattr(client, "__init__", client.__init__)
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-test-anthropic")
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test-deepseek")
    for name in score_search.CLOUD_KEY_VARIABLES:
        monkeypatch.setenv(name, "sk-test")
    return monkeypatch


def _questions(tmp_path: Path, entries: object) -> Path:
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8-sig")
    return path


async def test_score_is_counted_from_the_positions() -> None:
    ranks = {"first": 1, "fourth": 4, "sixth": 6, "gone": 0, "untracked": 0}

    async def search(text: str) -> list[str]:
        found = [f"/docs/other {n}.txt" for n in range(1, 10)]
        if place := ranks[text]:
            found.insert(place - 1, f"C:\\Docs\\{text}.TXT")
        return found

    questions = [score_search.Question(text, (f"docs/{text}.txt",)) for text in ranks]
    questions.append(score_search.Question("no answer", ()))
    indexed = [f"/docs/{text}.txt" for text in ranks if text != "untracked"]

    result = await score_search.score(questions, search, indexed)

    assert (result.total, result.answerable, result.hits) == (6, 5, 2)
    assert result.missed == [3, 4, 5]
    assert result.not_indexed == [5]
    assert result.mean_reciprocal_rank == pytest.approx((1 + 1 / 4 + 1 / 6) / 5)
    assert result.mean_position == pytest.approx((1 + 4 + 6) / 3)


def test_a_name_matches_the_whole_name_only() -> None:
    assert score_search.is_file("/a/b/Policy.pdf", "policy.pdf")
    assert score_search.is_file("C:\\a\\Car\\policy.pdf", "car/policy.pdf")
    assert not score_search.is_file("/a/b/old policy.pdf", "policy.pdf")


async def test_report_says_no_words_unless_asked() -> None:
    async def search(text: str) -> list[str]:
        return [f"/private/{_MARK}-found.txt"]

    questions = [score_search.Question(f"{_MARK}?", (f"{_MARK}.pdf",))]
    result = await score_search.score(questions, search, [])

    quiet = score_search.report(result, questions, show_text=False)
    loud = score_search.report(result, questions, show_text=True)

    assert _MARK not in quiet
    assert "Missed (question numbers): 1" in quiet
    assert f"1. {_MARK}?" in loud
    assert f"found: /private/{_MARK}-found.txt" in loud


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("When does the car insurance end?", "words only"),
        ("", "words only"),
        ("Café crème and Straße", "words only"),
        ("Où est mon passeport?", "words only"),
        ("naïve façade", "words only"),
        ("C++ and €", "words only"),
        ("What is the total for 3 invoices?", "with a number"),
        ("What is 3rd?", "with a number"),
        ("الرقم ٣", "with a number"),
        ("कुल ५", "with a number"),
        ("合計 \uff15", "with a number"),
        ("Πόσο κοστίζει;", "not in Latin letters"),
        ("Сколько стоит?", "not in Latin letters"),
        ("价格是多少", "not in Latin letters"),
        ("كم السعر؟", "not in Latin letters"),
        ("Сколько стоит 3?", "with a number"),
    ],
)
def test_kind_of_a_question(text: str, kind: str) -> None:
    assert score_search.kind_of(text) == kind


async def test_report_counts_hits_by_kind_in_order() -> None:
    questions = [
        score_search.Question("words one", ("one.pdf",)),
        score_search.Question("words two", ("two.pdf",)),
        score_search.Question("words three", ("three.pdf",)),
        score_search.Question("number 1", ("four.pdf",)),
        score_search.Question("number 2", ("five.pdf",)),
        score_search.Question("greek Πόσο", ("six.pdf",)),
        score_search.Question("greek Λάθος", ("seven.pdf",)),
        score_search.Question("no right file", ()),
    ]
    results = {
        "words one": ["/docs/one.pdf"],
        "words two": ["/docs/x.pdf", "/docs/two.pdf"],
        "words three": ["/docs/x.pdf"],
        "number 1": ["/docs/x.pdf", "/docs/x.pdf", "/docs/x.pdf", "/docs/four.pdf"],
        "number 2": ["/docs/x.pdf"],
        "greek Πόσο": ["/docs/six.pdf"],
        "greek Λάθος": ["/docs/x.pdf"],
    }

    async def search(text: str) -> list[str]:
        return results[text]

    result = await score_search.score(questions, search, [])
    text = score_search.report(result, questions, show_text=False)

    assert (
        "Right file in the top 5: 4 of 7 (57.1%)\n"
        "By kind: words only 2 of 3, with a number 1 of 2, not in Latin letters 1 of 2\n"
    ) in text


async def test_report_leaves_out_a_kind_with_no_right_file() -> None:
    questions = [
        score_search.Question("words one", ("words one.pdf",)),
        score_search.Question("number 1", ("number 1.pdf",)),
        score_search.Question("greek Πόσο", ()),
    ]

    async def search(text: str) -> list[str]:
        return [f"/docs/{text}.pdf"]

    result = await score_search.score(questions, search, [])
    text = score_search.report(result, questions, show_text=False)

    assert "By kind: words only 1 of 1, with a number 1 of 1\n" in text
    assert "not in Latin letters" not in text


async def test_report_has_no_kind_line_without_a_right_file() -> None:
    questions = [score_search.Question("no right file", ())]

    async def search(text: str) -> list[str]:
        return []

    result = await score_search.score(questions, search, [])
    text = score_search.report(result, questions, show_text=False)

    assert "By kind:" not in text


@pytest.mark.parametrize(
    "content",
    [
        f'[{{"question": "{_MARK}", "files": ["a"]}},]',  # not JSON
        f'{{"question": "{_MARK}"}}',
        f'[{{"question": "{_MARK}", "files": "{_MARK}.pdf"}}]',
        f'[{{"files": ["{_MARK}.pdf"]}}]',
    ],
)
def test_a_bad_question_file_is_refused_without_quoting_it(tmp_path: Path, content: str) -> None:
    path = tmp_path / "questions.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(score_search.Refused) as refused:
        score_search.load_questions(path)

    assert _MARK not in str(refused.value)


def test_no_cloud_client_can_be_made(cloud_allowed_again: pytest.MonkeyPatch) -> None:
    score_search.block_cloud()
    score_search.require_no_cloud()

    assert settings.anthropic_api_key is None
    assert settings.deepseek_api_key is None
    assert not any(name in os.environ for name in score_search.CLOUD_KEY_VARIABLES)
    for client in (
        anthropic.Anthropic,
        anthropic.AsyncAnthropic,
        openai.OpenAI,
        openai.AsyncOpenAI,
    ):
        with pytest.raises(score_search.Refused):
            client(api_key="x")


@pytest.mark.parametrize("left_open", ["key", "client", "database"])
def test_refuses_to_run_when_something_could_leave(
    cloud_allowed_again: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    left_open: str,
) -> None:
    patch = cloud_allowed_again
    if left_open == "key":  # the clients are blocked, so only the key check can refuse
        score_search.block_cloud()
        patch.setattr(settings, "anthropic_api_key", "test-key")
    if left_open != "database":
        patch.setattr(score_search, "block_cloud", lambda: None)
    if left_open == "client":
        patch.setattr(settings, "anthropic_api_key", None)
        patch.setattr(settings, "deepseek_api_key", None)
    if left_open == "database":
        patch.setattr(settings, "database_url", "postgresql+asyncpg://u:p@db.example.org/x")

    async def never(*_: object) -> None:
        raise AssertionError("searched although it had to refuse")

    patch.setattr(score_search, "_score_and_close", never)
    path = _questions(tmp_path, [{"question": _MARK, "files": ["a.txt"]}])

    assert score_search.main(["--questions", str(path)]) == 2
    output = capsys.readouterr().out
    assert output.startswith("Refused:")
    assert _MARK not in output


def test_a_search_error_prints_only_its_kind(
    cloud_allowed_again: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def broken(*_: object) -> None:
        raise RuntimeError(f"SELECT ... parameters: ('%{_MARK}%',)")

    cloud_allowed_again.setattr(score_search, "_score_and_close", broken)
    path = _questions(tmp_path, [{"question": _MARK, "files": ["a.txt"]}])

    assert score_search.main(["--questions", str(path)]) == 1
    output = capsys.readouterr().out
    assert "RuntimeError" in output
    assert _MARK not in output


@pytest.fixture
async def made_up_files() -> AsyncIterator[None]:
    """The made-up files, stored the way the app stores a file it has read."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(id=uuid.uuid4(), name="made up", root_path="/made-up")
        db.add(root)
        await db.flush()
        for age, (name, text) in enumerate({**FILES, **FILLERS}.items()):
            asset = Asset(
                id=uuid.uuid4(),
                root_id=root.id,
                full_path=f"/made-up/{name}",
                filename=name.rsplit("/", 1)[-1],
                status=AssetStatus.INDEXED,
            )
            db.add(asset)
            await db.flush()
            await store_text(db, asset, text, chunk_plain_text(text))
            asset.updated_at = start + timedelta(minutes=age)
        await db.commit()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@_NEEDS_DB
async def test_todays_score_on_the_made_up_set(made_up_files: None) -> None:
    questions = score_search.load_questions(QUESTIONS)

    result = await score_search.score_app_search(questions)
    text = score_search.report(result, questions, show_text=False)

    assert result.not_indexed == []
    assert result.hits >= RECORDED_HITS, text
    assert result.mean_reciprocal_rank >= RECORDED_RANK_SCORE - 1e-9, text
    print(text)
