"""Detect agy's `BypassSandbox` runs after an ag ask (#1147, docs/permissions.md#ag-sandbox-bypass-gap).

Under `--sandbox` an agy model can set the `run_command` argument `BypassSandbox: true`, and agy runs that granted
command outside the sandbox without approval. The stream-json output never shows it; agy records the tool call
arguments only in its private per-conversation SQLite database. This module reads that database once, read-only,
after the ask and reports what it found. It detects after the fact and never blocks a command.

The database schema is agy's private format. Every result that is not a proven read of the measured schema is
`unverified` with a short fixed reason, never `verified` without findings. Stdlib only.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, cast

# The agy versions whose conversation database layout was measured (steps.metadata protobuf with run_command calls,
# 2026-12-16). Any other version reports `unverified`: an agy update must be measured before detection is trusted.
MEASURED_AGY_VERSIONS = frozenset({"1.5.32"})
SANDBOX_OPTIONS = frozenset({"sandbox_read_only", "sandbox_writable"})
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_RUN_COMMAND = b"run_command"
_REQUIRED_COLUMNS = frozenset({"idx", "status", "metadata"})
_MAX_ROWS = 4096
_MAX_BLOB_BYTES = 1 << 20  # one step's metadata
_MAX_WALK_BYTES = 8 << 20  # bytes parsed per blob across all nesting levels
_MAX_DEPTH = 12
_MAX_ARGS_BYTES = 64 << 10
_TIMEOUT_S = 1.0


def conversations_dir(home: Path | None = None) -> Path:
    # Same home rule as ag._user_settings_path: agy ignores GEMINI_DIR.
    return (Path.home() if home is None else home) / ".gemini" / "antigravity-cli" / "conversations"


def _unverified(reason: str, version: str | None) -> dict[str, Any]:
    return {"status": "unverified", "reason": f"{reason} (agy {version or 'unknown'})", "agy_version": version}


def _varint(buf: bytes, pos: int, end: int) -> tuple[int, int] | None:
    value = shift = 0
    while pos < end and shift < 70:
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
    return None


def _fields(buf: bytes, start: int, end: int) -> list[tuple[int, int, int, int]] | None:
    """The (field, wire type, value start, value end) of one message, or None when it is not a whole message.

    Length-delimited values carry their payload span; other wire types carry an empty span."""
    out: list[tuple[int, int, int, int]] = []
    pos = start
    while pos < end:
        key = _varint(buf, pos, end)
        if key is None:
            return None
        tag, pos = key
        field, wire = tag >> 3, tag & 7
        if field == 0:
            return None
        if wire == 0:
            value = _varint(buf, pos, end)
            if value is None:
                return None
            pos = value[1]
            out.append((field, wire, pos, pos))
        elif wire == 1 or wire == 5:
            pos += 8 if wire == 1 else 4
            if pos > end:
                return None
            out.append((field, wire, pos, pos))
        elif wire == 2:
            size = _varint(buf, pos, end)
            if size is None or size[1] + size[0] > end:
                return None
            out.append((field, wire, size[1], size[1] + size[0]))
            pos = size[1] + size[0]
        else:  # groups (3, 4) and reserved types are not used by agy's records
            return None
    return out


def _calls(blob: bytes) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each (call id, arguments) of a sub-message whose field 2 is `run_command` and field 3 a JSON object."""
    budget = [_MAX_WALK_BYTES]

    def walk(start: int, end: int, depth: int) -> Iterator[tuple[str, dict[str, Any]]]:
        budget[0] -= end - start
        if depth > _MAX_DEPTH or budget[0] < 0:
            return
        fields = _fields(blob, start, end)
        if not fields:
            return
        spans: dict[int, tuple[int, int]] = {}
        for field, wire, s, e in fields:
            if wire == 2 and field in (1, 2, 3) and field not in spans:
                spans[field] = (s, e)
        call = _call(spans)
        if call is not None:
            yield call
        for _field, wire, s, e in fields:
            if wire == 2 and e > s:
                yield from walk(s, e, depth + 1)

    def _call(spans: dict[int, tuple[int, int]]) -> tuple[str, dict[str, Any]] | None:
        if 2 not in spans or 1 not in spans or 3 not in spans or blob[slice(*spans[2])] != _RUN_COMMAND:
            return None
        if spans[3][1] - spans[3][0] > _MAX_ARGS_BYTES:
            return None
        try:
            call_id = blob[slice(*spans[1])].decode("utf-8")
            args: object = json.loads(blob[slice(*spans[3])].decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None
        if not call_id or not isinstance(args, dict):
            return None
        return call_id, cast(dict[str, Any], args)  # JSON object keys are always strings

    yield from walk(0, len(blob), 0)


def _read(path: Path) -> tuple[list[tuple[int, int, bytes]], str | None]:
    """(idx, status, metadata) rows, or a fixed failure phrase. One short read on a read-only connection."""
    uri = path.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=_TIMEOUT_S, isolation_level=None)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'").fetchone() is None:
            return [], "steps table missing"
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(steps)")}
        if not _REQUIRED_COLUMNS <= columns:
            return [], "steps columns missing"
        rows = conn.execute(
            "SELECT idx, status, CASE WHEN length(metadata) <= ? THEN metadata END, length(metadata) "
            "FROM steps ORDER BY idx LIMIT ?", (_MAX_BLOB_BYTES, _MAX_ROWS + 1)).fetchall()
    if len(rows) > _MAX_ROWS:
        return [], "conversation database exceeds the read bounds"
    out: list[tuple[int, int, bytes]] = []
    for idx, status, metadata, size in rows:
        if isinstance(size, int) and size > _MAX_BLOB_BYTES:
            return [], "conversation database exceeds the read bounds"
        if isinstance(metadata, bytes) and type(idx) is int:
            out.append((idx, status if type(status) is int else -1, metadata))
    return out, None


def _scan(conversation_id: str, version: str | None, home: Path | None
          ) -> tuple[dict[str, tuple[str, int, bool]], dict[str, Any] | None]:
    """Call id -> (CommandLine, step status, BypassSandbox is True), or the unverified result."""
    if version not in MEASURED_AGY_VERSIONS:
        return {}, _unverified("agy version not measured", version)
    if _UUID.fullmatch(conversation_id) is None:
        return {}, _unverified("conversation id is not a UUID", version)
    path = conversations_dir(home) / f"{conversation_id}.db"
    try:
        if not path.is_file():
            return {}, _unverified("conversation database missing", version)
        rows, failure = _read(path)
    except sqlite3.Error:
        return {}, _unverified("conversation database unreadable", version)
    except OSError:
        return {}, _unverified("conversation database unreadable", version)
    if failure is not None:
        return {}, _unverified(failure, version)
    calls: dict[str, tuple[str, int, bool]] = {}
    for _idx, status, metadata in rows:
        for call_id, args in _calls(metadata):
            if call_id in calls:
                continue
            command = args.get("CommandLine")
            calls[call_id] = (command if isinstance(command, str) else "", status, args.get("BypassSandbox") is True)
    return calls, None


def call_ids(conversation_id: str, agy_version: str | None, *, home: Path | None = None) -> frozenset[str] | None:
    """The run_command call ids already recorded for a conversation before a resumed turn: empty when the
    conversation has no database yet, None when it cannot be read (the turn's check is then unverified)."""
    try:
        calls, failure = _scan(conversation_id, agy_version, home)
    except Exception:  # detection must never fail the ask
        return None
    if failure is not None:
        return frozenset() if failure["reason"].startswith("conversation database missing") else None
    return frozenset(calls)


def check(conversation_id: str, agy_version: str | None, *, stream_run_commands: int, home: Path | None = None,
          baseline: frozenset[str] | None = frozenset()) -> dict[str, Any]:
    """Report the run_command calls agy ran with `BypassSandbox: true` in this conversation.

    `baseline` holds the call ids recorded before this turn (a resumed conversation); those calls are not this
    turn's. None means the baseline could not be read. Never raises."""
    try:
        if baseline is None:
            return _unverified("conversation baseline unreadable", agy_version)
        calls, failure = _scan(conversation_id, agy_version, home)
        if failure is not None:
            return failure
        turn = {call_id: call for call_id, call in calls.items() if call_id not in baseline}
        if len(turn) < stream_run_commands:
            return _unverified("run_command count drift", agy_version)
        result: dict[str, Any] = {"status": "verified", "agy_version": agy_version, "run_commands": len(turn)}
        bypassed = [{"command": command, "step_status": status} for command, status, bypass in turn.values() if bypass]
        if bypassed:
            result["bypassed"] = bypassed
        return result
    except Exception:  # detection must never fail the ask
        return _unverified("check failed", agy_version)


def merge(first: dict[str, Any] | None, second: dict[str, Any] | None) -> dict[str, Any] | None:
    """Combine the checks of an ask's two turns: unverified in either wins, and a bypass in either counts."""
    if first is None or second is None:
        return second if first is None else first
    if first.get("status") != "verified":
        return first
    if second.get("status") != "verified":
        return second
    bypassed = [*first.get("bypassed", []), *second.get("bypassed", [])]
    merged = {**second, "run_commands": int(first.get("run_commands", 0)) + int(second.get("run_commands", 0))}
    if bypassed:
        merged["bypassed"] = bypassed
    return merged


def detection_state(version: str | None, *, home: Path | None = None) -> dict[str, Any]:
    """Whether a check could read the measured schema on this host (diag and profile check). Facts only."""
    measured = ", ".join(sorted(MEASURED_AGY_VERSIONS))
    if version is None:
        text = f"unverified (agy version unknown; measured {measured})"
    elif version not in MEASURED_AGY_VERSIONS:
        text = f"unverified (agy {version} not measured; measured {measured})"
    elif not conversations_dir(home).is_dir():
        text = f"unverified (agy conversations directory missing; agy {version})"
    else:
        text = f"verified schema (agy {version})"
    return {"status": text.split(" ", 1)[0], "agy_version": version, "measured_versions": sorted(MEASURED_AGY_VERSIONS),
            "text": f"ag bypass check: {text}"}
