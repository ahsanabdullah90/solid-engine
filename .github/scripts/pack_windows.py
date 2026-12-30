"""Make ``Setup.exe`` with Velopack from the folder ``build_windows.py`` made.

    python .github/scripts/pack_windows.py <built folder> <empty folder for the result>

``vpk`` is fetched at a pinned version and checked by hash. It is told not to look for its own
updates, nothing is signed and nothing is uploaded. Needs the .NET runtime of this machine.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACK_ID = "SolidEngine"  # the install folder under %LOCALAPPDATA%. Never SolidEngineData.
VPK_VERSION = "1.2.161"
VPK_URL = f"https://api.nuget.org/v3-flatcontainer/vpk/{VPK_VERSION}/vpk.{VPK_VERSION}.nupkg"
VPK_SHA256 = "ac9be73846d9a7a76483f8684abd1503cd50703b992727429dcdc045589c5e08"
VPK_SIZE = 146897348


def version() -> str:
    """Velopack orders versions by these three numbers: a commit id in it would not count."""
    project = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    return project["project"]["version"]


def command(vpk: Path, built: Path, out: Path, number: str | None = None) -> list[str]:
    return [
        *("dotnet", str(vpk), "--skip-updates", "pack"),
        *("--packId", PACK_ID, "--packVersion", number or version(), "--packTitle", "Solid Engine"),
        *("--packDir", str(built), "--mainExe", "SolidEngine.exe"),
        *("--shortcuts", "Desktop,StartMenuRoot", "--noPortable", "--outputDir", str(out)),
    ]


def pack(built: Path, out: Path, number: str | None = None) -> Path:
    """Returns the installer. ``number`` is for the update test's own packages."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.services.local_runtime import _fetch_checked

    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit(f"{out} is not empty. Give a new or empty folder.")
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        package = work / "vpk.nupkg"
        _fetch_checked(VPK_URL, package, VPK_SHA256, VPK_SIZE)
        with zipfile.ZipFile(package) as packed:
            packed.extractall(work / "vpk")
        vpk = work / "vpk" / "tools" / "net8.0" / "any" / "vpk.dll"
        env = {**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_ROLL_FORWARD": "Major"}
        subprocess.run(command(vpk, built, out, number), check=True, env=env, timeout=1500)
    check_card_can_read(next(out.glob("*-full.nupkg")))
    installers = list(out.glob("*Setup.exe"))
    if len(installers) != 1:
        raise SystemExit(f"No single installer was made: {[p.name for p in out.iterdir()]}")
    print(f"Made {installers[0].name}, {installers[0].stat().st_size // 1_000_000} MB.")
    return installers[0]


def check_card_can_read(package: Path) -> None:
    """The update card reads the release text and the database steps inside the package."""
    from app.version import IN_PACKAGE, MIGRATIONS, NOTES_NAME, newest_migration

    with zipfile.ZipFile(package) as packed:
        names = packed.namelist()
    folder = IN_PACKAGE + MIGRATIONS
    steps = newest_migration(n.removeprefix(folder) for n in names if n.startswith(folder))
    if IN_PACKAGE + NOTES_NAME not in names or not steps:
        raise SystemExit("The package lacks the release text or the database steps.")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or sys.platform != "win32":
        print(__doc__)
        return 2
    pack(Path(argv[0]).resolve(), Path(argv[1]).resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
