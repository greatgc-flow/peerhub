"""Strict, privacy-preserving projection of provider-native token usage."""
from __future__ import annotations

import json
from typing import Any, Callable, NamedTuple, cast

from peerhub.extensions.adapters.common import session_id
from peerhub.extensions.usage_normalization import (
    FACTOR_FIELDS, PROVIDER_USAGE_CONTRACT, REPORTED_FIELDS, USAGE_COUNTER_MAX, cache_creation_details,
    normalize_provider_usage, unknown_usage,
)

_TELEMETRY_MAX_BYTES = 1_048_576
_TELEMETRY_MAX_EVENT_BYTES = 262_144
# The cc stream-json event types both cc parsers accept; any other type fails closed (#366 A3/F1).
# rate_limit_event: Claude Code 2.x emits it in every -p run; only its type is read.
CC_EVENT_TYPES = ("system", "assistant", "user", "result", "error", "stream_event", "rate_limit_event")

CX_TOOL_ITEMS = frozenset({"command_execution", "file_change", "mcp_tool_call", "web_search", "todo_list",
                           "collab_tool_call", "dynamic_tool_call", "tool_call"})
_CX_ITEM_EVENTS = ("item.started", "item.updated", "item.completed")


def cc_main_event(event: dict[str, Any]) -> bool:
    return event.get("parent_tool_use_id") is None


def cx_event_ids(event: dict[str, Any], field: str) -> list[object]:
    item = event.get("item")
    holders = [event, cast("dict[str, Any]", item)] if isinstance(item, dict) else [event]
    return [holder[field] for holder in holders if field in holder]


class _Pairs(list[tuple[str, Any]]):
    """A JSON object with every key reading kept in order."""


def tool_item_event(line: bytes, tool_items: frozenset[str]) -> dict[str, Any] | None:
    """Name the tool item event a whole record holds, or None when any reading could hide a reply (#642)."""
    try:
        top: object = json.loads(line.decode("utf-8"), object_pairs_hook=_Pairs)
    except (ValueError, RecursionError):
        return None
    if not isinstance(top, _Pairs) or sorted(key for key, _ in top) != ["item", "type"]:
        return None
    fields = dict(top)
    event, item = fields["type"], fields["item"]
    kinds = [value for key, value in item if key == "type"] if isinstance(item, _Pairs) else []
    if not (isinstance(event, str) and event in _CX_ITEM_EVENTS and kinds
            and all(isinstance(kind, str) and kind in tool_items for kind in kinds)
            and not any(key in ("thread_id", "turn_id") for key, _ in cast(_Pairs, item))):
        return None
    stub: dict[str, Any] = {"type": kinds[0]}
    if "command_execution" in kinds:
        stub["type"] = "command_execution"
        ids = [value for key, value in cast(_Pairs, item) if key == "id"]
        if len(kinds) == len(ids) == 1 and (item_id := session_id(ids[0])) is not None:
            stub["id"] = item_id
    return {"type": event, "item": stub}


class _DuplicateJsonKey(ValueError):
    pass


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise _DuplicateJsonKey(key)
        value[key] = item
    return value


def _cc_context(events: list[dict[str, Any]], result: dict[str, Any]) -> dict[str, int] | None:
    """{tokens, window} of the last main-chain assistant message of a cc stream, or None (#376 P2).

    tokens = its input + cache read + cache creation tokens (a missing kind counts as zero); window = the result event's
    `modelUsage[<the model of that message>].contextWindow`, by exact key only. A sub-agent message (`parent_tool_use_id`)
    is skipped; no earlier message and no other model's window is ever used instead."""
    last = next((e for e in reversed(events) if e.get("type") == "assistant"), None)
    message: object = last.get("message") if last else None
    listed: object = result.get("modelUsage")
    if not isinstance(message, dict) or not isinstance(listed, dict):
        return None
    usage: object = cast("dict[str, Any]", message).get("usage")
    model: object = cast("dict[str, Any]", message).get("model")
    entry: object = cast("dict[str, Any]", listed).get(model) if isinstance(model, str) else None
    if not isinstance(usage, dict) or not isinstance(entry, dict):
        return None
    parts_keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    values: list[object] = [cast("dict[str, Any]", usage).get(key, 0) for key in parts_keys]
    values.append(cast("dict[str, Any]", entry).get("contextWindow"))
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
        return None
    *parts, window = cast("list[int]", values)
    tokens = sum(parts)
    return {"tokens": tokens, "window": window} if window and (tokens or all(key in usage for key in parts_keys)) else None


def _ag_context(_events: list[dict[str, Any]], envelope: dict[str, Any]) -> dict[str, int] | None:
    """Read last-call input and the effective window from the same validated step."""
    tokens: object = envelope.get("last_call_input_tokens")
    if type(tokens) is not int or tokens < 0:
        return None
    window: object = envelope.get("last_call_context_window")
    if window is not None:
        return {"tokens": tokens, "window": window} if type(window) is int and 0 < window >= tokens else None
    return {"tokens": tokens}


class _UsageEvents(NamedTuple):
    terminal: str | None
    allowed: tuple[str, ...] = ()
    identity: tuple[str, ...] = ()
    later_activity: tuple[str, ...] = ()
    main_event: Callable[[dict[str, Any]], bool] | None = None
    context: Callable[[list[dict[str, Any]], dict[str, Any]], dict[str, int] | None] | None = None
    tool_items: frozenset[str] = frozenset()  # tool item records may repeat keys; they carry no usage (#653)


def parse_provider_usage(kind: str, stdout: str) -> dict[str, Any]:
    """Project only provider-native token counters; never retain event text or opaque IDs.

    A cc stream with a measured usage and an exact context reading adds the key `context` (see `_cc_context`)."""
    schema = {
        "cc": _UsageEvents("result", CC_EVENT_TYPES, ("session_id",), ("assistant", "user", "error", "stream_event"),
                           cc_main_event, _cc_context),
        "cx": _UsageEvents("turn.completed",
                           ("thread.started", "turn.started", "turn.completed", "turn.failed", "error",
                            "item.started", "item.updated", "item.completed"),
                           ("thread_id", "turn_id"),
                           ("thread.started", "turn.started", "turn.failed", "item.started", "item.updated", "item.completed"),
                           tool_items=CX_TOOL_ITEMS),
        "ag": _UsageEvents(None, context=_ag_context),
    }.get(kind)
    if schema is None:
        return unknown_usage("unsupported_provider")
    try:
        if len(stdout.encode("utf-8")) > _TELEMETRY_MAX_BYTES:
            return unknown_usage("stream_too_large")
    except UnicodeEncodeError:
        return unknown_usage("invalid_encoding")

    if schema.terminal is None:
        try:
            raw: object = json.loads(stdout.strip(), object_pairs_hook=_unique_json_object)
        except _DuplicateJsonKey:
            return unknown_usage("duplicate_json_key")
        except (ValueError, RecursionError):
            return unknown_usage("malformed_output")
        if not isinstance(raw, dict):
            return unknown_usage("invalid_output")
        events = [cast("dict[str, Any]", raw)]
    else:
        events: list[dict[str, Any]] = []
        for line in stdout.split("\n"):
            if not line.strip():
                continue
            if len(line.encode("utf-8")) > _TELEMETRY_MAX_EVENT_BYTES:
                return unknown_usage("event_too_large")
            try:
                raw = json.loads(line, object_pairs_hook=_unique_json_object)
            except _DuplicateJsonKey:
                if not (schema.tool_items and (raw := tool_item_event(line.encode("utf-8"), schema.tool_items))):
                    return unknown_usage("duplicate_json_key")
            except (ValueError, RecursionError):
                return unknown_usage("malformed_output")
            if not isinstance(raw, dict):
                return unknown_usage("invalid_event")
            events.append(cast("dict[str, Any]", raw))

    if main_event := schema.main_event:
        events = [event for event in events if main_event(event)]
    for field in schema.identity:
        ids = [value for event in events for value in cx_event_ids(event, field)]
        if any(not isinstance(value, str) or not value.strip() or value != ids[0] for value in ids):
            return unknown_usage("session_mismatch")

    if schema.allowed and any(event.get("type") not in schema.allowed for event in events):
        return unknown_usage("unknown_event")

    matches = ([e for e in events if e.get("type") == schema.terminal] if schema.terminal is not None else
               [e for e in events if isinstance(e.get("response"), str)])
    if len(matches) != 1:
        return unknown_usage("missing_terminal" if not matches else "duplicate_terminal")
    envelope = matches[0]
    if schema.later_activity:
        later = events[events.index(envelope) + 1:]
        if any(e.get("type") in schema.later_activity or (e.get("type") == "system" and e.get("subtype") == "init") for e in later):
            return unknown_usage("event_after_terminal")
    usage = envelope.get("usage")
    scope, source = PROVIDER_USAGE_CONTRACT[kind]
    context = schema.context(events, envelope) if schema.context else None
    extra = {"context": context} if schema.terminal is None and context else {}
    if usage is None or usage == {}:
        return {"schema_version": 1, "scope": scope, "source": source, "reported": {}, "normalized": {},
                "coverage": {"state": "ABSENT", "reason": "usage_absent"}, **extra}
    if not isinstance(usage, dict):
        return unknown_usage("invalid_usage")

    raw_usage = cast("dict[str, Any]", usage)
    reported: dict[str, int] = {}
    for key in sorted(REPORTED_FIELDS[kind]):
        if key not in raw_usage:
            continue
        value = raw_usage[key]
        if type(value) is not int or not 0 <= value <= USAGE_COUNTER_MAX:
            return unknown_usage("invalid_usage")
        reported[key] = value
    if not reported:
        return {"schema_version": 1, "scope": scope, "source": source, "reported": {}, "normalized": {},
                "coverage": {"state": "UNSUPPORTED", "reason": "no_allowlisted_counters"}, **extra}
    normalized = normalize_provider_usage(kind, reported)
    return {"schema_version": 1, "scope": scope, "source": source, "reported": reported, "normalized": normalized,
            "coverage": {"state": "MEASURED", "reason": None}, **({"context": context} if context else {}),
            "factors": {"schema_version": 2, "reported": {key: value for key, value in cache_creation_details(raw_usage).items()
                                                        if key in FACTOR_FIELDS[kind]},
                        "request": None}}
