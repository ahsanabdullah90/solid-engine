"""Hear that Windows is about to end the app: its window is closed, or the person signs out or
shuts down. Windows then gives a few seconds and ends what has not left.

There are two ways in, because neither covers all. A closed window is a console event. Sign-out
and shutdown send no console event to a program that has loaded ``user32``, as Python has, so
they are heard as messages to a window that is never shown.

Elsewhere nothing is done here: the usual signals arrive, with time to stop in order.
"""

from __future__ import annotations

import contextlib
import sys
import threading
from collections.abc import Callable

GIVEN = 4.5  # seconds; Windows ends the programs of a closed window after 5


class Ending:
    """``asked`` is set when Windows wants the app gone; set ``done`` once it has stopped."""

    def __init__(self, heard: Callable[[], object] | None = None) -> None:
        """`heard` runs on Windows' thread the moment it asks, so that the log shows the asking
        even if the stop never gets as far as saying anything."""
        self._heard = heard
        self.asked = threading.Event()
        self.done = threading.Event()

    def hold(self) -> None:
        """Called on one of Windows' own threads. Returning lets Windows end the process."""
        self.asked.set()
        if self._heard:
            # noting it must never cost the stop: a closed log raises ValueError
            with contextlib.suppress(OSError, ValueError):
                self._heard()
        self.done.wait(GIVEN)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    WINDOW_CLASS = "SolidEngineSupervisor"
    CONSOLE_ENDS = (2, 5, 6)  # close, logoff, shutdown; Ctrl+C and Ctrl+Break stay Python's
    _QUERYENDSESSION, _ENDSESSION = 0x11, 0x16
    _ASKED_FIRST = 0x3FF  # shutdown level: before the programs this one started
    _kept: list[object] = []  # Windows goes on calling these
    _current: list[Ending] = []  # the run that is told; a second start in one process replaces it

    _LRESULT = wintypes.LPARAM
    _Handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    _WindowProc = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class _WindowClass(ctypes.Structure):
        _fields_ = (
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WindowProc),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        )

    def listen(ending: Ending) -> None:
        """Call from the process that has to stop in order. Calling again tells the new run."""
        _current[:] = [ending]
        if _kept:
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

        def on_console(event: int) -> bool:
            if event not in CONSOLE_ENDS:
                return False
            _current[0].hold()
            return True

        handler = _Handler(on_console)
        _kept.append(handler)
        kernel.SetConsoleCtrlHandler(handler, True)
        kernel.SetProcessShutdownParameters(_ASKED_FIRST, 0)
        threading.Thread(target=_window, name="ending", daemon=True).start()

    def _window() -> None:
        """A window nobody sees, and its messages, on a thread of its own."""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel.GetModuleHandleW.restype = wintypes.HMODULE
        kernel.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
        user.DefWindowProcW.restype = _LRESULT
        user.DefWindowProcW.argtypes = (
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        user.RegisterClassW.argtypes = (ctypes.POINTER(_WindowClass),)
        user.CreateWindowExW.restype = wintypes.HWND
        user.CreateWindowExW.argtypes = (
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        )
        user.GetMessageW.argtypes = (
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        )
        user.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)

        def message(window: int, what: int, wparam: int, lparam: int) -> int:
            if what == _QUERYENDSESSION:
                return 1  # go ahead
            if what == _ENDSESSION and wparam:
                _current[0].hold()
                return 0
            return user.DefWindowProcW(window, what, wparam, lparam)

        kind = _WindowClass()
        kind.lpfnWndProc = _WindowProc(message)
        kind.hInstance = kernel.GetModuleHandleW(None)
        kind.lpszClassName = WINDOW_CLASS
        _kept.append(kind)
        if not user.RegisterClassW(ctypes.byref(kind)):
            return
        if not user.CreateWindowExW(
            0, WINDOW_CLASS, "Solid Engine", 0, 0, 0, 0, 0, None, None, kind.hInstance, None
        ):
            return
        waiting = wintypes.MSG()
        while user.GetMessageW(ctypes.byref(waiting), None, 0, 0) > 0:
            user.DispatchMessageW(ctypes.byref(waiting))

else:

    def listen(ending: Ending) -> None:
        """Nothing to listen for."""
