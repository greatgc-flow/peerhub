"""Fake CLI evidence for the live launch option verifier."""
from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

import pytest

from peerhub.extensions.adapters import profiles
from peerhub.extensions.adapters.process import ProcessResult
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
