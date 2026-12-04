"""Git change evidence for a writable ask: which files differ in its workspace after the ask (#515).

A before/after snapshot of `git status` plus content hashes of the listed files, scoped to the ask's workspace.
It reports observed differences, not their author: another writer in the same tree during the ask also shows up,
so batches keep writable workspaces apart. Read-only Git commands only; no staging, stash or checkout.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Sequence, cast

from peerhub._model_config import WORKSPACE_GIT_CALL_SECONDS, WORKSPACE_SNAPSHOT_SECONDS
from peerhub.core.text import clean_text

GIT_TIMEOUT_S = WORKSPACE_GIT_CALL_SECONDS
MAX_HASHED_FILES = 2000  # files hashed per snapshot; the rest compare by status only and mark the evidence partial
MAX_HASH_BYTES = 8 * 1024 * 1024  # per file
MAX_TOTAL_HASH_BYTES = 256 * 1024 * 1024  # per snapshot
SHOWN_FILES = 50  # changed files listed in a result
_GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
_INHERITED_GIT = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}  # the workspace, not the caller's repository

Entry = tuple[str, str | None, bool]  # (XY status code, sha256 or None, hash skipped by a limit)
Snapshot = dict[str, Any]


def _git(workspace: Path, *args: str, timeout_s: float = GIT_TIMEOUT_S) -> bytes | None:
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=workspace, capture_output=True,
                              timeout=timeout_s, check=False,
                              env={**{k: v for k, v in os.environ.items() if k.upper() not in _INHERITED_GIT}, **_GIT_ENV})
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
                entries.append(("u" + parts[1], parts[10]))  # unmerged: XY names the merge sides, not the worktree
    return entries


def _inside(root: str, path: Path) -> bool:
    """The real path stays under the root: a directory replaced by a link or junction is never followed."""
    real = os.path.realpath(path)
    return os.path.normcase(real).startswith(os.path.normcase(root.rstrip("\\/") + os.sep))


def working_tree_paths(workspace: Path) -> set[str] | None:
    """Root-relative dirty paths from bounded Git status, including both ends of renames."""
    status = _git(workspace, "status", "--porcelain=v2", "-z", "--untracked-files=all", "--", ".")
    return None if status is None else {path for _, path in _status_paths(status)}


def local_workspace(workspace: str | None) -> Path | None:
    """Resolve an accessible local workspace without probing a remote path."""
    def remote(path: Path) -> bool:
        anchor = path.anchor.replace("\\", "/")
        if anchor.startswith("//") and re.fullmatch(r"//\?/[A-Za-z]:/", anchor) is None:
            return True
        if os.name == "nt":
            from ctypes import windll

            return windll.kernel32.GetDriveTypeW(path.anchor) == 4
        return False

    try:
        path = Path(workspace) if workspace else None
        if path is None or not path.is_absolute() or remote(path):
            return None
        path = path.resolve(strict=True)
        if remote(path):
            return None
        with os.scandir(path):
            return path
    except (OSError, ValueError):
        return None


def _diff_stat(git: Callable[..., bytes | None]) -> dict[str, int] | None:
    raw = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--numstat", "-z", "HEAD", "--", ".")
    if raw is None:
        return None
    files = insertions = deletions = binary_files = 0
    for row in raw.split(b"\0"):
        if not row:
            continue
        added, _, rest = row.partition(b"\t")
        removed, _, name = rest.partition(b"\t")
        if not name:
            return None
        if added == removed == b"-":
            binary_files += 1
        elif added.isdigit() and removed.isdigit():
            insertions += int(added)
            deletions += int(removed)
        else:
            return None
        files += 1
    return {"files": files, "insertions": insertions, "deletions": deletions, "binary_files": binary_files}


def working_tree_diff_stat(workspace: str | None) -> dict[str, int] | None:
    """Tracked staged and unstaged changes relative to the current HEAD."""
    path = local_workspace(workspace)
    return _diff_stat(lambda *args: _git(path, *args)) if path is not None else None


def inspect_progress(workspace: str | None, request_head: str | None, *, deadline: float | None = None) -> dict[str, Any]:
    """Count commits since a verified ancestor and measure tracked working-tree changes."""
    deadline = time.monotonic() + WORKSPACE_SNAPSHOT_SECONDS if deadline is None else deadline
    path = local_workspace(workspace) if time.monotonic() < deadline else None

    def git(*args: str) -> bytes | None:
        remaining = deadline - time.monotonic()
        return _git(path, *args, timeout_s=min(GIT_TIMEOUT_S, remaining)) if path is not None and remaining > 0 else None

    commits = None
    if path is not None and request_head and re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", request_head):
        head = git("rev-parse", "--verify", "HEAD")
        current = head.strip().decode("ascii", "replace") if head else ""
        if re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", current):
            if git("merge-base", "--is-ancestor", request_head, current) is not None:
                count = git("rev-list", "--count", f"{request_head}..{current}")
                if count is not None and count.strip().isdigit():
                    commits = int(count)
    return {"commits_since_request": commits, "working_tree_diff_stat": _diff_stat(git)}


def inspect_paths(workspace: str | None, recorded_head: str | None) -> dict[str, Any]:
    """Recovery facts for a recorded workspace. A missing baseline leaves committed changes unknown."""
    facts: dict[str, Any] = {"current_head": None, "working_tree_files": None, "committed_files_since_recorded_head": None}
    if not workspace or not Path(workspace).is_absolute():
        return facts
    root = Path(workspace)
    head = _git(root, "rev-parse", "--verify", "HEAD")
    dirty = working_tree_paths(root)
    if dirty is not None:
        facts["working_tree_files"] = sorted({path.encode("utf-8", "backslashreplace").decode("utf-8")
                                               for path in dirty})
    if head:
        facts["current_head"] = head.decode("ascii").strip()
        if recorded_head and re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", recorded_head):
            delta = _git(root, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", recorded_head,
                         facts["current_head"], "--", ".")
            if delta is not None:
                facts["committed_files_since_recorded_head"] = [path.decode("utf-8", "backslashreplace")
                                                               for path in delta.split(b"\0") if path]
    return facts


def _bounded_digest(path: Path, allowance: int) -> tuple[str | None, int]:
    """(SHA-256 or None when the file is larger than `allowance`, also if it grew meanwhile; bytes actually read)."""
    digest, size = hashlib.sha256(), 0
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(min(1024 * 1024, allowance + 1 - size)):
                size += len(chunk)
                if size > allowance:
                    return None, size
                digest.update(chunk)
    except OSError:
        return None, size  # bytes read before the error still count
    return digest.hexdigest(), size


def snapshot(workspace: str | Path) -> Snapshot | None:
    """The workspace's Git status and file hashes, or None outside a Git work tree or when Git fails."""
    ws = Path(workspace)
    deadline = time.monotonic() + WORKSPACE_SNAPSHOT_SECONDS

    def git(*args: str) -> bytes | None:
        remaining = deadline - time.monotonic()
        return _git(ws, *args, timeout_s=min(GIT_TIMEOUT_S, remaining)) if remaining > 0 else None

    top = git("rev-parse", "--show-toplevel")
    raw = git("status", "--porcelain=v2", "-z", "--untracked-files=all", "--", ".")
    if top is None or raw is None:
        return None
    root = Path(top.decode("utf-8", "surrogateescape").rstrip("\r\n"))
    real_root = os.path.realpath(root)
    head = git("rev-parse", "--verify", "-q", "HEAD")
    entries: dict[str, Entry] = {}
    hashed = budget = 0
    partial = False
    for code, path in _status_paths(raw):
        if time.monotonic() >= deadline:
            return None  # an incomplete path inventory cannot support a before/after diff
        digest, skipped = None, False
        full = root / path
        try:
            if "D" in code and not code.startswith("u"):
                pass
            elif full.is_symlink():
                digest = "link:" + os.readlink(full)  # a retargeted link changes without following it
            elif full.is_file() and _inside(real_root, full):
                allowance = min(MAX_HASH_BYTES, MAX_TOTAL_HASH_BYTES - budget)
                if hashed >= MAX_HASHED_FILES or allowance <= 0 or full.stat().st_size > allowance:
                    skipped = partial = True  # never opened: the count or byte budget is spent
                else:
                    digest, size = _bounded_digest(full, allowance)
                    budget += size  # every byte read counts, also for a file that grew past the allowance
                    if digest is None:
                        skipped = partial = True
                    else:
                        hashed += 1
        except OSError:
            skipped = partial = True
        entries[path] = (code, digest, skipped)
    return {"head": head.decode("ascii", "replace").strip() if head else None, "entries": entries, "partial": partial}


def _change(before: Entry | None, after: Entry | None) -> str:
    if after is None:
        return "deleted" if before is not None and before[0] == "?" else "restored"  # clean (back to HEAD) after
    code = after[0]
    if code.startswith("u"):
        return "modified"  # an unresolved merge conflict whose worktree file changed
    if len(code) == 2 and code[1] == "D":  # deleted in the worktree, whatever the index holds (for example `AD`)
        return "deleted"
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
    files = [clean_text(str(cast(dict[str, Any], item).get("path"))) for item in items if isinstance(item, dict)]
    partial = " (partial)" if evidence.get("partial") else ""
    head = "; HEAD moved" if evidence.get("head_changed") else ""
    if not count:
        return f"changed: no files{partial}{head}"
    shown = ", ".join(files[:5]) + (f" +{count - 5}" if count > 5 else "")
    return f"changed: {count} file{'s' if count != 1 else ''} ({shown}){partial}{head}"


def scope_breach(evidence: object, expected: Sequence[str]) -> dict[str, Any]:
    """Changed files that match none of the expected shell-style globs (`*` also crosses `/`); `--expect-paths`.

    A literal directory covers descendants. Both ends of a rename are checked, using Git-style `/` paths.
    """
    globs = list(expected)
    patterns = [glob.replace("\\", "/") for glob in globs]
    if not isinstance(evidence, dict) or cast(dict[str, Any], evidence).get("status") != "observed":
        return {"status": "unavailable", "expected": globs}
    evidence = cast(dict[str, Any], evidence)
    raw: object = evidence.get("files")
    listed: list[str] = []
    for item in cast(list[object], raw if isinstance(raw, list) else []):
        if isinstance(item, dict):
            entry = cast(dict[str, Any], item)
            listed += [str(entry[key]) for key in ("from", "path") if entry.get(key)]  # a rename moves both ends
    directories = tuple(pattern.rstrip("/") + "/" for pattern in patterns if not any(c in pattern for c in "*?["))
    outside = [path for path in dict.fromkeys(listed)
               if not path.startswith(directories) and not any(fnmatch.fnmatchcase(path, glob) for glob in patterns)]
    result: dict[str, Any] = {"status": "observed", "expected": globs, "count": len(outside), "files": outside}
    if evidence.get("partial"):
        result["partial"] = True  # more files changed than were listed; the list may miss some
    return result
