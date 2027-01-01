"""Names and probe-free temp directory candidates shared with scratch creators."""
from __future__ import annotations

import ctypes
import os
import sys
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path
from typing import Literal
from uuid import UUID

ASK = "peerhub-ask-"
PYTEST = "peerhub-pytest-"
TMP = "peerhub-tmp-"
PYCACHE = "peerhub-pycache-"
SCHEMA = "peerhub-schema-"
AG = "peerhub-ag-"
AG_HOME = f"{AG}home-"
AG_DENY = f"{AG}deny-"
GATE = "peerhub-gate-"
PROOF = "peerhub-proof-"
JOB = "peerhub-job-"

LABELS: dict[str, str] = {
    ASK: "ask", PYTEST: "pytest", TMP: "tmp", PYCACHE: "pycache", SCHEMA: "schema",
    AG: "ag", GATE: "gate", PROOF: "proof", JOB: "job",
}


def windows_known_folder(guid: str, *, flags: int = 0) -> Path | None:
    # A null token selects the current user.
    folder_id = ctypes.create_string_buffer(UUID(guid).bytes_le)
    path = ctypes.c_void_p()
    try:
        shell: ctypes.CDLL = getattr(ctypes, "WinDLL")("shell32")
        ole: ctypes.CDLL = getattr(ctypes, "WinDLL")("ole32")
        resolve = shell.SHGetKnownFolderPath
        resolve.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        resolve.restype = ctypes.c_long  # HRESULT
        free = ole.CoTaskMemFree
        free.argtypes = (ctypes.c_void_p,)
        free.restype = None
        try:
            if resolve(folder_id, flags, None, ctypes.byref(path)) == 0 and path.value:
                return Path(ctypes.wstring_at(path))
        finally:
            free(path)
    except (AttributeError, OSError, ValueError):
        pass
    return None


def windows_drive_state(anchor: str) -> Literal["local", "network", "absent"]:
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    drive = kernel.GetDriveTypeW
    drive.argtypes = (wintypes.LPCWSTR,)
    drive.restype = wintypes.UINT
    drive_type = drive(anchor)
    if drive_type == 1:  # DRIVE_NO_ROOT_DIR
        return "absent"
    return "local" if drive_type in (2, 3, 5, 6) else "network"


def windows_temp_parent() -> Path:
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    get_temp_path = kernel.GetTempPathW
    get_temp_path.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
    get_temp_path.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    if not 0 < get_temp_path(len(buffer), buffer) < len(buffer):
        raise OSError("cannot read the Windows scratch parent")
    return Path(buffer.value)


def temp_candidates() -> list[str]:
    """List absolute candidates in selection order without testing writability or existence."""
    candidates = [os.path.abspath(value) for name in ("TMPDIR", "TEMP", "TMP") if (value := os.environ.get(name))]
    if sys.platform == "win32":
        with suppress(OSError):
            candidates.append(str(windows_temp_parent()))
        candidates.extend((os.path.expanduser(r"~\AppData\Local\Temp"),
                           os.path.join(os.environ.get("SYSTEMROOT", r"C:\WINDOWS"), "Temp"),
                           r"c:\temp", r"c:\tmp", os.path.abspath(r"\temp"), os.path.abspath(r"\tmp")))
    else:
        candidates.extend(("/tmp", "/var/tmp", "/usr/tmp"))
    return candidates
