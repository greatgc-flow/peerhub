"""Resolve the Windows system directory through the native API."""
from __future__ import annotations

import ctypes
from pathlib import Path

_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800


def windows_system_directory() -> Path:
    from ctypes import wintypes

    kernel32 = getattr(ctypes, "WinDLL")("kernel32", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
    get_directory = kernel32.GetSystemDirectoryW
    get_directory.argtypes = (wintypes.LPWSTR, wintypes.UINT)
    get_directory.restype = wintypes.UINT
    buffer = ctypes.create_unicode_buffer(32768)
    length = get_directory(buffer, len(buffer))
    directory = Path(buffer.value)
    if not 0 < length < len(buffer) or not directory.is_absolute():
        raise OSError("Windows system directory unavailable")
    return directory
