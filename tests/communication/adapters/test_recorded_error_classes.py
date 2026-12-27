"""2026-12-02: every error class the shared store recorded, fed (sanitised, neutral) through the adapter path.

A refusal before any work settles as NOT_EXECUTED with a precise reason; a transport break or a content stop carries
its cause instead of "unparseable <peer> output"; a prespawn probe failure names the cause and the way out.
Texts are the recorded provider texts with paths, ids and account names replaced.
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.cli.ask_cmd import _outcome_facts
from peerhub.extensions import batch
from peerhub.extensions.adapters import CliRuntimeTarget, SPECS, ag, ag_transport, common, process
from peerhub.extensions.adapters.common import classify_refusal_text
from peerhub.extensions.adapters.process import decode_stderr
from peerhub.extensions.ask import ask
from peerhub.extensions.quota_refusal import record_refusal, reset_in_seconds
from peerhub.extensions.runtime_contract import RuntimeTargetError
from tests.communication.adapters.test_ag_stdin_stream import (CID, QUOTA_AFTER_TOOL, QUOTA_STOP, REAL_DETECT, Kit, Probes,
                                                                STDERR_3P_5H, _events, _nd, _quota_in_step_only, _with_status)
from tests.communication.test_provider_refusal import AG_QUOTA_EXIT_3_OUTPUT as Q_STDERR
from tests.communication.bridge_helpers import bseed
from tests.communication.harness.bridge import BridgeHarness
from tests.communication.helpers import STDIN_DRAIN, git_worktree

PY = sys.executable


@pytest.fixture(autouse=True)
def _real_detection(monkeypatch):
    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_DETECT)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 1.0)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # replayed fakes are not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission


def _jsonl(*events: dict) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


def _provider_script(stdout: str, stderr: str | bytes, exit_code: int) -> str:
    out, err = stdout.encode("utf-8"), stderr.encode("utf-8") if isinstance(stderr, str) else stderr
    return STDIN_DRAIN + f"sys.stdout.buffer.write({out!r})\nsys.stderr.buffer.write({err!r})\nsys.exit({exit_code})\n"


def _cli(root: Path, kind: str, stdout: str, stderr: str | bytes = "", exit_code: int = 1) -> CliRuntimeTarget:
    root.mkdir(parents=True, exist_ok=True)
    (root / "provider.py").write_text(_provider_script(stdout, stderr, exit_code), encoding="utf-8", newline="\n")
    return CliRuntimeTarget(kind, root, command=[PY, str(root / "provider.py")], timeout_s=15, writable=False)


def _replay_exit(kind: str, stdout: str, stderr: str = "", *, max_bytes: int = 1_000_000):
    target = CliRuntimeTarget(kind, Path(__file__).parent, command=[PY, "-c", _provider_script(stdout, stderr, 1)],
                              timeout_s=15, max_bytes=max_bytes, writable=False)
    return target.deliver(target.create_session(), SimpleNamespace(body="question"), [])


def _cycle(tmp_path: Path, target):
    harness = BridgeHarness(tmp_path / "ws")
    bseed(harness)
    result = harness.delivery_cycle("b", "s", target)
    return result, result.detail or {}


def _error(detail: dict) -> str:
    return str(detail.get("error", ""))


# ---- recorded texts ---------------------------------------------------------------------------------------------
CX_BREAK = ("stream disconnected before completion: An error occurred while processing your request. You can retry your "
            "request, or contact us through our help center at help.openai.com if the error persists.")
CX_RECONNECT = f"Reconnecting... 2/5 ({CX_BREAK})"
CX_CAPACITY = "Reconnecting... 3/5 (Selected model is at capacity. Please try a different model.)"
CX_UNSUPPORTED = "The 'gpt-6.9-astra' model is not supported when using Codex with a ChatGPT account."
CX_USAGE = ("You’ve hit your usage limit. Upgrade to Pro (https://example.test/plans), visit https://example.test/credits "
            "to purchase more credits or try again at 4:16 PM.")
CX_FILTER_STDERR = ("This content was flagged for possible cybersecurity risk. If this seems wrong, try rephrasing "
                    "your request. If you're doing authorized security work that requires more cyber permissive safeguards, "
                    "app...[truncated]")
CX_FILTER_STDOUT = '{"type":"thread.started","thread_id":"<id>"}\n'
CX_FILTER_CAUSE = "the provider's content filter blocked the request"
CX_HEAD = [{"type": "thread.started", "thread_id": "t1"}, {"type": "turn.started"}]
CX_DONE = [{"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "OK"}},
           {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}]
CX_TOOL = {"type": "item.started", "item": {"id": "i0", "type": "command_execution", "command": "echo x", "status": "in_progress"}}


def _err(message: str) -> dict:
    return {"type": "error", "message": message}


def _failed(message: str) -> dict:
    return {"type": "turn.failed", "error": {"message": message}}


def _cc(text: str, *before: dict) -> str:
    init = {"type": "system", "subtype": "init", "cwd": "<path>", "session_id": "s1", "tools": ["Bash"]}
    return _jsonl(init, *before,
                  {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, "error": "rate_limit"},
                  {"type": "result", "subtype": "success", "is_error": True, "result": text, "session_id": "s1"})


CC_TOOL = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}}

REFUSED = [  # (id, kind, stdout, stderr, expected reason, expected reset_time)
    ("cx_model_at_capacity", "cx", _jsonl(*CX_HEAD, _err(CX_CAPACITY)), "", "model_capacity", None),
    ("cx_model_not_supported_for_the_account", "cx", _jsonl(
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "Model metadata for `gpt-6.9-astra` not found. Defaulting to fallback metadata."}},
        {"type": "turn.started"}, _err(CX_UNSUPPORTED), _failed(CX_UNSUPPORTED)), "", "invalid_model", None),
    ("cx_usage_limit_with_worker_noise", "cx", _jsonl(*CX_HEAD, _err(CX_USAGE), _failed(CX_USAGE)),
     "2026-10-23T06:34:56.794638Z ERROR rmcp::transport::worker: worker quit with fatal: Transport channel closed\n", "usage_limit", "4:16 PM"),
    ("cc_account_rate_limit", "cc", _cc("API Error: This request would exceed your account's rate limit. Please try again later."), "", "usage_limit", None),
    ("cc_monthly_spend_limit", "cc", _cc("You've hit your monthly spend limit · raise it at https://example.test/limits · your weekly limit resets Nov 17, 10pm (Asia/Seoul)"), "", "usage_limit", None),
    ("cc_weekly_limit", "cc", _cc("You've hit your weekly limit · resets Nov 17, 10pm (Asia/Seoul)"), "", "usage_limit", None),
    ("cc_model_limit", "cc", _cc("You've reached your Fable limit. Switch to another model, or manage usage credits at https://example.test/credits to continue."), "", "usage_limit", None),
]


@pytest.mark.parametrize("name,kind,stdout,stderr,reason,reset", REFUSED, ids=[row[0] for row in REFUSED])
def test_a_refusal_before_any_work_settles_as_not_executed_with_its_reason(tmp_path, name, kind, stdout, stderr, reason, reset):
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", kind, stdout, stderr))
    assert (result.status, result.certainty) == ("not_executed", "STARTED")
    assert (detail["task_outcome"], detail["reason"], detail.get("reset_time")) == ("NOT_EXECUTED", reason, reset)


@pytest.mark.parametrize("kind,stdout", [
    ("cx", _jsonl(*CX_HEAD, CX_TOOL, _err(CX_CAPACITY))),
    ("cx", _jsonl(*CX_HEAD, CX_TOOL, _err(CX_UNSUPPORTED))),
    ("cc", _cc("API Error: This request would exceed your account's rate limit. Please try again later.", CC_TOOL)),
], ids=["capacity_after_tool", "unsupported_after_tool", "rate_limit_after_tool"])
def test_a_refusal_text_after_a_tool_step_stays_uncertain(tmp_path, kind, stdout):
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", kind, stdout))
    assert (result.status, result.certainty, detail["reason"]) == ("uncertain", "STARTED", "worker_exit_error")
    assert detail["worker_exit"]["exit_code"] == 1


@pytest.mark.parametrize("kind", ["cx", "cc", "ag"])
@pytest.mark.parametrize("ending", ["refused", "after_tools", "uncertain", "quoted", "throttle"])
def test_provider_limit_class_evidence_and_pool(tmp_path, monkeypatch, kind, ending):
    limited = ending in ("refused", "after_tools", "uncertain")
    phrase = "You've hit your usage limit. Try again in 30m."
    throttle = "Server is temporarily limiting requests (not your usage limit). Try again in 30s."
    reset, reason = "30m", "usage_limit"
    exit_code = 1
    if kind == "cx":
        events = [*CX_HEAD, *([] if ending == "refused" else [CX_TOOL])]
        if limited:
            events.append(_err(phrase))
            if ending == "uncertain":
                events.append({"type": "item.completed", "item": {"type": "error", "id": "i1"}})
            events.append({"type": "turn.failed"})
        elif ending == "quoted":
            events = [*events, {"type": "item.completed", "item": {"type": "command_execution",
                       "id": "i2", "aggregated_output": phrase}}, {"type": "turn.failed"}]
        else:
            events.append(_failed(throttle))
        target = _cli(tmp_path / "p", kind, _jsonl(*events), exit_code=exit_code)
    elif kind == "cc":
        events = [] if ending == "refused" else [CC_TOOL]
        if ending == "quoted":
            stdout = _jsonl(*events, {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": phrase}]}})
        else:
            stdout = _cc(phrase if limited else throttle, *events)
        target = _cli(tmp_path / "p", kind, stdout, exit_code=0 if ending == "uncertain" else exit_code)
    else:
        reset = "2h53m9s"
        wait = process.BoundedProcess.wait
        monkeypatch.setattr(process.BoundedProcess, "wait",
                            lambda self, **kw: replace(wait(self, **kw), tree_exited=ending != "uncertain"))
        if ending == "refused":
            reason, reset, stdout, stderr = "quota_exhausted", "3h28m24s", "", QUOTA_EXIT3
        elif limited:
            stdout, stderr = QUOTA_STOP, STDERR_3P_5H
        elif ending == "quoted":
            stdout, stderr = _quota_in_step_only(), ""
        else:
            stdout, stderr = QUOTA_STOP, throttle
        target = Kit(tmp_path).replay(stdout, exit_code=3, stderr=stderr, stream=True, writable=False)
    result, detail = _cycle(tmp_path, target)
    expected_status = ("not_executed" if ending == "refused" else
                       "incomplete" if kind == "ag" and ending == "after_tools" else "uncertain")
    assert result.status == expected_status
    limit = {"reason": reason, "reset_time": reset} if limited else None
    pool = {"cx": "X-5H", "cc": "C-5H", "ag": "G-5H"}[kind]
    pools = [pool]
    if kind == "ag":
        pools.append("3P-5H")
        if limited and ending != "refused":
            pool = "3P-5H"
            limit["third_party"] = True
    assert detail.get("provider_limit") == limit
    assert _outcome_facts({"status": result.status, **detail}, _error(detail))["class"] == ("quota" if limited else "failed")
    assert record_refusal(tmp_path / "pools.db", kind, pools, asdict(result)) == (f"quota:{kind}:{pool}" if limited else None)


@pytest.mark.parametrize("kind", ["cx", "cc"])
@pytest.mark.parametrize("success", [True, False], ids=["good-end", "different-failure"])
def test_later_outcome_clears_a_stale_provider_limit(tmp_path, kind, success):
    phrase = "You've hit your usage limit. Try again in 30m."
    if kind == "cx":
        events = [*CX_HEAD, _err(phrase), *(CX_DONE if success else [_failed("Connection closed")])]
    else:
        events = [
            {"type": "assistant", "error": "rate_limit", "message": {"content": [{"type": "text", "text": phrase}]}},
            {"type": "result", "is_error": not success, "result": "OK" if success else "Connection closed"},
        ]
    # Even with a good terminal event, a nonzero process exit exercises the error receipt and quota gate.
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", kind, _jsonl(*events)))
    assert result.status == "uncertain"
    assert detail["provider_limit"] is None
    assert _outcome_facts({"status": result.status, **detail}, _error(detail))["class"] == "failed"
    assert record_refusal(tmp_path / "pools.db", kind, ["X-5H", "C-5H"], asdict(result)) is None


# ---- transport breaks and content stops ---------------------------------------------------------------------------
@pytest.mark.parametrize("stdout", [CX_FILTER_STDOUT, ""], ids=["thread-started", "empty-stdout"])
def test_cx_content_filter_before_a_turn_reports_a_refusal(stdout):
    events = list(_replay_exit("cx", stdout, CX_FILTER_STDERR))
    assert [event[0] for event in events] == ["started", "refusal"]
    assert events[1][1]["reason"] == "content_filter"
    assert events[1][1]["message"] == CX_FILTER_CAUSE


@pytest.mark.parametrize("following,max_bytes", [
    (_jsonl({"type": "turn.started"}), 1_000_000),
    (_jsonl(_failed(CX_FILTER_STDERR)), 1_000_000),
    (_jsonl(CX_TOOL), 1_000_000),
    (_jsonl(CX_DONE[0]), 1_000_000),
    ('{"type":"turn.started"\n', 1_000_000),
    ("\n" * 500 + _jsonl(CX_TOOL) + "\n" * 500, 500),  # The retained head and tail lose the tool event.
], ids=["turn-started", "turn-failed", "tool-item", "message-item", "malformed-stdout", "truncated-stdout"])
def test_cx_content_filter_with_activity_or_incomplete_stdout_stays_uncertain(following, max_bytes):
    events = _replay_exit("cx", CX_FILTER_STDOUT + following, CX_FILTER_STDERR, max_bytes=max_bytes)
    assert next(events)[0] == "started"
    with pytest.raises(RuntimeTargetError, match=r"cx exited 1 \(the provider's content filter blocked the request\)"):
        next(events)


def test_cx_content_filter_refusal_settles_with_a_batch_cause(tmp_path):
    workspace = git_worktree(tmp_path / "p")  # a read-only ask needs a Git worktree
    provider = _cli(workspace, "cx", CX_FILTER_STDOUT, CX_FILTER_STDERR)
    result = ask(tmp_path / "core.db", "cx", "question", workspace=workspace, runtime=provider)
    assert (result["status"], result["reason"], result["error"]["message"]) == (
        "not_executed", "content_filter", CX_FILTER_CAUSE)
    status, reason = batch.classify_worker(1, json.dumps(result))
    assert (status, reason) == ("FAILED", "not_executed:content_filter")
    report = {"batch_id": "b", "max_parallel": 1, "tasks": [
        {"task_id": "t", "peer": "cx", "status": status, "reason": reason, "cause": batch._cause(result)}]}
    assert f"    cause: {CX_FILTER_CAUSE}" in batch.render_text(report).splitlines()


def test_cc_nonzero_exit_excerpt_skips_the_system_init_event():
    init = ('{"type":"system","subtype":"init","cwd":"<path>","session_id":"<id>","tools":['
            + ",".join(json.dumps(f"tool_{i}") for i in range(40)) + "]}\n")
    error = "Error: Request failed before a reply was produced."
    events = _replay_exit("cc", init + error + "\n")
    assert next(events)[0] == "started"
    with pytest.raises(RuntimeTargetError) as exc:
        next(events)
    assert str(exc.value).strip() == f"cc exited 1: {error}"


def test_a_cx_reconnect_notice_that_ends_the_run_names_the_broken_connection(tmp_path):
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", "cx", _jsonl(*CX_HEAD, _err(CX_RECONNECT)), exit_code=0))
    assert result.status == "uncertain"
    assert _error(detail).startswith("cx stopped: the provider connection broke and cx was still reconnecting at attempt 2 of 5 (provider text: Reconnecting... 2/5")
    assert "unparseable" not in _error(detail)


def test_a_cx_run_that_completes_after_a_reconnect_notice_is_delivered(tmp_path):
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", "cx", _jsonl(*CX_HEAD, _err(CX_RECONNECT), *CX_DONE), exit_code=0))
    assert (result.status, result.certainty) == ("delivered", "TERMINAL") and "error" not in detail


def test_a_cx_run_that_fails_after_a_reconnect_notice_still_fails(tmp_path):
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", "cx", _jsonl(*CX_HEAD, _err(CX_RECONNECT), _failed(CX_BREAK)), exit_code=1))
    assert result.status == "uncertain"
    assert _error(detail).startswith("cx exited 1 (the provider connection broke before the reply completed): ")


def test_the_cx_spec_reads_a_retry_notice_and_nothing_else():
    cx = SPECS["cx"]
    assert cx.retry_notice(CX_RECONNECT) == CX_BREAK
    assert cx.retry_notice("Reconnecting... 5/5") == ""
    assert cx.retry_notice(CX_BREAK) is None and cx.retry_notice(CX_UNSUPPORTED) is None
    assert cx.stop_cause(CX_UNSUPPORTED) is None and cx.stop_cause("") is None


AG_STOPS = {
    "token_limit": ("Your previous response was cut off because it exceeded the output token limit\nPlease continue from where you left off, "
                    "keeping your response shorter\nRetries remaining: 3", "the model's output token limit cut the reply off"),
    "interrupted": ("The stream was interrupted. Please continue the task you were working on.", "the provider stream was interrupted"),
    "safety": ("Your previous response was blocked by content safety filters: The model output could not be generated. This output contains "
               "sensitive words that violate the provider's prohibited use policy", "the provider's content safety filter blocked the reply"),
}
GOAWAY = ('error: agent executor error: generating and executing: stream reading error: http2: server sent GOAWAY and closed the connection; '
          'LastStreamID=27, ErrCode=NO_ERROR, debug="server_shutting_down"\nAGY_ERROR: {"short_error":"agent executor error"}\n')
GOAWAY_CAUSE = "the provider closed the connection with an http2 GOAWAY"


@pytest.mark.parametrize("key", list(AG_STOPS))
def test_an_ag_error_object_names_why_the_reply_stopped(tmp_path, key):
    text, cause = AG_STOPS[key]
    kit = Kit(tmp_path)
    result, detail = _cycle(tmp_path, kit.replay(json.dumps({"error": text, "conversation_id": "c1"}), stream=False, writable=False))
    assert result.status == "uncertain"
    assert _error(detail).startswith(f"ag stopped: {cause} (provider text: ")
    assert "unparseable" not in _error(detail)


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "argv"])
def test_an_ag_http2_goaway_exit_names_the_closed_connection(tmp_path, stream):
    result, detail = _cycle(tmp_path, Kit(tmp_path).replay("", exit_code=3, stderr=GOAWAY, stream=stream, writable=False))
    assert result.status == "uncertain"
    assert _error(detail).startswith(f"ag exited 3 ({GOAWAY_CAUSE}): error: agent executor error")


@pytest.mark.parametrize("key", list(AG_STOPS))
def test_an_ag_stream_terminal_error_names_why_the_reply_stopped(tmp_path, key):
    text, cause = AG_STOPS[key]
    stdout = _nd([_events()[0], {"event": "result", "result": {"conversation_id": CID, "status": "ERROR", "error": text}}])
    result, detail = _cycle(tmp_path, Kit(tmp_path).replay(stdout, stream=True, writable=False, exit_code=0))
    assert (result.status, _error(detail)) == ("uncertain", f"ag stream result ERROR ({cause}) (exit 0); stderr: ")


# ---- ag quota on stderr -------------------------------------------------------------------------------------------
QUOTA3 = ("error: Third-party quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits. "
          "Resets in 1h4m55s. (response may be truncated)\nAGY_ERROR: {\"short_error\":\"RESOURCE_EXHAUSTED (code 429): Third-party quota reached.\"}\n")
QUOTA_EXIT3 = ("error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h28m24s.\n"
               "AGY_ERROR: {\"short_error\":\"RESOURCE_EXHAUSTED (code 429): Individual quota reached.\"}\n")
NO_MESSAGE_ERROR = _nd([_events()[0], {"event": "result", "result": {"conversation_id": CID, "status": "ERROR"}}])


@pytest.mark.parametrize("stdout,stderr,exit_code,reset", [
    (NO_MESSAGE_ERROR, QUOTA3, 0, "1h4m55s"),  # the recorded `ag stream result ERROR (exit 0); stderr: error: Third-party quota reached`
    (_with_status("ERROR"), Q_STDERR, 3, "20h9m47s"),  # was test_19 d: a terminal ERROR that names no limit
    (_quota_in_step_only(), Q_STDERR, 3, "20h9m47s"),  # was test_19 c: the limit text only in a step, never read from there
], ids=["third_party_exit_0", "error_without_limit", "limit_only_in_a_step"])
def test_an_ag_stream_error_without_a_limit_takes_it_from_the_first_stderr_line(tmp_path, stdout, stderr, exit_code, reset):
    result, detail = _cycle(tmp_path, Kit(tmp_path).replay(stdout, exit_code=exit_code, stderr=stderr, stream=True, writable=False))
    assert (result.status, detail["reason"], detail["reset_time"]) == ("not_executed", "quota_exhausted", reset)


def test_an_ag_stream_that_never_opened_a_conversation_and_exits_on_a_quota_is_not_executed(tmp_path):
    result, detail = _cycle(tmp_path, Kit(tmp_path).replay("", exit_code=3, stderr=QUOTA_EXIT3, stream=True, writable=False))
    assert (result.status, detail["reason"], detail["reset_time"]) == ("not_executed", "quota_exhausted", "3h28m24s")


@pytest.mark.parametrize("name,stdout,stderr,exit_code,stream", [
    ("argv_empty_stdout_proves_nothing", "", QUOTA_EXIT3, 3, False),  # #512: agy prints JSON only at the end
    ("stream_exit_zero", "", QUOTA_EXIT3, 0, True),
    ("limit_not_on_the_first_line", "", "warning: retrying\n" + QUOTA_EXIT3, 3, True),
    ("a_conversation_began", _nd([_events()[0]]), QUOTA_EXIT3, 3, True),
])
def test_an_ag_limit_on_stderr_stays_uncertain_without_proof_of_no_work(tmp_path, name, stdout, stderr, exit_code, stream):
    result, detail = _cycle(tmp_path, Kit(tmp_path).replay(stdout, exit_code=exit_code, stderr=stderr, stream=stream, writable=False))
    assert (result.status, result.certainty) == ("uncertain", "STARTED")
    assert detail.get("reason") == (None if stream else "worker_exit_error")
    assert detail["worker_exit"]["exit_code"] == exit_code
    has_limit = name != "limit_not_on_the_first_line"
    limit = {"reason": "quota_exhausted", "reset_time": "3h28m24s"} if has_limit else None
    assert detail["provider_limit"] == limit
    pool = record_refusal(tmp_path / "pools.db", "ag", ["G-5H", "3P-5H"], asdict(result))
    assert pool == ("quota:ag:G-5H" if has_limit else None)


def test_an_ag_limit_after_a_tool_step_settles_a_read_only_ask_as_incomplete(tmp_path, monkeypatch):
    from dataclasses import replace
    from peerhub.extensions.adapters import process
    wait = process.BoundedProcess.wait  # the harness has no containment job; a real read-only ask's job proves the exit
    monkeypatch.setattr(process.BoundedProcess, "wait", lambda self, **kw: replace(wait(self, **kw), tree_exited=True))
    # #1226: the turn ended at the limit after work began; read-only, the workspace check found nothing, reply withheld
    result, detail = _cycle(tmp_path, Kit(tmp_path).replay(QUOTA_AFTER_TOOL, exit_code=0, stderr=QUOTA3, stream=True,
                                                           writable=False))
    assert (result.status, result.certainty) == ("incomplete", "STARTED")
    assert (detail["reason"], detail["refusal_reason"], detail["reset_time"]) == ("incomplete", "quota_exhausted", "20h9m47s")
    assert detail["partial_response"] is None


@pytest.mark.parametrize("edited", [False, True], ids=["unchanged", "changed"])
def test_ask_restores_the_limit_only_if_the_read_only_check_accepts_the_incomplete_turn(tmp_path, monkeypatch, edited):
    wait = process.BoundedProcess.wait
    monkeypatch.setattr(process.BoundedProcess, "wait", lambda self, **kw: replace(wait(self, **kw), tree_exited=True))
    kit = Kit(tmp_path)
    git_worktree(kit.ws)
    if edited:
        monkeypatch.setenv("FAKE_WRITE", str(kit.ws / "edited.txt"))
    target = kit.replay(QUOTA_STOP, exit_code=3, stderr=STDERR_3P_5H, stream=True, writable=False)
    db = tmp_path / "ask.db"
    for _ in range(2):
        result = ask(db, "ag", "question", workspace=kit.ws, runtime=target, request_id="r1")
        assert result["response"] is None
        if edited:
            assert (result["status"], result["reason"]) == ("workspace_changed", "workspace_changed")
            assert "provider_limit" not in result
        else:
            assert (result["status"], result["certainty"]) == ("incomplete", "STARTED")
            assert result["provider_limit"] == {"reason": "usage_limit", "reset_time": "2h53m9s", "third_party": True}
    assert kit.launches == 1


@pytest.mark.parametrize("message, expected", [
    ("Number of request tokens has exceeded your per-minute rate limit", ("not_executed", "usage_limit")),
    ("Server is temporarily limiting requests (not your usage limit). Try again in 30s.", ("uncertain", "worker_exit_error")),
], ids=["unlisted-wording", "server-throttle"])
def test_cc_typed_rate_limit_before_work_excludes_only_the_server_throttle(tmp_path, message, expected):
    stdout = _jsonl({"type": "error", "error": {"type": "rate_limit_error", "message": message}})
    result, detail = _cycle(tmp_path, _cli(tmp_path / "cc", "cc", stdout))
    assert (result.status, detail.get("reason")) == expected


# ---- the shared classifier ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,reason", [
    ("API Error: This request would exceed your account's rate limit. Please try again later.", "usage_limit"),
    ("You've hit your monthly spend limit · raise it at https://example.test/limits", "usage_limit"),
    ("You've reached your Fable limit. Switch to another model, or manage usage credits at https://example.test/credits", "usage_limit"),
    ("You've hit your weekly limit · resets Nov 17, 10pm (Asia/Seoul)", "usage_limit"),
    (CX_UNSUPPORTED, "invalid_model"),
    ("Selected model is at capacity. Please try a different model.", "model_capacity"),
    ("error: Third-party quota reached. Please switch to Gemini models. Resets in 1h4m55s.", "quota_exhausted"),
    # #1226: agy 2026-12-19, the 3P five-hour window; the weekly form is assumed to follow the same wording
    ("error: 5-hour third-party usage limit reached. Switch to Gemini models or wait for your limit to reset. "
     "Resets in 2h53m9s.", "usage_limit"),
    ("error: 7-day third-party usage limit reached. Resets in 3d4h.", "usage_limit"),
])
def test_the_recorded_refusal_texts_classify(text, reason):
    found = classify_refusal_text(text)
    assert found is not None and found["reason"] == reason


@pytest.mark.parametrize("text", [
    CX_BREAK, GOAWAY, AG_STOPS["interrupted"][0], "You've hit the ground running", "The model is not supported by this tool",
    "Please select a model that is at capacity planning", "unrelated error: Selected model is at capacity",
])
def test_transport_breaks_and_unrelated_text_are_not_refusals(text):
    assert classify_refusal_text(text) is None


# ---- stderr in the OS code page ------------------------------------------------------------------------------------
KO_MESSAGE = "'\"<path>\"'은(는) 내부 또는 외부 명령, 실행할 수 있는 프로그램, 또는\r\n배치 파일이 아닙니다.\r\n"


def test_console_text_in_the_oem_code_page_is_decoded_readably():
    assert decode_stderr(KO_MESSAGE.encode("cp949"), fallback_encoding="cp949") == KO_MESSAGE
    assert "�" in KO_MESSAGE.encode("cp949").decode("utf-8", "replace")  # what a plain UTF-8 decode made of it


def _oem_code_page() -> int:
    if sys.platform != "win32":
        return 0
    import ctypes
    return int(ctypes.windll.kernel32.GetOEMCP())  # type: ignore[attr-defined]


@pytest.mark.skipif(_oem_code_page() != 949, reason="needs a Korean OEM code page host")
def test_a_cc_launch_failure_in_the_oem_code_page_reads_as_text(tmp_path):
    result, detail = _cycle(tmp_path, _cli(tmp_path / "p", "cc", "", KO_MESSAGE.encode("cp949")))
    assert result.status == "uncertain" and "�" not in _error(detail) and "은(는)" in _error(detail)


# ---- prespawn: agy stdin probe ------------------------------------------------------------------------------------
def test_a_slow_agy_probe_names_the_timeout_and_the_way_out(monkeypatch):
    # R-ag-transport-version-timeout: a slow --version leaves the decision to --help.
    monkeypatch.setattr(common, "command_identity", lambda *a, **kw: None)  # no probe cache across the two cases
    probes = Probes(fail=("--version", "timed_out"))
    monkeypatch.setattr(common, "probe_cli", probes)
    decision = ag_transport._detect_ag_transport(["agy"], {}, str(Path.cwd()))
    assert decision == ag_transport.AgTransport("stream", "help", None)
    assert probes.calls == ["--version", "--help"]
    # A slow --help (retried once) falls back to argv, and the refusal names the timeout and the way out.
    probes = Probes(fail=("--help", "timed_out"))
    monkeypatch.setattr(common, "probe_cli", probes)
    decision = ag_transport._detect_ag_transport(["agy"], {}, str(Path.cwd()))
    assert decision == ag_transport.AgTransport("argv", "timeout_fallback", "1.5.9")
    assert probes.calls == ["--version", "--help", "--help"]
    assert ag.stream_next_action(decision.source, decision.version) == "agy 1.5.9 --help timed out. Retry the ask."


def test_a_missing_workspace_is_reported_before_agy_is_probed(monkeypatch, tmp_path):
    probes = Probes()
    monkeypatch.setattr(common, "probe_cli", probes)
    decision = ag_transport.select_transport(lambda: ["agy"], {}, str(tmp_path / "gone"), "agy")
    assert decision.transport == "undetermined"
    assert decision.error == f"cannot determine agy stdin support: {common.WORKSPACE_NOT_A_DIRECTORY}"
    assert "not a directory" in decision.error and "NotADirectoryError" not in decision.error and probes.calls == []


def test_a_cx_launch_in_a_missing_workspace_says_what_to_check(tmp_path):
    target = CliRuntimeTarget("cx", tmp_path / "gone", command=[PY, "-c", "pass"], timeout_s=15)
    result, detail = _cycle(tmp_path, target)
    assert result.status == "failed_not_started"
    assert _error(detail) == common.WORKSPACE_NOT_A_DIRECTORY


@pytest.mark.parametrize("text,reset,seconds", [
    ("Resets in 3h59m26s.", "3h59m26s", 14366), ("resets in 1h 30m", "1h 30m", 5400),
    ("try again in 1d 2h 3m.", "1d 2h 3m", 93780), ("Resets in 2h 5 requests left", "2h", 7200),
    ("Resets in 1h\n30m of use", "1h", 3600)])
def test_a_reset_duration_with_spaces_is_read_whole(text, reset, seconds):
    """`1h 30m` was read as one hour, so the reset looked half an hour nearer than the provider said."""
    assert common.extract_reset_time(text) == reset
    assert reset_in_seconds(text) == seconds


def test_an_ag_refusal_keeps_a_reset_duration_with_spaces():
    match = ag.stderr_quota(b"error: Individual quota reached. Resets in 1h 30m.\n")
    assert match is not None and ag._quota_refusal(match, common.Sanitizer())["reset_time"] == "1h 30m"
