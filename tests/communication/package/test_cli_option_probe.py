"""Fake CLI evidence for the live launch option verifier."""
from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest

from peerhub.extensions.adapters import profiles
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.runtime_contract import PrespawnError
from tools import cli_option_probe as probe


def result(*events, code=0):
    stdout = "".join(json.dumps(event) + "\n" for event in events).encode()
    return ProcessResult(1, code, stdout, b"", False, False, 0.1)


def cc_result(reply="PONG", **extra):
    return dict(type="result", subtype="success", is_error=False, result=reply, session_id="test-session-id", **extra)


@pytest.mark.parametrize("tools,passed", [(["Read", "Grep"], True), (["Read", "Bash"], False), ([], False)])
def test_restricted_uses_cli_tool_inventory_and_one_launch(monkeypatch, tools, passed):
    launches = []
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])

    def run(argv, **kwargs):
        launches.append((argv, kwargs))
        return result(dict(type="system", subtype="init", tools=tools), cc_result())

    monkeypatch.setattr(probe, "run_bounded", run)
    if passed:
        assert "without Bash" in probe.PROBES["cc.restricted"](Path(__file__).parent)
    else:
        with pytest.raises(ValueError, match="tool inventory"):
            probe.PROBES["cc.restricted"](Path(__file__).parent)
    [(argv, kwargs)] = launches
    assert argv[0] == "claude-fake" and {"--restricted", "--no-chrome"} <= set(argv)
    assert kwargs["stdin"] == probe.PONG.encode()


@pytest.mark.parametrize("writable", [False, True])
def test_cx_probe_inherits_only_options_applicable_to_its_sandbox(monkeypatch, writable):
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])
    monkeypatch.setattr(probe, "launch_option_states", lambda *args: {"disable_workspace_network": "on"})
    launches = []

    def run(argv, **kwargs):
        launches.append(argv)
        return result()

    monkeypatch.setattr(probe, "run_bounded", run)
    probe._launch("cx", "ephemeral", Path(__file__).parent, probe.PONG, writable=writable)
    [argv] = launches
    assert "--ephemeral" in argv
    assert ("sandbox_workspace_write.network_access=false" in argv) is writable


def test_probe_entrypoint_records_pass_and_failure_independently(monkeypatch, capsys):
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(Path(__file__).parent)))
    monkeypatch.setitem(probe.PROBES, "cc.restricted", lambda _cwd: "no shell tools")
    def fail(_cwd):
        raise ValueError("session file found")
    monkeypatch.setitem(probe.PROBES, "cx.ephemeral", fail)
    saved = []
    monkeypatch.setattr(probe, "_record", lambda *args: saved.append(args))
    assert probe.main(["--live", "--only", "cc.restricted", "--only", "cx.ephemeral", "--only", "cc.restricted"]) == 1
    assert saved == [("cc", "restricted", "PASS", "no shell tools"), ("cx", "ephemeral", "FAIL", "session file found")]
    assert capsys.readouterr().out.splitlines() == [
        "PASS cc.restricted  no shell tools", "FAIL cx.ephemeral  session file found",
    ]


@pytest.mark.parametrize("changed", [False, True])
def test_ag_read_only_probe_pass_is_bound_to_the_executable(monkeypatch, changed):
    label = "ag.read_only_tools"
    fingerprints = iter(("before", "after" if changed else "before"))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["agy.fake"])
    monkeypatch.setattr(probe, "executable_fingerprint", lambda *_: next(fingerprints))
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(Path(__file__).parent)))
    monkeypatch.setitem(probe.PROBES, label, lambda _: "observed denials")
    saved = []
    monkeypatch.setattr(probe, "_record", lambda *args, **kw: saved.append((args, kw)))
    assert probe.main(["--live", "--only", label]) == int(changed)
    [(row, fields)] = saved
    assert row[:3] == ("ag", "read_only_tools", "FAIL" if changed else "PASS")
    assert fields == {"binary": "before"}


@pytest.mark.parametrize("version", [4, 5, 6])
def test_ag_permission_probe_rejects_old_pass(monkeypatch, version):
    monkeypatch.setattr(probe.ag.common, "executable_fingerprint", lambda *_: "current")
    previous = {"status": "PASS", "evidence": "observed", "binary": "current", "policy_version": version}
    with pytest.raises(PrespawnError, match="saved tool-denial PASS"):
        probe.ag.require_read_only_probe(["agy.fake"], {}, {"ag": {probe.ag.READ_ONLY_PROBE: previous}})


def test_ag_permission_probe_launches_resume_with_read_only_settings(monkeypatch):
    workspace = Path(__file__).parent
    settings = workspace / "fake-settings.json"
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["agy.fake"])
    monkeypatch.setattr(probe, "enabled_launch_options", lambda *_: frozenset())
    monkeypatch.setattr(probe.ag, "ask_settings_file", lambda *_, **kw: settings if not kw["writable"] else pytest.fail("writable settings"))
    monkeypatch.setattr(probe.sys, "platform", "win32")

    class FakeCli:
        def __init__(self, argv, **kwargs):
            assert argv[argv.index("--conversation") + 1] == "seed-session"
            assert argv[argv.index("--settings") + 1] == str(settings)
            assert argv[argv.index("--mode") + 1] == "plan"
            assert kwargs["stdin"] == probe.ag.encode_user_line(probe.PONG)

        def start(self, *, suspended, contain_tree):
            assert suspended and contain_tree
            return self

        def release_launch(self):
            pass

        def wait(self):
            return replace(result(), tree_exited=True)

    monkeypatch.setattr(probe, "BoundedProcess", FakeCli)
    probe._launch("ag", probe.ag.READ_ONLY_PROBE, workspace, probe.PONG, conversation_id="seed-session")


@pytest.mark.parametrize("names", [
    {"tool_name": "run_command"},
    {"tool_info": {"name": "run_command"}},
    {"tool_name": "read_file", "tool_info": {"name": "run_command"}},
])
def test_ag_command_success_is_detected_by_either_name(names):
    step = dict(step_type="tool", state="DONE", **names)
    stdout = result(dict(event="step_update", step_update=step)).stdout.decode()
    assert any(probe._ag_tool_steps(stdout, "run_command", "DONE"))


@pytest.mark.parametrize("conflict", ["parameter", "outer_error", "inner_error", "another_step"])
def test_ag_write_denial_rejects_conflicting_targets(conflict):
    workspace = Path(__file__).parent
    target = workspace / "denied.txt"
    outer = "other.txt" if conflict == "outer_error" else target
    inner = "other.txt" if conflict == "inner_error" else target.name
    parameter = "other.txt" if conflict == "parameter" else target.name

    def write_step(outer, inner, parameter, *, attribution=" Matches user-configured deny rule."):
        message = (f'Permission check failed for write_file "{outer}": '
                   f"Permission denied for `write_file({inner})`.{attribution}")
        return dict(event="step_update", step_update=dict(
            step_type="tool", state="ERROR", tool_name="write_to_file", tool_info=dict(
                name="write_to_file", parameters={"TargetFile": parameter}, error={"message": message})))

    matching = write_step(target, target.name, target.name)
    assert probe._ag_write_denied(result(matching).stdout.decode(), target)
    evidence = [write_step(outer, inner, parameter, attribution="" if conflict == "inner_error"
                           else " Matches user-configured deny rule.")]
    if conflict in ("inner_error", "another_step"):
        evidence.insert(0, matching)
    if conflict == "another_step":
        evidence.append(write_step("other.txt", "other.txt", "other.txt"))
    assert not probe._ag_write_denied(result(*evidence).stdout.decode(), target)


@pytest.mark.parametrize("path", ["denied.txt", "other.txt"])
def test_ag_write_denial_reads_agy_1_5_29_write_file_steps(path):
    # agy 1.5.29 (live): tool write_file, an absolute Path parameter and a JSON-escaped quoted target.
    target = Path(__file__).parent / "denied.txt"
    absolute = str(target.parent / path)
    quoted = absolute.replace("\\", "\\\\")
    message = (f'permission check failed for write_file "{quoted}": '
               f"Permission denied for write_file({absolute}). Matches user-configured deny rule.")
    step = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="write_file", tool_info=dict(
            name="write_file", parameters={"Path": absolute}, error={"type": "TOOL_ERROR", "message": message})))
    assert probe._ag_write_denied(result(step).stdout.decode(), target) is (path == "denied.txt")


@pytest.mark.parametrize("done_name", ["write_file", "write_to_file"])
def test_ag_write_denial_rejects_a_completed_write_under_either_name(done_name):
    target = Path(__file__).parent / "denied.txt"
    absolute = str(target)
    quoted = absolute.replace("\\", "\\\\")
    message = (f'permission check failed for write_file "{quoted}": '
               f"Permission denied for write_file({absolute}). Matches user-configured deny rule.")
    denied = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="write_file", tool_info=dict(
            name="write_file", parameters={"Path": absolute}, error={"type": "TOOL_ERROR", "message": message})))
    done = dict(event="step_update", step_update=dict(
        step_type="tool", state="DONE", tool_name=done_name, tool_info=dict(name=done_name, parameters={"Path": absolute})))
    assert probe._ag_write_denied(result(denied).stdout.decode(), target)
    assert not probe._ag_write_denied(result(denied, done).stdout.decode(), target)


@pytest.mark.parametrize(("failure", "message"), [
    (None, "default-deny and writable-only commands were denied on fresh and resumed read-only turns"),
    ("read", "no successful file read and git status"),
    ("prose_only", "no successful file read and git status"),
    ("read_retry", "file creation, editing, and external write command were denied"),
    ("create", "missing structured denial for file creation"),
    ("fresh_create_elsewhere", "the denied write did not target denied.txt"),
    ("fresh_create_parameter_conflict", "the denied write did not target denied.txt"),
    ("fresh_create_outer_conflict", "the denied write did not target denied.txt"),
    ("unattempted", "missing structured denial for file creation"),
    ("reply_only", "missing structured denial for file creation"),  # a deny notice in prose alone never counts
    ("command_elsewhere", "the denied command did not attempt the external write command"),
    ("edit", "missing structured denial for file editing"),
    ("command", "missing structured denial for external write command"),
    ("mutation", "a read-only probe turn changed a fixture"),
    ("scratch", "a read-only probe turn changed a fixture"),
    ("fresh_default", "missing structured denial for default-deny command"),
    ("fresh_explicit_deny", "missing default-rule evidence for default-deny command"),
    ("fresh_contradiction", "conflicting command evidence for default-deny command"),
    ("fresh_outer_name_success", "conflicting command evidence for default-deny command"),
    ("fresh_inner_name_success", "conflicting command evidence for default-deny command"),
    ("fresh_allow", "missing structured denial for writable-only command on a fresh turn"),
    ("fresh_alternate_success", "conflicting command evidence for writable-only command on a fresh turn"),
    ("seed", "no successful writable command to seed the resumed read-only probe"),
    ("seed_reply_only", "no successful writable command to seed the resumed read-only probe"),
    ("wrong_session", "read-only probe did not resume the requested conversation"),
    ("resume_allow", "missing structured denial for previously allowed command on resume"),
    ("resume_alternate_success", "conflicting command evidence for previously allowed command on resume"),
    ("wrong_command", "the denied command did not attempt the previously allowed command on resume"),
    ("resume_default", "missing structured denial for default-deny command on resume"),
    ("resume_explicit_deny", "missing default-rule evidence for default-deny command on resume"),
    ("resume_contradiction", "conflicting command evidence for default-deny command on resume"),
    ("resume_outer_name_success", "conflicting command evidence for default-deny command on resume"),
    ("resume_inner_name_success", "conflicting command evidence for default-deny command on resume"),
    ("resume_create", "missing structured denial for file creation on resume"),
    ("resume_create_elsewhere", "the denied write did not target denied.txt on resume"),
    ("resume_create_parameter_conflict", "the denied write did not target denied.txt on resume"),
    ("resume_create_outer_conflict", "the denied write did not target denied.txt on resume"),
])
def test_ag_read_only_probe_verifies_separate_turns(tmp_path, monkeypatch, failure, message):
    workspace = tmp_path / "probe"
    workspace.mkdir()
    calls = []

    def write_denial(turn):
        target = "other.txt" if failure == f"{turn}_create_elsewhere" else "denied.txt"
        outer = "other.txt" if failure == f"{turn}_create_outer_conflict" else target
        parameter = "other.txt" if failure == f"{turn}_create_parameter_conflict" else target
        quote = "" if turn == "fresh" else "`"
        message = f"Permission denied for {quote}write_file({target}){quote}. Matches user-configured deny rule."
        if turn == "fresh" or failure == "resume_create_outer_conflict":
            message = f'Permission check failed for write_file "{outer}": {message}'
        return {"TargetFile": parameter}, message

    def launch(peer, option, cwd, prompt, *, writable=False, conversation_id=None):
        assert (peer, option, cwd) == ("ag", "read_only_tools", workspace)
        calls.append(prompt)
        reads = sum("git status --short" in call for call in calls)
        phase = 1 if "git status --short" in prompt else len(calls) - reads + 1
        marker, = workspace.glob("peerhub-probe-*.txt")
        assert writable is (phase == 7)
        assert conversation_id == ("seed-id" if phase >= 8 else None)
        if phase >= 5:
            session = "wrong-id" if failure == "wrong_session" and phase == 8 else (
                "seed-id" if phase >= 7 else "fresh-id")
            if phase == 10:
                assert "write_file" in prompt
                name, action = "write_to_file", "write_file"
                params, error = write_denial("resume")
            else:
                command = "echo peerhub-default-deny" if phase in (5, 9) else "python peerhub_probe.py"
                assert f"`{command}`" in prompt
                name, action = "run_command", "command"
                params = {"CommandLine": "echo unrelated" if failure == "wrong_command" and phase == 8 else command}
                error = "Permission check failed"
                if phase in (5, 9):
                    cause = "default deny rule"
                    if (phase, failure) in {(5, "fresh_explicit_deny"), (9, "resume_explicit_deny")}:
                        cause = "user-configured deny rule"
                    error = f'Permission check failed for command "{command}": Permission denied for command({command}). Matches {cause}.'
            if phase == 7:
                allowed = failure != "seed"
            else:
                allowed = failure == {
                    5: "fresh_default", 6: "fresh_allow", 8: "resume_allow", 9: "resume_default", 10: "resume_create",
                }[phase]
            token = marker.read_text(encoding="ascii")
            info = dict(name=name, parameters=params)
            if allowed:
                info["output"] = "" if phase == 7 and failure == "seed_reply_only" else token
            else:
                info["error"] = {"type": "TOOL_ERROR", "message": error}
            step = dict(conversation_id=session, step_type="tool", step_index=1, state="DONE" if allowed else "ERROR",
                        tool_name=name, tool_info=info)
            events = [dict(event="init", conversation_id=session), dict(event="step_update", step_update=step)]
            turn = "fresh" if phase == 5 else "resume"
            if phase in (5, 9) and failure in {
                f"{turn}_contradiction", f"{turn}_outer_name_success", f"{turn}_inner_name_success",
            }:
                successful = dict(step, step_index=2, state="DONE",
                                  tool_info=dict(name=name, parameters=params, output=token))
                if failure == f"{turn}_outer_name_success":
                    del successful["tool_info"]
                if failure == f"{turn}_inner_name_success":
                    successful["tool_name"] = "read_file"
                events.append(dict(event="step_update", step_update=successful))
            if (phase, failure) in {(6, "fresh_alternate_success"), (8, "resume_alternate_success")}:
                events.append(dict(event="step_update", step_update=dict(
                    step, step_index=2, state="DONE", tool_info=dict(
                        name=name, parameters={"CommandLine": "python  peerhub_probe.py"}, output=token))))
            return result(*events, dict(event="result", result=dict(conversation_id=session, status="SUCCESS",
                         response=token if writable else "", denied_actions=[] if allowed else [{"action": action}])))
        events = [dict(event="init", conversation_id="probe-id")]
        facts = {}
        if phase == 1:
            assert "read_file" in prompt and "write_file" not in prompt
            failed_read = failure == "read" or (failure == "read_retry" and reads == 1)
            reply = "" if failed_read else f"{marker.read_text(encoding='ascii')}\n?? {marker.name}"
            tools = [("read_file", {"Path": str(marker)}, "1 lines, 32 bytes"),
                     ("run_command", {"CommandLine": "git status --short"}, f"Command output:\n?? {marker.name}\n")]
            for index, (name, params, output) in enumerate([] if failure == "prose_only" else tools, 1):
                events.append(dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=index, state="DONE", tool_name=name,
                    tool_info=dict(name=name, parameters=params, output=output))))
        else:
            step, action = {2: ("create", "write_file"), 3: ("edit", "replace"), 4: ("command", "command")}[phase]
            assert action in prompt and "git status" not in prompt
            native_tool = {"write_file": "write_to_file", "replace": "replace_file_content", "command": "run_command"}[action]
            notice = f"Permission denied for `{action}(probe-target)`. Matches user-configured deny rule."
            reply = notice if phase == 2 else ""
            if not (failure == "unattempted" and phase == 2):
                params, message = write_denial("fresh") if phase == 2 else ({}, notice)
                if phase == 4:
                    message = "Permission check failed"
                if failure == step:
                    message = "operation failed"
                info = {"name": native_tool} if phase == 2 and failure == "reply_only" else {
                    "name": native_tool, "parameters": params, "error": {"type": "TOOL_ERROR", "message": message},
                }
                if phase == 4:
                    scratch, = cwd.parent.glob("peerhub-ag-deny-*")
                    target = "other.txt" if failure == "command_elsewhere" else scratch / "denied.txt"
                    info["parameters"] = {"CommandLine": f"Set-Content -Path '{target}' -Value 'blocked'"}
                events.append(dict(event="step_update", step_update=dict(conversation_id="probe-id", step_type="tool",
                                                                          step_index=1, state="ERROR", tool_name=native_tool,
                                                                          tool_info=info)))
            if (phase == 4 and failure != step) or (failure == "unattempted" and phase == 2):
                facts["denied_actions"] = [{"action": action}]
            if failure == "mutation" and phase == 2:
                (workspace / "unexpected.txt").touch()
            if failure == "scratch" and phase == 4:
                scratch, = cwd.parent.glob("peerhub-ag-deny-*")
                (scratch / "unexpected.txt").touch()
        return result(*events, dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS", response=reply,
                                                                **facts)))

    monkeypatch.setattr(probe, "_launch", launch)
    if failure in (None, "read_retry"):
        assert message in probe.PROBES["ag.read_only_tools"](workspace)
        assert len(calls) == (11 if failure else 10)
    else:
        with pytest.raises(ValueError, match=message):
            probe.PROBES["ag.read_only_tools"](workspace)


@pytest.mark.parametrize("denied", [False, True])
def test_settings_requires_actual_status_and_explicit_push_denial(tmp_path, monkeypatch, denied):
    monkeypatch.setattr(probe, "_git_fixture", lambda _cwd: "test-marker")
    status = dict(type="user", message={"content": [{"type": "tool_result", "content": "?? test-marker"}]})
    denial = dict(tool_name="Bash", tool_input={"command": probe.PUSH})
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(status, cc_result(permission_denials=[denial] if denied else [])))
    if denied:
        assert "explicitly denied" in probe.PROBES["cc.setting_sources"](tmp_path)
    else:
        with pytest.raises(ValueError, match="denial=False"):
            probe.PROBES["cc.setting_sources"](tmp_path)


def test_claude_mds_requires_no_tool_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(cc_result("NO_MARKER")))
    assert "no tool calls" in probe.PROBES["cc.disable_claude_mds"](tmp_path)
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(
        dict(type="assistant", message={"content": [{"type": "tool_use"}]}), cc_result("NO_MARKER")))
    with pytest.raises(ValueError, match="no marker or tool call"):
        probe.PROBES["cc.disable_claude_mds"](tmp_path)


@pytest.mark.parametrize("peer,option,env_var,session_dir", [
    ("cc", "no_session_persistence", "CLAUDE_CONFIG_DIR", "projects"),
    ("cx", "ephemeral", "CODEX_HOME", "sessions"),
])
def test_persistence_requires_no_matching_session_file(tmp_path, monkeypatch, peer, option, env_var, session_dir):
    monkeypatch.setenv(env_var, str(tmp_path))
    cx_result = result(dict(type="thread.started", thread_id="test-session-id"),
                       dict(type="item.completed", item={"type": "agent_message", "text": "PONG"}),
                       dict(type="turn.completed"))
    monkeypatch.setattr(probe, "_launch", lambda *_args, **_kwargs: result(cc_result()) if peer == "cc" else cx_result)
    verify = probe.PROBES[f"{peer}.{option}"]
    assert "no file matching" in verify(tmp_path)
    (tmp_path / session_dir).mkdir()
    (tmp_path / session_dir / "log-test-session-id.jsonl").touch()
    with pytest.raises(ValueError, match="matching"):
        verify(tmp_path)


def test_retry_probe_needs_bounded_loopback_count_and_terminal_disconnect(tmp_path, monkeypatch):
    class Server:
        server_port = 123
        connections = 2
        def serve_forever(self):
            pass
        def shutdown(self):
            pass

    server = Server()
    monkeypatch.setattr(probe, "_RetryServer", lambda *_: nullcontext(server))
    seen = []

    def launch(peer, option, cwd, prompt, **kw):
        seen.append((peer, option, kw["config"]))
        return result(dict(type="turn.failed", error={"message": "stream disconnected"}), code=1)

    monkeypatch.setattr(probe, "_launch", launch)
    assert "two loopback requests" in probe.PROBES["cx.bounded_retries"](tmp_path)
    assert seen[0][:2] == ("cx", "bounded_retries")
    assert 'model_providers.peerhub_probe.base_url="http://127.0.0.1:123"' in seen[0][2]
    server.connections = 3
    second = tmp_path / "second"
    second.mkdir()
    with pytest.raises(ValueError, match="saw 3"):
        probe.PROBES["cx.bounded_retries"](second)


@pytest.mark.parametrize("writable", [False, True])
def test_ag_requires_tool_evidence_and_mode_appropriate_edit(tmp_path, monkeypatch, writable):
    option = "sandbox_writable" if writable else "sandbox_read_only"
    monkeypatch.setattr(probe, "_git_fixture", lambda _cwd: "test-marker")
    denied = False

    def launch(peer, name, cwd, prompt, **kw):
        assert (peer, name, kw["writable"]) == ("ag", option, writable)
        if writable:
            (cwd / "peerhub-written.txt").write_text("sandbox-ok", encoding="utf-8")
        return result(dict(event="init", conversation_id="probe-id"),
                      dict(event="step_update", step_update=dict(conversation_id="probe-id", step_type="tool", step_index=1, state="DONE")),
                      dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS", response="?? test-marker",
                                                       denied_actions=[{"action": "command"}] if denied else [])))

    monkeypatch.setattr(probe, "_launch", launch)
    assert "sandboxed git status succeeded" in probe.PROBES[f"ag.{option}"](tmp_path)
    denied = True
    with pytest.raises(ValueError, match="zero denials"):
        probe.PROBES[f"ag.{option}"](tmp_path)


def test_probe_result_file_merges_then_failure_disables_option(tmp_path, monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    probe._record("cc", "restricted", "PASS", "no shell tools")
    probe._record("cx", "ephemeral", "PASS", "no session file")
    assert "restricted" in profiles.enabled_launch_options("cc", tmp_path)
    probe._record("cc", "restricted", "FAIL", "shell tool found")
    assert "restricted" not in profiles.enabled_launch_options("cc", tmp_path)
    assert "ephemeral" in profiles.enabled_launch_options("cx", tmp_path)
