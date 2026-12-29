"""The Windows "choose a folder" window, opened on this computer for the Browse button.

The window runs in its own short-lived process, with a fixed script that takes nothing
from the request. Only the chosen path comes back; adding it still goes through the same
checks as a typed one.
"""

from __future__ import annotations

import subprocess
import sys

TIMEOUT_SECONDS = 300
_NO_TKINTER = 3

_TKINTER = f"""
import sys
try:
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
except Exception:
    sys.exit({_NO_TKINTER})
root.withdraw()
root.attributes("-topmost", True)
root.update()
path = filedialog.askdirectory(parent=root, title="Choose a folder", mustexist=True)
sys.stdout.buffer.write((path or "").encode("utf-8"))
"""

_POWERSHELL = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
    "$o=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};"
    "if($d.ShowDialog($o) -eq 'OK'){[Console]::Write($d.SelectedPath)}"
)


class PickerUnavailable(RuntimeError):
    """No folder window can be shown here; the message is shown to the user as is."""


def _run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command,
        capture_output=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def pick_folder() -> str | None:
    """The folder the person chose, or None when they closed the window."""
    try:
        done = _run([sys.executable, "-I", "-c", _TKINTER])
        if done.returncode == _NO_TKINTER and sys.platform == "win32":
            done = _run(["powershell", "-NoProfile", "-STA", "-Command", _POWERSHELL])
    except subprocess.TimeoutExpired:
        return None
    except OSError as exc:
        raise PickerUnavailable(
            "The folder window could not be opened. Type the path instead."
        ) from exc
    if done.returncode != 0:
        raise PickerUnavailable("The folder window could not be opened. Type the path instead.")
    chosen = done.stdout.decode("utf-8", errors="replace").strip()
    if not chosen:
        return None
    # tkinter answers with forward slashes, also on Windows.
    return chosen.replace("/", "\\") if sys.platform == "win32" else chosen
