"""Local, expiring path metadata shared by the diagnostic and ask instrumentation."""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import cast

TTL_SECONDS = 300
MAX_EVIDENCE_BYTES = 1024 * 1024


def normalized(path: Path) -> Path:
    return Path(os.path.abspath(path))


def absolute_path(value: object) -> Path | None:
    if isinstance(value, str) and "\0" not in value and Path(value).is_absolute():
        return normalized(Path(value))
    return None


def worktree_root(cwd: Path) -> Path:
    return next((folder for folder in (cwd, *cwd.parents) if (folder / ".git").exists()), cwd)


def user_home(env: Mapping[str, str]) -> Path:
    override = env.get("USERPROFILE" if os.name == "nt" else "HOME")
    return normalized(Path(override)) if override else Path.home()


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def cache_path(peer: str, version_identity: str, cwd: Path, root: Path, home: Path, config: Path,
               env: Mapping[str, str], settings: object) -> Path:
    base = Path(env["PEERHUB_CONFIG_HOME"]).expanduser() if env.get("PEERHUB_CONFIG_HOME") else home / ".peerhub" / "cache"
    # Environment values can affect discovery or account selection. Key by digest only.
    prefixes = ("CODEX_",) if peer == "cx" else ("CLAUDE_", "CLAUDE_CODE_")
    discovery = {key.upper(): value for key, value in env.items() if key.upper().startswith(prefixes)}
    scope = [peer, version_identity, *(os.path.normcase(path) for path in (cwd, root, home, config)), discovery, settings]
    return base / "instruction-files-v1" / peer / f"{_digest(scope)}.json"


def _stamp(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino
    except (FileNotFoundError, NotADirectoryError):
        return None


def signature(paths: Iterable[Path]) -> str | None:
    unique = {os.path.normcase(normalized(path)): path for path in paths}
    try:
        return _digest([(key, _stamp(unique[key])) for key in sorted(unique)])
    except (OSError, ValueError):
        return None


def _read(path: Path) -> dict[str, object] | None:
    try:
        with path.open(encoding="utf-8") as handle:
            payload = handle.read(MAX_EVIDENCE_BYTES + 1)
        if len(payload) > MAX_EVIDENCE_BYTES:
            return None
        raw: object = json.loads(payload)
        return cast(dict[str, object], raw) if isinstance(raw, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def _write(path: Path, data: dict[str, object]) -> None:
    temporary: Path | None = None
    try:
        payload = json.dumps(data, ensure_ascii=True)
        if len(payload) > MAX_EVIDENCE_BYTES:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        temporary.replace(path)
    except OSError:
        pass
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def load(path: Path, watched: Iterable[Path], now: float) -> tuple[float | None, object, str | None]:
    entry = _read(path)
    if entry is None:
        return None, None, "no matching capture"
    stamp = entry.get("collected_at")
    tracked = entry.get("paths")
    if (type(stamp) not in (int, float) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp)
            or not isinstance(tracked, list)):
        return None, None, "invalid capture"
    if not 0 <= now - stamp < TTL_SECONDS:
        return (stamp if 0 <= stamp <= now else None), None, "stale capture"
    extra = tuple(absolute_path(value) for value in cast(list[object], tracked))
    if any(value is None for value in extra):
        return None, None, "invalid capture"
    current = signature((*watched, *(value for value in extra if value is not None)))
    if current is None or current != entry.get("signature"):
        return stamp, None, "rule or discovery settings changed"
    return stamp, entry.get("data"), None


def save(path: Path, watched: Iterable[Path], extra: Iterable[Path], stamp: float, data: object) -> None:
    observed = tuple(dict.fromkeys(extra))
    current = signature((*watched, *observed))
    if current is not None:
        _write(path, {"collected_at": stamp, "paths": list(map(str, observed)), "signature": current, "data": data})
