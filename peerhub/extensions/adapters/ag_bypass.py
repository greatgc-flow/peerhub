"""Detect agy's `BypassSandbox` runs after an ag ask (#1147, docs/permissions.md#ag-sandbox-bypass-gap).

Under `--sandbox` an agy model can set the `run_command` argument `BypassSandbox: true`, and agy runs that granted
command outside the sandbox without approval. The stream-json output never shows it; agy records the tool call
arguments only in its private per-conversation SQLite database. This module reads that database once, read-only,
after the ask and reports what it found. It detects after the fact and never blocks a command.

The database schema is agy's private format. Every result that is not a proven read of the measured schema is
`unverified` with a short fixed reason, never `verified` without findings. Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterable, Mapping
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, NamedTuple, cast

# The agy versions whose conversation database layout was measured (steps.metadata protobuf with run_command calls:
# 1.5.32 on 2026-12-16; 1.6.0 on 2026-12-18, which adds the step_payload and step_format columns, #1199; 1.6.1 on
# 2026-12-19, 1.6.3 on 2026-12-23 and 1.6.4 on 2026-12-25, the same columns). Any other version reports `unverified`: an agy update must be measured before
# detection is trusted. On each, a subagent's calls are recorded only in the subagent's own conversation, so a turn
# that delegates is never `verified` (#1206).
MEASURED_AGY_VERSIONS = frozenset({"1.5.32", "1.6.0", "1.6.1", "1.6.3", "1.6.4"})
SANDBOX_OPTIONS = frozenset({"sandbox_read_only", "sandbox_writable"})
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_UUID_BYTES = re.compile(rb"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_RUN_COMMAND = b"run_command"
_TOOL_NAME = re.compile(rb"[a-z][a-z0-9_]{0,63}")
_REQUIRED_COLUMNS = frozenset({"idx", "status", "metadata"})
_MAX_ROWS = 4096
_MAX_BLOB_BYTES = 1 << 20  # one step's metadata
_MAX_WALK_BYTES = 32 << 20  # bytes parsed across all rows and nesting levels
_MAX_DEPTH = 12
_MAX_ARGS_BYTES = 64 << 10
_MAX_SCAN_BYTES = 64 << 20  # bytes scanned for conversation ids across all rows (#1209)
_MAX_DIR_ENTRIES = 100_000  # conversations directory entries listed for a link check
_TIMEOUT_S = 1.0  # sqlite busy timeout
_DEADLINE_S = 2.0  # the whole read
_PARTLY = "conversation database partly unreadable"
_MISSING = "conversation database missing"
_SUBAGENT = "subagent commands not read"
# Tools that run another agent in its own conversation (the agy 1.5.32, 1.6.0, 1.6.1, 1.6.3 and 1.6.4 tool lists). A subagent's run_command
# calls are recorded only in its own conversation database, not in this one and not in this ask's stream (agy 1.6.0,
# live 2026-12-18, #1206), so a turn that delegates is never `verified`. `swarm` (`action: "add"` spawns workers in
# their own conversations) is offered to the model but missing from the stream's `init` tool list (agy 1.6.1, live
# 2026-12-19; its text is in the 1.5.32 and 1.6.0 binaries too).
DELEGATING_TOOLS = frozenset({"invoke_subagent", "browser_subagent", "manage_subagents", "run_workflow", "send_message",
                              "swarm"})
# #1209 item 3: a delegation read from its shape, whatever the tool is called. A delegating call links another
# conversation: the stream's `subagent_info` carries the child's `conversation_id`, and the parent database records the
# child's id in the call's result (`step_payload`) and in the system message the child sends back (`metadata`). Measured
# over 107 agy 1.6.x conversation databases and 272 streams of lanes W, AC, AH and AL: a conversation id other than the
# conversation's own appeared only in the 5 delegating parents and their children. The stream signal is any UUID
# member of a `step_update` payload other than the stream's own conversation id (free `text_delta` text aside); the
# database signal is any bytes of a step row that spell the id of another conversation database in the same directory.
# The tool names above stay a second signal.
LINKED_CONVERSATION = "linked_conversation"
_DELEGATING_NAMES = frozenset(name.encode() for name in DELEGATING_TOOLS)
# #1209: a delegation an earlier ask saw only in its stream is not in the conversation database, so each ag turn's
# terminal result keeps its own signals in `ag_delegations` and the Bridge hands a resumed turn those fields of every
# earlier terminal turn of the session (`MEMORY_KEYS`; `ag_bypass_check` covers turns recorded before the field).
# `earlier_turns_unknown` stands for an earlier turn whose signals were not handed over or not recorded.
MEMORY_FIELD = "ag_delegations"
MEMORY_KEYS = (MEMORY_FIELD, "ag_bypass_check")
EARLIER_UNKNOWN = "earlier_turns_unknown"
# The names a check may report in `subagents`: a delegating tool, `subagent` for a stream step of that type,
# `linked_conversation` for a record that names another conversation, or `earlier_turns_unknown`.
SUBAGENT_SIGNALS = DELEGATING_TOOLS | {"subagent", LINKED_CONVERSATION, EARLIER_UNKNOWN}
_BOUNDS = "conversation database exceeds the read bounds"
# #1209 item 5: the databases of the conversations a delegation links are read too, breadth first (a child's own
# children included), so a BypassSandbox run a subagent recorded in its own conversation is reported. A linked
# conversation is read as a child only when its first step (index 0) names a conversation of the walk as its parent at
# metadata field 40.1: every measured child does (agy 1.5.32 and 1.6.0, 5 parent/child pairs of lanes W, AC and AL),
# and over the 108 measured databases no other conversation's step 0 holds that field (a parent's later system-message
# rows name the child there, so only step 0 counts). A link without that parent field is never attributed and never
# extends the walk; it still makes the turn `unverified` through `linked_conversation`. A delegating turn stays `unverified` whatever the children show: a
# subagent may still run after the check, and the delegating tools other than invoke_subagent are not measured.
_MAX_LINKED = 16  # linked conversation databases read per check
_LINKED_DEADLINE_S = 4.0  # the walk over linked conversations, after the asked conversation's own read
_LINKED_PARTLY = "linked conversation partly unreadable"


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


def _calls(blob: bytes, budget: list[int]) -> tuple[list[tuple[str, dict[str, Any]]], list[str], str | None]:
    """Each (call id, arguments) of a sub-message with a field 2 `run_command` and a field 3 JSON object, the tool
    name of each delegating call, and a failure phrase when the blob was not read in full: it is not one whole
    message, a call-shaped message does not decode or repeats its id, name or arguments field, a bound is hit, or the
    bytes `run_command` appear outside a parsed call record. `budget` is shared by all rows. A mention counts as read
    inside the name of a parsed run_command call or inside any parsed call's JSON arguments, including a run_command
    call's own CommandLine. A call's fields take their last value, as protobuf does.

    A failed call does not stop the walk: the calls that did decode are returned with the failure (#1206). A nested
    message is a delegating call when any of its field-2 values names a delegating tool and it also has a call id or
    arguments field, whether or not the call decodes; text (a lone field 2, or the record's root) is not a call."""
    calls: list[tuple[str, dict[str, Any]]] = []
    delegations: list[str] = []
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
        repeated = False
        for field, wire, s, e in fields:
            if wire == 2 and field in (1, 2, 3):
                repeated = repeated or field in spans
                spans[field] = (s, e)  # the last value wins
        names = {blob[s:e] for field, wire, s, e in fields if field == 2 and wire == 2}
        delegating = sorted(names & _DELEGATING_NAMES) if depth > 0 and (1 in spans or 3 in spans) else []
        tool_call = bool(delegating) or any(_TOOL_NAME.fullmatch(name) is not None for name in names)
        if tool_call and repeated:
            failures.append(_PARTLY)  # a repeated id, name or arguments field
        decoded = _call(spans) if tool_call else None  # decoded once per message
        delegations.extend(tool.decode() for tool in delegating)
        if _RUN_COMMAND in names:
            if decoded is None or spans[3][1] - spans[3][0] > _MAX_ARGS_BYTES:
                failures.append(_PARTLY)
            else:
                calls.append(decoded)
                covered.append(spans[2])
                covered.append(spans[3])
        elif decoded is not None:
            covered.append(spans[3])  # another tool's or a delegating call's JSON arguments are data
        for _field, wire, s, e in fields:
            if wire == 2 and e > s and not walk(s, e, depth + 1):
                return False
        return True

    def _call(spans: dict[int, tuple[int, int]]) -> tuple[str, dict[str, Any]] | None:
        if 1 not in spans or 3 not in spans or spans[3][1] - spans[3][0] > _MAX_BLOB_BYTES:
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


_DONE = 3  # the step status of a finished run_command, measured on agy 1.5.32, 1.6.0, 1.6.1, 1.6.3 and 1.6.4


def args_digest(args: Mapping[str, Any]) -> str:
    """A digest of a call's decoded arguments, key order and JSON spacing aside (#1209 item 4)."""
    text = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


class _Bypass(NamedTuple):
    """One record of a run_command call with `BypassSandbox: true`, as read."""
    row: str | None  # the step index; None when it is not an integer
    call_id: str
    command: str | None  # None when CommandLine is missing or not a string
    status: int  # -1 when it is not an integer
    digest: str  # args_digest of the record's arguments
    conversation: str = ""  # the linked conversation that recorded it; empty for the asked conversation (#1209)

    def settled(self) -> tuple[str, str, str, int, str] | None:
        """The identity a baseline keeps: only a finished record with an integer index and a command. Anything else
        is never excluded, so a later scan reports it again (#1206). The identity includes the digest of all the
        record's arguments, so a row rewritten with other arguments is never excluded (#1209)."""
        if self.row is None or self.command is None or self.status != _DONE:
            return None
        return self.row, self.call_id, self.command, self.status, self.digest


class Baseline(NamedTuple):
    """What a resumed conversation recorded before this turn: each run_command call as its id and the digest of its
    arguments (for the count), the settled bypass records, excluded later only on an exact match of row, call id,
    command, status and arguments, and the delegation signals, which are never excluded: a delegation seen before the
    turn stays evidence for it, also when the later scan no longer shows it or fails (#1206). A call of the baseline
    found later with other arguments makes the turn unverified (#1209). `complete` is False when that read was
    partial."""
    commands: frozenset[tuple[str, str]] = frozenset()  # (call id, args digest)
    bypasses: frozenset[tuple[str, str, str, int, str]] = frozenset()  # (row, call id, command, status, args digest)
    delegations: frozenset[str] = frozenset()
    complete: bool = True
    # The settled bypass records of the linked conversations it read (#1209 item 5), each keyed by the conversation id
    # and the same identity, so a child's earlier record is excluded only on an exact match too.
    linked: frozenset[tuple[str, tuple[str, str, str, int, str]]] = frozenset()


class EarlierTurns(NamedTuple):
    """What the earlier asks of a resumed conversation recorded about delegation (#1209). `complete` is False when an
    earlier turn's stream was not read in full; that turn's signals then come only from the lines that parsed."""
    signals: frozenset[str] = frozenset()
    complete: bool = True


UNKNOWN_EARLIER = EarlierTurns(frozenset({EARLIER_UNKNOWN}), False)
_LEGACY_STATUSES = frozenset({"verified", "unverified"})


def turn_memory(stream_signals: Iterable[str], *, stream_read: bool, check: object = None) -> dict[str, Any]:
    """This turn's `ag_delegations` value: the delegation signals of its stream and of its check, if one ran."""
    signals = {name for name in stream_signals if name in SUBAGENT_SIGNALS}
    names = cast(Mapping[str, object], check).get("subagents") if isinstance(check, Mapping) else None
    if isinstance(names, list):
        signals.update(name for name in cast(list[object], names) if isinstance(name, str) and name in SUBAGENT_SIGNALS)
    return {"signals": sorted(signals), "complete": stream_read}


def _signals(names: object) -> frozenset[str] | None:
    if not isinstance(names, list) or not all(isinstance(name, str) and name in SUBAGENT_SIGNALS
                                              for name in cast(list[object], names)):
        return None
    return frozenset(cast(list[str], names))


def earlier_turns(prior: object) -> EarlierTurns:
    """Combine the memory fields of a resumed conversation's earlier terminal turns, oldest first (#1209).

    Fails closed: None (the Bridge handed over nothing or could not read it), a turn that is not an object, a turn
    without a readable `ag_delegations` value, or one recorded before it without a readable `ag_bypass_check` gives
    `earlier_turns_unknown`, so the check reports a subagent. Never raises."""
    if not isinstance(prior, list | tuple):
        return UNKNOWN_EARLIER
    signals: set[str] = set()
    complete = True
    for turn in cast(Iterable[object], prior):
        if not isinstance(turn, Mapping):
            return UNKNOWN_EARLIER
        turn = cast(Mapping[str, object], turn)
        entry, legacy = turn.get(MEMORY_FIELD), turn.get("ag_bypass_check")
        if entry is not None:
            fields: Mapping[str, object] = cast(Mapping[str, object], entry) if isinstance(entry, Mapping) else {}
            names, read = _signals(fields.get("signals")), fields.get("complete")
            if names is None or type(read) is not bool:
                return UNKNOWN_EARLIER
        elif isinstance(legacy, Mapping):  # recorded before `ag_delegations`: its check holds the stream's signals
            legacy = cast(Mapping[str, object], legacy)
            status, reason = legacy.get("status"), legacy.get("reason")
            names = _signals(legacy.get("subagents", []))
            if (names is None or status not in _LEGACY_STATUSES
                    or (status == "unverified" and (not isinstance(reason, str) or reason.startswith("check failed")))):
                return UNKNOWN_EARLIER
            read = status == "verified"
        else:
            return UNKNOWN_EARLIER
        signals.update(names)
        complete = complete and bool(read)
    return EarlierTurns(frozenset(signals), complete)


class _Record(NamedTuple):
    calls: set[tuple[str, str]]  # (run_command call id, args digest)
    bypasses: list[_Bypass]
    delegations: set[str]  # delegation signals, anywhere in the conversation
    reasons: list[str]  # fixed failure phrases, first first; empty only for a full read
    links: frozenset[str] = frozenset()  # the ids of the other conversation databases it names (lower case)
    parents: frozenset[str] = frozenset()  # of those, the ids its step 0 names as its parent (metadata 40.1)
    listing: tuple[frozenset[str], str | None] | None = None  # the directory listing the read used, for the walk


_UNREADABLE = "conversation database unreadable"
_REWRITTEN = "conversation record changed after the baseline"


_Listing = tuple[frozenset[str], str | None]  # the `<stem>.db` names of a directory (lower case), and its failure


def _listing(folder: Path) -> _Listing:
    """One bounded listing of the conversations directory: the stems of its `.db` files, and a failure phrase when it
    could not be listed in full (the names listed so far are kept)."""
    found: set[str] = set()
    try:
        with os.scandir(folder) as entries:
            for count, entry in enumerate(entries):
                if count >= _MAX_DIR_ENTRIES:
                    return frozenset(found), _BOUNDS
                stem, dot, ext = entry.name.rpartition(".")
                if dot and ext == "db":
                    found.add(stem.lower())
    except OSError:
        return frozenset(found), _UNREADABLE
    return frozenset(found), None


def _linked(path: Path, ids: Iterable[bytes | str], listing: _Listing | None = None) -> tuple[frozenset[str], str | None]:
    """The ids among `ids` that name another conversation database beside `path` (#1209 items 3 and 5), lower case,
    and the listing's failure phrase. The directory is listed only when there is an id to look up, unless `listing`
    (a walk lists it once) is given."""
    names = {(raw.decode("ascii") if isinstance(raw, bytes) else raw).lower() for raw in ids} - {path.stem.lower()}
    if not names:
        return frozenset(), None
    stems, failure = _listing(path.parent) if listing is None else listing
    return frozenset(names & stems), failure


def _read(path: Path, listing: _Listing | None = None) -> _Record:
    """Every validated record and the reasons the read was not full. One short read on a read-only connection; rows
    stream from the cursor under a row limit, a shared walk budget and a deadline. Values are typed in SQL, so no
    TEXT is ever decoded. A row that fails adds a reason and the read goes on, and a cursor that fails part-way keeps
    the rows read so far, so a bad row never discards what other rows proved (#1206).

    Each row's `metadata` and `step_payload` bytes are also scanned for UUIDs; one that names another conversation
    database in the same directory is the delegation signal `linked_conversation` (#1209 item 3)."""
    uri = path.absolute().as_uri() + "?mode=ro"
    deadline = time.monotonic() + _DEADLINE_S
    budget = [_MAX_WALK_BYTES]
    scan = _MAX_SCAN_BYTES
    ids: set[bytes] = set()
    parent_ids: set[bytes] = set()
    record = _Record(set(), [], set(), [])
    reasons = record.reasons
    with closing(sqlite3.connect(uri, uri=True, timeout=_TIMEOUT_S, isolation_level=None)) as conn:
        conn.text_factory = bytes
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'").fetchone() is None:
            return _Record(set(), [], set(), ["steps table missing"])
        columns = {bytes(row[1]).decode("utf-8", "replace") if isinstance(row[1], bytes) else str(row[1])
                   for row in conn.execute("PRAGMA table_info(steps)")}
        if not _REQUIRED_COLUMNS <= columns:
            return _Record(set(), [], set(), ["steps columns missing"])
        payload = "step_payload" if "step_payload" in columns else "NULL"  # agy 1.6.0 added the column
        cursor = conn.execute(
            "SELECT CASE WHEN typeof(idx) = 'integer' THEN idx END, "
            "CASE WHEN typeof(status) = 'integer' THEN status END, "
            "CASE WHEN typeof(metadata) = 'blob' AND length(metadata) <= ? THEN metadata END, "
            "typeof(metadata), length(CAST(metadata AS BLOB)), "
            "CASE WHEN length(CAST(metadata AS BLOB)) <= ? THEN CAST(metadata AS BLOB) END, "
            f"CASE WHEN length(CAST({payload} AS BLOB)) <= ? THEN CAST({payload} AS BLOB) END, "
            f"length(CAST({payload} AS BLOB)) FROM steps ORDER BY idx", (_MAX_BLOB_BYTES,) * 3)
        try:
            for count, (idx, status, metadata, kind, size, raw, extra, extra_size) in enumerate(cursor):
                if count >= _MAX_ROWS or time.monotonic() > deadline:
                    reasons.append(_BOUNDS)
                    break
                row = str(idx) if type(idx) is int else None
                if row is None:
                    reasons.append(_PARTLY)  # a non-integer index
                if isinstance(extra_size, int) and not isinstance(extra, bytes):
                    reasons.append(_BOUNDS)  # a step payload too large to scan for conversation ids
                for blob in (raw, extra):  # raw bytes, also of a TEXT value; never decoded
                    if isinstance(blob, bytes):
                        scan -= len(blob)
                        if scan < 0:
                            reasons.append(_BOUNDS)
                        else:
                            ids.update(match.group().lower() for match in _UUID_BYTES.finditer(blob))
                if kind != b"blob":
                    reasons.append(_PARTLY)  # a NULL or TEXT record
                    continue
                if not isinstance(metadata, bytes):
                    reasons.append(_BOUNDS if isinstance(size, int) and size > _MAX_BLOB_BYTES else _PARTLY)
                    continue
                if idx == 0:
                    parent_ids.update(_parents(metadata))
                found, delegated, failure = _calls(metadata, budget)
                record.delegations.update(delegated)
                for call_id, args in found:
                    bypass = args.get("BypassSandbox", False)
                    if type(bypass) is not bool:
                        reasons.append("BypassSandbox value not boolean")
                        continue
                    digest = args_digest(args)
                    record.calls.add((call_id, digest))
                    if bypass:
                        command = args.get("CommandLine")
                        record.bypasses.append(_Bypass(row, call_id, command if isinstance(command, str) else None,
                                                       status if type(status) is int else -1, digest))
                if failure is not None:
                    reasons.append(failure)
                    if budget[0] < 0:
                        break
        except sqlite3.Error:
            reasons.append(_UNREADABLE)  # the rows read before the failure are kept
    own = path.stem.lower().encode()
    if listing is None and {raw.lower() for raw in ids | parent_ids} - {own}:
        listing = _listing(path.parent)  # after the connection closes; the ids of the rows read so far
    links, failure = _linked(path, ids, listing)
    parents, _failure = _linked(path, parent_ids, listing)
    if links:
        record.delegations.add(LINKED_CONVERSATION)
    if failure is not None:
        reasons.append(failure)
    if time.monotonic() > deadline:
        reasons.append(_BOUNDS)
    return record._replace(reasons=list(dict.fromkeys(reasons)), links=links, parents=parents, listing=listing)


def _parents(metadata: bytes) -> list[bytes]:
    """The conversation ids a step's metadata names at field 40.1 (the parent, on a child's step 0)."""
    out: list[bytes] = []
    for field, wire, start, end in _fields(metadata, 0, len(metadata)) or []:
        if field == 40 and wire == 2:
            out.extend(metadata[s:e] for f, w, s, e in _fields(metadata, start, end) or []
                       if f == 1 and w == 2 and _UUID_BYTES.fullmatch(metadata[s:e]))
    return out


def _children(path: Path, record: _Record, stream_links: Iterable[str] = ()) -> tuple[list[_Bypass], list[str]]:
    """The bypass records of the conversations linked from `record` (#1209 item 5), each with its conversation id,
    and the failure phrases of that walk. `stream_links` adds the ids the turn's stream named (a child whose database
    the parent has not recorded yet). Breadth first over at most `_MAX_LINKED` databases, a child's own links
    included. A linked conversation counts only when its step 0 names the asked conversation or a counted child as
    its parent; one that does not is not attributed, and its own links are not followed. Each read is the bounded
    `_read`; the scan's directory listing is reused."""
    own = path.stem.lower()
    deadline = time.monotonic() + _LINKED_DEADLINE_S
    named = {str(item).lower() for item in stream_links if _UUID.fullmatch(str(item))} - {own}
    if not named and not record.links:
        return [], []
    listing = record.listing if record.listing is not None else _listing(path.parent)  # once per scan
    reasons = [listing[1]] if listing[1] is not None else []
    named &= listing[0]
    family = {own}  # the asked conversation and every counted child
    pending = [*sorted(named), *sorted(record.links - named)]  # the stream's children first
    seen = {own, *pending}
    unattributed: list[tuple[str, _Record]] = []
    bypasses: list[_Bypass] = []
    reads = 0
    while pending:
        if reads >= _MAX_LINKED or time.monotonic() > deadline:
            reasons.append(_BOUNDS)
            break
        child = pending.pop(0)
        reads += 1
        try:
            found = _read(path.parent / f"{child}.db", listing)
        except (sqlite3.Error, OSError):
            reasons.append(_LINKED_PARTLY)
            continue
        if found.reasons:
            reasons.append(_LINKED_PARTLY)
        unattributed.append((child, found))
        progress = True
        while progress:  # a child counts once its step 0 names a counted parent; that may admit an earlier read
            progress = False
            for entry in list(unattributed):
                name, data = entry
                if data.parents & family:
                    family.add(name)
                    unattributed.remove(entry)
                    bypasses.extend(item._replace(conversation=name) for item in data.bypasses)
                    for item in sorted(data.links - seen):  # only a counted child extends the walk
                        seen.add(item)
                        pending.append(item)
                    progress = True
    return bypasses, list(dict.fromkeys(reasons))


def _scan(conversation_id: str, version: str | None, home: Path | None,
          stream_links: Iterable[str] = ()) -> tuple[_Record | None, str | None]:
    """The conversation's record, or None with the reason no record could be read. Its bypasses include those of the
    linked conversations that link back (#1209 item 5), each with its `conversation`, and its reasons the failures of
    that walk."""
    if version not in MEASURED_AGY_VERSIONS:
        return None, "agy version not measured"
    if _UUID.fullmatch(conversation_id) is None:
        return None, "conversation id is not a UUID"
    path = conversations_dir(home) / f"{conversation_id}.db"
    try:
        if not path.is_file():
            return None, _MISSING
        record = _read(path)
    except sqlite3.Error:
        return None, _UNREADABLE
    except OSError:
        return None, _UNREADABLE
    try:
        linked, failures = _children(path, record, stream_links)
    except Exception:  # the asked conversation's own read stands; the walk is reported as partial
        linked, failures = [], [_LINKED_PARTLY]
    record.bypasses.extend(linked)
    record.reasons.extend(reason for reason in failures if reason not in record.reasons)
    return record, None


def baseline(conversation_id: str, agy_version: str | None, *, home: Path | None = None) -> Baseline | None:
    """What a conversation recorded before a resumed turn: empty when it has no database yet, None when it cannot be
    read at all (the turn's check is then unverified). A partial read keeps what it proved and is marked incomplete."""
    try:
        record, failure = _scan(conversation_id, agy_version, home)
    except Exception:  # detection must never fail the ask
        return None
    if record is None:
        return Baseline() if failure == _MISSING else None
    own = (item.settled() for item in record.bypasses if not item.conversation)
    linked = ((item.conversation, item.settled()) for item in record.bypasses if item.conversation)
    return Baseline(frozenset(record.calls), frozenset(key for key in own if key is not None),
                    frozenset(record.delegations), not record.reasons,
                    frozenset((name, key) for name, key in linked if key is not None))


def check(conversation_id: str, agy_version: str | None, *, stream_run_commands: int | None, home: Path | None = None,
          baseline: Baseline | None = Baseline(), stream_subagents: Iterable[str] = (),
          earlier: EarlierTurns = EarlierTurns(), stream_links: Iterable[str] = ()) -> dict[str, Any]:
    """Report the run_command calls agy ran with `BypassSandbox: true` in this conversation.

    `stream_run_commands` is the stream's distinct run_command step count (None: the stream could not be read).
    `stream_subagents` names the delegation signals the stream showed. `baseline` holds what the conversation
    recorded before this turn (a resumed conversation): its run_command calls do not count for this turn, its
    settled bypass records are not reported again when row, call id, command, status and the arguments' digest match
    exactly, a call it read that now has other arguments makes the check unverified, and its delegations always
    count. None means the baseline could not be read, and every record then counts for this turn.
    `earlier` holds what the conversation's earlier asks recorded about delegation (#1209): its signals always count,
    so a delegation an earlier ask saw only in its stream still reports `subagents`.
    `stream_links` names the other conversations the stream linked. The databases of linked conversations whose step 0
    names a conversation of the walk as parent are read too (#1209 item 5): each of their bypass records is reported with its `conversation`, and the
    baseline excludes one only on the same exact match. Reading them never makes a delegating turn `verified`.

    `verified` only when the stream and the database were both read in full, their run_command counts match and the
    conversation shows no delegation. A delegation in the stream, in the baseline or anywhere in the database,
    earlier turns included, reports `subagents` (#1206): a subagent's run_command calls are in its own conversation, which this check reads
    only when it names its parent and which may still run after the check. Each bypass record of this turn is reported in `bypassed` with its own command and status, whatever the
    status. Never raises."""
    try:
        reasons: list[str] = []
        subagents = {name for name in stream_subagents if name in SUBAGENT_SIGNALS}
        if baseline is not None:
            subagents.update(baseline.delegations)  # seen before the turn: kept whatever the later scan shows
        subagents.update(name for name in earlier.signals if name in SUBAGENT_SIGNALS)
        if stream_run_commands is None:
            reasons.append("stream unreadable")
        if not earlier.complete:
            reasons.append("earlier turn not fully read")
        if baseline is None:
            reasons.append("conversation baseline unreadable")
            baseline = Baseline()
        elif not baseline.complete:
            reasons.append("conversation baseline partly unreadable")
        record, failure = _scan(conversation_id, agy_version, home, stream_links)
        turn: set[str] = set()
        bypassed: list[dict[str, Any]] = []
        if record is None:
            reasons.append(failure or "check failed")
        else:
            reasons.extend(record.reasons)
            new = record.calls - baseline.commands
            turn = {call_id for call_id, _digest in new}
            if turn & {call_id for call_id, _digest in baseline.commands}:
                reasons.append(_REWRITTEN)  # a call the baseline read now has other arguments (#1209)
            subagents.update(record.delegations)
            reported: set[tuple[str, str, str | None, int]] = set()
            for item in record.bypasses:
                key = (item.conversation, item.call_id, item.command, item.status)
                settled = item.settled()
                if key in reported or (settled in baseline.bypasses if not item.conversation
                                       else (item.conversation, settled) in baseline.linked):
                    continue
                reported.add(key)  # one entry per conversation, call, command and status
                entry: dict[str, Any] = {"command": item.command or "", "step_status": item.status}
                if item.conversation:
                    entry["conversation"] = item.conversation
                bypassed.append(entry)
            if not reasons and len(turn) != stream_run_commands:  # measured equal on 6 real conversations
                reasons.append("run_command count drift")
        if subagents:
            reasons.insert(0, _SUBAGENT)
        result: dict[str, Any] = (_unverified(reasons[0], agy_version) if reasons else
                                  {"status": "verified", "agy_version": agy_version, "run_commands": len(turn)})
        if subagents:
            result["subagents"] = sorted(subagents)
        if bypassed:
            result["bypassed"] = bypassed
        return result
    except Exception:  # detection must never fail the ask; a delegation already known still counts
        failed = _unverified("check failed", agy_version)
        with suppress(Exception):
            known: set[object] = {*earlier.signals, *(baseline.delegations if baseline is not None else ())}
            if isinstance(stream_subagents, set | frozenset | list | tuple):
                known.update(cast(Iterable[object], stream_subagents))
            if names := sorted(name for name in known if isinstance(name, str) and name in SUBAGENT_SIGNALS):
                failed["subagents"] = names
        return failed


def merge(first: dict[str, Any] | None, second: dict[str, Any] | None) -> dict[str, Any] | None:
    """Combine the checks of a denial continuation: `second` covers both turns (it reads against the ask's original
    baseline with both streams' counts). Unverified in either wins, and a bypass or a subagent in either counts."""
    if first is None or second is None:
        return second if first is None else first
    merged = dict(first) if first.get("status") != "verified" and second.get("status") == "verified" else dict(second)
    merged.pop("bypassed", None)
    merged.pop("subagents", None)
    bypassed = [*first.get("bypassed", []), *second.get("bypassed", [])]
    if bypassed := [item for i, item in enumerate(bypassed) if item not in bypassed[:i]]:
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
