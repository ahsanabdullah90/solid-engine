from __future__ import annotations

import re
import uuid

_STOPWORDS = frozenset(
    {
        "the",
        "is",
        "at",
        "which",
        "on",
        "for",
        "what",
        "when",
        "where",
        "who",
        "how",
        "are",
        "was",
        "were",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "will",
        "would",
        "could",
        "should",
        "can",
        "to",
        "of",
        "in",
        "with",
        "by",
        "from",
        "as",
        "an",
        "and",
        "or",
        "but",
        "if",
        "this",
        "that",
        "these",
        "those",
        "my",
        "our",
        "your",
        "about",
        "into",
        "it",
        "its",
        "me",
        "we",
        "they",
        "them",
        "file",
        "files",
    }
)


def extract_search_tokens(text: str, *, max_tokens: int = 12) -> list[str]:
    """Extract deduplicated search tokens from natural-language queries."""
    raw_words = re.findall(r"[a-z0-9]{2,}", text.lower())
    filtered: list[str] = []
    seen: set[str] = set()
    for word in raw_words:
        if word in _STOPWORDS or word in seen:
            continue
        seen.add(word)
        filtered.append(word)
        if len(filtered) >= max_tokens:
            return filtered

    if filtered:
        return filtered

    # If every word was a stopword, fall back to deduplicated raw words.
    raw_dedup: list[str] = []
    seen_raw: set[str] = set()
    for word in raw_words:
        if word in seen_raw:
            continue
        seen_raw.add(word)
        raw_dedup.append(word)
        if len(raw_dedup) >= max_tokens:
            return raw_dedup

    if raw_dedup:
        return raw_dedup
    stripped = text.strip().lower()
    return [stripped] if stripped else []


def score_text_match(
    query: str,
    *,
    filename: str = "",
    heading: str = "",
    content: str = "",
) -> float:
    """Rank candidate text by exact phrase and tokenized keyword coverage."""
    tokens = extract_search_tokens(query)
    if not tokens:
        return 0.0

    fn_low = filename.lower()
    hd_low = heading.lower()
    ct_low = content.lower()
    q = query.strip().lower()

    score = 0.0
    if q:
        if q in fn_low or q in hd_low:
            score += 4.0
        elif q in ct_low:
            score += 2.5

    matched_tokens = 0
    for token in tokens:
        matched_this = False
        if token in fn_low:
            score += 2.5
            matched_this = True
        if token in hd_low:
            score += 2.0
            matched_this = True
        if token in ct_low:
            score += 1.0
            matched_this = True
        if matched_this:
            matched_tokens += 1

    if matched_tokens == 0:
        return 0.0

    score += (matched_tokens / len(tokens)) * 2.0
    return score


def compute_text_shingles(text: str, *, k: int = 3) -> set[str]:
    """Build k-word shingles for CPU-only near-duplicate text comparison."""
    if len(text.strip()) < 40:
        return set()
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) < 8 or len(words) < k:
        return set()
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def text_jaccard_similarity(text_a: str, text_b: str, *, k: int = 3) -> float:
    """Return Jaccard similarity of word shingles between two text previews."""
    sa = compute_text_shingles(text_a, k=k)
    sb = compute_text_shingles(text_b, k=k)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def reciprocal_rank_fusion(
    ranked_lists: list[list[uuid.UUID]],
    *,
    k: int = 60,
) -> list[tuple[uuid.UUID, float]]:
    """Combine semantic and keyword rankings via Reciprocal Rank Fusion (RRF)."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in ranked_lists:
        for rank, item_id in enumerate(ranking, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
