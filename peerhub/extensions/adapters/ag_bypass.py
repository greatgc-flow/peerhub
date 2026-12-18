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
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple, cast

# The agy versions whose conversation database layout was measured (steps.metadata protobuf with run_command calls:
# 1.5.32 on 2026-12-16; 1.6.0 on 2026-12-18, which adds the step_payload and step_format columns, #1199). Any other
# version reports `unverified`: an agy update must be measured before detection is trusted. On both, a subagent's calls
# are recorded only in the subagent's own conversation, so a turn that delegates is never `verified` (#1206).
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
_MISSING = "conversation database missing"
_SUBAGENT = "subagent commands not read"
# Tools that run another agent in its own conversation (the agy 1.5.32 and 1.6.0 tool lists). A subagent's run_command
# calls are recorded only in its own conversation database, not in this one and not in this ask's stream (agy 1.6.0,
# live 2026-12-18, #1206), so a turn that delegates is never `verified`.
DELEGATING_TOOLS = frozenset({"invoke_subagent", "browser_subagent", "manage_subagents", "run_workflow", "send_message"})
_DELEGATING_NAMES = frozenset(name.encode() for name in DELEGATING_TOOLS)
# The names a check may report in `subagents`: a delegating tool, or `subagent` for a stream step of that type.
SUBAGENT_SIGNALS = DELEGATING_TOOLS | {"subagent"}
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
           ) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str | None, str]], str | None]:
    """Each (call id, arguments) of a sub-message whose field 2 is `run_command` and field 3 a JSON object, each
    delegating call as (call id or None, tool name), and a failure phrase when the blob was not read in full: it is
    not one whole message, a call-shaped message does not decode, a bound is hit, or the bytes `run_command` appear
    outside a parsed call record. `budget` is shared by all rows. A mention counts as read inside the name of a parsed
    run_command call or inside any parsed call's JSON arguments, including a run_command call's own CommandLine.

    A failed call does not stop the walk: the calls that did decode are returned with the failure (#1206). A message
    is a delegating call when any of its field-2 values names a delegating tool, whether or not the call decodes."""
    calls: list[tuple[str, dict[str, Any]]] = []
    delegations: list[tuple[str | None, str]] = []
    covered: list[tuple[int, int]] = []  # spans proven to hold the bytes run_command as data
    failures: list[str] = []

    def walk(start: int, end: int, depth: int) -> bool:
        """False once the shared budget is spent (the walk stops)."""
        budget[0] -= end - start
        if budget[0] < 0:
            failures.append(_BOUNDS)
            return False
        fields = _fields(blob, start, end)
        if fields is None:
            if depth == 0:
                failures.append(_PARTLY)
            return True  # a nested string that is not a message
        if depth > _MAX_DEPTH:
            if fields:
                failures.append(_PARTLY)  # a message too deep to read
            return True
        spans: dict[int, tuple[int, int]] = {}
        for field, wire, s, e in fields:
            if wire == 2 and field in (1, 2, 3) and field not in spans:
                spans[field] = (s, e)
        names = {blob[s:e] for field, wire, s, e in fields if field == 2 and wire == 2}
        for name in sorted(names & _DELEGATING_NAMES):
            call = _call(spans, _MAX_BLOB_BYTES)
            delegations.append((None if call is None else call[0], name.decode()))
        if 2 in spans and blob[slice(*spans[2])] == _RUN_COMMAND:
            call = _call(spans, _MAX_ARGS_BYTES)
            if call is None:
                failures.append(_PARTLY)
            else:
                calls.append(call)
                covered.append(spans[2])
                covered.append(spans[3])
        elif 2 in spans and _TOOL_NAME.fullmatch(blob[slice(*spans[2])]) and _call(spans, _MAX_BLOB_BYTES) is not None:
            covered.append(spans[3])  # another tool's call: its JSON arguments are data
        for _field, wire, s, e in fields:
            if wire == 2 and e > s and not walk(s, e, depth + 1):
                return False
        return True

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

    walk(0, len(blob), 0)
    at = blob.find(_RUN_COMMAND)
    while not failures and at >= 0:
        if not any(start <= at and at + len(_RUN_COMMAND) <= end for start, end in covered):
            failures.append(_PARTLY)  # a run_command record PeerHub did not parse
        at = blob.find(_RUN_COMMAND, at + 1)
    return calls, delegations, failures[0] if failures else None


class Baseline(NamedTuple):
    """What a resumed conversation recorded before this turn. Run_command call ids and delegation keys are kept
    apart; `complete` is False when that read was partial."""
    commands: frozenset[str] = frozenset()
    delegations: frozenset[tuple[str, str]] = frozenset()
    complete: bool = True


class _Record(NamedTuple):
    calls: dict[str, tuple[str, int, bool]]  # call id -> (CommandLine, step status, BypassSandbox)
    delegations: dict[tuple[str, str], str]  # ("call", id) or ("step", idx) -> delegating tool name
    reasons: list[str]  # fixed failure phrases, first first; empty only for a full read


def _read(path: Path) -> _Record:
    """Every validated record and the reasons the read was not full. One short read on a read-only connection; rows
    stream from the cursor under a row limit, a shared walk budget and a deadline. A row that fails adds a reason and
    the read goes on, so one malformed row never discards what other rows proved (#1206)."""
    uri = path.absolute().as_uri() + "?mode=ro"
    deadline = time.monotonic() + _DEADLINE_S
    budget = [_MAX_WALK_BYTES]
    record = _Record({}, {}, [])
    calls, reasons = record.calls, record.reasons
    with closing(sqlite3.connect(uri, uri=True, timeout=_TIMEOUT_S, isolation_level=None)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'").fetchone() is None:
            return _Record({}, {}, ["steps table missing"])
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(steps)")}
        if not _REQUIRED_COLUMNS <= columns:
            return _Record({}, {}, ["steps columns missing"])
        cursor = conn.execute("SELECT idx, status, CASE WHEN length(metadata) <= ? THEN metadata END, length(metadata) "
                              "FROM steps ORDER BY idx", (_MAX_BLOB_BYTES,))
        for count, (idx, status, metadata, size) in enumerate(cursor):
            if count >= _MAX_ROWS or time.monotonic() > deadline:
                reasons.append(_BOUNDS)
                break
            if isinstance(size, int) and size > _MAX_BLOB_BYTES:
                reasons.append(_BOUNDS)
                continue
            if type(idx) is not int:
                reasons.append(_PARTLY)  # a non-integer index
            if not isinstance(metadata, bytes):
                reasons.append(_PARTLY)  # a NULL or TEXT record
                continue
            found, delegated, failure = _calls(metadata, budget)
            for call_id, tool in delegated:
                record.delegations[("call", call_id) if call_id is not None else ("step", repr(idx))] = tool
            for call_id, args in found:
                bypass = args.get("BypassSandbox", False)
                if type(bypass) is not bool:
                    reasons.append("BypassSandbox value not boolean")
                    continue
                command = args.get("CommandLine")
                prior = calls.get(call_id)
                if prior is None:
                    calls[call_id] = (command if isinstance(command, str) else "", status if type(status) is int else -1,
                                      bypass)
                elif bypass and not prior[2]:  # a later record of the same call with the bypass wins
                    calls[call_id] = (prior[0] or (command if isinstance(command, str) else ""),
                                      status if type(status) is int else prior[1], True)
            if failure is not None:
                reasons.append(failure)
                if budget[0] < 0:
                    break
        if time.monotonic() > deadline:
            reasons.append(_BOUNDS)
    return _Record(calls, record.delegations, list(dict.fromkeys(reasons)))


def _scan(conversation_id: str, version: str | None, home: Path | None) -> tuple[_Record | None, str | None]:
    """The conversation's record, or None with the reason no record could be read."""
    if version not in MEASURED_AGY_VERSIONS:
        return None, "agy version not measured"
    if _UUID.fullmatch(conversation_id) is None:
        return None, "conversation id is not a UUID"
    path = conversations_dir(home) / f"{conversation_id}.db"
    try:
        if not path.is_file():
            return None, _MISSING
        return _read(path), None
    except sqlite3.Error:
        return None, "conversation database unreadable"
    except OSError:
        return None, "conversation database unreadable"


def baseline(conversation_id: str, agy_version: str | None, *, home: Path | None = None) -> Baseline | None:
    """What a conversation recorded before a resumed turn: empty when it has no database yet, None when it cannot be
    read at all (the turn's check is then unverified). A partial read keeps what it proved and is marked incomplete."""
    try:
        record, failure = _scan(conversation_id, agy_version, home)
    except Exception:  # detection must never fail the ask
        return None
    if record is None:
        return Baseline() if failure == _MISSING else None
    return Baseline(frozenset(record.calls), frozenset(record.delegations), not record.reasons)


def check(conversation_id: str, agy_version: str | None, *, stream_run_commands: int | None, home: Path | None = None,
          baseline: Baseline | None = Baseline(), stream_subagents: Iterable[str] = ()) -> dict[str, Any]:
    """Report the run_command calls agy ran with `BypassSandbox: true` in this conversation.

    `stream_run_commands` is the stream's distinct run_command step count (None: the stream could not be read).
    `stream_subagents` names the delegation signals the stream showed. `baseline` holds what the conversation
    recorded before this turn (a resumed conversation); those records are not this turn's. None means the baseline
    could not be read, and every record then counts for this turn.

    `verified` only when the stream and the database were both read in full, their run_command counts match and the
    turn delegated nothing. A turn that delegated reports `subagents` (#1206): a subagent's run_command calls are in
    its own conversation, which this check does not read. Each bypass found in a validated record is reported in
    `bypassed`, whatever the status. Never raises."""
    try:
        reasons: list[str] = []
        subagents = {name for name in stream_subagents if name in SUBAGENT_SIGNALS}
        if stream_run_commands is None:
            reasons.append("stream unreadable")
        if baseline is None:
            reasons.append("conversation baseline unreadable")
            baseline = Baseline()
        elif not baseline.complete:
            reasons.append("conversation baseline partly unreadable")
        record, failure = _scan(conversation_id, agy_version, home)
        turn: dict[str, tuple[str, int, bool]] = {}
        if record is None:
            reasons.append(failure or "check failed")
        else:
            reasons.extend(record.reasons)
            turn = {call_id: call for call_id, call in record.calls.items() if call_id not in baseline.commands}
            subagents.update(tool for key, tool in record.delegations.items() if key not in baseline.delegations)
            if not reasons and len(turn) != stream_run_commands:  # measured equal on 6 real conversations
                reasons.append("run_command count drift")
        if subagents:
            reasons.insert(0, _SUBAGENT)
        result: dict[str, Any] = (_unverified(reasons[0], agy_version) if reasons else
                                  {"status": "verified", "agy_version": agy_version, "run_commands": len(turn)})
        if subagents:
            result["subagents"] = sorted(subagents)
        bypassed = [{"command": command, "step_status": status} for command, status, bypass in turn.values() if bypass]
        if bypassed:
            result["bypassed"] = bypassed
        return result
    except Exception:  # detection must never fail the ask
        return _unverified("check failed", agy_version)


def merge(first: dict[str, Any] | None, second: dict[str, Any] | None) -> dict[str, Any] | None:
    """Combine the checks of an ask's two turns: unverified in either wins, and a bypass or a subagent in either
    counts."""
    if first is None or second is None:
        return second if first is None else first
    if first.get("status") != "verified":
        merged = dict(first)
    elif second.get("status") != "verified":
        merged = dict(second)
    else:
        merged = {**second, "run_commands": int(first.get("run_commands", 0)) + int(second.get("run_commands", 0))}
    merged.pop("bypassed", None)
    merged.pop("subagents", None)
    if bypassed := [*first.get("bypassed", []), *second.get("bypassed", [])]:
        merged["bypassed"] = bypassed
    if subagents := sorted({*first.get("subagents", []), *second.get("subagents", [])}):
        merged["subagents"] = subagents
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
