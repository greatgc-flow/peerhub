"""Claude config folders seen by PeerHub processes, so a monitor finds leads of other workspaces (#1056).

Each workspace may set its own CLAUDE_CONFIG_DIR. Every CLI run remembers its folder (else ~/.claude) in one small
user-level file, `<PEERHUB_CONFIG_HOME or ~/.peerhub/config>/lead-dirs.json`: an absolute real path, a last-seen time and the folder's device and file id,
nothing else. Only a folder with a real `sessions` folder is kept; at most REGISTRY_CAP, newest first. Reading and
writing are best effort: a damaged or missing file is an empty registry and never fails a command."""
from __future__ import annotations

import json
import math
import os
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

REGISTRY_CAP = 32
_RECORD_LOCK = threading.RLock()
_WRITE_RETRIES = 5
REGISTRY_NAME = "lead-dirs.json"
REGISTRY_MAX_BYTES = 64 * 1024
PATH_MAX_CHARS = 1024
REFRESH_S = 3600.0  # a folder seen within this time is not rewritten


def registry_path(env: Mapping[str, str]) -> Path:
    configured = env.get("PEERHUB_CONFIG_HOME")
    root = Path(configured).expanduser() if configured else Path.home() / ".peerhub" / "config"
    return root / REGISTRY_NAME


def current_dir(env: Mapping[str, str]) -> str:
    return os.path.abspath(os.path.expanduser(env.get("CLAUDE_CONFIG_DIR") or "~/.claude"))


def _admissible(path: str) -> bool:
    """A plain local absolute path: no UNC, device or `//?/` namespace (never a network probe), no `.` or `..` parts."""
    return (bool(path) and len(path) <= PATH_MAX_CHARS and os.path.isabs(path) and "\0" not in path
            and not path.replace("\\", "/").startswith("//") and os.path.normpath(path) == path)


def _remote_drive(path: str) -> bool:
    """Windows: the path's drive is a network (mapped) drive, asked without touching the path itself."""
    if sys.platform != "win32":
        return False
    drive = os.path.splitdrive(path)[0]
    if not drive:
        return False
    import ctypes
    return int(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")) == 4  # DRIVE_REMOTE


Identity = tuple[int, int]  # (st_dev, st_ino) of the Claude folder


def identity(folder: str) -> Identity | None:
    """(device, file id) of a real folder with a real `sessions` folder, named by its own real path, else None.

    Each component from the root down is checked with lstat before the next is looked at, so no link, junction or
    reparse point anywhere in the path is ever followed (nor a remote share behind one), and no network drive is
    touched."""
    if not _admissible(folder) or _remote_drive(folder):
        return None
    try:
        parts = Path(folder).parts
        info: os.stat_result | None = None
        for depth in range(1, len(parts) + 2):
            path = os.path.join(*parts[:depth]) if depth <= len(parts) else os.path.join(folder, "sessions")
            here = os.lstat(path)
            if not stat.S_ISDIR(here.st_mode) or _is_link(path, here):
                return None
            info = here if depth == len(parts) else info
        if info is None or info.st_ino == 0 or os.path.normcase(os.path.realpath(folder)) != os.path.normcase(folder):
            return None
        return info.st_dev, info.st_ino
    except (OSError, ValueError):
        return None


def has_sessions(folder: str) -> bool:
    return identity(folder) is not None


def _is_link(path: str, info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0)) or os.path.isjunction(path)


Entry = tuple[str, float, Identity]


def _valid(item: object) -> Entry | None:
    """A well-formed entry; one without the folder identity (an older registry) must be registered again."""
    if not isinstance(item, dict):
        return None
    entry = cast(dict[str, object], item)
    path, seen, dev, ino = entry.get("path"), entry.get("seen"), entry.get("dev"), entry.get("ino")
    if not isinstance(path, str) or not _admissible(path) or isinstance(seen, bool) or not isinstance(seen, (int, float)):
        return None
    if type(dev) is not int or type(ino) is not int or ino <= 0:
        return None
    try:
        when = float(seen)
    except OverflowError:
        return None
    return (path, when, (dev, ino)) if math.isfinite(when) else None


def _load(path: Path) -> list[Entry]:
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or _is_link(str(path), info) or not _private(info):
            return []
        with open(path, "rb") as handle:
            raw = handle.read(REGISTRY_MAX_BYTES + 1)
        data: Any = json.loads(raw) if len(raw) <= REGISTRY_MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        return []
    items: object = cast(dict[str, object], data).get("folders") if isinstance(data, dict) else None
    listed = cast(list[object], items) if isinstance(items, list) else []
    return [entry for entry in map(_valid, listed) if entry is not None]


def _private(info: os.stat_result) -> bool:
    """POSIX: owned by this user and not writable by group or others. Windows relies on the profile folder's ACL."""
    getuid = getattr(os, "getuid", None)
    return getuid is None or (info.st_uid == getuid() and not info.st_mode & 0o022)


def _prune(entries: list[Entry]) -> list[Entry]:
    """Newest first, one entry per normcase path, only folders that are still the same folder (device and file id, so
    a replacement at the same path is dropped) with `sessions`, at most REGISTRY_CAP."""
    kept: dict[str, Entry] = {}
    for path, seen, ident in sorted(entries, key=lambda entry: -entry[1]):
        if len(kept) >= REGISTRY_CAP:
            break
        key = os.path.normcase(os.path.normpath(path))
        if key not in kept and identity(path) == ident:
            kept[key] = (path, seen, ident)
    return list(kept.values())


def read(env: Mapping[str, str]) -> list[str]:
    """The registered folders, newest first, that are still the registered folder with a `sessions` folder."""
    return [path for path, _, _ in _prune(_load(registry_path(env)))]


def _target_stamp(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def record(env: Mapping[str, str], *, now: float | None = None) -> bool:
    """Remember the current Claude folder; True when the file was written. Never raises."""
    try:
        folder = current_dir(env)
        if not _admissible(folder) or _remote_drive(folder):
            return False
        folder = os.path.realpath(folder)  # stored by its real path: a later retargeted link in the spelling is moot
        ident = identity(folder)
        if ident is None:
            return False
        at = time.time() if now is None else now
        target = registry_path(env)
        key = os.path.normcase(os.path.normpath(folder))
        with _RECORD_LOCK:
            for _ in range(_WRITE_RETRIES):
                before = _target_stamp(target)
                entries = _load(target)
                if any(os.path.normcase(os.path.normpath(path)) == key and known == ident and 0 <= at - seen < REFRESH_S
                       for path, seen, known in entries):
                    return False
                pruned = _prune([(folder, at, ident), *entries])
                target.parent.mkdir(parents=True, exist_ok=True)
                payload = {"version": 1, "folders": [{"path": path, "seen": seen, "dev": dev, "ino": ino}
                                                     for path, seen, (dev, ino) in pruned]}
                # A new, randomly named file created exclusively (O_EXCL, mode 0600): a planted link or name is never opened.
                fd, staged = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".tmp", dir=target.parent)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                        json.dump(payload, handle, ensure_ascii=False, indent=1)
                    if _target_stamp(target) != before:
                        continue
                    os.replace(staged, target)  # atomic: readers see the old or the new registry
                finally:
                    if os.path.lexists(staged):
                        os.unlink(staged)
                return True
        return False
    except Exception:  # noqa: BLE001 - the registry is a convenience; it must never fail a command
        return False
