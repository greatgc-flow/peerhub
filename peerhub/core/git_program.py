"""Git by absolute path for PeerHub's own Git reads (#1233).

On Windows, starting the bare name `git` searches the current folder before `PATH` unless
`NoDefaultCurrentDirectoryInExePath` is set, and `cwd=`/`-C` do not help: the executable is found before the child's
working folder applies. A `git.exe` that a writable peer leaves in the workspace could then run as the user. Every
PeerHub Git call therefore starts the program `git_program` returns: the first git on the absolute `PATH` entries,
never the current folder, a relative entry or an entry inside an excluded (writable) root.
"""
from __future__ import annotations

import os
import sys
from typing import Iterable

GIT_NAME = "git.exe" if sys.platform == "win32" else "git"
_NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"


class GitUnavailable(OSError):
    """No git on `PATH` outside the current folder and the excluded roots. Not a FileNotFoundError, so callers that
    read a missing git as "no Git here" fail closed instead."""


def _forms(path: str) -> set[str]:
    """The lexical and the resolved form of `path`, case-folded as the platform compares paths."""
    return {os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.realpath(path))}


def _inside(path: set[str], roots: set[str]) -> bool:
    return any(form == root or form.startswith(root.rstrip("\\/") + os.sep) for form in path for root in roots)


def git_program(exclude: Iterable[str | os.PathLike[str]] = ()) -> str:
    """The absolute path of the first git on the absolute `PATH` entries. An entry is skipped when it is relative, when
    it is the current folder, or when it or the git in it lies inside an `exclude` root (lexically or once links are
    resolved). Raise GitUnavailable when no git remains."""
    roots: set[str] = set()
    for root in exclude:
        roots |= _forms(os.fspath(root))
    here: set[str] = set()
    try:
        here = _forms(os.getcwd())
    except OSError:  # a removed current folder: relative entries are skipped anyway
        pass
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        folder = _forms(entry)
        if folder & here or _inside(folder, roots):
            continue
        candidate = os.path.join(os.path.abspath(entry), GIT_NAME)
        if not os.path.isfile(candidate) or _inside(_forms(candidate), roots):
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
