"""Make sure no program the supervisor started is left when the supervisor is gone.

Windows: the supervisor puts itself in a job that closes all its members with it, so everything
it starts, and everything those start, is in it from the first moment. A program that must
outlive the app (Ollama, the browser window) is started with ``CREATE_BREAKAWAY_FROM_JOB``.

Linux: each program asks to be signalled when the supervisor dies. The request is not passed
on, so a program that a part started itself is not reached.

macOS has neither: there the next start has to clean up.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from typing import Any

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
    _BREAKAWAY_OK = 0x800
    _KILL_ON_JOB_CLOSE = 0x2000
    _jobs: list[int] = []  # the handle is never closed: the end of the process closes it

    class _Basic(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class _Extended(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    def tie_to_this_process() -> None:
        """Call once, before anything is started. Raises OSError when Windows refuses."""
        if _jobs:
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        job = kernel.CreateJobObjectW(None, None)
        limits = _Extended()
        limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE | _BREAKAWAY_OK
        if not (
            job
            and kernel.SetInformationJobObject(
                job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
            )
            and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        _jobs.append(job)

    def command(wanted: Sequence[str], parent_death: int) -> list[str]:
        """The command to start: the job does the tying, so it is the one wanted."""
        return list(wanted)

    def options(*, own_session: bool = True) -> dict[str, Any]:
        """What ``Popen`` needs for a program started by the supervisor."""
        return {"creationflags": subprocess.CREATE_NO_WINDOW}

else:
    # Run by a small Python in front of the program: it asks for the signal and then becomes the
    # program. (Doing it between fork and exec is not safe while the supervisor has threads.)
    _ASK = (
        "import ctypes, os, sys\n"
        "ctypes.CDLL(None).prctl(1, int(sys.argv[1]), 0, 0, 0)\n"  # PR_SET_PDEATHSIG
        "if os.getppid() != int(sys.argv[2]):\n"  # the supervisor died before the request was in
        "    os._exit(1)\n"
        "os.execvp(sys.argv[3], sys.argv[3:])\n"
    )

    def tie_to_this_process() -> None:
        """Nothing to prepare here: each program is tied when it is started."""

    def command(wanted: Sequence[str], parent_death: int) -> list[str]:
        """The command to start so that the program asks for its signal first (Linux only).

        The signal comes when the *thread* that started the program ends, so programs are
        started from the main thread only.
        """
        if sys.platform != "linux":
            return list(wanted)
        ask = [sys.executable, "-I", "-S", "-c", _ASK, str(int(parent_death)), str(os.getpid())]
        return [*ask, *wanted]

    def options(*, own_session: bool = True) -> dict[str, Any]:
        """What ``Popen`` needs for a program started by the supervisor.

        In a session of its own, a Ctrl+C in the terminal reaches the supervisor alone, which
        then stops the parts in order.
        """
        return {"start_new_session": own_session}
