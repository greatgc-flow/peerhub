"""Find absolute paths a prompt names outside the ask's readable roots.

Peer file tools are granted the workspace and `--add-dir` roots; a prompt that points elsewhere wastes peer turns on
denials. This is a warning, not a refusal: a path may be a mere mention. Matching is lexical: mentions are never
probed on disk, and drive paths compare with Windows rules, POSIX paths with POSIX rules, each only against roots of
the same syntax. A bare single-segment POSIX path (`/etc`) is not flagged, so slash commands such as `/review` stay quiet.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
import stat
from collections.abc import Iterable, Sequence
from pathlib import Path
from types import ModuleType

from peerhub.cli.store_select import escape_controls

OUTSIDE_ROOTS_SHOWN = 5
PATH_DISPLAY_CHARS = 160
_DRIVE = re.compile(r"[A-Za-z]:[\\/]")
# Backticks or quotes around exactly one path keep its spaces and parentheses; an apostrophe inside a word is no quote.
_SPAN = re.compile(r"`([^`\n]+)`|\"([^\"\n]+)\"|(?<!\w)'([^'\n]+)'(?!\w)")
# A scheme has two or more characters, so `D://x` stays a drive path; a URL ends at a delimiter, so it masks no neighbour.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+://[^\s\"'`<>()\[\]{}]*")
_STOP = r"\s\"'`<>|*?()\[\]{},;"
_BARE = re.compile(rf"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^{_STOP}]*|(?<![\w:/\\.~-])/[^{_STOP}/]+/[^{_STOP}]*")


def _syntax(path: str) -> ModuleType | None:
    return ntpath if _DRIVE.match(path) else posixpath if path.startswith("/") else None


def _is_path(text: str) -> bool:
    return bool(_DRIVE.match(text) or text.startswith("/") and "/" in text[1:])


def host_roots(roots: Iterable[str | Path]) -> list[str]:
    """CLI roots made absolute by host rules: on Windows `-w /work` names the current drive's `\\work`; on POSIX `..`
    is not collapsed, so a `link/..` root keeps the spelling its resolution needs."""
    # Windows collapses `..` before resolving links and must turn `//server/share` into its UNC spelling
    return [os.path.abspath(root) if os.name == "nt" else os.path.join(os.getcwd(), root) for root in roots]


def _root_keys(roots: Iterable[str | Path]) -> set[tuple[str, str]]:
    """Each root covers only paths of its own syntax. A native root is keyed by resolving its original spelling (`..`
    after a link climbs from the link's target); its lexical spelling counts only when it resolves to the same place."""
    keys: set[tuple[str, str]] = set()
    for root in (str(root) for root in roots):
        module = _syntax(root)
        if module is None or module.__name__ == os.path.__name__:
            root, module = os.path.join(os.getcwd(), root), os.path
            if _syntax(root) is None:
                continue  # a UNC root covers no drive or POSIX spelling; resolving it could touch the network
            canonical = os.path.realpath(root)
            lexical = os.path.normpath(root)
            forms = (canonical, lexical) if os.path.realpath(lexical) == canonical else (canonical,)
        else:
            forms = (root,)
        for form in forms:
            if _syntax(form) is module:
                keys.add((module.__name__, module.normcase(module.normpath(form))))
    return keys


def outside_root_paths(text: str, roots: Iterable[str | Path]) -> list[str]:
    """Absolute paths in `text` (URLs ignored) under none of `roots`; the first spelling of each distinct path."""
    found: list[str] = []

    def take_span(match: re.Match[str]) -> str:
        inner = next(group for group in match.groups() if group is not None)
        if not _is_path(inner):
            return match.group(0)
        found.append(inner)
        return " "

    bare = _BARE.finditer(_URL.sub(" ", _SPAN.sub(take_span, text)))
    found += [path for match in bare if _is_path(path := match.group(0).rstrip(".:"))]
    keys = _root_keys(roots)
    seen: set[tuple[str, str]] = set()
    outside: list[str] = []
    for path in found:
        module = ntpath if _DRIVE.match(path) else posixpath
        key = (module.__name__, module.normcase(module.normpath(path)))
        if key in seen:
            continue
        seen.add(key)
        if not any(rm == key[0] and (key[1] == root or key[1].startswith(root if root.endswith(module.sep) else root + module.sep))
                   for rm, root in keys):
            outside.append(path)
    return outside


def _display(path: str) -> str:
    text = escape_controls(path)
    return text if len(text) <= PATH_DISPLAY_CHARS else text[:PATH_DISPLAY_CHARS - 3] + "..."


def outside_roots_warning(paths: Sequence[str], *, scope: str, action: str) -> str | None:
    if not paths:
        return None
    shown = ", ".join(map(_display, paths[:OUTSIDE_ROOTS_SHOWN]))
    more = f" (+{len(paths) - OUTSIDE_ROOTS_SHOWN} more)" if len(paths) > OUTSIDE_ROOTS_SHOWN else ""
    return (f"Warning: the prompt names {len(paths)} absolute path(s) outside {scope}: {shown}{more}. "
            f"The peer may be denied them; {action}.")



def nested_git_advisory(workspace: Path) -> str | None:
    """Warn about direct child Git entries under a workspace without its own Git entry."""
    try:
        (workspace / ".git").lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return None
    else:
        return None

    try:
        children = sorted(workspace.iterdir(), key=lambda child: child.name)
    except OSError:
        return None
    repositories: list[tuple[str, bool]] = []
    for child in children:
        try:
            info = child.lstat()
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            git = (child / ".git").lstat()
        except OSError:
            continue
        repositories.append((child.name, stat.S_ISDIR(git.st_mode)))

    if not repositories:
        return None
    name, git_directory = repositories[0]
    more = f" (+{len(repositories) - 1} more)" if len(repositories) > 1 else ""
    alternative = ", or make that folder -w if nothing else changes it during the ask" if git_directory else ""
    return (f"Warning: '{_display(name)}' below the workspace has its own .git{more}. "
            "PeerHub grants this peer no git -C or cd to reach it: "
            f"put the commit, log and diff in the brief{alternative}.")
