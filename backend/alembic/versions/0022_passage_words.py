"""Words of passages and file names, for full-text search

Revision ID: 0022_passage_words
Revises: 0021_read_results
Create Date: 2026-12-30 09:30:00
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import text

from alembic import op
from app.db.words import NotEnoughRoom

revision: str = "0022_passage_words"
down_revision: str | None = "0021_read_results"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# A copy of app/db/words.py as it was: a later change there needs a new migration that also
# rebuilds the columns (tests/test_passage_words.py holds the two together).
WORDS_FUNCTION = r"""
CREATE OR REPLACE FUNCTION se_search_words(t text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT translate(coalesce(t, ''), E'\u0643\u064a\u0649\u0647\u06c3\u0623\u0625\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u0021\u0022\u0023\u0024\u0025\u0026\u0027\u0028\u0029\u002a\u002b\u002c\u002d\u002e\u002f\u003a\u003b\u003c\u003d\u003e\u003f\u0040\u005b\u005c\u005d\u005e\u005f\u0060\u007b\u007c\u007d\u007e\u00a0\u00ab\u00bb\u060c\u061b\u061f\u066a\u066b\u066c\u06d4\u2010\u2011\u2012\u2013\u2014\u2015\u2018\u2019\u201c\u201d\u2022\u2026\u064b\u064c\u064d\u064e\u064f\u0650\u0651\u0652\u0653\u0654\u0655\u0656\u0657\u0658\u0659\u065a\u065b\u065c\u065d\u065e\u065f\u0670\u0640\u00ad\u200c\u200d\u200e\u200f\ufeff', E'\u06a9\u06cc\u06cc\u06c1\u06c1\u0627\u0627\u0030\u0031\u0032\u0033\u0034\u0035\u0036\u0037\u0038\u0039\u0030\u0031\u0032\u0033\u0034\u0035\u0036\u0037\u0038\u0039\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020\u0020')
$$
"""

QUERY_FUNCTION = r"""
CREATE OR REPLACE FUNCTION se_search_query(q text) RETURNS tsquery
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT to_tsquery('simple'::regconfig, coalesce(string_agg(
        '''' || w || '''' || CASE WHEN length(w) >= 3 THEN ':*' ELSE '' END, ' | '), ''))
    FROM regexp_split_to_table(public.se_search_words(q), '\s+') AS w
    WHERE w <> ''
$$
"""


def _check_room(bind) -> None:
    """Both tables are written anew, so say before anything changes when that cannot fit."""
    passages, needed = bind.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM asset_chunks), 3 * "
            "(pg_total_relation_size('asset_chunks') + pg_total_relation_size('assets'))"
        )
    ).one()
    if passages:
        print(
            "This update prepares the words of every file for search. It takes longer than "
            "most: some minutes on a slow computer. Do not switch the computer off.",
            flush=True,
        )
    # Only a database on this computer, asked by a user who may know where it is.
    if not bind.execute(text("SELECT pg_has_role('pg_read_all_settings', 'MEMBER')")).scalar():
        return
    folder = Path(bind.execute(text("SELECT current_setting('data_directory')")).scalar())
    if not folder.is_dir():
        return
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise NotEnoughRoom(
            f"Not enough free space to update the database: about {needed // 1024**2 + 1} MB is "
            f"needed on the drive of {folder}, {free // 1024**2} MB is free. Nothing was changed. "
            "Make room and start the app again."
        )


def upgrade() -> None:
    _check_room(op.get_bind())
    op.execute(WORDS_FUNCTION)
    op.execute(QUERY_FUNCTION)
    for table, column, expression in (
        (
            "asset_chunks",
            "words",
            "to_tsvector('simple'::regconfig, "
            "se_search_words(coalesce(heading, '') || ' ' || content))",
        ),
        ("assets", "name_words", "to_tsvector('simple'::regconfig, se_search_words(filename))"),
    ):
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} tsvector "
            f"GENERATED ALWAYS AS ({expression}) STORED"
        )
        op.create_index(f"ix_{table}_{column}", table, [column], postgresql_using="gin")


def downgrade() -> None:
    op.drop_column("assets", "name_words")  # its index goes with it
    op.drop_column("asset_chunks", "words")
    op.execute("DROP FUNCTION se_search_query(text)")
    op.execute("DROP FUNCTION se_search_words(text)")
