"""Install the app with its ``Setup.exe``, use it, uninstall it while it runs, and install again.

    python .github/scripts/install_windows.py <Setup.exe>

For a throwaway Windows machine with administrator rights (it installs, and changes the firewall
and the audit settings). Windows records every connection the installed programs, ``Setup.exe``
and ``Update.exe`` try; any that leaves this computer fails the test, whether blocked or not.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_windows import ask, running_port, show_logs, wait

PROGRAMS = (  # under the install folder
    "SolidEngine.exe",
    "Update.exe",
    "current/SolidEngine.exe",
    "current/python/python.exe",
)
OUTBOUND = "%%14593"  # how Windows writes the direction in its event
BIG_MB = 3072  # sealing this takes long enough to uninstall in the middle of it
PASSPHRASE = "a passphrase for this test only"  # noqa: S105 - a throwaway vault


def powershell(script: str) -> str:
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        check=True,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return done.stdout.strip()


def run(*command: str) -> None:
    subprocess.run(command, check=True, capture_output=True, timeout=120)


def watch_connections(programs: list[Path]) -> None:
    # The audit subcategory "Filtering Platform Connection", by its id: names are translated.
    subcategory = "{0CCE9226-69AE-11D9-BED3-505054503030}"
    run("auditpol", "/set", f"/subcategory:{subcategory}", "/success:enable", "/failure:enable")
    run("wevtutil", "sl", "Security", "/ms:1073741824")
    for number, program in enumerate(programs):
        run(
            *("netsh", "advfirewall", "firewall", "add", "rule", f"name=solid-test-{number}"),
            *("dir=out", "action=block", f"program={program}", "enable=yes"),
        )


def local(address: str) -> bool:
    try:
        found = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    return found.is_loopback or found.is_unspecified


def connections(since: datetime, inside: tuple[str, ...]) -> list[str]:
    """Outbound connections off this computer by a program whose path holds one of ``inside``."""
    wanted = "|".join(re.escape(part.lower()) for part in inside).replace("'", "''")
    found = powershell(
        "$ErrorActionPreference = 'Stop'; "
        f"$since = [datetime]::Parse('{since.isoformat()}').ToLocalTime(); "
        "$events = Get-WinEvent -ErrorAction SilentlyContinue -FilterHashtable "
        "@{LogName='Security'; Id=5156,5157; StartTime=$since}; "
        "$out = foreach ($e in $events) { $d = @{}; "
        "foreach ($x in ([xml]$e.ToXml()).Event.EventData.Data) { $d[$x.Name] = $x.'#text' } "
        f"if ($d.Application.ToLower() -match '{wanted}') "
        "{ [pscustomobject]@{id=$e.Id; app=$d.Application; way=$d.Direction; "
        "to=$d.DestAddress; port=$d.DestPort} } }; "
        "ConvertTo-Json -Compress -InputObject @($out)"
    )
    return [
        f"{one['app']} -> {one['to']}:{one['port']} (event {one['id']})"
        for one in json.loads(found or "[]")
        if one["way"] == OUTBOUND and not local(one["to"])
    ]


def check_the_watch() -> None:
    """A test that cannot see a connection would pass whatever the programs did."""
    since = datetime.now(UTC)
    code = "import socket\ntry: socket.create_connection(('1.1.1.1', 443), 5)\nexcept OSError: pass"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
    name = Path(sys.executable).name
    wait("Windows to record a test connection", lambda: connections(since, (name,)), 90)


def processes(install: Path) -> str:
    return powershell(
        "Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith("
        f"'{install}\\', 'OrdinalIgnoreCase') }} | ForEach-Object Path"
    )


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def make_big_file(path: Path) -> str:
    block = os.urandom(1024 * 1024)
    with path.open("wb") as handle:
        for _ in range(BIG_MB):
            handle.write(block)
    return digest(path)


def start_sealing(port: str) -> None:
    """Seal the big file in the vault: a request that moves it, left running."""
    ask(port, "/api/vault/unlock", {"passphrase": PASSPHRASE, "ttl_seconds": 7200})

    def listed() -> str | None:
        for row in json.loads(ask(port, "/api/vault/candidates")):
            if row["filename"] == "big.bin":
                return row["asset_id"]
        return None

    asset = wait("the big file to be listed", listed, 900)

    def seal() -> None:
        with contextlib.suppress(OSError):  # the app is stopped while it answers
            ask(
                port,
                "/api/vault/seal",
                {"asset_id": asset, "passphrase_again": PASSPHRASE},
            )

    threading.Thread(target=seal, daemon=True).start()


def where_is_it(watched: Path, sha256: str) -> str:
    """ "in place" or "sealed": the big file is in exactly one of the two."""
    original = watched / "big.bin"
    aside = [p for p in (watched / ".solid_quarantine").rglob("*big.bin") if p.is_file()]
    if original.is_file() == bool(aside):
        raise SystemExit(f"big.bin is in {int(original.is_file()) + len(aside)} places.")
    if digest(original if original.is_file() else aside[0]) != sha256:
        raise SystemExit("big.bin is not the file it was.")
    half = list((watched / ".solid_vault").glob("*.tmp"))
    if half:
        raise SystemExit(f"A half-written sealed copy is left: {half[0].name}")
    return "in place" if original.is_file() else "sealed"


def folder_copy_shortcut() -> Path:
    """The shortcut a person who used the folder copy has: installing must leave it alone."""
    script = Path(__file__).resolve().parents[2] / "create-shortcut.ps1"
    powershell(f"Set-ExecutionPolicy -Scope Process Bypass -Force; & '{script}'")
    desktop = Path(powershell('[Environment]::GetFolderPath("Desktop")'))
    return desktop / "Solid Engine (folder copy).lnk"


def install_and_use(setup: Path, scratch: Path) -> None:
    appdata = Path(os.environ["LOCALAPPDATA"])
    install, data = appdata / "SolidEngine", appdata / "SolidEngineData"
    if install.exists() or data.exists():
        raise SystemExit("Solid Engine is already here. This test is for a throwaway machine.")
    log = data / ".solid_logs" / "supervisor.log"
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    env["SOLID_NO_POPUP"] = "1"
    watched = scratch / "watched"
    watched.mkdir()
    (watched / "harbour.txt").write_text("the invoice for the harbour works", encoding="utf-8")
    text = digest(watched / "harbour.txt")

    watch_connections([setup, *(install / program for program in PROGRAMS)])
    check_the_watch()
    since = datetime.now(UTC)

    def said() -> str:
        return log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""

    def runs(seen: int) -> str:
        """The port of a start later than the first ``seen`` letters of the log."""
        subprocess.run(
            [str(install / "current" / "SolidEngine.exe"), "--no-window"],
            env=env,
            check=True,
            timeout=60,
        )
        return wait("the app to run", lambda: running_port(said()[seen:]), 600)

    def install_now() -> None:
        subprocess.run([str(setup), "--silent"], env=env, check=True, timeout=900)
        wait("the program", (install / "current" / "SolidEngine.exe").is_file, 120)

    old = folder_copy_shortcut()
    old_link = digest(old)

    def check_old_shortcut(when: str) -> None:
        if not old.is_file() or digest(old) != old_link:
            raise SystemExit(f"{when} changed or removed the folder copy's desktop shortcut.")

    try:
        install_now()
        check_old_shortcut("Installing")
        print("Installed.", flush=True)
        print(f"Desktop shortcuts: {sorted(link.name for link in old.parent.glob('*.lnk'))}")
        port = runs(0)
        if "Solid Engine" not in ask(port, "/"):
            raise SystemExit("The page is not served.")
        root = json.loads(ask(port, "/api/roots", {"name": "Test", "root_path": str(watched)}))
        ask(port, f"/api/roots/{root['id']}/reconcile", {})
        wait(
            "the text file to be read",
            lambda: (
                json.loads(ask(port, "/api/roots/file-counts")).get(root["id"], {}).get("read", 0)
                >= 1
            ),
            300,
        )
        print("The text file was read.", flush=True)

        big = make_big_file(watched / "big.bin")
        ask(port, f"/api/roots/{root['id']}/reconcile", {})
        start_sealing(port)
        with contextlib.suppress(SystemExit):  # a very fast disk: it may be done already
            wait(
                "sealing to begin",
                lambda: any((watched / ".solid_vault").glob("*.tmp")),
                60,
            )
        subprocess.run(
            [str(install / "Update.exe"), "--silent", "uninstall"], env=env, check=True, timeout=300
        )
        wait("every program of it to end", lambda: not processes(install), 180)
        wait("the program to be removed", lambda: not (install / "current").exists(), 120)
        # Update.exe removes itself a few seconds later. Installing before that loses the new one.
        wait("the uninstaller to remove itself", lambda: not (install / "Update.exe").exists(), 120)
        if not (data / ".solid_runtime").is_dir():
            raise SystemExit("Uninstalling removed the data.")
        if digest(watched / "harbour.txt") != text:
            raise SystemExit("A watched file changed.")
        check_old_shortcut("Uninstalling")
        print("Uninstalled while sealing: stopped, data and watched files kept.", flush=True)

        seen = len(said())
        install_now()
        port = runs(seen)
        roots = json.loads(ask(port, "/api/roots"))
        if root["id"] not in json.dumps(roots):
            raise SystemExit("The watched folder is gone after installing again.")
        entries = json.loads(ask(port, "/api/audit?limit=500"))
        if unsettled := [
            e["action_type"] for e in entries if e["action_type"].endswith("_PENDING")
        ]:
            raise SystemExit(f"Entries of a cut-off move are not settled: {unsettled}")
        print(f"Installed again: the data is there, big.bin is {where_is_it(watched, big)}.")
        subprocess.run(
            [str(install / "Update.exe"), "--silent", "uninstall"], env=env, check=True, timeout=300
        )
        wait("every program of it to end", lambda: not processes(install), 180)
    except BaseException:
        show_logs(data)
        raise

    sent = connections(since, ("\\appdata\\local\\solidengine\\", setup.name))
    if sent:
        raise SystemExit("Something tried to leave this computer:\n" + "\n".join(sent[:30]))
    print("Nothing tried to leave this computer.", flush=True)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or sys.platform != "win32" or not os.environ.get("CI"):
        print(__doc__)
        return 2
    scratch = Path(tempfile.gettempdir()).resolve() / f"solid-install-{os.getpid()}"
    scratch.mkdir()
    install_and_use(Path(argv[0]).resolve(), scratch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
