"""Shared on-disk evidence for profile probes and documentation."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Callable, cast

from peerhub.extensions.adapters.common import probe_cache_lock

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/model-profiles/probe-evidence.json"
PROBE_VERSION = 1


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def digest(value: object) -> str:
    return hashlib.sha256(json_bytes(value)).hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    data: object = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return cast(dict[str, Any], data)


def atomic_write(path: Path, data: bytes, *, before_replace: Callable[[], None] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        if before_replace is not None:
            before_replace()
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_evidence(path: Path) -> dict[str, Any]:
    result = read_json(path)
    if (type(result.get("schema_version")) is not int or result["schema_version"] != 1
            or not isinstance(result.get("attempts"), list)
            or not isinstance(result.get("archive"), list)):
        raise ValueError("unsupported profile probe evidence")
    return result


def record_attempt(path: Path, attempt: dict[str, Any]) -> str:
    identifier = digest(attempt)
    with probe_cache_lock(path.with_name(path.name + ".guard"), 5) as state:
        if state != "acquired":
            raise ValueError("cannot lock profile probe evidence")
        evidence: dict[str, Any] = (read_evidence(path) if path.exists()
                                    else {"schema_version": 1, "attempts": [], "archive": []})
        evidence["attempts"].append({**attempt, "digest": identifier})
        atomic_write(path, json_bytes(evidence))
    return identifier
