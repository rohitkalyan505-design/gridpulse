"""
GridPulse — Cross-Platform Process RSS Measurement Helper (Stage 6.1)

Fixes the 64-bit Windows ctypes handle truncation bug where GetCurrentProcess()
defaults to 32-bit c_int restype and causes GetProcessMemoryInfo to fail with 0.0.
If platform-specific measurement fails or returns non-positive values, reports
available=False instead of fabricating 0.0 MB.
"""

import ctypes
import ctypes.wintypes
from dataclasses import dataclass
import sys
from typing import Optional


@dataclass(frozen=True)
class RssSnapshot:
    available: bool
    working_set_mb: Optional[float]
    peak_working_set_mb: Optional[float]
    source: str
    reason: Optional[str] = None


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.wintypes.DWORD),
        ("PageFaultCount", ctypes.wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _read_windows_rss() -> RssSnapshot:
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetCurrentProcess.argtypes = []

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = ctypes.wintypes.BOOL

        handle = kernel32.GetCurrentProcess()
        pmc = _ProcessMemoryCounters()
        pmc.cb = ctypes.sizeof(pmc)
        ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb)
        if not ok:
            err = ctypes.get_last_error()
            return RssSnapshot(
                available=False,
                working_set_mb=None,
                peak_working_set_mb=None,
                source="windows_psapi",
                reason=f"GetProcessMemoryInfo failed with Win32 error {err}.",
            )
        if pmc.WorkingSetSize <= 0:
            return RssSnapshot(
                available=False,
                working_set_mb=None,
                peak_working_set_mb=None,
                source="windows_psapi",
                reason="GetProcessMemoryInfo returned non-positive WorkingSetSize.",
            )
        return RssSnapshot(
            available=True,
            working_set_mb=round(pmc.WorkingSetSize / (1024 * 1024), 2),
            peak_working_set_mb=(
                round(pmc.PeakWorkingSetSize / (1024 * 1024), 2)
                if pmc.PeakWorkingSetSize > 0
                else None
            ),
            source="windows_psapi",
        )
    except Exception as ex:
        return RssSnapshot(
            available=False,
            working_set_mb=None,
            peak_working_set_mb=None,
            source="windows_psapi",
            reason=f"Windows RSS unavailable: {ex}",
        )


def _read_posix_rss() -> RssSnapshot:
    try:
        current_mb: Optional[float] = None
        if sys.platform.startswith("linux"):
            with open("/proc/self/statm", "r", encoding="utf-8") as fh:
                parts = fh.read().split()
                if len(parts) >= 2:
                    import os

                    rss_pages = int(parts[1])
                    page_size = os.sysconf("SC_PAGE_SIZE")
                    current_mb = round((rss_pages * page_size) / (1024 * 1024), 2)

        import resource

        ru_max = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB; macOS reports bytes.
        divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
        peak_mb = round(ru_max / divisor, 2) if ru_max > 0 else None
        if current_mb is None and peak_mb is None:
            return RssSnapshot(
                available=False,
                working_set_mb=None,
                peak_working_set_mb=None,
                source="posix_rusage",
                reason="No positive RSS measurement available.",
            )
        return RssSnapshot(
            available=True,
            working_set_mb=current_mb if current_mb is not None else peak_mb,
            peak_working_set_mb=peak_mb,
            source="posix_rusage",
        )
    except Exception as ex:
        return RssSnapshot(
            available=False,
            working_set_mb=None,
            peak_working_set_mb=None,
            source="posix_rusage",
            reason=f"POSIX RSS unavailable: {ex}",
        )


def read_process_rss() -> RssSnapshot:
    """Returns process working-set / peak RSS if reliably supported, else available=False."""
    if sys.platform == "win32":
        return _read_windows_rss()
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        return _read_posix_rss()
    return RssSnapshot(
        available=False,
        working_set_mb=None,
        peak_working_set_mb=None,
        source="unsupported",
        reason=f"Unsupported platform '{sys.platform}' for native RSS measurement.",
    )
