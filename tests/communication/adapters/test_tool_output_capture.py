"""Replay offline cx capture through the provider adapter and ask CLI."""
from __future__ import annotations

import json
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from peerhub.cli.app import main
from peerhub.cli.ask_capture_hint import incomplete_hint
from peerhub.extensions import ask as ask_module
from peerhub.extensions.adapters import cli_runtime
from peerhub.extensions.adapters.event_parser import parse_provider_events
from peerhub.extensions.adapters.registry import CX_SPEC
from tests.communication.helpers import drain_stdin
from tests.communication.test_reply_past_cap import _item

pytestmark = pytest.mark.platform_sensitive


def _line(event: dict) -> bytes:
    return json.dumps(event, separators=(",", ":")).encode("utf-8") + b"\n"


def cx_records(tool_count: int, commentary_count: int, *, final: bytes = b"OK") -> Iterable[bytes]:
    yield _line({"type": "thread.started", "thread_id": "t"})
    yield _line({"type": "turn.started"})
    for index in range(tool_count):
        yield _line(_item(f"c{index}", "command_execution", aggregated_output="o" * (16 * 1024)))
    for index in range(commentary_count):
        yield _line(_item(f"p{index}", "agent_message", text=f"step {index}", phase="commentary"))
    yield _line(_item("final", "agent_message", text=final.decode("utf-8"), phase="final"))
    yield _line({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})


@dataclass(frozen=True, slots=True)
class CliCapture:
    rc: int
    stdout: bytes
    stderr: bytes


class CaptureHarness:
    def __init__(self, workspace, records, monkeypatch, capsysbinary, *, max_bytes=1_048_576):
        self.workspace = workspace
        self.capture = capsysbinary
        self.provider_starts = 0
        self.terminal: dict = {}
        (workspace / "events.jsonl").write_bytes(b"".join(records))
        script = drain_stdin(
            "from pathlib import Path\n"
            "with Path('events.jsonl').open('rb') as events:\n"
            "    for line in events:\n"
            "        sys.stdout.buffer.write(line)\n"
        )
        self.target = cli_runtime.CliRuntimeTarget(
            "cx", workspace, command=[sys.executable, "-c", script], timeout_s=30,
            max_bytes=max_bytes, writable=True,
        )
        deliver = self.target.deliver

        class CountedTurn(cli_runtime.BoundedProcess):
            def start(turn, *, suspended=False):
                super().start(suspended=suspended)
                self.provider_starts += 1

        def capture_terminal(*args, **kwargs):
            for event in deliver(*args, **kwargs):
                if event[0] == "terminal":
                    self.terminal = event[1]
                yield event

        monkeypatch.setattr(cli_runtime, "BoundedProcess", CountedTurn)
        monkeypatch.setattr(self.target, "deliver", capture_terminal)
        monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *a, **kw: self.target)
        # The detached reaper can still be reading the database at fixture teardown on Windows.
        monkeypatch.setattr("peerhub.extensions.bridge_delivery.arm_ask_reaper", lambda *_: None)
        monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)

    def deliver(self) -> dict:
        record = SimpleNamespace(body="work", stream_id="s")
        for _ in self.target.deliver("capture-control", record, []):
            pass
        return self.terminal

    def ask(self, request_id: str, *, mode: str = "--json", extra: tuple[str, ...] = ()) -> CliCapture:
        rc = main([
            "--db", str(self.workspace / "core.db"), "ask", "cx", "work", "--writable",
            "--workspace", str(self.workspace), "--stream", "s", "--request-id", request_id,
            *([mode] if mode else []), *extra,
        ])
        output = self.capture.readouterr()
        return CliCapture(rc, output.out, output.err)


def test_incomplete_hint_report_only(tmp_path, monkeypatch, capsysbinary):
    *events, completed = cx_records(0, 0)
    events.append(_line(_item("open", "agent_message", "item.started", text="unfinished", phase="final")))
    harness = CaptureHarness(tmp_path, [*events, completed], monkeypatch, capsysbinary)
    terminal = harness.deliver()
    assert terminal["reply_complete"] is False
    assert "output_truncated" not in terminal and "oversized_event_count" not in terminal

    starts_before_ask = harness.provider_starts
    compact = harness.ask("r", mode="--quiet")
    assert compact.rc == 1
    assert b"cause=reply_incomplete" in compact.stdout
    assert harness.provider_starts - starts_before_ask == 1

    # I00 connects this helper and the structured resume_report_only action to ask.
    hint = incomplete_hint("cx", "s")
    assert "'cx'" in hint and "same stream 's'" in hint
    assert "new request ID" in hint and "report-only" in hint


def test_replay_after_capture(tmp_path, monkeypatch, capsysbinary):
    harness = CaptureHarness(tmp_path, cx_records(80, 64), monkeypatch, capsysbinary)
    first = harness.ask("r")
    assert first.rc == 0
    assert harness.terminal["response"] == "OK"
    assert harness.terminal["reply_complete"] is True
    assert harness.terminal["output_truncated"] is True
    assert "oversized_event_count" not in harness.terminal

    replay = harness.ask("r")
    assert replay.rc == 0
    original, repeated = json.loads(first.stdout), json.loads(replay.stdout)
    assert original["response_record_id"]
    for result in (original, repeated):
        assert result["response"] == "OK" and result["reply_complete"] is True
        assert "reply_issue" not in result
        assert result["response_record_id"] == original["response_record_id"]
    assert harness.provider_starts == 1


@pytest.mark.parametrize("item_type", ["command_execution", "sub_agent_activity"])
@pytest.mark.parametrize(("case", "status", "complete", "response"), [
    ("unphased-around", "delivered", True, "Draft\nOK"),
    ("finals-around", "delivered", True, "Draft\nOK"),
    ("late", "delivered", True, "OK"),
    ("open", "delivered", True, "OK"),
    ("after-turn-close", "uncertain", None, None),
    ("two-turns", "delivered", False, None),
    ("conflicting-thread", "uncertain", None, None),
    ("blank-final", "delivered", True, " \t"),
    ("tool-only", "delivered", True, ""),
])
def test_cx_tool_item_reply_parity(tmp_path, monkeypatch, capsysbinary, item_type, case, status, complete, response):
    thread, turn, final, completed = cx_records(0, 0)
    start = _line(_item("tool", item_type, "item.started", status="in_progress"))
    end = _line(_item("tool", item_type, status="completed", exit_code=0))
    draft = _line(_item("draft", "agent_message", text="Draft"))
    answer = _line(_item("answer", "agent_message", text="OK"))
    early_final = _line(_item("draft", "agent_message", text="Draft", phase="final_answer"))
    blank = _line(_item("blank", "agent_message", text=" \t", phase="final_answer"))
    events = {
        "unphased-around": [draft, start, end, answer, completed],
        "finals-around": [early_final, start, end, final, completed],
        "late": [final, start, end, completed],
        "open": [start, final, completed],
        "after-turn-close": [final, completed, start, end],
        "two-turns": [start, end, final, completed, turn, answer, completed],
        "conflicting-thread": [start, end, final, _line({"type": "turn.completed", "thread_id": "other"})],
        "blank-final": [start, end, answer, blank, completed],
        "tool-only": [start, end, completed],
    }[case]
    harness = CaptureHarness(tmp_path, [thread, turn, *events], monkeypatch, capsysbinary)
    output = harness.ask("r")
    result = json.loads(output.stdout)
    if item_type == "sub_agent_activity" and case in {"blank-final", "tool-only"}:
        complete, response = False, None
        assert result.get("reply_issue") == "unsupported_event"
        assert result["unknown_event_types"] == ["item:sub_agent_activity"]
    assert (result["status"], result.get("reply_complete"), result.get("response")) == (status, complete, response)
    assert output.rc == (0 if complete else 1)


@pytest.mark.parametrize(("case", "name", "complete", "tool_calls", "refusal_gap"), [
    ("before", "item:sub_agent_activity", True, True, True),
    ("unphased", "item:sub_agent_activity", True, True, True),
    ("lifecycle", "item:sub_agent_activity", True, True, True),
    ("unknown-event", "future.event", False, False, True),
    ("unknown-phase", "phase:future", False, False, False),
    ("unknown-text", "item:future_item", False, True, False),
])
def test_cx_sub_agent_activity_reply_proof(tmp_path, monkeypatch, capsysbinary, case, name, complete, tool_calls, refusal_gap):
    thread, turn, final, completed = cx_records(0, 0)
    activity = _line(_item("sub", "sub_agent_activity"))
    start = _line(_item("sub", "sub_agent_activity", "item.started"))
    middle = {
        "before": [activity, final],
        "unphased": [activity, _line(_item("final", "agent_message", text="OK"))],
        "lifecycle": [start, _line(_item("sub", "sub_agent_activity", "item.updated")), activity, final],
        "unknown-event": [_line({"type": "future.event"}), final],
        "unknown-phase": [_line(_item("m", "agent_message", text="maybe part of the reply", phase="future")), final],
        "unknown-text": [_line(_item("m", "future_item", text="maybe part of the reply")), final],
    }[case]
    records = [thread, turn, *middle, completed]
    harness = CaptureHarness(tmp_path, records, monkeypatch, capsysbinary)
    first, replay = harness.ask("r"), harness.ask("r")
    original, repeated = json.loads(first.stdout), json.loads(replay.stdout)
    assert original["status"] == "delivered" and repeated["status"] == "recovered_terminal"
    for output, result in ((first, original), (replay, repeated)):
        assert output.rc == (0 if complete else 1)
        assert result["reply_complete"] is complete
        assert result["unknown_event_types"] == [name]
        assert result["response"] == ("OK" if complete else None)
        if complete:
            assert "reply_issue" not in result
            assert original["response_record_id"]
            assert result["response_record_id"] == original["response_record_id"]
        else:
            assert result["reply_issue"] == "unsupported_event"
            assert result["next_action"] == "resume_report_only"
    assert harness.provider_starts == 1
    assert main(["--db", str(tmp_path / "core.db"), "monitor", "open", original["record_id"], "--json"]) == 0
    assert json.loads(capsysbinary.readouterr().out)["unknown_event_types"] == [name]

    parser = parse_provider_events(CX_SPEC, b"".join(records))
    assert parser.has_tool_calls is tool_calls
    assert parser.refusal_evidence_incomplete is refusal_gap


@pytest.mark.parametrize(("prefix", "event", "issue", "names"), [
    (b"", _item("final", "agent_message", text="OK", phase="commentary"), "commentary_only", []),
    (b"wrapper\n", None, "non_json_output", []),
    (b"Acc\xe8s refus\xe9\n", None, "non_json_output", []),
    (b"\xef\xbb\xbf{}\n", None, "non_json_output", []),
    (b'{"type":\n', None, "invalid_record", []),
    (b"", _item("extra", "hook"), "unsupported_event", ["item:hook"]),
    (b"", _item("extra", "agent_message", text="", phase="new_phase"), "unsupported_event", ["phase:new_phase"]),
])
@pytest.mark.parametrize("mode", ["", "--verbose", "--quiet", "--json", "--final-only", "--receipt-only"])
def test_incomplete_capture_explains_fresh_and_same_id_replay(tmp_path, monkeypatch, capsysbinary, prefix, event, issue, names, mode):
    thread, turn, final, completed = cx_records(0, 0)
    middle = [_line(event)] if event else []
    no_text = issue == "commentary_only"
    harness = CaptureHarness(tmp_path, [prefix, thread, turn, *middle, *([] if no_text else [final]), completed],
                             monkeypatch, capsysbinary)
    finding = b"No reply text was found." if no_text else b"Reply text was found and withheld."
    wrapper = issue == "non_json_output"
    action = "fix_stdout_wrapper" if wrapper else "resume_report_only"
    first_step = b"fix the stdout wrapper" if wrapper else b"report-only"
    for result in (harness.ask("r", mode=mode), harness.ask("r", mode=mode)):
        assert result.rc == 1 and b"\nOK\n" not in result.stdout and b'"OK"' not in result.stdout
        if mode in ("--json", "--final-only"):
            payload = json.loads(result.stdout)
            assert payload["response"] is None and payload["response_output_cause"] == "reply_incomplete"
            assert payload["reply_issue"] == issue
            assert payload["next_action"] == action
            assert payload.get("unknown_event_types", []) == names
            assert finding in payload["response_output_error"].encode()
            assert payload.get("class", payload["status"]) == "response_output_failed"
        elif mode == "--receipt-only":
            row = json.loads(result.stdout)["rows"][0]
            assert row["reply_issue"] == issue and row["evidence_ref"].startswith("rec-")
            assert row["next_action"] == action
            assert not {"message", "unknown_event_types", "response_output_error"}.intersection(row)
        else:
            assert finding in result.stderr
            assert all(name.encode() in result.stderr for name in names)
            if mode != "--verbose":
                assert f"reply_issue={issue}".encode() in result.stdout
            if mode == "--quiet":
                assert b"chars=0" in result.stdout
                guidance = result.stdout.split(b" next=", 1)[1]
            else:
                guidance, = [line for line in result.stderr.splitlines() if line.startswith(b"next: ")]
            assert first_step in guidance.lower()
            assert b"peerhub explain reply_incomplete" in guidance
            if wrapper:
                assert b"report-only" not in guidance
    assert harness.provider_starts == 1


def test_incomplete_capture_does_not_overwrite_response_file(tmp_path, monkeypatch, capsysbinary):
    harness = CaptureHarness(tmp_path, [b"wrapper\n", *cx_records(0, 0)], monkeypatch, capsysbinary)
    destination = tmp_path / "reply.txt"
    destination.write_bytes(b"previous")
    for _ in range(2):
        result = harness.ask("r", mode="--json", extra=("--response-out", str(destination)))
        assert result.rc == 1 and destination.read_bytes() == b"previous"
        assert json.loads(result.stdout)["reply_issue"] == "non_json_output"
    assert harness.provider_starts == 1


def test_incomplete_receipt_preserves_diagnosis_in_size_fallback():
    from peerhub.cli.ask_receipts import _receipt_bytes

    prompt = "rec-123456abcdef"
    result = dict(
        status="delivered", certainty="TERMINAL", record_id=prompt, requested_record_id=prompt, reply_complete=False,
        stream_id="s" * 2000, answering_model="m" * 2000, next_action="resume_report_only",
        reply_issue="open_reply_item", response_output_cause="reply_incomplete",
        response_output_error="A reply item started and did not complete.", unknown_event_types=["future.event"],
    )
    encoded = _receipt_bytes(SimpleNamespace(task_class="review", expect_paths=[]), result)
    assert len(encoded) <= 1000
    row = json.loads(encoded)["rows"][0]
    assert row["reply_issue"] == "open_reply_item"
    assert row["evidence_ref"] == prompt and row["next_action"] == "resume_report_only"
    assert "message" not in row and "unknown_event_types" not in row


@pytest.mark.parametrize("model_size", [0, 2000])
def test_incomplete_receipt_preserves_bypass_warning_in_size_fallback(model_size):
    from peerhub.cli.ask_receipts import _receipt_bytes

    prompt = "rec-123456abcdef"
    first, second = ("check " + arg * 600 for arg in ("x", "y"))
    result = dict(
        status="delivered", certainty="TERMINAL", record_id=prompt, requested_record_id=prompt, reply_complete=False,
        reply_issue="detail_unavailable", response_output_cause="reply_incomplete",
        answering_model="m" * model_size,
        ag_sandbox_bypass=[first, second], ag_bypass_check={"status": "verified"},
    )
    encoded = _receipt_bytes(SimpleNamespace(task_class="review", expect_paths=[]), result)
    assert len(encoded) <= 1000
    row, = json.loads(encoded)["rows"]
    assert row["reply_issue"] == "detail_unavailable" and row["evidence_ref"] == prompt
    assert row["next_action"] == "resume_report_only"
    assert row["ag_sandbox_bypass"] == [first]
    assert row["ag_bypass_check"] == "verified"
