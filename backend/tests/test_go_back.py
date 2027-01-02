"""Going back after an update: the older database is never looser than the newer one."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg import sql
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    ActionProposal,
    ApiUsageLog,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    LinkTargetType,
    ProposalActionType,
    ProposalStatus,
    SentRecord,
    WatchedRoot,
)
from app.db.models_rules import SmartRule
from app.db.models_system import (
    AppSetting,
    BackupCadence,
    BackupJobKind,
    BackupSchedule,
    Conversation,
    ConversationTurn,
)
from app.modules.backups.runner import DEFAULT_KEEP
from app.services import go_back, new_pc, update_restore
from app.services.hashing import compute_sha256
from app.services.local_runtime import db_params, pg_binary

pytestmark = pytest.mark.skipif(
    not os.getenv("RUN_DB_TESTS"), reason="needs a throwaway database (RUN_DB_TESTS=1)"
)

BACKEND = Path(__file__).resolve().parents[1]


def _url(database: str) -> str:
    return make_url(settings.database_url).set(database=database).render_as_string(False)


@contextlib.contextmanager
def _orm(database: str) -> Iterator[Session]:
    engine = create_engine(make_url(_url(database)).set(drivername="postgresql+psycopg"))
    try:
        with Session(engine, expire_on_commit=False) as db:
            yield db
    finally:
        engine.dispose()  # a database that is copied must have nobody connected


def _one(database: str, query: str, *values: object) -> object:
    with update_restore._connect(database) as conn:
        row = conn.execute(query, values).fetchone()
    return None if row is None else row[0]


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    name = f"back_{uuid.uuid4().hex[:8]}_test"
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    with update_restore._connect("postgres") as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setattr(settings, "database_url", _url(name))
    new_pc._bring_up_to_date(name)
    yield name
    with update_restore._connect("postgres") as conn:
        for (left,) in conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)", (name[:13],)
        ).fetchall():
            update_restore._drop(conn, left)


def _copy_before_update(live: str, revision: str, folder: Path) -> Path:
    """The copy an update would have made: these rows, in the tables of the older version."""
    older = f"{live[:13]}_older"
    with update_restore._connect("postgres") as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(older), sql.Identifier(live)
            )
        )
    subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", revision],
        cwd=BACKEND,
        env={**os.environ, "DATABASE_URL": _url(older)},
        capture_output=True,
        check=True,
    )
    dumps = folder / "before-update" / revision / "db_snapshots"
    dumps.mkdir(parents=True)
    dump = dumps / "solid_engine_2026-01-01_000000.dump"
    p = db_params()
    subprocess.run(
        [
            pg_binary("pg_dump") or "pg_dump",
            "-h",
            str(p["host"]),
            "-p",
            str(p["port"]),
            "-U",
            str(p["user"]),
            "-Fc",
            "-f",
            str(dump),
            older,
        ],
        env={**os.environ, "PGPASSWORD": str(p["password"])},
        check=True,
    )
    dump.with_suffix(".dump.sha256").write_text(f"{compute_sha256(dump)}  {dump.name}\n")
    return dump


def _data(live: str) -> SimpleNamespace:
    """One open folder, one file with a waiting cloud send and an approved move, one rule."""
    with _orm(live) as db:
        root = WatchedRoot(name="Docs", root_path="/made-up/docs", local_only=False)
        category = Category(name="Letters", is_sensitive=False)
        db.add_all([root, category])
        db.flush()
        asset = Asset(
            root_id=root.id,
            filename="a.txt",
            full_path="/made-up/docs/a.txt",
            ext=".txt",
            size_bytes=1,
            sha256="a" * 64,
            extracted_text_preview="words",
        )
        db.add(asset)
        db.flush()
        send = ActionProposal(
            asset_id=asset.id,
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.APPROVED,
        )
        rule = SmartRule(
            name="bills", enabled=True, target_type=LinkTargetType.CATEGORY, target_id=category.id
        )
        db.add_all([send, rule])
        db.commit()
        return SimpleNamespace(root=root, category=category, asset=asset, send=send, rule=rule)


def _change(live: str, made: SimpleNamespace) -> None:
    """What the person decided in the newer version."""
    with _orm(live) as db:
        root = db.get(WatchedRoot, made.root.id)
        root.local_only = True
        root.processing_level = "list"
        root.ignore_globs = ["*.bak"]
        db.get(Category, made.category.id).is_sensitive = True
        db.add(Category(name="Added later", is_sensitive=True))
        db.add(WatchedRoot(name="New", root_path="/made-up/new"))
        db.delete(db.get(SmartRule, made.rule.id))
        db.add(
            AuditLog(
                action_type="MOVED",
                source_path="/made-up/docs/a.txt",
                dest_path="/made-up/docs/done/a.txt",
                details={"n": 1},
            )
        )
        db.add(ApiUsageLog(provider="claude", model="m", estimated_cost_usd=0.5))
        db.add(AppSetting(key="daily_api_spend_cap_usd", value=0.1))
        db.commit()


def _yes(report: go_back.Report, list_file: Path) -> bool:
    return True


def test_the_older_database_is_no_looser(live: str, tmp_path: Path) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    _change(live, made)
    seen: list[go_back.Report] = []

    def confirm(report: go_back.Report, list_file: Path) -> bool:
        seen.append(report)
        assert "/made-up/docs/done/a.txt" in list_file.read_text(encoding="utf-8")
        assert list_file.parent == tmp_path
        return True

    done = go_back.go_back(confirm, lambda report: True)

    report = seen[0]
    assert report.gone == {"categories": 1}  # counted, and then carried over as private
    assert len(report.moves) == 1
    assert any("/made-up/new" in line for line in report.kept)
    assert any("Added later" in line for line in report.kept)
    assert _one(live, "SELECT is_sensitive FROM categories WHERE name = 'Added later'") is True
    assert done.revision == "0022_passage_words"
    assert _one(live, "SELECT version_num FROM alembic_version") == "0022_passage_words"
    assert _one(live, "SELECT local_only FROM watched_roots WHERE name = 'Docs'") is True
    assert _one(live, "SELECT enabled FROM watched_roots WHERE name = 'Docs'") is False
    assert _one(live, "SELECT processing_level FROM watched_roots WHERE name = 'Docs'") == "list"
    assert _one(live, "SELECT ignore_globs FROM watched_roots WHERE name = 'Docs'") == ["*.bak"]
    assert _one(live, "SELECT is_sensitive FROM categories WHERE name = 'Letters'") is True
    assert _one(live, "SELECT status::text FROM action_proposals") == "EXPIRED"
    assert _one(live, "SELECT count(*) FROM smart_rules WHERE enabled") == 0
    assert _one(live, "SELECT dest_path FROM audit_logs") == "/made-up/docs/done/a.txt"
    assert _one(live, "SELECT sum(estimated_cost_usd) FROM api_usage_logs") == 0.5
    stored = "SELECT value FROM app_settings WHERE key = %s"
    assert _one(live, stored, "daily_api_spend_cap_usd") == 0.1
    assert _one(live, stored, "watcher_global_pause") == [str(made.root.id)]
    assert _one(live, stored, "workload")["approval_mode"] == "manual"
    # The newer database is whole, under its own name.
    assert _one(done.kept, "SELECT count(*) FROM watched_roots") == 2


def test_keep_on_this_computer_and_sealed_files_stay_so(live: str, tmp_path: Path) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        db.get(ActionProposal, made.send.id).status = ProposalStatus.REJECTED
        asset = db.get(Asset, made.asset.id)
        asset.status = AssetStatus.ARCHIVED
        asset.extracted_text_preview = None
        db.commit()

    go_back.go_back(_yes, lambda report: False)

    assert _one(live, "SELECT status::text FROM action_proposals") == "REJECTED"
    assert _one(live, "SELECT status::text FROM assets") == "ARCHIVED"
    assert _one(live, "SELECT extracted_text_preview FROM assets") is None


def test_what_was_removed_can_be_removed_again(live: str, tmp_path: Path) -> None:
    with _orm(live) as db:
        chat = Conversation(title="old chat")
        db.add(chat)
        db.flush()
        db.add(
            ConversationTurn(
                conversation_id=chat.id,
                position=0,
                question="q",
                answer="a",
                model_used="m",
                method="local",
            )
        )
        db.commit()
    _copy_before_update(live, "0030_drive_identity", tmp_path)
    with _orm(live) as db:
        db.delete(db.get(Conversation, chat.id))
        db.commit()
    asked: list[go_back.Report] = []

    go_back.go_back(_yes, lambda report: bool(asked.append(report)) or True)

    assert asked[0].removed == {"conversations": [chat.id]}
    assert _one(live, "SELECT count(*) FROM conversations") == 0
    assert _one(live, "SELECT count(*) FROM conversation_turns") == 0


def test_nothing_changes_without_a_yes(live: str, tmp_path: Path) -> None:
    _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    head = _one(live, "SELECT version_num FROM alembic_version")

    with pytest.raises(update_restore.UpdateRestoreError, match="Nothing was changed"):
        go_back.go_back(lambda report, list_file: False, lambda report: True)

    assert _one(live, "SELECT version_num FROM alembic_version") == head
    assert (
        _one("postgres", "SELECT count(*) FROM pg_database WHERE datname LIKE %s", f"{live}%") == 1
    )


def test_refuses_without_a_usable_copy(live: str, tmp_path: Path) -> None:
    with pytest.raises(update_restore.UpdateRestoreError, match="no copy"):
        go_back.go_back(_yes, lambda report: True)

    dump = _copy_before_update(live, "0022_passage_words", tmp_path)
    with dump.open("ab") as handle:
        handle.write(b"x")
    with pytest.raises(update_restore.UpdateRestoreError, match="damaged"):
        go_back.go_back(_yes, lambda report: True)


def test_refuses_after_loading_another_computer(live: str, tmp_path: Path) -> None:
    dump = _copy_before_update(live, "0022_passage_words", tmp_path)
    os.utime(dump, (1_700_000_000, 1_700_000_000))
    with _orm(live) as db:
        db.add(AuditLog(action_type="LOADED_ON_NEW_COMPUTER", reversible=False))
        db.commit()

    with pytest.raises(update_restore.UpdateRestoreError, match="another one"):
        go_back.go_back(_yes, lambda report: True)


def test_the_commit_is_the_one_before_the_next_database_step() -> None:
    sys.path.insert(0, str(BACKEND / "scripts"))
    try:
        import go_back as command
    finally:
        sys.path.pop(0)

    assert command.commit_for("no-such-step") == ""


def test_a_folder_that_moved_keeps_what_was_decided_for_it(live: str, tmp_path: Path) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        root = db.get(WatchedRoot, made.root.id)
        root.root_path = "/made-up/elsewhere"
        root.local_only = True
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, file: not seen.append(report), lambda report: True)

    assert not any("Folder" in line for line in seen[0].unmatched)
    assert _one(live, "SELECT local_only FROM watched_roots") is True


def test_a_folder_no_longer_watched_comes_back_private(live: str, tmp_path: Path) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        db.delete(db.get(ActionProposal, made.send.id))
        db.delete(db.get(Asset, made.asset.id))
        db.delete(db.get(WatchedRoot, made.root.id))
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, file: not seen.append(report), lambda report: True)

    assert any("the text of 1 files" in line for line in seen[0].unmatched)
    assert _one(live, "SELECT local_only FROM watched_roots") is True
    assert _one(live, "SELECT enabled FROM watched_roots") is False


def test_a_sealed_file_leaves_no_later_answer_behind(live: str, tmp_path: Path) -> None:
    made = _data(live)
    with _orm(live) as db:
        chat = Conversation(title="chat")
        db.add(chat)
        db.flush()
        for position, used in enumerate([[], [str(made.asset.id)], []]):
            db.add(
                ConversationTurn(
                    conversation_id=chat.id,
                    position=position,
                    question="q",
                    answer="words",
                    model_used="m",
                    method="local",
                    asset_ids=used,
                )
            )
        db.commit()
    _copy_before_update(live, "0030_drive_identity", tmp_path)
    with _orm(live) as db:
        db.get(Asset, made.asset.id).status = AssetStatus.ARCHIVED
        db.commit()

    go_back.go_back(_yes, lambda report: False)

    answers = "SELECT string_agg(answer, ',' ORDER BY position) FROM conversation_turns"
    assert _one(live, answers) == "words,,"


def test_the_default_number_of_copies_is_the_one_backups_use() -> None:
    assert go_back._KEEP_COPIES_DEFAULT == DEFAULT_KEEP


def test_private_things_added_since_protect_the_older_database(live: str, tmp_path: Path) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        top = Category(name="Health", is_sensitive=True)
        db.add(top)
        db.flush()
        middle = Category(name="Clinic", parent_id=top.id)
        db.add(middle)
        db.flush()
        leaf = Category(name="Notes", parent_id=middle.id)
        db.add(leaf)
        db.flush()
        db.add(
            AssetLink(
                asset_id=made.asset.id, target_type=LinkTargetType.CATEGORY, target_id=leaf.id
            )
        )
        db.add(WatchedRoot(name="Inner", root_path="/made-up/docs/inner", local_only=True))
        db.add(WatchedRoot(name="Open", root_path="/made-up/open", local_only=False))
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, file: not seen.append(report), lambda report: True)

    said = "\n".join(seen[0].kept)
    assert "/made-up/docs/inner" in said and "Health / Clinic / Notes" in said
    assert any("/made-up/open" in line for line in seen[0].unmatched)
    inner = "SELECT {} FROM watched_roots WHERE root_path = '/made-up/docs/inner'"
    assert _one(live, inner.format("local_only")) is True
    assert _one(live, inner.format("enabled")) is False
    assert _one(live, "SELECT count(*) FROM watched_roots") == 2
    linked = (
        "SELECT c.name FROM asset_links l JOIN categories c ON c.id = l.target_id "
        "JOIN categories p ON p.id = c.parent_id JOIN categories t ON t.id = p.parent_id "
        "WHERE t.is_sensitive"
    )
    assert _one(live, linked) == "Notes"
    assert _one(live, "SELECT private_found FROM assets") is True


def test_a_category_named_only_by_a_passport_number_stays_private(
    live: str, tmp_path: Path
) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        category = Category(name="AB1234567")
        db.add(category)
        db.flush()
        db.add(
            AssetLink(
                asset_id=made.asset.id,
                target_type=LinkTargetType.CATEGORY,
                target_id=category.id,
            )
        )
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, file: not seen.append(report), lambda report: True)

    assert "AB1234567" in "\n".join(seen[0].kept)
    assert _one(live, "SELECT private_found FROM assets") is True


def test_the_backup_place_and_schedules_stay_as_they_are_now(live: str, tmp_path: Path) -> None:
    _data(live)
    with _orm(live) as db:
        db.add(AppSetting(key="backup_target_dir", value="/made-up/old-place"))
        db.add(
            BackupSchedule(name="Old", kind=BackupJobKind.FULL_BACKUP, cadence=BackupCadence.DAILY)
        )
        db.commit()
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        db.get(AppSetting, "backup_target_dir").value = "/made-up/new-place"
        for schedule in db.query(BackupSchedule):
            db.delete(schedule)
        db.add(
            BackupSchedule(name="New", kind=BackupJobKind.FULL_BACKUP, cadence=BackupCadence.DAILY)
        )
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, file: not seen.append(report), lambda report: True)

    assert "The backup place you use now." in seen[0].kept
    assert (
        _one(live, "SELECT value #>> '{}' FROM app_settings WHERE key = 'backup_target_dir'")
        == "/made-up/new-place"
    )
    assert _one(live, "SELECT string_agg(name, ',') FROM backup_schedules") == "New"


def test_an_open_folder_holding_a_new_private_one_becomes_private(
    live: str, tmp_path: Path
) -> None:
    _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        db.add(WatchedRoot(name="Inner", root_path="/made-up/docs/inner", local_only=True))
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, file: not seen.append(report), lambda report: True)

    assert any("private now too: /made-up/docs" in line for line in seen[0].kept)
    assert _one(live, "SELECT local_only FROM watched_roots WHERE name = 'Docs'") is True


def test_renamed_parents_and_taken_link_ids_do_not_stop_going_back(
    live: str, tmp_path: Path
) -> None:
    made = _data(live)
    with _orm(live) as db:
        parent = Category(name="Old name")
        db.add(parent)
        db.flush()
        child = Category(name="Child", parent_id=parent.id)
        db.add(child)
        db.flush()
        link = AssetLink(
            asset_id=made.asset.id, target_type=LinkTargetType.CATEGORY, target_id=made.category.id
        )
        db.add(link)
        db.commit()
        parent_id, child_id, link_id = parent.id, child.id, link.id
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        db.get(Category, parent_id).name = "New name"
        db.delete(db.get(Category, child_id))
        db.flush()
        db.add(Category(name="Child", parent_id=parent_id, is_sensitive=True))
        db.flush()
        added = db.query(Category).filter_by(name="Child").one()
        moved = db.get(AssetLink, link_id)
        moved.target_id = added.id  # the same link id, another target
        db.commit()

    go_back.go_back(lambda report, file: True, lambda report: True)

    assert _one(live, "SELECT count(*) FROM categories WHERE name = 'Child'") == 1
    assert _one(live, "SELECT is_sensitive FROM categories WHERE name = 'Child'") is True
    assert _one(live, "SELECT count(*) FROM asset_links") == 2


def test_the_record_of_what_left_is_named_when_it_cannot_be_kept(live: str, tmp_path: Path) -> None:
    _data(live)
    _copy_before_update(live, "0018_move_set_undo", tmp_path)
    with _orm(live) as db:
        db.add(
            SentRecord(
                service="claude",
                purpose="made up",
                file_names=["sent.txt"],
                outcome="sent",
            )
        )
        db.commit()
    seen: list[go_back.Report] = []
    text: list[str] = []

    def confirm(report: go_back.Report, list_file: Path) -> bool:
        seen.append(report)
        text.append(list_file.read_text(encoding="utf-8"))
        return True

    go_back.go_back(confirm, lambda report: True)

    assert seen[0].gone["records of what left this computer"] == 1
    assert "sent.txt" in text[0]


@pytest.mark.parametrize(
    "revision", ["0011_status_before_missing", "0022_passage_words", "0031_file_maps"]
)
def test_a_private_file_is_private_where_it_lies_today(
    live: str, tmp_path: Path, revision: str
) -> None:
    with _orm(live) as db:
        intake = WatchedRoot(
            name="Intake", root_path="/made-up/intake", local_only=True, is_intake=True
        )
        open_ = WatchedRoot(name="Open", root_path="/made-up/open", local_only=False)
        db.add_all([intake, open_])
        db.flush()
        filed = Asset(
            root_id=intake.id,
            filename="a.txt",
            full_path="/made-up/intake/a.txt",
            ext=".txt",
            size_bytes=3,
            fast_hash="fa",
            sha256="a" * 64,
        )
        ordinary = Asset(
            root_id=open_.id,
            filename="o.txt",
            full_path="/made-up/open/o.txt",
            ext=".txt",
            size_bytes=5,
            fast_hash="fo",
            sha256="0" * 64,
        )
        db.add_all([filed, ordinary])
        db.commit()
    _copy_before_update(live, revision, tmp_path)
    with _orm(live) as db:  # filed since the copy, and one more dropped and filed since
        db.get(Asset, filed.id).full_path = "/made-up/open/a.txt"
        db.add(
            Asset(
                root_id=intake.id,
                filename="b.txt",
                full_path="/made-up/open/b.txt",
                ext=".txt",
                size_bytes=4,
                fast_hash="fb",
                sha256="b" * 64,
                status=AssetStatus.INDEXED,
                extracted_text_preview="words",
            )
        )
        db.add(  # a copy of a private file is private too
            Asset(
                root_id=open_.id,
                filename="copy.txt",
                full_path="/made-up/open/copy.txt",
                ext=".txt",
                size_bytes=3,
                fast_hash="fa",
                sha256="a" * 64,
            )
        )
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, _: bool(seen.append(report)) or True, lambda report: True)

    assert seen[0].recorded == 3 and seen[0].unmatched == []
    assert "Private files that get a private record where they lie today: 3." in seen[0].lines()
    held = (
        "SELECT r.local_only FROM assets a JOIN watched_roots r ON r.id = a.root_id "
        "WHERE a.full_path = %s"
    )
    for name, size in (("a", 3), ("b", 4), ("copy", 3)):
        place = f"/made-up/open/{name}.txt"
        assert _one(live, held, place) is True, name
        assert _one(live, "SELECT size_bytes FROM assets WHERE full_path = %s", place) == size
    assert _one(live, held, "/made-up/open/o.txt") is False
    assert _one(live, "SELECT count(*) FROM assets") == 4  # one record a path
    # What was dropped since the copy is read again, on this computer.
    status = "SELECT status::text FROM assets WHERE full_path = '/made-up/open/b.txt'"
    assert _one(live, status) == "NEW"


def test_without_a_private_folder_the_files_folder_becomes_private(
    live: str, tmp_path: Path
) -> None:
    made = _data(live)
    _copy_before_update(live, "0022_passage_words", tmp_path)
    with _orm(live) as db:
        db.get(Asset, made.asset.id).extracted_text_preview = "Passport number of the holder"
        db.commit()
    seen: list[go_back.Report] = []

    go_back.go_back(lambda report, _: bool(seen.append(report)) or True, lambda report: True)

    assert any("no private folder could take: 1" in line for line in seen[0].unmatched)
    assert _one(live, "SELECT local_only FROM watched_roots WHERE name = 'Docs'") is True
