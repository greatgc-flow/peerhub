"""Git by absolute path for PeerHub's own Git reads (#1233).

On Windows, starting the bare name `git` searches the current folder before `PATH` unless
`NoDefaultCurrentDirectoryInExePath` is set, and `cwd=`/`-C` do not help: the executable is found before the child's
working folder applies. A `git.exe` that a writable peer leaves in the workspace could then run as the user. Every
PeerHub Git call therefore starts the program `git_program` returns: the first git on the absolute `PATH` entries,
never in the current folder's tree, a relative entry or an entry inside an excluded (writable) root.
"""
from __future__ import annotations

import os
import sys
import threading
from collections import Counter
from typing import Callable, Iterable

GIT_NAME = "git.exe" if sys.platform == "win32" else "git"
_NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"
_HELD: Counter[str] = Counter()  # root forms excluded for every Git call while an ask holds them
_HELD_LOCK = threading.Lock()


class GitUnavailable(OSError):
    """No git on `PATH` outside the current folder and the excluded roots. Not a FileNotFoundError, so callers that
    read a missing git as "no Git here" fail closed instead."""


def _forms(path: str) -> set[str]:
    """The lexical and the resolved form of `path`, case-folded as the platform compares paths."""
    return {os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.realpath(path))}


def _inside(path: set[str], roots: set[str]) -> bool:
    return any(form == root or form.startswith(root.rstrip("\\/") + os.sep) for form in path for root in roots)


def hold_excluded_roots(roots: Iterable[str | os.PathLike[str]]) -> Callable[[], None]:
    """Exclude `roots` (an ask's writable roots) from every `git_program` call in this process until the returned
    release runs, so a Git read that names only one root still skips the others. Concurrent holds add up."""
    forms: set[str] = set()
    for root in roots:
        forms |= _forms(os.fspath(root))
    with _HELD_LOCK:
        _HELD.update(forms)
    released = False

    def release() -> None:
        nonlocal released
        with _HELD_LOCK:
            if not released:
                released = True
                _HELD.subtract(forms)
                for form in forms:
                    if _HELD[form] <= 0:
                        del _HELD[form]
    return release


def git_program(exclude: Iterable[str | os.PathLike[str]] = ()) -> str:
    """The absolute path of the first git on the absolute `PATH` entries. An entry is skipped when it is relative, when
    it lies inside the current folder (only equal to it when that folder is a drive or filesystem root), or when it or
    the git in it lies inside an `exclude` root or a held root (lexically or once links are resolved). Raise
    GitUnavailable when no git remains."""
    roots: set[str] = set()
    for root in exclude:
        roots |= _forms(os.fspath(root))
    with _HELD_LOCK:
        roots |= set(_HELD)
    here: set[str] = set()
    try:
        here = _forms(os.getcwd())
    except OSError:  # a removed current folder: relative entries are skipped anyway
        pass
    here_tree = {form for form in here if os.path.dirname(form) != form}  # a cwd of "/" or "D:\" excludes only itself
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        folder = _forms(entry)
        if folder & here or _inside(folder, here_tree) or _inside(folder, roots):
            continue
        candidate = os.path.join(os.path.abspath(entry), GIT_NAME)
        if not os.path.isfile(candidate) or _inside(_forms(candidate), roots | here_tree):
            continue
        if sys.platform != "win32" and not os.access(candidate, os.X_OK):
            continue
        return candidate
    raise GitUnavailable("git was not found on PATH outside the current folder and the writable roots; install Git "
                         "or put its folder on PATH")


def block_current_folder_search() -> None:
    """Windows: stop this process, and the programs it starts, from finding executables in the current folder."""
    if sys.platform == "win32":
        os.environ[_NO_CWD_SEARCH] = "1"
