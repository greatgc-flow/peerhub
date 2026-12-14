"""#979: native structured output for vote and review verdicts, with text parsing as the fallback."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import SPECS, CliRuntimeTarget, cli_runtime, process, profiles
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.adapters.structured import VERDICT_SCHEMA, VERDICT_SCHEMA_JSON, verdict_frame
from peerhub.extensions.batch import parse_review_receipt

WORKSPACE = Path(__file__).parent
VERDICT = {"verdict": "OBJECT", "score": 40, "report": "SAFETY: the guard is missing.\r\n"}
FRAME = "VERDICT: OBJECT\nSCORE: 40/100\nREPORT\nSAFETY: the guard is missing.\nEND REPORT"
TEXT_FRAME = "VERDICT: AGREE\nSCORE: 90/100\nREPORT\nfine\nEND REPORT"


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)


def test_schema_is_strict_and_small():
    assert VERDICT_SCHEMA["required"] == ["verdict", "score", "report"] and VERDICT_SCHEMA["additionalProperties"] is False
    assert json.loads(VERDICT_SCHEMA_JSON) == VERDICT_SCHEMA


@pytest.mark.parametrize("task_class,kept", [("vote", True), ("review", True), ("lookup", False), (None, False)])
def test_option_applies_to_vote_and_review_only(task_class, kept):
    for kind in ("cc", "cx"):
        options = SPECS[kind].applicable_options(frozenset({"structured_output"}), writable=False, task_class=task_class)
        assert ("structured_output" in options) is kept
    assert AgSpec.structured_option is None


def test_argv_is_pinned(tmp_path):
    schema = tmp_path / "verdict.schema.json"
    cc = SPECS["cc"].argv(None, None, "p")
    assert SPECS["cc"].structured_turn(cc, schema) == [*cc, "--json-schema", VERDICT_SCHEMA_JSON]
    for session in (None, "thread"):
        cx = SPECS["cx"].argv(None, None, "p", vendor_session_id=session)
        turn = SPECS["cx"].structured_turn(cx, schema)
        assert turn == [*cx[:-2], "--output-schema", str(schema), "--json", "-"] and "review" not in turn


def test_frame_accepts_only_the_schema_shape():
    assert verdict_frame(VERDICT) == FRAME and parse_review_receipt(FRAME) == ("OBJECT", 40, "SAFETY: the guard is missing.", True)
    for bad in (None, "text", [], {**VERDICT, "extra": 1}, {**VERDICT, "verdict": "agree"}, {**VERDICT, "score": 101},
                {**VERDICT, "score": True}, {**VERDICT, "score": 4.0}, {**VERDICT, "report": " \n"}):
        assert verdict_frame(bad) is None


def test_structured_replies_are_read_per_cli():
    cc_out = json.dumps({"type": "result", "subtype": "success", "result": "done", "structured_output": VERDICT})
    assert SPECS["cc"].structured_reply(cc_out + "\n", "done") == VERDICT
    assert SPECS["cc"].structured_reply('{"type":"result","result":"x"}\n', "x") is None
    assert SPECS["cx"].structured_reply("", json.dumps(VERDICT)) == VERDICT
    assert SPECS["cx"].structured_reply("", TEXT_FRAME) is None


def _cc(result: str, structured: object | None = None) -> str:
    event = {"type": "result", "subtype": "success", "is_error": False, "result": result, "session_id": "s"}
    if structured is not None:
        event["structured_output"] = structured
    return json.dumps(event) + "\n"


def _cx(text: str) -> str:
    return ('{"type":"thread.started","thread_id":"t"}\n'
            + json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}) + "\n"
            + '{"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":1}}\n')


@pytest.mark.parametrize("kind,stdout,task_class,expected,source", [
    ("cc", _cc("summary", VERDICT), "vote", FRAME, "structured"),
    ("cx", _cx(json.dumps(VERDICT)), "review", FRAME, "structured"),
    ("cc", _cc(TEXT_FRAME), "review", TEXT_FRAME, "text"),  # no structured result: the text parser decides
    ("cx", _cx(TEXT_FRAME), "vote", TEXT_FRAME, "text"),
    ("cx", _cx(json.dumps(VERDICT)), "lookup", json.dumps(VERDICT), None),  # other classes are unchanged
])
def test_runtime_prefers_structured_result_and_falls_back(monkeypatch, kind, stdout, task_class, expected, source):
    monkeypatch.setattr(profiles, "read_launch_probe_results",
                        lambda: {kind: {"structured_output": {"status": "PASS", "evidence": "verified"}}})
    launches = []

    def process(argv, **kwargs):
        launches.append(argv)
        if "--output-schema" in argv:
            schema = Path(argv[argv.index("--output-schema") + 1])
            assert json.loads(schema.read_text(encoding="utf-8")) == VERDICT_SCHEMA
        result = ProcessResult(123, 0, stdout.encode(), b"", False, False, 0.1,
                               stdin_state="complete", stdin_bytes_written=len(kwargs["stdin"]))
        return SimpleNamespace(pid=123, start=lambda **_: None, cancel_launch=lambda: None, wait=lambda: result)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    runtime = CliRuntimeTarget(kind, WORKSPACE, task_class=task_class, command=["fake.exe"])
    events = list(runtime.deliver(runtime.create_session(), SimpleNamespace(body="question", stream_id="s"), []))
    assert events[-1][0] == "terminal" and events[-1][1]["response"] == expected
    flag = {"cc": "--json-schema", "cx": "--output-schema"}[kind]
    assert (flag in launches[0]) is (source is not None)
    notes = [e.get("source") for e in runtime.evidence if e["event"] == "structured_verdict"]
    assert notes == ([source] if source else [])


@pytest.mark.parametrize("launcher", ["claude.cmd", "claude.exe"])
def test_cc_structured_windows_command(monkeypatch, launcher):
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="win32"))
    spec = SPECS["cc"]
    base = [rf"C:\Program Files\Claude\{launcher}", *spec.argv(None, None, "question")]
    argv = spec.structured_turn(base, Path("unused.schema.json"))
    assert argv == [*base, "--json-schema", VERDICT_SCHEMA_JSON]
    process.check_argv(argv)
    assert subprocess.list2cmdline(argv) == (
        subprocess.list2cmdline(base) + " --json-schema " + VERDICT_SCHEMA_JSON.replace('"', r'\"')
    )


def test_cmd_wrapper_rejects_other_quoted_arguments(monkeypatch):
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="win32"))
    for argv in (
        ["claude.cmd", "--json-schema", '{"type":"string"}'],
        ["claude.cmd", "--other", VERDICT_SCHEMA_JSON],
        ["claude.cmd", 'extra"arg', "--json-schema", VERDICT_SCHEMA_JSON],
        ["claude.cmd", "--json-schema", VERDICT_SCHEMA_JSON + "&"],
        ["codex.cmd", "--json-schema", VERDICT_SCHEMA_JSON],
    ):
        with pytest.raises(ValueError, match="unsafe for a .cmd wrapper"):
            process.check_argv(argv)
