"""Bounded, metadata-only listing of names used by PeerHub's temp creators."""
from __future__ import annotations

import ctypes
import os
import stat
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from peerhub.core import temp_names


class Root(TypedDict):
    path: str
    state: str


class SkippedRoot(TypedDict):
    path: str
    reason: str


class Entry(TypedDict):
    path: str
    label: str
    kind: str
    bytes: int | None
    age_seconds: int | None
    state: str


class Total(TypedDict):
    count: int
    bytes: int
    complete: bool


class TempReport(dict[str, Any]):
    """Listing payload with the enumeration outcome for the command's exit status."""

    def __init__(self, roots: list[Root], entries: list[Entry], totals: dict[str, Total],
                 *, incomplete: bool, opened: bool) -> None:
        skipped = [SkippedRoot(path=root["path"], reason=root["state"]) for root in roots
                   if root["state"] not in ("ok", "cut")]
        super().__init__(roots=roots, roots_skipped=skipped, entries=entries, totals=totals,
                         incomplete=incomplete, ownership_proven=False)
        self.opened = opened


@dataclass
class _Budget:
    remaining: int
    deadline: float
    clock: Callable[[], float]
    limited: bool = False

    def ready(self) -> bool:
        self.limited |= self.remaining <= 0 or self.clock() >= self.deadline
        return not self.limited


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _root_state(path: Path) -> str | None:
    if sys.platform == "win32":
        if str(path).startswith("\\\\"):
            return "network"
        drive_state = temp_names.windows_drive_state(path.anchor)
        if drive_state == "absent":
            return None
        if drive_state == "network":
            return "network"
        kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
        attributes = kernel.GetFileAttributesW
        attributes.argtypes = (ctypes.c_wchar_p,)
        attributes.restype = ctypes.c_uint32
        for component in (*reversed(path.parents), path):
            flags = attributes(str(component))
            if flags == 0xFFFFFFFF:
                return None if getattr(ctypes, "get_last_error")() in (2, 3, 15, 267) else "unreadable"
            if flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return "linked"
            if not flags & stat.FILE_ATTRIBUTE_DIRECTORY:
                return "unreadable" if component == path else None
        return "ok"
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError):
        return "unreadable"
    if _link(info):
        return "linked"
    return "ok" if stat.S_ISDIR(info.st_mode) else "unreadable"


def _scan(path: str, budget: _Budget, visit: Callable[[os.DirEntry[str]], None]) -> tuple[str, bool]:
    opened = False
    if not budget.ready():
        return "cut", opened
    try:
        with os.scandir(path) as records:
            opened = True
            while budget.ready():
                record = next(records, None)
                if record is None:
                    return "ok", opened
                budget.remaining -= 1
                visit(record)
    except (OSError, ValueError):
        return "unreadable", opened
    return "cut", opened


def _identity(info: os.stat_result) -> tuple[int, int] | None:
    return (info.st_dev, info.st_ino) if info.st_ino else None


def _replaced(before: os.stat_result, after: os.stat_result) -> bool:
    previous, current = _identity(before), _identity(after)
    return (_link(after) or not stat.S_ISDIR(after.st_mode)
            or (previous is not None and current is not None and previous != current))


def _size_folder(path: str, modified: float, budget: _Budget) -> tuple[int | None, float, str]:
    pending: list[tuple[str, os.stat_result | None]] = [(path, None)]
    size: int | None = None
    state = "ok"

    def visit(record: os.DirEntry[str]) -> None:
        nonlocal modified, size, state
        try:
            info = record.stat(follow_symlinks=False)
        except OSError:
            state = "unreadable"
            return
        modified = max(modified, info.st_mtime)
        if not _link(info) and stat.S_ISDIR(info.st_mode):
            pending.append((record.path, None))
        else:
            size = (size or 0) + info.st_size

    while pending:
        folder, previous = pending.pop()
        if previous is not None:
            try:
                current = os.lstat(folder)
            except OSError:
                return None, modified, "unreadable"
            if _replaced(previous, current):
                return None, modified, "unreadable"
            modified = max(modified, current.st_mtime)
            continue
        if not budget.ready():
            state = "cut"
            continue
        try:
            before = os.lstat(folder)
        except OSError:
            state = "unreadable"
            continue
        if _link(before) or not stat.S_ISDIR(before.st_mode):
            return None, modified, "unreadable"
        pending.append((folder, before))
        scanned, _ = _scan(folder, budget, visit)
        try:
            after = os.lstat(folder)
        except OSError:
            return None, modified, "unreadable"
        if _replaced(before, after):
            return None, modified, "unreadable"
        modified = max(modified, before.st_mtime, after.st_mtime)
        if scanned == "cut":
            state = "cut"
        elif scanned == "unreadable":
            state = "unreadable"

    return (0 if size is None and state == "ok" else size), modified, state


def list_temp(candidates: Iterable[str] | None = None, *, max_records: int = 200_000, max_seconds: float = 30.0,
              clock: Callable[[], float] = time.monotonic) -> TempReport:
    """Enumerate roots before sizing folders, sharing one record and time budget."""
    budget = _Budget(max_records, clock() + max_seconds, clock)
    now = time.time()
    roots: list[Root] = []
    entries: list[Entry] = []
    folders: list[tuple[Entry, float]] = []
    seen: set[str] = set()
    identities: set[tuple[int, int]] = set()
    opened = False

    def visit(record: os.DirEntry[str]) -> None:
        label = next((label for prefix, label in temp_names.LABELS.items() if record.name.startswith(prefix)), None)
        if label is None:
            return
        entry = Entry(path=record.path, label=label, kind="unknown", bytes=None, age_seconds=None, state="unreadable")
        entries.append(entry)
        try:
            info = record.stat(follow_symlinks=False)
        except OSError:
            return
        entry["age_seconds"] = max(0, int(now - info.st_mtime))
        if not _link(info) and stat.S_ISDIR(info.st_mode):
            entry.update(kind="folder", state="cut")
            folders.append((entry, info.st_mtime))
        else:
            entry.update(kind="link" if _link(info) else "file", bytes=info.st_size, state="ok")

    for candidate in temp_names.temp_candidates() if candidates is None else candidates:
        path = os.path.abspath(candidate)
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        if not budget.ready():
            roots.append(Root(path=path, state="not_read"))
            continue
        state = _root_state(Path(path))
        if state is None:
            continue
        if state == "ok":
            try:
                info = os.lstat(path)
            except OSError:
                roots.append(Root(path=path, state="unreadable"))
                continue
            if _link(info):
                roots.append(Root(path=path, state="linked"))
                continue
            identity = _identity(info)
            if identity is not None:
                if identity in identities:
                    continue
                identities.add(identity)
            first = len(entries)
            first_folder = len(folders)
            state, did_open = _scan(path, budget, visit)
            opened |= did_open
            if state == "unreadable":
                del entries[first:]
                del folders[first_folder:]
            else:
                entries[first:] = sorted(entries[first:], key=lambda entry: os.path.basename(entry["path"]))
                folders[first_folder:] = sorted(folders[first_folder:], key=lambda folder: os.path.basename(folder[0]["path"]))
        roots.append(Root(path=path, state=state))

    for entry, modified in folders:
        size, newest, state = _size_folder(entry["path"], modified, budget)
        entry.update(bytes=size, age_seconds=max(0, int(now - newest)), state=state)

    roots_complete = not any(root["state"] in ("cut", "not_read") for root in roots)
    totals = {label: Total(count=0, bytes=0, complete=roots_complete) for label in temp_names.LABELS.values()}
    for entry in entries:
        total = totals[entry["label"]]
        total["count"] += 1
        total["bytes"] += entry["bytes"] or 0
        total["complete"] &= entry["state"] == "ok"
    return TempReport(roots, entries, totals, incomplete=budget.limited, opened=opened)
