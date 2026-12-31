"""Build the folder the Windows installer will pack: the app with its own Python and libraries.

    python .github/scripts/build_windows.py <new or empty output folder>

Windows x86-64 only. It needs git, Node and the backend's libraries, and it uploads nothing.
Everything it downloads is checked: Python by its SHA-256, the libraries by the hashes in
``requirements-bundle.txt``, the screen libraries by ``package-lock.json``, the database, Redis
and the licence texts by their SHA-256.

The folder then has to pass every check, or the build fails.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Iterator
from pathlib import Path

import licence_file

ROOT = Path(__file__).resolve().parents[2]
LICENCES = "LICENSES.txt"
PARTS = "parts.cdx.json"  # the same list, in a form programs read (CycloneDX)

# python-build-standalone; the SHA-256 is the one its release publishes in SHA256SUMS.
PYTHON_RELEASE = "20261026"
PYTHON_ARCHIVE = (
    f"cpython-3.12.16+{PYTHON_RELEASE}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
)
PYTHON_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/"
    f"{PYTHON_RELEASE}/{PYTHON_ARCHIVE.replace('+', '%2B')}"
)
PYTHON_SHA256 = "1f2ab53880fc67ea323398c6388e05af28addc99a8e389209f08a51fdff4b149"
PYTHON_SIZE = 22_014_416

# What the running app reads from its program folder. Only files git tracks are copied, so
# nothing that is merely lying in this checkout (a .env, a cache) can get in.
APP_PATHS = (
    ".env.example",
    "backend/alembic",
    "backend/alembic.ini",
    "backend/app",
    "backend/constraints.txt",
    "backend/scripts",
)
# Scripts for working on the app. Every other script in backend/scripts goes in.
DEV_SCRIPTS = frozenset(
    {
        "check_bundle.py",
        "lock.py",
        "openapi.py",
        "refresh_libs.py",
        "run_all_checks.py",
        "verify_wiring.py",
    }
)
# A clone's launchers. The app takes a folder that holds one for a clone (app/paths.py).
CLONE_LAUNCHERS = ("start.sh", "SolidEngine.bat", "start.ps1")

# The DLLs a program in the folder may need that are not in the folder: these are part of every
# Windows 10 and 11. msvcp140.dll and its like are not, and have to be in the folder.
WINDOWS_DLLS = frozenset(
    f"{name}.dll"
    for name in (
        "advapi32 bcrypt bcryptprimitives cabinet cfgmgr32 comctl32 comdlg32 crypt32 dbghelp "
        "dnsapi gdi32 imm32 iphlpapi kernel32 kernelbase mpr msi msvcrt mswsock ncrypt netapi32 "
        "normaliz ntdll ole32 oleaut32 pdh powrprof propsys psapi rpcrt4 secur32 setupapi "
        "shell32 shlwapi ucrtbase user32 userenv version winhttp wininet winmm wldap32 ws2_32 "
        "wtsapi32"
    ).split()
)
WINDOWS_DLL_PREFIXES = ("api-ms-win-", "ext-ms-")

# A DLL that Windows would not find by the rules in `missing_dlls`, by file name, and why it is
# found all the same.
DLL_EXCEPTIONS: dict[str, str] = {}

# Windows stops at 260 letters. The program goes under the user's AppData, and a Windows account
# name is at most 20 letters.
INSTALL_ROOT = "C:\\Users\\" + "x" * 20 + "\\AppData\\Local\\SolidEngine\\current\\"
MAX_INSIDE = 259 - len(INSTALL_ROOT)


class BuildError(RuntimeError):
    """The build stopped: the message says why."""


def run(*command: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(
        command, check=False, cwd=cwd, env=env, capture_output=True, text=True, errors="replace"
    )
    if done.returncode != 0:
        raise BuildError(f"{' '.join(command)} failed:\n{done.stdout[-4000:]}{done.stderr[-4000:]}")
    return done.stdout.strip()


def fetch_python(out: Path, work: Path) -> Path:
    """Unpack the pinned Python into ``out/python`` and return its program."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.services.local_runtime import _fetch_checked

    archive = work / "python.tar.gz"
    _fetch_checked(PYTHON_URL, archive, PYTHON_SHA256, PYTHON_SIZE)
    with tarfile.open(archive) as packed:
        packed.extractall(work / "unpacked", filter="data")
    shutil.move(work / "unpacked" / "python", out / "python")
    return out / "python" / "python.exe"


def check_venv(python: Path, work: Path) -> None:
    """Add-ons are installed into an environment made from this Python: it must be able to."""
    run(str(python), "-I", "-B", "-m", "venv", str(work / "venv"))
    run(str(work / "venv" / "Scripts" / "python.exe"), "-I", "-B", "-m", "pip", "--version")


def install_libraries(python: Path) -> None:
    run(
        str(python),
        *("-I", "-B", "-m", "pip", "install", "--no-compile", "--disable-pip-version-check"),
        *("--no-warn-script-location", "--require-hashes", "--only-binary", ":all:"),
        *("-r", str(ROOT / "backend" / "requirements-bundle.txt")),
    )
    drop_launchers(python.parent)


def drop_launchers(python_folder: Path) -> None:
    """pip's launchers hold the build machine's path and the time. The app runs `python -m`.

    Their lines go from each package's RECORD too: the hashes in them differ with every build.
    """
    for launcher in (python_folder / "Scripts").iterdir():
        if launcher.is_file():
            launcher.unlink()
    for record in (python_folder / "Lib" / "site-packages").glob("*.dist-info/RECORD"):
        rows = record.read_bytes().splitlines(keepends=True)
        kept = [row for row in rows if not row.startswith(b"../../Scripts/")]
        if kept != rows:
            record.write_bytes(b"".join(kept))


def fetch_servers(out: Path) -> None:
    """The database and Redis, where the installed app looks for them (app/paths.py)."""
    from app.services import local_runtime

    local_runtime.download_postgres(out / "bundled" / "postgres" / local_runtime.PG_FILES_FOLDER)
    local_runtime.fetch_redis(out / "bundled" / "redis")


def write_licences(out: Path, work: Path) -> None:
    """One file with every part in the folder and its licence."""
    from app.services.local_runtime import _fetch_checked

    def fetched(source: licence_file.Source) -> str:
        address, sha256, size = source
        target = work / "licences" / sha256
        target.parent.mkdir(exist_ok=True)
        if not target.is_file():
            _fetch_checked(licence_file.RAW + address, target, sha256, size)
        return target.read_text(encoding="utf-8", errors="replace").strip()

    python = out / "python"
    project = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    ours = project["project"]["name"]
    parts = [
        licence_file.Part("Python", "3.12", "PSF-2.0", [licence_file.read(python / "LICENSE.txt")])
    ]
    parts += [
        p for p in licence_file.python_parts(python / "Lib" / "site-packages") if p.name != ours
    ]
    parts += licence_file.npm_parts(ROOT / "frontend")
    parts += [
        licence_file.Part(name, "", licence, [fetched(source) for source in sources])
        for name, licence, sources in licence_file.PROGRAMS
    ]
    pgvector = next((out / "bundled" / "postgres").rglob("pginstall/LICENSE"))
    parts.append(licence_file.Part("pgvector", "", "PostgreSQL", [licence_file.read(pgvector)]))
    fonts = sorted((ROOT / "frontend" / "public" / "licenses").glob("*.txt"))
    parts += [
        licence_file.Part(f"Font {font.stem}", "", "OFL-1.1", [licence_file.read(font)])
        for font in fonts
    ]
    if problems := licence_file.missing(parts):
        raise BuildError("The licence list is not complete:\n" + "\n".join(problems))
    (out / LICENCES).write_text(licence_file.render(parts), encoding="utf-8")
    version = project["project"]["version"]
    (out / PARTS).write_text(licence_file.parts_list(parts, version), encoding="utf-8")
    # In the build's log too, for whoever reviews what goes into the installer.
    print("\n".join(f"  {p.name} {p.version}: {p.licence}" for p in parts), flush=True)


def app_files() -> list[str]:
    listed = run("git", "ls-files", "-z", "--", *APP_PATHS, cwd=ROOT).split("\0")
    kept = []
    for name in filter(None, listed):
        folder, _, last = name.rpartition("/")
        if folder == "backend/scripts" and last in DEV_SCRIPTS:
            continue
        kept.append(name)
    return kept


def copy_app(out: Path) -> None:
    for name in app_files():
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)


def build_screens(out: Path) -> None:
    npm = shutil.which("npm")
    if npm is None:
        raise BuildError("Node is needed to build the screens.")
    frontend = ROOT / "frontend"
    # No package's own install script runs on the build machine.
    run(npm, "ci", "--ignore-scripts", cwd=frontend)
    run(npm, "run", "build", cwd=frontend)
    shutil.copytree(frontend / "dist", out / "frontend" / "dist")


def compile_launcher(out: Path, work: Path) -> None:
    """Build ``SolidEngine.exe`` with the compiler of the Visual Studio on this machine."""
    installers = os.environ.get("PROGRAMFILES(X86)", "")
    vswhere = Path(installers) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.is_file():
        raise BuildError("Visual Studio's C compiler is needed to build SolidEngine.exe.")
    studio = run(str(vswhere), "-latest", "-products", "*", "-property", "installationPath")
    script = work / "launcher.bat"
    script.write_text(
        f'@call "{studio}\\VC\\Auxiliary\\Build\\vcvars64.bat" >nul || exit /b 1\n'
        "cl /nologo /W4 /WX /O2 /MT /DUNICODE /D_UNICODE "
        f'/Fo"{work / "launcher.obj"}" /Fe"{out / "SolidEngine.exe"}" '
        f'"{ROOT / "packaging" / "launcher" / "launcher.c"}" '
        "/link /Brepro /SUBSYSTEM:WINDOWS user32.lib shell32.lib\n",  # no time in the program
        encoding="mbcs",
    )
    run("cmd.exe", "/d", "/c", str(script))


def app_version() -> str:
    """Different for every commit: an installed app checks its add-ons again when it changes."""
    project = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    commit = run("git", "rev-parse", "--short=12", "HEAD", cwd=ROOT)
    return f"{project['project']['version']}+{commit}"


def write_install_note(out: Path) -> None:
    note = {"installed": True, "version": app_version()}
    (out / "installed.json").write_text(json.dumps(note) + "\n", encoding="utf-8")


def compile_all(python: Path, out: Path) -> None:
    """Every .pyc now, so that the installed app writes nothing into its program folder.

    A .pyc made this way is used without looking at the file's time, which an installer may
    change, and holds no path of the build machine. The hash seed is fixed because the order of a
    set written into a .pyc follows it: two builds of one commit would differ. So not ``-I``,
    which would ignore the seed; this machine's other Python settings are left out by hand. One
    file after another, too: with several workers, what a .pyc holds depends on what its worker
    had compiled before.
    """
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    run(
        str(python),
        *("-s", "-P", "-B", "-m", "compileall", "-q", "-f"),
        *("--invalidation-mode", "unchecked-hash", "-s", str(out), "-p", "."),
        # What Python imports from. python/tcl holds old .py files that are not Python 3.
        str(out / "python" / "Lib"),
        str(out / "backend"),
        env={**env, "PYTHONHASHSEED": "0"},
    )


def snapshot(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


def check_runs(python: Path, out: Path, work: Path) -> None:
    """The app imports and reads files on what is in the folder, and writes nothing into it."""
    before = snapshot(out)
    script = out / "backend" / "scripts" / "check_bundle.py"
    shutil.copyfile(ROOT / "backend" / "scripts" / "check_bundle.py", script)
    try:
        run(
            str(python),
            *("-I", "-B", str(script)),
            cwd=work,
            env={**os.environ, "LOCALAPPDATA": str(work / "appdata"), "ENABLE_LOCAL_GPU": "false"},
        )
    finally:
        script.unlink()
    changed = sorted(set(before.items()) ^ set(snapshot(out).items()))
    if changed:
        raise BuildError(f"The app wrote into its program folder: {changed[:5]}")


def dll_imports(data: bytes) -> list[str]:
    """The DLLs a Windows program loads, from its import and delay-import tables."""
    header = struct.unpack_from("<I", data, 0x3C)[0]
    if data[:2] != b"MZ" or data[header : header + 4] != b"PE\0\0":
        raise ValueError("not a Windows program")
    sections, optional_size = (
        struct.unpack_from("<H", data, header + 6)[0],
        struct.unpack_from("<H", data, header + 20)[0],
    )
    optional = header + 24
    directories = optional + (112 if struct.unpack_from("<H", data, optional)[0] == 0x20B else 96)
    table = [
        struct.unpack_from("<IIII", data, optional + optional_size + 40 * index + 8)
        for index in range(sections)
    ]

    def offset(address: int) -> int:
        for virtual_size, start, raw_size, raw in table:
            if start <= address < start + max(virtual_size, raw_size):
                return address - start + raw
        raise ValueError("an address outside the file")

    names = []
    count = struct.unpack_from("<I", data, directories - 4)[0]
    # Directory 1 is the import table (20 bytes a line, name at 12), 13 the delayed one (32, 4).
    for index, line, field in ((1, 20, 12), (13, 32, 4)):
        address = struct.unpack_from("<I", data, directories + 8 * index)[0] if index < count else 0
        at = offset(address) if address else None
        while at is not None and (name := struct.unpack_from("<I", data, at + field)[0]):
            start = offset(name)
            names.append(data[start : data.index(b"\0", start)].decode("ascii"))
            at += line
    return names


def _files(out: Path) -> Iterator[tuple[Path, str]]:
    for path in sorted(out.rglob("*")):
        if path.is_file():
            yield path, path.relative_to(out).as_posix()


def _packages(out: Path) -> dict[str, str]:
    """Which Python package each file under site-packages came with, by its RECORD."""
    owner = {}
    site = out / "python" / "Lib" / "site-packages"
    for record in site.glob("*.dist-info/RECORD"):
        for row in csv.reader(record.read_text(encoding="utf-8").splitlines()):
            if row:
                owner[f"python/Lib/site-packages/{row[0]}".lower()] = record.parent.name
    return owner


def _found(user: str, dll: str, owner: dict[str, str]) -> bool:
    """Whether Windows finds `dll` for the program or library `user` (both paths in the folder,
    lower case): beside it, for Python's own modules beside python.exe, in the same package (which adds its own ``.libs``
    folder itself), or for the database's own libraries beside postgres.exe."""
    folder = dll.rpartition("/")[0]
    if folder == user.rpartition("/")[0]:
        return True
    # python.exe's folders are searched only by a python process, not by postgres or redis.
    if user.startswith("python/") and folder in ("python", "python/dlls"):
        return True
    if user in owner and owner.get(dll) == owner[user]:
        return True
    database, inside, _ = user.partition("/pginstall/")
    return bool(inside) and folder == f"{database}/pginstall/bin"


def missing_dlls(out: Path) -> list[str]:
    programs = [
        (path, name)
        for path, name in _files(out)
        if path.suffix.lower() in (".exe", ".dll", ".pyd")
    ]
    there: dict[str, list[str]] = {}
    for path, name in programs:
        there.setdefault(path.name.lower(), []).append(name.lower())
    owner = _packages(out)
    problems = []
    for path, name in programs:
        try:
            needed = dll_imports(path.read_bytes())
        except (ValueError, struct.error) as exc:
            problems.append(f"{name}: its imports cannot be read ({exc})")
            continue
        for dll in needed:
            wanted = dll.lower()
            if wanted in WINDOWS_DLLS or wanted.startswith(WINDOWS_DLL_PREFIXES):
                continue
            if wanted in DLL_EXCEPTIONS:
                continue
            if not any(_found(name.lower(), at, owner) for at in there.get(wanted, [])):
                problems.append(
                    f"{name}: needs {dll}, which is not where Windows would look for it and is "
                    "not part of Windows"
                )
    return problems


def forbidden_files(out: Path) -> list[str]:
    """GPL video libraries, secrets, a clone's launchers and paths too long for Windows."""
    problems = []
    for _, name in _files(out):
        parts = name.lower().split("/")
        last = parts[-1]
        if {"av", "av.libs"} & set(parts[:-1]) or "x264" in name.lower() or "x265" in name.lower():
            problems.append(f"{name}: the GPL video libraries do not go into the installer")
        secret_env = last == ".env" or (last.startswith(".env.") and last != ".env.example")
        if secret_env or last == "gdrive_token.json" or any(p.startswith(".solid_") for p in parts):
            problems.append(f"{name}: settings, secrets and app data do not go into the installer")
        ours = parts[0] != "python"
        if ours and (
            last in {launcher.lower() for launcher in CLONE_LAUNCHERS}
            or last.endswith((".bat", ".ps1", ".sh"))
            or "tests" in parts
        ):
            problems.append(f"{name}: launch scripts and tests are not part of the installed app")
        if len(name) > MAX_INSIDE:
            problems.append(f"{name}: its path is too long for Windows once installed")
    return problems


def build_paths(out: Path, folders: tuple[Path, ...]) -> list[str]:
    """No file may name a folder of the build machine."""
    needles = set()
    for folder in folders:
        for text in (str(folder), folder.as_posix(), str(folder).replace("\\", "\\\\")):
            needles |= {text.encode("utf-8"), text.encode("utf-16-le")}
    problems = []
    for path, name in _files(out):
        data = path.read_bytes()
        if any(needle in data for needle in needles):
            problems.append(f"{name}: names a folder of the build machine")
    return problems


def build(out: Path) -> None:
    if sys.platform != "win32":
        raise BuildError("The Windows build runs on Windows.")
    out = out.resolve()
    if out.exists() and any(out.iterdir()):
        raise BuildError(f"{out} is not empty. Give a new or empty folder.")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch).resolve()
        print("Python...", flush=True)
        python = fetch_python(out, work)
        check_venv(python, work)
        print("Libraries...", flush=True)
        install_libraries(python)
        print("The database and Redis...", flush=True)
        fetch_servers(out)
        print("The app and its screens...", flush=True)
        copy_app(out)
        build_screens(out)
        write_install_note(out)
        compile_launcher(out, work)
        write_licences(out, work)
        print("Compiling...", flush=True)
        compile_all(python, out)
        print("Checks...", flush=True)
        check_runs(python, out, work)
        problems = forbidden_files(out) + missing_dlls(out) + build_paths(out, (ROOT, out, work))
    if problems:
        shown = "\n".join(problems[:40])
        raise BuildError(f"{len(problems)} problems in the built folder:\n{shown}")
    size = sum(path.stat().st_size for path, _ in _files(out))
    print(f"Built {out}: {size // 1_000_000} MB, version {app_version()}. Nothing was uploaded.")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    try:
        build(Path(argv[0]))
    except BuildError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
