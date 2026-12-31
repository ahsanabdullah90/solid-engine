"""The installer's licence list: every part in the folder, its licence and the licence's words.

Python and npm packages say it themselves; their words are taken from the folder and from
``node_modules``. The database, Redis and the libraries built into them ship no licence files, so
their texts are fetched from each project at a named version and checked by SHA-256. A part whose
licence or words cannot be found fails the build.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from email.parser import Parser
from pathlib import Path

RAW = "https://raw.githubusercontent.com/"
LICENCE_NAMES = ("licen", "copying", "copyright", "notice", "ofl")


@dataclass
class Part:
    name: str
    version: str
    licence: str
    texts: list[str] = field(default_factory=list)


# (address after RAW, SHA-256, size)
Source = tuple[str, str, int]

GPL3: Source = (
    "gcc-mirror/gcc/releases/gcc-14.2.0/COPYING3",
    "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
    35147,
)
LGPL3: Source = (
    "msys2/msys2-runtime/msys2-3.5.4/winsup/COPYING.LIB",
    "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768",
    7651,
)
CYGWIN: Source = (
    "msys2/msys2-runtime/msys2-3.5.4/winsup/CYGWIN_LICENSE",
    "794433752103cf4bbb4a84a1bdb8fbc150abb1762704bb35fecc9f7f820be984",
    1458,
)
GCC_EXCEPTION: Source = (
    "gcc-mirror/gcc/releases/gcc-14.2.0/COPYING.RUNTIME",
    "9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74",
    3324,
)
OPENSSL: Source = (
    "openssl/openssl/openssl-3.6.3/LICENSE.txt",
    "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a",
    10175,
)
# Programs that are not packages: (name, licence, their texts).
PROGRAMS: tuple[tuple[str, str, tuple[Source, ...]], ...] = (
    (
        "Velopack (Setup.exe and Update.exe of the installer)",
        "MIT",
        (
            (
                "velopack/velopack/92d6a1c91716729d449034df5c50307dcce39493/LICENSE",
                "91845db83551c877ebbb1118e0fb92e4e527290d23b995c55dcd438b3293943f",
                1091,
            ),
        ),
    ),
    (
        "PostgreSQL",
        "PostgreSQL",
        (
            (
                "postgres/postgres/REL_16_15/COPYRIGHT",
                "3d6af92ff8a4c2cdf69afb1cf44edea727922f5cd0cf8b5f72b11cdecac8fdfd",
                1198,
            ),
        ),
    ),
    (
        "Redis (a build from redis-windows)",
        "RSALv2 or SSPLv1",
        (
            (
                "redis/redis/7.4.11/LICENSE.txt",
                "abffee3703161c0a6a0cd7f635b2c1ebb3b81bd199e9d18ea89652d678ae4287",
                37493,
            ),
        ),
    ),
    (
        "MSYS2 runtime (msys-2.0.dll, with Redis)",
        "LGPL-3.0 with the Cygwin linking exception",
        (CYGWIN, LGPL3, GPL3),
    ),
    (
        "GCC runtime libraries (with Redis and inside PostgreSQL's programs)",
        "GPL-3.0 with the GCC Runtime Library Exception",
        (GCC_EXCEPTION, GPL3),
    ),
    ("OpenSSL (with Redis and inside PostgreSQL's programs)", "Apache-2.0", (OPENSSL,)),
    (
        "zlib (inside PostgreSQL's programs)",
        "Zlib",
        (
            (
                "madler/zlib/v1.2.13/LICENSE",
                "845efc77857d485d91fb3e0b884aaa929368c717ae8186b66fe1ed2495753243",
                1002,
            ),
        ),
    ),
    (
        "ICU (inside PostgreSQL's programs)",
        "Unicode-3.0",
        (
            (
                "unicode-org/icu/release-76-1/LICENSE",
                "01edac20612b1e590c1c1cfb02b7218c6adc7b0a944eda7a1e03aeee10725aed",
                26487,
            ),
        ),
    ),
    (
        "libxml2 (inside PostgreSQL's programs)",
        "MIT",
        (
            (
                "GNOME/libxml2/v2.13.5/Copyright",
                "c99aae1afe013e50b8b3701e089222b351258043c3025b64053a233fd25b4be7",
                1273,
            ),
        ),
    ),
    (
        "Zstandard (inside PostgreSQL's programs)",
        "BSD-3-Clause",
        (
            (
                "facebook/zstd/v1.5.6/LICENSE",
                "7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8",
                1549,
            ),
        ),
    ),
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").strip()


def _licence_files(folder: Path) -> list[str]:
    # A package's ``licenses`` folder holds licence texts whatever their names are.
    declared = folder / "licenses"
    return [
        read(path)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
        and (path.name.lower().startswith(LICENCE_NAMES) or declared in path.parents)
        and path.suffix.lower() not in (".py", ".pyc")
    ]


def python_parts(site_packages: Path) -> list[Part]:
    parts = []
    for info in sorted(site_packages.glob("*.dist-info")):
        said = Parser().parsestr(read(info / "METADATA"), headersonly=True)
        classifiers = [
            line.rsplit("::", 1)[-1].strip()
            for line in said.get_all("Classifier", [])
            if line.startswith("License ::") and line.strip() != "License :: OSI Approved"
        ]
        old = (said.get("License") or "").strip()
        texts = _licence_files(info)
        if not texts and "\n" in old:
            texts = [old]  # some put the whole text in the field
        licence = (
            said.get("License-Expression")
            or " and ".join(classifiers)
            or (old.splitlines()[0] if old and len(old.splitlines()[0]) <= 100 else "")
        )
        parts.append(Part(said.get("Name", info.name), said.get("Version", "?"), licence, texts))
    return parts


def npm_parts(frontend: Path) -> list[Part]:
    """What goes into the built screens: the lock file's packages that are not for development."""
    lock = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))
    parts = []
    for where, entry in sorted(lock["packages"].items()):
        if not where.startswith("node_modules/") or entry.get("dev") or entry.get("devOptional"):
            continue
        folder = frontend / where
        if entry.get("optional") and not folder.is_dir():
            continue
        name = where.rsplit("node_modules/", 1)[1]
        parts.append(
            Part(name, entry.get("version", "?"), entry.get("license", ""), _licence_files(folder))
        )
    return parts


def render(parts: list[Part]) -> str:
    listed = "\n".join(f"- {p.name} {p.version}: {p.licence}" for p in parts)
    texts = []
    for part in parts:
        head = f"{part.name} {part.version} ({part.licence})"
        texts.append(f"{'=' * 78}\n{head}\n{'=' * 78}\n\n" + "\n\n".join(part.texts))
    return f"Solid Engine includes these parts.\n\n{listed}\n\n" + "\n\n".join(texts) + "\n"


def missing(parts: list[Part]) -> list[str]:
    return [
        f"{p.name} {p.version}: {'no licence named' if not p.licence else 'no licence text'}"
        for p in parts
        if not p.licence or not p.texts
    ]


def parts_list(parts: list[Part], version: str) -> str:
    """The same parts as a CycloneDX list, for a program to read.

    No date and no serial number: two builds of one version must give the same file.
    """
    listed = [
        {
            "type": "library",
            "name": part.name,
            **({"version": part.version} if part.version else {}),
            "licenses": [{"license": {"name": part.licence}}],
        }
        for part in parts
    ]
    document = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {"type": "application", "name": "Solid Engine", "version": version}
        },
        "components": listed,
    }
    return json.dumps(document, indent=1) + "\n"
