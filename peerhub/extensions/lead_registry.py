"""Claude config folders seen by PeerHub processes, so a monitor finds leads of other workspaces (#1056).

Each workspace may set its own CLAUDE_CONFIG_DIR. Every CLI run remembers its folder (else ~/.claude) in one small
user-level file, `<PEERHUB_CONFIG_HOME or ~/.peerhub/config>/lead-dirs.json`: an absolute path and a last-seen time,
nothing else. Only a folder with a real `sessions` folder is kept; at most REGISTRY_CAP, newest first. Reading and
writing are best effort: a damaged or missing file is an empty registry and never fails a command."""
from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

REGISTRY_CAP = 32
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


def has_sessions(folder: str) -> bool:
    """A real folder with a real `sessions` folder below it (no link or junction at either level)."""
    try:
        for path in (folder, os.path.join(folder, "sessions")):
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode) or _is_link(path, info):
                return False
    except (OSError, ValueError):
        return False
    return True


def _is_link(path: str, info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0)) or os.path.isjunction(path)


def _valid(item: object) -> tuple[str, float] | None:
    if not isinstance(item, dict):
        return None
    entry = cast(dict[str, object], item)
    path, seen = entry.get("path"), entry.get("seen")
    if (not isinstance(path, str) or not path or len(path) > PATH_MAX_CHARS or not os.path.isabs(path)
            or isinstance(seen, bool) or not isinstance(seen, (int, float)) or not seen == seen):
        return None
    return path, float(seen)


def _load(path: Path) -> list[tuple[str, float]]:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(REGISTRY_MAX_BYTES + 1)
        data: Any = json.loads(raw) if len(raw) <= REGISTRY_MAX_BYTES else None
    except (OSError, ValueError):
        return []
    items: object = cast(dict[str, object], data).get("folders") if isinstance(data, dict) else None
    listed = cast(list[object], items) if isinstance(items, list) else []
    return [entry for entry in map(_valid, listed) if entry is not None]


def _prune(entries: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Newest first, one entry per normcase path, only folders that still have `sessions`, at most REGISTRY_CAP."""
    kept: dict[str, tuple[str, float]] = {}
    for path, seen in sorted(entries, key=lambda entry: -entry[1]):
        key = os.path.normcase(os.path.normpath(path))
        if key not in kept and has_sessions(path):
            kept[key] = (path, seen)
    return list(kept.values())[:REGISTRY_CAP]


def read(env: Mapping[str, str]) -> list[str]:
    """The registered folders, newest first, that still have a `sessions` folder."""
    return [path for path, _ in _prune(_load(registry_path(env)))]


def record(env: Mapping[str, str], *, now: float | None = None) -> bool:
    """Remember the current Claude folder; True when the file was written. Never raises."""
    try:
        folder = current_dir(env)
        if len(folder) > PATH_MAX_CHARS or not has_sessions(folder):
            return False
        at = time.time() if now is None else now
        target = registry_path(env)
        entries = _load(target)
        key = os.path.normcase(os.path.normpath(folder))
        if any(os.path.normcase(os.path.normpath(path)) == key and 0 <= at - seen < REFRESH_S for path, seen in entries):
            return False
        pruned = _prune([(folder, at), *entries])
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        payload = {"version": 1, "folders": [{"path": path, "seen": seen} for path, seen in pruned]}
        try:
            with open(staged, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
            os.replace(staged, target)  # atomic: readers see the old or the new registry
        finally:
            if staged.exists():
                staged.unlink()
        return True
    except Exception:  # noqa: BLE001 - the registry is a convenience; it must never fail a command
        return False
