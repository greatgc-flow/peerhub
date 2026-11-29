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

from peerhub.core.text import strip_controls

GIT_TIMEOUT_S = 10.0
MAX_HASHED_FILES = 2000  # files hashed per snapshot; the rest compare by status only and mark the evidence partial
MAX_HASH_BYTES = 8 * 1024 * 1024  # per file
MAX_TOTAL_HASH_BYTES = 256 * 1024 * 1024  # per snapshot
SHOWN_FILES = 50  # changed files listed in a result
_GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}

Entry = tuple[str, str | None, bool]  # (XY status code, sha256 or None, hash skipped by a limit)
Snapshot = dict[str, Any]


def _git(workspace: Path, *args: str) -> bytes | None:
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=workspace, capture_output=True,
                              timeout=GIT_TIMEOUT_S, env={**os.environ, **_GIT_ENV}, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _status_paths(raw: bytes) -> list[tuple[str, str]]:
    """(XY code, root-relative path) from `git status --porcelain=v2 -z`. `?` marks an untracked file; the source of a
    rename is listed as deleted, so both ends of `git mv` show."""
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
            origin = tokens[i].decode("utf-8", "surrogateescape") if i < len(tokens) else ""
            i += 1
            if len(parts) == 10:
                entries.append((parts[1], parts[9]))
                if "R" in parts[1] and origin:
                    entries.append(("D.", origin))
        elif kind == "u":
            parts = token.split(" ", 10)
            if len(parts) == 11:
                entries.append((parts[1], parts[10]))
    return entries


def _inside(root: str, path: Path) -> bool:
    """The real path stays under the root: a directory replaced by a link or junction is never followed."""
    real = os.path.realpath(path)
    return os.path.normcase(real).startswith(os.path.normcase(root.rstrip("\\/") + os.sep))


def snapshot(workspace: str | Path) -> Snapshot | None:
    """The workspace's Git status and file hashes, or None outside a Git work tree or when Git fails."""
    ws = Path(workspace)
    top = _git(ws, "rev-parse", "--show-toplevel")
    raw = _git(ws, "status", "--porcelain=v2", "-z", "--untracked-files=all", "--", ".")
    if top is None or raw is None:
        return None
    root = Path(top.decode("utf-8", "surrogateescape").strip())
    real_root = os.path.realpath(root)
    head = _git(ws, "rev-parse", "--verify", "-q", "HEAD")
    entries: dict[str, Entry] = {}
    hashed = budget = 0
    partial = False
    for code, path in _status_paths(raw):
        digest, skipped = None, False
        full = root / path
        try:
            if "D" not in code and not full.is_symlink() and full.is_file() and _inside(real_root, full):
                size = full.stat().st_size
                if hashed >= MAX_HASHED_FILES or size > MAX_HASH_BYTES or budget + size > MAX_TOTAL_HASH_BYTES:
                    skipped = partial = True
                else:
                    digest = hashlib.sha256(full.read_bytes()).hexdigest()
                    hashed, budget = hashed + 1, budget + size
        except OSError:
            skipped = partial = True
        entries[path] = (code, digest, skipped)
    return {"head": head.decode("ascii", "replace").strip() if head else None, "entries": entries, "partial": partial}


def _change(before: Entry | None, after: Entry | None) -> str:
    if after is None:
        return "deleted" if before is not None and before[0] == "?" else "restored"  # clean (back to HEAD) after
    code = after[0]
    if code == "?" or "A" in code or (("R" in code or "C" in code) and before is None):
        return "added" if before is None or before[0] != code else "modified"
    if "D" in code:
        return "deleted"
    return "modified"


def _differs(before: Entry | None, after: Entry | None) -> bool:
    if before is None or after is None:
        return before != after
    if before[2] or after[2]:  # a hash skipped by a limit: compare the status only
        return before[0] != after[0]
    return before[:2] != after[:2]


def changes(before: Snapshot | None, after: Snapshot | None) -> dict[str, Any]:
    """Files whose status or content differ between the two snapshots, with a one-line `summary`."""
    if before is None or after is None:
        return {"status": "unavailable"}
    old, new = before["entries"], after["entries"]
    changed = sorted(path for path in set(old) | set(new) if _differs(old.get(path), new.get(path)))
    files = [{"path": path, "change": _change(old.get(path), new.get(path))} for path in changed]
    result: dict[str, Any] = {"status": "observed", "count": len(files), "files": files[:SHOWN_FILES],
                              "head_changed": before["head"] != after["head"],
                              "partial": bool(before["partial"] or after["partial"] or len(files) > SHOWN_FILES)}
    result["summary"] = summary(result)
    return result


def summary(evidence: object) -> str | None:
    """One line for text output, such as `changed: 3 files (a.py, b.py, c.py)`; None when nothing was observed."""
    if not isinstance(evidence, dict):
        return None
    evidence = cast(dict[str, Any], evidence)
    if evidence.get("status") != "observed":
        return None
    count = int(evidence.get("count") or 0)
    raw_files: object = evidence.get("files")
    items: list[object] = cast(list[object], raw_files) if isinstance(raw_files, list) else []
    files = [strip_controls(str(cast(dict[str, Any], item).get("path"))) for item in items if isinstance(item, dict)]
    partial = " (partial)" if evidence.get("partial") else ""
    head = "; HEAD moved" if evidence.get("head_changed") else ""
    if not count:
        return f"changed: no files{partial}{head}"
    shown = ", ".join(files[:5]) + (f" +{count - 5}" if count > 5 else "")
    return f"changed: {count} file{'s' if count != 1 else ''} ({shown}){partial}{head}"
