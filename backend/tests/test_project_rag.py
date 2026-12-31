from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from read_state import READ_CLEAN

from app.config import settings
from app.modules.chat import cache as chat_cache
from app.modules.chat import rag as project_rag
from app.modules.chat.rag import (
    PASSAGES_LEAD,
    build_passages_answer,
    context_is_private,
    decide_rag_levels,
    trim_to_budget,
)
from app.services import cloud_door, workload
from app.services.privacy import GateAnswer

GPU_MODEL = settings.local_vlm_model
CPU_MODEL = settings.local_text_model


def _asset(name: str = "plan.pdf", preview: str = "", root_id: uuid.UUID | None = None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        root_id=root_id or uuid.uuid4(),
        filename=name,
        full_path=f"/projects/atlas/{name}",
        extracted_text_preview=preview,
        summary="",
        **READ_CLEAN,
    )


def _chunk(text: str = "The warranty lasts five years.", idx: int = 0):
    return SimpleNamespace(
        id=uuid.uuid4(), content=text, page_number=2, heading="Warranty", chunk_index=idx
    )


# ------------------------------------------------------------------ level order
@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # private always local only, even for old cloud choices
        (dict(requested_provider="claude", is_private=True, strong_local=False), ["local_ai"]),
        (dict(requested_provider="auto", is_private=True, strong_local=True), ["local_ai"]),
        # GPU machine: local first, then cloud (Claude before DeepSeek)
        (
            dict(requested_provider="auto", is_private=False, strong_local=True),
            ["local_ai", "claude", "deepseek"],
        ),
        # laptop: cloud first, small local model as the backup
        (
            dict(requested_provider="auto", is_private=False, strong_local=False),
            ["claude", "deepseek", "local_ai"],
        ),
        # "This computer only"
        (dict(requested_provider="local", is_private=False, strong_local=False), ["local_ai"]),
        # old clients: prefer that cloud first
        (
            dict(requested_provider="deepseek", is_private=False, strong_local=False),
            ["deepseek", "claude", "local_ai"],
        ),
        (
            dict(requested_provider="claude", is_private=False, strong_local=True),
            ["local_ai", "claude", "deepseek"],
        ),
    ],
)
def test_level_order(kwargs: dict[str, Any], expected: list[str]) -> None:
    assert decide_rag_levels(has_claude=True, has_deepseek=True, **kwargs) == expected


def test_levels_without_keys_are_local_only() -> None:
    assert decide_rag_levels(
        requested_provider="auto",
        is_private=False,
        strong_local=False,
        has_claude=False,
        has_deepseek=False,
    ) == ["local_ai"]


# ------------------------------------------------------------------ privacy per file
def test_private_chunk_text_alone_forces_local() -> None:
    plain = _asset("notes.txt", preview="meeting notes")
    secret = "Her passport number is X123 and her bank statement is attached."
    base = dict(scope_sensitive=False, local_only_roots=set(), sensitive_asset_ids=set())
    assert not context_is_private([("The warranty lasts five years.", plain)], **base)
    assert context_is_private([("The warranty lasts five years.", plain), (secret, plain)], **base)


def test_private_by_root_category_or_scope() -> None:
    asset = _asset()
    clean = [("hello", asset)]
    assert context_is_private(
        clean, scope_sensitive=False, local_only_roots={asset.root_id}, sensitive_asset_ids=set()
    )
    assert context_is_private(
        clean, scope_sensitive=False, local_only_roots=set(), sensitive_asset_ids={asset.id}
    )
    assert context_is_private(
        clean, scope_sensitive=True, local_only_roots=set(), sensitive_asset_ids=set()
    )


# ------------------------------------------------------------------ context size and merge
def test_context_is_trimmed_to_the_char_cap_lowest_ranked_first() -> None:
    rows = [(_chunk("a" * 1500, i), _asset(f"f{i}.txt")) for i in range(5)]
    kept = trim_to_budget(rows, project_rag._chunk_size, 4000)
    assert kept == rows[: len(kept)]
    assert 1 <= len(kept) < 5
    assert trim_to_budget(rows, project_rag._chunk_size, 1)[0] is rows[0]


def test_vector_and_keyword_results_are_merged_with_rrf() -> None:
    a, b, c = "a", "b", "c"
    ident = {"a": uuid.uuid4(), "b": uuid.uuid4(), "c": uuid.uuid4()}
    vec = [SimpleNamespace(id=ident[a]), SimpleNamespace(id=ident[b])]
    kw = [SimpleNamespace(id=ident[c]), SimpleNamespace(id=ident[b])]
    merged = project_rag._fuse(vec, kw, lambda r: r.id, 3)
    # b is in both lists, so it ranks first; a and c follow
    assert merged[0].id == ident[b]
    assert {r.id for r in merged} == set(ident.values())
    assert len(project_rag._fuse(vec, kw, lambda r: r.id, 2)) == 2


def test_passages_answer_text() -> None:
    citations = [
        {
            "index": 1,
            "filename": "plan.pdf",
            "snippet": "The warranty   lasts\nfive years.",
            "page_number": 2,
            "heading": "Warranty",
        },
        {"index": 2, "filename": "b.txt", "snippet": "Other text"},
    ]
    text = build_passages_answer(citations)
    assert text.startswith(PASSAGES_LEAD)
    assert "[1] plan.pdf (p.2 · § Warranty): The warranty lasts five years." in text
    assert "[2] b.txt: Other text" in text


# ------------------------------------------------------------------ the full flow (no network)
class Env:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.cache: dict[str, dict[str, Any]] = {}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    e = Env()
    asset = _asset()
    row = (_chunk(), asset)

    async def _chunks(*_a: Any, **_k: Any):
        return [row], False

    async def _facts(_db: Any, _assets: Any):
        return set(), set()

    async def _model() -> str:
        return CPU_MODEL

    async def _ready(_model: str) -> bool:
        return True

    async def _budget(_db: Any) -> bool:
        return True

    async def _get(key: str):
        return e.cache.get(key)

    async def _put(key: str, value: dict[str, Any]) -> None:
        e.cache[key] = value

    async def _claude(_q: str, _c: str, _a: Any, _f: list[str], _b: list):
        e.calls.append("claude")
        return "claude says hi [1].", "claude-haiku-5-5"

    async def _deepseek(_q: str, _c: str, _a: Any, _f: list[str], _b: list):
        e.calls.append("deepseek")
        return "deepseek says hi [1].", "deepseek-flash"

    async def _local(_q: str, _c: str, model: str):
        e.calls.append("local_ai")
        return "local says hi [1].", f"local:{model}"

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", _chunks)
    monkeypatch.setattr(project_rag, "_load_privacy_facts", _facts)
    monkeypatch.setattr(project_rag, "current_model", _model)
    monkeypatch.setattr(project_rag, "local_ai_ready", _ready)
    monkeypatch.setattr(project_rag, "can_spend_cloud", _budget)
    monkeypatch.setattr(chat_cache, "get_cached", _get)
    monkeypatch.setattr(chat_cache, "put_cached", _put)
    monkeypatch.setattr(project_rag, "_ask_claude", _claude)
    monkeypatch.setattr(project_rag, "_ask_deepseek", _deepseek)
    monkeypatch.setattr(project_rag, "_ask_local_ai", _local)
    monkeypatch.setattr(settings, "anthropic_api_key", "k1")
    monkeypatch.setattr(settings, "deepseek_api_key", "k2")
    project_rag.circuit_breakers.reset()
    return e


async def _ask(**kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("question", "How long is it?")
    return await project_rag.answer_scoped_question(None, **kwargs)  # type: ignore[arg-type]


async def test_laptop_normal_context_uses_claude_first(env: Env) -> None:
    out = await _ask()
    assert out["method"] == "claude"
    assert out["is_private_local"] is False
    assert out["note"] is None
    assert env.calls == ["claude"]


async def test_an_answer_with_nothing_backed_goes_to_the_next_level(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _made_up(*_a: Any):
        env.calls.append("claude")
        return "It is 999 metres long [1]. It was built by nobody.", "claude-haiku-5-5"

    monkeypatch.setattr(project_rag, "_ask_claude", _made_up)
    out = await _ask()
    assert env.calls == ["claude", "deepseek"] and out["method"] == "deepseek"
    assert out["note"] is None


async def test_with_no_level_backed_the_passages_are_shown(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _bare(*_a: Any):
        env.calls.append("local_ai")
        return "It is long.", "local:x"

    monkeypatch.setattr(project_rag, "_ask_local_ai", _bare)
    # A private question: its removed local answer must not send it to the cloud.
    out = await _ask(question="When does my passport run out?")
    assert env.calls == ["local_ai"] and out["method"] == "passages"
    assert out["answer"].startswith(project_rag.PASSAGES_LEAD) and out["citations"]
    assert "local AI gave an answer your files do not back" in out["note"]


async def test_an_ai_that_finds_nothing_is_believed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _nothing(*_a: Any):
        env.calls.append("claude")
        return project_rag.NOT_FOUND, "claude-haiku-5-5"

    monkeypatch.setattr(project_rag, "_ask_claude", _nothing)
    out = await _ask()
    assert env.calls == ["claude"]
    assert out["answer"] == project_rag.NOT_FOUND
    assert out["citations"] == [] and out["note"] is None
    assert await _ask() == out  # the kept answer is the checked one


async def test_gpu_machine_uses_local_first(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _model() -> str:
        return GPU_MODEL

    monkeypatch.setattr(project_rag, "current_model", _model)
    out = await _ask()
    assert out["method"] == "local_ai"
    assert out["is_private_local"] is True
    assert env.calls == ["local_ai"]


async def test_private_context_never_calls_cloud(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _chunks(*_a: Any, **_k: Any):
        text = "Her passport number is X123."
        return [(_chunk(text), _asset("misc.txt"))], False

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", _chunks)
    out = await _ask(provider="claude")
    assert out["method"] == "local_ai"
    assert env.calls == ["local_ai"]


async def test_a_late_passage_is_never_sent_to_the_cloud(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _chunks(*_a: Any, **_k: Any):
        chunk = _chunk("The roof is timber.")
        chunk.chunk_index = project_rag.CLOUD_PASSAGES
        return [(chunk, _asset("long.txt"))], False

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", _chunks)
    out = await _ask(provider="claude")
    assert env.calls == ["local_ai"] and out["is_private_local"] is True
    assert out["note"] == project_rag.LATE_PASSAGE


@pytest.mark.parametrize(
    "question",
    ["When does my passport run out?", "Whose is 12345-1234567-1?"],
)
@pytest.mark.parametrize("provider", ["auto", "claude", "deepseek"])
async def test_a_private_question_never_goes_to_the_cloud(
    env: Env, question: str, provider: str
) -> None:
    out = await _ask(question=question, provider=provider)
    assert out["method"] == "local_ai"
    assert env.calls == ["local_ai"]


async def test_provider_local_uses_local_only(env: Env) -> None:
    out = await _ask(provider="local")
    assert out["method"] == "local_ai"
    assert env.calls == ["local_ai"]


async def test_cloud_error_falls_to_next_cloud_then_local(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _bad(*_a: Any, **_k: Any):
        env.calls.append("bad")
        raise project_rag._Skip("Claude did not answer")

    monkeypatch.setattr(project_rag, "_ask_claude", _bad)
    out = await _ask()
    assert out["method"] == "deepseek"
    monkeypatch.setattr(project_rag, "_ask_deepseek", _bad)
    env.cache.clear()
    out = await _ask()
    assert out["method"] == "local_ai"


async def test_unexpected_exception_also_falls_through(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(*_a: Any, **_k: Any):
        raise RuntimeError("network down")

    monkeypatch.setattr(project_rag, "_ask_claude", _boom)
    assert (await _ask())["method"] == "deepseek"


async def test_cap_skips_cloud(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _over(_db: Any) -> bool:
        return False

    monkeypatch.setattr(project_rag, "can_spend_cloud", _over)
    out = await _ask()
    assert out["method"] == "local_ai"
    assert env.calls == ["local_ai"]


async def test_open_breaker_skips_that_cloud(env: Env) -> None:
    for _ in range(3):
        project_rag.circuit_breakers.record_failure("claude")
    out = await _ask()
    assert out["method"] == "deepseek"
    project_rag.circuit_breakers.reset()


async def test_no_ai_gives_passages_with_note(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _not_ready(_m: str) -> bool:
        return False

    monkeypatch.setattr(project_rag, "local_ai_ready", _not_ready)
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    out = await _ask()
    assert out["method"] == "passages"
    assert out["answer"].startswith(PASSAGES_LEAD)
    assert out["note"] == "No AI is set up."
    assert out["is_private_local"] is True
    assert len(out["citations"]) == 1
    assert env.calls == []


def _make_private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _chunks(*_a: Any, **_k: Any):
        return [(_chunk("Her passport number is X123."), _asset("misc.txt"))], False

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", _chunks)


async def test_private_without_local_ai_note(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _not_ready(_m: str) -> bool:
        return False

    monkeypatch.setattr(project_rag, "local_ai_ready", _not_ready)
    _make_private(monkeypatch)
    out = await _ask()
    assert out["method"] == "passages"
    assert out["note"] == (
        "Private files are answered on this computer only, and local AI is not installed."
    )


async def test_cap_note_when_everything_else_fails(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _over(_db: Any) -> bool:
        return False

    async def _not_ready(_m: str) -> bool:
        return False

    monkeypatch.setattr(project_rag, "can_spend_cloud", _over)
    monkeypatch.setattr(project_rag, "local_ai_ready", _not_ready)
    out = await _ask()
    assert out["method"] == "passages"
    assert "over today's spending limit" in out["note"]
    assert "Local AI is not installed." in out["note"]


async def test_local_busy_goes_to_passages(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _busy(*_a: Any, **_k: Any):
        raise project_rag._Skip("local AI is busy with a background job")

    monkeypatch.setattr(project_rag, "_ask_local_ai", _busy)
    _make_private(monkeypatch)
    out = await _ask()
    assert out["method"] == "passages"
    assert out["note"] == (
        "Private files are answered on this computer only, "
        "and local AI is busy with a background job."
    )


async def test_cache_hit_skips_model_calls(env: Env) -> None:
    first = await _ask()
    assert first["method"] == "claude"
    assert env.calls == ["claude"]
    second = await _ask()
    assert second["answer"] == "claude says hi [1]."
    assert second["method"] == "claude"
    assert env.calls == ["claude"]  # no second model call


async def test_passages_answers_are_not_cached(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _not_ready(_m: str) -> bool:
        return False

    monkeypatch.setattr(project_rag, "local_ai_ready", _not_ready)
    await _ask(provider="local")
    assert env.cache == {}


async def test_no_match_answer(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none(*_a: Any, **_k: Any):
        return [], False

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", _none)
    monkeypatch.setattr(project_rag, "_retrieve_scoped_assets", _none)
    out = await _ask()
    assert out["answer"] == project_rag.NO_MATCH_ANSWER
    assert out["citations"] == []
    assert out["method"] == "passages"


# ------------------------------------------------------------------ the real model calls
@pytest.mark.usefixtures("free_to_spend")
async def test_claude_request_has_max_tokens_and_no_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class _Messages:
        async def create(self, **kwargs: Any):
            seen.update(kwargs)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="ok")],
                usage=SimpleNamespace(input_tokens=5, output_tokens=2),
                stop_reason="end_turn",
            )

    class _Client:
        def __init__(self, **_k: Any) -> None:
            self.messages = _Messages()

    monkeypatch.setattr(cloud_door, "AsyncAnthropic", _Client)
    answer, _model = await project_rag._ask_claude("q", "ctx", GateAnswer(private=False), [], [])
    assert answer == "ok"
    assert "temperature" not in seen
    assert seen["max_tokens"] == settings.chat_max_answer_tokens
    assert seen["output_config"] == {"effort": "low"}


async def test_claude_refusal_skips_to_next_level(
    monkeypatch: pytest.MonkeyPatch, free_to_spend: None
) -> None:
    class _Messages:
        async def create(self, **_k: Any):
            return SimpleNamespace(
                content=[],
                usage=SimpleNamespace(input_tokens=5, output_tokens=0),
                stop_reason="refusal",
            )

    class _Client:
        def __init__(self, **_k: Any) -> None:
            self.messages = _Messages()

    monkeypatch.setattr(cloud_door, "AsyncAnthropic", _Client)
    with pytest.raises(project_rag._Skip):
        await project_rag._ask_claude("q", "ctx", GateAnswer(private=False), [], [])


async def test_deepseek_request_has_max_tokens(
    monkeypatch: pytest.MonkeyPatch, free_to_spend: None
) -> None:
    seen: dict[str, Any] = {}

    class _Completions:
        async def create(self, **kwargs: Any):
            seen.update(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2),
            )

    class _Client:
        def __init__(self, **_k: Any) -> None:
            self.chat = SimpleNamespace(completions=_Completions())

    monkeypatch.setattr(cloud_door, "AsyncOpenAI", _Client)
    answer, _model = await project_rag._ask_deepseek("q", "ctx", GateAnswer(private=False), [], [])
    assert answer == "ok"
    assert seen["max_tokens"] == settings.chat_max_answer_tokens


async def test_local_ai_payload_and_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    async def _post(payload: dict[str, Any]) -> str:
        seen.append(payload)
        return "local answer"

    monkeypatch.setattr(project_rag, "_post_local_chat", _post)
    monkeypatch.setattr(project_rag.gpu_manager, "_unload_heavy_models", lambda: None)
    lock = asyncio.Lock()
    monkeypatch.setattr(workload, "heavy_lock", lock)

    answer, used = await project_rag._ask_local_ai("q", "ctx", CPU_MODEL)
    assert (answer, used) == ("local answer", f"local:{CPU_MODEL}")
    assert seen[0]["options"]["num_ctx"] == 4096
    await project_rag._ask_local_ai("q", "ctx", GPU_MODEL)
    assert seen[1]["options"]["num_ctx"] == 8192
    assert not lock.locked()

    # a background job holds the lock: give up (next level) instead of waiting forever
    monkeypatch.setattr(project_rag, "LOCAL_LOCK_WAIT_SECONDS", 0.05)
    await lock.acquire()
    try:
        with pytest.raises(project_rag._Skip):
            await project_rag._ask_local_ai("q", "ctx", CPU_MODEL)
    finally:
        lock.release()
