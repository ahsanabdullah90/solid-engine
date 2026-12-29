"""Install the app with its ``Setup.exe``, use it, uninstall it while it runs, and install again.

    python .github/scripts/install_windows.py <Setup.exe>

For a throwaway Windows machine with administrator rights (it installs, and changes the firewall
and the audit settings). Windows records every connection the installed programs, ``Setup.exe``
and ``Update.exe`` try; any that leaves this computer fails the test, whether blocked or not.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_windows import ask, show_logs, snapshot, wait

PROGRAMS = (  # under the install folder
    "SolidEngine.exe",
    "Update.exe",
    "current/SolidEngine.exe",
    "current/python/python.exe",
)
OUTBOUND = "%%14593"  # how Windows writes the direction in its event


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
    files = snapshot(watched)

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
        found = wait(
            "the app to run",
            lambda: re.search(r"is running at http://localhost:(\d+)", said()[seen:]),
            600,
        )
        return found[1]

    def install_now() -> None:
        subprocess.run([str(setup), "--silent"], env=env, check=True, timeout=900)
        wait("the program", (install / "current" / "SolidEngine.exe").is_file, 120)

    try:
        install_now()
        print("Installed.", flush=True)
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

        subprocess.run(
            [str(install / "Update.exe"), "--silent", "uninstall"], env=env, check=True, timeout=300
        )
        wait("every program of it to end", lambda: not processes(install), 180)
        wait("the program to be removed", lambda: not (install / "current").exists(), 120)
        if not (data / ".solid_runtime").is_dir():
            raise SystemExit("Uninstalling removed the data.")
        if snapshot(watched) != files:
            raise SystemExit("A watched file changed.")
        print("Uninstalled while running: stopped, data and watched files kept.", flush=True)

        seen = len(said())
        install_now()
        port = runs(seen)
        roots = json.loads(ask(port, "/api/roots"))
        if root["id"] not in json.dumps(roots):
            raise SystemExit("The watched folder is gone after installing again.")
        print("Installed again: the data is there.", flush=True)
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
