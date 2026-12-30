"""The window that asks where the database folder went. Both launchers show it: no console.

It runs in a short-lived process of its own with a fixed script, like the folder window
(``folder_picker``); the text goes in on its input, so nothing from a folder name is run.
"""

from __future__ import annotations

import os
import subprocess
import sys

from app.services import folder_picker

_NO_WINDOW = 3

_ASK = f"""
import sys
try:
    import tkinter
    root = tkinter.Tk()
except Exception:
    sys.exit({_NO_WINDOW})
text = sys.stdin.buffer.read().decode("utf-8")
root.title("Solid Engine")
root.attributes("-topmost", True)
root.resizable(False, False)
tkinter.Label(root, text=text, justify="left", wraplength=480, padx=20, pady=16).pack()
row = tkinter.Frame(root, padx=20, pady=12)
row.pack()
def answer(word):
    sys.stdout.write(word)
    root.destroy()
for words, word in (("Try again", "again"), ("Show me where it is", "show"), ("Close", "")):
    tkinter.Button(row, text=words, width=20, command=lambda w=word: answer(w)).pack(
        side="left", padx=4
    )
root.mainloop()
"""


class Window:
    """What ``lost_database.settle`` asks the person, in windows on this computer."""

    def ask(self, text: str) -> str | None:
        if not available():
            return None
        done = _run([sys.executable, "-I", "-c", _ASK], text)
        if done is not None and done.returncode == 0:
            return done.stdout.decode("utf-8", "replace").strip() or None
        answer = _box(f"{text}\n\nYes: show me where it is.\nNo: try again.", buttons=0x3)
        return {6: "show", 7: "again"}.get(answer)

    def pick(self) -> str | None:
        try:
            return folder_picker.pick_folder()
        except folder_picker.PickerUnavailable:
            _box("The folder window could not be opened.", buttons=0x0)
            return None

    def confirm(self, text: str) -> bool:
        return _box(text, buttons=0x4 | 0x100) == 6  # Yes and No, No chosen beforehand


def _run(command: list[str], text: str) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(
            command,
            input=text.encode("utf-8"),
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return None


def _box(text: str, *, buttons: int) -> int:
    """A Windows message box. 0 where there is none to show: the person has given up."""
    if sys.platform != "win32":
        return 0
    import ctypes

    question, in_front = 0x20, 0x10000
    return ctypes.windll.user32.MessageBoxW(
        None, text, "Solid Engine", buttons | question | in_front
    )


def available() -> bool:
    """False where nobody can click: the start then says it in words and ends."""
    return os.environ.get("SOLID_NO_POPUP") != "1" and (
        sys.platform == "win32" or bool(os.environ.get("DISPLAY"))
    )
