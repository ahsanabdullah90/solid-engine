"""Temporary: which way of closing a console window reaches the program here."""

import subprocess
import sys
import tempfile
import time
from pathlib import Path

CHILD = r"""
import ctypes, sys, time
from ctypes import wintypes
out = open(sys.argv[1], "a", buffering=1)
kernel, user = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32")
kernel.GetConsoleWindow.restype = wintypes.HWND
window = kernel.GetConsoleWindow()
name = ctypes.create_unicode_buffer(200)
user.GetClassNameW(wintypes.HWND(window), name, 200)
Handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
def on(event):
    out.write(f"event {event}\n")
    time.sleep(2)
    out.write("held 2 s\n")
    return True
kept = Handler(on)
ok = kernel.SetConsoleCtrlHandler(kept, True)
out.write(f"window={window} class={name.value} visible={user.IsWindowVisible(wintypes.HWND(window))} handler={ok}\n")
time.sleep(20)
out.write("still here\n")
"""

SEND = r"""
import ctypes, sys
from ctypes import wintypes
kernel, user = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
kernel.GetConsoleWindow.restype = wintypes.HWND
user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
kernel.FreeConsole()
attached = kernel.AttachConsole(int(sys.argv[1]))
window = kernel.GetConsoleWindow()
kernel.FreeConsole()
sent = window and user.PostMessageW(window, int(sys.argv[2]), int(sys.argv[3]), 0)
sys.exit(f"attached={attached} window={window} sent={sent} error={ctypes.get_last_error()}")
"""

for label in ("WM_CLOSE", "conhost --headless"):
    before = ["conhost.exe"] if label == "WM_CLOSE" else ["conhost.exe", "--headless"]
    log = Path(tempfile.mkdtemp()) / "log"
    child = subprocess.Popen(
        [*before, sys.executable, "-c", CHILD, str(log)],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    time.sleep(4)
    said = log.read_text() if log.exists() else ""
    print(f"== {label}: before closing: {said}", flush=True)
    import ctypes

    found = said.split("window=")[1].split()[0] if "window=" in said else "0"
    sent = ctypes.windll.user32.PostMessageW(ctypes.c_void_p(int(found)), 0x10, 0, 0)
    time.sleep(8)
    said = log.read_text() if log.exists() else ""
    print(f"== {label}: sent={sent} host exit={child.poll()}\n{said}", flush=True)
    child.kill()
