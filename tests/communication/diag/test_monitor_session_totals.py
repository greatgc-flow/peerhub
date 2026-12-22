"""Monitor USAGE: a per-ask peer's session is the sum of its asks, a session-counting peer's is its latest total."""
import sqlite3
import time

import pytest

from peerhub.cli.monitor_sections import group_lines
from peerhub.extensions.monitor_read_model import render_monitor_frame
from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime
from tests.communication.bridge_helpers import bseed
from tests.communication.harness.bridge import BridgeHarness
from tests.communication.harness.clock import ManualClock

pytestmark = pytest.mark.unit


def _candidate(kind, fresh, read, output):
    if kind == "cc":
        reported = {"input_tokens": fresh, "cache_read_input_tokens": read,
                    "cache_creation_input_tokens": 0, "output_tokens": output}
        normalized = {"provider_input_tokens": fresh + read, "uncached_input_tokens": fresh,
                      "cache_read_input_tokens": read, "cache_creation_input_tokens": 0, "output_tokens": output}
        scope, source = "delivery", "cc.result.usage"
    else:
        reported = {"input_tokens": fresh + read, "cached_input_tokens": read, "output_tokens": output}
        normalized = {"provider_input_tokens": fresh + read, "cached_input_tokens": read, "output_tokens": output}
        scope, source = "session_cumulative", "cx.turn.completed.usage"
    return {"schema_version": 1, "scope": scope, "source": source, "reported": reported, "normalized": normalized,
            "coverage": {"state": "MEASURED", "reason": None}}


UNFINISHED = "unfinished"  # STARTED and never finalized: running while the claim lives, uncertain afterwards


def _frame(tmp_path, kind, asks):
    """One session, one delivery per entry; None is an ask that reported no usage."""
    harness = BridgeHarness(tmp_path / "ws", ManualClock(time.time()))  # the monitor reads leases on the wall clock
    prompts = bseed(harness, n=len(asks))
    runtime = _ProviderTelemetryRuntime(kind)
    token = harness.acquire_claim("b", "s", harness.bridge.owner_id, lease_sec=3600)
    for prompt, usage in zip(prompts, asks, strict=True):
        delivery = harness.bridge.begin_attempt(token, prompt)
        harness.bridge._resolve_session(token, runtime, harness.store.read_records("s", prompt.position - 1, 1)[0],
                                        delivery)
        harness.bridge.transition(token, delivery, "STARTED", "started")
        if usage == UNFINISHED:
            continue
        result = {"response": "ok", "vendor_session": {"id": "vendor-1"}}
        if usage is not None:
            result["provider_telemetry"] = _candidate(kind, *usage)
        harness.finalize_terminal(token, result, delivery)
    return render_monitor_frame(harness.db_path, ["sessions", "usage"])


def _usage_lines(frame):
    rows, _ = group_lines("usage", frame["groups"]["usage"], width=200, unicode=False, expand=True)
    return rows


ASKS = [(1000, 40000, 500), (200, 50000, 100)]  # 41,500 then 50,300


def test_a_per_ask_session_is_the_sum_of_its_asks(tmp_path):
    frame = _frame(tmp_path, "cc", ASKS)
    rows = _usage_lines(frame)
    assert rows[0] == "b provider-reported tokens: 91,800 | sessions 1 with/0 without usage | cache 99%"
    assert rows[1].startswith("heaviest b ") and rows[1].endswith("input 91,200 | cache 99%")
    session, = frame["groups"]["usage"]["data"]["sessions"]
    assert session["session_total"] == {"tokens": 91800, "input_tokens": 91200, "cached_input_tokens": 90000,
                                        "complete": True}
    listed, _ = group_lines("sessions", frame["groups"]["sessions"], width=250, unicode=False, expand=True,
                            bounded=True)
    assert any("tok 91,800" in row for row in listed), listed


def test_a_session_counting_peer_keeps_its_latest_total(tmp_path):
    # The second receipt of a cx session already holds both asks.
    frame = _frame(tmp_path, "cx", [(1000, 40000, 500), (1200, 90000, 600)])
    session, = frame["groups"]["usage"]["data"]["sessions"]
    assert "session_total" not in session
    assert _usage_lines(frame)[0] == "b provider-reported tokens: 91,800 | sessions 1 with/0 without usage | cache 99%"


def _shown(frame):
    """The session's tokens in SESSIONS, compact USAGE, expanded USAGE and heaviest."""
    listed, _ = group_lines("sessions", frame["groups"]["sessions"], width=250, unicode=False, expand=True,
                            bounded=True)
    compact, _ = group_lines("usage", frame["groups"]["usage"], width=200, unicode=False, expand=False)
    expanded = _usage_lines(frame)
    return (next(row for row in listed if "tok " in row).split("tok ")[1].split(" | ")[0],
            compact[0].split("tokens: ")[1].split(" | ")[0],
            expanded[0].split("tokens: ")[1].split(" | ")[0],
            expanded[1].split("input ")[1].split(" | ")[0])


@pytest.mark.parametrize("asks, total, inputs", [
    ([ASKS[0], None], ">=41,500", ">=41,000"),
    ([None, ASKS[1]], ">=50,300", ">=50,200"),
    ([ASKS[0], UNFINISHED, ASKS[1]], ">=91,800", ">=91,200"),  # uncertain: a later ask ran after it
])
def test_an_ask_without_a_receipt_makes_the_sum_a_lower_bound(tmp_path, asks, total, inputs):
    frame = _frame(tmp_path, "cc", asks)
    assert _shown(frame) == (total, total, total, inputs)
    assert "with/1 without usage" in _usage_lines(frame)[0]
    assert frame["groups"]["usage"]["data"]["sessions"][0]["session_total"]["complete"] is False


def test_a_running_ask_leaves_the_sum_complete(tmp_path):
    frame = _frame(tmp_path, "cc", [ASKS[0], UNFINISHED])
    assert _shown(frame) == ("41,500", "41,500", "41,500", "41,000")
    assert frame["groups"]["usage"]["data"]["sessions"][0]["session_total"]["complete"] is True


def test_an_unfinished_ask_without_a_live_claim_makes_the_sum_a_lower_bound(tmp_path):
    _frame(tmp_path, "cc", [ASKS[0], UNFINISHED])
    db = next((tmp_path / "ws").rglob("*.db"))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE bridge_claims SET expires_at=0")
    conn.close()
    assert _shown(render_monitor_frame(db, ["sessions", "usage"]))[0] == ">=41,500"


def test_a_session_with_nothing_measured_has_no_lower_bound(tmp_path):
    frame = _frame(tmp_path, "cc", [None])
    compact, _ = group_lines("usage", frame["groups"]["usage"], width=200, unicode=False, expand=False)
    assert compact[0] == "b provider-reported tokens: ?"


def test_more_than_200_asks_show_a_lower_bound(tmp_path):
    frame = _frame(tmp_path, "cc", [ASKS[0]] * 201)
    assert _shown(frame) == (">=8,300,000", ">=8,300,000", ">=8,300,000", ">=8,200,000")


def test_a_store_whose_deliveries_name_no_session_keeps_the_latest_receipt(tmp_path):
    _frame(tmp_path, "cc", ASKS)
    db = next((tmp_path / "ws").rglob("*.db"))
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE bridge_deliveries RENAME COLUMN session_handle TO old_handle")
    conn.close()
    frame = render_monitor_frame(db, ["sessions", "usage"])
    assert "session_total" not in frame["groups"]["usage"]["data"]["sessions"][0]
    assert "session_total" not in frame["groups"]["sessions"]["data"]["items"][0]
    assert _shown(frame) == ("50,300", "50,300", "50,300", "50,200")


def test_a_session_without_an_ask_has_no_usage():
    from peerhub.extensions.monitor_sessions import _sum_asks

    assert _sum_asks([], complete=True) == {"tokens": None, "input_tokens": None, "cached_input_tokens": None,
                                            "complete": False}


def test_the_ask_cap_makes_the_sum_a_lower_bound(tmp_path, monkeypatch):
    monkeypatch.setattr("peerhub.extensions.monitor_sessions.SESSION_ASK_CAP", 1)
    session, = _frame(tmp_path, "cc", ASKS)["groups"]["usage"]["data"]["sessions"]
    assert session["session_total"]["tokens"] == 50300 and session["session_total"]["complete"] is False


def test_the_session_ask_read_seeks_one_session(tmp_path):
    from peerhub.extensions.monitor_queries import session_rows

    _frame(tmp_path, "cc", ASKS)
    conn = sqlite3.connect(next((tmp_path / "ws").rglob("*.db")))
    conn.row_factory = sqlite3.Row
    statements: list[str] = []
    try:
        conn.set_trace_callback(statements.append)
        session_rows(conn, asks=(("cc",), 3, time.time()))
        conn.set_trace_callback(None)
        query, = [text for text in statements if "ask_details" in text]
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + query)]
    finally:
        conn.close()
    assert any(row.startswith("SEARCH d USING INDEX idx_bd_scope_generation "
                              "(stream_id=? AND peer_id=? AND session_generation=?)") for row in plan), plan
    assert any(row.startswith("SEARCH t USING INDEX idx_be_session_telemetry_once (delivery_id=?)")
               for row in plan), plan
    assert not any(row.startswith(("SCAN d", "SCAN t")) for row in plan), plan
