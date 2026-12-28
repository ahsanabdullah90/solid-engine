"""Tests for CPU + Cloud API mode, tokenized search/RAG, and CPU near-text dedup."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.config import settings
from app.db.models import LinkSource
from app.modules.chat import rag as project_rag
from app.modules.sorting import local_classifier
from app.services.text_search import (
    compute_text_shingles,
    extract_search_tokens,
    score_text_match,
    text_jaccard_similarity,
)
from app.workers.gpu_service import gpu_manager


def test_extract_search_tokens_removes_stopwords_and_handles_fallback() -> None:
    tokens = extract_search_tokens("What is the renewal date for the office lease?")
    assert tokens == ["renewal", "date", "office", "lease"]

    # All-stopword input falls back to raw >= 2 char words instead of empty.
    assert extract_search_tokens("is it on the") == ["is", "it", "on", "the"]
    assert extract_search_tokens("   ") == []


def test_score_text_match_ranks_filename_and_multi_token_hits() -> None:
    high = score_text_match(
        "office lease renewal",
        filename="office_lease_2026.pdf",
        content="The annual office lease renewal date is October 15.",
    )
    low = score_text_match(
        "office lease renewal",
        filename="notes.txt",
        content="General office supplies list.",
    )
    none = score_text_match(
        "office lease renewal",
        filename="vacation.jpg",
        content="Beach trip itinerary.",
    )
    assert high > low > 0.0
    assert none == 0.0


def test_text_shingles_and_jaccard_similarity() -> None:
    assert compute_text_shingles("too short") == set()
    assert text_jaccard_similarity("short a", "short b") == 0.0

    doc_a = (
        "Solid Engine is a zero-loss local data guardian that indexes documents, "
        "verifies SHA-256 checksums before moving files, and protects sensitive folders."
    )
    doc_b = (
        "Solid Engine is a zero-loss local data guardian that indexes documents, "
        "verifies SHA-256 checksums before moving files, and protects private folders."
    )
    doc_c = (
        "Quarterly financial report covering marketing spend, cloud infrastructure "
        "invoices, and payroll reconciliation for the third fiscal quarter."
    )
    assert text_jaccard_similarity(doc_a, doc_b) >= 0.78
    assert text_jaccard_similarity(doc_a, doc_c) < 0.2


async def test_local_classifier_skips_ollama_when_gpu_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_local_gpu", False)

    async def _boom(*args, **kwargs):
        raise AssertionError("Ollama VLM must not be called when enable_local_gpu=False")

    monkeypatch.setattr(local_classifier, "classify_locally_with_vlm", _boom)

    result = await local_classifier.local_vlm_classify_node(
        {
            "filename": "passport_scan.pdf",
            "full_path": "/personal/passport_scan.pdf",
            "preview": "Passport identity document",
            "is_image": False,
            "candidates": [
                {
                    "target_type": "CATEGORY",
                    "target_id": str(uuid.uuid4()),
                    "name": "Identity",
                    "keywords": ["passport", "id"],
                    "canonical_folder": "/personal",
                }
            ],
        }
    )
    assert result["classification_source"] == LinkSource.LOCAL_GPU.value
    assert result["classification"]["target_type"] == "CATEGORY"


async def test_embed_texts_returns_empty_when_gpu_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_local_gpu", False)
    assert await gpu_manager.embed_texts(["hello world"]) == []


async def test_rag_sensitive_scope_without_local_ai_shows_passages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Private files stay local; with local AI unavailable the answer is the matching passages."""
    monkeypatch.setattr(settings, "enable_local_gpu", False)
    monkeypatch.setattr(settings, "anthropic_api_key", "k")

    fake_asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        filename="tax_return_2025.pdf",
        full_path="/personal/tax_return_2025.pdf",
        extracted_text_preview="",
    )
    fake_chunk = SimpleNamespace(
        id=uuid.uuid4(),
        content="Total taxable income for 2025 was $84,000.",
        page_number=1,
        heading="Summary",
        chunk_index=0,
    )

    async def _fake_chunks(*args, **kwargs):
        return [(fake_chunk, fake_asset)], True

    async def _facts(*args, **kwargs):
        return set(), set()

    async def _not_ready(_model: str) -> bool:
        return False

    async def _boom(*args, **kwargs):
        raise AssertionError("no model may be called for this question")

    async def _no_cache(_key: str):
        return None

    monkeypatch.setattr(project_rag, "_retrieve_scoped_chunks", _fake_chunks)
    monkeypatch.setattr(project_rag, "_load_privacy_facts", _facts)
    monkeypatch.setattr(project_rag, "local_ai_ready", _not_ready)
    monkeypatch.setattr(project_rag, "_ask_local_ai", _boom)
    monkeypatch.setattr(project_rag, "_ask_claude", _boom)
    monkeypatch.setattr(project_rag.chat_cache, "get_cached", _no_cache)

    out = await project_rag.answer_scoped_question(
        None,  # type: ignore[arg-type]
        question="What was my taxable income?",
    )
    assert out["method"] == "passages"
    assert out["model_used"] == "none"
    assert out["is_private_local"] is True
    assert "local AI is not installed" in out["note"]
    assert len(out["citations"]) == 1
    assert out["citations"][0]["filename"] == "tax_return_2025.pdf"
