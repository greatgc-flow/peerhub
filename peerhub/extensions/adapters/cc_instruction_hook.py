"""Standalone InstructionsLoaded hook. Save only the event fields used by PeerHub."""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path
from typing import cast

MAX_EVENT_BYTES = 64 * 1024
_FIELDS = ("session_id", "file_path", "memory_type", "load_reason", "parent_file_path", "trigger_file_path")


def hook_payload(raw: object) -> dict[str, object] | None:
    if not isinstance(raw, dict):
        return None
    record = cast(dict[str, object], raw)
    if record.get("hook_event_name") != "InstructionsLoaded":
        return None
    event = {field: value for field in _FIELDS if isinstance(value := record.get(field), str)}
    if not all(field in event for field in _FIELDS[:4]):
        return None
    result: dict[str, object] = dict(event)
    globs = record.get("globs")
    if isinstance(globs, list):
        result["globs"] = [value for value in cast(list[object], globs) if isinstance(value, str)]
    return result


def _main(folder: Path) -> None:
    try:
        tick = time.time_ns()
        raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
        if len(raw) > MAX_EVENT_BYTES:
            return
        event = hook_payload(json.loads(raw))
        if event is not None:
            path = folder / f"{tick:020d}-{uuid.uuid4().hex}.event"
            path.write_text(json.dumps(event, ensure_ascii=True), encoding="ascii")
    except (OSError, ValueError, RecursionError):
        pass  # A diagnostic hook must never change the result of the ask.


if __name__ == "__main__":
    _main(Path(sys.argv[1]))
