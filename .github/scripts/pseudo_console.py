"""Windows: run a program in a terminal of our own, and close that terminal.

Closing it does what closing a Windows Terminal tab or a console window does: every program in it
gets the "close" event and a few seconds. For the tests; standard library only.
"""

from __future__ import annotations

import ctypes
import subprocess
import threading
from ctypes import wintypes
from pathlib import Path

_PSEUDOCONSOLE_ATTRIBUTE = 0x00020016
_EXTENDED_STARTUPINFO, _UNICODE_ENVIRONMENT = 0x00080000, 0x00000400
_USE_STD_HANDLES = 0x100
_STILL_ACTIVE = 259


class _Size(ctypes.Structure):
    _fields_ = (("X", ctypes.c_short), ("Y", ctypes.c_short))


class _Startup(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    )


class _Process(ctypes.Structure):
    _fields_ = (
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    )


def _kernel() -> ctypes.WinDLL:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.POINTER
    handle = wintypes.HANDLE
    kernel.CreatePipe.argtypes = (pointer(handle), pointer(handle), ctypes.c_void_p, wintypes.DWORD)
    kernel.CreatePseudoConsole.restype = ctypes.c_long
    kernel.CreatePseudoConsole.argtypes = (_Size, handle, handle, wintypes.DWORD, pointer(handle))
    kernel.ClosePseudoConsole.argtypes = (handle,)
    kernel.ClosePseudoConsole.restype = None
    kernel.InitializeProcThreadAttributeList.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        pointer(ctypes.c_size_t),
    )
    kernel.UpdateProcThreadAttribute.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    kernel.CreateProcessW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    kernel.ReadFile.argtypes = (
        handle,
        ctypes.c_void_p,
        wintypes.DWORD,
        pointer(wintypes.DWORD),
        ctypes.c_void_p,
    )
    kernel.GetExitCodeProcess.argtypes = (handle, pointer(wintypes.DWORD))
    kernel.WaitForSingleObject.argtypes = (handle, wintypes.DWORD)
    kernel.TerminateProcess.argtypes = (handle, wintypes.UINT)
    kernel.CloseHandle.argtypes = (handle,)
    return kernel


class Terminal:
    """``command`` running in a terminal; what it shows is written to ``log``."""

    def __init__(self, command: list[str], *, cwd: Path, env: dict[str, str], log: Path) -> None:
        self._kernel = kernel = _kernel()
        input_read, self._input = wintypes.HANDLE(), wintypes.HANDLE()
        self._output, output_write = wintypes.HANDLE(), wintypes.HANDLE()
        for reads, writes in ((input_read, self._input), (self._output, output_write)):
            if not kernel.CreatePipe(ctypes.byref(reads), ctypes.byref(writes), None, 0):
                raise ctypes.WinError(ctypes.get_last_error())
        self._console = wintypes.HANDLE()
        made = kernel.CreatePseudoConsole(
            _Size(200, 50), input_read, output_write, 0, ctypes.byref(self._console)
        )
        if made != 0:
            raise OSError(f"no terminal could be made (0x{made & 0xFFFFFFFF:08x})")
        kernel.CloseHandle(input_read)
        kernel.CloseHandle(output_write)
        self._reader = threading.Thread(target=self._read, args=(log,), daemon=True)
        self._reader.start()

        size = ctypes.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        startup = _Startup()
        startup.cb = ctypes.sizeof(startup)
        # No handles of ours: otherwise a redirected test run would give it its own output.
        startup.dwFlags = _USE_STD_HANDLES
        startup.lpAttributeList = ctypes.addressof(attributes)
        if not (
            kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size))
            and kernel.UpdateProcThreadAttribute(
                attributes,
                0,
                _PSEUDOCONSOLE_ATTRIBUTE,
                self._console,
                ctypes.sizeof(self._console),
                None,
                None,
            )
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        settings = "".join(f"{name}={value}\0" for name, value in env.items()) + "\0"
        block = ctypes.create_unicode_buffer(settings, len(settings))
        started = _Process()
        if not kernel.CreateProcessW(
            None,
            ctypes.create_unicode_buffer(subprocess.list2cmdline(command)),
            None,
            None,
            False,
            _EXTENDED_STARTUPINFO | _UNICODE_ENVIRONMENT,
            block,
            str(cwd),
            ctypes.byref(startup),
            ctypes.byref(started),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(started.hThread)
        self._process, self.pid = started.hProcess, started.dwProcessId

    def _read(self, log: Path) -> None:
        """What it shows has to be read, or the terminal stalls and cannot be closed."""
        buffer = ctypes.create_string_buffer(4096)
        count = wintypes.DWORD()
        with log.open("wb") as out:
            while self._kernel.ReadFile(self._output, buffer, 4096, ctypes.byref(count), None):
                out.write(buffer.raw[: count.value])
                out.flush()

    def poll(self) -> int | None:
        code = wintypes.DWORD()
        self._kernel.GetExitCodeProcess(self._process, ctypes.byref(code))
        return None if code.value == _STILL_ACTIVE else code.value

    def wait(self, timeout: float) -> int:
        if self._kernel.WaitForSingleObject(self._process, int(timeout * 1000)) != 0:
            raise TimeoutError(f"the program in the terminal still runs after {timeout:.0f} s")
        return self.poll() or 0

    def close(self) -> None:
        """Close the terminal, as its X does. Does not wait for the programs in it."""
        self._closing = threading.Thread(
            target=self._kernel.ClosePseudoConsole, args=(self._console,), daemon=True
        )
        self._closing.start()

    def close_returned(self, timeout: float) -> bool:
        """Whether Windows has taken the request to close. It has no window to name: a
        pseudo console asks the programs attached to it."""
        self._closing.join(timeout)
        return not self._closing.is_alive()

    def kill(self) -> None:
        self._kernel.TerminateProcess(self._process, 1)
