"""Stage 1: reported usage and explicit, compact catch-up prompts."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.cli.ask_cmd import _outcome_facts
from peerhub.extensions.ask import _mark_empty_denial
from peerhub.extensions.adapters import CliRuntimeTarget, cli_runtime
from peerhub.extensions.adapters.common import render_prompt
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.adapters.telemetry import parse_provider_usage
from peerhub.extensions.usage_normalization import unknown_usage
from peerhub.extensions.catchup import ProjectedRecords

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("kind", "events", "denied"), [
    ("cc", [{"type": "result", "is_error": False, "result": "answer",
             "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "git status"}}]}],
     ["Bash: git status"]),
    ("cx", [{"type": "item.completed", "item": {"type": "command_execution", "status": "failed",
                                              "command": "git status", "aggregated_output": "exec command rejected: blocked by policy"}},
            {"type": "item.completed", "item": {"type": "command_execution", "status": "failed",
                                              "command": "rg pattern", "aggregated_output": "permission denied"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
            {"type": "turn.completed"}], ["command_execution: git status"]),
], ids=["cc", "cx"])
def test_denial_preserves_a_completed_answer(kind, events, denied, monkeypatch):
    stdout = "".join(json.dumps(event) + "\n" for event in events).encode()
    result = ProcessResult(123, 0, stdout, b"", False, False, 0.1, stdin_state="complete")

    def worker(*args, on_stdout, **kwargs):
        on_stdout(stdout)
        return SimpleNamespace(pid=123, start=lambda **kwargs: None,
                               cancel_launch=lambda: None, wait=lambda: result)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", worker)
    # Bypass capture setup in this transport-only test.
    monkeypatch.setattr(SPECS[kind], "launch_settings", lambda **kwargs: None)
    monkeypatch.setattr(SPECS[kind], "prepare_instruction_capture", lambda *args, **kwargs: None)
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"])
    event, payload = list(adapter.deliver("session", SimpleNamespace(body="question"), []))[-1]
    receipt = {**payload, "status": "delivered", "certainty": "TERMINAL"}
    _mark_empty_denial(receipt, kind, kind)
    assert event == "terminal" and receipt["response"] == "answer"
    assert receipt["denied_actions"] == denied
    assert _outcome_facts(receipt, None) == {"class": "ok"}

SAMPLES = [
    ("cc", '{"type":"system","subtype":"init"}\n'
     '{"type":"result","is_error":false,"result":"OK","usage":{"input_tokens":10,'
     '"cache_read_input_tokens":20514,"cache_creation_input_tokens":9576,"output_tokens":85}}\n',
     {"input_tokens": 30100, "cached_input_tokens": 20514, "cache_write_tokens": 9576, "output_tokens": 85}),
    ("cx", '{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}\n'
     '{"type":"turn.completed","usage":{"input_tokens":18351,"cached_input_tokens":18176,'
     '"cache_write_input_tokens":0,"output_tokens":10,"reasoning_output_tokens":0}}\n',
     {"input_tokens": 18351, "cached_input_tokens": 18176, "cache_write_tokens": 0, "output_tokens": 10}),
    ("ag", '{"response":"OK","usage":{"input_tokens":11632,"output_tokens":2,"thinking_tokens":0,'
     '"cache_read_tokens":0,"total_tokens":11634}}',
     {"input_tokens": 11632, "cached_input_tokens": 0, "output_tokens": 2}),
]


@pytest.mark.parametrize("kind,stdout,expected", SAMPLES)
def test_literal_usage_is_normalized_and_carried_in_terminal(kind, stdout, expected, monkeypatch):
    assert SPECS[kind].parse_usage(stdout) == expected
    result = ProcessResult(123, 0, stdout.encode(), b"", False, False, 0.1,
                           stdin_state="none" if kind == "ag" else "complete", stdin_bytes_written=0 if kind == "ag" else 8)
    runner = Mock(spec=cli_runtime.BoundedProcess, pid=123, job_name="fixture")
    runner.wait.return_value = result
    monkeypatch.setattr(cli_runtime, "BoundedProcess", Mock(return_value=runner))
    scratch = Mock(path=Path(__file__).resolve().parents[4] / "peerhub-ask-test")
    monkeypatch.setattr(cli_runtime, "allocate_ask_scratch", Mock(return_value=scratch))
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"], writable=(kind == "ag"))
    events = list(adapter.deliver("session", SimpleNamespace(body="question"), []))
    assert events[-1][0] == "terminal"
    assert events[-1][1]["response"] == "OK"
    assert events[-1][1]["usage"] == expected
    assert events[-1][1]["provider_telemetry"] == parse_provider_usage(kind, stdout)


def test_truncated_output_marks_provider_telemetry_unknown(monkeypatch):
    stdout = (Path(__file__).parents[1] / "fixtures" / "telemetry" / "cc-stream-real-2026-11-14.ndjson").read_bytes()
    assert "context" in parse_provider_usage("cc", stdout.decode("utf-8"))  # complete, this stream gives a context reading
    result = ProcessResult(123, 0, stdout, b"", False, False, 0.1,
                           stdin_state="complete", stdin_bytes_written=8)
    process = SimpleNamespace(pid=123, start=lambda *, suspended=False: None, cancel_launch=lambda: None, wait=lambda: result)

    class TruncatedParser:
        truncated = True
        answer_loss = False
        turn_attribution_lost = False
        parser_failed = False
        has_tool_calls = False
        background_task = False
        has_success = True
        refusal_evidence_incomplete = False
        oversized_count = 0
        refusal_event = None
        cc_results: list[dict[str, object]] = []
        unknown_event_types: list[str] = []

        def __init__(self, *args: object, **kwargs: object) -> None: pass
        def feed(self, chunk: bytes) -> None: pass
        def close(self) -> None: pass
        def parse(self) -> str: return "OK"
        def cc_answering_model(self) -> str | None: return None
        def parse_usage(self) -> dict[str, int] | None: return None
        def parse_session_id(self) -> str | None: return None
        def terminal_limit_evidence(self) -> dict[str, object] | None: return None

    monkeypatch.setattr(cli_runtime, "IncrementalEventParser", TruncatedParser)
    monkeypatch.setattr(cli_runtime, "BoundedProcess", lambda *a, **kw: process)
    adapter = CliRuntimeTarget("cc", Path(__file__).parent, command=["fake.exe"])
    events = list(adapter.deliver("session", SimpleNamespace(body="question"), []))
    assert events[-1][0] == "terminal"
    assert events[-1][1]["provider_telemetry"] == unknown_usage("output_incomplete")  # no usage and no context (#376 P2)


@pytest.mark.parametrize("kind", ["cc", "cx", "ag"])
@pytest.mark.parametrize("stdout", ["", "not JSON", "[]", '{}', '{"usage":{}}'])
def test_absent_usage_is_unknown(kind, stdout):
    assert SPECS[kind].parse_usage(stdout) is None


@pytest.mark.parametrize("kind,stdout,expected", [
    ("cc", '{"type":"result","usage":{"input_tokens":10,"output_tokens":0}}', {"output_tokens": 0}),
    ("cc", '{"type":"result","usage":{"cache_read_input_tokens":0}}', {"cached_input_tokens": 0}),
    ("cx", '{"type":"turn.completed","usage":{"input_tokens":20}}', {"input_tokens": 20}),
    ("ag", '{"usage":{"output_tokens":0}}', {"output_tokens": 0}),
    ("ag", '{"usage":{"input_tokens":null,"cache_read_tokens":false,"output_tokens":-1}}', None),
    ("cx", '{"type":"turn.completed","usage":{"output_tokens":"10"}}', None),
    ("cc", '{"type":"assistant","usage":{"input_tokens":10}}', None),
    ("cx", '{"type":"item.completed","usage":{"input_tokens":10}}', None),
])
def test_partial_usage_omits_unknown_counters(kind, stdout, expected):
    assert SPECS[kind].parse_usage(stdout) == expected


@pytest.mark.parametrize("truncated,omitted", [(True, 3), (False, 3)])
def test_catch_up_prompt_has_one_boundary_then_position_and_role_then_current_ask(truncated, omitted):
    history = ProjectedRecords([
        SimpleNamespace(position=4, record_id="r4", author_peer_id="user", kind="prompt", body="old question"),
        SimpleNamespace(position=5, record_id="r5", author_peer_id="cx", kind="response", body={"fact": "known"}),
    ])
    history.boundary = {"truncated": truncated, "omitted_count": omitted, "omitted_through_position": 3}
    prompt = render_prompt(SimpleNamespace(body="current question"), history)
    assert prompt == ('Use the stream context below for the final request.\n\n'
                      '[context truncated: 3 earlier records omitted through position 3]\n\n'
                      '[4 prompt] old question\n\n'
                      '[5 response] {"fact": "known"}\n\ncurrent question')
    assert prompt.count("[context truncated:") == 1


def test_empty_truncated_history_still_reports_boundary():
    history = ProjectedRecords()
    history.boundary = {"truncated": True, "omitted_count": 2, "omitted_through_position": 2}
    assert render_prompt(SimpleNamespace(body="now"), history) == (
        "Use the stream context below for the final request.\n\n"
        "[context truncated: 2 earlier records omitted through position 2]\n\nnow")


@pytest.mark.parametrize("boundary", [None, {"truncated": False, "omitted_count": 0}])
def test_complete_history_has_no_boundary_note(boundary):
    history = ProjectedRecords([
        SimpleNamespace(position=1, record_id="r1", author_peer_id="user", kind="prompt", body="earlier"),
    ])
    history.boundary = boundary
    assert render_prompt(SimpleNamespace(body="now"), history) == (
        "Use the stream context below for the final request.\n\n"
        "[1 prompt] earlier\n\nnow")
    assert render_prompt(SimpleNamespace(body="now"), []) == "now"
