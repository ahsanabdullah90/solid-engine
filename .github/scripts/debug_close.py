"""Temporary: does closing our own terminal reach the program."""

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from pseudo_console import Terminal

CHILD = r"""
import ctypes, sys, time
from ctypes import wintypes
out = open(sys.argv[1], "a", buffering=1)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
Handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
def on(event):
    out.write(f"event {event}\n")
    time.sleep(3)
    out.write("held 3 s\n")
    return True
kept = Handler(on)
out.write(f"handler={kernel.SetConsoleCtrlHandler(kept, True)}\n")
print("is running", flush=True)
time.sleep(40)
out.write("still here\n")
"""

folder = Path(tempfile.mkdtemp())
(folder / "child.py").write_text(CHILD)
log, shown = folder / "log", folder / "shown"
for command in (
    [sys.executable, str(folder / "child.py"), str(log)],
    ["cmd", "/c", sys.executable, str(folder / "child.py"), str(log)],
):
    log.write_text("")
    terminal = Terminal(command, cwd=folder, env=dict(os.environ), log=shown)
    time.sleep(4)
    print(f"before: {log.read_text()!r} shown={shown.read_bytes()[-200:]!r}", flush=True)
    terminal.close()
    time.sleep(10)
    print(f"after: {log.read_text()!r} exit={terminal.poll()}", flush=True)
