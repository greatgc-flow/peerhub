"""Strict, privacy-preserving projection of provider-native token usage."""
from __future__ import annotations

import json
from typing import Any, cast

from peerhub.extensions.usage_normalization import (
    FACTOR_FIELDS, PROVIDER_USAGE_CONTRACT, REPORTED_FIELDS, USAGE_COUNTER_MAX, cache_creation_details,
    normalize_provider_usage, unknown_usage,
)

_TELEMETRY_MAX_BYTES = 1_048_576
_TELEMETRY_MAX_EVENT_BYTES = 262_144
# The cc stream-json event types both cc parsers accept; any other type fails closed (#366 A3/F1).
# rate_limit_event: Claude Code 2.x emits it in every -p run; only its type is read.
CC_EVENT_TYPES = ("system", "assistant", "user", "result", "error", "stream_event", "rate_limit_event")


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
    last = next((e for e in reversed(events) if e.get("type") == "assistant" and not e.get("parent_tool_use_id")), None)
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


def _ag_context(envelope: dict[str, Any]) -> dict[str, int] | None:
    """{tokens} of the last model call of an ag turn (#524), from the adapter's flattened result; agy reports no window."""
    tokens: object = envelope.get("last_call_input_tokens")
    return {"tokens": tokens} if type(tokens) is int and tokens >= 0 else None


def parse_provider_usage(kind: str, stdout: str) -> dict[str, Any]:
    """Project only provider-native token counters; never retain event text or opaque IDs.

    A cc stream with a measured usage and an exact context reading adds the key `context` (see `_cc_context`)."""
    if kind not in ("cc", "cx", "ag"):
        return unknown_usage("unsupported_provider")
    try:
        if len(stdout.encode("utf-8")) > _TELEMETRY_MAX_BYTES:
            return unknown_usage("stream_too_large")
    except UnicodeEncodeError:
        return unknown_usage("invalid_encoding")

    target = {"cc": "result", "cx": "turn.completed", "ag": "result"}[kind]
    if kind == "ag":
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
                return unknown_usage("duplicate_json_key")
            except (ValueError, RecursionError):
                return unknown_usage("malformed_output")
            if not isinstance(raw, dict):
                return unknown_usage("invalid_event")
            events.append(cast("dict[str, Any]", raw))

    allowed_events: tuple[str, ...] | set[str]
    if kind == "cc":
        allowed_events = CC_EVENT_TYPES
    elif kind == "cx":
        allowed_events = {"thread.started", "turn.started", "turn.completed", "turn.failed", "error",
                          "item.started", "item.updated", "item.completed"}
    else:
        allowed_events = set()
    if kind != "ag" and any(not isinstance(event.get("type"), str) or event.get("type") not in allowed_events
                             for event in events):
        return unknown_usage("unknown_event")

    matches = ([e for e in events if e.get("type") == target] if kind != "ag" else
               [e for e in events if isinstance(e.get("response"), str)])
    if len(matches) != 1:
        return unknown_usage("missing_terminal" if not matches else "duplicate_terminal")
    envelope = matches[0]
    usage = envelope.get("usage")
    scope, source = PROVIDER_USAGE_CONTRACT[kind]
    ag_context = _ag_context(envelope) if kind == "ag" else None  # independent of the turn totals (#524)
    extra = {"context": ag_context} if ag_context else {}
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
    context = _cc_context(events, envelope) if kind == "cc" else ag_context
    return {"schema_version": 1, "scope": scope, "source": source, "reported": reported, "normalized": normalized,
            "coverage": {"state": "MEASURED", "reason": None}, **({"context": context} if context else {}),
            "factors": {"schema_version": 2, "reported": {key: value for key, value in cache_creation_details(raw_usage).items()
                                                        if key in FACTOR_FIELDS[kind]},
                        "request": None}}
