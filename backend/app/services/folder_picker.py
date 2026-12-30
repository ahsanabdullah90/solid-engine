"""The folder windows opened on this computer: "choose a folder" and "Show in folder".

The window runs in its own short-lived process, with a fixed script that takes nothing
from the request. Only the chosen path comes back; adding it still goes through the same
checks as a typed one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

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

_TKINTER_PACKAGE = _TKINTER.replace(
    'askdirectory(parent=root, title="Choose a folder", mustexist=True)',
    'askopenfilename(parent=root, title="Choose the update file", '
    'filetypes=[("Solid Engine update", "*.nupkg")])',
)

_POWERSHELL_PACKAGE = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$d=New-Object System.Windows.Forms.OpenFileDialog;"
    "$d.Filter='Solid Engine update (*.nupkg)|*.nupkg';"
    "$o=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};"
    "if($d.ShowDialog($o) -eq 'OK'){[Console]::Write($d.FileName)}"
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


class CannotShow(RuntimeError):
    """The folder window could not be opened; the message is shown to the user as is."""


CANNOT_SHOW = "The folder window could not be opened. The path is shown on the result."


def _reveal_command(path: Path) -> list[str] | str:
    """The fixed program that shows a file in its folder. It selects or lists, and never opens."""
    if sys.platform == "win32":
        # Explorer reads its own command line, so the path is quoted here: without quotes a comma
        # in a name would cut it in two. A Windows name can never hold a quotation mark.
        if '"' in str(path):
            raise CannotShow(CANNOT_SHOW)
        explorer = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
        return f'"{explorer}" /select,"{path}"'
    if sys.platform == "darwin":
        return ["/usr/bin/open", "-R", str(path)]
    return ["xdg-open", str(path.parent)]  # the folder only: Linux has no common "select"


def show_in_folder(path: Path) -> None:
    """Open the folder window on this computer with the file selected. The file is not run."""
    try:
        # Not waited for: Explorer answers with an error code even when the window opens.
        subprocess.Popen(  # no shell
            _reveal_command(path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise CannotShow(CANNOT_SHOW) from exc


def pick_folder() -> str | None:
    """The folder the person chose, or None when they closed the window."""
    return _pick(_TKINTER, _POWERSHELL)


def pick_package() -> str | None:
    """The update package the person chose, or None when they closed the window."""
    return _pick(_TKINTER_PACKAGE, _POWERSHELL_PACKAGE)


def _pick(tkinter_script: str, powershell_script: str) -> str | None:
    try:
        done = _run([sys.executable, "-I", "-c", tkinter_script])
        if done.returncode == _NO_TKINTER and sys.platform == "win32":
            done = _run(["powershell", "-NoProfile", "-STA", "-Command", powershell_script])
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
