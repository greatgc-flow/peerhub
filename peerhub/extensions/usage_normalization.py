"""Canonical usage mappings shared by provider parsing and fenced receipt validation."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, TypeGuard, cast


PROVIDER_USAGE_CONTRACT = {
    "cc": ("delivery", "cc.result.usage"),
    "cx": ("session_cumulative", "cx.turn.completed.usage"),
    "ag": ("session_cumulative", "ag.result.usage"),
    "ca": ("delivery", "ca.message.usage"),  # the API peers (#378): one call per ask
    "oa": ("delivery", "oa.response.usage"),
    "ga": ("delivery", "ga.response.usage"),
}
_SAFE_COVERAGE_REASON = re.compile(r"[a-z_]{1,64}\Z")

NORMALIZED_FIELDS = {
    "provider_input_tokens", "uncached_input_tokens", "cached_input_tokens", "cache_read_input_tokens",
    "cache_creation_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_output_tokens",
    "thinking_tokens", "provider_total_tokens",
}
USAGE_COUNTER_MAX = 2**63 - 1
_TTL_FIELDS = {"ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"}
RATE_COUNTERS = {"limit_requests", "limit_tokens", "remaining_requests", "remaining_tokens"}
RATE_DURATIONS = {"reset_requests_ms", "reset_tokens_ms", "retry_after_ms"}


@dataclass(frozen=True)
class _UsageLayout:
    reported: set[str]
    extra: set[str] = field(default_factory=set[str])
    disjoint: tuple[str, ...] = ()
    split_output: bool = False
    rate: set[str] | None = None
    inapplicable: tuple[str, ...] = ()
    cumulative_input_components: tuple[str, ...] = ()


_USAGE_LAYOUTS = {
    "cc": _UsageLayout({"input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"},
                       _TTL_FIELDS, disjoint=("cache_read_input_tokens", "cache_creation_input_tokens")),
    "cx": _UsageLayout({"input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
                        "reasoning_output_tokens"}),
    "ag": _UsageLayout({"input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"},
                       disjoint=("cache_read_tokens",), cumulative_input_components=("cached_input_tokens",)),
    "ca": _UsageLayout({"input_tokens", "output_tokens"}, _TTL_FIELDS | {"cache_read_input_tokens", "cache_creation_input_tokens"},
                       disjoint=("cache_read_input_tokens", "cache_creation_input_tokens"), inapplicable=("explicit_cache_control",)),
    "oa": _UsageLayout({"input_tokens", "output_tokens", "total_tokens"},
                       {"cached_input_tokens", "cache_write_input_tokens", "reasoning_output_tokens"},
                       rate=RATE_COUNTERS | RATE_DURATIONS, inapplicable=("explicit_cache_retention",)),
    "ga": _UsageLayout({"input_tokens", "output_tokens"},
                       {"cached_input_tokens", "candidate_tokens", "thinking_tokens", "tool_prompt_tokens", "total_tokens"},
                       split_output=True, rate={"retry_after_ms"}, inapplicable=("explicit_cache_object",)),
}
REPORTED_FIELDS = {provider: spec.reported for provider, spec in _USAGE_LAYOUTS.items()}
FACTOR_FIELDS = {provider: spec.extra for provider, spec in _USAGE_LAYOUTS.items()}


def cumulative_input_components(provider_kind: str) -> tuple[str, ...]:
    """Normalized counters whose resets can be hidden by growth in another input component."""
    layout = _USAGE_LAYOUTS.get(provider_kind)
    return layout.cumulative_input_components if layout is not None else ()


def _object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _counter(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value <= USAGE_COUNTER_MAX


def cache_creation_details(usage: dict[str, Any]) -> dict[str, Any]:
    creation = _object(usage.get("cache_creation"))
    return {key: value for key in _TTL_FIELDS if _counter(value := creation.get(key))}


def _request_evidence(raw: object, allowed: set[str] | None) -> dict[str, Any] | None:
    fields = _object(raw)
    status, rate = fields.get("http_status"), fields.get("rate")
    if (allowed is None or set(fields) != {"http_status", "state", "rate"}
            or fields["state"] != "response_received" or not _counter(status) or not 100 <= status <= 599
            or not isinstance(rate, dict)):
        return None
    rate = cast(dict[str, Any], rate)
    if set(rate) - allowed or not all(_counter(value) for value in rate.values()):
        return None
    return {"http_status": status, "state": "response_received", "rate": rate}


def _sum(*values: int | None) -> int | None:
    if any(value is None for value in values):
        return None
    total = sum(cast(tuple[int, ...], values))
    return total if total <= USAGE_COUNTER_MAX else None


def _factor_tokens(layout: _UsageLayout, counts: dict[str, int]) -> dict[str, int | None]:
    input_tokens = counts.get("input_tokens")
    output = counts.get("output_tokens")
    read = counts.get("cache_read_input_tokens", counts.get("cached_input_tokens", counts.get("cache_read_tokens")))
    write = counts.get("cache_creation_input_tokens", counts.get("cache_write_input_tokens"))
    five = counts.get("ephemeral_5m_input_tokens")
    hour = counts.get("ephemeral_1h_input_tokens")
    reasoning = counts.get("reasoning_output_tokens", counts.get("thinking_tokens"))
    tool = counts.get("tool_prompt_tokens")
    total = counts.get("total_tokens")
    prompt = input_tokens
    ordinary = None
    if layout.disjoint:
        ordinary = input_tokens
        prompt = _sum(input_tokens, *(counts.get(field) for field in layout.disjoint))
    elif prompt is not None:
        if read is not None and read > prompt:
            read = None
        if layout.split_output and read is not None:
            ordinary = prompt - read
        elif read is not None and write is not None:
            if read + write <= prompt:
                ordinary = prompt - read - write
            else:
                write = None
        if write is not None and write > prompt:
            write = None
    if write is not None and (five or 0) + (hour or 0) > write:
        five = hour = None
    if reasoning is not None and output is not None and reasoning > output:
        reasoning = None
    if layout.split_output:
        calculated = _sum(prompt, tool, counts.get("candidate_tokens"), counts.get("thinking_tokens"))
        if total is None:
            total = calculated
        elif calculated is not None and calculated != total:
            total = None
    return {"prompt": prompt, "ordinary": ordinary, "cache_read": read, "cache_write": write,
            "cache_write_5m": five, "cache_write_1h": hour, "output": output,
            "reasoning_output": reasoning, "candidate_output": counts.get("candidate_tokens"),
            "tool_prompt": tool, "total": total}


def _validated_factors(raw: object, provider: str, reported: dict[str, int]) -> dict[str, Any] | None:
    candidate = _object(raw)
    if type(candidate.get("schema_version")) is not int or candidate["schema_version"] != 2:
        return None
    if set(candidate) != {"schema_version", "reported", "request"} or not isinstance(candidate["reported"], dict):
        return None
    extra = cast(dict[str, Any], candidate["reported"])
    layout = _USAGE_LAYOUTS[provider]
    if set(extra) - layout.extra or not all(_counter(v) for v in extra.values()):
        return None
    request = _request_evidence(candidate["request"], layout.rate)
    if request is None and candidate["request"] is not None:
        return None
    return {"schema_version": 2, "reported": extra, "request": request,
            "tokens": _factor_tokens(layout, {**reported, **extra}), "inapplicable": list(layout.inapplicable)}


def normalize_provider_usage(provider_kind: str, reported: dict[str, Any]) -> dict[str, int]:
    """Derive only meanings supported by the source field contract; retain native counters separately."""
    normalized: dict[str, int] = {}
    if provider_kind == "cc":
        if "input_tokens" in reported:
            # Anthropic reports uncached input separately from cache reads/writes.
            normalized["uncached_input_tokens"] = reported["input_tokens"]
        if all(key in reported for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")):
            normalized["provider_input_tokens"] = sum(
                reported[key] for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        for source, target in (
            ("cache_read_input_tokens", "cache_read_input_tokens"),
            ("cache_creation_input_tokens", "cache_creation_input_tokens"),
            ("output_tokens", "output_tokens"),
        ):
            if source in reported:
                normalized[target] = reported[source]
    elif provider_kind == "cx":
        if "input_tokens" in reported:
            normalized["provider_input_tokens"] = reported["input_tokens"]
        for source, target in (
            ("cached_input_tokens", "cached_input_tokens"),
            ("cache_write_input_tokens", "cache_write_tokens"),
            ("output_tokens", "output_tokens"),
            ("reasoning_output_tokens", "reasoning_output_tokens"),
        ):
            if source in reported:
                normalized[target] = reported[source]
    elif provider_kind in ("ag", "ca", "oa", "ga"):
        if "input_tokens" in reported:
            normalized["provider_input_tokens"] = reported["input_tokens"]
        for source, target in (
            ("cache_read_tokens", "cached_input_tokens"),
            ("output_tokens", "output_tokens"),
            ("thinking_tokens", "thinking_tokens"),
            ("total_tokens", "provider_total_tokens"),
        ):
            if source in reported:
                normalized[target] = reported[source]
    return normalized


def unknown_usage(reason: str, *, receipt: bool = False) -> dict[str, Any]:
    """Construct unknown usage in the adapter candidate or persisted receipt format."""
    return {"schema_version": 1, "scope": None, "source": None,
            **({"attribution": "unattributed"} if receipt else {}),
            "reported": {}, "normalized": {}, **({"field_evidence": {}} if receipt else {}),
            "coverage": {"state": "UNKNOWN", "reason": reason}}


def usage_scope(kind: str, stored: object) -> object:
    """Today's meaning of a stored scope label: a per-ask provider's older rows say session_cumulative."""
    if stored == "session_cumulative" and PROVIDER_USAGE_CONTRACT.get(kind, ("",))[0] == "delivery":
        return "delivery"
    return stored


def scope_attribution(scope: object) -> str:
    return "delivery" if scope == "delivery" else "unattributed"


def read_receipt(usage: dict[str, Any], kind: str) -> dict[str, Any] | None:
    """A stored receipt in today's terms, or None when it does not validate. Nothing is written back."""
    if usage.get("attribution") != scope_attribution(usage.get("scope")):
        return None
    scope = usage_scope(kind, usage.get("scope"))
    receipt = {**usage, "scope": scope, "attribution": scope_attribution(scope)}
    return receipt if validate_provider_usage(usage_candidate_from_receipt(receipt), kind) == receipt else None


def validate_provider_usage(candidate: object, provider_kind: str) -> dict[str, Any]:
    """Validate the adapter candidate again at the fenced persistence boundary."""
    if candidate is None:
        return unknown_usage("not_captured", receipt=True)
    if not isinstance(candidate, dict):
        return unknown_usage("invalid_candidate_shape", receipt=True)
    candidate = cast("dict[str, Any]", candidate)
    if set(candidate) - {"factors"} != {"schema_version", "scope", "source", "reported", "normalized", "coverage"}:
        return unknown_usage("invalid_candidate_shape", receipt=True)
    schema_version = candidate.get("schema_version")
    if (provider_kind not in PROVIDER_USAGE_CONTRACT or isinstance(schema_version, bool)
            or schema_version != 1):
        return unknown_usage("unsupported_provider_schema", receipt=True)
    expected_scope, expected_source = PROVIDER_USAGE_CONTRACT[provider_kind]
    scope, source = candidate.get("scope"), candidate.get("source")
    reported, normalized, coverage = candidate.get("reported"), candidate.get("normalized"), candidate.get("coverage")
    if scope is None and source is None:
        if reported != {} or normalized != {} or not isinstance(coverage, dict):
            return unknown_usage("invalid_unknown_candidate", receipt=True)
        coverage = cast("dict[str, Any]", coverage)
        if coverage.get("state") != "UNKNOWN":
            return unknown_usage("invalid_unknown_candidate", receipt=True)
        reason = coverage.get("reason")
        if not isinstance(reason, str) or _SAFE_COVERAGE_REASON.fullmatch(reason) is None:
            return unknown_usage("invalid_coverage_reason", receipt=True)
        receipt = unknown_usage(reason, receipt=True)
        factors = _validated_factors(candidate.get("factors"), provider_kind, {})
        if factors is not None and factors["request"] is not None and not factors["reported"]:
            receipt["factors"] = factors
        return receipt
    if scope != expected_scope or source != expected_source:
        return unknown_usage("provider_scope_mismatch", receipt=True)
    if not isinstance(reported, dict) or not isinstance(normalized, dict) or not isinstance(coverage, dict):
        return unknown_usage("invalid_candidate_shape", receipt=True)
    reported = cast("dict[str, Any]", reported)
    normalized = cast("dict[str, Any]", normalized)
    coverage = cast("dict[str, Any]", coverage)
    if set(reported) - REPORTED_FIELDS[provider_kind] or set(normalized) - NORMALIZED_FIELDS:
        return unknown_usage("unsupported_usage_field", receipt=True)
    for values in (reported, normalized):
        if not all(_counter(value) for value in values.values()):
            return unknown_usage("invalid_usage_counter", receipt=True)
    expected_normalized = normalize_provider_usage(provider_kind, reported)
    if normalized != expected_normalized:
        return unknown_usage("normalization_mismatch", receipt=True)
    state, reason = coverage.get("state"), coverage.get("reason")
    if state not in ("MEASURED", "ABSENT", "UNSUPPORTED", "UNKNOWN"):
        return unknown_usage("invalid_coverage_state", receipt=True)
    if reason is not None and (not isinstance(reason, str) or _SAFE_COVERAGE_REASON.fullmatch(reason) is None):
        return unknown_usage("invalid_coverage_reason", receipt=True)
    if state == "MEASURED" and (not reported or reason is not None):
        return unknown_usage("incomplete_measured_candidate", receipt=True)
    if state != "MEASURED" and (reported or normalized):
        return unknown_usage("non_measured_candidate_has_counters", receipt=True)
    receipt = {"schema_version": 1, "scope": scope, "source": source, "attribution": scope_attribution(scope),
               "reported": dict(reported), "normalized": dict(normalized), "field_evidence": {},
               "coverage": {"state": state, "reason": reason}}
    factors = _validated_factors(candidate.get("factors"), provider_kind, reported)
    if factors is not None and (state == "MEASURED" or not factors["reported"]):
        receipt["factors"] = factors
    return receipt


def usage_candidate_from_receipt(usage: dict[str, Any]) -> dict[str, Any]:
    """Recover the validated input fields, so persisted derived values can be checked again."""
    candidate = {key: usage.get(key) for key in ("schema_version", "scope", "source", "reported", "normalized", "coverage")}
    if "factors" in usage:
        extra = _object(usage["factors"])
        candidate["factors"] = {key: extra.get(key) for key in ("schema_version", "reported", "request")}
    return candidate
