"""Build pgvector for the pinned PostgreSQL files, so that it runs on any x86-64 processor.

    python .github/scripts/pgvector_build.py <output folder>

The pgvector inside the pinned PostgreSQL archive was compiled for its build machine's processor
and crashes on others. This compiles the upstream tag, checked against its commit, with no
processor-specific flag (OPTFLAGS=""), against the archive's own headers. It writes one zip:
lib/postgresql/vector.(so|dll), share/postgresql/extension/vector*, LICENSE.

Needs git, gcc (on Windows MSYS2's UCRT64 gcc on PATH) and the backend's libraries.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import local_runtime as runtime  # noqa: E402

REPOSITORY = "https://github.com/pgvector/pgvector"
TAG = "v0.8.7"
COMMIT = "f37c13f68b57d2c3472b2214fbcff699d6d34876"
WINDOWS = sys.platform == "win32"
# pgvector's Makefile with OPTFLAGS="": the flags it and PostgreSQL add, and the oldest x86-64.
CFLAGS = [
    "-O2",
    "-march=x86-64",
    "-mtune=generic",
    "-fno-strict-aliasing",
    "-fwrapv",
    "-fexcess-precision=standard",
    "-ftree-vectorize",
    "-fassociative-math",
    "-fno-signed-zeros",
    "-fno-trapping-math",
]


def run(*command: str, cwd: Path | None = None) -> str:
    done = subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def headers(work: Path) -> Path:
    """The server headers (and, on Windows, the import library) from the pinned archive."""
    path, sha256, size = runtime.PG_ARCHIVES[runtime._platform_key()]
    archive = work / "server.whl"
    runtime._fetch_checked(runtime.PG_FILES_HOST + path, archive, sha256, size)
    wanted = (f"{runtime._PG_PREFIX}include/", f"{runtime._PG_PREFIX}lib/libpostgres.a")
    runtime._unpack(archive, work / "server", lambda name: name.startswith(wanted))
    return work / "server" / runtime._PG_PREFIX


def source(work: Path) -> Path:
    folder = work / "pgvector"
    run("git", "clone", "--quiet", "--depth", "1", "--branch", TAG, REPOSITORY, str(folder))
    found = run("git", "rev-parse", "HEAD", cwd=folder)
    if found != COMMIT:
        raise SystemExit(f"{TAG} is at {found}, not the pinned {COMMIT}.")
    return folder


def compile_library(server: Path, vector: Path, work: Path) -> Path:
    include = server / "include"
    paths = [include / "postgresql" / "server", include / "postgresql" / "internal", include]
    if WINDOWS:
        paths.insert(1, include / "postgresql" / "server" / "port" / "win32")
    # The temporary folder's name must not end up in the library: the same source, the same file.
    steady = f"-ffile-prefix-map={work}=."
    flags = [*CFLAGS, steady, *([] if WINDOWS else ["-fPIC"]), *(f"-I{p}" for p in paths)]
    objects = []
    for code in sorted((vector / "src").glob("*.c")):
        made = work / f"{code.stem}.o"
        run("gcc", "-c", *flags, str(code), "-o", str(made))
        objects.append(str(made))
    if WINDOWS:
        library = work / "vector.dll"
        link = ["-static-libgcc", "-Wl,--export-all-symbols", "-Wl,--no-insert-timestamp"]
        # Not stripped: cpu_check.py needs the names of the functions.
        run("gcc", "-shared", *link, *objects, str(server / "lib" / "libpostgres.a"),
            "-o", str(library))  # fmt: skip
    else:
        library = work / "vector.so"
        run("gcc", "-shared", *objects, "-lm", "-o", str(library))
    return library


def pack(library: Path, vector: Path, target: Path) -> None:
    version = runtime.PGVECTOR_VERSION
    extension = "share/postgresql/extension"
    members = {
        f"lib/postgresql/{library.name}": library,
        f"{extension}/vector.control": vector / "vector.control",
        f"{extension}/vector--{version}.sql": vector / "sql" / "vector.sql",
        "LICENSE": vector / "LICENSE",
    }
    for upgrade in sorted((vector / "sql").glob("vector--*--*.sql")):
        members[f"{extension}/{upgrade.name}"] = upgrade
    if f"default_version = '{version}'" not in (vector / "vector.control").read_text():
        raise SystemExit(f"The source is not version {version}.")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, path in members.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if path == library else 0o100644) << 16
            zf.writestr(info, path.read_bytes())


def main(argv: list[str]) -> int:
    output = Path(argv[0]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    system, machine = runtime._platform_key()
    target = (
        output
        / f"pgvector-{runtime.PGVECTOR_VERSION}-pg{runtime.PG_FILES_VERSION}-{system}-{machine}.zip"
    )
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        vector = source(work)
        library = compile_library(headers(work), vector, work)
        pack(library, vector, target)
    content = target.read_bytes()
    print(f"compiler: {run('gcc', '--version').splitlines()[0]}")
    print(f"pack: {target.name}")
    print(f"sha256: {hashlib.sha256(content).hexdigest()}")
    print(f"size: {len(content)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
