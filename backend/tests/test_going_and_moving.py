"""Moving the database: only while the app is closed, and nothing private left unsaid."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import data_move
from app.supervisor import lock


@pytest.fixture(autouse=True)
def _scripts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))


def test_move_data_refuses_while_the_app_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import local_services

    monkeypatch.setattr(lock, "RUNTIME_DIR", tmp_path)
    running = lock.app_lock()
    assert running.acquire()
    touched: list[str] = []
    runtime = SimpleNamespace(start_postgres=lambda: touched.append("started"))

    try:
        assert local_services.move_data(runtime, tmp_path / "new") == 1
    finally:
        running.release()

    assert "Close Solid Engine first" in capsys.readouterr().out
    assert not touched and not (tmp_path / "new").exists()


def test_what_stays_in_a_synced_old_folder_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "going-back-1.txt").write_text("made up", encoding="utf-8")
    (tmp_path / "pgdata.before-4a").mkdir()
    monkeypatch.setattr(data_move, "cloud_folder_name", lambda *a: "OneDrive")
    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", lambda: [])

    said = data_move._left_behind(tmp_path, ["pgdata.moved-x"])

    for name in ("pgdata.moved-x", "pgdata.before-4a", "going-back-1.txt", "OneDrive"):
        assert name in said


@pytest.mark.parametrize("ran_before", [False, True])
def test_a_refused_move_ends_only_the_database_it_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ran_before: bool
) -> None:
    import local_services

    monkeypatch.setattr(lock, "RUNTIME_DIR", tmp_path)

    def refuse(*_a: object, **_k: object) -> str:
        raise data_move.DataMoveError("made up")

    async def roots() -> list[Path]:
        return []

    monkeypatch.setattr(data_move, "load_watched_roots", roots)
    monkeypatch.setattr(data_move, "move_database_folder", refuse)
    did: list[str] = []
    runtime = SimpleNamespace(
        db_params=lambda: {"port": 1},
        port_open=lambda _: ran_before,
        start_postgres=lambda: did.append("start"),
        stop_postgres=lambda: did.append("stop"),
    )

    assert local_services.move_data(runtime, tmp_path / "new") == 1
    assert did == (["start"] if ran_before else ["start", "stop"])
