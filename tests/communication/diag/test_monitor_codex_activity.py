"""Pin the Codex ask and lead context exposed by the diagnostic plan."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.cli.diag_cmd import _plan_monitor  # pyright: ignore[reportPrivateUsage]
from peerhub.core.peer_kinds import config_root_key
from peerhub.extensions import monitor_sessions
from peerhub.extensions.adapters.telemetry import parse_provider_usage
from peerhub.extensions.caller import detect_caller
from peerhub.extensions.lead_sessions import _codex_tail  # pyright: ignore[reportPrivateUsage]
from peerhub.extensions.monitor_activity import _ask_session  # pyright: ignore[reportPrivateUsage]
from peerhub.extensions.monitor_values import iso_seconds
from tests.communication.bridge.test_retained_sessions import (  # pyright: ignore[reportPrivateUsage]
    _ProviderTelemetryRuntime, _start_telemetry_delivery,
)
from tests.communication.diag.test_monitor_context_coherence import (
    CX_THREAD, OTHER_THREAD, ROLLOUT, _fixture_index,  # pyright: ignore[reportPrivateUsage]
)
from tests.communication.harness.bridge import BridgeHarness
from tests.communication.harness.clock import ManualClock

pytestmark = [pytest.mark.diag, pytest.mark.unit]


def test_diag_plan_reads_registered_codex_lead_and_finished_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "codex"
    _fixture_index(root)
    monkeypatch.setenv("CODEX_HOME", str(root))
    monkeypatch.setenv("PEERHUB_MONITOR_TEXT", "off")
    start = iso_seconds("2026-12-07T00:00:00Z")
    assert start is not None
    harness = BridgeHarness(tmp_path / "workspace", clock=ManualClock(start))
    token, delivery = _start_telemetry_delivery(harness, _ProviderTelemetryRuntime("cx"))
    registration = detect_caller({"CODEX_THREAD_ID": OTHER_THREAD, "CODEX_HOME": str(root)})
    with harness.cs.transaction() as conn:
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES (?,'s','b','caller','STARTED',?)", (delivery, json.dumps(registration)))
        conn.execute("UPDATE bridge_session_monitor_stats SET binding_json=?",
                     (json.dumps({"model": "gpt-6.2-sol", "codex_root_key": config_root_key(str(root))}),))
    usage = {"input_tokens": 4_094_257, "cached_input_tokens": 3_516_880, "output_tokens": 802}
    stream = "\n".join(json.dumps(event) for event in (
        {"type": "thread.started", "thread_id": CX_THREAD},
        {"type": "turn.started"},
        {"type": "turn.completed", "usage": usage},
    ))
    harness.clock.advance(3)
    harness.finalize_terminal(token, {"response": "ok", "usage": usage, "vendor_session": {"id": CX_THREAD},
                                      **reply_evidence(terminal=True, answer_loss=False),
                                      "provider_telemetry": parse_provider_usage("cx", stream)}, delivery)

    plan = _plan_monitor(argparse.Namespace(db=harness.db_path), {}, read_at=harness.clock.now(),
                         observation_db=None, load=None)
    activity = plan["groups"]["activity"]["data"]
    (ask,) = activity["asks"]
    assert ask["state"] == "ok"
    assert ask["tokens"]["input"] == 55_424
    assert ask["tokens"]["turn_input"] == 4_094_257
    context = ask["session"]["context"]
    assert (context["last_input_tokens"], context["window_tokens"], context["window_source"]) == (55_424, 475_000, "reported")
    (lead,) = (lead for lead in activity["leads"] if lead["tool"] == "cx")
    session = lead["session"]
    assert (session["context_tokens"], session["context_window"], session["context_pct"]) == (
        42_000, 475_000, 42_000 * 100 / 475_000)
    assert ask["ask_line"] is None
    assert CX_THREAD not in json.dumps(plan) and OTHER_THREAD not in json.dumps(plan)


@pytest.mark.parametrize(("sample_at", "receipt_delivery", "input_tokens", "expected"), [
    (15.0, "ask", 55_424, 55_424),
    (15.0, "ask", 0, 0),
    (9.0, "ask", 55_424, None),
    (21.0, "ask", 55_424, None),
    (15.0, "another-ask", 55_424, None),
])
def test_ask_input_requires_a_sample_from_its_own_delivery(
    monkeypatch: pytest.MonkeyPatch, sample_at: float, receipt_delivery: str, input_tokens: int, expected: int | None,
) -> None:
    root = str(Path.cwd())
    binding = {"model": "gpt-6.2-sol", "codex_root_key": config_root_key(root)}
    receipt = {"schema_version": 3, "handle": "session", "generation": 1, "provider_kind": "cx",
               "observed_at": 20, "configured_binding": {"model": "gpt-6.2-sol"}, "source": "unknown"}

    def context(base: str, thread: object, model: object) -> dict[str, Any]:
        assert (base, thread, model) == (root, CX_THREAD, "gpt-6.2-sol")
        raw = ROLLOUT.read_bytes()
        if input_tokens == 0:
            raw = raw.replace(b'"input_tokens":55424', b'"input_tokens":0')
        evidence = _codex_tail((raw, 0, len(raw)), model, lambda reason: {"reason": reason})
        assert evidence["tokens"] == input_tokens
        return {**evidence, "at": sample_at}

    monkeypatch.setattr(monitor_sessions, "codex_context", context)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT 'session' AS ses_handle,1 AS ses_generation,'ACTIVE' AS ses_state,NULL AS ses_tombstoned_at,"
            "'cx' AS ses_provider,? AS ses_detail,? AS ses_binding,? AS ses_vendor_session,1 AS wsgen_match,"
            "'b' AS peer_id,'ask' AS delivery_id,? AS ses_receipt_delivery,'TERMINAL' AS certainty,"
            "0 AS ses_reuse,1 AS ses_fresh",
            (json.dumps(receipt), json.dumps(binding), CX_THREAD, receipt_delivery),
        ).fetchone()
        session, last_call = _ask_session(conn, row, root, 10.0)
    assert session is not None
    assert session["context"]["window_tokens"] == 475_000
    assert last_call == expected
