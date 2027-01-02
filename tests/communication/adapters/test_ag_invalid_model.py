"""#536: an agy launch refused for an unknown model is NOT_EXECUTED (reason invalid_model), and a blocked stream
names its blocking turn without holding up a new stream (R-ag-invalid-model-refusal, R-ask-blocked-receipt)."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.core.shell import format_shell_command
from peerhub.extensions.adapters.ag import invalid_model_before_work
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.ask import ask
from tests.communication.adapters.test_ag_stdin_stream import REAL_DETECT, Kit, _events, _nd
from tests.communication.bridge_helpers import bseed, responses, sql
from tests.communication.fakes import FakeRuntimeTarget
from peerhub.extensions.adapters import ag, ag_transport

MODEL = "gemini-4-argon-medium"  # the former direct Argon model that agy 1.5.20 no longer lists (retired in 0.30.1)
# Sanitized refusal shape. Source: the recorded agy refusal in tests/communication/test_provider_refusal.py
# (AG_INVALID_MODEL_EXIT_1_OUTPUT) and the stored #536 runtime error in tests/communication/e2e/test_reply_causes.py
# (`ag stream invalid (missing_init) (exit 1); stderr: error: invalid model selection (--model "m")`), with the
# retired model id in place of the placeholder; docs/model-profiles/live-check-2026-12-01.md records exit 1 before an
# init event. The supported-model tail is shortened; nothing in it is read.
REFUSAL_STDERR = (f'error: invalid model selection (--model "{MODEL}" --effort ""): model {MODEL} is not recognized: '
                  "supported models are gemini-4-neon-low, gemini-4-neon-high\n")
# The stdout behind the stored `missing_init` was not captured: a stand-in JSON object that opens no conversation.
NO_CONVERSATION_STDOUT = '{"event":"error","message":"invalid model selection"}\n'
RESULT_REFUSAL = {
    "conversation_id": "", "status": "ERROR", "response": "", "num_turns": 0,
    "error": REFUSAL_STDERR.removeprefix("error: ").strip(),
    "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
}


@pytest.fixture(autouse=True)
def _real_detection(monkeypatch):
    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_DETECT)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 1.0)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the replay fake is not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission


@pytest.fixture
def kit(tmp_path: Path) -> Kit:
    return Kit(tmp_path)


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "argv"])
@pytest.mark.parametrize("writable", [False, True], ids=["read_only", "writable"])
@pytest.mark.parametrize("stdout", ["", NO_CONVERSATION_STDOUT, _nd([{"event": "result", "result": RESULT_REFUSAL}])],
                         ids=["empty_stdout", "no_conversation_stdout", "error_result"])
def test_an_unknown_model_refusal_is_not_executed_and_frees_the_stream(kit, bridge_h, stream, writable, stdout):
    target = kit.replay(stdout, exit_code=1, stderr=REFUSAL_STDERR, model=MODEL, stream=stream, writable=writable)
    (rec,) = bseed(bridge_h)
    result = bridge_h.delivery_cycle("b", "s", target)
    assert (result.status, result.certainty) == ("not_executed", "STARTED"), result.detail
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
    ('{"response":"done","session_id":"s"}\n', REFUSAL_STDERR, MODEL, 1),  # a parsable response: the work may have run
    ('{"event":["x"]}\n', REFUSAL_STDERR, MODEL, 1),  # unhashable event name: normal path, never TypeError
    ('{"event":"error","message":"m","conversation_id":"c1"}\n', REFUSAL_STDERR, MODEL, 1),
    ('{"event":"warning","message":"m"}\n', REFUSAL_STDERR, MODEL, 1),  # an unrecognised JSON shape
], ids=["other_model", "no_model", "exit_0", "not_first_line", "quoted", "no_echo", "init_event", "conversation_id", "plain_stdout",
        "parsable_response", "unhashable_event", "error_with_conversation", "unrecognised_shape"])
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


@pytest.mark.parametrize("stdout", [
    b'{"response":"done"}', b'{"event":["x"]}', b'{"event":{"a":1}}', b'{"event":"error","message":3}', b'{"event":"error"}',
    b'[1]', b'{"event":"error","message":"m"}\n{"event":"result"}', b'{"a":1,"a":2}', b'"text"'])
def test_only_empty_or_startup_error_stdout_can_prove_the_refusal(stdout):
    assert invalid_model_before_work(_res(stdout=stdout), MODEL) is None  # never raises, never classifies


def test_empty_and_startup_error_stdout_prove_the_refusal():
    for stdout in (b"", b"\n", NO_CONVERSATION_STDOUT.encode(), NO_CONVERSATION_STDOUT.encode() * 2):
        assert invalid_model_before_work(_res(stdout=stdout), MODEL) is not None


@pytest.mark.parametrize("changes", [
    {"conversation_id": "c1"}, {"num_turns": 1}, {"num_turns": False}, {"num_turns": None},
    {"usage": {"total_tokens": 1}}, {"usage": {"total_tokens": 0, "input_tokens": 1}},
    {"usage": {"total_tokens": 0, "cached_input_tokens": 1}},
    {"usage": {"total_tokens": False}}, {"usage": {}}, {"response": "some work"},
    {"error": 'invalid model selection (--model "another")'},
])
def test_error_result_without_proof_of_zero_work_does_not_settle(changes):
    stdout = _nd([{"event": "result", "result": {**RESULT_REFUSAL, **changes}}]).encode()
    assert invalid_model_before_work(_res(stdout=stdout), MODEL) is None


def _health_command(db: Path, stream: str) -> str:
    """The way on, from argv: the store this ask used and the stream id, each quoted for the platform shell."""
    selector = [f"--stream={stream}"] if stream.startswith("-") else ["--stream", stream]
    return format_shell_command(["peerhub", "--db", os.path.abspath(db), "diag", "health", *selector])


BACKGROUND = "the run requested a background task, which was denied; it ended without a result"


def _timed_out(db: Path, stream: str) -> dict:
    lost = FakeRuntimeTarget().script_deliver(("started", "exec-1"), ("timeout", "run timed out", None, BACKGROUND))
    return ask(db, "cc", "first task", stream_id=stream, request_id="R1", runtime=lost)


def _blocked_message(db: Path, stream: str) -> str:
    blocked = ask(db, "cc", "second task", stream_id=stream, request_id="R2", runtime=FakeRuntimeTarget())
    return blocked["error"]["message"]


def test_the_background_timeout_cause_is_stored_with_the_evidence_and_named_by_the_follow_up(tmp_path: Path):
    db = tmp_path / "core.db"
    assert _timed_out(db, "lane-bg")["status"] == "uncertain"
    with closing(sqlite3.connect(db)) as conn:
        stored = [json.loads(row[0]) for row in conn.execute("SELECT detail FROM bridge_evidence WHERE kind='no_terminal'")]
    assert [detail.get("error") for detail in stored] == [BACKGROUND]  # written with no_terminal, not only returned
    assert BACKGROUND in _blocked_message(db, "lane-bg")


def _forge_stored_evidence(db: Path, statement: str) -> None:
    """Rewrite stored evidence the way an older release or a damaged store would have left it (the trigger blocks UPDATE)."""
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DROP TRIGGER bridge_evidence_no_update")
        conn.execute(statement)


def _forge_stored_evidence_rows(db: Path, detail: str) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DROP TRIGGER IF EXISTS bridge_evidence_no_update")
        conn.execute("UPDATE bridge_evidence SET detail=? WHERE kind IN ('no_terminal','runtime_timeout')", (detail,))


def test_a_record_stored_before_the_cause_had_its_own_field_still_names_it(tmp_path: Path):
    db = tmp_path / "core.db"
    _timed_out(db, "lane-old")
    _forge_stored_evidence(db, "UPDATE bridge_evidence SET detail=json_remove(detail, '$.error') WHERE kind='no_terminal'")
    assert BACKGROUND in _blocked_message(db, "lane-old")  # read from the earlier runtime_timeout payload


def test_unreadable_evidence_detail_never_breaks_the_blocked_receipt(tmp_path: Path):
    from peerhub.extensions.ask import _blocked_receipt  # pyright: ignore[reportPrivateUsage]
    from peerhub.extensions.bridge_ledger import CycleResult

    db = tmp_path / "core.db"
    first = _timed_out(db, "lane-bad")
    blocked = CycleResult("uncertain", first["record_id"], first["delivery_id"], "STARTED")
    for damaged in ("{not json", "[1, 2]", "null", ""):
        _forge_stored_evidence_rows(db, damaged)
        message = _blocked_receipt(db, "lane-bad", blocked)["error"]["message"]
        assert "no_terminal" in message and _health_command(db, "lane-bad") in message


def test_one_cause_length_bounds_the_receipt_and_the_batch_row(tmp_path: Path):
    from peerhub.core import text
    from peerhub.extensions import batch

    assert batch.CAUSE_CHARS == text.CAUSE_CHARS
    long = "line one\n\x1b[31m  line two " + "x" * 500
    shown = text.one_line_cause(long)
    assert len(shown) == text.CAUSE_CHARS and shown.endswith("...") and "\n" not in shown and "\x1b" not in shown
    assert batch._cause({"error": {"message": long}}) == shown  # pyright: ignore[reportPrivateUsage]
    db = tmp_path / "core.db"
    ask(db, "cc", "first task", stream_id="lane-long", request_id="R1",
        runtime=FakeRuntimeTarget().script_deliver(("started", "exec-1"), ("timeout", "run timed out", None, long)))
    assert f": {shown}. Nothing was stored" in _blocked_message(db, "lane-long")


@pytest.mark.parametrize("stream", ["lane 09'01", "-lane-dash"])
def test_the_health_command_quotes_the_stream_and_names_the_store(tmp_path: Path, stream):
    db = tmp_path / "with space" / "core.db"
    db.parent.mkdir()
    _timed_out(db, stream)
    message = _blocked_message(db, stream)
    command = _health_command(db, stream)
    assert command in message and os.path.abspath(db) in command and "--db" in command
    assert command != f"peerhub --db {os.path.abspath(db)} diag health --stream {stream}"  # quoted, not pasted
    assert (f"--stream={stream}" in command) == stream.startswith("-")  # a leading dash cannot be read as an option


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
    assert _health_command(db, "lane-0901") in message and "new, unique --stream" in message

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
