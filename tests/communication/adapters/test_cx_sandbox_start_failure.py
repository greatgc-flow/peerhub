"""Replay Codex 0.180.0 command events without starting Codex."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, cli_runtime
from peerhub.extensions.adapters.event_parser import MAX_EVENT_BYTES, parse_provider_events
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.runtime_contract import RuntimeTargetError
from tests.communication.adapters.test_native_delivery_characterization import Tape

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[1] / "fixtures" / "telemetry"
REASON = "cx_sandbox_start_failed"
PREFIX = "Failed to create unified exec process: "
LOCKED = PREFIX + "CreateProcessWithLogonW failed: 1909"
LOGON = PREFIX + "CreateProcessWithLogonW failed: 1326"
HELPER = PREFIX + "orchestrator_helper_incomplete: setup helper exited successfully before setup completed"
OVERLONG = next(event["item"]["aggregated_output"] for event in map(json.loads, (
    FIXTURES / "cx-0.180.0-sandbox-a.ndjson").read_bytes().splitlines())
    if event.get("item", {}).get("exit_code") == -1)
CAUSES = {
    LOCKED: "Win32 1909, sandbox account locked",
    LOGON: "Win32 1326, sandbox logon rejected",
    HELPER: "sandbox setup helper exited before setup completed",
}


def sample(name):
    return (FIXTURES / f"cx-0.180.0-sandbox-{name}.ndjson").read_bytes()


def command(item_id, output=LOCKED, *, event="completed", code=-1, status="failed"):
    if event == "started":
        code, status, output = None, "in_progress", ""
    return {"type": f"item.{event}", "item": {"type": "command_execution", "id": item_id,
                                            "status": status, "exit_code": code, "aggregated_output": output}}


def attempt(item_id, output=LOCKED, **fields):
    return [command(item_id, event="started"), command(item_id, output, **fields)]


def turn(items):
    return b"".join((json.dumps(event) + "\n").encode() for event in [
        {"type": "thread.started", "thread_id": "sample-session"}, {"type": "turn.started"},
        *items, {"type": "item.completed", "item": {"type": "agent_message", "id": "answer",
                                                   "phase": "final_answer", "text": "Example reply."}},
        {"type": "turn.completed", "usage": {}},
    ])


@pytest.mark.parametrize(("name", "cause"), [("a", None), ("b", None), ("c", None), ("d", CAUSES[LOCKED])])
def test_cx_sandbox_recorded_samples(name, cause):
    assert parse_provider_events(SPECS["cx"], sample(name)).sandbox_start_failure() == cause


@pytest.mark.parametrize(("items", "cause"), [
    pytest.param(attempt("one", output) + attempt("two", output), CAUSES[output], id=name)
    for name, output in [("locked", LOCKED), ("logon", LOGON), ("helper", HELPER)]
] + [
    pytest.param(attempt("one") + attempt("two", HELPER), CAUSES[LOCKED], id="prefer-lockout"),
    pytest.param(attempt("one", LOGON) + attempt("two", HELPER), CAUSES[HELPER], id="latest-cause"),
    pytest.param(attempt("one") + attempt("overlong", OVERLONG) + attempt("two"),
                 CAUSES[LOCKED], id="overlong-is-neutral"),
    pytest.param(attempt("one", OVERLONG) + attempt("two", OVERLONG), None, id="two-overlong"),
    pytest.param(attempt("one"), None, id="singleton"),
    pytest.param(attempt("one") + [command("one")], None, id="duplicate"),
    pytest.param([command("one")] + attempt("two"), None, id="missing-start"),
    pytest.param(attempt("one") + [command("one", LOGON)] + attempt("two"), None, id="conflict"),
    pytest.param(
        attempt("child", "child output", code=1) + [command("child", "child output", code=2)]
        + attempt("one") + attempt("two"), None, id="conflicting-child-exits",
    ),
    pytest.param(
        [{"type": "item.started", "item": command("one")["item"]}, command("one"), *attempt("two")],
        None, id="terminal-status-in-start",
    ),
    pytest.param([command("one", event="started"), command("one", event="started"), command("one")]
                 + attempt("two"), None, id="ambiguous-start"),
    pytest.param(attempt("one") + [command("cut", event="started")] + attempt("two"), None, id="unresolved"),
    pytest.param([command("cut", event="started")] + attempt("one") + attempt("two"), CAUSES[LOCKED],
                 id="two-after-unresolved"),
    pytest.param(attempt("one") + attempt("two") + attempt("child", "ordinary child", code=1), None,
                 id="nonzero-child-recovery"),
    pytest.param(attempt("one") + attempt("two") + attempt("child", "ordinary child", code=None, status="failed"),
                 None, id="cut-off-child"),
    pytest.param([command("one", event="started"),
                  command("one", "child output", event="updated", code=None, status="in_progress"),
                  command("one"), *attempt("two")], None, id="contradictory-child-progress"),
    pytest.param(attempt("child", "x" * MAX_EVENT_BYTES, code=0, status="completed")
                 + attempt("one") + attempt("two"), CAUSES[LOCKED], id="early-oversized-child"),
    pytest.param(attempt("one") + attempt("two")
                 + attempt("child", "x" * MAX_EVENT_BYTES, code=0, status="completed"), None,
                 id="oversized-child-recovery"),
    pytest.param([command("unpositioned", "x" * MAX_EVENT_BYTES, code=0, status="completed")]
                 + attempt("one") + attempt("two"), None, id="oversized-child-missing-start"),
    pytest.param([command("one", event="started"), command("two", event="started"),
                  command("two", HELPER), command("one", LOGON)], CAUSES[HELPER], id="completion-order"),
])
def test_cx_sandbox_attempt_order(items, cause):
    assert parse_provider_events(SPECS["cx"], turn(items)).sandbox_start_failure() == cause


@pytest.mark.parametrize(("output", "code"), [
    (LOCKED + "\n", -1), (LOCKED + "\r\n", -1), (LOCKED + "\r\n", 1), (LOCKED, 0), (LOCKED, 1),
    ("quoted: " + LOCKED, -1), (LOCKED + " extra", -1), (json.dumps({"error": LOCKED}), -1),
    (LOCKED + "[output truncated]", -1),
])
def test_cx_sandbox_accidental_lookalikes(output, code):
    items = attempt("one", output, code=code) + attempt("two", output, code=code)
    assert parse_provider_events(SPECS["cx"], turn(items)).sandbox_start_failure() is None


def test_cx_sandbox_capture_gap():
    data = b"unknown record\n" + turn(attempt("one") + attempt("two"))
    assert parse_provider_events(SPECS["cx"], data).sandbox_start_failure() is None


def test_cx_sub_agent_activity_still_blocks_sandbox_start_failure_proof():
    activity = {"type": "item.completed", "item": {"type": "sub_agent_activity", "id": "sub"}}
    parser = parse_provider_events(SPECS["cx"], turn([activity, *attempt("one"), *attempt("two")]))
    assert not parser.answer_loss
    assert parser.sandbox_start_failure() is None


def _deliver(monkeypatch, *, platform="win32", writable=False, returncode=0, resume=None):
    tape = Tape(sample("d"), returncode=returncode, display_truncated=True, termination_confirmed=True)
    process = Mock(side_effect=tape)
    monkeypatch.setattr(cli_runtime, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    adapter = CliRuntimeTarget("cx", Path(__file__).parent, command=["fake.exe"], writable=writable, on_output=Mock())
    if resume is not None:
        adapter._resume_sessions["session"] = resume
    return adapter.deliver("session", SimpleNamespace(body="question"), []), process


@pytest.mark.parametrize("writable", [False, True])
def test_cx_sandbox_deliberate_imitation_settlement(monkeypatch, writable):
    events, process = _deliver(monkeypatch, writable=writable)
    if writable:
        with pytest.raises(RuntimeTargetError) as failure:
            list(events)
        assert failure.value.reason == REASON
        assert failure.value.worker_exit["exit_code"] == 0
        assert str(failure.value) == f"Codex repeatedly failed to start sandboxed commands ({CAUSES[LOCKED]})."
    else:
        started, (kind, result) = list(events)
        assert started[0] == "started" and kind == "incomplete"
        assert result["code"] == REASON
        assert result["termination_confirmed"] is True
        assert result["worker_exit"]["exit_code"] == 0
        assert result["response"] == "Example reply."
    assert callable(process.call_args.kwargs["on_display"])


@pytest.mark.parametrize(("options", "reason"), [
    ({"platform": "linux"}, None),
    ({"returncode": 3}, "worker_exit_error"),
    ({"resume": "other-session"}, None),
])
def test_cx_sandbox_runtime_controls(monkeypatch, options, reason):
    events, _ = _deliver(monkeypatch, **options)
    if options.get("platform") == "linux":
        assert list(events)[-1][0] == "terminal"
    else:
        with pytest.raises(RuntimeTargetError) as failure:
            list(events)
        assert failure.value.reason == reason


def test_cx_sandbox_interrupted_settlement_and_later_delivery(tmp_path):
    from contextlib import closing
    import sqlite3

    from peerhub.extensions.ask import _check_read_only_terminal, _read_delivery_result
    from tests.communication.bridge_helpers import bseed, offset_row, responses, sql
    from tests.communication.fakes import CrashInjected, CrashInjector, FakeRuntimeTarget
    from tests.communication.harness.bridge import BridgeHarness

    workspace = tmp_path / "ws"
    h = BridgeHarness(workspace, fault_hook=CrashInjector("bridge.after_refusal_offset_before_ack"))
    first, second = bseed(h, n=2)
    h.bridge.check_workspace_terminal = lambda _, detail: _check_read_only_terminal(
        detail, {"status": "observed", "count": 0})
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("incomplete", {
        "code": REASON, "response": "Example reply.", "worker_exit": {"exit_code": 0},
        "termination_confirmed": True,
    }))
    with pytest.raises(CrashInjected):
        h.delivery_cycle("b", "s", runtime)
    assert sql(h, "SELECT acked FROM bridge_deliveries WHERE record_id=?", (first.record_id,)) == [(0,)]
    h = BridgeHarness(workspace, h.clock)
    fresh = FakeRuntimeTarget()
    recovered = h.delivery_cycle("b", "s", fresh)
    assert (recovered.status, recovered.certainty, recovered.detail["reason"]) == ("incomplete", "STARTED", REASON)
    assert recovered.detail["worker_exit"]["exit_code"] == 0
    assert recovered.detail["termination_confirmed"] is True
    assert offset_row(h)[0] == first.position and responses(h) == [] and fresh.calls == []
    with closing(sqlite3.connect(h.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        settled = conn.execute("SELECT * FROM bridge_deliveries WHERE record_id=?", (first.record_id,)).fetchone()
        replay = _read_delivery_result(conn, settled)
    assert settled["acked"] == 1
    assert (replay["status"], replay["reason"], replay["partial_response"]) == ("incomplete", REASON, "Example reply.")
    assert replay["worker_exit"]["exit_code"] == 0
    later = h.delivery_cycle("b", "s", fresh)
    assert (later.status, later.record_id, fresh.count("deliver")) == ("delivered", second.record_id, 1)


def test_cx_sandbox_writable_hold_prevents_another_delivery(tmp_path):
    from tests.communication.bridge_helpers import bseed, responses, sql
    from tests.communication.fakes import FakeRuntimeTarget
    from tests.communication.harness.bridge import BridgeHarness

    class FailedRuntime(FakeRuntimeTarget):
        def deliver(self, *args):
            self.calls.append(("deliver",))
            yield ("started", "exec")
            raise RuntimeTargetError(f"Codex repeatedly failed to start sandboxed commands ({CAUSES[LOCKED]}).",
                                     reason=REASON, worker_exit={"exit_code": 0}, termination_confirmed=True)

    h = BridgeHarness(tmp_path / "ws")
    first, _ = bseed(h, n=2)
    runtime = FailedRuntime()
    failed = h.delivery_cycle("b", "s", runtime)
    assert (failed.status, failed.certainty, failed.detail["reason"]) == ("uncertain", "STARTED", REASON)
    assert failed.detail["worker_exit"]["exit_code"] == 0 and "partial_response" not in failed.detail
    assert sql(h, "SELECT acked FROM bridge_deliveries WHERE record_id=?", (first.record_id,)) == [(0,)]
    blocked = h.delivery_cycle("b", "s", runtime)
    assert blocked.status == "blocked_uncertain" and blocked.record_id == first.record_id
    assert runtime.count("deliver") == 1 and responses(h) == []
