"""현재 프로세스의 상주 메모리(RSS). 추가 패키지 없이 Linux·Windows·macOS에서 읽는다. 못 읽으면 None(0이 아니다)."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

MIB = 1024 * 1024


def current_rss_mib() -> float | None:
    try:
        if sys.platform == "win32":
            value = _windows()
        elif sys.platform == "darwin":
            out = subprocess.run(
                ["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, timeout=5
            )
            value = int(out.stdout) * 1024
        else:
            value = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        return round(value / MIB, 1) if value > 0 else None
    except (OSError, ValueError, IndexError, AttributeError, subprocess.SubprocessError):
        return None


def _windows() -> int:
    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [
            (name, ctypes.c_size_t)
            for name in (
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
            )
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    kernel = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
    if not kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        return 0
    return int(counters.WorkingSetSize)
