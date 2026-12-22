"""USM-13/19a: session telemetry receipt v2 keeps unsafe fields unknown."""
import io
import json
import sqlite3
from copy import deepcopy
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import pytest

from peerhub.extensions.adapters import api
from peerhub.extensions.adapters.sanitize import Sanitizer
from peerhub.extensions.adapters.telemetry import parse_provider_usage
from peerhub.extensions.ask_budgets import ask_tokens
from peerhub.extensions.delivery_projections import telemetry_coverage_state
from peerhub.extensions.monitor_sessions import public_telemetry
from peerhub.extensions.session_receipts import binding_attributes
from peerhub.extensions.usage_normalization import usage_candidate_from_receipt, validate_provider_usage


pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("kind", "event", "usage"), [
    ("cc", {"type": "result"}, {"input_tokens": 10, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 10,
                               "cache_creation": {"ephemeral_5m_input_tokens": 4, "ephemeral_1h_input_tokens": 6}}),
    ("cx", {"type": "turn.completed"}, {"input_tokens": 100, "cached_input_tokens": 80}),
    ("ag", {"response": "ok"}, {"input_tokens": 20, "cache_read_tokens": 80}),
])
def test_factor_partitions_by_provider_and_scope(kind: str, event: dict, usage: dict) -> None:
    parsed = parse_provider_usage(kind, json.dumps({**event, "usage": usage}))
    accepted = validate_provider_usage(parsed, kind)
    factor = accepted["factors"]
    assert factor["schema_version"] == 2 and accepted["scope"] == ("delivery" if kind == "cc" else "session_cumulative")
    assert factor["tokens"]["prompt"] == 100 and factor["tokens"]["cache_read"] == 80
    assert factor["tokens"]["cache_write_5m"] == (4 if kind == "cc" else None)
    assert factor["tokens"]["cache_write_1h"] == (6 if kind == "cc" else None)
    for name in ("input_tokens", "cache_read_input_tokens", "cached_input_tokens", "cache_read_tokens",
                 "cache_creation_input_tokens"):
        if name in usage:
            usage[name] = 0
    prior = validate_provider_usage(parse_provider_usage(kind, json.dumps({**event, "usage": usage})), kind)
    current = {"provider_kind": kind, "usage": accepted, "handle": "a", "generation": 2}
    if kind == "cc":
        assert ask_tokens(current)["prompt_tokens"] == 100
        return
    assert ask_tokens(current)["prompt_tokens"] is None
    assert ask_tokens(current, {**current, "usage": prior})["prompt_tokens"] == 100
    assert ask_tokens(current, {**current, "usage": prior, "generation": 1})["prompt_tokens"] is None
    assert ask_tokens({**current, "usage": prior}, current)["prompt_tokens"] is None


def test_api_factors_keep_legacy_totals_and_capture_bounded_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    target = api.GaRuntimeTarget(Path.cwd(), model="gemini-fixture")
    raw = json.dumps({"usageMetadata": {"promptTokenCount": 100, "cachedContentTokenCount": 80,
                                        "toolUsePromptTokenCount": 3, "candidatesTokenCount": 6,
                                        "thoughtsTokenCount": 4, "totalTokenCount": 113}}).encode()
    outcome = target._classify(200, raw, Sanitizer())  # pyright: ignore[reportPrivateUsage]
    candidate = target._provider_telemetry(outcome)  # pyright: ignore[reportPrivateUsage]
    accepted = validate_provider_usage(candidate, "ga")
    assert accepted["reported"] == {"input_tokens": 100, "output_tokens": 10}
    facts = accepted["factors"]["tokens"]
    assert (facts["prompt"], facts["cache_read"], facts["tool_prompt"], facts["output"], facts["total"]) == (100, 80, 3, 10, 113)

    class Opener:
        def open(self, *_args: object, **_kwargs: object) -> None:
            headers = Message()
            headers["X-RateLimit-Remaining-Requests"] = "0"
            headers["X-RateLimit-Remaining-Tokens"] = "10"
            headers["X-RateLimit-Remaining-Tokens"] = "20"
            headers["X-RateLimit-Reset-Requests"] = "1m2.5s"
            headers["X-RateLimit-Reset-Tokens"] = "bad"
            headers["Retry-After"] = "0"
            headers["Ignored"] = "private"
            raise HTTPError("https://example.invalid", 429, "limit", headers,
                            io.BytesIO(b'{"error":{"code":"insufficient_quota"}}'))

    monkeypatch.setattr(api, "http_opener", Opener)
    http = api.OaRuntimeTarget(Path.cwd(), model="gpt-fixture")
    refused = http._call_with_key("test", "fixture")  # pyright: ignore[reportPrivateUsage]
    assert refused.kind == "provider_limit"
    accepted = validate_provider_usage(http._provider_telemetry(refused), "oa")  # pyright: ignore[reportPrivateUsage]
    assert accepted["coverage"]["state"] == "UNKNOWN"
    assert accepted["factors"]["tokens"]["prompt"] is None
    assert accepted["factors"]["request"] == {
        "http_status": 429, "state": "response_received",
        "rate": {"remaining_requests": 0, "reset_requests_ms": 62500, "retry_after_ms": 0},
    }


def test_api_partitions_keep_exact_zero_beside_legacy_counters() -> None:
    http = api.OaRuntimeTarget(Path.cwd(), model="gpt-fixture")
    raw = json.dumps({"status": "completed", "output": [], "usage": {
        "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }}).encode()
    outcome = http._classify(200, raw, Sanitizer())  # pyright: ignore[reportPrivateUsage]
    candidate = http._provider_telemetry(outcome)  # pyright: ignore[reportPrivateUsage]
    receipt = validate_provider_usage(candidate, "oa")
    assert receipt["reported"] == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    assert receipt["factors"]["tokens"] == {
        "prompt": 0, "ordinary": 0, "cache_read": 0, "cache_write": 0, "cache_write_5m": None,
        "cache_write_1h": None, "output": 0, "reasoning_output": 0, "candidate_output": None,
        "tool_prompt": None, "total": 0,
    }
    assert ask_tokens({"provider_kind": "oa", "usage": receipt}) == dict.fromkeys(
        ("prompt_tokens", "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens"), 0)
    candidate["factors"]["request"] = {"state": "response_received", "http_status": 200,
                                       "rate": {"remaining_requests": False}}
    rejected = validate_provider_usage(candidate, "oa")
    assert "factors" not in rejected and rejected["reported"] == receipt["reported"]


def test_factors_revalidate_on_coverage_replay() -> None:
    event = {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 11,
                                               "output_tokens": 0, "reasoning_output_tokens": 1}}
    usage = validate_provider_usage(parse_provider_usage("cx", json.dumps(event)), "cx")
    assert usage["factors"]["tokens"]["cache_read"] is None
    assert usage["factors"]["tokens"]["reasoning_output"] is None
    assert usage["factors"]["tokens"]["output"] == 0
    assert validate_provider_usage(usage_candidate_from_receipt(usage), "cx") == usage
    delivery = {"delivery_id": "d", "stream_id": "s", "peer_id": "p", "certainty": "TERMINAL",
                "session_snapshot_json": '{"handle":"h","generation":1}'}
    receipt = {"handle": "h", "generation": 1, "usage": usage, "schema_version": 3,
               **dict.fromkeys(("observed_at", "last_input_tokens", "context_window", "context_pct", "source",
                                "window_reported_at", "configured_model", "resolved_model", "provider_kind",
                                "captured_at", "adapter_version", "provider_cli_version", "configured_binding",
                                "steps", "step_coverage"))}
    public = public_telemetry(json.dumps({**receipt, "provider_kind": "cx"}), handle="h", generation=1, provider="cx")
    assert public["usage"]["factors"] == usage["factors"]
    conn = sqlite3.connect(":memory:")
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE bridge_evidence(delivery_id, kind, certainty, stream_id, peer_id, detail)")
        conn.execute("CREATE TABLE bridge_session_history(session_handle, runtime_kind)")
        conn.execute("INSERT INTO bridge_session_history VALUES ('h', 'cx')")
        conn.execute("INSERT INTO bridge_evidence VALUES ('d', 'session_telemetry', 'TERMINAL', 's', 'p', ?)",
                     (json.dumps(receipt),))
        assert telemetry_coverage_state(conn, delivery) == "MEASURED"
        forged = deepcopy(receipt)
        forged["usage"]["factors"]["tokens"]["cache_read"] = 0
        conn.execute("UPDATE bridge_evidence SET detail=?", (json.dumps(forged),))
        assert telemetry_coverage_state(conn, delivery) == "UNKNOWN"
        receipt["usage"].pop("factors")
        conn.execute("UPDATE bridge_evidence SET detail=?", (json.dumps(receipt),))
        assert telemetry_coverage_state(conn, delivery) == "MEASURED"
    finally:
        conn.close()


def test_stored_old_cc_receipt_reads_as_one_ask() -> None:
    event = {"type": "result", "usage": {"input_tokens": 10, "output_tokens": 2}}
    stored = {**validate_provider_usage(parse_provider_usage("cc", json.dumps(event)), "cc"),
              "scope": "session_cumulative", "attribution": "unattributed"}
    delivery = {"delivery_id": "d", "stream_id": "s", "peer_id": "p", "certainty": "TERMINAL",
                "session_snapshot_json": '{"handle":"h","generation":1}'}
    receipt = {"handle": "h", "generation": 1, "usage": stored, "schema_version": 3, "provider_kind": "cc",
               **dict.fromkeys(("observed_at", "last_input_tokens", "context_window", "context_pct", "source",
                                "window_reported_at", "configured_model", "resolved_model", "captured_at",
                                "adapter_version", "provider_cli_version", "configured_binding", "steps",
                                "step_coverage"))}
    conn = sqlite3.connect(":memory:")
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE bridge_evidence(delivery_id, kind, certainty, stream_id, peer_id, detail)")
        conn.execute("CREATE TABLE bridge_session_history(session_handle, runtime_kind)")
        conn.execute("INSERT INTO bridge_session_history VALUES ('h', 'cc')")
        conn.execute("INSERT INTO bridge_evidence VALUES ('d', 'session_telemetry', 'TERMINAL', 's', 'p', ?)",
                     (json.dumps(receipt),))
        assert telemetry_coverage_state(conn, delivery) == "MEASURED"
        public = public_telemetry(json.dumps(receipt), handle="h", generation=1, provider="cc")
        assert (public["usage"]["scope"], public["usage"]["attribution"]) == ("delivery", "delivery")
        # A stored attribution that never matched its scope stays rejected.
        stored["attribution"] = "delivery"
        conn.execute("UPDATE bridge_evidence SET detail=?", (json.dumps(receipt),))
        assert telemetry_coverage_state(conn, delivery) == "UNKNOWN"
        assert public_telemetry(json.dumps(receipt), handle="h", generation=1, provider="cc")["usage"] is None
    finally:
        conn.close()


def test_usm_receipt_01_binding_snapshot_is_bounded_and_rejects_unsafe_values():
    class Runtime:
        def session_binding(self):
            return {"profile": "ag.standard", "model": "sk-live-abcdef0123456789", "effort": "low",
                    "writable": False, "cwd": "C:/private/workspace"}

    assert binding_attributes(Runtime()) == {
        "profile": "ag.standard", "model": None, "effort": "low", "writable": False,
    }


def test_usm_receipt_02_binding_snapshot_drops_paths_and_secret_assignments():
    class Runtime:
        def session_binding(self):
            return {"profile": "C:/private/profile", "model": "token=secret-value", "effort": "standard"}

    assert binding_attributes(Runtime()) == {
        "profile": None, "model": None, "effort": "standard", "writable": None,
    }


def test_usm_receipt_03_binding_snapshot_drops_credential_like_labels():
    class Runtime:
        def session_binding(self):
            return {"model": "token-secretvalue123", "effort": "low"}

    assert binding_attributes(Runtime())["model"] is None
