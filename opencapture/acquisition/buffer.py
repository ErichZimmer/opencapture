import ctypes
import os
import sys
from collections.abc import Iterable
from pathlib import Path

from ..validation import ProjectError


__all__ = [
    'CaptureBuffer',
    'MIB',
]

MIB = 1024 * 1024


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ('length', ctypes.c_uint32),
        ('load', ctypes.c_uint32),
        ('total_physical', ctypes.c_uint64),
        ('available_physical', ctypes.c_uint64),
        ('total_page_file', ctypes.c_uint64),
        ('available_page_file', ctypes.c_uint64),
        ('total_virtual', ctypes.c_uint64),
        ('available_virtual', ctypes.c_uint64),
        ('available_extended_virtual', ctypes.c_uint64),
    ]


def _windows_available_ram():
    status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return int(status.available_physical)

    return None


def _linux_available_ram():
    try:
        with Path('/proc/meminfo').open(encoding='utf-8') as meminfo:
            for line in meminfo:
                if line.startswith('MemAvailable:'):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1]) * 1024
    except (OSError, ValueError):
        return None

    return None


def _posix_available_ram():
    try:
        pages = os.sysconf('SC_AVPHYS_PAGES')
        page_size = os.sysconf('SC_PAGE_SIZE')
    except (OSError, ValueError):
        return None

    if pages > 0 and page_size > 0:
        return pages * page_size

    return None


def _available_ram():
    if os.name == 'nt':
        return _windows_available_ram()

    if sys.platform.startswith('linux'):
        available = _linux_available_ram()
        if available is not None:
            return available

    return _posix_available_ram()


class CaptureBuffer:
    def __init__(self, slots: Iterable[str]) -> None:
        self.frames = {slot: {} for slot in slots}
        available = _available_ram()
        # Leave room for the camera driver, the browser, and array metadata.
        self.limit = None if available is None else available * 4 // 5
        self.bytes = 0
        self.count = 0
        self.complete = False
        self.removed = None
        self.pending_write = None

    def check_capacity(self, required: int) -> None:
        if self.limit is not None and required > self.limit:
            msg = (
                f'RAM capture needs {required / MIB:.0f} MiB. '
                f'The capture memory budget is {self.limit / MIB:.0f} MiB.'
            )
            raise ProjectError(msg)

    def append(self, slot: str, order: int, frame) -> None:
        size = self.bytes + frame.pixels.nbytes
        self.check_capacity(size)

        self.frames[slot][order] = frame
        self.bytes = size
        self.count += 1

    def clear(self) -> None:
        for frames in self.frames.values():
            frames.clear()

        self.bytes = 0
        self.count = 0
