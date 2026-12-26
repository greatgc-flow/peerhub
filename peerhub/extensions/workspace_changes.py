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
import sqlite3
import stat
import subprocess
import time
from contextlib import closing
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, cast

import psutil

from peerhub._model_config import (WORKSPACE_BUSY_SNAPSHOT_SECONDS, WORKSPACE_GIT_CALL_SECONDS,
                                  WORKSPACE_SNAPSHOT_SECONDS)
from peerhub.core.git_program import run_trusted_git
from peerhub.core.load_limits import probe_timeout_factor
from peerhub.core.text import clean_text

GIT_TIMEOUT_S = WORKSPACE_GIT_CALL_SECONDS
MAX_HASHED_FILES = 2000  # files hashed per snapshot; the rest compare by status only and mark the evidence partial
MAX_READ_ONLY_ENTRIES = 10_000  # the read-only inventory includes clean paths and directories
# A same-size rewrite of a non-startup site-packages file with its mtime restored can go undetected.
MAX_READ_ONLY_VENV_ENTRIES = 200_000  # shared by detected virtualenvs in one workspace snapshot
MAX_HASH_BYTES = 8 * 1024 * 1024  # per file
MAX_TOTAL_HASH_BYTES = 256 * 1024 * 1024  # per snapshot
MAX_TOTAL_PACK_HASH_BYTES = 1024 * 1024 * 1024  # separate per-snapshot budget for objects/pack
MAX_BASELINE_SNAPSHOTS = 4  # read-only baseline: snapshots taken while waiting for two consecutive to agree
BASELINE_RETRY_PAUSE_SECONDS = 0.05  # scaled by the attempt number between baseline snapshots
# A retry may clear these; every other partial cause is permanent for the baseline and returns at once.
_RETRYABLE_PARTIAL_CAUSES = frozenset({"unreadable", "head_unstable"})
_LIMIT_CAUSES = {
    "read-only workspace entry limit": "entry_limit",
    "read-only workspace directory limit": "entry_limit",
    "read-only virtualenv entry limit": "venv_entry_limit",
    "read-only virtualenv layout limit": "venv_entry_limit",
    "read-only workspace snapshot limit": "time_limit",
}
# Partial cause -> (limit, advice), in naming order: a retry cannot clear the export causes, and the stop causes
# that baseline_snapshot adds to whatever persisted come last.
_COPY_ADVICE = "Review a copy of the needed files in a folder outside any Git repository (-w); add more folders with --add-dir."
_REFUSALS = {
    "hash_budget": (f"{MAX_HASH_BYTES / 2**20:g} MiB a file, {MAX_TOTAL_HASH_BYTES / 2**20:g} MiB total",
                    _COPY_ADVICE),
    "pack_hash_budget": (f"{MAX_TOTAL_PACK_HASH_BYTES / 2**30:g} GiB of packs", _COPY_ADVICE),
    "entry_limit": (f"{MAX_READ_ONLY_ENTRIES} entries", _COPY_ADVICE),
    "venv_entry_limit": (f"{MAX_READ_ONLY_VENV_ENTRIES} virtualenv entries", "Export without the virtualenv."),
    "alias_path": ("no links or junctions", "Remove them or export the files."),
    "special_file": ("regular files only", "Remove them or export the files."),
    "alternates": ("no alternate object stores", "Export the files."),
    "time_limit": (f"{WORKSPACE_SNAPSHOT_SECONDS:g} s a snapshot, "
                   f"{WORKSPACE_BUSY_SNAPSHOT_SECONDS:g} s on a busy host",
                   "Retry when load drops; if it repeats, export."),
    "head_unstable": ("HEAD refs must read the same twice", "Retry when load and Git work drop, or export."),
    "unreadable": ("every entry must be read", "Retry; if it repeats, export."),
    "baseline_deadline": (f"{WORKSPACE_SNAPSHOT_SECONDS:g} s for retries, "
                          f"{WORKSPACE_BUSY_SNAPSHOT_SECONDS:g} s busy",
                          "Retry when load and Git work drop, or export."),
    "unstable_after_retries": (f"{MAX_BASELINE_SNAPSHOTS} attempts", "Retry when writes stop, or export."),
}
SHOWN_FILES = 50  # changed files listed in a result
EVIDENCE_PATHS = 20
EVIDENCE_PATH_CHARS = 160
COMPARISON_UNKNOWN = "interrupted_or_unproven"
_WRITERS_DB = ".peerhub/cache/worktree-writers-v1.sqlite3"
_LOOSE_OBJECT = "loose-object"  # read-only entry for a loose object file or its fanout directory
_OBJECT_FANOUT = re.compile(r"[0-9a-f]{2}")
_OBJECT_SUFFIX = re.compile(r"(?:[0-9a-f]{38}|[0-9a-f]{62})")

# Status, fingerprint (or None), hash skipped, and for Git packs a separate stat fingerprint.
Entry = tuple[str, str | None, bool] | tuple[str, str | None, bool, str]
Snapshot = dict[str, Any]


def _named_refusals(causes: Sequence[str]) -> list[str]:
    return [cause for cause in _REFUSALS if cause in causes]


def baseline_refusal_path(causes: Sequence[str], paths: Mapping[str, str]) -> str | None:
    named = _named_refusals(causes)
    return paths.get(named[0]) if named else None


def baseline_refusal(causes: Sequence[str], *, at: str | None = None) -> str:
    """The read-only baseline refusal: the first cause in `_REFUSALS` order, its limit and one next step."""
    named = _named_refusals(causes)
    limit, advice = _REFUSALS[named[0] if named else "unreadable"]
    also = f" Also: {', '.join(named[1:])}." if named[1:] else ""
    location = f" at {clean_text(at)}" if at else ""
    return (f"Read-only baseline refused: {named[0] if named else 'unknown'} ({limit}){location}. {advice}"
            f" See docs/permissions.md#read-only-reviews-of-a-checkout.{also}")


def _read_only_deadline() -> float:
    """Deadline of a read-only snapshot or of baseline retries, longer on a busy host; the CPU sample comes first."""
    limit = WORKSPACE_SNAPSHOT_SECONDS * probe_timeout_factor()
    return time.monotonic() + limit


def _directory_identity(path: Path) -> tuple[int, int]:
    info = path.stat()
    if not info.st_ino:
        raise OSError("worktree identity unavailable")
    return info.st_dev, info.st_ino


def _writer_started(pid: int) -> float | None:
    try:
        process = psutil.Process(pid)
        return None if process.status() == psutil.STATUS_ZOMBIE else process.create_time()
    except psutil.NoSuchProcess:
        return None


@dataclass(frozen=True)
class Worktree:
    root: Path
    git_dir: Path
    identity: str

    @classmethod
    def discover(cls, workspace: str | Path) -> Worktree | None:
        ws = Path(workspace)
        # Separate calls avoid treating a newline in a valid POSIX path as a delimiter.
        top = _git(ws, "rev-parse", "--show-toplevel")
        git = _git(ws, "rev-parse", "--absolute-git-dir")
        if top is None or git is None:
            return None
        root, git_dir = (_git_path(raw) for raw in (top, git))
        identity = repr(tuple((os.path.normcase(str(path)), _directory_identity(path)) for path in (root, git_dir)))
        return cls(root, git_dir, hashlib.sha256(os.fsencode(identity)).hexdigest())

    def _connect(self, *, create: bool = False) -> sqlite3.Connection:
        path = Path.home().resolve() / _WRITERS_DB
        if (path.resolve() != path or path.is_relative_to(self.root) or path.is_relative_to(self.git_dir)
                or any((parent / ".git").exists() for parent in path.parents)):
            raise OSError("workspace writer registry must be outside the checkout and its Git directory")
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        mode = "rwc" if create else "rw"
        return sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=0.05)

    def enter(self, writer: str) -> bool:
        """Register a writer and invalidate overlapping windows in this worktree."""
        pid = os.getpid()
        try:
            started = _writer_started(pid)
        except psutil.Error as exc:
            raise OSError("workspace writer identity unavailable") from exc
        if started is None:
            raise OSError("workspace writer identity unavailable")
        with closing(self._connect(create=True)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS active_writers (worktree TEXT, writer TEXT, pid INTEGER NOT NULL, "
                         "started REAL NOT NULL, uncontested INTEGER NOT NULL, PRIMARY KEY (worktree, writer))")
            for old, owner, born in conn.execute("SELECT writer,pid,started FROM active_writers WHERE worktree=?",
                                                (self.identity,)).fetchall():
                try:
                    dead = _writer_started(owner) != born
                except (OSError, psutil.Error):
                    continue  # Unreadable ownership is still a possible overlapping writer.
                if dead:
                    conn.execute("DELETE FROM active_writers WHERE worktree=? AND writer=?", (self.identity, old))
            other = conn.execute("UPDATE active_writers SET uncontested=0 WHERE worktree=?", (self.identity,)).rowcount
            conn.execute("INSERT INTO active_writers VALUES (?,?,?,?,?)", (self.identity, writer, pid, started, not other))
            return not other

    def alone(self, writer: str, workspace: str | Path) -> bool:
        if self != self.discover(workspace):
            return False
        with closing(self._connect()) as conn:
            return conn.execute("SELECT uncontested FROM active_writers WHERE worktree=? AND writer=?",
                                (self.identity, writer)).fetchone() == (1,)

    def leave(self, writer: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM active_writers WHERE worktree=? AND writer=?", (self.identity, writer))


def _git_path(raw: bytes) -> Path:
    newline = b"\r\n" if os.name == "nt" and raw.endswith(b"\r\n") else b"\n"
    path = Path(os.fsdecode(raw.removesuffix(newline)))
    if not path.is_absolute():
        raise ValueError("Git did not return an absolute workspace path")
    return path.resolve(strict=True)


def _git(workspace: Path, *args: str, timeout_s: float = GIT_TIMEOUT_S,
         ok_codes: tuple[int, ...] = (0,)) -> bytes | None:
    try:
        # #1233: by absolute path, never a git inside the workspace. #1236: with the config and attributes the
        # workspace holds unable to start a program (filters, fsmonitor, external diff, textconv, hooks, transports).
        # -C names the folder (made absolute: the child runs in Git's own folder, outside the workspace).
        done = run_trusted_git(("-C", os.path.abspath(workspace)), *args, exclude=(workspace,), timeout=timeout_s)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode in ok_codes else None


def read_only_git_roots(workspace: Path) -> tuple[Path, Path, Path] | None:
    tree = Worktree.discover(workspace)
    if tree is None:
        return None
    common = _git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return (tree.root, tree.git_dir, _git_path(common)) if common else None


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


def _local_workspace(workspace: str | None) -> Path | None:
    """Resolve a workspace, skipping relative paths and network drives."""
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
        return None if remote(path) else path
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
    path = _local_workspace(workspace)
    return _diff_stat(lambda *args: _git(path, *args)) if path is not None else None


def inspect_progress(workspace: str | None, request_head: str | None, *, deadline: float | None = None) -> dict[str, Any]:
    """Count commits since a verified ancestor and measure tracked working-tree changes."""
    deadline = time.monotonic() + WORKSPACE_SNAPSHOT_SECONDS if deadline is None else deadline
    path = _local_workspace(workspace) if time.monotonic() < deadline else None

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


def _bounded_digest(path: Path, allowance: int, *, deadline: float | None = None) -> tuple[str | None, int]:
    """Return SHA-256 (or None if the read fails or exceeds a limit) and bytes actually read."""
    digest, size = hashlib.sha256(), 0
    if deadline is not None and time.monotonic() >= deadline:
        return None, size
    try:
        with path.open("rb") as handle:
            while deadline is None or time.monotonic() < deadline:
                chunk = handle.read(min(1024 * 1024, allowance + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > allowance:
                    return None, size
                digest.update(chunk)
    except OSError:
        return None, size  # bytes read before the error still count
    if deadline is not None and time.monotonic() >= deadline:
        return None, size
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
    # #1236: status no longer starts Git inside a submodule (its config is not pinned), so edits in a submodule's work
    # tree do not show; a checkout with submodules never proves a complete comparison.
    partial = os.path.lexists(root / ".gitmodules")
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
                    digest, size = _bounded_digest(full, allowance, deadline=deadline)
                    budget += size  # every byte read counts, also for a file that grew past the allowance
                    if digest is None:
                        skipped = partial = True
                    else:
                        hashed += 1
            else:
                skipped = partial = True
        except OSError:
            skipped = partial = True
        entries[path] = (code, digest, skipped)
    return {"head": head.decode("ascii", "replace").strip() if head else None,
            "entries": entries, "partial": partial, "paths_complete": True}


def _head_ref_chain(ws: Path, git_dir: Path, common_dir: Path) -> list[tuple[str, Path]] | None:
    deadline = time.monotonic() + WORKSPACE_SNAPSHOT_SECONDS

    def git(*args: str, ok_codes: tuple[int, ...] = (0,)) -> bytes | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        return _git(ws, *args, timeout_s=min(GIT_TIMEOUT_S, remaining), ok_codes=ok_codes)

    seen = {"HEAD"}
    ref = "HEAD"
    chain: list[tuple[str, Path]] = []
    while True:
        raw = git("symbolic-ref", "--quiet", "--no-recurse", "--", ref, ok_codes=(0, 1))
        if raw is None:
            return None
        if not raw:  # Detached HEAD or a final ref, which may be packed or unborn.
            return chain
        ref = os.fsdecode(raw.removesuffix(b"\n").removesuffix(b"\r"))
        if ref in seen:
            return None
        seen.add(ref)
        if ref.startswith("main-worktree/"):
            path = common_dir / ref.removeprefix("main-worktree/")
        else:
            location = git("rev-parse", "--git-path", ref)
            if not location:
                return None
            path = ws / os.fsdecode(location.removesuffix(b"\n").removesuffix(b"\r"))
        # Keep the lexical path so a filesystem symlink at the ref is still inventoried.
        path = Path(os.path.abspath(path))
        if not (path.is_relative_to(git_dir) or path.is_relative_to(common_dir)):
            return None
        chain.append((ref, path))


def _is_reparse(info: os.stat_result) -> bool:
    return bool((getattr(info, "st_file_attributes", 0) or 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _venv_site_packages(marker: Path, deadline: float) -> tuple[Path, ...]:
    def real_directory(path: Path) -> bool:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        return stat.S_ISDIR(info.st_mode) and not _is_reparse(info)

    info = marker.lstat()
    if not stat.S_ISREG(info.st_mode) or _is_reparse(info):
        return ()
    with marker.open("rb") as stream:
        config = stream.read(16 * 1024 + 1)
    if len(config) > 16 * 1024:
        return ()
    try:
        lines = config.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return ()
    if not any(key.strip().lower() == "home" and value.strip()
               for key, _, value in (line.partition("=") for line in lines)):
        return ()

    root = marker.parent
    try:
        (root / ".git").lstat()
    except FileNotFoundError:
        pass
    else:
        return ()
    packages: list[Path] = []
    windows_lib = root / "Lib"
    windows_packages = windows_lib / "site-packages"
    if real_directory(windows_lib) and real_directory(windows_packages):
        packages.append(windows_packages)
    posix_lib = root / "lib"
    if real_directory(posix_lib):
        with os.scandir(posix_lib) as children:
            for index, child in enumerate(children):
                if time.monotonic() >= deadline:
                    raise TimeoutError("read-only workspace snapshot limit")
                if index >= MAX_READ_ONLY_VENV_ENTRIES:
                    raise TimeoutError("read-only virtualenv layout limit")
                if child.name.startswith("python"):
                    version = Path(child.path)
                    candidate = version / "site-packages"
                    if real_directory(version) and real_directory(candidate):
                        packages.append(candidate)
    return tuple(packages)


@dataclass(frozen=True)
class ReadOnlyWorkspace:
    """A filesystem inventory scope resolved for one baseline and its exit comparison.

    Ignored common-dir refs and external `objects/info/alternates` stores are outside the inventory;
    an `alternates` file marks the snapshot partial.
    """

    paths: tuple[tuple[str, Path], ...]
    pack_dirs: frozenset[Path] = frozenset()
    ignored: Callable[[Path], bool] | None = None
    ref_parents: frozenset[Path] = frozenset()
    verify_head: Callable[[], bool] | None = None
    git_dirs: frozenset[Path] = frozenset()

    @classmethod
    def discover(cls, workspace: str | Path) -> ReadOnlyWorkspace | None:
        ws = Path(workspace).resolve(strict=True)
        roots = read_only_git_roots(ws)
        if roots is None:
            if _local_workspace(str(ws)) is None or not ws.is_dir():
                return None
            for parent in (ws, *ws.parents):
                try:
                    (parent / ".git").lstat()
                except FileNotFoundError:
                    continue
                return None  # A failed Git inventory must not fall back to a directory snapshot.
            return cls((("", ws),))
        root, git_dir, common_dir = roots
        head_chain = _head_ref_chain(ws, git_dir, common_dir)
        if head_chain is None or not ws.is_relative_to(root):
            return None
        head_refs = {path for _, path in head_chain}
        refs = common_dir / "refs"
        worktree_refs = refs / "worktree"
        worktrees = common_dir / "worktrees"
        common_ignored = ((worktrees, refs, common_dir / "logs", common_dir / "FETCH_HEAD", common_dir / "ORIG_HEAD")
                          if common_dir != git_dir else (worktrees,))
        ref_parents = frozenset(
            parent
            for ref in head_refs | {worktree_refs}
            if git_dir == common_dir or not ref.is_relative_to(git_dir)
            for parent in ref.parents
            if any(parent.is_relative_to(ignored_root) for ignored_root in common_ignored)
            and not parent.is_relative_to(worktree_refs)
        )

        def key(path: Path) -> str:
            return str(path).lower() if os.name == "nt" else str(path)  # as pathlib compares

        exact = frozenset(key(ignored_root) for ignored_root in common_ignored)
        under = tuple(ignored_root + os.sep for ignored_root in exact)

        def ignored(path: Path) -> bool:
            # A string prefix test first: pathlib's ancestor walk on every entry dominated the snapshot (#1298).
            text = key(path)
            if text not in exact and not text.startswith(under):
                return False
            return not path.is_relative_to(worktree_refs) and path not in head_refs and path not in ref_parents

        paths = [("", root)]
        if not git_dir.is_relative_to(root) or git_dir.is_relative_to(worktrees):
            paths.append((".git/", git_dir))
        if common_dir != git_dir and not common_dir.is_relative_to(root):
            paths.append(("../.git-common/", common_dir))
        pack_dirs = frozenset({git_dir / "objects" / "pack", common_dir / "objects" / "pack"})
        def verify_head() -> bool:
            return _head_ref_chain(ws, git_dir, common_dir) == head_chain

        return cls(tuple(paths), pack_dirs, ignored, ref_parents, verify_head,
                   git_dirs=frozenset({git_dir, common_dir}))

    def baseline_snapshot(self) -> Snapshot:
        """Snapshot until two consecutive complete snapshots agree, or fail closed with a partial one.

        Another lane's git activity (repack, ref update, fetch) in a shared common dir can change entries or
        make a file vanish mid-walk. Causes that a retry cannot clear return at once. One overall deadline of
        WORKSPACE_SNAPSHOT_SECONDS (WORKSPACE_BUSY_SNAPSHOT_SECONDS on a busy host) stops later retries
        (`baseline_deadline`), but a complete first attempt always gets its confirming second attempt so a slow,
        stable workspace is not refused. An attempt is a snapshot() plus verify_head, each with its own deadline, so
        the worst case is about two attempts in total when the first runs past the deadline, otherwise the deadline
        plus one attempt; never more than MAX_BASELINE_SNAPSHOTS.
        The ask lease budgets this worst case as WORKSPACE_BASELINE_SECONDS.
        This is an interim for #1131; the snapshot scope is unchanged.
        """
        deadline = _read_only_deadline()
        stop_cause = "unstable_after_retries"
        previous: Snapshot | None = None
        current: Snapshot = {"head": None, "entries": {}, "partial": True, "paths_complete": False,
                             "partial_causes": []}
        for attempt in range(MAX_BASELINE_SNAPSHOTS):
            if attempt:
                if time.monotonic() >= deadline and not (attempt == 1 and previous is not None):
                    stop_cause = "baseline_deadline"
                    break
                time.sleep(BASELINE_RETRY_PAUSE_SECONDS * attempt)
            current = self.snapshot()
            if self.verify_head is not None and not self.verify_head():
                current["partial_causes"] = sorted({*current.get("partial_causes", ()), "head_unstable"})
                current.update(partial=True, paths_complete=False)
            if current["partial"]:
                if not set(current["partial_causes"]) <= _RETRYABLE_PARTIAL_CAUSES:
                    return current
                previous = None
                continue
            if previous is not None and previous["entries"] == current["entries"]:
                return current
            previous = current
        current["partial_causes"] = sorted({*current.get("partial_causes", ()), stop_cause})
        current.update(partial=True, paths_complete=False)
        return current

    def snapshot(self) -> Snapshot:
        deadline = _read_only_deadline()
        entries: dict[str, Entry] = {}
        regular_entries = 0
        venv_entries = 0
        budget = 0
        pack_budget = 0
        object_dirs = {d / "objects" for d in self.git_dirs}
        commit_graph_paths = {d / "info" / name for d in object_dirs for name in ("commit-graph", "commit-graphs")}
        cause_paths: dict[str, str] = {}
        alternates = next((p for d in object_dirs if (p := d / "info" / "alternates").is_file()), None)
        if alternates is not None:
            cause_paths["alternates"] = str(alternates)
        partial = bool(cause_paths)
        paths_complete = True

        def count_entry(*, venv: bool, record: bool = True) -> None:
            nonlocal regular_entries, venv_entries
            if venv:
                if venv_entries >= MAX_READ_ONLY_VENV_ENTRIES:
                    raise TimeoutError("read-only virtualenv entry limit")
                venv_entries += 1
            else:
                if regular_entries >= MAX_READ_ONLY_ENTRIES:
                    raise TimeoutError("read-only workspace entry limit")
                regular_entries += int(record)

        def visit(path: Path, label: str, *, own_git_dir: bool, tree_root: bool = False,
                  inside_git: bool = False, packages: tuple[Path, ...] = ()) -> None:
            nonlocal budget, pack_budget, partial, paths_complete
            if time.monotonic() >= deadline:
                raise TimeoutError("read-only workspace snapshot limit")
            if path in commit_graph_paths:
                return
            if not own_git_dir and self.ignored is not None and self.ignored(path):
                return
            info = path.lstat()
            entry_path = label or "."
            mode = info.st_mode
            inside_git = inside_git or path in self.git_dirs
            if inside_git:
                packages = ()
            fingerprint = f"{mode}:{info.st_dev}:{info.st_ino}"
            is_reparse = _is_reparse(info)
            if stat.S_ISDIR(mode) and not is_reparse:
                record_directory = own_git_dir or path not in self.ref_parents
                with os.scandir(path) as children:
                    prefix: list[os.DirEntry[str]] = []
                    if not (tree_root or inside_git or packages):
                        for child in children:
                            if time.monotonic() >= deadline:
                                raise TimeoutError("read-only workspace snapshot limit")
                            if len(prefix) >= MAX_READ_ONLY_ENTRIES + MAX_READ_ONLY_VENV_ENTRIES:
                                raise TimeoutError("read-only workspace directory limit")
                            prefix.append(child)
                            if child.name == "pyvenv.cfg":
                                packages = _venv_site_packages(Path(child.path), deadline)
                                break
                    count_entry(venv=bool(packages), record=record_directory)
                    if record_directory:
                        loose_fanout = path.parent in object_dirs and _OBJECT_FANOUT.fullmatch(path.name)
                        entries[entry_path] = (_LOOSE_OBJECT if loose_fanout else "?", fingerprint, False)
                    for child in chain(prefix, children):
                        visit(Path(child.path), f"{label.rstrip('/')}/{child.name}" if label else child.name,
                              own_git_dir=own_git_dir, inside_git=inside_git, packages=packages)
                return

            count_entry(venv=bool(packages))
            if stat.S_ISLNK(mode):
                entries[entry_path] = ("?", "link:" + os.readlink(path), False)
                partial = True  # a write through an alias can escape the inventory
                cause_paths.setdefault("alias_path", str(path))
                paths_complete = False
            elif is_reparse:
                partial = True
                cause_paths.setdefault("alias_path", str(path))
                paths_complete = False
            elif stat.S_ISREG(mode):
                if path.parent in self.pack_dirs:
                    allowance = MAX_TOTAL_PACK_HASH_BYTES - pack_budget
                    digest = None
                    if 0 <= info.st_size <= allowance:
                        digest, size = _bounded_digest(path, allowance, deadline=deadline)
                        pack_budget += size
                    if digest is None:
                        partial = True
                        if not 0 <= info.st_size <= allowance:
                            cause_paths.setdefault("pack_hash_budget", str(path))
                        else:
                            cause_paths.setdefault("time_limit" if time.monotonic() >= deadline else "unreadable",
                                                   str(scanned_root))
                    entries[entry_path] = (
                        "?",
                        digest,
                        digest is None,
                        f"{mode}:{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}",
                    )
                elif packages and (
                    path.name.lower() not in {"pyvenv.cfg", "sitecustomize.py", "usercustomize.py"}
                    and path.suffix.lower() != ".pth"
                    and any(path.is_relative_to(root)
                            and not (path.parent == root and path.suffix.lower() == ".py")
                            and not path.is_relative_to(root / "__pycache__")
                            and not path.is_relative_to(root / "_distutils_hack") for root in packages)
                ):
                    entries[entry_path] = ("?", f"{fingerprint}:{info.st_size}:{info.st_mtime_ns}", False)
                else:
                    loose_object = (path.parent.parent in object_dirs and _OBJECT_FANOUT.fullmatch(path.parent.name)
                                    and _OBJECT_SUFFIX.fullmatch(path.name))
                    allowance = min(MAX_HASH_BYTES, MAX_TOTAL_HASH_BYTES - budget)
                    digest = None
                    if 0 <= info.st_size <= allowance:
                        digest, size = _bounded_digest(path, allowance, deadline=deadline)
                        budget += size
                    if digest is None:
                        partial = True
                        if not 0 <= info.st_size <= allowance:
                            cause_paths.setdefault("hash_budget", str(path))
                        else:
                            cause_paths.setdefault("time_limit" if time.monotonic() >= deadline else "unreadable",
                                                   str(scanned_root))
                    entries[entry_path] = (
                        _LOOSE_OBJECT if loose_object else "?",
                        # A loose object also records its size, which a skipped hash compares.
                        f"{fingerprint}:{info.st_size}:{info.st_mtime_ns}:{digest}" if loose_object
                        else f"{fingerprint}:{info.st_mtime_ns}:{digest}",
                        digest is None,
                    )
            else:
                partial = True
                cause_paths.setdefault("special_file", str(path))
                paths_complete = False

        for label, scanned_root in self.paths:
            try:
                if scanned_root.resolve(strict=True) != scanned_root:
                    partial = True
                    cause_paths.setdefault("alias_path", str(scanned_root))
                    paths_complete = False
                    continue
                visit(scanned_root, label, own_git_dir=label == ".git/" and len(self.git_dirs) > 1, tree_root=True)
            except (OSError, RuntimeError) as error:  # TimeoutError is an OSError
                partial = True
                cause = _LIMIT_CAUSES.get(str(error), "unreadable") if isinstance(error, TimeoutError) else "unreadable"
                cause_paths.setdefault(cause, str(scanned_root))
                paths_complete = False
                break
        return {"head": None, "entries": entries, "partial": partial, "paths_complete": paths_complete,
                "partial_causes": sorted(cause_paths), "partial_cause_paths": cause_paths}


def _change(before: Entry | None, after: Entry | None) -> str:
    if after is None:
        return "deleted" if before is not None and before[0] in {"?", _LOOSE_OBJECT} else "restored"
    code = after[0]
    if code in {"?", _LOOSE_OBJECT}:
        return "added" if before is None or before[0] not in {"?", _LOOSE_OBJECT} else "modified"
    if code.startswith("u"):
        return "modified"  # an unresolved merge conflict whose worktree file changed
    if len(code) == 2 and code[1] == "D":  # deleted in the worktree, whatever the index holds (for example `AD`)
        return "deleted"
    if "A" in code or (("R" in code or "C" in code) and before is None):
        return "added" if before is None or before[0] != code else "modified"
    if "D" in code:
        return "deleted"
    return "modified"


def _differs(before: Entry | None, after: Entry | None) -> bool:
    if before is None and after is not None and after[0] == _LOOSE_OBJECT and not after[2]:
        return False  # Object creation can be incidental to a read-only provider turn.
    if before is None or after is None:
        return before != after
    if before[0] == after[0] == _LOOSE_OBJECT and before[1] and after[1]:
        if before[2] or after[2]:
            return before[1] != after[1]  # no digest to compare: any stat change counts (fail closed)
        old, new = before[1].split(":"), after[1].split(":")
        if len(old) == len(new) == 6:  # a loose object file, not a fanout directory
            return old[5] != new[5]  # #1133: Git freshens an existing object's mtime; only its content counts
    if before[2] or after[2]:  # a hash skipped by a limit: compare status, plus stat fingerprint when both have it
        if len(before) > 3 and len(after) > 3:
            return before[0] != after[0] or before[3] != after[3]
        return before[0] != after[0]
    return before != after


def _path_complete(path: str, after: Snapshot) -> bool:
    incomplete = after.get("incomplete_prefixes")
    if incomplete is None:
        return bool(after.get("paths_complete", not after.get("partial")))
    if path.startswith("../add-dir-"):
        return not any(path.startswith(prefix) for prefix in incomplete if prefix)
    return "" not in incomplete


def changed_paths(before: Snapshot, after: Snapshot) -> dict[str, str]:
    old, new = before["entries"], after["entries"]
    return {
        path: _change(old.get(path), new.get(path))
        for path in set(old) | set(new)
        if (_path_complete(path, after) or path in new) and _differs(old.get(path), new.get(path))
    }


def changes(before: Snapshot | None, after: Snapshot | None) -> dict[str, Any]:
    """Files whose status or content differ between the two snapshots, with a one-line `summary`."""
    if before is None or after is None:
        return {"status": "unavailable"}
    return change_evidence(changed_paths(before, after), head_changed=before["head"] != after["head"],
                           partial=before["partial"] or after["partial"])


def change_evidence(changed: Mapping[str, str], *, head_changed: bool = False, partial: bool = False) -> dict[str, Any]:
    files = [{"path": path, "change": changed[path]} for path in sorted(changed)]
    result: dict[str, Any] = {"status": "observed", "count": len(files), "files": files[:SHOWN_FILES],
                              "head_changed": head_changed, "partial": partial or len(files) > SHOWN_FILES}
    result["summary"] = summary(result)
    return result


class DisplayChangeEvidence(dict[str, Any]):
    """Keep sanitized display names available for retries without adding them to JSON."""

    def __init__(self, evidence: dict[str, Any], display_paths: dict[str, str]) -> None:
        super().__init__(evidence)
        self.display_paths = display_paths
        self["summary"] = summary(dict(self, files=[{"path": display_paths[item["path"]]}
                                                   for item in self["files"] if item["path"] in display_paths]))


def comparison(workspace: str | Path, before: Snapshot, after: Snapshot,
               redact: Callable[[str], str]) -> dict[str, Any]:
    """Bound persisted evidence independently of the immediate ask display."""
    changed = set(changed_paths(before, after))
    old_head, new_head = before["head"], after["head"]
    complete = not (before["partial"] or after["partial"])
    if not old_head or not new_head:
        complete = False
    elif old_head != new_head:
        # Snapshot status alone omits files committed during the window.
        raw = _git(Path(workspace), "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames",
                   "-z", old_head, new_head, "--", ".")
        if raw is None:
            complete = False
        else:
            changed.update(os.fsdecode(path) for path in raw.split(b"\0") if path)
    sample = [clean_text(redact(path))[:EVIDENCE_PATH_CHARS] for path in sorted(changed)[:EVIDENCE_PATHS]]
    return {"comparison_complete": complete, "changed_count": len(changed) if complete else None,
            "changed_count_lower_bound": len(changed), "paths": sample, "paths_omitted": len(changed) - len(sample)}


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
    if partial and evidence.get("count") is None:
        return f"changed: unknown (comparison incomplete){head}"
    if not count:
        return f"changed: no files{partial}{head}"
    if not files:
        return f"changed: {count} file{'s' if count != 1 else ''}{partial}{head}"
    listed = files[:5]
    extra = count - len(listed)
    shown = ", ".join(listed) + (f" +{extra}" if extra > 0 else "")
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
