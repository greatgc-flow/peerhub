"""Per-call context (#524): the input of the last model call, recorded only where a provider reports it (ag)."""
from __future__ import annotations

import json
from pathlib import Path

from peerhub.extensions.adapters.ag import last_call_input, terminal_result
from peerhub.extensions.adapters.telemetry import parse_provider_usage
from peerhub.extensions.monitor_sessions import public_telemetry
from peerhub.extensions.session_receipts import _context_fields  # pyright: ignore[reportPrivateUsage]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "telemetry"


def test_public_context_preserves_provider_scope_binding_and_zero() -> None:
    binding = {"profile": None, "model": "model-a", "effort": None}
    receipt = {"schema_version": 3, "handle": "h", "generation": 1, "observed_at": 10,
               "configured_binding": binding}

    def context(provider: str, **fields: object) -> dict[str, object]:
        raw = json.dumps({**receipt, "provider_kind": provider, **fields})
        return public_telemetry(raw, handle="h", generation=1, provider=provider, binding=binding)["context"]

    ag = _context_fields({"tokens": 9270}, "ag", 10)
    assert context("ag", **ag)["last_input_tokens"] == 9270
    assert context("ag", **ag)["occupancy_tokens"] is None
    assert context("ag", **ag)["percent"] is None
    assert context("ag", **ag, configured_binding={**binding, "model": "other"})["state"] == "UNKNOWN"
    assert context("cx", **ag)["occupancy_tokens"] is None
    cc = _context_fields({"tokens": 7999, "window": 10000}, "cc", 10)
    assert cc["context_pct"] == 79
    assert context("cc", **cc)["percent"] == 79.99
    assert context("cc", **_context_fields({"tokens": 0, "window": 10000}, "cc", 10))["percent"] == 0
    assert context("ag", **_context_fields({"tokens": 0}, "ag", 10))["last_input_tokens"] == 0


def test_last_call_input_is_recorded_and_prompt_totals_are_not() -> None:
    resume = terminal_result((FIXTURES / "agy-stream-json-resume-v1.ndjson").read_bytes())
    assert resume["last_call_input"] == 2269 + 7001  # input plus cache reads of the last agent_response step
    first = terminal_result((FIXTURES / "agy-stream-json-v1.ndjson").read_bytes())
    assert first["last_call_input"] == 10302 + 8113  # a later checkpoint step is not the model's answer call

    flat = json.dumps({"response": "ok", "conversation_id": "c", "last_call_input_tokens": 9270,
                       "usage": {"input_tokens": 50000, "output_tokens": 10}})
    usage = parse_provider_usage("ag", flat)
    assert usage["context"] == {"tokens": 9270}  # never the turn's prompt total (50000)
    without_totals = parse_provider_usage("ag", json.dumps({"response": "ok", "last_call_input_tokens": 9270}))
    assert without_totals["context"] == {"tokens": 9270}  # the reading does not depend on the turn totals
    no_reading = parse_provider_usage("ag", json.dumps({"response": "ok", "usage": {"input_tokens": 50000}}))
    assert "context" not in no_reading
    zero = parse_provider_usage("ag", json.dumps({"response": "ok", "last_call_input_tokens": 0}))
    assert zero["context"] == {"tokens": 0}
    cx_stream = (FIXTURES / "cx-turn-usage-v1.ndjson").read_text(encoding="utf-8")
    assert "context" not in parse_provider_usage("cx", cx_stream)  # cx reports turn totals only

    stored = _context_fields({"tokens": 9270}, "ag", 1.0)
    assert stored == {"last_input_tokens": 9270, "context_window": None, "context_pct": None,
                      "source": "ag.stream.last_call", "window_reported_at": None}
    for bad in ({"tokens": -1}, {"tokens": True}, {"tokens": 10**9}, {"tokens": 5, "window": 0}):
        assert _context_fields(bad, "ag", 1.0)["source"] == "unknown"
    assert _context_fields({"tokens": 9270}, "cx", 1.0)["last_input_tokens"] is None


def test_last_call_input_needs_usage_on_the_last_answer_step() -> None:
    def step(index: int, step_type: str, usage: dict[str, int] | None = None) -> dict[str, object]:
        fact: dict[str, object] = {"step_index": index, "step_type": step_type}
        if usage is not None:
            fact["usage"] = usage
        return fact

    assert last_call_input([step(1, "agent_response", {"input_tokens": 10, "cache_read_tokens": 5})]) == 15
    assert last_call_input([step(1, "agent_response", {"input_tokens": 0, "cache_read_tokens": 0})]) == 0
    assert last_call_input([step(1, "agent_response", {"input_tokens": 0})]) is None
    assert last_call_input([step(1, "agent_response", {"input_tokens": 10}), step(2, "agent_response")]) is None
    assert last_call_input([step(1, "agent_response", {"output_tokens": 3})]) is None  # no input counters
    assert last_call_input([step(1, "tool", {"input_tokens": 10})]) is None
    assert last_call_input([]) is None


def test_ag_context_reported_window_precedes_exact_catalog_and_binding() -> None:
    binding = {"profile": None, "model": "model-a", "effort": None}

    def context(fields: dict[str, int], catalog: dict[str, int], **change: object) -> dict[str, object]:
        detail = {"schema_version": 3, "handle": "h", "generation": 1, "observed_at": 10,
                  "provider_kind": "ag", "configured_binding": binding, **_context_fields(fields, "ag", 10), **change}
        return public_telemetry(json.dumps(detail), handle="h", generation=1, provider="ag",
                                binding=binding, catalog=catalog)["context"]

    reported = context({"tokens": 34, "window": 200}, {"model-a": 100})
    assert (reported["last_input_tokens"], reported["window_tokens"], reported["window_source"]) == (34, 200, "reported")
    catalog = context({"tokens": 34}, {"model-a": 100})
    assert (catalog["last_input_tokens"], catalog["window_tokens"], catalog["window_source"]) == (34, 100, "catalog")
    miss = context({"tokens": 34}, {"model-b": 100})
    assert (miss["last_input_tokens"], miss["window_tokens"]) == (34, None)
    mismatch = context({"tokens": 34}, {"model-a": 100}, configured_binding={**binding, "model": "model-b"})
    assert (mismatch.get("last_input_tokens"), mismatch["reason"]) == (None, "binding_mismatch")
    assert context({"tokens": 34}, {"model-a": 100}, schema_version=2)["state"] == "UNKNOWN"
    assert context({"tokens": 0}, {"model-a": 100})["percent"] == 0


def test_ag_reported_window_is_captured_only_from_last_answer_step() -> None:
    events = [json.loads(line) for line in (FIXTURES / "agy-stream-json-v1.ndjson").read_bytes().splitlines()]
    steps = [event["step_update"] for event in events if event.get("event") == "step_update"]
    last_answer = next(step for step in reversed(steps) if step.get("step_type") == "agent_response")
    last_answer["model_context_window"] = 200_000
    result = terminal_result(b"\n".join(json.dumps(event).encode() for event in events))
    payload = json.dumps({"response": "ok", "last_call_input_tokens": result["last_call_input"],
                          "last_call_context_window": result["last_call_context_window"]})
    assert parse_provider_usage("ag", payload)["context"] == {"tokens": 18_415, "window": 200_000}


def test_ag_catalog_export_uses_exact_positive_model_limit(tmp_path: Path) -> None:
    from peerhub.extensions.lead_sessions import agy_windows

    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "model-catalog.json").write_text(json.dumps({"catalog": {"config": {"models": [
        {"id": "model-a", "runtime": {"max_input_tokens": 200_000}},
        {"id": "model-b", "runtime": {"max_input_tokens": 0}},
        {"id": "model-c", "runtime": {"max_input_tokens": True}},
    ]}}}), encoding="utf-8")
    assert agy_windows(str(tmp_path)) == {"model-a": 200_000}
