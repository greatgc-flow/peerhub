"""#341: `model_ping --peer P --model M` pings one exact model without reading or writing any profile overlay."""
import pytest
import json
import subprocess
from pathlib import Path

from tools import model_ping


@pytest.mark.parametrize("events, verdict", [
    ([{"type": "turn.failed", "error": {"message": "The 'gpt-6.1-sol' model is not supported when using Codex with a ChatGPT account."}}], "REJECTED:"),
    ([{"type": "error", "message": "bad\n\x1b\u2603" + "x" * 200}], "REJECTED:"),
    ([], "NO EVIDENCE"),
    ([{"type": "item.completed", "item": {"type": "agent_message", "text": "PONG"}}], "NO EVIDENCE"),
    ([{"type": "turn.completed"}], "NO EVIDENCE"),
    ([{"type": "item.completed", "item": {"type": "agent_message", "text": ""}}, {"type": "turn.completed"}], "NO EVIDENCE"),
    ([{"type": "item.completed", "item": {"type": "agent_message", "text": "PONG"}}, {"type": "turn.completed"}], "ok"),
    ([{"type": "item.completed", "item": {"type": "agent_message", "text": "PONG"}}, {"type": "turn.completed"},
      {"type": "turn.failed", "error": {"message": "rejected"}}], "REJECTED:"),
])
def test_cx_requires_answer_and_terminal_success(tmp_path, monkeypatch, capsys, events, verdict):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "thread-test.jsonl").write_text(json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.1-sol", "effort": "high"}}), encoding="utf-8")
    stdout = "\n".join(json.dumps(event) for event in [{"type": "thread.started", "thread_id": "thread-test"}, *events])
    monkeypatch.setattr(model_ping, "_run", lambda argv, cwd: subprocess.CompletedProcess(argv, 0, stdout, ""))
    monkeypatch.setattr(model_ping, "_codex_home", lambda: tmp_path)
    assert model_ping.main(["--peer", "cx", "--model", "gpt-6.1-sol", "--effort", "high"]) == (0 if verdict == "ok" else 1)
    out = capsys.readouterr().out
    assert verdict in out
    assert ("answered=gpt-6.1-sol/high" if verdict == "ok" else "answered=-") in out
    assert all(32 <= ord(char) <= 126 for char in out.rstrip("\n"))
    if verdict == "REJECTED:":
        message = out.split("REJECTED:", 1)[1].split("  (no PONG)", 1)[0].strip()
        assert len(message) <= 160
        expected = next(event for event in events if event["type"] in {"error", "turn.failed"})
        if expected.get("error"):
            assert expected["error"]["message"] in message


@pytest.fixture
def no_profiles(monkeypatch):
    from peerhub.extensions.adapters import profiles

    monkeypatch.setattr(profiles, "list_profiles", lambda workspace: pytest.fail("must not read profiles/overlays"))


def test_model_ping_exact_model(no_profiles, monkeypatch, capsys):
    calls = []
    monkeypatch.setitem(model_ping.PINGS, "cc", lambda model, effort, cwd: calls.append((model, effort)) or (True, "claude-x", "ok"))
    assert model_ping.main(["--peer", "cc", "--model", "claude-x", "--effort", "high"]) == 0
    assert calls == [("claude-x", "high")]
    out = capsys.readouterr().out
    assert "PASS" in out and "want=claude-x/high" in out and "answered=claude-x" in out


def test_model_ping_exact_model_mismatch_fails(no_profiles, monkeypatch, capsys):
    monkeypatch.setitem(model_ping.PINGS, "cx", lambda model, effort, cwd: (True, "other/-", "MODEL MISMATCH"))
    assert model_ping.main(["--peer", "cx", "--model", "m1"]) == 1
    assert "FAIL" in capsys.readouterr().out


@pytest.mark.parametrize("effort", [None, "low", "high", "xhigh"])
def test_ag_ping_forwards_the_requested_effort(tmp_path, monkeypatch, effort):
    calls = []

    def run(argv, cwd):
        calls.append(argv)
        (cwd / "agy.log").write_text("selected model gemini-4-neon-high", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"status": "SUCCESS", "response": "PONG"}), "")

    monkeypatch.setattr(model_ping, "_run", run)
    assert model_ping.ping_ag("gemini-4-neon-high", effort, tmp_path)[0]
    argv, = calls
    if effort is None:
        assert "--effort" not in argv
    else:
        assert argv[argv.index("--effort") + 1] == effort


@pytest.mark.parametrize("selected, expected", [
    ("gemini-pro-orchestrator-argon", False),
    ("gemini-pro-orchestrator", True),
])
def test_ag_ping_requires_the_entire_selected_model_token(monkeypatch, selected, expected):
    monkeypatch.setattr(model_ping, "_run", lambda argv, cwd: subprocess.CompletedProcess(
        argv, 0, json.dumps({"status": "SUCCESS", "response": "PONG"}), ""))
    monkeypatch.setattr(Path, "exists", lambda path: True)
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: f"selected model {selected}")
    replied, _, verdict = model_ping.ping_ag("gemini-pro-orchestrator", None, Path("."))
    assert replied and verdict.startswith("ok") is expected


@pytest.mark.parametrize("log", [
    pytest.param("selected model gemini-4-hydrogen-medium\n", id="agy-1.5.21"),
    pytest.param(
        'I1202 20:59:20.364582  1 printmode.go:209] Print mode: starting (promptLength=32, '
        'model="gemini-4-hydrogen-medium", conversationID="")\n'
        'I1202 20:59:22.474798  1 model_resolver.go:107] Resolving model gemini-4-hydrogen-medium\n'
        'I1202 20:59:22.474798  1 model_config_manager.go:375] '
        'Propagating selected model override to backend: label="Gemini 4 Hydrogen (Medium)"\n'
        'I1202 20:59:23.825446  1 model_resolver.go:107] Resolving model gemini-4-hydrogen-medium\n',
        id="agy-1.5.22",
    ),
])
def test_ag_ping_reads_both_cli_log_shapes(monkeypatch, log):
    cwd = Path(__file__).parent
    log_path = cwd / "agy.log"

    def run(argv, work_dir):
        assert work_dir == cwd and argv[argv.index("--log-file") + 1] == str(log_path)
        return subprocess.CompletedProcess(argv, 0, '{"status":"SUCCESS","response":"PONG"}', "")

    def read(path, **_):
        assert path == log_path
        return log

    monkeypatch.setattr(model_ping, "_run", run)
    monkeypatch.setattr(Path, "exists", lambda path: path == log_path)
    monkeypatch.setattr(Path, "read_text", read)
    assert model_ping.ping_ag("gemini-4-hydrogen-medium", None, cwd) == (True, "gemini-4-hydrogen-medium", "ok (log)")


@pytest.mark.parametrize("log,expected", [
    ("requested model gemini-4-hydrogen-high", "NO EVIDENCE"),
    ("requested model gemini-4-hydrogen-high\nselected model gemini-4-neon-high", "MODEL MISMATCH"),
    ("selection audit: requested selected model gemini-4-hydrogen-high", "NO EVIDENCE"),
    ("selected model gemini-4-hydrogen-high\nselected model gemini-4-neon-high", "CONFLICTING"),
    ("selected model gemini-4-hydrogen-high\nselected model fallback_model", "CONFLICTING"),
    ("selected model fallback_model\nselected model gemini-4-hydrogen-high", "CONFLICTING"),
    ("selected model gemini-4-hydrogen-high\nselected model fallback model (retry)", "CONFLICTING"),
    ("selected model fallback_model", "MODEL MISMATCH"),
    ("selected model gemini-4-hydrogen-high\nselected model gemini-4-hydrogen-high", "ok"),
    ("selected model .gemini-4-hydrogen-high.\nselected model gemini-4-hydrogen-high", "ok"),
    ("selected model gemini-4-hydrogen-high.other.", "MODEL MISMATCH"),
    ('I1202 20:59:20.364582  1 printmode.go:209] Print mode: starting (model="gemini-4-hydrogen-high")', "NO EVIDENCE"),
    ("I1202 20:59:22.474798  1 printmode.go:209] Resolving model gemini-4-hydrogen-high", "NO EVIDENCE"),
    ("I1202 20:59:22.474798  1 model_resolver.go:107] Resolving model gemini-4-neon-high", "MODEL MISMATCH"),
    ("I1202 20:59:22.474798  1 model_resolver.go:107] Resolving model gemini-4-hydrogen-high\n"
     "I1202 20:59:23.825446  1 model_resolver.go:107] Resolving model fallback_model", "CONFLICTING"),
])
def test_ag_ping_fails_closed_without_unambiguous_selection(monkeypatch, capsys, log, expected):
    from contextlib import nullcontext

    monkeypatch.setattr(model_ping.tempfile, "TemporaryDirectory", lambda **_: nullcontext("."))
    monkeypatch.setattr(model_ping, "_run", lambda argv, cwd: subprocess.CompletedProcess(
        argv, 0, json.dumps({"status": "SUCCESS", "response": "PONG"}), ""))
    monkeypatch.setattr(Path, "exists", lambda path: True)
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: log)
    assert model_ping.main(["--peer", "ag", "--model", "gemini-4-hydrogen-high"]) == (0 if expected == "ok" else 1)
    assert expected in capsys.readouterr().out


def test_default_ping_skips_profiles_without_cli_handlers(monkeypatch, capsys):
    from peerhub.extensions.adapters import profiles

    monkeypatch.setattr(profiles, "list_profiles", lambda *_: [
        {"profile": f"{peer}.standard", "fields": {"selection_mode": {"value": "pinned"},
                                                   "model": {"value": f"{peer}-model"}, "effort": {"value": None}}}
        for peer in ("cc", "ca", "oa", "ga")
    ])
    def ping_one(peer, profile, model, effort):
        assert peer in model_ping.PINGS
        print(f"PASS {profile}")
        return 0

    monkeypatch.setattr(model_ping, "_ping_one", ping_one)
    assert model_ping.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[0].startswith("PASS")
    assert lines[1].startswith("SKIP") and all(f"{peer}.standard" in lines[1] for peer in ("ca", "oa", "ga"))


@pytest.mark.parametrize("requested,exit_code,called", [
    ([], 0, ["cx.standard"]),
    (["ag.default"], 1, []),
    (["--peer", "ag"], 1, []),  # an explicit peer with nothing runnable is a failed request, not a pass
    (["--peer", "cx"], 0, ["cx.standard"]),
    (["oa.standard"], 1, []),
    (["ag.default", "cx.standard"], 0, ["cx.standard"]),
])
def test_ping_skips_cli_defaults_and_requires_an_explicit_runnable_target(monkeypatch, capsys, requested, exit_code, called):
    from peerhub.extensions.adapters import profiles

    monkeypatch.setattr(profiles, "list_profiles", lambda *_: [
        {"profile": name, "fields": {"model": {"value": model}, "effort": {"value": None},
                                     "selection_mode": {"value": "pinned" if model else "cli_default"}}}
        for name, model in [("ag.default", None), ("cx.standard", "cx-model"), ("oa.standard", "oa-model")]
    ])
    launched = []
    monkeypatch.setattr(model_ping, "_ping_one", lambda peer, profile, *args: launched.append(profile) or 0)
    assert model_ping.main(requested) == exit_code
    assert launched == called
    out = capsys.readouterr().out
    if not requested or "ag.default" in requested:
        assert "SKIP  no pinned model: ag.default" in out


@pytest.mark.parametrize("argv", [["--model", "m"], ["--model", "m", "--peer", "cc", "cc.standard"], ["--peer", "cc", "--effort", "high"]])
def test_model_ping_model_option_validation(argv, no_profiles, monkeypatch, capsys):
    monkeypatch.setattr(model_ping, "PINGS", {"cc": lambda *a: pytest.fail("must not call CLI")})
    with pytest.raises(SystemExit) as exc:
        model_ping.main(argv)
    assert exc.value.code == 2 and capsys.readouterr().err
