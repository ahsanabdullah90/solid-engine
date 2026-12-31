"""Go back after an update, on an install made from a clone (`scripts/go_back.py` asks the person).

The copy made before the update is restored beside the live database, made at least as strict as
the live one, and only then swapped in. The newer database is kept under its own name. No file is
moved: what was moved since the copy is listed.

The older database must not undo what the person has decided since:

- private, switched off, lower reading level, ignored: the stricter of the two is kept;
- every waiting or approved proposal and unfinished list of moves is withdrawn, cloud sends too,
  and "keep this file on this computer" answers are carried over;
- the record of file moves, of what left the PC, of cloud spend and of the vault is carried over;
- what was read from a file sealed or purged since is removed again;
- everything is paused and approvals are manual until the person says otherwise.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.config import settings
from app.services import update_restore
from app.services.database_copy import update_copies
from app.services.hashing import compute_sha256
from app.services.local_runtime import data_root, db_params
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


@dataclass
class Report:
    copy_date: datetime
    revision: str
    gone: dict[str, int] = field(default_factory=dict)
    moves: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    removed: dict[str, list[Any]] = field(default_factory=dict)
    sealed: list[Any] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [
            f"The copy is from {self.copy_date:%Y-%m-%d %H:%M} UTC (database version "
            f"{self.revision}).",
            "Added since then and gone from the older database (changes to older rows are "
            "not counted):",
        ]
        out += [f"  {count} {name}" for name, count in self.gone.items()] or ["  nothing"]
        out.append(f"Files moved, set aside, sealed or uploaded since: {len(self.moves)}.")
        out.append(f"Restrictions that cannot be carried over: {len(self.unmatched)}.")
        out += [f"  {line}" for line in self.unmatched]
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


def _open(database: str) -> psycopg.Connection:
    conn = update_restore._connect(database, autocommit=False)
    conn.row_factory = dict_row
    return conn


def _require_own_computer(new: psycopg.Connection, made: datetime) -> None:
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


def _columns(conn: psycopg.Connection, table: str) -> set[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    return {row["column_name"] for row in rows}


def _rows(conn: psycopg.Connection, table: str) -> list[dict[str, Any]]:
    if not _columns(conn, table):
        return []  # a table the older version does not have
    return conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))).fetchall()


def _ids(conn: psycopg.Connection, table: str) -> set[Any]:
    if not _columns(conn, table):
        return set()
    query = sql.SQL("SELECT id FROM {}").format(sql.Identifier(table))
    return {row["id"] for row in conn.execute(query)}


def _look(
    new: psycopg.Connection, old: psycopg.Connection, made: datetime, revision: str
) -> Report:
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
    return report


def _category_names(conn: psycopg.Connection) -> dict[Any, tuple[str, str]]:
    """Each category as (parent's name, its own name): the same in both databases."""
    rows = {row["id"]: row for row in _rows(conn, "categories")}
    return {
        key: (rows[row["parent_id"]]["name"] if row.get("parent_id") in rows else "", row["name"])
        for key, row in rows.items()
    }


def _newer_folders(
    new: psycopg.Connection, old: psycopg.Connection
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """Each older folder with the same folder today: by id, so one that moved is still itself,
    and only then by path."""
    now = _rows(new, "watched_roots")
    by_id = {row["id"]: row for row in now}
    by_path = {row["root_path"]: row for row in now}
    return [
        (root, by_id.get(root["id"]) or by_path.get(root["root_path"]))
        for root in _rows(old, "watched_roots")
    ]


def _unmatched(new: psycopg.Connection, old: psycopg.Connection) -> list[str]:
    out = []
    pairs = _newer_folders(new, old)
    matched = {newer["id"] for _, newer in pairs if newer is not None}
    out += [
        f"Folder added since, not watched after going back: {row['root_path']}"
        for row in _rows(new, "watched_roots")
        if row["id"] not in matched
    ]
    for root, newer in pairs:
        if newer is not None:
            continue
        files = old.execute(
            "SELECT count(*) AS n FROM assets WHERE root_id = %s "
            "AND extracted_text_preview IS NOT NULL",
            (root["id"],),
        ).fetchone()
        out.append(
            f"Folder you stopped watching since, comes back switched off and private, with the "
            f"text of {files['n']} files ('Remove' in the app takes it out again): "
            f"{root['root_path']}"
        )
    known = set(_category_names(old).values())
    names = _category_names(new)
    out += [
        f"Private category not in the older database (new or renamed): {names[row['id']][1]}"
        for row in _rows(new, "categories")
        if row["is_sensitive"] and names[row["id"]] not in known
    ]
    files = _ids(old, "assets")
    kept = sum(1 for row in _kept_local(new) if row["asset_id"] not in files)
    if kept:
        out.append(f'"Keep on this computer" answers for files added since: {kept}')
    return out


def _kept_local(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM action_proposals "
        "WHERE action_type::text = 'CLOUD_SEND' AND status::text = 'REJECTED'"
    ).fetchall()


def _write_list(report: Report, stamp: str) -> Path:
    """It holds private names: in the data folder only, never in a log."""
    path = data_root() / f"going-back-{stamp}.txt"
    path.write_text("\n".join([*report.lines(), "", *report.moves]) + "\n", encoding="utf-8")
    return path


# Writing into the restored copy


def _insert(old: psycopg.Connection, table: str, rows: Iterable[dict[str, Any]]) -> None:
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


def _update(conn: psycopg.Connection, table: str, key: Any, values: dict[str, Any]) -> None:
    columns = _columns(conn, table)
    values = {c: v for c, v in values.items() if c in columns}
    if not values:
        return
    query = sql.SQL("UPDATE {} SET {} WHERE id = %s").format(
        sql.Identifier(table),
        sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in values),
    )
    conn.execute(query, [*values.values(), key])


def _delete(conn: psycopg.Connection, table: str, ids: list[Any]) -> None:
    query = sql.SQL("DELETE FROM {} WHERE id = ANY(%s)").format(sql.Identifier(table))
    conn.execute(query, (ids,))


def _setting(conn: psycopg.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM app_settings WHERE key = %s", (key,)).fetchone()
    return None if row is None else row["value"]


def _set(conn: psycopg.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (%s, %s, now()) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        (key, Jsonb(value)),
    )


def _carry(new: psycopg.Connection, old: psycopg.Connection, report: Report) -> None:
    _carry_folders(new, old)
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


def _carry_folders(new: psycopg.Connection, old: psycopg.Connection) -> None:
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


def _carry_private(new: psycopg.Connection, old: psycopg.Connection) -> None:
    names = _category_names(new)
    private = {names[row["id"]] for row in _rows(new, "categories") if row["is_sensitive"]}
    for key, name in _category_names(old).items():
        if name in private:
            _update(old, "categories", key, {"is_sensitive": True})
    # By file: what was found private when read, and what is filed under a private category now,
    # whatever that category is called in the older database.
    files = new.execute(
        "SELECT id FROM assets WHERE private_found IS TRUE UNION "
        "SELECT l.asset_id FROM asset_links l JOIN categories c ON c.id = l.target_id "
        "LEFT JOIN categories p ON p.id = c.parent_id "
        "WHERE l.target_type::text = 'CATEGORY' AND (c.is_sensitive OR p.is_sensitive)"
    ).fetchall()
    for row in files:
        _update(old, "assets", row["id"], {"private_found": True})
    if _columns(old, "conversations"):
        for row in _rows(new, "conversations"):
            if row["private"]:
                _update(old, "conversations", row["id"], {"private": True})


def _withdraw(new: psycopg.Connection, old: psycopg.Connection) -> None:
    """Nothing that waits or was approved may run; "keep it here" answers come along."""
    old.execute(
        "UPDATE action_proposals SET status = 'EXPIRED', decided_at = now() "
        "WHERE status::text IN ('PROPOSED', 'APPROVED')"
    )
    old.execute(
        "UPDATE move_sets SET status = 'STOPPED', detail = 'Stopped when going back.' "
        "WHERE status IN ('OPEN', 'RUNNING', 'UNDOING')"
    )
    old.execute("UPDATE smart_rules SET enabled = false WHERE id <> ALL(%s)", (_on(new),))
    old.execute(
        "UPDATE backup_schedules SET enabled = false WHERE id <> ALL(%s)",
        (_on(new, "backup_schedules"),),
    )
    old.execute("UPDATE cloud_reconciliation_records SET safe_to_offload = false")
    files, known = _ids(old, "assets"), _ids(old, "action_proposals")
    answers = [row for row in _kept_local(new) if row["asset_id"] in files]
    for row in answers:
        if row["id"] in known:
            old.execute(
                "UPDATE action_proposals SET status = 'REJECTED' WHERE id = %s", (row["id"],)
            )
    _insert(old, "action_proposals", [r for r in answers if r["id"] not in known])


def _on(new: psycopg.Connection, table: str = "smart_rules") -> list[Any]:
    return [row["id"] for row in _rows(new, table) if row["enabled"]]


def _carry_records(new: psycopg.Connection, old: psycopg.Connection, made: datetime) -> None:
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


def _blank(conn: psycopg.Connection, table: str, column: str, where: str, value: Any) -> None:
    """Empty one column of some rows, where the older version has it."""
    if column in _columns(conn, table):
        query = sql.SQL("UPDATE {} SET {} = NULL WHERE ").format(
            sql.Identifier(table), sql.Identifier(column)
        )
        conn.execute(query + sql.SQL(where), (value,))


def _forget(old: psycopg.Connection, sealed: list[Any]) -> None:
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


def _carry_settings(new: psycopg.Connection, old: psycopg.Connection) -> None:
    def value(conn: psycopg.Connection, key: str) -> Any:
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
