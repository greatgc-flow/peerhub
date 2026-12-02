"""#536: an agy launch refused for an unknown model is NOT_EXECUTED (reason invalid_model), and a blocked stream
names its blocking turn without holding up a new stream (R-ag-invalid-model-refusal, R-ask-blocked-receipt)."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.extensions.adapters.ag import invalid_model_before_work
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.ask import ask
from tests.communication.adapters.test_ag_stdin_stream import REAL_DETECT, Kit, _events, _nd
from tests.communication.bridge_helpers import bseed, responses, sql
from tests.communication.fakes import FakeRuntimeTarget
from peerhub.extensions.adapters import ag_transport

MODEL = "gemini-4-argon-medium"  # the packaged ag.argon model that agy 1.5.20 no longer lists (retired in 0.30.1)
# Sanitized refusal shape. Source: the recorded agy refusal in tests/communication/test_provider_refusal.py
# (AG_INVALID_MODEL_EXIT_1_OUTPUT) and the stored #536 runtime error in tests/communication/e2e/test_reply_causes.py
# (`ag stream invalid (missing_init) (exit 1); stderr: error: invalid model selection (--model "m")`), with the
# retired model id in place of the placeholder; docs/model-profiles/live-check-2026-12-01.md records exit 1 before an
# init event. The supported-model tail is shortened; nothing in it is read.
REFUSAL_STDERR = (f'error: invalid model selection (--model "{MODEL}" --effort ""): model {MODEL} is not recognized: '
                  "supported models are gemini-4-neon-low, gemini-4-neon-high\n")
# The stdout behind the stored `missing_init` was not captured: a stand-in JSON object that opens no conversation.
NO_CONVERSATION_STDOUT = '{"event":"error","message":"invalid model selection"}\n'


@pytest.fixture(autouse=True)
def _real_detection(monkeypatch):
    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_DETECT)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 1.0)


@pytest.fixture
def kit(tmp_path: Path) -> Kit:
    return Kit(tmp_path)


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "argv"])
@pytest.mark.parametrize("writable", [False, True], ids=["read_only", "writable"])
@pytest.mark.parametrize("stdout", ["", NO_CONVERSATION_STDOUT], ids=["empty_stdout", "no_conversation_stdout"])
def test_an_unknown_model_refusal_is_not_executed_and_frees_the_stream(kit, bridge_h, stream, writable, stdout):
    target = kit.replay(stdout, exit_code=1, stderr=REFUSAL_STDERR, model=MODEL, stream=stream, writable=writable)
    (rec,) = bseed(bridge_h)
    result = bridge_h.delivery_cycle("b", "s", target)
    assert (result.status, result.certainty) == ("not_executed", "STARTED")
    assert (result.detail["task_outcome"], result.detail["reason"], result.detail.get("reset_time")) == ("NOT_EXECUTED", "invalid_model", None)
    assert sql(bridge_h, "SELECT acked FROM bridge_deliveries WHERE record_id=?", (rec.record_id,)) == [(1,)]
    assert responses(bridge_h) == []
    launches = kit.launches
    assert bridge_h.delivery_cycle("b", "s", target).status == "idle"  # not blocked; the refusal is not replayed
    assert kit.launches == launches


@pytest.mark.parametrize("stdout,stderr,model,exit_code", [
    ("", REFUSAL_STDERR, "gemini-4-neon-high", 1),  # the echo names another model than the one passed
    ("", REFUSAL_STDERR, None, 1),  # no --model passed: the refusal cannot be about this launch's choice
    ("", REFUSAL_STDERR, MODEL, 0),
    ("", "warning: cleanup failed\n" + REFUSAL_STDERR, MODEL, 1),  # the refusal is not the first stderr line
    ("", "fatal: could not process quoted input: " + REFUSAL_STDERR, MODEL, 1),  # quoted text, not the refusal
    ("", "error: invalid model selection\nAGY_ERROR: truncated JSON", MODEL, 1),  # no model echo
    (_nd([_events()[0]]), REFUSAL_STDERR, MODEL, 1),  # a conversation began (init)
    ('{"conversation_id":"c1","error":"x"}\n', REFUSAL_STDERR, MODEL, 1),
    ("not json\n", REFUSAL_STDERR, MODEL, 1),
], ids=["other_model", "no_model", "exit_0", "not_first_line", "quoted", "no_echo", "init_event", "conversation_id", "plain_stdout"])
def test_anything_short_of_the_launch_refusal_stays_uncertain(kit, bridge_h, stdout, stderr, model, exit_code):
    target = kit.replay(stdout, exit_code=exit_code, stderr=stderr, model=model)
    bseed(bridge_h)
    result = bridge_h.delivery_cycle("b", "s", target)
    assert result.status != "not_executed"
    assert result.detail.get("reason") != "invalid_model"


def _res(stdout: bytes = b"", stderr: bytes = REFUSAL_STDERR.encode(), **kw) -> ProcessResult:
    return ProcessResult(pid=1, returncode=kw.pop("returncode", 1), stdout=stdout, stderr=stderr, timed_out=False,
                         output_exceeded=False, duration_s=0.1, **kw)


def test_truncated_output_cannot_prove_the_refusal():
    assert invalid_model_before_work(_res(), MODEL) == {"reason": "invalid_model", "reset_time": None,
                                                       "message": "invalid model selection"}
    assert invalid_model_before_work(_res(output_truncated=True), MODEL) is None
    assert invalid_model_before_work(_res(stdout_truncated=True), MODEL) is None
    assert invalid_model_before_work(_res(returncode=None), MODEL) is None
    assert invalid_model_before_work(_res(stdout=b"\xff"), MODEL) is None


def _uncertain_invalid_model(db: Path, stream: str) -> dict:
    """A turn stored before #536: agy's refusal recorded as a runtime error after start, so the stream is blocked."""
    lost = FakeRuntimeTarget().script_deliver(
        ("started", "exec-1"), ("runtime_error", f"ag stream invalid (missing_init) (exit 1); stderr: {REFUSAL_STDERR.strip()}"))
    return ask(db, "ag", "first task", stream_id=stream, request_id="R1", runtime=lost)


def test_a_blocked_stream_names_its_turn_and_does_not_hold_up_a_new_stream(tmp_path: Path):
    db = tmp_path / "core.db"
    first = _uncertain_invalid_model(db, "lane-0901")
    assert first["status"] == "uncertain"

    blocked_runtime = FakeRuntimeTarget()
    blocked = ask(db, "ag", "second task", stream_id="lane-0901", request_id="R2", runtime=blocked_runtime)
    assert blocked_runtime.calls == []  # no provider launch on the blocked stream
    assert (blocked["status"], blocked["processed_status"], blocked["prompt_stored"]) == (
        "pending_earlier_record", "blocked_uncertain", False)
    message = blocked["error"]["message"]
    assert blocked["record_id"] == first["record_id"] and first["record_id"] in message
    assert "invalid model selection" in message  # the blocking turn's stored cause
    assert "peerhub diag health --stream lane-0901" in message and "new, unique --stream" in message

    fresh_runtime = FakeRuntimeTarget().script_deliver(("started", "exec-2"), ("terminal", {"response": "OK"}))
    fresh = ask(db, "ag", "second task", stream_id="lane-0901-b7f3", request_id="R3", runtime=fresh_runtime)
    assert (fresh["status"], fresh["response"]) == ("delivered", "OK")
    assert [call[0] for call in fresh_runtime.calls].count("deliver") == 1
    again = ask(db, "ag", "third task", stream_id="lane-0901", request_id="R4", runtime=FakeRuntimeTarget())
    assert again["processed_status"] == "blocked_uncertain"  # the new stream did not release or replay the old one
    with closing(sqlite3.connect(db)) as conn:
        keys = [row[0] for row in conn.execute("SELECT idempotency_key FROM records WHERE kind='prompt' ORDER BY position")]
    assert len(keys) == 2  # R1 and R3 only: neither blocked ask queued a prompt


def test_the_blocked_receipt_reaches_the_cli(tmp_path: Path, capsys, monkeypatch):
    from peerhub.cli.app import main
    import peerhub.extensions.ask as ask_module
    db = tmp_path / "core.db"
    _uncertain_invalid_model(db, "lane-0901")
    real_ask = ask_module.ask
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: real_ask(*a, **{**kw, "runtime": FakeRuntimeTarget()}))
    code = main(["--db", str(db), "ask", "ag", "second task", "--stream", "lane-0901", "--json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["guidance"]["code"] == "ask_blocked_uncertain"
    assert "invalid model selection" in payload["error"]["message"]
