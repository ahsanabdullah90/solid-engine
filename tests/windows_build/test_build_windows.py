"""The Windows build's own checks. The build itself runs on Windows."""

from __future__ import annotations

import json
import shutil
import struct
import sys
from pathlib import Path

import pytest
from app import paths

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".github" / "scripts"))

import build_windows as build
import install_windows as install
import pack_windows as pack
import update_windows as update


def program(*imports: str, delayed: tuple[str, ...] = ()) -> bytes:
    """A 64-bit Windows program that is nothing but its two import tables."""
    data = bytearray(0x1000)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)  # where the PE header is
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HH", data, 0x84, 0x8664, 1)  # x86-64, one section
    struct.pack_into("<H", data, 0x94, 240)  # size of the optional header
    optional = 0x98
    struct.pack_into("<H", data, optional, 0x20B)
    struct.pack_into("<I", data, optional + 108, 16)  # data directories
    struct.pack_into("<IIII", data, optional + 240 + 8, 0xC00, 0x1000, 0xC00, 0x400)

    def at(address: int) -> int:
        return address - 0x1000 + 0x400

    names = 0x1800
    for directory, table, line, field, wanted in (
        (1, 0x1000, 20, 12, imports),
        (13, 0x1400, 32, 4, delayed),
    ):
        struct.pack_into("<I", data, optional + 112 + 8 * directory, table if wanted else 0)
        for index, name in enumerate(wanted):
            struct.pack_into("<I", data, at(table) + line * index + field, names)
            data[at(names) : at(names) + len(name)] = name.encode("ascii")
            names += len(name) + 1
    return bytes(data)


def put(out: Path, name: str, data: bytes = b"x") -> Path:
    path = out / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_the_dlls_a_program_loads_are_read_from_it() -> None:
    data = program("KERNEL32.dll", "python312.dll", delayed=("SHLWAPI.dll",))
    assert build.dll_imports(data) == ["KERNEL32.dll", "python312.dll", "SHLWAPI.dll"]


def test_a_dll_that_a_clean_pc_lacks_fails_the_build(tmp_path: Path) -> None:
    system = ("KERNEL32.dll", "api-ms-win-crt-heap-l1-1-0.dll")
    put(tmp_path, "python/a.pyd", program(*system, delayed=("MSVCP140.dll",)))
    (problem,) = build.missing_dlls(tmp_path)
    assert "python/a.pyd" in problem and "MSVCP140.dll" in problem

    # Lying somewhere else in the folder is not enough: Windows does not look there.
    put(tmp_path, "python/Lib/x.libs/msvcp140.dll", program(*system))
    assert build.missing_dlls(tmp_path) != []
    put(tmp_path, "python/msvcp140.dll", program(*system))  # beside python.exe
    assert build.missing_dlls(tmp_path) == []


def test_a_dll_is_found_in_its_own_package_and_for_the_database(tmp_path: Path) -> None:
    site = "python/Lib/site-packages"
    put(tmp_path, f"{site}/x/_x.pyd", program("helper.dll"))
    put(tmp_path, f"{site}/x.libs/helper.dll", program("kernel32.dll"))
    assert build.missing_dlls(tmp_path) != []
    record = tmp_path / site / "x-1.0.dist-info" / "RECORD"
    record.parent.mkdir(parents=True)
    record.write_text("x/_x.pyd,,\nx.libs/helper.dll,,\n", encoding="utf-8")
    assert build.missing_dlls(tmp_path) == []

    database = "bundled/postgres/1/pkg/pginstall"
    put(tmp_path, f"{database}/bin/libpq.dll", program("kernel32.dll"))
    put(tmp_path, f"{database}/lib/postgresql/vector.dll", program("libpq.dll"))
    assert build.missing_dlls(tmp_path) == []

    # What lies beside python.exe is not found by a program of the database's.
    put(tmp_path, "python/vcruntime140.dll", program("kernel32.dll"))
    put(tmp_path, f"{database}/bin/initdb.exe", program("vcruntime140.dll"))
    (problem,) = build.missing_dlls(tmp_path)
    assert "initdb.exe" in problem


def test_a_part_without_a_licence_or_its_words_is_named() -> None:
    part = build.licence_file.Part
    parts = [part("good", "1", "MIT", ["words"]), part("mute", "1", "MIT"), part("none", "2", "")]
    assert build.licence_file.missing(parts) == [
        "mute 1: no licence text",
        "none 2: no licence named",
    ]
    assert "- good 1: MIT" in build.licence_file.render(parts[:1])


def test_python_packages_say_their_licence(tmp_path: Path) -> None:
    info = tmp_path / "x-1.0.dist-info"
    (info / "licenses").mkdir(parents=True)
    (info / "licenses" / "LICENSE").write_text("Permission is granted", encoding="utf-8")
    (info / "METADATA").write_text(
        "Name: x\nVersion: 1.0\nLicense: Copyright (c) somebody\n"
        "Classifier: License :: OSI Approved :: BSD License\n\n",
        encoding="utf-8",
    )
    (only,) = build.licence_file.python_parts(tmp_path)
    assert (only.name, only.licence, only.texts) == ("x", "BSD License", ["Permission is granted"])


def test_texts_in_a_licences_folder_count_whatever_their_names(tmp_path: Path) -> None:
    info = tmp_path / "y-1.0.dist-info"
    put(tmp_path, f"{info.name}/METADATA", b"Name: y\nVersion: 1.0\nLicense-Expression: MIT\n\n")
    put(tmp_path, f"{info.name}/licenses/BUILD_LICENSES/zlib.txt", b"Permission is granted")
    (only,) = build.licence_file.python_parts(tmp_path)
    assert only.texts == ["Permission is granted"]


def test_a_program_that_cannot_be_read_fails_the_build(tmp_path: Path) -> None:
    put(tmp_path, "python/DLLs/broken.pyd", b"MZ")
    (problem,) = build.missing_dlls(tmp_path)
    assert "cannot be read" in problem


@pytest.mark.parametrize(
    "name",
    [
        "python/Lib/site-packages/av.libs/avcodec.dll",
        "python/Lib/site-packages/av/__init__.py",
        "python/Lib/site-packages/imageio/libx264-164.dll",
        "python/libx265.dll",
        ".env",
        "backend/.env.local",
        "backend/.solid_cache/secrets/key",
        "backend/gdrive_token.json",
        "start.sh",
        "SolidEngine.bat",
        "backend/scripts/run.ps1",
        "backend/tests/test_it.py",
        "python/" + "a" * 100 + "/" + "b" * 100 + ".py",
    ],
)
def test_what_must_not_be_in_the_folder(name: str, tmp_path: Path) -> None:
    put(tmp_path, name)
    assert build.forbidden_files(tmp_path)


def test_what_may_be_in_the_folder(tmp_path: Path) -> None:
    for name in (
        ".env.example",
        "installed.json",
        "backend/app/main.py",
        "python/Lib/venv/scripts/nt/activate.bat",  # Python's own, for the add-on environments
        "python/Lib/site-packages/numpy/tests/test_it.py",
        "frontend/dist/index.html",
    ):
        put(tmp_path, name)
    assert build.forbidden_files(tmp_path) == []


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le"])
def test_a_folder_of_the_build_machine_fails_the_build(encoding: str, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    out = tmp_path / "out"
    put(out, "backend/app/clean.py", b"nothing here")
    assert build.build_paths(out, (checkout,)) == []

    put(out, "python/Lib/note.txt", f"made in {checkout}".encode(encoding))
    (problem,) = build.build_paths(out, (checkout,))
    assert "note.txt" in problem


def test_only_the_apps_own_tracked_files_are_copied(tmp_path: Path) -> None:
    files = build.app_files()

    assert {"backend/app/main.py", "backend/constraints.txt", ".env.example"} <= set(files)
    assert "backend/scripts/migrate.py" in files
    assert not any(name.startswith(("backend/tests", "tests/")) for name in files)
    assert not any(f"backend/scripts/{script}" in files for script in build.DEV_SCRIPTS)
    assert "backend/app/supervisor/lock.py" in files  # the app's own, whatever its name

    build.copy_app(tmp_path)
    assert build.forbidden_files(tmp_path) == []


def test_the_folder_is_an_installed_app_and_not_a_clone(tmp_path: Path) -> None:
    out = tmp_path / "program"
    out.mkdir()
    build.write_install_note(out)

    note = json.loads((out / "installed.json").read_text(encoding="utf-8"))
    assert note["installed"] is True and "+" in note["version"]
    home = paths.data_home(out, {"LOCALAPPDATA": str(tmp_path / "local")})
    assert home == tmp_path / "local" / paths.DATA_FOLDER
    assert set(paths.CLONE_FILES) <= set(build.CLONE_LAUNCHERS)


def test_it_builds_only_on_windows_and_into_an_empty_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(build.sys, "platform", "linux")
    assert build.main([str(tmp_path / "out")]) == 1
    assert "runs on Windows" in capsys.readouterr().out

    monkeypatch.setattr(build.sys, "platform", "win32")
    kept = put(tmp_path, "out/something", b"the owner's")
    assert build.main([str(tmp_path / "out")]) == 1
    assert kept.read_bytes() == b"the owner's"


def test_uninstalling_the_package_cannot_reach_the_data() -> None:
    # Velopack removes %LOCALAPPDATA%\<pack id>. Windows takes no account of letter case.
    assert pack.PACK_ID.casefold() != paths.DATA_FOLDER.casefold()


def test_the_package_is_made_from_the_built_folder_with_three_numbers(tmp_path: Path) -> None:
    command = pack.command(tmp_path / "vpk.dll", tmp_path / "built", tmp_path / "out")

    assert command[command.index("--packVersion") + 1].count(".") == 2
    assert "+" not in pack.version()
    assert command[command.index("--mainExe") + 1] == "SolidEngine.exe"
    assert "--skip-updates" in command
    # -f would download runtimes on the person's PC; a signing word would need a key.
    assert not [word for word in command if word == "-f" or word.startswith("--sign")]


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "0.0.0.0", "::", "::1%0"])
def test_a_connection_that_stays_on_this_computer_is_not_counted(address: str) -> None:
    assert install.local(address)


@pytest.mark.parametrize("address", ["1.1.1.1", "192.168.1.10", "2606:4700::1111", "nonsense"])
def test_any_other_connection_is_counted(address: str) -> None:
    assert not install.local(address)


def test_the_big_file_must_be_in_exactly_one_place_and_unchanged(tmp_path: Path) -> None:
    original = tmp_path / "big.bin"
    original.write_bytes(b"content")
    sha256 = install.digest(original)
    assert install.where_is_it(tmp_path, sha256) == "in place"

    aside = tmp_path / ".solid_quarantine" / "vault_originals" / "x_big.bin"
    aside.parent.mkdir(parents=True)
    aside.write_bytes(b"content")
    with pytest.raises(SystemExit, match="2 places"):
        install.where_is_it(tmp_path, sha256)
    original.unlink()
    assert install.where_is_it(tmp_path, sha256) == "sealed"

    (tmp_path / ".solid_vault").mkdir()
    (tmp_path / ".solid_vault" / "x.sldvlt.tmp").write_bytes(b"half")
    with pytest.raises(SystemExit, match="half-written"):
        install.where_is_it(tmp_path, sha256)
    aside.unlink()
    with pytest.raises(SystemExit, match="0 places"):
        install.where_is_it(tmp_path, sha256)


def test_the_update_test_adds_a_database_step_after_the_last_one(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    versions = tmp_path / update.VERSIONS
    shutil.copytree(repo / update.VERSIONS, versions)
    head = update.head_revision(versions)

    update.add_step(tmp_path, "update_probe")

    assert update.head_revision(versions) == "update_probe"
    assert f'down_revision = "{head}"' in (versions / "update_probe.py").read_text(encoding="utf-8")


def test_the_parts_list_holds_every_part_and_is_the_same_twice() -> None:
    part = build.licence_file.Part
    parts = [part("good", "1", "MIT", ["text"]), part("Database", "", "PostgreSQL", ["text"])]
    said = build.licence_file.parts_list(parts, "2.0.0")
    assert said == build.licence_file.parts_list(parts, "2.0.0")
    listed = json.loads(said)
    assert listed["metadata"]["component"]["version"] == "2.0.0"
    assert [(c["name"], c.get("version")) for c in listed["components"]] == [
        ("good", "1"),
        ("Database", None),
    ]
