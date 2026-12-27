"""Ask refusal evidence in each JSON output mode."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.cli import ask_cmd
from peerhub.cli.app import main
from peerhub.core.store import CoreStore
from peerhub.extensions import ask as ask_module
from peerhub.extensions import workspace_changes
from peerhub.extensions.adapters import CliRuntimeTarget, cli_runtime
from peerhub.extensions.runtime_contract import reply_evidence
from tests.communication.adapters.conftest import FAKE
from tests.communication.helpers import READ_ONLY_HOST

BASELINE_NEXT = (
    "Review a copy of the needed files in a folder outside any Git repository "
    "(peerhub ask PEER -w COPY --query-file BRIEF.md)"
)
WITHHELD_NEXT = (
    "Check the changed paths; keep logs and reply files outside -w and every --add-dir, "
    "then ask again (peerhub ask PEER -w COPY --query-file BRIEF.md)"
)
ARGV = ["--db", "unused.db", "ask", "cx", "brief"]

INSPECT_WORKSPACE = ". The ask gave no reply: inspect before new work."


def _failed_writable_result(**overrides):
    changes = workspace_changes.change_evidence({"partial.txt": "added"})
    changes["comparison_complete"] = True
    return dict({
        "status": "incomplete", "certainty": "STARTED", "record_id": "rec-123456789abc",
        "requested_record_id": "rec-123456789abc", "workspace_changes": changes,
    }, **overrides)


@pytest.mark.parametrize(("peer", "status", "reason", "flags"), [
    ("ag", "incomplete", "usage_limit", []),
    ("cx", "uncertain", "timeout", []),
    ("cc", "uncertain", "worker_exit_error", []),
    ("ag", "denied_empty", "denied_empty", []),
    ("ag", "incomplete", None, ["--verbose"]),
    ("ag", "incomplete", None, ["--final-only"]),
    ("ag", "incomplete", None, ["--receipt-only"]),
    ("ag", "incomplete", None, ["--json"]),
])
def test_failed_writable_ask_shows_changes(monkeypatch, capsys, peer, status, reason, flags):
    result = _failed_writable_result(status=status, reason=reason)
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV[:3], peer, "brief", "--writable", *flags]) == 1
    output = capsys.readouterr()
    line = "changed: 1 file (partial.txt)" + INSPECT_WORKSPACE
    if flags == ["--json"]:
        payload = json.loads(output.out)
        assert payload["stderr"].splitlines().count(line) == 1
        assert payload["workspace_changes"] == result["workspace_changes"]
        assert line not in output.err
    else:
        assert output.err.splitlines().count(line) == 1
        if not flags:
            assert output.err.index(line) < output.err.index("next:")
        elif flags == ["--final-only"]:
            assert "workspace_changes" not in json.loads(output.out)
        elif flags == ["--receipt-only"]:
            assert json.loads(output.out)["rows"][0]["workspace"] == "changed"


@pytest.mark.parametrize(("overrides", "flags"), [
    pytest.param({"status": "blocked_uncertain"}, ["--writable"], id="own-blocked-control"),
    pytest.param({}, [], id="read-only-control"),
    pytest.param({"requested_record_id": "rec-aaaaaaaaaaaa"}, ["--writable"], id="earlier-record-control"),
    pytest.param({"status": "not_executed"}, ["--writable"], id="no-tool-control"),
    pytest.param({"certainty": "NOT_STARTED"}, ["--writable"], id="unstarted-control"),
    pytest.param({"requested_record_id": "", "record_id": ""}, ["--writable"], id="missing-id-control"),
])
def test_failed_writable_ask_advice_controls(monkeypatch, capsys, overrides, flags):
    result = _failed_writable_result(**overrides)
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, *flags, "--receipt-only"]) == 1
    output = capsys.readouterr()
    assert INSPECT_WORKSPACE not in output.err
    assert "workspace" not in json.loads(output.out)["rows"][0]


def test_failed_api_ask_workspace_advice_control(monkeypatch, capsys):
    result = _failed_writable_result()
    del result["workspace_changes"]
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV[:3], "oa", "brief", "--writable", "--receipt-only"]) == 1
    output = capsys.readouterr()
    assert INSPECT_WORKSPACE not in output.err
    assert "workspace" not in json.loads(output.out)["rows"][0]


@pytest.mark.parametrize(("cause", "hint"), [
    ("Win32 1909, sandbox account locked",
     "Wait for the configured lockout interval, or 10 minutes if unknown. Do not retry meanwhile. "
     "Check for another elevated Codex home. If the stream is held, use a new --stream ID."),
    ("Win32 1326, sandbox logon rejected",
     "Check for another elevated Codex home on this PC. Use one elevated home. Inspect workspace changes. "
     "If the stream is held, use a new --stream ID."),
    ("sandbox setup helper exited before setup completed",
     "Check whether another elevated Codex home interrupted setup on this PC. Use one elevated home. "
     "Inspect workspace changes. If the stream is held, use a new --stream ID."),
])
@pytest.mark.parametrize("writable", [False, True])
def test_cx_sandbox_failure_output(monkeypatch, capsys, writable, cause, hint):
    from peerhub.extensions.batch import classify_worker

    status = "uncertain" if writable else "incomplete"
    reason = "cx_sandbox_start_failed"
    record = "rec-123456789abc"
    message = f"Codex repeatedly failed to start sandboxed commands ({cause})."
    result = {
        "status": status, "certainty": "STARTED", "reason": reason, "response": None,
        "worker_exit": {"exit_code": 0},
        "stream_id": "long-stream-" * 300, "record_id": record, "requested_record_id": record,
        **({"detail": {"error": message}} if writable else {
            "partial_response": "Example partial reply.", "error": {"code": reason, "message": message},
        }),
    }
    ask_module._set_ask_error(result)
    error_code = "delivery_failed" if writable else reason
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    argv = [*ARGV, *(["--writable"] if writable else [])]
    assert main([*argv, "--json"]) == 1
    output = capsys.readouterr()
    payload = json.loads(output.out)
    assert payload["error"]["code"] == error_code
    assert payload["guidance"]["code"] == ("ask_uncertain" if writable else reason)
    assert payload["error"]["next"] == hint
    assert payload.get("partial_response") == (None if writable else "Example partial reply.")
    assert classify_worker(1, output.out)[0] == ("UNCERTAIN" if writable else "FAILED")
    assert main([*argv, "--final-only"]) == 1
    final = json.loads(capsys.readouterr().out)
    assert final["response"] is None and "partial_response" not in final
    assert final["status"] == status and final["reason"] == reason
    assert final["error"]["code"] == error_code
    assert main([*argv, "--receipt-only"]) == 1
    receipt = capsys.readouterr().out
    assert len(receipt.encode("utf-8")) <= 1000
    row = json.loads(receipt)["rows"][0]
    assert (row["status"], row["reason"], row["next_action"], row["next"], row["evidence_ref"]) == (
        status, reason, "inspect_output", hint, record)
    assert main(argv) == 1
    output = capsys.readouterr()
    assert "Example partial reply." not in output.out
    assert ("Partial Codex reply\nExample partial reply." in output.err) is not writable
    write = Mock()
    monkeypatch.setattr(ask_cmd, "_write_response", write)
    assert main([*argv, "--response-out", "existing-reply.txt"]) == 1
    write.assert_not_called()


def test_missing_stream_value_adds_standalone_explanation(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["ask", "cx", "--stream", "--dry-run", "brief"])
    output = capsys.readouterr()
    assert exc.value.code == 2
    assert output.out == ""
    assert output.err.splitlines() == [
        "[invalid_arguments] argument --stream: expected one argument; next: peerhub ask --help",
        "Your shell may have dropped an empty value. Nothing was sent.",
    ]
    assert all(len(line) <= 100 for line in output.err.splitlines())


@pytest.mark.parametrize("option", ["-w", "--workspace", "--query-file"])
def test_missing_value_of_an_option_with_aliases_is_explained(capsys, option):
    with pytest.raises(SystemExit):
        main(["ask", "cx", option])
    assert capsys.readouterr().err.splitlines()[-1] == "Your shell may have dropped an empty value. Nothing was sent."


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_stream_is_validation_error_before_dispatch(tmp_path, monkeypatch, capsys, value):
    called = False

    def dispatch(*args, **kwargs):
        nonlocal called
        called = True
        return _failed_writable_result()

    monkeypatch.setattr(ask_module, "ask", dispatch)
    with pytest.raises(SystemExit) as exc:
        main(["--db", str(tmp_path / "core.db"), "ask", "cx", "brief", "--stream", value])
    output = capsys.readouterr()
    assert exc.value.code == 2
    assert output.err.splitlines() == [
        "[invalid_arguments] argument --stream must not be blank; next: peerhub ask --help",
        "Omit --stream to use the default stream.",
    ]
    assert not called


@pytest.mark.parametrize(("tail", "expected_stream", "expected_prompt"), [
    (["--stream", "alpha", "beta"], "alpha", "beta"),
    (["--stream=alpha", "beta"], "alpha", "beta"),
    (["beta"], None, "beta"),
])
def test_valid_stream_shapes_reach_dispatch(monkeypatch, capsys, tail, expected_stream, expected_prompt):
    calls = []
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: (calls.append((args, kwargs)) or
                                                                   _failed_writable_result()))
    assert main(["--db", "unused.db", "ask", "cx", *tail]) == 1
    capsys.readouterr()
    assert len(calls) == 1
    assert calls[0][0][2] == expected_prompt
    assert calls[0][1]["stream_id"] == expected_stream
    from peerhub.extensions.ask import default_stream
    if expected_stream is None:
        assert default_stream("cx", None, stateless=False) == "peer:cx:chat"


def test_one_token_after_stream_is_still_missing_prompt(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: calls.append((args, kwargs)))
    with pytest.raises(SystemExit) as exc:
        main(["--db", "unused.db", "ask", "cx", "--stream", "alpha"])
    output = capsys.readouterr()
    assert exc.value.code == 2
    assert "ask requires exactly one of prompt or --query-file or --prompt-file" in output.err
    assert "Your shell may have dropped an empty value." not in output.err
    assert not calls


def test_missing_session_json_keeps_selector_guidance(capsys):
    assert main(["ask", "cx", "--session", "--json", "brief"]) == 2
    output = capsys.readouterr()
    payload = json.loads(output.out)
    assert payload["error"]["code"] == "invalid_arguments"
    assert payload["guidance"]["code"] == "ask_selector_error"
    assert output.err.splitlines() == [
        "[invalid_arguments] argument --session: expected one argument; next: peerhub ask --help",
        "Your shell may have dropped an empty value. Nothing was sent.",
    ]


def test_missing_non_ask_value_explanation_is_general(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["peer", "get", "--peer"])
    output = capsys.readouterr()
    assert exc.value.code == 2
    assert output.err.splitlines()[-1] == "Your shell may have dropped an empty value."
    assert "Nothing was sent." not in output.err


def test_blank_stream_json_uses_validation_envelope(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: calls.append((args, kwargs)))
    assert main(["--db", str(tmp_path / "core.db"), "ask", "cx", "brief", "--stream=", "--json"]) == 2
    output = capsys.readouterr()
    payload = json.loads(output.out)
    assert payload["error"]["code"] == "invalid_arguments"
    assert payload["error"]["message"] == "argument --stream must not be blank"
    assert payload["guidance"]["code"] == "invalid_arguments"
    assert output.err.splitlines()[-1] == "Omit --stream to use the default stream."
    assert not calls


def _assert_no_worker_lines(err):
    assert "Check whether the old ask is still running" not in err
    assert "Use a new stream only" not in err


@pytest.mark.parametrize("flags", [[], ["--verbose"]])
def test_worker_exit_hint_adds_human_only_recovery_lines(monkeypatch, capsys, flags):
    result = _failed_writable_result(status="uncertain", reason="worker_exit_error",
                                     error={"code": "worker_exit_error", "message": "worker exited"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV[:3], "cc", "brief", *flags]) == 1
    output = capsys.readouterr()
    assert "Check whether the old ask is still running in the same store with peerhub diag running." in output.err
    assert "Use a new stream only for genuinely separate work after the old ask stops." in output.err
    assert all(len(line) <= 100 for line in output.err.splitlines() if line.startswith((
        "Check whether the old ask", "Use a new stream")))
    assert "Do not retry this stream." in output.err


def test_worker_exit_hint_is_absent_from_json_and_receipt(monkeypatch, capsys):
    result = _failed_writable_result(status="uncertain", reason="worker_exit_error",
                                     error={"code": "worker_exit_error", "message": "worker exited"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--json"]) == 1
    output = capsys.readouterr()
    _assert_no_worker_lines(output.err)
    payload = json.loads(output.out)
    assert "Do not retry this stream." in payload["error"]["next"]
    assert "new stream only" not in payload["error"]["next"]
    result = _failed_writable_result(status="uncertain", reason="worker_exit_error",
                                     error={"code": "worker_exit_error", "message": "worker exited"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--receipt-only"]) == 1
    output = capsys.readouterr()
    _assert_no_worker_lines(output.err)
    receipt = json.loads(output.out)["rows"][0]
    assert receipt["next"] == payload["error"]["next"][:200]


@pytest.mark.parametrize("flags", [["--quiet"], ["--receipt-only"], ["--final-only"]])
def test_worker_exit_hint_is_absent_from_other_output_modes(monkeypatch, capsys, flags):
    result = _failed_writable_result(status="uncertain", reason="worker_exit_error",
                                     error={"code": "worker_exit_error", "message": "worker exited"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, *flags]) == 1
    output = capsys.readouterr()
    _assert_no_worker_lines(output.err)


def test_worker_exit_hint_is_absent_with_response_out(tmp_path, monkeypatch, capsys):
    result = _failed_writable_result(status="uncertain", reason="worker_exit_error",
                                     error={"code": "worker_exit_error", "message": "worker exited"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--response-out", str(tmp_path / "reply.txt")]) == 1
    output = capsys.readouterr()
    _assert_no_worker_lines(output.err)


def test_held_claim_has_no_new_stream_invitation(monkeypatch, capsys):
    result = _failed_writable_result(status="blocked_uncertain", reason="ask_claim_held")
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--verbose"]) == 1
    output = capsys.readouterr()
    _assert_no_worker_lines(output.err)


def test_worker_exit_quota_override_precedes_human_hint(monkeypatch, capsys):
    result = _failed_writable_result(status="uncertain", reason="worker_exit_error",
                                     error={"code": "worker_exit_error", "message": "worker exited; usage limit"},
                                     provider_limit={"reason": "usage_limit", "reset_time": "later"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--verbose"]) == 1
    output = capsys.readouterr()
    assert "Check provider quota before new work." in output.err
    _assert_no_worker_lines(output.err)


SCOPED_ZERO = "none seen by Git in -w (ignored files and other folders are outside the scan)"


@pytest.mark.parametrize("writable", [False, True], ids=["read-only", "writable"])
@pytest.mark.parametrize(("kind", "ending"), [
    ("cx", "failed"), ("cc", "typed"), ("cc", "assistant"),
    ("cx", "quoted-tool"), ("cc", "quoted-tool"),
    ("cx", "quoted-reply"), ("cc", "quoted-reply"),
    ("cc", "typed-throttle"), ("cc", "assistant-throttle"),
])
def test_limit_after_tools(tmp_path, monkeypatch, capsys, writable, kind, ending):
    workspace = tmp_path / "work"
    workspace.mkdir()
    db = tmp_path / "core.db"
    phrase = "You've hit your usage limit. Try again in 30m."
    throttle = "Server is temporarily limiting requests (not your usage limit). Try again in 30s."
    limited = ending in ("failed", "typed", "assistant")
    tool = ({"type": "item.completed", "item": {"id": "i1", "type": "command_execution",
                                                "aggregated_output": phrase}}
            if kind == "cx" else
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                     "content": phrase}]}})
    last = {
        "failed": [{"type": "error", "message": phrase}, {"type": "turn.failed"}],
        "typed": [{"type": "error", "error": {"type": "rate_limit_error", "message": phrase}}],
        "assistant": [{"type": "assistant", "error": "rate_limit",
                       "message": {"content": [{"type": "text", "text": phrase}]}},
                      {"type": "result", "is_error": True, "subtype": "error_during_execution"}],
        "typed-throttle": [{"type": "error", "error": {"type": "rate_limit_error", "message": throttle}}],
        "assistant-throttle": [{"type": "assistant", "error": "rate_limit",
                                "message": {"content": [{"type": "text", "text": throttle}]}},
                               {"type": "result", "is_error": True, "subtype": "error_during_execution",
                                "errors": [f"rate_limit_error: {throttle}"]}],
        "quoted-tool": [],
        "quoted-reply": ([{"type": "item.completed", "item": {"id": "i2", "type": "agent_message", "text": phrase}},
                          {"type": "turn.completed"}] if kind == "cx" else
                         [{"type": "result", "is_error": False, "result": phrase}]),
    }[ending]
    # Exercise both failure paths. A nonzero cx exit repeats the error JSON on stderr.
    exit_code = int(ending in ("failed", "quoted-tool"))
    stderr = (json.dumps(last[0]) if ending == "failed" else phrase if ending == "quoted-tool" else "")
    script = (
        "import json, sys\nfrom pathlib import Path\n"
        "if '--version' in sys.argv:\n    print('2.1.200 (Claude Code)')\n    sys.exit(0)\n"
        "sys.stdin.buffer.read()\n"
        "Path('edited.txt').write_text('changed', encoding='utf-8')\n"
        f"for event in {[tool, *last]!r}:\n    print(json.dumps(event))\n"
        f"sys.stderr.write({stderr!r})\nsys.exit({exit_code})\n"
    )
    # The fake edits -w and needs no additional writable scratch grant.
    launch_options = cli_runtime.enabled_launch_options
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda peer, root: launch_options(peer, root) - {"add_dir"})
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda peer, root, **options:
                        CliRuntimeTarget(peer, root, command=[sys.executable, "-c", script], **options))
    pool = "X-5H" if kind == "cx" else "C-5H"
    argv = ["--db", str(db), "ask", kind, "brief", "-w", str(workspace)]
    if writable:
        argv.append("--writable")
    rc = main([*argv, "--json"])
    result = json.loads(capsys.readouterr().out)
    with closing(sqlite3.connect(db)) as conn:
        acked, = conn.execute("SELECT acked FROM bridge_deliveries").fetchone()
        has_observations = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone()
        pools = conn.execute("SELECT resource_pool_ref FROM observations WHERE source='provider_refusal'").fetchall() if has_observations else []
    report = (result.get("class"), result.get("status"), result.get("certainty"), acked, pools)
    assert (workspace / "edited.txt").is_file(), result.get("detail")
    assert (workspace / "edited.txt").read_text(encoding="utf-8") == "changed"
    assert result["class"] == ("quota" if limited else
                               "ok" if ending == "quoted-reply" and writable else "failed"), report
    assert pools == ([(f"quota:{kind}:{pool}",)] if limited else []), report
    if limited:
        assert (rc, result["status"], result["certainty"], acked) == (1, "uncertain", "STARTED", 0)
        assert result["provider_limit"] == {"reason": "usage_limit", "reset_time": "30m"}
        assert ask_cmd.emit_receipt(argparse.Namespace(task_class=None, expect_paths=[]), result, rc) == 1
        row, = json.loads(capsys.readouterr().out)["rows"]
        if writable:
            assert result["next_action"] == "check_quota"
            assert (row["reason"], row["next_action"]) == ("usage_limit", "check_quota")
        else:
            assert result["reason"] in ("workspace_changed", "workspace_check_unavailable")
            assert row["reason"] == result["reason"]
            assert result.get("next_action") != "check_quota" and row.get("next_action") != "check_quota"
    else:
        assert result.get("provider_limit") is None


@pytest.mark.parametrize(("status", "trigger_changes", "retry_changes", "expected", "state"), [
    pytest.param("uncertain", {"first.txt": "added"}, {}, "1 file ([redacted].txt)", "changed", id="edits-then-timeout"),
    pytest.param("not_executed", {"first.txt": "added"}, None,
                 "1 file ([redacted].txt)", "changed", id="edits-then-not-executed"),
    pytest.param("uncertain", {}, {}, SCOPED_ZERO, "none_seen", id="no-edits-control"),
    pytest.param("blocked_uncertain", {}, None, SCOPED_ZERO, "none_seen", id="clean-then-blocked"),
    pytest.param("uncertain", None, {}, "unknown (comparison incomplete)", "unknown", id="uncompared-first-turn"),
    pytest.param("uncertain", {"first.txt": "added", "last.txt": "added"}, {"last.txt": "modified"},
                 "2 files ([redacted].txt, last.txt) (partial); HEAD moved (not everything was compared)",
                 "changed", id="union-and-flags"),
])
def test_host_check_retry_workspace_evidence(monkeypatch, capsys, status, trigger_changes, retry_changes, expected, state):
    union = bool(trigger_changes and retry_changes)
    first = _failed_writable_result(status="delivered", certainty="TERMINAL", response="done", stream_id="stream",
                                    request_id="first", timeout_policy={"total_seconds": 600},
                                    host_check={"id": "pytest-node", "status": "fail", "base": "base", "attempts": []})
    last = _failed_writable_result(status=status, reason="timeout" if status == "uncertain" else None)
    for result, paths in ((first, trigger_changes), (last, retry_changes)):
        if paths is None:
            result.pop("workspace_changes")
        else:
            earlier_partial = union and result is first
            evidence = dict(
                workspace_changes.change_evidence(paths, partial=earlier_partial, head_changed=earlier_partial),
                comparison_complete=not earlier_partial,
            )
            result["workspace_changes"] = workspace_changes.DisplayChangeEvidence(
                evidence, {path: "[redacted].txt" if path == "first.txt" else path for path in paths},
            )
    if status == "not_executed":
        last.update(certainty="NOT_STARTED", record_id=None)
    argv = [*ARGV, "--writable", "--expect-paths", "*.txt", "--host-check", "pytest-node", "--host-check-retries", "1"]
    line = f"changed: {expected}{INSPECT_WORKSPACE}"
    for mode in ("--receipt-only", "--json"):
        ask = Mock(side_effect=[first.copy(), last.copy()])
        monkeypatch.setattr(ask_module, "ask", ask)
        assert main([*argv, mode]) == 1
        assert ask.call_count == 2
        output = capsys.readouterr()
        payload = json.loads(output.out)
        if mode == "--receipt-only":
            assert line in output.err.splitlines()
            assert payload["rows"][0]["workspace"] == state
        else:
            assert line in payload["stderr"].splitlines()
            changes = payload["workspace_changes"]
            assert {item["path"]: item["change"] for item in changes["files"]} == {
                **(trigger_changes or {}), **(retry_changes or {}),
            }
            partial = union or trigger_changes is None
            assert changes["head_changed"] is union and changes["partial"] is partial
            assert changes["comparison_complete"] is (not partial)
            assert set(changes) == {"status", "count", "files", "head_changed", "partial", "comparison_complete", "summary"}


@pytest.mark.parametrize("end", ["delivered", "failed"])
@pytest.mark.parametrize(("first_turn", "retry", "count", "complete"), [
    pytest.param("edits", "edits", 2, True, id="both-edit-control"),
    pytest.param("edits", "none", 1, True, id="first-edits-control"),
    pytest.param("edits", "uncompared", 1, False, id="edits-then-uncompared"),
    pytest.param("edits", "unstarted", 1, True, id="edits-then-unstarted"),
    pytest.param("none", "edits", 1, True, id="retry-edits-control"),
    pytest.param("none", "none", 0, True, id="both-clean-control"),
    pytest.param("none", "uncompared", None, False, id="clean-then-uncompared"),
    pytest.param("none", "unstarted", 0, True, id="clean-then-unstarted"),
    pytest.param("uncompared", "edits", 1, False, id="uncompared-then-edits"),
    pytest.param("uncompared", "none", None, False, id="uncompared-then-clean"),
    pytest.param("uncompared", "uncompared", None, False, id="both-uncompared"),
    pytest.param("uncompared", "unstarted", None, False, id="uncompared-then-unstarted"),
])
def test_host_check_retry_comparison_matrix(monkeypatch, capsys, end, first_turn, retry, count, complete):
    def evidence(turn, path):
        if turn in ("uncompared", "unstarted"):
            return {"status": "unavailable"}
        paths = {path: "added"} if turn == "edits" else {}
        return workspace_changes.DisplayChangeEvidence(
            dict(workspace_changes.change_evidence(paths), comparison_complete=True),
            {name: name for name in paths},
        )

    delivered = dict(status="delivered", certainty="TERMINAL", response="done", stream_id="stream",
                     response_record_id="rec-aaaaaaaaaaaa", response_position=2,
                     **reply_evidence(terminal=True, answer_loss=False))
    check = dict(id="pytest-node", status="fail", base="base", attempts=[])
    first = _failed_writable_result(**delivered, request_id="first", timeout_policy={"total_seconds": 600},
                                    host_check=check, workspace_changes=evidence(first_turn, "first.txt"))
    last = _failed_writable_result(workspace_changes=evidence(retry, "retry.txt"))
    if end == "delivered":
        last.update(delivered, host_check=dict(check, status="pass"))
    if retry == "unstarted":
        # The delivered case is synthetic to exercise both renderers with NOT_STARTED evidence.
        last.update(certainty="NOT_STARTED")
        if end == "failed":
            last.update(status="not_executed", record_id=None)

    argv = [*ARGV, "--writable", "--expect-paths", "*.txt", "--host-check", "pytest-node", "--host-check-retries", "1"]
    monkeypatch.setattr(ask_cmd, "_write_response", Mock())
    expected_paths = [path for turn, path in ((first_turn, "first.txt"), (retry, "retry.txt")) if turn == "edits"]
    observed = first_turn != "uncompared" or retry in ("edits", "none")
    unknown = "comparison incomplete" if observed else "comparison unavailable"
    for flags in ([], ["--quiet"], ["--response-out", "unused-workspace-reply.txt"], ["--verbose"],
                  ["--json"], ["--receipt-only"]):
        ask = Mock(side_effect=[first.copy(), last.copy()])
        monkeypatch.setattr(ask_module, "ask", ask)
        rc = main([*argv, *flags])
        if end == "failed" or retry != "unstarted":
            assert rc == (0 if end == "delivered" else 1)
        assert ask.call_count == 2
        output = capsys.readouterr()
        if flags[:1] in (["--quiet"], ["--response-out"]):
            assert f"changed={count if count is not None else '?'}" in output.out.splitlines()[0].split()
            continue

        stderr = output.err
        if flags == ["--json"]:
            payload = json.loads(output.out)
            changes = payload["workspace_changes"]
            assert changes.get("count") == count
            assert [item["path"] for item in changes.get("files", [])] == expected_paths
            assert changes["partial"] is (not complete)
            assert changes["comparison_complete"] is complete
            if count is None:
                assert "no files" not in (changes.get("summary") or "")
            stderr = payload["stderr"]
        if flags == ["--receipt-only"]:
            row, = json.loads(output.out)["rows"]
            if end == "failed":
                assert row["workspace"] == ("changed" if count else "none_seen" if count == 0 else "unknown")
            else:
                assert "workspace" not in row
        if end == "failed":
            if expected_paths:
                line, = [line for line in stderr.splitlines() if line.endswith(INSPECT_WORKSPACE)]
                assert all(path in line for path in expected_paths)
                assert ("not everything was compared" in line) is (not complete)
            else:
                expected = SCOPED_ZERO if complete else f"unknown ({unknown})"
                assert f"changed: {expected}{INSPECT_WORKSPACE}" in stderr.splitlines()
        elif flags != ["--json"]:
            if count is None:
                assert f"changed: unknown ({unknown})" in stderr.splitlines()
            elif expected_paths and (flags or not complete):
                line, = [line for line in stderr.splitlines() if line.startswith("changed:")]
                assert all(path in line for path in expected_paths)
                assert ("(partial)" in line) is (not complete)


@pytest.mark.parametrize(("paths", "head_moved", "complete", "partial", "extra_root", "expected"), [
    ({}, False, True, False, None, SCOPED_ZERO),
    ({}, False, False, False, None, "unknown (comparison incomplete)"),
    ({}, False, None, True, None, "unknown (comparison incomplete)"),
    pytest.param({}, False, True, False, "docs/design", SCOPED_ZERO, id="inside-root"),
    pytest.param({}, False, True, False, "docs/../tests", "unknown (writable added roots outside the scan)",
                 id="outside-root-control"),
    ({"partial.txt": "added"}, False, True, False, "tests", "1 file (partial.txt) (not everything was compared)"),
    ({}, True, False, False, None, "HEAD moved (not everything was compared)"),
    ({}, True, True, False, None, "HEAD moved"),
])
def test_failed_writable_ask_comparison_coverage(monkeypatch, capsys, paths, head_moved, complete, partial,
                                                 extra_root, expected):
    changes = workspace_changes.change_evidence(paths, head_changed=head_moved, partial=partial)
    if complete is not None:
        changes["comparison_complete"] = complete
    result = _failed_writable_result(workspace_changes=changes)
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    flags = ["--add-dir", extra_root] if extra_root else []
    assert main([*ARGV, "-w", "docs", "--writable", "--receipt-only", *flags]) == 1
    output = capsys.readouterr()
    assert f"changed: {expected}{INSPECT_WORKSPACE}" in output.err.splitlines()
    state = "unknown" if expected.startswith("unknown") else "none_seen" if expected.startswith("none") else "changed"
    assert json.loads(output.out)["rows"][0]["workspace"] == state


@pytest.mark.parametrize("changes", [
    None, {"status": "unavailable"}, {"status": "observed", "count": "0", "comparison_complete": True},
])
def test_failed_writable_ask_unavailable_comparison(monkeypatch, capsys, changes):
    result = _failed_writable_result(workspace_changes=changes)
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--writable", "--receipt-only"]) == 1
    output = capsys.readouterr()
    assert "changed: unknown (comparison unavailable)" + INSPECT_WORKSPACE in output.err.splitlines()
    assert json.loads(output.out)["rows"][0]["workspace"] == "unknown"


def test_workspace_summary_bounds_redacted_names(monkeypatch, capsys):
    before = {"head": "base", "partial": False}
    after = before.copy()
    names = [f"{i}-secret\n" + "x" * workspace_changes.EVIDENCE_PATH_CHARS for i in range(6)]
    monkeypatch.setattr(workspace_changes, "changed_paths", lambda *_: dict.fromkeys(names, "added"))
    monkeypatch.setattr(workspace_changes, "snapshot", lambda _: after)
    collector = ask_module._WorkspaceEvidence.__new__(ask_module._WorkspaceEvidence)
    collector.writable = True
    collector.before = before
    collector.before_at_s = 0
    collector.delivery = "delivery"
    collector.primary = SimpleNamespace(alone=lambda *_: True)
    collector.target = SimpleNamespace(workspace=".", workspace_tree_exited=True)
    collector.bridge = SimpleNamespace(claims=SimpleNamespace(assert_current=Mock(), now=lambda: 1))
    collector.token = collector.writer = None
    collector._note = Mock()
    collector.redact = lambda name: name.replace("secret", "[redacted]")
    changes = collector.finish("delivery")
    assert changes["comparison_complete"] is collector._note.call_args.kwargs["comparison_complete"]
    result = _failed_writable_result(workspace_changes=changes)
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    for flags in ([], ["--verbose"], ["--receipt-only"], ["--final-only"], ["--json"]):
        assert main([*ARGV, "--writable", *flags]) == 1
        output = capsys.readouterr()
        if flags == ["--json"]:
            payload = json.loads(output.out)
            assert [item["path"] for item in payload["workspace_changes"]["files"]] == names
            assert payload["workspace_changes"]["comparison_complete"] is True
            assert payload["workspace_changes"]["summary"] == changes["summary"]
            stderr = payload["stderr"]
        else:
            stderr = output.err
        line, = [line for line in stderr.splitlines() if INSPECT_WORKSPACE in line]
        assert "secret" not in line and "5-[redacted]" not in line
        assert line.count("[redacted]") == 5
        assert " +1)" in line
        assert len(line) <= 5 * (workspace_changes.EVIDENCE_PATH_CHARS + 2) + 100


def test_failed_writable_replay_advice(monkeypatch, capsys):
    result = _failed_writable_result(workspace_changes={"status": "unavailable", "reason": "replay"})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--writable", "--receipt-only", "--request-id", "prior"]) == 1
    output = capsys.readouterr()
    assert "changed: not compared again (replay)" + INSPECT_WORKSPACE in output.err.splitlines()
    assert json.loads(output.out)["rows"][0]["workspace"] == "unknown"


def test_withheld_receipt_keeps_first_bypassed_command(monkeypatch, capsys):
    command = "한" * 200
    result = dict(status="uncertain", certainty="STARTED", reason="reply_incomplete",
                  reply_issue="non_json_output", ag_sandbox_bypass=[command])
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--receipt-only"]) == 1
    output = capsys.readouterr()
    row, = json.loads(output.out)["rows"]
    prefix, = row["ag_sandbox_bypass"]
    assert 0 < len(prefix) < len(command) and command.startswith(prefix)
    assert row["inspect"] is True and row["reply_issue"] == "non_json_output"
    assert row["receipt_truncated"] is True
    assert 994 < len(output.out.encode("utf-8")) <= 1000  # Each additional escaped character uses six bytes.


@pytest.mark.parametrize("mode", ["--json", "--final-only", "--receipt-only"])
@pytest.mark.parametrize(("cause", "label"), [
    ("hash_file", "hash_budget"),
    ("hash_total", "hash_budget"),
    ("entry_limit", "entry_limit"),
    ("venv_entry_limit", "venv_entry_limit"),
    ("alias_path", "alias_path"),
    ("workspace_changed", "workspace_changed"),
    ("workspace_check_unavailable", "workspace_check_unavailable"),
])
def test_refusal_output(monkeypatch, capsys, mode, cause, label):
    withheld = cause.startswith("workspace_")
    message = ("Reply withheld. Changed paths include edited.txt." if withheld
               else f"Read-only baseline refused: {label} (fixture limit).")
    reason = cause if withheld else "read_only_baseline_partial"
    code = cause if withheld else "delivery_failed"
    guidance_code = "ask_reply_withheld" if withheld else "ask_read_only_refused"
    first_step = WITHHELD_NEXT if withheld else BASELINE_NEXT
    hint = f"{first_step}. details: peerhub explain {guidance_code}"
    result = {"status": cause if withheld else "failed_not_started", "reason": reason,
              "certainty": "TERMINAL" if withheld else "NOT_STARTED", "response": None}
    if withheld:
        result["error"] = {"code": code, "message": message}
    else:
        result["detail"] = {"error": message}
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())

    assert main([*ARGV, mode]) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    if mode == "--receipt-only":
        row, = payload["rows"]
        assert (row["reason"], row.get("message"), row.get("next")) == (reason, message, hint[:200])
    else:
        assert payload.get("reason") == reason
        assert payload.get("error") == {"code": code, "message": message, "next": hint}
        if mode == "--json":
            assert payload["guidance"]["code"] == guidance_code
    assert f"next: {hint}" in captured.err
    assert "diag health" not in captured.err


@pytest.mark.parametrize("reason", ["workspace_changed", "workspace_check_unavailable", "ag_sandbox_bypass"])
@pytest.mark.parametrize("mode", ["--json", "--receipt-only"])
def test_read_only_verdict_takes_precedence_over_a_provider_limit(monkeypatch, capsys, reason, mode):
    limit = {"reason": "usage_limit", "reset_time": "30m"}
    verdict = {"status": "uncertain", "certainty": "STARTED", "reason": reason, "response": None,
               "provider_limit": limit, "error": {"code": reason, "message": "Reply withheld."}}
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: verdict.copy())

    assert main([*ARGV, mode]) == 1
    payload = json.loads(capsys.readouterr().out)
    if mode == "--receipt-only":
        payload, = payload["rows"]
        hint = payload["next"]
    else:
        assert payload["provider_limit"] == limit
        hint = payload["error"]["next"]
    assert payload["reason"] == reason
    assert payload.get("next_action") != "check_quota"
    if reason == "ag_sandbox_bypass":
        assert hint.startswith("Rerun the question on a new stream after checking what the named commands")
    else:
        assert hint.startswith(WITHHELD_NEXT)


@pytest.mark.parametrize("mode", ["--final-only", "--receipt-only"])
def test_delivered_output_has_no_error(monkeypatch, capsys, mode):
    result = dict(status="delivered", certainty="TERMINAL", record_id="rec-123456789abc",
                  requested_record_id="rec-123456789abc", response="reply",
                  **reply_evidence(terminal=True, answer_loss=False))
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, mode]) == 0
    payload = json.loads(capsys.readouterr().out)
    if mode == "--receipt-only":
        payload, = payload["rows"]
        assert "message" not in payload and "next" not in payload
    assert "error" not in payload and "reason" not in payload


@pytest.mark.parametrize("mode", ["--json", "--final-only", "--receipt-only"])
def test_incomplete_reply_keeps_its_hint(monkeypatch, capsys, mode):
    message = "The provider reply was incomplete."
    result = dict(status="uncertain", reason="reply_incomplete", response=None, stream_id="review",
                  detail={"error": message})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, mode]) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    hint = ("Ask 'cx' on the same stream 'review' with a new request ID for a report-only turn about the prior work. "
            "Details: peerhub explain reply_incomplete.")
    next_lines = [line for line in captured.err.splitlines() if "next: " in line]
    assert len(next_lines) == 1 and next_lines[0].endswith(f"next: {hint}")
    if mode == "--receipt-only":
        row, = payload["rows"]
        assert row["reason"] == "uncertain" and row["next_action"] == "resume_report_only"
        assert "message" not in row and "next" not in row
    elif mode == "--final-only":
        assert payload == {"response": None, "status": "uncertain", "requested_record_id": None, "session": None,
                           "next_action": "resume_report_only"}
    else:
        assert payload["reason"] == "reply_incomplete"
        assert payload["detail"] == {"error": message}
        assert "error" not in payload


@pytest.mark.parametrize(("path_part", "model_length", "keeps_hint"), [
    ("long-name", 100, True),
    ("x", 390, False),
    ("📝", 200, False),
])
def test_receipt_fits_diagnostics_without_displacing_existing_fields(monkeypatch, capsys, path_part,
                                                                      model_length, keeps_hint):
    record_id = "rec-123456789abc"
    path = "C:" + ("\\" + path_part) * 240 + "\\file.txt"
    message = f"Read-only baseline refused: hash_budget (8 MiB a file, 256 MiB total) at {path}. Review a copy."
    result = dict(status="workspace_changed", certainty="TERMINAL", record_id=record_id,
                  requested_record_id=record_id, stream_id="review", reason="workspace_changed",
                  answering_model="m" * model_length, error={"code": "workspace_changed", "message": message})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--receipt-only"]) == 1
    stdout = capsys.readouterr().out
    row, = json.loads(stdout)["rows"]
    assert len(stdout.encode("utf-8")) <= 1000
    assert (row["reason"], row["evidence_ref"], row["inspect"]) == ("workspace_changed", record_id, True)
    assert row["answering_model"] == "m" * model_length
    prefix = row["message"]
    assert 0 < len(prefix) <= 400 and message.startswith(prefix)
    if keeps_hint:
        assert len(prefix) >= 120
        assert row["next"] == f"{WITHHELD_NEXT}. details: peerhub explain ask_reply_withheld"[:200]
    else:
        assert "next" not in row
    if len(prefix) < 400:
        row["message"] = message[:len(prefix) + 1]
        assert len((json.dumps({"batch_id": None, "rows": [row]}, separators=(",", ":")) + "\n").encode()) > 1000


@READ_ONLY_HOST
def test_withheld_guidance_fresh_replayed_and_queued(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "work"
    workspace.mkdir()
    db = tmp_path / "core.db"
    changed = workspace / "edited.txt"
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, root, **options:
                        CliRuntimeTarget(kind, root, command=[sys.executable, FAKE], timeout_s=120,
                                         env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(changed)}))
    argv = ["--db", str(db), "ask", "cx", "brief", "-w", str(workspace), "--stream", "review",
            "--request-id", "r1", "--json"]
    deliveries = []
    for _ in range(2):
        assert main(argv) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "workspace_changed"
        assert payload["guidance"]["code"] == "ask_reply_withheld"
        assert "edited.txt" in payload["error"]["message"]
        deliveries.append(payload["delivery_id"])
    assert deliveries[0] == deliveries[1]

    store = CoreStore(db)
    first = next(record for record in store.read_records("review") if record.kind == "prompt")
    earlier = store.append_record(stream_id="review", author_peer_id=first.author_peer_id, kind="prompt",
                                  body="Earlier brief", targets=["cx"], metadata=first.metadata,
                                  idempotency_key="queued-fixture", created_at=first.created_at)
    changed.unlink()
    argv[argv.index("r1")] = "r2"
    assert main(argv) == 1
    payload = json.loads(capsys.readouterr().out)
    assert (payload["status"], payload["processed_status"], payload["record_id"]) == (
        "pending_earlier_record", "workspace_changed", earlier.record_id)
    assert payload["guidance"]["code"] == "ask_reply_withheld"


@READ_ONLY_HOST
def test_fresh_baseline_refusal_uses_stored_reason(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "work"
    workspace.mkdir()
    large_file = workspace / "large.txt"
    large_file.write_bytes(b"two bytes over limit")
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 2)
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, root, **options:
                        CliRuntimeTarget(kind, root, command=["must-not-launch"]))
    db = tmp_path / "core.db"
    argv = ["--db", str(db), "ask", "cx", "brief", "-w", str(workspace), "--json",
            "--request-id"]
    assert main([*argv, "r1"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload.get("reason") == "read_only_baseline_partial"
    assert payload["error"]["message"].startswith("Read-only baseline refused: hash_budget ")
    assert f") at {large_file}. " in payload["error"]["message"]
    with closing(sqlite3.connect(db)) as conn:
        detail, = conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='prespawn_failure'",
            (payload["delivery_id"],),
        ).fetchone()
    assert json.loads(detail)["at"] == str(large_file)
    assert payload["guidance"]["code"] == "ask_read_only_refused"

    # A later ask settles the earlier refusal, so the old request can replay it without scanning again.
    assert main([*argv, "r2"]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "read_only_baseline_partial"
    large_file.unlink()
    assert main([*argv, "r1"]) == 1
    replay = json.loads(capsys.readouterr().out)
    assert (replay["delivery_id"], replay["reason"], replay["error"]) == (
        payload["delivery_id"], payload["reason"], payload["error"])
    assert replay["guidance"]["code"] == "ask_read_only_refused"
