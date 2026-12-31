"""A large made-up library for timing the app: invented files, passages and history.

Only ever written into a database whose name contains `test`. Paths point nowhere; no file is
made on disk.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# Words made of syllables, so that a search word is in some passages and not in all of them.
_SETUP = """
create temp table words as
select row_number() over () as n, a || b || c as word
from unnest(array['ka','lo','mi','ren','su','ta','ve','no','pi','du','sha','el','or','an','ti','ma']) a,
     unnest(array['ba','de','fi','go','hu','ja','ke','li','mo','nu','ra','se','to','va','wi','za']) b,
     unnest(array['n','r','s','t','l','m','k','d']) c
"""
# Skewed as real text is: a few words are very common, most are rare.
_TEXT = """
create function pg_temp.text_of(seed bigint, size int) returns text language sql stable as $$
  select string_agg(w.word, ' ') from generate_series(1, size) g
  join words w on w.n = 1 + floor(2047 * power(
    ((hashint8(seed * 1000 + g)::bigint + 2147483648) % 100000) / 100000.0, 3))::int
$$
"""
_VECTOR = """
create function pg_temp.vector_of(seed bigint) returns vector language sql volatile as $$
  select array_agg(random() - 0.5 + seed * 0)::vector from generate_series(1, 1024)
$$
"""

_DATA = [
    """insert into watched_roots(id, name, root_path, local_only, is_project_container,
         ignore_globs, enabled, use_polling, poll_interval_seconds, processing_level,
         folder_levels, created_at)
       select md5('r' || g)::uuid, 'Folder ' || g, :base || '/r' || g, g % 2 = 0, false, '[]',
         true, false, 10, 'full', '{}', now() - interval '400 days'
       from generate_series(0, 19) g""",
    """insert into projects(id, name, slug, status, keywords, created_at, updated_at,
         canonical_folder)
       select md5('p' || g)::uuid, 'Project ' || g, 'project-' || g, 'ACTIVE', '["plan"]',
         now() - interval '300 days', now(), :base || '/r' || (g % 20) || '/p' || g
       from generate_series(0, 199) g""",
    """insert into assets(id, root_id, full_path, filename, ext, mime_type, size_bytes, sha256,
         fast_hash, summary, extracted_text_preview, text_source, tags, status, embedding,
         embedding_model, file_modified_at, last_seen_at, created_at, updated_at)
       select md5('a' || g)::uuid, md5('r' || (g % 20))::uuid,
         :base || '/r' || (g % 20) || '/d' || (g % 500) || '/file ' || g || '.pdf',
         'file ' || g || '.pdf', '.pdf', 'application/pdf', 1000 + g * 13,
         md5('s' || (case when g % 25 = 0 then g - 1 else g end)) || md5('t'), md5('f' || g),
         pg_temp.text_of(g, 20), pg_temp.text_of(g + 1, 80), 'file', '[]',
         (case when g % 10 = 0 then 'INBOX' when g % 3 = 0 then 'LINKED'
               when g % 97 = 0 then 'MISSING' else 'INDEXED' end)::assetstatus,
         pg_temp.vector_of(g), :model, now() - (g % 700) * interval '1 day', now(),
         now() - (g % 365) * interval '1 day', now() - (g % 365) * interval '1 day'
       from generate_series(1, :files) g""",
    """insert into asset_chunks(id, asset_id, chunk_index, page_number, content, embedding,
         embedding_model, created_at)
       select md5('c' || g || '-' || k)::uuid, md5('a' || g)::uuid, k, k + 1,
         pg_temp.text_of(g * 2 + k, 120), pg_temp.vector_of(g + k), :model, now()
       from generate_series(1, :files) g, generate_series(0, 1) k""",
    """insert into asset_links(id, asset_id, target_type, target_id, confidence, source,
         verified_by_user, created_at)
       select md5('l' || g)::uuid, md5('a' || g)::uuid, 'PROJECT', md5('p' || (g % 200))::uuid,
         0.9, 'USER', g % 2 = 0, now() - (g % 90) * interval '1 day'
       from generate_series(1, :files, 2) g""",
    """insert into action_proposals(id, asset_id, action_type, payload, status, created_at,
         reason)
       select md5('q' || g)::uuid, md5('a' || g)::uuid, 'MOVE',
         jsonb_build_object('destination', :base || '/r1/p/file ' || g || '.pdf'),
         (case when g % 5 = 0 then 'PROPOSED' else 'EXECUTED' end)::proposalstatus,
         now() - g * interval '1 minute', 'made up'
       from generate_series(1, :files / 20) g""",
    """insert into duplicate_groups(id, match_type, similarity_score, canonical_asset_id,
         status, created_at)
       select md5('g' || g)::uuid, 'EXACT', 1.0, md5('a' || (g * 25 - 1))::uuid,
         (case when g % 4 = 0 then 'RESOLVED' else 'OPEN' end)::duplicategroupstatus,
         now() - g * interval '1 minute'
       from generate_series(1, :files / 25) g""",
    """insert into duplicate_members(id, group_id, asset_id, canonical_score)
       select md5('m' || g || '-' || k)::uuid, md5('g' || g)::uuid,
         md5('a' || (g * 25 - k))::uuid, k
       from generate_series(1, :files / 25) g, generate_series(0, 1) k""",
    """insert into audit_logs(id, action_type, dest_path, details, reversible, created_at)
       select md5('b' || g)::uuid, 'BACKUP_SNAPSHOT', :base || '/backup/pc',
         jsonb_build_object('status', 'ok',
           'projects', (select jsonb_object_agg('Folder ' || f, jsonb_build_object(
               'status', 'ok', 'dest', :base || '/backup/pc/Folder ' || f))
             from generate_series(0, 19) f),
           'database', jsonb_build_object('status', 'ok', 'sha256', md5('d' || g),
             'size_bytes', 900000000),
           'method', jsonb_build_object('method', 'robocopy')),
         false, now() - (2000 - g) * interval '12 hours'
       from generate_series(1, 2000) g""",
    """insert into audit_logs(id, action_type, source_path, dest_path, details, reversible,
         created_at)
       select md5('u' || g)::uuid, 'MOVE', :base || '/r1/a' || g, :base || '/r1/b' || g, '{}',
         true, now() - g * interval '5 minutes'
       from generate_series(1, :files / 2) g""",
    """insert into activity_events(id, at, actor, action, result, duration_ms, quiet, count,
         target_kind, target_id)
       select md5('e' || g)::uuid, now() - g * interval '1 minute', 'user',
         'POST /api/assets/{asset_id}', 'ok', 12, g % 3 = 0, 1, 'asset', md5('a' || g)
       from generate_series(1, :files) g""",
]
_VECTOR_INDEXES = {
    "ix_assets_embedding_hnsw": "assets",
    "ix_asset_chunks_embedding_hnsw": "asset_chunks",
}
MODEL = "BAAI/bge-m3"


async def fill(conn: AsyncConnection, files: int, base: str) -> None:
    """Fill an empty database with tables already made. `base` is where the paths pretend to be."""
    name = (await conn.execute(text("select current_database()"))).scalar_one()
    if "test" not in name:
        raise RuntimeError(f"Made-up data goes only into a test database, not {name!r}.")
    # The search indexes are built once at the end: row by row is many times slower.
    for index in _VECTOR_INDEXES:
        await conn.execute(text(f"drop index {index}"))
    for statement in (_SETUP, _TEXT, _VECTOR):
        await conn.exec_driver_sql(statement)
    for statement in _DATA:
        clause = text(statement)
        values = {"base": base, "files": files, "model": MODEL}
        await conn.execute(clause, {k: v for k, v in values.items() if f":{k}" in statement})
    await conn.execute(text("set local maintenance_work_mem = '512MB'"))
    for index, table in _VECTOR_INDEXES.items():
        await conn.execute(
            text(
                f"create index {index} on {table} using hnsw (embedding vector_cosine_ops) "
                "with (m = 16, ef_construction = 64)"
            )
        )
    await conn.execute(text("analyze"))
