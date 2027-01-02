"""Step 5: adaptive sorting. Rules > cloud AI > local AI > quick guess > Inbox. No network."""

from __future__ import annotations

import base64
import io
import json
import uuid
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from PIL import Image

from app.config import settings
from app.modules.sorting import local_classifier, nodes, sort_cache
from app.modules.sorting.classification import candidates_fingerprint, normalize_classification
from app.modules.system_check import addons
from app.modules.system_check.check import ModuleStatus, SystemProfile, assess_modules
from app.services import cloud_door, cost_guard, llm_clients, local_ai
from app.services.cloud_door import OverDailyLimit
from app.services.privacy import GateAnswer

CAND_ID = str(uuid.uuid4())
CANDS = [{"target_type": "PROJECT", "target_id": CAND_ID, "name": "Home", "keywords": ["bill"]}]


def keys(monkeypatch: pytest.MonkeyPatch, deepseek: bool, claude: bool) -> None:
    monkeypatch.setattr(settings, "deepseek_api_key", "k" if deepseek else None)
    monkeypatch.setattr(settings, "anthropic_api_key", "k" if claude else None)


class FakeDb:
    """Stands in for AsyncSessionLocal() where a node only needs a session object."""

    def __init__(self, objects: dict[Any, Any] | None = None) -> None:
        self.objects = objects or {}

    async def __aenter__(self) -> FakeDb:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def get(self, model: Any, ident: Any) -> Any:
        return self.objects.get(model.__name__)

    async def scalar(self, statement: Any) -> Any:
        return None  # nothing was ever removed by hand

    def add(self, obj: Any) -> None:
        return None

    async def commit(self) -> None:
        return None


# ------------------------------------------------------------------ routing
@pytest.mark.parametrize(
    ("deepseek", "claude", "sensitive", "expected"),
    [
        (True, True, False, "claude_escalate"),
        (True, False, False, "deepseek_classify"),
        (False, True, False, "claude_escalate"),
        (False, False, False, "local_classify"),
        (True, True, True, "local_classify"),
        (False, True, True, "local_classify"),
        (False, False, True, "local_classify"),
    ],
)
def test_route_after_privacy_every_key_combination(
    monkeypatch: pytest.MonkeyPatch, deepseek: bool, claude: bool, sensitive: bool, expected: str
) -> None:
    keys(monkeypatch, deepseek, claude)
    assert nodes.route_after_privacy({"is_sensitive": sensitive}) == expected


def test_claude_is_asked_first_and_deepseek_is_only_the_backup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys(monkeypatch, True, True)
    assert nodes.route_after_claude({"classification": None}) == "deepseek_classify"
    assert (
        nodes.route_after_claude({"classification": None, "deepseek_tried": True})
        == "local_classify"
    )
    assert nodes.route_after_claude({"classification": {"confidence": 0.9}}) == "apply_or_propose"


def test_no_loop_back_to_claude_after_it_already_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    keys(monkeypatch, True, True)
    image = {"is_image": True, "classification": {"confidence": 0.3}, "claude_tried": True}
    assert nodes.decide_route_after_deepseek(image) == "apply_or_propose"


def test_route_after_privacy_cache_hit_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    keys(monkeypatch, True, True)
    assert nodes.route_after_privacy({"cache_hit": True}) == "apply_or_propose"
    assert nodes.route_after_privacy({"final_status": "MISSING_ASSET"}) == "done"


def test_after_deepseek_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    keys(monkeypatch, True, True)
    assert nodes.decide_route_after_deepseek({}) == "local_classify"  # no result
    unsure = {"classification": {"confidence": 0.7}}
    assert nodes.decide_route_after_deepseek(unsure) == "claude_escalate"
    assert nodes.decide_route_after_deepseek({"classification": {"confidence": 0.95}}) == (
        "apply_or_propose"
    )
    assert nodes.decide_route_after_deepseek({"classification": {"confidence": 0.2}}) == (
        "apply_or_propose"
    )
    image = {"classification": {"confidence": 0.95}, "is_image": True}
    assert nodes.decide_route_after_deepseek(image) == "claude_escalate"
    assert nodes.decide_route_after_deepseek({"classification": {"confidence": "bad"}}) == (
        "apply_or_propose"
    )
    keys(monkeypatch, True, False)
    assert nodes.decide_route_after_deepseek(unsure) == "apply_or_propose"


def test_after_claude_keeps_first_pass_or_goes_local() -> None:
    assert nodes.route_after_claude({"classification": {"confidence": 0.7}}) == "apply_or_propose"
    assert nodes.route_after_claude({"deepseek_tried": True}) == "local_classify"


@pytest.fixture
def fake_cloud(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Cloud calls and the spend guard replaced; records what was called."""
    calls: dict[str, Any] = {"usage": [], "cap_ok": True, "deepseek": None, "claude": None}
    monkeypatch.setattr(nodes, "AsyncSessionLocal", FakeDb)

    def answer(provider: str) -> Any:
        if not calls["cap_ok"]:
            raise OverDailyLimit("limit")
        if isinstance(calls[provider], Exception):
            raise calls[provider]
        calls["usage"].append(provider)
        return calls[provider], 10, 5

    async def deepseek(**kw: Any) -> Any:
        return answer("deepseek")

    async def claude(**kw: Any) -> Any:
        return answer("claude")

    monkeypatch.setattr(nodes, "classify_with_deepseek", deepseek)
    monkeypatch.setattr(nodes, "review_with_claude", claude)
    return calls


STATE: dict[str, Any] = {
    "asset_id": str(uuid.uuid4()),
    "filename": "a.txt",
    "full_path": "/x/a.txt",
    "candidates": CANDS,
}
GOOD = {"target_type": "PROJECT", "target_id": CAND_ID, "confidence": 0.9, "summary": "ok"}


async def test_deepseek_ok_is_normalized_and_marked(fake_cloud: dict[str, Any]) -> None:
    fake_cloud["deepseek"] = {**GOOD, "target_id": "not-a-candidate"}
    out = await nodes.deepseek_classify_node(STATE)  # type: ignore[arg-type]
    assert out["sort_method"] == "deepseek"
    assert out["classification"]["target_type"] == "NONE"  # unknown id never accepted


async def test_deepseek_cap_or_error_gives_no_result(fake_cloud: dict[str, Any]) -> None:
    fake_cloud["cap_ok"] = False
    fake_cloud["deepseek"] = GOOD
    limited = {"deepseek_tried": True, "cloud_limited": True}
    assert await nodes.deepseek_classify_node(STATE) == limited  # type: ignore[arg-type]
    assert fake_cloud["usage"] == []
    fake_cloud["cap_ok"] = True
    fake_cloud["deepseek"] = RuntimeError("circuit open")
    failed = {"deepseek_tried": True, "cloud_failed": True}
    assert await nodes.deepseek_classify_node(STATE) == failed  # type: ignore[arg-type]


async def test_claude_refusal_cap_error_keep_the_first_pass(fake_cloud: dict[str, Any]) -> None:
    fake_cloud["claude"] = {}  # refusal
    refused = {"claude_tried": True, "cloud_declined": True}
    assert await nodes.claude_escalate_node(STATE) == refused  # type: ignore[arg-type]
    fake_cloud["claude"] = RuntimeError("boom")
    failed = {"claude_tried": True, "cloud_failed": True}
    assert await nodes.claude_escalate_node(STATE) == failed  # type: ignore[arg-type]
    fake_cloud["cap_ok"] = False
    fake_cloud["claude"] = GOOD
    limited = {"claude_tried": True, "cloud_limited": True}
    assert await nodes.claude_escalate_node(STATE) == limited  # type: ignore[arg-type]
    # with no first pass and DeepSeek already tried, an empty result sends the file to local AI
    assert nodes.route_after_claude({"deepseek_tried": True}) == "local_classify"
    assert nodes.route_after_claude({"classification": GOOD}) == "apply_or_propose"


async def test_claude_ok_marks_method(fake_cloud: dict[str, Any]) -> None:
    fake_cloud["claude"] = GOOD
    out = await nodes.claude_escalate_node(STATE)  # type: ignore[arg-type]
    assert out["sort_method"] == "claude"
    assert out["classification"]["target_id"] == CAND_ID
    assert fake_cloud["usage"] == ["claude"]


# ------------------------------------------------------------------ cache
# Without a record the gate looks nothing up in the database.
NO_RECORD = {k: v for k, v in STATE.items() if k != "asset_id"}


async def test_cache_hit_skips_every_model(
    monkeypatch: pytest.MonkeyPatch, fake_cloud: dict[str, Any]
) -> None:
    keys(monkeypatch, True, True)
    fake_cloud["deepseek"] = RuntimeError("must not be called")

    async def hit(sha: Any, fp: str) -> dict[str, Any]:
        return {"classification": GOOD, "method": "deepseek"}

    monkeypatch.setattr(nodes.sort_cache, "get_cached", hit)
    state: dict[str, Any] = {**NO_RECORD, "sha256": "ab" * 32, "preview": "plain text"}
    update = await nodes.privacy_gate_node(state)  # type: ignore[arg-type]
    assert update["cache_hit"] is True and update["sort_method"] == "cache"
    assert nodes.route_after_privacy({**state, **update}) == "apply_or_propose"


async def test_private_file_ignores_cached_cloud_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hit(sha: Any, fp: str) -> dict[str, Any]:
        return {"classification": GOOD, "method": "claude"}

    monkeypatch.setattr(nodes.sort_cache, "get_cached", hit)
    state: dict[str, Any] = {**NO_RECORD, "sha256": "ab" * 32, "preview": "my passport scan"}
    update = await nodes.privacy_gate_node(state)  # type: ignore[arg-type]
    assert update["is_sensitive"] is True and "cache_hit" not in update


async def test_cache_is_silent_without_hash_or_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await sort_cache.get_cached(None, "fp") is None
    await sort_cache.put_cached(None, "fp", GOOD, "deepseek")

    def down(*a: Any, **kw: Any) -> Any:
        raise ConnectionError("redis down")

    monkeypatch.setattr(sort_cache.Redis, "from_url", down)
    assert await sort_cache.get_cached("ab" * 32, "fp") is None
    await sort_cache.put_cached("ab" * 32, "fp", GOOD, "deepseek")
    assert sort_cache.cache_key("s", "f") == "solid_engine:sortcache:v1:s:f"


async def test_unreadable_replies_are_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    def record(*a: Any, **kw: Any) -> Any:
        calls.append(a)
        raise ConnectionError("not needed")

    monkeypatch.setattr(sort_cache.Redis, "from_url", record)
    unreadable = {"target_type": "NONE", "target_id": None, "confidence": 0.0}
    await sort_cache.put_cached("ab" * 32, "fp", unreadable, "deepseek")
    assert calls == []
    await sort_cache.put_cached("ab" * 32, "fp", GOOD, "deepseek")
    assert len(calls) == 1


def test_fingerprint_changes_with_candidates_not_order() -> None:
    other = {"target_type": "CATEGORY", "target_id": "c1", "name": "Tax"}
    assert candidates_fingerprint([*CANDS, other]) == candidates_fingerprint([other, *CANDS])
    assert candidates_fingerprint(CANDS) != candidates_fingerprint([*CANDS, other])


# ------------------------------------------------------------------ validation
def test_normalize_edge_cases() -> None:
    assert normalize_classification("junk", CANDS)["target_type"] == "NONE"
    assert normalize_classification(None, CANDS)["confidence"] == 0.0
    ok = normalize_classification(GOOD, CANDS)
    assert (ok["target_type"], ok["target_id"], ok["confidence"]) == ("PROJECT", CAND_ID, 0.9)
    wrong_type = normalize_classification({**GOOD, "target_type": "CATEGORY"}, CANDS)
    assert wrong_type["target_type"] == "NONE" and wrong_type["target_id"] is None
    assert normalize_classification({**GOOD, "confidence": "high"}, CANDS)["confidence"] == 0.0
    assert normalize_classification({**GOOD, "confidence": 7}, CANDS)["confidence"] == 1.0
    assert normalize_classification({**GOOD, "confidence": -3}, CANDS)["confidence"] == 0.0
    assert normalize_classification({**GOOD, "confidence": float("nan")}, CANDS)["confidence"] == 0
    long = normalize_classification({**GOOD, "summary": "x" * 900, "tags": "no"}, CANDS)
    assert len(long["summary"]) == 300 and long["tags"] == []
    folder = normalize_classification({**GOOD, "suggested_move_folder": 5}, CANDS)
    assert folder["suggested_move_folder"] is None


# ------------------------------------------------------------------ local AI
async def test_local_not_ready_is_a_guess_without_calling_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_local_gpu", True)

    async def model() -> str:
        return "qwen2.5:3b"

    async def not_ready(m: str) -> bool:
        return False

    async def boom(**kw: Any) -> None:
        raise AssertionError("Ollama chat must not be called when it is not ready")

    monkeypatch.setattr(local_ai, "current_model", model)
    monkeypatch.setattr(local_ai, "local_ai_ready", not_ready)
    monkeypatch.setattr(local_classifier, "classify_locally_with_vlm", boom)
    out = await local_classifier.local_vlm_classify_node(STATE)  # type: ignore[arg-type]
    assert out["sort_method"] == "guess"


@pytest.fixture
def ready_local(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"blocked": False, "kwargs": None, "model": "qwen2.5:3b"}
    monkeypatch.setattr(settings, "enable_local_gpu", True)

    async def model() -> str:
        return seen["model"]

    async def ready(m: str) -> bool:
        return True

    async def blocked() -> bool:
        return seen["blocked"]

    async def chat(**kw: Any) -> dict[str, Any]:
        seen["kwargs"] = kw
        return {**GOOD, "confidence": 0.99}

    monkeypatch.setattr(local_ai, "current_model", model)
    monkeypatch.setattr(local_ai, "local_ai_ready", ready)
    monkeypatch.setattr(local_classifier, "_blocked_by_guard", blocked)
    monkeypatch.setattr(local_classifier, "classify_locally_with_vlm", chat)
    return seen


async def test_local_text_model_answers_without_image(ready_local: dict[str, Any]) -> None:
    state: dict[str, Any] = {**NO_RECORD, "is_image": True}
    out = await local_classifier.local_vlm_classify_node(state)  # type: ignore[arg-type]
    assert out["sort_method"] == "local_ai"
    assert out["classification"]["target_id"] == CAND_ID
    assert ready_local["kwargs"].get("image_path") is None
    assert ready_local["kwargs"]["keep_alive"] == "5m"
    assert ready_local["kwargs"]["timeout"] == 120.0


async def test_local_busy_computer_gets_a_guess(ready_local: dict[str, Any]) -> None:
    ready_local["blocked"] = True
    out = await local_classifier.local_vlm_classify_node(STATE)  # type: ignore[arg-type]
    assert out["sort_method"] == "guess" and ready_local["kwargs"] is None


def test_quick_guess_never_reaches_auto_link_threshold() -> None:
    state: dict[str, Any] = {
        "full_path": "/home/bill/bill/Home/gas bill.txt",
        "filename": "gas bill.txt",
        "preview": "home bill",
        "candidates": [
            {**CANDS[0], "keywords": ["bill", "gas", "home"], "canonical_folder": "/home"}
        ],
    }
    guess = local_classifier.heuristic_local_classify(state)  # type: ignore[arg-type]
    assert guess["target_type"] == "PROJECT"
    assert guess["confidence"] <= 0.80 < settings.auto_link_confidence_threshold


def test_pick_local_model() -> None:
    assert local_ai.pick_local_model(8.0, True) == settings.local_vlm_model
    assert local_ai.pick_local_model(8.0, False) == settings.local_text_model
    assert local_ai.pick_local_model(6.0, True) == settings.local_text_model
    assert local_ai.pick_local_model(None, False) == "qwen2.5:3b"
    assert local_ai.supports_images(settings.local_vlm_model)
    assert not local_ai.supports_images(settings.local_text_model)


async def test_local_ready_check_uses_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    local_ai.forget_ready_cache()

    class Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"models": [{"name": "qwen2.5:3b"}]}

    class Client:
        def __init__(self, **kw: Any) -> None:
            assert kw["timeout"] == 2.0

        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        async def get(self, url: str) -> Resp:
            assert url.endswith("/api/tags")
            return Resp()

    monkeypatch.setattr(local_ai.httpx, "AsyncClient", Client)
    assert await local_ai.local_ai_ready("qwen2.5:3b") is True
    assert await local_ai.local_ai_ready("qwen2.5vl:7b") is False
    local_ai.forget_ready_cache()


# ------------------------------------------------------------------ apply: local AI only suggests
@pytest.fixture(autouse=True)
def nothing_sealed_meanwhile(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(*_a: object) -> set[uuid.UUID]:
        return set()

    monkeypatch.setattr(nodes, "gone_meanwhile", none)


async def test_local_ai_result_always_becomes_a_link_proposal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset = SimpleNamespace(
        id=uuid.uuid4(),
        full_path="/x/a.txt",
        skipped_steps=[],
        filename="a.txt",
        summary=None,
        sha256=None,
        tags=None,
        status=None,
    )
    project = SimpleNamespace(id=uuid.UUID(CAND_ID), name="Home")
    monkeypatch.setattr(
        nodes, "AsyncSessionLocal", lambda: FakeDb({"Asset": asset, "Project": project})
    )
    monkeypatch.setattr(nodes, "parse_uuid_safe", lambda v: uuid.UUID(str(v)))
    captured: dict[str, Any] = {}

    async def fake_proposal(db: Any, state: Any, a: Any, action: Any, payload: dict, reason: str):
        captured.update(action=action.value, payload=payload)
        return {"proposal_id": "p1", "final_status": "AWAITING_APPROVAL"}

    async def no_move(*a: Any, **kw: Any) -> None:
        raise AssertionError("local AI must not suggest a physical move")

    async def no_put(*a: Any, **kw: Any) -> None:
        return None

    monkeypatch.setattr(nodes, "_create_proposal", fake_proposal)
    monkeypatch.setattr(nodes, "_safe_move_folder", no_move)
    monkeypatch.setattr(nodes.sort_cache, "put_cached", no_put)
    monkeypatch.setattr(settings, "auto_link_confidence_threshold", 0.85)
    for extra in (
        {"sort_method": "local_ai"},
        {"sort_method": "cache", "cached_method": "local_ai"},
    ):
        captured.clear()
        state: dict[str, Any] = {
            "asset_id": str(asset.id),
            "classification": {**GOOD, "confidence": 0.99, "suggested_move_folder": "/x/Home"},
            "classification_source": "LOCAL_GPU",
            **extra,
        }
        out = await nodes.apply_or_propose_node(state)  # type: ignore[arg-type]
        assert out["final_status"] == "AWAITING_APPROVAL"
        assert captured["action"] == "LINK"
        assert captured["payload"]["method"] == "local_ai"
        assert "destination_path" not in captured["payload"]


async def test_non_numeric_confidence_does_not_crash_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    asset = SimpleNamespace(
        id=uuid.uuid4(),
        full_path="/x/a.txt",
        skipped_steps=[],
        filename="a.txt",
        summary=None,
        sha256=None,
        tags=None,
        status=None,
    )
    monkeypatch.setattr(nodes, "AsyncSessionLocal", lambda: FakeDb({"Asset": asset}))
    state: dict[str, Any] = {
        "asset_id": str(asset.id),
        "classification": {"target_type": "PROJECT", "target_id": CAND_ID, "confidence": "high"},
        "classification_source": "DEEPSEEK",
    }
    assert (await nodes.apply_or_propose_node(state))["final_status"] == "INBOX"  # type: ignore[arg-type]


# ------------------------------------------------------------------ cloud requests
class FakeAnthropic:
    last: ClassVar[dict[str, Any]] = {}

    def __init__(self, **kw: Any) -> None:
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kw: Any) -> Any:
        FakeAnthropic.last = kw
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(GOOD))],
            usage=SimpleNamespace(input_tokens=11, output_tokens=7),
            stop_reason="end_turn",
        )


@pytest.mark.usefixtures("free_to_spend")
async def test_claude_request_is_haiku_without_temperature_and_small_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(cloud_door, "AsyncAnthropic", FakeAnthropic)
    assert type(settings).model_fields["claude_model"].default == "claude-haiku-5-5"
    monkeypatch.setattr(settings, "claude_model", "claude-haiku-5-5")  # a local .env may override
    img = tmp_path / "big.png"
    Image.new("RGB", (3200, 2000), "white").save(img)
    result, in_tok, out_tok = await llm_clients.review_with_claude(
        answer=GateAnswer(private=False, picture_checked=True),
        about=[uuid.uuid4()],
        filename="big.png",
        full_path=str(img),
        preview="",
        candidates=CANDS,
        prior_result=None,
        image=img.read_bytes(),
    )
    req = FakeAnthropic.last
    assert req["model"] == "claude-haiku-5-5"
    assert "temperature" not in req
    assert req["output_config"] == {"effort": "low"} and req["max_tokens"] == 1024
    block = req["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"
    sent = Image.open(io.BytesIO(base64.b64decode(block["source"]["data"])))
    assert max(sent.size) <= 1568
    assert (result["target_id"], in_tok, out_tok) == (CAND_ID, 11, 7)


@pytest.mark.usefixtures("free_to_spend")
async def test_claude_unreadable_image_sends_text_only_and_refusal_gives_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(cloud_door, "AsyncAnthropic", FakeAnthropic)
    bad = tmp_path / "broken.png"
    bad.write_bytes(b"not an image")
    await llm_clients.review_with_claude(
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
        filename="b",
        full_path=str(bad),
        preview="",
        candidates=CANDS,
        image=bad.read_bytes(),
    )
    assert [b["type"] for b in FakeAnthropic.last["messages"][0]["content"]] == ["text"]

    async def refuse(self: Any, **kw: Any) -> Any:
        return SimpleNamespace(
            content=[],
            usage=SimpleNamespace(input_tokens=3, output_tokens=0),
            stop_reason="refusal",
        )

    monkeypatch.setattr(FakeAnthropic, "_create", refuse)
    result, _, _ = await llm_clients.review_with_claude(
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
        filename="b",
        full_path="b",
        preview="",
        candidates=CANDS,
    )
    assert result == {}


@pytest.mark.usefixtures("free_to_spend")
async def test_deepseek_request_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def create(**kw: Any) -> Any:
        seen.update(kw)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(GOOD)))],
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=4),
        )

    class FakeOpenAI:
        def __init__(self, **kw: Any) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    monkeypatch.setattr(cloud_door, "AsyncOpenAI", FakeOpenAI)
    await llm_clients.classify_with_deepseek(
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
        filename="a",
        full_path="a",
        preview="",
        candidates=CANDS,
    )
    assert seen["max_tokens"] == 400 and seen["model"] == settings.deepseek_model
    assert seen["extra_body"] == {"thinking": {"type": "disabled"}}


def test_cost_rates_by_model_id() -> None:
    haiku = cost_guard.estimate_cost_usd("claude", 100_000, 1_000_000, "claude-haiku-5-5")
    assert haiku == pytest.approx(0.51)
    assert cost_guard.estimate_cost_usd("claude", 1_000_000, 0) == pytest.approx(10.0)
    assert cost_guard.estimate_cost_usd("claude", 0, 1_000_000, "other") == pytest.approx(50.0)
    # Haiku costs more once the prompt is long, for the whole call.
    short = cost_guard.estimate_cost_usd("claude", 100_000, 0, "claude-haiku-5-5")
    long = cost_guard.estimate_cost_usd("claude", 100_001, 0, "claude-haiku-5-5")
    assert short == pytest.approx(0.01) and long == pytest.approx(0.05, abs=1e-5)


# ------------------------------------------------------------------ system check
BARE = SystemProfile(os_name="Windows", cpu_threads=8, ram_gb=16.0)


def sorting(p: SystemProfile) -> ModuleStatus:
    return next(m for m in assess_modules(p) if m.key == "sorting")


def test_sorting_text_and_install_button() -> None:
    both = sorting(replace(BARE, cloud_keys=frozenset({"deepseek", "claude"})))
    assert "Claude Haiku checks unsure ones" in both.now
    assert both.addon == "local_ai" and "Click Install" in " ".join(both.improve)
    none = sorting(BARE)
    assert "quick guess" in none.now and "No cloud AI key." in none.why
    assert any("DeepSeek or Claude API key" in step for step in none.improve)
    ready = sorting(
        replace(
            BARE,
            cloud_keys=frozenset({"deepseek"}),
            ollama_running=True,
            ollama_model_ready=True,
        )
    )
    assert ready.level == "full" and ready.addon is None
    assert "Local AI only suggests" in ready.now
    off = sorting(replace(BARE, local_ai_on=False))
    assert off.addon is None


# ------------------------------------------------------------------ local_ai add-on
def test_local_ai_addon_listed_with_sizes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_ai, "current_model_sync", lambda: "qwen2.5:3b")
    monkeypatch.setattr(local_ai, "ollama_exe", lambda: None)
    monkeypatch.setattr(local_ai, "ollama_reachable", lambda: False)
    monkeypatch.setattr(local_ai, "model_downloaded", lambda m: False)
    info = addons.describe("local_ai")
    assert info["ready"] is False and info["download_mb"] == 1000 + 1900
    assert len(info["downloads"]) == 2  # starting Ollama is free, so not listed


def test_local_ai_addon_installs_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"exe": False, "up": False, "model": False}
    order: list[str] = []
    monkeypatch.setattr(local_ai, "current_model_sync", lambda: "qwen2.5:3b")
    monkeypatch.setattr(local_ai, "ollama_exe", lambda: "ollama" if state["exe"] else None)
    monkeypatch.setattr(local_ai, "ollama_reachable", lambda: state["up"])
    monkeypatch.setattr(local_ai, "model_downloaded", lambda m: state["model"])

    def install() -> None:
        order.append("install")
        state["exe"] = True

    def start(wait_seconds: float = 30.0) -> None:
        order.append("start")
        state["up"] = True

    def pull(model: str, step: Any) -> None:
        order.append(f"pull {model}")
        step(f"Downloading {model}: 50%")
        state["model"] = True

    monkeypatch.setattr(local_ai, "install_ollama", install)
    monkeypatch.setattr(local_ai, "start_ollama", start)
    monkeypatch.setattr(local_ai, "pull_model", pull)
    steps: list[str] = []
    addons._install("local_ai", steps.append)
    assert order == ["install", "start", "pull qwen2.5:3b"]
    assert any("50%" in s for s in steps)
    assert addons.describe("local_ai")["ready"] is True


def test_install_ollama_uses_winget_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        ran.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(local_ai.sys, "platform", "win32")
    monkeypatch.setattr(local_ai.subprocess, "run", fake_run)
    monkeypatch.setattr(local_ai, "ollama_exe", lambda: "ollama.exe")
    local_ai.install_ollama()
    assert ran[0][:6] == ["winget", "install", "--id", "Ollama.Ollama", "-e", "--silent"]
    assert "--accept-package-agreements" in ran[0] and "--accept-source-agreements" in ran[0]


def test_install_ollama_other_os_gives_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_ai.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match=r"Install Ollama from ollama\.com"):
        local_ai.install_ollama()


def test_start_ollama_waits_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    popen: list[list[str]] = []
    answers = iter([False, False, True])
    monkeypatch.setattr(local_ai, "ollama_exe", lambda: "ollama")
    monkeypatch.setattr(local_ai.subprocess, "Popen", lambda cmd, **kw: popen.append(cmd))
    monkeypatch.setattr(local_ai, "ollama_reachable", lambda: next(answers))
    monkeypatch.setattr(local_ai.time, "sleep", lambda s: None)
    local_ai.start_ollama()
    assert popen == [["ollama", "serve"]]


def test_pull_model_reports_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [
        json.dumps({"status": "pulling manifest"}),
        json.dumps({"status": "downloading", "total": 200, "completed": 100}),
        json.dumps({"status": "success"}),
    ]

    class Stream:
        def __enter__(self) -> Stream:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self) -> list[str]:
            return lines

    monkeypatch.setattr(local_ai.httpx, "stream", lambda *a, **kw: Stream())
    steps: list[str] = []
    local_ai.pull_model("qwen2.5:3b", steps.append)
    assert any("downloading 50%" in s for s in steps)

    lines[:] = [json.dumps({"error": "no such model"})]
    with pytest.raises(RuntimeError, match="no such model"):
        local_ai.pull_model("nope", steps.append)
