"""Shared Wave-1 test helpers (test-side only)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

# A fake CLI that exits (or fails) without reading its stdin races the adapter's prompt write (#539): the write can see
# a closed pipe and report "stdin write incomplete" instead of the output under test. Prefix such a script with this
# drain; the adapter closes the pipe after the prompt (or at once without one), so the read never blocks.
STDIN_DRAIN = "import sys\nsys.stdin.buffer.read()\n"


def drain_stdin(script: str) -> str:
    """Return a fake-CLI `-c` script that consumes its whole stdin before doing anything else."""
    return STDIN_DRAIN + script


CONTROL_KINDS = ("control.pause", "control.resume", "control.redirect", "control.cancel", "context.boundary")


def seed(h, peers=("a", "b"), stream="s", members=None):
    for p in peers:
        h.create_peer({"peer_id": p})
    return h.create_stream({"stream_id": stream, "members": list(peers if members is None else members)})


def req(body="x", key="k", author="a", stream="s", **extra):
    return {"created_at": "2026-10-01T00:00:00Z", "stream_id": stream, "author_peer_id": author, "kind": "message",
            "body": body, "idempotency_key": key, **extra}


def append_n(h, n, stream="s", author="a", prefix="r"):
    return [h.append_record(req(body=i, key=f"{prefix}{i}", stream=stream, author=author)) for i in range(n)]


# Read-only workspace asks fail closed without a Windows job and a Git worktree for every root. One shared marker
# keeps the skip ratchet honest; tests that exercise read-only native asks use it with `git_worktree`.
READ_ONLY_HOST = pytest.mark.skipif(sys.platform != "win32" or shutil.which("git") is None,
                                    reason="requires Windows job containment and Git")


def git_worktree(path: Path) -> Path:
    """Make `path` a Git worktree, as a read-only workspace ask requires before it spawns."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "--template="], cwd=path, check=True, capture_output=True,
                   stdin=subprocess.DEVNULL, timeout=30)
    return path


DELETE, GENERIC_WRITE = 0x0001_0000, 0x4000_0000


def can_open(path: Path, access: int) -> bool:
    """Windows: whether another program could open the file or folder now with `access`, sharing everything itself."""
    import _winapi

    windows: Any = _winapi
    try:  # OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS
        handle = windows.CreateFile(str(path), access, 7, 0, 3, 0x0200_0000, 0)
    except PermissionError:
        return False
    windows.CloseHandle(handle)
    return True
