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
import time
from contextlib import closing
from pathlib import Path
from typing import Any, cast

# The agy versions whose conversation database layout was measured (steps.metadata protobuf with run_command calls:
# 1.5.32 on 2026-12-16; 1.6.0 on 2026-12-18, which adds the step_payload and step_format columns, #1199). Any other
# version reports `unverified`: an agy update must be measured before detection is trusted.
MEASURED_AGY_VERSIONS = frozenset({"1.5.32", "1.6.0"})
SANDBOX_OPTIONS = frozenset({"sandbox_read_only", "sandbox_writable"})
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_RUN_COMMAND = b"run_command"
_TOOL_NAME = re.compile(rb"[a-z][a-z0-9_]{0,63}")
_REQUIRED_COLUMNS = frozenset({"idx", "status", "metadata"})
_MAX_ROWS = 4096
_MAX_BLOB_BYTES = 1 << 20  # one step's metadata
_MAX_WALK_BYTES = 32 << 20  # bytes parsed across all rows and nesting levels
_MAX_DEPTH = 12
_MAX_ARGS_BYTES = 64 << 10
_TIMEOUT_S = 1.0  # sqlite busy timeout
_DEADLINE_S = 2.0  # the whole read
_PARTLY = "conversation database partly unreadable"
_DELEGATED = "subagent conversation not read"
# Tools that run another agent in its own conversation (agy 1.6.0 tool list). A subagent's run_command calls go to the
# subagent's database, not this one, and not to this ask's stream (live 2026-12-18, #1199), so they cannot be counted.
# A turn with such a call is `unverified`, but a bypass the parent itself recorded is still reported.
DELEGATING_TOOLS = frozenset({"invoke_subagent", "browser_subagent", "manage_subagents", "run_workflow", "send_message"})
_DELEGATING_TOOLS = frozenset(name.encode() for name in DELEGATING_TOOLS)
_BOUNDS = "conversation database exceeds the read bounds"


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


def _calls(blob: bytes, budget: list[int]
           ) -> tuple[list[tuple[str, dict[str, Any]]], list[str | None], str | None]:
    """Each (call id, arguments) of a sub-message whose field 2 is `run_command` and field 3 a JSON object, the call
    id of each delegating call (None when it does not decode), and a failure phrase when the blob was not read in
    full: it is not one whole message, a call-shaped message does not decode, a bound is hit, or the bytes
    `run_command` appear outside a parsed call record. `budget` is shared by all rows. A mention counts as read
    inside the name of a parsed run_command call or inside any parsed call's JSON arguments, including a run_command
    call's own CommandLine. A delegating tool name counts whether or not its call decodes."""
    calls: list[tuple[str, dict[str, Any]]] = []
    delegations: list[str | None] = []
    covered: list[tuple[int, int]] = []  # spans proven to hold the bytes run_command as data

    def walk(start: int, end: int, depth: int) -> str | None:
        budget[0] -= end - start
        if budget[0] < 0:
            return _BOUNDS
        fields = _fields(blob, start, end)
        if fields is None:
            return _PARTLY if depth == 0 else None  # a nested string that is not a message
        if depth > _MAX_DEPTH:
            return _PARTLY if fields else None  # a message too deep to read
        spans: dict[int, tuple[int, int]] = {}
        for field, wire, s, e in fields:
            if wire == 2 and field in (1, 2, 3) and field not in spans:
                spans[field] = (s, e)
        if 2 in spans and blob[slice(*spans[2])] == _RUN_COMMAND:
            call = _call(spans, _MAX_ARGS_BYTES)
            if call is None:
                return _PARTLY
            calls.append(call)
            covered.append(spans[2])
            covered.append(spans[3])
        elif 2 in spans and blob[slice(*spans[2])] in _DELEGATING_TOOLS:
            call = _call(spans, _MAX_BLOB_BYTES)
            delegations.append(None if call is None else call[0])
            if call is not None:
                covered.append(spans[3])  # its JSON arguments (the subagent's prompt) are data
        elif 2 in spans and _TOOL_NAME.fullmatch(blob[slice(*spans[2])]) and _call(spans, _MAX_BLOB_BYTES) is not None:
            covered.append(spans[3])  # another tool's call: its JSON arguments are data
        for _field, wire, s, e in fields:
            if wire == 2 and e > s and (failure := walk(s, e, depth + 1)) is not None:
                return failure
        return None

    def _call(spans: dict[int, tuple[int, int]], limit: int) -> tuple[str, dict[str, Any]] | None:
        if 1 not in spans or 3 not in spans or spans[3][1] - spans[3][0] > limit:
            return None
        try:
            call_id = blob[slice(*spans[1])].decode("utf-8")
            args: object = json.loads(blob[slice(*spans[3])].decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None
        if not call_id or not isinstance(args, dict):
            return None
        return call_id, cast(dict[str, Any], args)  # JSON object keys are always strings

    failure = walk(0, len(blob), 0)
    at = blob.find(_RUN_COMMAND)
    while failure is None and at >= 0:
        if not any(start <= at and at + len(_RUN_COMMAND) <= end for start, end in covered):
            failure = _PARTLY  # a run_command record PeerHub did not parse
        at = blob.find(_RUN_COMMAND, at + 1)
    return calls, delegations, failure


_Calls = dict[str, tuple[str, int, bool]]


def _read(path: Path) -> tuple[_Calls, frozenset[str], str | None]:
    """Call id -> (CommandLine, step status, BypassSandbox), the ids of delegating calls (a step key such as
    `step 4` when the id does not decode), or a fixed failure phrase. One short read on a read-only connection; rows
    stream from the cursor under a row limit, a shared walk budget and a deadline."""
    uri = path.absolute().as_uri() + "?mode=ro"
    deadline = time.monotonic() + _DEADLINE_S
    budget = [_MAX_WALK_BYTES]
    calls: _Calls = {}
    delegations: set[str] = set()
    with closing(sqlite3.connect(uri, uri=True, timeout=_TIMEOUT_S, isolation_level=None)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'").fetchone() is None:
            return {}, frozenset(), "steps table missing"
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(steps)")}
        if not _REQUIRED_COLUMNS <= columns:
            return {}, frozenset(), "steps columns missing"
        cursor = conn.execute("SELECT idx, status, CASE WHEN length(metadata) <= ? THEN metadata END, length(metadata) "
                              "FROM steps ORDER BY idx", (_MAX_BLOB_BYTES,))
        for count, (idx, status, metadata, size) in enumerate(cursor):
            if count >= _MAX_ROWS or time.monotonic() > deadline:
                return {}, frozenset(), _BOUNDS
            if isinstance(size, int) and size > _MAX_BLOB_BYTES:
                return {}, frozenset(), _BOUNDS
            if type(idx) is not int or not isinstance(metadata, bytes):
                return {}, frozenset(), _PARTLY  # a NULL or TEXT record, or a non-integer index
            found, delegated, failure = _calls(metadata, budget)
            if failure is not None:
                return {}, frozenset(), failure
            # A step key never collides with a call id (agy's are `call_<digits>` or `toolu_...`).
            delegations.update(f"step {idx}" if call_id is None else call_id for call_id in delegated)
            for call_id, args in found:
                bypass = args.get("BypassSandbox", False)
                if type(bypass) is not bool:
                    return {}, frozenset(), "BypassSandbox value not boolean"
                command = args.get("CommandLine")
                prior = calls.get(call_id)
                if prior is None:
                    calls[call_id] = (command if isinstance(command, str) else "", status if type(status) is int else -1,
                                      bypass)
                elif bypass and not prior[2]:  # a later record of the same call with the bypass wins
                    calls[call_id] = (prior[0] or (command if isinstance(command, str) else ""),
                                      status if type(status) is int else prior[1], True)
        if time.monotonic() > deadline:
            return {}, frozenset(), _BOUNDS
    return calls, frozenset(delegations), None


def _scan(conversation_id: str, version: str | None, home: Path | None
          ) -> tuple[_Calls, frozenset[str], dict[str, Any] | None]:
    """Call id -> (CommandLine, step status, BypassSandbox) and the delegating call ids, or the unverified result."""
    if version not in MEASURED_AGY_VERSIONS:
        return {}, frozenset(), _unverified("agy version not measured", version)
    if _UUID.fullmatch(conversation_id) is None:
        return {}, frozenset(), _unverified("conversation id is not a UUID", version)
    path = conversations_dir(home) / f"{conversation_id}.db"
    try:
        if not path.is_file():
            return {}, frozenset(), _unverified("conversation database missing", version)
        calls, delegations, failure = _read(path)
    except sqlite3.Error:
        return {}, frozenset(), _unverified("conversation database unreadable", version)
    except OSError:
        return {}, frozenset(), _unverified("conversation database unreadable", version)
    if failure is not None:
        return {}, frozenset(), _unverified(failure, version)
    return calls, delegations, None


def call_ids(conversation_id: str, agy_version: str | None, *, home: Path | None = None) -> frozenset[str] | None:
    """The run_command and delegating call ids already recorded for a conversation before a resumed turn: empty
    when the conversation has no database yet, None when it cannot be read (the turn's check is then unverified)."""
    try:
        calls, delegations, failure = _scan(conversation_id, agy_version, home)
    except Exception:  # detection must never fail the ask
        return None
    if failure is not None:
        return frozenset() if failure["reason"].startswith("conversation database missing") else None
    return frozenset(calls) | delegations


def check(conversation_id: str, agy_version: str | None, *, stream_run_commands: int | None, home: Path | None = None,
          baseline: frozenset[str] | None = frozenset(), stream_delegated: bool = False) -> dict[str, Any]:
    """Report the run_command calls agy ran with `BypassSandbox: true` in this conversation.

    `stream_run_commands` is the stream's distinct run_command step count (None: the stream could not be read).
    `stream_delegated` says the stream showed a subagent or delegating tool step. `baseline` holds the call ids
    recorded before this turn (a resumed conversation); those calls are not this turn's. None means the baseline
    could not be read. A turn that delegated, or whose count drifted, is `unverified`, but a bypass the database
    recorded for this turn is still reported under `bypassed`. Never raises."""
    try:
        if stream_run_commands is None:
            return _unverified("stream unreadable", agy_version)
        if baseline is None:
            return _unverified("conversation baseline unreadable", agy_version)
        calls, delegations, failure = _scan(conversation_id, agy_version, home)
        if failure is not None:
            return failure
        turn = {call_id: call for call_id, call in calls.items() if call_id not in baseline}
        result: dict[str, Any]
        if len(turn) != stream_run_commands:  # measured equal on 6 real conversations, a denied command included
            result = _unverified("run_command count drift", agy_version)
        elif stream_delegated or not delegations <= baseline:
            result = _unverified(_DELEGATED, agy_version)
        else:
            result = {"status": "verified", "agy_version": agy_version, "run_commands": len(turn)}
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
    bypassed = [*first.get("bypassed", []), *second.get("bypassed", [])]
    if first.get("status") != "verified":
        merged = dict(first)
    elif second.get("status") != "verified":
        merged = dict(second)
    else:
        merged = {**second, "run_commands": int(first.get("run_commands", 0)) + int(second.get("run_commands", 0))}
    if bypassed:
        merged["bypassed"] = bypassed
    return merged


def detection_state(version: str | None, *, home: Path | None = None) -> dict[str, Any]:
    """Whether the installed version is measured and the conversations directory exists (diag and profile check).

    Facts only: it reads no conversation, so it never says the schema is verified; each ask's check does that."""
    measured = ", ".join(sorted(MEASURED_AGY_VERSIONS))
    if version is None:
        text = f"unverified (agy version unknown; measured {measured})"
    elif version not in MEASURED_AGY_VERSIONS:
        text = f"unverified (agy {version} not measured; measured {measured})"
    elif not conversations_dir(home).is_dir():
        text = f"unverified (agy {version}; conversations directory missing)"
    else:
        text = f"measured version (agy {version}), conversations directory present"
    return {"status": text.split(" ", 1)[0], "agy_version": version, "measured_versions": sorted(MEASURED_AGY_VERSIONS),
            "text": f"ag bypass check: {text}"}
