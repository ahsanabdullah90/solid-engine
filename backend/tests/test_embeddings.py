"""Search vectors: model choice, same-model comparison, and the real small model."""

from __future__ import annotations

import math

import pytest

from app.services import embeddings


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def test_padding_keeps_similarity_the_same() -> None:
    a, b = [0.3, 0.1, 0.9], [0.2, 0.4, 0.5]
    assert len(embeddings.pad(a)) == embeddings.DIM
    assert _cosine(embeddings.pad(a), embeddings.pad(b)) == pytest.approx(_cosine(a, b))


@pytest.mark.parametrize(
    ("local_ai", "gpu_addon", "cuda", "small", "expected"),
    [
        (True, True, True, True, embeddings.GPU_MODEL),  # NVIDIA card: the big model
        (True, False, False, True, embeddings.SMALL_MODEL),  # processor: the small model
        (True, True, False, True, embeddings.SMALL_MODEL),  # small beats big-on-processor
        (True, True, False, False, embeddings.GPU_MODEL),  # big add-on only: slow, still works
        (True, False, False, False, None),  # nothing installed: keywords only
        (False, True, True, True, None),  # Local AI switched off
    ],
)
def test_the_best_available_model_is_used(
    monkeypatch: pytest.MonkeyPatch,
    local_ai: bool,
    gpu_addon: bool,
    cuda: bool,
    small: bool,
    expected: str | None,
) -> None:
    monkeypatch.undo()  # drop the "no model" default from conftest
    monkeypatch.setattr(embeddings.settings, "enable_local_gpu", local_ai)
    monkeypatch.setattr(embeddings, "_gpu_embedder_installed", lambda: gpu_addon)
    monkeypatch.setattr(embeddings.model_store, "search_ready", lambda: gpu_addon)
    monkeypatch.setattr(embeddings, "_cuda_ready", lambda: cuda)
    monkeypatch.setattr(embeddings, "small_model_ready", lambda: small)
    assert embeddings.active_model(refresh=True) == expected


async def test_without_a_model_search_uses_keywords_only() -> None:
    assert await embeddings.embed(["electricity bill"], query=True) == (None, [])


async def test_a_failing_model_falls_back_to_keywords(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(texts: list[str], *, query: bool) -> list[list[float]]:
        raise RuntimeError("model file damaged")

    monkeypatch.setattr(embeddings, "_choose", lambda: embeddings.SMALL_MODEL)
    monkeypatch.setattr(embeddings.small_embedder, "embed", broken)
    assert await embeddings.embed(["anything"]) == (None, [])


@pytest.mark.skipif(not embeddings.small_model_ready(), reason="small search model not downloaded")
def test_real_small_model_finds_by_meaning_in_any_language() -> None:
    docs = [
        "Power invoice from the energy company, total 91 euros.",
        "بجلی کا بل مارچ، واجب الادا رقم",  # Urdu: electricity bill for March, amount due
        "Recipe: tomato basil pasta with garlic and olive oil.",
    ]
    vectors = embeddings.small_embedder.embed(docs, query=False)
    (question,) = embeddings.small_embedder.embed(["electricity bill"], query=True)
    assert all(len(v) == embeddings.DIM for v in vectors)
    scores = [_cosine(question, v) for v in vectors]
    assert scores[0] > scores[2] and scores[1] > scores[2]
    # Different files about one topic stay well below the near-duplicate line.
    assert (
        _cosine(vectors[0], vectors[2])
        < embeddings.NEAR_DUPLICATE_SIMILARITY[embeddings.SMALL_MODEL]
    )
