"""Explicit Windows read and execute grants for the Codex sandbox."""
from __future__ import annotations

import argparse
import ctypes
import re
import socket
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from peerhub.cli.output import emit

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_sandbox_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("sandbox", help="Manage Codex sandbox access on Windows")
    actions = parser.add_subparsers(dest="sandbox_action", required=True, metavar="{grant-read}")
    grant = actions.add_parser(
        "grant-read",
        help="Grant Codex sandbox users and all local users inheritable read and execute access to a directory",
        description="On Windows, grant inheritable read and execute access on DIR to the local CodexSandboxUsers "
                    "group and the built-in Users group (all local users). "
                    "Use only for directories whose contents may be read by local users.",
    )
    grant.add_argument("directory", metavar="DIR", help="Absolute path to the directory to grant")


def run_sandbox(args: argparse.Namespace) -> int:
    if sys.platform != "win32":
        raise ValueError("sandbox grant-read requires Windows")
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    directory = Path(args.directory)
    if (not re.fullmatch(r"[A-Za-z]:\\", directory.anchor) or directory == directory.parent
            or any(part == ".." or any(char in part for char in "*?:") for part in directory.parts[1:])
            or kernel.GetDriveTypeW(ctypes.c_wchar_p(directory.anchor)) not in (2, 3)):
        raise ValueError("sandbox grant-read requires an existing local directory below the drive root")
    for component in (*reversed(directory.parents), directory):
        try:
            info = component.lstat()
        except (FileNotFoundError, NotADirectoryError) as e:
            raise ValueError("sandbox grant-read requires an existing local directory") from e
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("sandbox grant-read requires an existing local directory without symlinks or junctions")

    system_directory = ctypes.create_unicode_buffer(32768)
    if not 0 < kernel.GetSystemDirectoryW(system_directory, len(system_directory)) < len(system_directory):
        raise OSError("cannot locate Windows icacls.exe")
    grants = [rf"{socket.gethostname()}\CodexSandboxUsers:(OI)(CI)(RX)", "*S-1-5-32-545:(OI)(CI)(RX)"]
    argv = [str(Path(system_directory.value) / "icacls.exe"), str(directory), "/L", "/grant", *grants]
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
    if result.returncode:
        detail = (result.stderr or result.stdout).decode("oem", errors="replace").strip()
        raise OSError(f"icacls failed for {directory} (exit {result.returncode}). {detail}")
    emit({"status": "granted", "directory": str(directory), "grants": grants}, args.json)
    return 0
