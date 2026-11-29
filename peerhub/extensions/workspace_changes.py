"""Git change evidence for a writable ask: which files differ in its workspace after the ask (#515).

A before/after snapshot of `git status` plus content hashes of the listed files, scoped to the ask's workspace.
It reports observed differences, not their author: another writer in the same tree during the ask also shows up,
so batches keep writable workspaces apart. Read-only Git commands only; no staging, stash or checkout.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any, cast

GIT_TIMEOUT_S = 10.0
MAX_PATHS = 2000  # status entries per snapshot; beyond that the evidence is partial
MAX_HASH_BYTES = 8 * 1024 * 1024  # per file; larger files compare by status only
SHOWN_FILES = 50  # changed files listed in a result
_GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}

Snapshot = dict[str, Any]


def _git(workspace: Path, *args: str) -> bytes | None:
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=workspace, capture_output=True,
                              timeout=GIT_TIMEOUT_S, env={**os.environ, **_GIT_ENV}, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _status_paths(raw: bytes) -> list[tuple[str, str]]:
    """(XY code, root-relative path) from `git status --porcelain=v2 -z`; `?` marks an untracked file."""
    tokens = raw.split(b"\0")
    entries: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        token = tokens[i].decode("utf-8", "surrogateescape")
        i += 1
        if not token:
            continue
        kind = token[0]
        if kind == "?":
            entries.append(("?", token[2:]))
        elif kind == "1":
            parts = token.split(" ", 8)
            if len(parts) == 9:
                entries.append((parts[1], parts[8]))
        elif kind == "2":
            parts = token.split(" ", 9)
            if len(parts) == 10:
                entries.append((parts[1], parts[9]))
            i += 1  # the original path of a rename or copy
        elif kind == "u":
            parts = token.split(" ", 10)
            if len(parts) == 11:
                entries.append((parts[1], parts[10]))
    return entries


def _digest(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_HASH_BYTES:
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def snapshot(workspace: str | Path) -> Snapshot | None:
    """The workspace's Git status and file hashes, or None outside a Git work tree or when Git fails."""
    ws = Path(workspace)
    top = _git(ws, "rev-parse", "--show-toplevel")
    raw = _git(ws, "status", "--porcelain=v2", "-z", "--untracked-files=all", "--", ".")
    if top is None or raw is None:
        return None
    root = Path(top.decode("utf-8", "surrogateescape").strip())
    head = _git(ws, "rev-parse", "--verify", "-q", "HEAD")
    listed = _status_paths(raw)
    entries = {path: (code, _digest(root / path)) for code, path in listed[:MAX_PATHS]}
    return {"head": head.decode("ascii", "replace").strip() if head else None, "entries": entries,
            "partial": len(listed) > MAX_PATHS}


def _change(before: tuple[str, str | None] | None, after: tuple[str, str | None] | None) -> str:
    if after is None:
        return "restored"  # dirty before, clean (back to HEAD) after
    code = after[0]
    if code == "?" or "A" in code:
        return "added" if before is None or before[0] != code else "modified"
    if "D" in code:
        return "deleted"
    return "modified"


def changes(before: Snapshot | None, after: Snapshot | None) -> dict[str, Any]:
    """Files whose status or content differ between the two snapshots."""
    if before is None or after is None:
        return {"status": "unavailable"}
    old, new = before["entries"], after["entries"]
    changed = sorted(path for path in set(old) | set(new) if old.get(path) != new.get(path))
    files = [{"path": path, "change": _change(old.get(path), new.get(path))} for path in changed]
    return {"status": "observed", "count": len(files), "files": files[:SHOWN_FILES],
            "head_changed": before["head"] != after["head"],
            "partial": bool(before["partial"] or after["partial"] or len(files) > SHOWN_FILES)}


def summary(evidence: object) -> str | None:
    """One line for text output: `changed: 3 files (a.py, b.py, c.py)`, or None when nothing was observed."""
    if not isinstance(evidence, dict):
        return None
    evidence = cast(dict[str, Any], evidence)
    if evidence.get("status") != "observed":
        return None
    count = int(evidence.get("count") or 0)
    raw_files: object = evidence.get("files")
    items: list[object] = cast(list[object], raw_files) if isinstance(raw_files, list) else []
    files = [str(cast(dict[str, Any], item).get("path")) for item in items if isinstance(item, dict)]
    if not count and not evidence.get("head_changed"):
        return "changed: no files"
    shown = ", ".join(files[:5]) + (f" +{count - 5}" if count > 5 else "")
    head = "; HEAD moved" if evidence.get("head_changed") else ""
    return f"changed: {count} file{'s' if count != 1 else ''}" + (f" ({shown})" if shown else "") + head
