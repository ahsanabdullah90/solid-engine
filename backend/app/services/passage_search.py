"""One search over the passages of the files, used by the Search screen and by chat.

A passage is found by its words (PostgreSQL full-text, ``app/db/words.py``), by its file's name
or by meaning (this computer's search model). The database ranks every match, so an old file is
never left out in favour of newer, weaker ones. Nothing here leaves the computer.

Files that are not there (missing, in quarantine, sealed or purged) are never returned. What
may be *sent* somewhere is not decided here: chat checks each passage before it sends it.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Boolean, Integer, case, cast, exists, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetChunk, AssetLink, LinkTargetType
from app.db.words import question_words
from app.services.read_result import NOT_THERE
from app.services.search_filters import meaning_order
from app.services.text_search import reciprocal_rank_fusion

Scope = tuple[LinkTargetType, uuid.UUID]

# In an answer's passages one file gets at most this many while other files have close ones.
PER_FILE = 3
CLOSE = 0.1  # of similarity: this near the best one is close
# By meaning one long file cannot take every candidate: past this many of one file, the search
# looks again without it, up to this many times.
FILE_CANDIDATES = 10
LOOKS = 4


class Filters(Protocol):
    """What narrows a search (type, date, folder, size): 7C makes these."""

    def conditions(self) -> list[Any]:
        """Conditions on ``Asset``; every query of the search takes them."""
        ...


@dataclass
class Passage:
    """A passage and why it was found: "words", "name" and/or "meaning"."""

    chunk: AssetChunk
    asset: Asset
    score: float
    reasons: tuple[str, ...]
    similarity: float | None = None  # of meaning (1 = the same), when found by meaning


@dataclass
class FileHit:
    """One file of a search, with its best passage (none when only the file's name matched)."""

    asset: Asset
    score: float
    reasons: tuple[str, ...]
    chunk: AssetChunk | None = None


def _visible(scope: Scope | None, filters: Filters | None) -> list[Any]:
    """The conditions every search keeps."""
    conditions: list[Any] = [Asset.status.notin_(NOT_THERE)]
    if filters is not None:
        conditions += filters.conditions()
    if scope is not None:
        linked = select(AssetLink.asset_id).where(
            AssetLink.target_type == scope[0], AssetLink.target_id == scope[1]
        )
        conditions.append(Asset.id.in_(linked))
    return conditions


def _narrows(scope: Scope | None, filters: Filters | None) -> bool:
    return scope is not None or bool(filters is not None and filters.conditions())


def _matches(column: Any, query: Any) -> Any:
    return column.op("@@", return_type=Boolean)(query)


def _count(conditions: list[Any]) -> Any:
    """How many of the question's words are there."""
    total: Any = cast(0, Integer)
    for condition in conditions:
        total = total + case((condition, 1), else_=0)
    return total


async def _passages_by_words(
    db: AsyncSession,
    words: list[str],
    *,
    limit: int,
    scope: Scope | None,
    per_file: int | None,
    filters: Filters | None,
) -> list[tuple[uuid.UUID, uuid.UUID, tuple[int, int, float], tuple[str, ...]]]:
    """(passage id, file id, rank key, reasons), best first. More question words rank higher."""
    any_word = func.se_search_query(" ".join(words))
    queries = [func.se_search_query(word) for word in words]
    # Two indexed searches: passages with the words, and passages of files whose name has them.
    found = union(
        select(AssetChunk.id).where(_matches(AssetChunk.words, any_word)),
        select(AssetChunk.id)
        .join(Asset, Asset.id == AssetChunk.asset_id)
        .where(_matches(Asset.name_words, any_word)),
    )
    ranked = (
        select(
            AssetChunk.id.label("chunk_id"),
            AssetChunk.asset_id.label("asset_id"),
            AssetChunk.chunk_index.label("chunk_index"),
            Asset.updated_at.label("updated_at"),
            _count(
                [or_(_matches(AssetChunk.words, q), _matches(Asset.name_words, q)) for q in queries]
            ).label("in_all"),
            _count([_matches(Asset.name_words, q) for q in queries]).label("in_name"),
            func.ts_rank(AssetChunk.words, any_word, 1).label("rank"),
            _matches(AssetChunk.words, any_word).label("in_passage"),
        )
        .join(Asset, Asset.id == AssetChunk.asset_id)
        .where(AssetChunk.id.in_(found), *_visible(scope, filters))
    ).subquery()
    order = (
        ranked.c.in_all.desc(),
        ranked.c.in_name.desc(),
        ranked.c.rank.desc(),
        ranked.c.updated_at.desc(),
        ranked.c.chunk_index,
        ranked.c.chunk_id,
    )
    numbered = select(
        ranked,
        func.row_number().over(partition_by=ranked.c.asset_id, order_by=order).label("in_file"),
    ).subquery()
    stmt = select(numbered).order_by(
        numbered.c.in_all.desc(),
        numbered.c.in_name.desc(),
        numbered.c.rank.desc(),
        numbered.c.updated_at.desc(),
        numbered.c.chunk_index,
        numbered.c.chunk_id,
    )
    if per_file is not None:
        stmt = stmt.where(numbered.c.in_file <= per_file)
    rows = (await db.execute(stmt.limit(limit))).all()
    return [
        (
            row.chunk_id,
            row.asset_id,
            (row.in_all, row.in_name, float(row.rank)),
            tuple(
                reason
                for reason, there in (("words", row.in_passage), ("name", row.in_name))
                if there
            ),
        )
        for row in rows
    ]


async def _passages_by_meaning(
    db: AsyncSession,
    vector: list[float],
    model: str,
    *,
    limit: int,
    scope: Scope | None,
    filters: Filters | None,
    leave_out: set[uuid.UUID] | None = None,
) -> list[tuple[uuid.UUID, uuid.UUID, float]]:
    """(passage id, file id, similarity), nearest first. Only the question's model's vectors."""
    distance = AssetChunk.embedding.cosine_distance(vector)
    stmt = (
        select(AssetChunk.id, AssetChunk.asset_id, distance.label("distance"))
        .join(Asset, Asset.id == AssetChunk.asset_id)
        .where(
            AssetChunk.embedding.is_not(None),
            AssetChunk.embedding_model == model,
            *_visible(scope, filters),
        )
    )
    if leave_out:
        stmt = stmt.where(AssetChunk.asset_id.notin_(leave_out))
    narrowed = stmt if _narrows(scope, filters) or leave_out else None
    stmt = stmt.order_by(await meaning_order(db, distance, narrowed, limit)).limit(limit)
    rows = (await db.execute(stmt)).all()
    return [(row.id, row.asset_id, 1.0 - float(row.distance)) for row in rows]


async def _passages_across_files(
    db: AsyncSession,
    vector: list[float],
    model: str,
    *,
    limit: int,
    per_file: int,
    scope: Scope | None,
    filters: Filters | None,
) -> list[tuple[uuid.UUID, uuid.UUID, float]]:
    """The nearest passages, at most ``per_file`` of one file, so other files get their turn."""
    found: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID, float]] = {}
    crowded: set[uuid.UUID] = set()
    for _look in range(LOOKS):
        rows = await _passages_by_meaning(
            db, vector, model, limit=limit, scope=scope, filters=filters, leave_out=crowded
        )
        taken: Counter[uuid.UUID] = Counter()
        for row in rows:
            taken[row[1]] += 1
            if taken[row[1]] <= per_file:
                found[row[0]] = row
        more = {file_id for file_id, count in taken.items() if count > per_file}
        if not more or len(rows) < limit:
            break
        crowded |= more
    return sorted(found.values(), key=lambda row: row[2], reverse=True)


async def _files_by_meaning(
    db: AsyncSession,
    vector: list[float],
    model: str,
    *,
    limit: int,
    scope: Scope | None,
    filters: Filters | None,
) -> list[uuid.UUID]:
    """Files whose own vector is nearest. A long file cannot take all these places."""
    stmt = select(Asset.id).where(
        Asset.embedding.is_not(None),
        Asset.embedding_model == model,
        *_visible(scope, filters),
    )
    distance = Asset.embedding.cosine_distance(vector)
    narrowed = stmt if _narrows(scope, filters) else None
    order = await meaning_order(db, distance, narrowed, limit)
    return list(await db.scalars(stmt.order_by(order).limit(limit)))


async def _first_passage_of(db: AsyncSession, files: list[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """File -> its first passage, for the files that have any."""
    if not files:
        return {}
    rows = await db.execute(
        select(AssetChunk.asset_id, AssetChunk.id)
        .where(AssetChunk.asset_id.in_(files))
        .distinct(AssetChunk.asset_id)
        .order_by(AssetChunk.asset_id, AssetChunk.chunk_index)
    )
    return {row.asset_id: row.id for row in rows}


async def _load(db: AsyncSession, chunk_ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
    if not chunk_ids:
        return {}
    rows = await db.execute(
        select(AssetChunk, Asset)
        .join(Asset, Asset.id == AssetChunk.asset_id)
        .where(AssetChunk.id.in_(chunk_ids))
    )
    return {chunk.id: (chunk, asset) for chunk, asset in rows.all()}


async def find_passages(
    db: AsyncSession,
    question: str,
    *,
    vector: list[float] | None = None,
    model: str | None = None,
    limit: int = 6,
    scope: Scope | None = None,
    filters: Filters | None = None,
) -> list[Passage]:
    """The best passages for a question, words and meaning merged (chat)."""
    words = question_words(question)
    by_words: list[Any] = []
    if words:
        # The best passages wherever they are, then the best few of each file.
        for per_file in (None, PER_FILE):
            have = {chunk_id for chunk_id, *_ in by_words}
            by_words += [
                row
                for row in await _passages_by_words(
                    db,
                    words,
                    limit=limit * 2,
                    scope=scope,
                    per_file=per_file,
                    filters=filters,
                )
                if row[0] not in have
            ]
    by_meaning: list[tuple[uuid.UUID, uuid.UUID, float]] = []
    if vector is not None and model:
        by_meaning = await _passages_across_files(
            db,
            vector,
            model,
            limit=limit * 10,
            per_file=max(limit, FILE_CANDIDATES),
            scope=scope,
            filters=filters,
        )
    reasons = {chunk_id: why for chunk_id, _asset, _key, why in by_words}
    similar = {chunk_id: similarity for chunk_id, _asset, similarity in by_meaning}
    for chunk_id in similar:
        reasons[chunk_id] = (*reasons.get(chunk_id, ()), "meaning")
    ranked = reciprocal_rank_fusion([list(similar), [chunk_id for chunk_id, *_ in by_words]])
    file_of = {row[0]: row[1] for row in [*by_words, *by_meaning]}
    ranked = _from_several_files(ranked, file_of, {chunk_id for chunk_id, *_ in by_words}, similar)[
        :limit
    ]
    rows = await _load(db, [chunk_id for chunk_id, _score in ranked])
    found: list[Passage] = []
    for chunk_id, score in ranked:
        if chunk_id in rows:
            chunk, asset = rows[chunk_id]
            found.append(Passage(chunk, asset, score, reasons[chunk_id], similar.get(chunk_id)))
    return found


def _from_several_files(
    ranked: list[tuple[uuid.UUID, float]],
    file_of: dict[uuid.UUID, uuid.UUID],
    by_words: set[uuid.UUID],
    similar: dict[uuid.UUID, float],
) -> list[tuple[uuid.UUID, float]]:
    """Close passages of several files first, at most PER_FILE of each; then more of the same
    files; then what is not close. One close file alone can still fill every place."""
    nearest = max(similar.values(), default=0.0)
    first: list[tuple[uuid.UUID, float]] = []
    more: list[tuple[uuid.UUID, float]] = []
    far: list[tuple[uuid.UUID, float]] = []
    taken: dict[uuid.UUID, int] = {}
    for chunk_id, score in ranked:
        if chunk_id not in by_words and similar[chunk_id] < nearest - CLOSE:
            far.append((chunk_id, score))
            continue
        file_id = file_of[chunk_id]
        taken[file_id] = taken.get(file_id, 0) + 1
        (first if taken[file_id] <= PER_FILE else more).append((chunk_id, score))
    return first + more + far


async def _files_without_passages(
    db: AsyncSession,
    words: list[str],
    *,
    limit: int,
    scope: Scope | None,
    filters: Filters | None,
) -> list[tuple[uuid.UUID, tuple[int, int, float]]]:
    """Files with no passages (pictures, files only listed), found by name."""
    if not words:
        return []
    none_read = ~exists().where(AssetChunk.asset_id == Asset.id)
    any_word = func.se_search_query(" ".join(words))
    in_name = _count(
        [_matches(Asset.name_words, func.se_search_query(word)) for word in words]
    ).label("in_name")
    rank = func.ts_rank(Asset.name_words, any_word, 1).label("rank")
    stmt = (
        select(Asset.id, in_name, rank)
        .where(_matches(Asset.name_words, any_word), none_read, *_visible(scope, filters))
        .order_by(in_name.desc(), rank.desc(), Asset.updated_at.desc())
        .limit(limit)
    )
    return [
        (row.id, (row.in_name, row.in_name, float(row.rank)))
        for row in (await db.execute(stmt)).all()
    ]


async def find_files(
    db: AsyncSession,
    question: str,
    *,
    vector: list[float] | None = None,
    model: str | None = None,
    limit: int = 20,
    scope: Scope | None = None,
    filters: Filters | None = None,
) -> list[FileHit]:
    """The best files for a question, each with its best passage (the Search screen)."""
    words = question_words(question)
    wide = limit * 2
    by_words = (
        await _passages_by_words(db, words, limit=wide, scope=scope, per_file=1, filters=filters)
        if words
        else []
    )
    by_meaning = (
        await _passages_across_files(
            db,
            vector,
            model,
            limit=wide * 4,
            per_file=FILE_CANDIDATES,
            scope=scope,
            filters=filters,
        )
        if vector is not None and model
        else []
    )
    names = await _files_without_passages(db, words, limit=wide, scope=scope, filters=filters)
    meant = (
        await _files_by_meaning(db, vector, model, limit=wide, scope=scope, filters=filters)
        if vector is not None and model
        else []
    )

    best: dict[uuid.UUID, uuid.UUID] = {}  # file -> the passage shown
    reasons: dict[uuid.UUID, tuple[str, ...]] = {}
    for chunk_id, asset_id, _key, why in by_words:
        best[asset_id], reasons[asset_id] = chunk_id, why
    for asset_id, _key in names:
        reasons[asset_id] = ("name",)
    word_order = [
        asset_id
        for asset_id, _key in sorted(
            [(asset_id, key) for _c, asset_id, key, _why in by_words] + names,
            key=lambda pair: pair[1],
            reverse=True,
        )
    ]
    by_nearness: list[uuid.UUID] = []
    nearest: list[tuple[uuid.UUID | None, uuid.UUID]] = [(c, a) for c, a, _s in by_meaning]
    nearest += [(None, asset_id) for asset_id in meant]
    for near_chunk, asset_id in nearest:
        if asset_id in by_nearness:
            continue
        by_nearness.append(asset_id)
        if near_chunk is not None:
            best.setdefault(asset_id, near_chunk)
        reasons[asset_id] = (*reasons.get(asset_id, ()), "meaning")

    ranked = reciprocal_rank_fusion([by_nearness[:wide], word_order])[:limit]
    if not ranked:
        return []
    ids = [asset_id for asset_id, _score in ranked]
    # A file found only by its own vector shows how it begins.
    for asset_id, chunk_id in (
        await _first_passage_of(db, [i for i in ids if i not in best])
    ).items():
        best[asset_id] = chunk_id
    assets = {a.id: a for a in await db.scalars(select(Asset).where(Asset.id.in_(ids)))}
    chunks = await _load(db, [best[i] for i in ids if i in best])
    return [
        FileHit(
            asset=assets[asset_id],
            score=round(score, 5),
            reasons=reasons[asset_id],
            chunk=chunks[best[asset_id]][0] if asset_id in best else None,
        )
        for asset_id, score in ranked
        if asset_id in assets
    ]
