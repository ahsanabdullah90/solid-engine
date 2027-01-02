"""Go back after an update, on an install made from a clone (`scripts/go_back.py` asks the person).

The copy made before the update is restored beside the live database, made at least as strict as
the live one, and only then swapped in. The newer database is kept under its own name. No file is
moved: what was moved since the copy is listed.

The older database must not undo what the person has decided since:

- private, switched off, lower reading level, ignored: the stricter of the two is kept;
- a private folder or category added since is carried into it, the folder switched off, and so
  is every file's link to a private category;
- every file that is private today has a record at the place it lies in today, in a private
  folder, so that the older program knows it there;
- the backup place and the backup schedules stay as they are now;
- every waiting or approved proposal and unfinished list of moves is withdrawn, cloud sends too,
  and "keep this file on this computer" answers are carried over;
- the record of file moves, of what left the PC, of cloud spend and of the vault is carried over;
- what was read from a file sealed or purged since is removed again;
- everything is paused and approvals are manual until the person says otherwise.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.services import update_restore
from app.services.database_copy import update_copies
from app.services.hashing import compute_sha256
from app.services.local_runtime import data_root, db_params
from app.services.privacy import every_private_file, folder_forms, is_name_sensitive, lies_in
from app.services.update_restore import UpdateRestoreError

# What the person made, by table: named when rows would be gone.
_COUNTED = {
    "assets": "files",
    "projects": "projects",
    "categories": "categories",
    "smart_rules": "rules",
    "saved_searches": "saved searches",
    "conversations": "chats",
    "file_maps": "maps of other computers",
}
# What can have been removed on purpose since the copy, and can be removed again by id.
_REMOVABLE = ("conversations", "saved_searches", "file_maps", "smart_rules")
# As modules/backups/runner.py: the number kept when none was chosen.
_KEEP_COPIES_DEFAULT = 14
# The backup place, this computer's folder in it, and the restore drill's state.
_BACKUP_SETTINGS = (
    "backup_target_dir",
    "backup_place_mark",
    "backup_install",
    "restore_drill",
)
_LEVELS = ("skip", "list", "read", "full")  # strictest first (services/workload.py)
_NOT_MOVES = ("RESTORE_TEST", "BACKUP", "RESTIC", "MODULE", "SETTINGS", "VOLUME", "GIT")
# Read out of a file; none of it may come back for a file sealed or purged since.
_FROM_THE_FILE = (
    "thumbnail_path",
    "summary",
    "extracted_text_preview",
    "embedding",
    "embedding_model",
    "text_source",
    "text_sha256",
    "photo_facts",
    "reader_version",
    "read_sha256",
)

Db = psycopg.Connection[dict[str, Any]]  # every row is read by its column names


@dataclass
class Report:
    copy_date: datetime
    revision: str
    gone: dict[str, int] = field(default_factory=dict)
    moves: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)  # records of what left, with no table to go to
    removed: dict[str, list[Any]] = field(default_factory=dict)
    sealed: list[Any] = field(default_factory=list)
    private: set[Any] = field(default_factory=set)  # the files that are private today
    recorded: int = 0  # of them, those the older database has to be told about

    def lines(self) -> list[str]:
        out = [
            f"The copy is from {self.copy_date:%Y-%m-%d %H:%M} UTC (database version "
            f"{self.revision}).",
            "Added since then and gone from the older database (changes to older rows are "
            "not counted):",
        ]
        out += [f"  {count} {name}" for name, count in self.gone.items()] or ["  nothing"]
        out.append(f"Files moved, set aside, sealed or uploaded since: {len(self.moves)}.")
        if self.recorded:
            out.append(
                f"Private files that get a private record where they lie today: {self.recorded}."
            )
        out.append(f"Restrictions that cannot be carried over: {len(self.unmatched)}.")
        out += [f"  {line}" for line in self.unmatched]
        if self.kept:
            out.append("Kept as it is now, not as in the copy:")
            out += [f"  {line}" for line in self.kept]
        for table, ids in self.removed.items():
            out.append(f"Removed by you since and back in the copy: {len(ids)} {_COUNTED[table]}.")
        if self.sealed:
            out.append(
                f"Files sealed or purged since: {len(self.sealed)}. What was read from them is "
                "removed from the older database again."
            )
        return out


@dataclass(frozen=True)
class Outcome:
    kept: str
    list_file: Path
    removed_again: bool
    revision: str  # of the database now in use


def newest_copy() -> Path:
    copies = update_copies()
    if not copies:
        raise UpdateRestoreError("There is no copy from before an update on this computer.")
    return copies[0]


def go_back(confirm: Callable[[Report, Path], bool], again: Callable[[Report], bool]) -> Outcome:
    """Show what would be lost, and switch only on a yes. Nothing is dropped or moved."""
    with update_restore._plain_errors("Going back"):
        dump = newest_copy()
        _require_whole(dump)
        live = str(db_params()["database"])
        update_restore._require_room(data_root(), update_restore._database_bytes(live))
        made = datetime.fromtimestamp(dump.stat().st_mtime, UTC)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        kept = f"{live[:30]}_newer_{stamp}"
        with update_restore._restored(dump, live) as name:
            revision = update_restore._contents(name)[0]
            current = update_restore._contents(live)[0]
            if revision == current:
                raise UpdateRestoreError(
                    "The newest copy has the same database version as this one: there is no "
                    "update to go back from."
                )
            with _open(live) as new, _open(name) as old:
                _require_own_computer(new, made)
                report = _look(new, old, made, revision)
                old.rollback()
                report.private = _private_today(live)
                _carry_folders(new, old)  # tried and undone, to count before asking
                report.recorded, failed = _carry_files(new, old, report.private)
                old.rollback()
                if failed:
                    report.unmatched.append(
                        f"Private files that no private folder could take: {failed}. Their "
                        "folder becomes private."
                    )
                list_file = _write_list(report, stamp)
                if not confirm(report, list_file):
                    raise UpdateRestoreError("Nothing was changed.")
                remove = bool(report.removed) and again(report)
                _carry(new, old, report)
                if remove:
                    for table, ids in report.removed.items():
                        _delete(old, table, ids)
                old.commit()
            update_restore._swap(live, name, kept)
        return Outcome(kept, list_file, remove, revision)


def _require_whole(dump: Path) -> None:
    try:
        recorded = dump.with_suffix(".dump.sha256").read_text(encoding="utf-8").split()[0]
    except (OSError, IndexError, ValueError) as exc:
        raise UpdateRestoreError("The copy has no checksum file, so it is not used.") from exc
    if str(compute_sha256(dump)) != recorded:
        raise UpdateRestoreError("The copy is damaged: it is not the file that was made.")


def _open(database: str) -> Db:
    conn = cast(Db, update_restore._connect(database, autocommit=False))
    conn.row_factory = dict_row
    return conn


def _require_own_computer(new: Db, made: datetime) -> None:
    loaded = new.execute(
        "SELECT 1 FROM audit_logs WHERE action_type = 'LOADED_ON_NEW_COMPUTER' "
        "AND created_at > %s LIMIT 1",
        (made,),
    ).fetchone()
    if loaded:
        raise UpdateRestoreError(
            "This computer was loaded from another one after the copy was made. The copy belongs "
            "to what was here before."
        )


# Reading both databases


def _columns(conn: Db, table: str) -> set[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    return {row["column_name"] for row in rows}


def _rows(conn: Db, table: str) -> list[dict[str, Any]]:
    if not _columns(conn, table):
        return []  # a table the older version does not have
    return conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))).fetchall()


def _ids(conn: Db, table: str) -> set[Any]:
    if not _columns(conn, table):
        return set()
    query = sql.SQL("SELECT id FROM {}").format(sql.Identifier(table))
    return {row["id"] for row in conn.execute(query)}


def _look(new: Db, old: Db, made: datetime, revision: str) -> Report:
    report = Report(made, revision)
    for table, name in _COUNTED.items():
        now, then = _ids(new, table), _ids(old, table)
        if now - then:
            report.gone[name] = len(now - then)
        if table in _REMOVABLE and then - now:
            report.removed[table] = sorted(then - now)
    since = new.execute(
        "SELECT action_type, source_path, dest_path, created_at FROM audit_logs "
        "WHERE created_at > %s AND source_path IS NOT NULL ORDER BY created_at",
        (made,),
    ).fetchall()
    report.moves = [
        f"{row['created_at']:%Y-%m-%d %H:%M} {row['action_type']}: "
        f"{row['source_path']} -> {row['dest_path'] or ''}"
        for row in since
        if not row["action_type"].startswith(_NOT_MOVES)
    ]
    report.sealed = [
        row["id"]
        for row in new.execute("SELECT id FROM assets WHERE status::text = 'ARCHIVED'")
        if old.execute(
            "SELECT 1 FROM assets WHERE id = %s AND status::text <> 'ARCHIVED'", (row["id"],)
        ).fetchone()
    ]
    report.unmatched = _unmatched(new, old)
    report.kept = _kept(new, old)
    if not _columns(old, "sent_records"):
        report.sent = [
            f"{row['created_at']:%Y-%m-%d %H:%M} {row['service']} "
            f"({row['purpose']}): {', '.join(row['file_names'])}"
            for row in sorted(_rows(new, "sent_records"), key=lambda r: r["created_at"])
        ]
        if report.sent:
            report.gone["records of what left this computer"] = len(report.sent)
    return report


def _category_paths(conn: Db) -> dict[Any, tuple[str, ...]]:
    """Each category as the names from the top down to its own: the same in both databases."""
    rows = {row["id"]: row for row in _rows(conn, "categories")}

    def path(key: Any) -> tuple[str, ...]:
        names: list[str] = []
        seen: set[Any] = set()
        while key in rows and key not in seen:
            seen.add(key)
            names.append(rows[key]["name"])
            key = rows[key].get("parent_id")
        return tuple(reversed(names))

    return {key: path(key) for key in rows}


def _private_categories(conn: Db) -> set[Any]:
    """As `services/privacy.py`: a category is private when it, or one above it, is marked so or
    reads like it."""
    rows = {row["id"]: row for row in _rows(conn, "categories")}

    def private(key: Any) -> bool:
        seen: set[Any] = set()
        while key in rows and key not in seen:
            seen.add(key)
            row = rows[key]
            if row["is_sensitive"] or is_name_sensitive(
                f"{row['name']}\n{row.get('description') or ''}"
            ):
                return True
            key = row.get("parent_id")
        return False

    return {key for key in rows if private(key)}


def _in_older(new: Db, old: Db) -> dict[Any, Any]:
    """Each category of today that the older database has, and its id there: by id, so one that
    was renamed is still itself, and only then by its names."""
    by_path = {path: key for key, path in _category_paths(old).items()}
    have = set(by_path.values()) | _ids(old, "categories")
    return {
        key: key if key in have else by_path[path]
        for key, path in _category_paths(new).items()
        if key in have or path in by_path
    }


def _private_links(new: Db) -> list[dict[str, Any]]:
    private = _private_categories(new)
    return [
        row
        for row in _rows(new, "asset_links")
        if row["target_type"] == "CATEGORY" and row["target_id"] in private
    ]


def _newer_folders(new: Db, old: Db) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """Each older folder with the same folder today: by id, so one that moved is still itself,
    and only then by path."""
    now = _rows(new, "watched_roots")
    by_id = {row["id"]: row for row in now}
    by_path = {row["root_path"]: row for row in now}
    return [
        (root, by_id.get(root["id"]) or by_path.get(root["root_path"]))
        for root in _rows(old, "watched_roots")
    ]


def _unmatched(new: Db, old: Db) -> list[str]:
    out = []
    pairs = _newer_folders(new, old)
    matched = {newer["id"] for _, newer in pairs if newer is not None}
    out += [
        f"Folder added since, not watched after going back: {row['root_path']}"
        for row in _rows(new, "watched_roots")
        if row["id"] not in matched and not row["local_only"]
    ]
    for root, newer in pairs:
        if newer is not None:
            continue
        counted = old.execute(
            "SELECT count(*) AS n FROM assets WHERE root_id = %s "
            "AND extracted_text_preview IS NOT NULL",
            (root["id"],),
        ).fetchone()
        assert counted is not None  # count(*) always gives one row
        out.append(
            f"Folder you stopped watching since, comes back switched off and private, with the "
            f"text of {counted['n']} files ('Remove' in the app takes it out again): "
            f"{root['root_path']}"
        )
    files = _ids(old, "assets")
    kept = sum(1 for row in _kept_local(new) if row["asset_id"] not in files)
    if kept:
        out.append(f'"Keep on this computer" answers for files added since: {kept}')
    return out


def _added_private_folders(new: Db, old: Db) -> list[dict[str, Any]]:
    matched = {newer["id"] for _, newer in _newer_folders(new, old) if newer is not None}
    return [
        row for row in _rows(new, "watched_roots") if row["id"] not in matched and row["local_only"]
    ]


def _holding(new: Db, old: Db) -> list[dict[str, Any]]:
    """Open folders of the copy that hold a private folder added since. The program gone back
    to may look only at the folder a file is recorded in."""
    inner = [row["root_path"] for row in _added_private_folders(new, old)]
    return [
        root
        for root, newer in _newer_folders(new, old)
        if not (root["local_only"] or (newer is not None and newer["local_only"]))
        and any(lies_in(path, folder_forms([root["root_path"]])) for path in inner)
    ]


def _schedules(conn: Db) -> set[tuple[Any, ...]]:
    columns = ("id", "name", "kind", "cadence", "hour", "minute", "weekday", "enabled")
    return {tuple(str(row.get(c)) for c in columns) for row in _rows(conn, "backup_schedules")}


def _kept(new: Db, old: Db) -> list[str]:
    out = [
        f"Private folder added since, switched off, so its files stay private: {row['root_path']}"
        for row in _added_private_folders(new, old)
    ]
    out += [
        f"Folder that holds one of them, private now too: {root['root_path']}"
        for root in _holding(new, old)
    ]
    older = _in_older(new, old)
    paths = _category_paths(new)
    out += [
        f"Private category added since: {' / '.join(paths[key])}"
        for key in sorted(_private_categories(new), key=lambda k: paths[k])
        if key not in older
    ]
    if _setting(new, "backup_target_dir") != _setting(old, "backup_target_dir"):
        out.append("The backup place you use now.")
    if _schedules(new) != _schedules(old):
        out.append("The backup schedules you have now.")
    return out


def _kept_local(conn: Db) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM action_proposals "
        "WHERE action_type::text = 'CLOUD_SEND' AND status::text = 'REJECTED'"
    ).fetchall()


def _write_list(report: Report, stamp: str) -> Path:
    """It holds private names: in the data folder only, never in a log."""
    path = data_root() / f"going-back-{stamp}.txt"
    lines = [*report.lines(), "", *report.moves]
    if report.sent:
        lines += ["", "What left this computer:", *report.sent]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# Writing into the restored copy


def _insert(old: Db, table: str, rows: Iterable[dict[str, Any]]) -> None:
    """Rows of the newer database, in the columns the older one has too."""
    rows = list(rows)
    if not rows:
        return
    columns = sorted(_columns(old, table) & set(rows[0]))
    if not columns:
        return
    types = {
        row["column_name"]: row["data_type"]
        for row in old.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        )
    }
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() * len(columns)),
    )
    for row in rows:
        old.execute(
            query,
            [
                Jsonb(row[c]) if types[c] == "jsonb" and row[c] is not None else row[c]
                for c in columns
            ],
        )


def _update(conn: Db, table: str, key: Any, values: dict[str, Any]) -> None:
    columns = _columns(conn, table)
    values = {c: v for c, v in values.items() if c in columns}
    if not values:
        return
    query = sql.SQL("UPDATE {} SET {} WHERE id = %s").format(
        sql.Identifier(table),
        sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in values),
    )
    conn.execute(query, [*values.values(), key])


def _delete(conn: Db, table: str, ids: list[Any]) -> None:
    query = sql.SQL("DELETE FROM {} WHERE id = ANY(%s)").format(sql.Identifier(table))
    conn.execute(query, (ids,))


def _setting(conn: Db, key: str) -> Any:
    row = conn.execute("SELECT value FROM app_settings WHERE key = %s", (key,)).fetchone()
    return None if row is None else row["value"]


def _set(conn: Db, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (%s, %s, now()) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        (key, Jsonb(value)),
    )


def _carry(new: Db, old: Db, report: Report) -> None:
    _carry_folders(new, old)
    _carry_files(new, old, report.private)
    _carry_private(new, old)
    _withdraw(new, old)
    _carry_records(new, old, report.copy_date)
    _forget(old, report.sealed)
    _carry_settings(new, old)


def _level(root: dict[str, Any], folder: str) -> str:
    """The reading level that holds for a subfolder: its own, its nearest parent's, the root's."""
    levels = root.get("folder_levels") or {}
    parts = folder.split("/")
    for end in range(len(parts), 0, -1):
        if (found := levels.get("/".join(parts[:end]))) is not None:
            return found
    return root.get("processing_level") or "full"


def _stricter(first: str, second: str) -> str:
    return min(first, second, key=_LEVELS.index)


def _carry_folders(new: Db, old: Db) -> None:
    """The stricter of the two for every folder, and all of them paused."""
    paused_then = set(_setting(old, "watcher_global_pause") or [])
    paused_now = set(_setting(new, "watcher_global_pause") or [])
    resume = []
    for root, newer in _newer_folders(new, old):
        if newer is None:  # no longer watched: it stays switched off, and private
            _update(old, "watched_roots", root["id"], {"enabled": False, "local_only": True})
            continue
        was_on = root["enabled"] or str(root["id"]) in paused_then
        is_on = newer["enabled"] or str(newer["id"]) in paused_now
        if was_on and is_on:
            resume.append(str(root["id"]))
        folders = set(root.get("folder_levels") or {}) | set(newer.get("folder_levels") or {})
        _update(
            old,
            "watched_roots",
            root["id"],
            {
                "enabled": False,
                "local_only": root["local_only"] or newer["local_only"],
                "ignore_globs": Jsonb(sorted({*root["ignore_globs"], *newer["ignore_globs"]})),
                "processing_level": _stricter(
                    root.get("processing_level") or "full",
                    newer.get("processing_level") or "full",
                ),
                "folder_levels": Jsonb(
                    {f: _stricter(_level(root, f), _level(newer, f)) for f in sorted(folders)}
                ),
            },
        )
    _set(old, "watcher_global_pause", resume)
    for root in _holding(new, old):
        _update(old, "watched_roots", root["id"], {"local_only": True})
    for row in _added_private_folders(new, old):
        there = old.execute(
            "SELECT id FROM watched_roots WHERE root_path = %s", (row["root_path"],)
        ).fetchone()
        if there:  # another folder of the copy has this path: it is private now
            _update(old, "watched_roots", there["id"], {"enabled": False, "local_only": True})
        else:
            _insert(old, "watched_roots", [{**row, "enabled": False, "is_intake": False}])


def _private_today(database: str) -> set[Any]:
    """Asked of the newer database with the app's own rules."""

    async def ask() -> set[Any]:
        url = make_url(settings.database_url).set(database=database)
        engine = create_async_engine(url, poolclass=NullPool, hide_parameters=True)
        try:
            async with AsyncSession(engine) as db:
                return set(await every_private_file(db))
        finally:
            await engine.dispose()

    return asyncio.run(ask())


def _carry_files(new: Db, old: Db, private: set[Any]) -> tuple[int, int]:
    """Give each file that is private today a record at its place of today, in a private folder.

    The older program may know only the folder of a record, so that has to be private. Returns
    how many records had to be written or changed, and how many found no private folder, so
    that their folder was made private. No disk is looked at: a drive may be away.
    """
    if not private:
        return 0, 0
    files = new.execute(
        "SELECT * FROM assets WHERE id = ANY(%s) ORDER BY full_path", (list(private),)
    ).fetchall()
    today = {row["id"]: row for row in _rows(new, "watched_roots")}
    older = {newer["id"]: root["id"] for root, newer in _newer_folders(new, old) if newer}
    folders = {row["id"]: row for row in _rows(old, "watched_roots")}
    closed = {key for key, row in folders.items() if row["local_only"]}
    at_path = {
        row["full_path"]: row
        for row in old.execute("SELECT id, root_id, full_path, sha256 FROM assets")
    }
    ids = _ids(old, "assets")
    failed = 0

    def its_folder(file: dict[str, Any]) -> Any:
        """The file's own folder of today in the older database, made private if it must be."""
        root = today[file["root_id"]]
        key = older.get(root["id"])
        if key is None:
            there = old.execute(
                "SELECT id FROM watched_roots WHERE root_path = %s", (root["root_path"],)
            ).fetchone()
            if there:
                key = there["id"]
            else:
                _insert(old, "watched_roots", [{**root, "enabled": False, "is_intake": False}])
                key = root["id"]
            older[root["id"]] = key
        _update(old, "watched_roots", key, {"local_only": True})
        closed.add(key)
        return key

    def owner(file: dict[str, Any]) -> Any:
        nonlocal failed
        if (own := older.get(file["root_id"])) in closed:
            return own
        root = today[file["root_id"]]
        if not (root["local_only"] or root.get("is_intake")) and closed:
            # An intake folder first: a file it owns can be released by name.
            return min(
                closed,
                key=lambda k: (
                    not folders.get(k, {}).get("is_intake"),
                    folders.get(k, {}).get("root_path", ""),
                ),
            )
        if not (root["local_only"] or root.get("is_intake")):
            failed += 1
        return its_folder(file)

    def facts(file: dict[str, Any], folder: Any) -> dict[str, Any]:
        return {
            "root_id": folder,
            "size_bytes": file["size_bytes"],
            "fast_hash": file["fast_hash"],
            "sha256": file["sha256"],
            "file_modified_at": file["file_modified_at"],
            "private_found": True,
        }

    claimed: set[Any] = set()
    written = 0
    # First the places that have a record already: none of those is moved away afterwards.
    empty = []
    for file in files:
        row = at_path.get(file["full_path"])
        if row is None:
            empty.append(file)
            continue
        claimed.add(row["id"])
        if row["root_id"] in closed:
            _update(old, "assets", row["id"], {"private_found": True})
            continue
        values = facts(file, owner(file))
        if row["id"] != file["id"] and row["sha256"] != file["sha256"]:
            values["status"] = "NEW"  # what was read belongs to another file: read it again
        _update(old, "assets", row["id"], values)
        written += 1
    for file in empty:
        place = {key: file[key] for key in ("full_path", "filename", "ext")}
        folder = owner(file)
        if file["id"] in ids and file["id"] not in claimed:
            _update(old, "assets", file["id"], {**place, **facts(file, folder)})
        else:
            _insert(old, "assets", [_bare_record(file, folder, file["id"] in ids)])
        written += 1
    return written, failed


def _bare_record(file: dict[str, Any], folder: Any, id_taken: bool) -> dict[str, Any]:
    """A record of today without anything read out of the file: it is read again, on this PC."""
    kept = (
        "id",
        "full_path",
        "filename",
        "ext",
        "mime_type",
        "size_bytes",
        "fast_hash",
        "sha256",
        "status",
        "status_before_missing",
        "missing_since",
        "work_level",
        "file_created_at",
        "file_modified_at",
        "last_seen_at",
        "created_at",
        "updated_at",
    )
    row = {key: file[key] for key in kept if key in file}
    if row["status"] in ("INDEXED", "LINKED", "INBOX"):
        row["status"] = "NEW"
    row |= {"root_id": folder, "private_found": True, "tags": [], "skipped_steps": []}
    if id_taken:
        row["id"] = uuid4()
    return row


def _carry_private(new: Db, old: Db) -> None:
    rows = {row["id"]: row for row in _rows(new, "categories")}
    private = _private_categories(new)
    older = _in_older(new, old)

    def there(key: Any) -> Any:
        """The category's id in the older database, added with those above it when missing."""
        if key not in older:
            row = rows[key]
            parent = there(row["parent_id"]) if row.get("parent_id") in rows else None
            same = old.execute(  # under a parent renamed since, the names alone did not match
                "SELECT id FROM categories WHERE parent_id IS NOT DISTINCT FROM %s AND name = %s",
                (parent, row["name"]),
            ).fetchone()
            if same is None:
                _insert(old, "categories", [{**row, "parent_id": parent}])
            older[key] = key if same is None else same["id"]
        return older[key]

    for key in private:
        _update(old, "categories", there(key), {"is_sensitive": True})
    # The links go along: without one, the next reading of a file would clear its mark.
    files = _ids(old, "assets")
    links = [row for row in _private_links(new) if row["asset_id"] in files]
    have = {
        (row["asset_id"], row["target_id"])
        for row in _rows(old, "asset_links")
        if row["target_type"] == "CATEGORY"
    }
    ids = _ids(old, "asset_links")
    added = []
    for row in links:
        target = there(row["target_id"])
        if (row["asset_id"], target) not in have:
            have.add((row["asset_id"], target))  # two of today's may lead to one older
            link = uuid4() if row["id"] in ids else row["id"]  # the id may name another link
            added.append({**row, "id": link, "target_id": target})
    _insert(old, "asset_links", added)
    found = new.execute("SELECT id FROM assets WHERE private_found IS TRUE").fetchall()
    for asset_id in {row["id"] for row in found} | {row["asset_id"] for row in links}:
        _update(old, "assets", asset_id, {"private_found": True})
    if _columns(old, "conversations"):
        for row in _rows(new, "conversations"):
            if row["private"]:
                _update(old, "conversations", row["id"], {"private": True})


def _withdraw(new: Db, old: Db) -> None:
    """Nothing that waits or was approved may run; "keep it here" answers come along."""
    old.execute(
        "UPDATE action_proposals SET status = 'EXPIRED', decided_at = now() "
        "WHERE status::text IN ('PROPOSED', 'APPROVED')"
    )
    if _columns(old, "move_sets"):  # a version without lists of moves has none to stop
        old.execute(
            "UPDATE move_sets SET status = 'STOPPED', detail = 'Stopped when going back.' "
            "WHERE status IN ('OPEN', 'RUNNING', 'UNDOING')"
        )
    old.execute("UPDATE smart_rules SET enabled = false WHERE id <> ALL(%s)", (_on(new),))
    old.execute("UPDATE cloud_reconciliation_records SET safe_to_offload = false")
    files, known = _ids(old, "assets"), _ids(old, "action_proposals")
    answers = [row for row in _kept_local(new) if row["asset_id"] in files]
    for row in answers:
        if row["id"] in known:
            old.execute(
                "UPDATE action_proposals SET status = 'REJECTED' WHERE id = %s", (row["id"],)
            )
    _insert(old, "action_proposals", [r for r in answers if r["id"] not in known])


def _on(new: Db) -> list[Any]:
    return [row["id"] for row in _rows(new, "smart_rules") if row["enabled"]]


def _carry_records(new: Db, old: Db, made: datetime) -> None:
    """What happened stays on record: moves (with undo), what was sent, what was spent, the vault."""
    proposals = _ids(old, "action_proposals")
    for table in ("audit_logs", "sent_records", "api_usage_logs"):
        have = _ids(old, table)
        added = [row for row in _rows(new, table) if row["id"] not in have]
        for row in added:
            if row.get("proposal_id") and row["proposal_id"] not in proposals:
                row["proposal_id"] = None
        _insert(old, table, added)
    files, items = _ids(old, "assets"), _ids(old, "vault_items")
    for row in _rows(new, "vault_items"):
        if row.get("asset_id") not in files:
            row["asset_id"] = None
        if row["id"] in items:
            _update(old, "vault_items", row["id"], {"status": row["status"]})
        else:
            _insert(old, "vault_items", [row])


def _blank(conn: Db, table: str, column: str, where: str, value: Any) -> None:
    """Empty one column of some rows, where the older version has it."""
    if column in _columns(conn, table):
        query = sql.SQL("UPDATE {} SET {} = NULL WHERE ").format(
            sql.Identifier(table), sql.Identifier(column)
        )
        conn.execute(query + sql.SQL(where), (value,))


def _forget(old: Db, sealed: list[Any]) -> None:
    """What `services/forget.py` removes, in the tables the older version has."""
    for asset_id in sealed:
        values: dict[str, Any] = dict.fromkeys(_FROM_THE_FILE)
        values["status"] = "ARCHIVED"
        values["tags"] = Jsonb([])
        _update(old, "assets", asset_id, values)
        old.execute("DELETE FROM asset_chunks WHERE asset_id = %s", (asset_id,))
        _blank(old, "tracked_expiries", "extracted_snippet", "asset_id = %s", asset_id)
        if "title" in _columns(old, "tracked_expiries"):
            old.execute(
                "UPDATE tracked_expiries t SET title = left(a.filename, 256) FROM assets a "
                "WHERE a.id = t.asset_id AND a.id = %s",
                (asset_id,),
            )
        _blank(old, "asset_links", "rationale", "asset_id = %s", asset_id)
        _blank(old, "action_proposals", "reason", "asset_id = %s", asset_id)
        _blank(
            old,
            "duplicate_groups",
            "diff_summary",
            "id IN (SELECT group_id FROM duplicate_members WHERE asset_id = %s)",
            asset_id,
        )
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            if _columns(old, table):
                query = sql.SQL("DELETE FROM {} WHERE thread_id LIKE %s")
                old.execute(query.format(sql.Identifier(table)), (f"asset-{asset_id}-%",))
        if _columns(old, "conversation_turns"):
            # From the first answer that used the file on: a later one may repeat it.
            old.execute(
                "UPDATE conversation_turns t SET answer = '', citations = '[]', note = NULL, "
                "forgotten = true FROM (SELECT conversation_id, min(position) AS first "
                "FROM conversation_turns WHERE asset_ids ? %s GROUP BY conversation_id) used "
                "WHERE t.conversation_id = used.conversation_id AND t.position >= used.first",
                (str(asset_id),),
            )


def _carry_settings(new: Db, old: Db) -> None:
    def value(conn: Db, key: str) -> Any:
        found = _setting(conn, key)
        return getattr(settings, key) if found is None else found

    _set(
        old,
        "private_categories_stay_local",
        bool(value(new, "private_categories_stay_local"))
        or bool(value(old, "private_categories_stay_local")),
    )
    _set(
        old,
        "daily_api_spend_cap_usd",
        min(
            float(value(new, "daily_api_spend_cap_usd")),
            float(value(old, "daily_api_spend_cap_usd")),
        ),
    )
    kept = [_setting(conn, "backup_keep_db_copies") for conn in (new, old)]
    # A smaller number from before would delete copies at the first backup, for good.
    if any(number is not None for number in kept):
        _set(
            old,
            "backup_keep_db_copies",
            max(_KEEP_COPIES_DEFAULT if n is None else int(n) for n in kept),
        )
    off = sorted({*(_setting(new, "modules_off") or []), *(_setting(old, "modules_off") or [])})
    if off:
        _set(old, "modules_off", off)
    _set(old, "workload", {**(_setting(old, "workload") or {}), "approval_mode": "manual"})
    _carry_backups(new, old)


def _carry_backups(new: Db, old: Db) -> None:
    """The backup place and the schedules as they are now: an old place may be one the person
    has left, and a schedule they removed must not come back."""
    for key in _BACKUP_SETTINGS:
        if (value := _setting(new, key)) is None:
            old.execute("DELETE FROM app_settings WHERE key = %s", (key,))
        else:
            _set(old, key, value)
    if _columns(old, "backup_schedules"):
        old.execute("DELETE FROM backup_schedules")
        _insert(old, "backup_schedules", _rows(new, "backup_schedules"))
