"""The whole-tree gate of a host check (#1213, T3): compare the workspace with the trusted base commit.

The base is the commit ID that `HEAD` named when PeerHub launched the ask, read before the peer started. Its tree is
listed by Git (`cat-file`, `ls-tree`: no work-tree access, no filters, no fsmonitor, no replace objects) and every tree
object is re-hashed here, so object files the peer may have written cannot change what the base says. Working-tree
files are hashed here as Git blobs; no Git process reads the work tree.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from peerhub.extensions.adapters.process import BoundedProcess

GIT_SECONDS = 60.0
MAX_ENTRIES = 300_000  # files and folders walked in one workspace
MAX_HASH_BYTES = 1024 * 1024 * 1024  # tracked bytes hashed in one scan
MAX_LISTING_BYTES = 256 * 1024 * 1024
# Names that change what an allowed argv runs (pytest and Python start-up), matched case-insensitively.
EXEC_CONFIG_NAMES = frozenset({
    "conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "setup.cfg", "tox.ini",
    "sitecustomize.py",
    "usercustomize.py", "pytest.py", "py.py", "pytest", "_pytest", "py", "pluggy", "pluggy.py",
})
EXEC_CONFIG_SUFFIXES = (".pth",)
# An untracked file with one of these suffixes outside the expected paths can be imported or started by the check.
IMPORTABLE_SUFFIXES = (".py", ".pyc", ".pyd", ".pyw", ".so", ".pth", ".dll", ".exe", ".com", ".bat", ".cmd", ".ps1",
                       ".vbs", ".wsf", ".cpl", ".scr", ".msc")
# Untracked folders not walked when no tracked path lies inside them: they are not on the check's import path
# (PYTHONPYCACHEPREFIX makes `__pycache__` folders unused; a node path may not name a folder that starts with `.`).
SKIPPED_UNTRACKED_DIRS = frozenset({"__pycache__", ".venv", "venv", "node_modules", ".tox", ".nox", ".mypy_cache",
                                    ".pytest_cache", ".ruff_cache", ".git"})
_GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1"}
_GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=", "-c", "protocol.allow=never")


class TreeUnverified(RuntimeError):
    """The base tree or the workspace could not be read completely; the check is skipped."""


@dataclass
class TreeReport:
    changed_outside: list[str] = field(default_factory=list[str])  # tracked files outside the expected paths that differ
    exec_config: list[str] = field(default_factory=list[str])  # execution-config files untracked or differing anywhere
    untracked_importable: list[str] = field(default_factory=list[str])  # untracked importable files outside expected paths
    links: list[str] = field(default_factory=list[str])  # untracked or changed links and junctions
    digest: str = ""  # the tree that ran: base plus every differing tracked file and every untracked file name

    @property
    def reason(self) -> str | None:
        if self.links:
            return "tree_link"
        if self.exec_config:
            return "exec_config_changed"
        if self.changed_outside:
            return "tree_changed_outside_expected"
        if self.untracked_importable:
            return "untracked_outside_expected"
        return None

    def evidence(self) -> dict[str, object]:
        return {name: values[:20] for name, values in (("changed_outside", self.changed_outside),
                                                         ("exec_config", self.exec_config),
                                                         ("untracked_importable", self.untracked_importable),
                                                         ("links", self.links)) if values}


def git_env() -> dict[str, str]:
    inherited = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                 "GIT_EXTERNAL_DIFF", "GIT_EXEC_PATH", "GIT_ATTR_SOURCE"}
    return {**{k: v for k, v in os.environ.items() if k.upper() not in inherited and not k.upper().startswith("GIT_CONFIG_")},
            **_GIT_ENV, "NoDefaultCurrentDirectoryInExePath": "1"}


def git_program(exclude: Sequence[Path] = ()) -> str:
    """git.exe by absolute path from the absolute `PATH` entries outside `exclude` (never the current folder), so no
    git.exe a peer left in a workspace or `--add-dir` root runs."""
    roots = [os.path.normcase(str(root)) for root in exclude]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        folder = os.path.normcase(os.path.abspath(entry))
        if any(folder == root or folder.startswith(root.rstrip("\\/") + os.sep) for root in roots):
            continue
        candidate = os.path.join(entry, "git.exe" if sys.platform == "win32" else "git")
        if os.path.isfile(candidate):
            return candidate
    raise TreeUnverified("git was not found on PATH outside the writable roots")


def git(git_dir: Path, *args: str, deadline: float, max_bytes: int = 1_048_576, exclude: Sequence[Path] = ()) -> bytes:
    """Run one Git read in the contained job; raise TreeUnverified unless it exits 0 with its whole output."""
    remaining = min(GIT_SECONDS, deadline - time.monotonic())
    if remaining <= 0:
        raise TreeUnverified("the ask deadline elapsed during the tree gate")
    program = git_program(exclude)
    proc = BoundedProcess([program, f"--git-dir={git_dir}", *_GIT_SAFE, *args], stdin=None, cwd=str(Path(program).parent),
                          env=git_env(), timeout_s=remaining, max_bytes=max_bytes)
    if sys.platform == "win32":
        proc.start(suspended=True, contain_tree=True)
        try:
            proc.release_launch()
        except BaseException:
            proc.abort()
            raise
    else:
        proc.start()
    result = proc.wait()
    if (result.returncode != 0 or result.timed_out or result.output_truncated or result.drain_timed_out
            or not (result.stdout_eof and result.stderr_eof)):
        raise TreeUnverified(f"git {args[0]} did not complete")
    return result.stdout


def _object_id(kind: bytes, body: bytes, length: int) -> str:
    algorithm = hashlib.sha256 if length == 64 else hashlib.sha1
    return algorithm(kind + b" " + str(len(body)).encode("ascii") + b"\0" + body).hexdigest()


def head_commit(git_dir: Path, *, deadline: float, exclude: Sequence[Path] = ()) -> str:
    """The commit `HEAD` names in `git_dir` now (replace objects ignored)."""
    value = git(git_dir, "rev-parse", "--verify", "--end-of-options", "HEAD^{commit}", deadline=deadline,
                exclude=exclude).strip()
    text = value.decode("ascii", "replace")
    if len(text) not in (40, 64) or any(c not in "0123456789abcdef" for c in text):
        raise TreeUnverified("HEAD is not a commit ID")
    return text


def base_tree(git_dir: Path, commit: str, *, deadline: float, exclude: Sequence[Path] = ()) -> dict[str, tuple[str, str]]:
    """{path: (mode, object id)} of every non-tree entry of `commit`, with the commit and every tree re-hashed."""
    raw = git(git_dir, "cat-file", "commit", commit, deadline=deadline, exclude=exclude)
    if _object_id(b"commit", raw, len(commit)) != commit:
        raise TreeUnverified("the base commit object does not match its ID")
    first = raw.split(b"\n", 1)[0]
    if not first.startswith(b"tree "):
        raise TreeUnverified("the base commit names no tree")
    root = first[5:].decode("ascii", "replace")
    listing = git(git_dir, "ls-tree", "-r", "-t", "-z", "--full-tree", root, deadline=deadline,
                  max_bytes=MAX_LISTING_BYTES, exclude=exclude)
    entries: list[tuple[bytes, bytes, str]] = []  # (path, mode, oid)
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, _, path = record.partition(b"\t")
        parts = meta.split(b" ")
        if len(parts) != 3 or not path:
            raise TreeUnverified("unreadable tree listing")
        entries.append((path, parts[0], parts[2].decode("ascii", "replace")))
    children: dict[bytes, list[tuple[bytes, bytes, str]]] = {}
    tree_ids: dict[bytes, str] = {b"": root}
    for path, mode, oid in entries:
        parent, _, name = path.rpartition(b"/")
        children.setdefault(parent, []).append((name, mode, oid))
        if mode == b"040000":
            tree_ids[path] = oid
    for tree_path, oid in tree_ids.items():
        listed = children.get(tree_path, [])
        ordered = sorted(listed, key=lambda item: item[0] + (b"/" if item[1] == b"040000" else b""))
        body = b"".join((b"40000" if mode == b"040000" else mode) + b" " + name + b"\0" + bytes.fromhex(child)
                        for name, mode, child in ordered)
        if _object_id(b"tree", body, len(root)) != oid:
            raise TreeUnverified("a base tree object does not match its ID")
    return {path.decode("utf-8", "surrogateescape"): (mode.decode("ascii"), oid)
            for path, mode, oid in entries if mode != b"040000"}


def matches_expected(path: str, patterns: Sequence[str]) -> bool:
    """The `--expect-paths` rule of `workspace_changes.scope_breach`: a glob (`*` crosses `/`) or a literal folder."""
    globs = [pattern.replace("\\", "/") for pattern in patterns]
    folders = tuple(glob.rstrip("/") + "/" for glob in globs if not any(c in glob for c in "*?["))
    return path.startswith(folders) or any(fnmatch.fnmatchcase(path, glob) for glob in globs)


def is_exec_config(name: str) -> bool:
    lowered = name.lower()
    return (lowered in EXEC_CONFIG_NAMES or lowered.endswith(EXEC_CONFIG_SUFFIXES)
            or (lowered.startswith("python") and lowered.endswith(".exe")))


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _blob_matches(path: Path, oid: str, budget: list[int]) -> bool:
    data = path.read_bytes()
    budget[0] -= len(data)
    if budget[0] < 0:
        raise TreeUnverified("the workspace is too large to hash")
    if _object_id(b"blob", data, len(oid)) == oid:
        return True
    # A checkout with CRLF conversion stores LF; the same conversion is a pure function here, for text only.
    return (b"\r\n" in data and b"\0" not in data
            and _object_id(b"blob", data.replace(b"\r\n", b"\n"), len(oid)) == oid)


def scan(workspace: Path, tracked: dict[str, tuple[str, str]], base: str, expect_paths: Sequence[str], *,
         deadline: float) -> TreeReport:
    """Compare `workspace` with the verified base listing. Paths compare case-insensitively on Windows."""
    def fold(text: str) -> str:
        return text.lower() if sys.platform == "win32" else text

    by_key = {fold(path): path for path in tracked}
    tracked_dirs = {fold(path.rsplit("/", i)[0]) for path in tracked for i in range(1, path.count("/") + 1)}
    report = TreeReport()
    seen: set[str] = set()
    budget = [MAX_HASH_BYTES]
    digest_rows: list[str] = []
    count = 0
    stack = [""]
    while stack:
        relative = stack.pop()
        folder = workspace / relative if relative else workspace
        try:
            items = list(os.scandir(folder))
        except OSError as exc:
            raise TreeUnverified(f"cannot list {relative or '.'}") from exc
        for item in items:
            count += 1
            if count > MAX_ENTRIES or time.monotonic() > deadline:
                raise TreeUnverified("the workspace walk exceeded its bound")
            path = f"{relative}/{item.name}" if relative else item.name
            key = fold(path)
            if not relative and item.name.lower() == ".git":
                continue
            try:
                info = os.lstat(item.path)
            except OSError as exc:
                raise TreeUnverified(f"cannot read {path}") from exc
            entry = tracked.get(by_key.get(key, ""))
            if _is_link(info):
                if entry is None or entry[0] != "120000":
                    report.links.append(path)
                seen.add(key)
                digest_rows.append(f"link\0{path}")
                continue
            if stat.S_ISDIR(info.st_mode):
                if is_exec_config(item.name) and key not in tracked_dirs:
                    report.exec_config.append(path + "/")
                if key in tracked_dirs or item.name.lower() not in SKIPPED_UNTRACKED_DIRS:
                    stack.append(path)
                continue
            seen.add(key)
            if entry is None:
                digest_rows.append(f"untracked\0{path}\0{info.st_size}")
                if is_exec_config(item.name):
                    report.exec_config.append(path)
                elif item.name.lower().endswith(IMPORTABLE_SUFFIXES) and not matches_expected(path, expect_paths):
                    report.untracked_importable.append(path)
                continue
            mode, oid = entry
            try:
                same = mode in ("100644", "100755", "120000") and _blob_matches(Path(item.path), oid, budget)
            except OSError as exc:
                raise TreeUnverified(f"cannot read {path}") from exc
            if same:
                continue
            digest_rows.append(f"changed\0{path}\0{hashlib.sha256(Path(item.path).read_bytes()).hexdigest()}")
            if is_exec_config(item.name):
                report.exec_config.append(path)
            elif not matches_expected(path, expect_paths):
                report.changed_outside.append(path)
    for key, path in by_key.items():
        if key in seen or tracked[path][0] == "160000":
            continue
        digest_rows.append(f"deleted\0{path}")
        name = path.rsplit("/", 1)[-1]
        if is_exec_config(name):
            report.exec_config.append(path)
        elif not matches_expected(path, expect_paths):
            report.changed_outside.append(path)
    report.digest = hashlib.sha256("\n".join([base, *sorted(digest_rows)]).encode("utf-8", "surrogateescape")).hexdigest()
    for values in (report.changed_outside, report.exec_config, report.untracked_importable, report.links):
        values.sort()
    return report
