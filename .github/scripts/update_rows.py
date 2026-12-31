"""Made-up rows for the update rehearsal, and a check that none is lost.

e2e.py runs this with the app's own Python. It is copied out of the checkout first, because the
old version has no such file: the app is imported from the folder it is run in.

    save <file>        write down the ids of every row in the tables the newer migrations touch
    check <file>       fail if one of them is gone
    check-copy <file> <dump>   the same, in the copy made before the update
    fill-old           rows the old version's screen does not make by itself
    fill-new           rows in what the update added, so that going back meets data
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from app.config import settings
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

OLD_TABLES = (  # in the old version already, and changed by a newer migration or feeding one
    "watched_roots",
    "storage_volumes",
    "assets",
    "projects",
    "categories",
    "smart_rules",
    "suggestions",
    "action_proposals",
    "audit_logs",
)


def engine_for(database: str | None = None):
    url = make_url(settings.database_url).set(drivername="postgresql+psycopg")
    return create_engine(url.set(database=database) if database else url)


def ids(database: str | None = None) -> dict[str, list[str]]:
    engine = engine_for(database)
    with engine.connect() as db:
        # A version far enough back does not have every one of them yet.
        there = set(inspect(db).get_table_names())
        found = {
            table: sorted(str(i) for i in db.scalars(text(f"SELECT id FROM {table}")))  # noqa: S608
            for table in OLD_TABLES
            if table in there
        }
    if left := [table for table in OLD_TABLES if table not in there]:
        print(f"Not in this version's database: {', '.join(left)}")
        if lost := {"assets", "watched_roots", "projects"} & set(left):
            raise SystemExit(f"These are in every version and are missing: {sorted(lost)}")
    engine.dispose()
    return found


def compare(wanted_file: str, found: dict[str, list[str]]) -> None:
    wanted = json.loads(Path(wanted_file).read_text(encoding="utf-8"))
    for table, before in wanted.items():
        print(f"{table}: {len(before)} before, {len(found[table])} now")
        if lost := set(before) - set(found[table]):
            raise SystemExit(f"{len(lost)} rows of {table} are gone.")


FILL_OLD = (
    "INSERT INTO storage_volumes (id, mount_point, label, kind, is_online, paused_root_ids, "
    "last_verify, created_at) VALUES (:a, 'X:\\made-up', 'made up', 'REMOVABLE', false, '[]', "
    "'{}', now())",
    "INSERT INTO suggestions (id, asset_id, target_type, target_id, confidence, method, "
    "created_at) SELECT :b, a.id, 'CATEGORY', c.id, 0.5, 'rule', now() "
    "FROM assets a, categories c LIMIT 1",
)

FILL_NEW = (
    "INSERT INTO saved_searches (id, name, query, filters, created_at) "
    "VALUES (:a, 'made up', 'planks', '{}', now())",
    "INSERT INTO conversations (id, title, private, created_at, updated_at) "
    "VALUES (:b, 'made up', false, now(), now())",
    "INSERT INTO conversation_turns (id, conversation_id, position, question, answer, "
    "model_used, method, citations, asset_ids, forgotten, created_at) "
    "VALUES (:c, :b, 1, 'q', 'a', 'none', 'passages', '[]', '[]', false, now())",
    "INSERT INTO file_maps (id, pc, written_at, imported_at, entries) "
    "VALUES (:d, 'made-up-pc', now(), now(), 1)",
    "INSERT INTO file_map_entries (map_id, folder, drive, path, name, size_bytes, private) "
    "VALUES (:d, 'f', 'D:', 'a.txt', 'a.txt', 1, false)",
    "UPDATE assets SET photo_facts = '{}'",
    "UPDATE projects SET folder_template = 'x', name_template = 'x', auto_limit = 0.9, "
    "auto_limit_declined = 1",
    "UPDATE smart_rules SET dismissed_at = now(), matched_files = 1, filed_there = 1",
    "UPDATE watched_roots SET drive_label = 'x', drive_serial = 'x'",
    "UPDATE storage_volumes SET serial = 'x'",
)


def statements_for(statements: tuple[str, ...], tables: set[str]) -> tuple[str, ...]:
    """Without the rows for a table this version does not have."""
    return tuple(
        one for one in statements if not one.startswith("INSERT") or one.split()[2] in tables
    )


def fill(statements: tuple[str, ...]) -> None:
    given = {name: uuid.uuid4() for name in "abcd"}
    engine = engine_for()
    with engine.begin() as db:
        for statement in statements_for(statements, set(inspect(db).get_table_names())):
            done = db.execute(text(statement), given)
            if not done.rowcount:
                raise SystemExit(f"No row was made or changed by: {statement}")
    engine.dispose()


def check_copy(wanted_file: str, dump: str) -> None:
    from app.services import local_runtime as runtime

    name = f"{runtime.RESTORE_CHECK_PREFIX}{uuid.uuid4().hex[:12]}"
    runtime.restore_dump_to_check_database(
        Path(dump), name, read=lambda database: compare(wanted_file, ids(database))
    )


def main(argv: list[str]) -> None:
    match argv:
        case ["save", path]:
            found = ids()
            if empty := [table for table, rows in found.items() if not rows]:
                raise SystemExit(f"No made-up data in: {empty}")
            Path(path).write_text(json.dumps(found), encoding="utf-8")
        case ["check", path]:
            compare(path, ids())
        case ["check-copy", path, dump]:
            check_copy(path, dump)
        case ["fill-old"]:
            fill(FILL_OLD)
        case ["fill-new"]:
            fill(FILL_NEW)
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
