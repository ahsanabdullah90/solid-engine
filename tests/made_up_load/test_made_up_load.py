"""Tests for the made-up load: repeatable changes, a fair check, nobody else's files touched."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tools import made_up_load
from tools.made_up_load import __main__ as cli


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.now += seconds


def _run(
    folder: Path, ledger: Path, *, minutes: float = 0, seed: int = 7, files: int = 6
) -> made_up_load.Load:
    fake = FakeTime()
    return made_up_load.run_load(
        folder,
        ledger,
        minutes=minutes,
        seed=seed,
        files=files,
        every=5.0,
        clock=fake.clock,
        pause=fake.pause,
        report=lambda rel, why: None,
    )


def _lines(ledger: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in ledger.read_bytes().split(b"\n")[:-1]]


def _done(ledger: Path) -> list[tuple[str, str, str | None, str | None]]:
    return [
        (e["kind"], e["path"], e["from"], e["sha256"])
        for e in _lines(ledger)
        if e.get("state") == "done"
    ]


def _made(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.txt"))


def _line(
    n: int, state: str, kind: str, path: str, data: bytes | None, earlier: str | None = None
) -> dict[str, Any]:
    digest = None if data is None else hashlib.sha256(data).hexdigest()
    return {"n": n, "state": state, "kind": kind, "path": path, "from": earlier, "sha256": digest}


def _hand_ledger(ledger: Path, *lines: dict[str, Any]) -> None:
    entries = [{"kind": "start", "run": "made-up"}, *lines]
    ledger.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


def test_same_seed_gives_same_changes(tmp_path: Path) -> None:
    first = _run(tmp_path / "a", tmp_path / "a.jsonl", minutes=1)
    _run(tmp_path / "b", tmp_path / "b.jsonl", minutes=1)
    _run(tmp_path / "c", tmp_path / "c.jsonl", minutes=1, seed=8)
    # 6 files to start with, then one change each 5 seconds for one minute.
    assert first.done == 18
    assert len(_done(tmp_path / "a.jsonl")) == 18
    assert [c[0] for c in _done(tmp_path / "a.jsonl")[:6]] == ["add"] * 6
    assert _done(tmp_path / "a.jsonl") == _done(tmp_path / "b.jsonl")
    assert _done(tmp_path / "a.jsonl") != _done(tmp_path / "c.jsonl")


def test_every_change_is_planned_then_done(tmp_path: Path) -> None:
    _run(tmp_path / "f", tmp_path / "l.jsonl", minutes=1)
    states = [e["state"] for e in _lines(tmp_path / "l.jsonl")[1:]]
    assert states == ["planned", "done"] * 18


def test_number_of_files_stays_within_bounds(tmp_path: Path) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    _run(folder, ledger, minutes=20, files=2)
    count = 0
    seen = set()
    for index, (kind, *_) in enumerate(_done(ledger)):
        seen.add(kind)
        count += {"add": 1, "remove": -1}.get(kind, 0)
        if index >= 1:
            assert 1 <= count <= 4
    assert seen == {"add", "rename", "move", "rewrite", "remove"}
    assert len(_made(folder)) == count
    assert made_up_load.check(folder, ledger).faults == 0


def test_first_files_have_the_asked_names_and_sizes(tmp_path: Path) -> None:
    folder = tmp_path / "f"
    _run(folder, tmp_path / "l.jsonl", files=20)
    made = _made(folder)
    names = [rel.rsplit("/", 1)[1] for rel in made]
    assert len(made) == 20
    assert all("/" in rel for rel in made)
    assert all(1024 <= (folder / rel).stat().st_size <= 20480 for rel in made)
    assert sum(any("\u0600" <= c <= "\u06ff" for c in n) for n in names) == 1
    assert sum(" & " in n for n in names) == 1
    assert sum(", " in n for n in names) == 1
    assert sum(n.count(".") == 3 for n in names) == 1


def test_urdu_names_survive_the_ledger(tmp_path: Path) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    _run(folder, ledger, files=3)
    urdu = [c[1] for c in _done(ledger) if any("\u0600" <= x <= "\u06ff" for x in c[1])]
    assert len(urdu) == 1
    assert (folder / urdu[0]).is_file()
    assert made_up_load.check(folder, ledger).faults == 0


def test_check_finds_missing_changed_and_unexpected(tmp_path: Path) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    _run(folder, ledger)
    args = ["check", "--folder", str(folder), "--ledger", str(ledger)]
    gone, altered = _made(folder)[:2]
    # The app's files and our own leftovers are no fault.
    (folder / ".solid_root").write_bytes(b"app")
    (folder / ".solid_quarantine").mkdir()
    (folder / ".solid_quarantine" / "old.txt").write_bytes(b"app")
    (folder / ".madeup-0123456789abcdef.tmp").write_bytes(b"half")
    assert cli.main(args) == 0

    (folder / gone).unlink()
    (folder / altered).write_bytes(b"someone else")
    (folder / "extra.tmp").write_bytes(b"not ours")

    findings = made_up_load.check(folder, ledger)
    assert findings.missing == [gone]
    assert findings.changed == [altered]
    assert findings.unexpected == ["extra.tmp"]
    assert cli.main(args) == 1


@pytest.mark.parametrize(
    ("data", "changed"),
    [(b"one", []), (b"two", []), (b"three", ["a.txt"])],
)
def test_planned_rewrite_is_right_before_and_after(
    tmp_path: Path, data: bytes, changed: list[str]
) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    folder.mkdir()
    (folder / "a.txt").write_bytes(data)
    _hand_ledger(
        ledger,
        _line(1, "planned", "add", "a.txt", b"one"),
        _line(1, "done", "add", "a.txt", b"one"),
        _line(2, "planned", "rewrite", "a.txt", b"two"),
    )
    findings = made_up_load.check(folder, ledger)
    assert findings.changed == changed
    assert findings.missing == []
    assert findings.unexpected == []


@pytest.mark.parametrize(
    ("there", "missing", "unexpected"),
    [
        (["a.txt"], [], []),
        (["b.txt"], [], []),
        (["a.txt", "b.txt"], [], ["b.txt"]),
        ([], ["a.txt"], []),
    ],
)
def test_planned_rename_is_right_before_and_after(
    tmp_path: Path, there: list[str], missing: list[str], unexpected: list[str]
) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    folder.mkdir()
    for name in there:
        (folder / name).write_bytes(b"one")
    _hand_ledger(
        ledger,
        _line(1, "planned", "add", "a.txt", b"one"),
        _line(1, "done", "add", "a.txt", b"one"),
        _line(2, "planned", "rename", "b.txt", b"one", earlier="a.txt"),
    )
    findings = made_up_load.check(folder, ledger)
    assert findings.missing == missing
    assert findings.unexpected == unexpected
    assert findings.changed == []


@pytest.mark.parametrize(("made", "closed_as"), [(True, "done"), (False, "dropped")])
def test_run_goes_on_after_a_cut(tmp_path: Path, made: bool, closed_as: str) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    _run(folder, ledger, files=3)
    lines = ledger.read_bytes().split(b"\n")[:-1]
    last = json.loads(lines[-1])["path"]
    # The last "done" line is lost and a half-written line is left behind.
    ledger.write_bytes(b"\n".join(lines[:-1]) + b"\n" + b'{"n": 3, "sta')
    if not made:
        (folder / last).unlink()
    assert made_up_load.check(folder, ledger).faults == 0

    _run(folder, ledger, files=3)
    states = [e["state"] for e in _lines(ledger)[1:]]
    assert states == ["planned", "done", "planned", "done", "planned", closed_as]
    assert made_up_load.check(folder, ledger).faults == 0


def test_run_refuses_a_foreign_file(tmp_path: Path) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    folder.mkdir()
    (folder / "mine.txt").write_bytes(b"mine")
    with pytest.raises(made_up_load.LoadError, match="not empty"):
        _run(folder, ledger)
    assert [p.name for p in folder.iterdir()] == ["mine.txt"]
    assert not ledger.exists()


def test_run_refuses_a_folder_of_another_ledger(tmp_path: Path) -> None:
    _run(tmp_path / "a", tmp_path / "a.jsonl")
    _run(tmp_path / "b", tmp_path / "b.jsonl")
    with pytest.raises(made_up_load.LoadError, match="does not belong"):
        _run(tmp_path / "a", tmp_path / "b.jsonl")
    with pytest.raises(made_up_load.LoadError, match="already in use"):
        _run(tmp_path / "new", tmp_path / "a.jsonl")


def test_run_refuses_a_ledger_inside_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "f"
    with pytest.raises(made_up_load.LoadError, match="outside the folder"):
        _run(folder, folder / "l.jsonl")
    assert not folder.exists()


def test_run_refuses_the_home_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    with pytest.raises(made_up_load.LoadError, match="home folder"):
        _run(home, tmp_path / "l.jsonl")
    assert list(home.iterdir()) == []


def test_run_refuses_the_repository_and_a_drive_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "outer" / "repo"
    monkeypatch.setattr(made_up_load, "REPO_ROOT", repo.resolve())
    ledger = tmp_path / "l.jsonl"
    for folder in (repo, repo / "inside", tmp_path / "outer"):
        with pytest.raises(made_up_load.LoadError, match="repository"):
            made_up_load.check_run_folder(folder, ledger)
    with pytest.raises(made_up_load.LoadError, match="drive root"):
        made_up_load.check_run_folder(Path(tmp_path.anchor), ledger)


def test_file_changed_by_someone_else_is_left_alone(tmp_path: Path) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    _run(folder, ledger, files=2)
    altered = _made(folder)
    assert len(altered) == 2
    for rel in altered:
        (folder / rel).write_bytes(b"someone else")

    load = _run(folder, ledger, minutes=20, files=2)

    assert sorted(load.left_alone) == altered
    assert [(folder / rel).read_bytes() for rel in altered] == [b"someone else"] * 2
    assert load.done > 0
    assert made_up_load.check(folder, ledger).changed == altered


def test_cli_run_then_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder, ledger = tmp_path / "f", tmp_path / "l.jsonl"
    where = ["--folder", str(folder), "--ledger", str(ledger)]
    assert cli.main(["run", *where, "--minutes", "0", "--seed", "1", "--files", "4"]) == 0
    assert cli.main(["check", *where]) == 0
    assert "Expected: 4 files. Found: 4." in capsys.readouterr().out


def test_cli_check_without_a_ledger_cannot_check(tmp_path: Path) -> None:
    where = ["--folder", str(tmp_path), "--ledger", str(tmp_path.parent / "no-such.jsonl")]
    assert cli.main(["check", *where]) == 2
