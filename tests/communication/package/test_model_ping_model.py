"""#341: `model_ping --peer P --model M` pings one exact model without resolving a named binding."""
import pytest
import json
import subprocess
from pathlib import Path

from peerhub.extensions.adapters.common import CliVersion
from tools import model_ping, profile_evidence


@pytest.fixture(autouse=True)
def fake_probe_environment(monkeypatch):
    from contextlib import nullcontext

    attempts = []
    monkeypatch.setattr(model_ping, "enabled_launch_options", lambda peer, workspace: frozenset())
    monkeypatch.setattr(model_ping, "real_command", lambda peer, root: [peer])
    monkeypatch.setattr(model_ping, "executable_fingerprint", lambda *args: "test-executable")
    monkeypatch.setattr(model_ping, "run_provider_version", lambda *args, **kwargs: CliVersion("1.2.3"))
    monkeypatch.setattr(model_ping.tempfile, "TemporaryDirectory", lambda **kwargs: nullcontext("."))
    monkeypatch.setattr(model_ping, "record_attempt", lambda path, attempt: attempts.append(attempt))
    return attempts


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
    monkeypatch.setattr(model_ping, "_run", lambda peer, command, argv, cwd, options: subprocess.CompletedProcess(argv, 0, stdout, ""))
    monkeypatch.setattr(model_ping, "_codex_home", lambda: tmp_path)
    assert model_ping.main(["--peer", "cx", "--model", "gpt-6.1-sol", "--effort", "high"]) == (0 if verdict == "ok" else 1)
    out = capsys.readouterr().out
    assert ("PONG" if verdict == "ok" else verdict) in out
    assert "answered=gpt-6.1-sol/high" in out
    assert all(32 <= ord(char) <= 126 for char in out.rstrip("\n"))
    if verdict == "REJECTED:":
        message = out.split("REJECTED:", 1)[1].strip()
        assert len(message) <= 200
        expected = next(event for event in events if event["type"] in {"error", "turn.failed"})
        if expected.get("error"):
            assert expected["error"]["message"] in message


@pytest.fixture
def no_profiles(monkeypatch):
    monkeypatch.setattr(model_ping, "list_profiles", lambda *a, **kw: pytest.fail("must not resolve profiles"))


def test_model_ping_exact_model(no_profiles, monkeypatch, capsys):
    calls = []
    monkeypatch.setitem(model_ping.PINGS, "cc", lambda model, effort, cwd, command, options: calls.append((model, effort)) or model_ping.Observation("claude-x", replied=True))
    assert model_ping.main(["--peer", "cc", "--model", "claude-x", "--effort", "high"]) == 0
    assert calls == [("claude-x", "high")]
    out = capsys.readouterr().out
    assert "PASS" in out and "want=claude-x/high" in out and "answered=claude-x" in out


def test_model_ping_exact_model_mismatch_fails(no_profiles, monkeypatch, capsys):
    monkeypatch.setitem(model_ping.PINGS, "cx", lambda *args: model_ping.Observation("other", replied=True))
    assert model_ping.main(["--peer", "cx", "--model", "m1"]) == 1
    assert "MISMATCH" in capsys.readouterr().out


@pytest.mark.parametrize("observed_effort,expected", [("low", "mismatch"), (None, "pending-quota")])
def test_cx_quota_refusal_preserves_observed_effort_mismatch(monkeypatch, observed_effort, expected):
    monkeypatch.setattr(model_ping, "_codex_selection", lambda thread: ("model-x", observed_effort))
    events = [
        {"type": "thread.started", "thread_id": "thread-test"},
        {"type": "turn.failed", "error": {"message": "429: Third-party quota reached"}},
    ]
    stdout = "\n".join(json.dumps(event) for event in events)
    monkeypatch.setattr(model_ping, "_run", lambda *args: subprocess.CompletedProcess("cx", 1, stdout, ""))

    attempt = model_ping.probe("cx", None, "model-x", "high")
    assert attempt["observed"] == {"model": "model-x", "effort": observed_effort}
    assert attempt["outcome"] == expected
    assert "Third-party quota reached" in attempt["provider_cause"]


@pytest.mark.parametrize("identity,version,expected", [
    (None, "1.2.3", "fail"),
    ("test-executable", None, "fail"),
    ("test-executable", "1.2.3", "pending-quota"),
])
def test_quota_pending_requires_cli_identity_and_version(monkeypatch, identity, version, expected):
    monkeypatch.setattr(model_ping, "executable_fingerprint", lambda *args: identity)
    monkeypatch.setattr(model_ping, "run_provider_version", lambda *args, **kwargs: CliVersion(version))
    monkeypatch.setitem(model_ping.PINGS, "cx", lambda *args: model_ping.Observation(
        "model-x", "high", quota=True, cause="429: Third-party quota reached",
    ))

    attempt = model_ping.probe("cx", None, "model-x", "high")
    assert attempt["cli"]["identity"] == identity and attempt["cli"]["version"] == version
    assert attempt["outcome"] == expected
    if expected == "fail":
        assert "NO EVIDENCE of CLI identity or version" in attempt["provider_cause"]


@pytest.mark.parametrize("effort", [None, "low", "high", "xhigh"])
def test_ag_ping_forwards_the_requested_effort(tmp_path, monkeypatch, effort):
    calls = []

    def run(peer, command, argv, cwd, options):
        calls.append(argv)
        (cwd / "agy.log").write_text("selected model gemini-4-neon-high", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"status": "SUCCESS", "response": "PONG"}), "")

    monkeypatch.setattr(model_ping, "_run", run)
    assert model_ping.ping_ag("gemini-4-neon-high", effort, tmp_path, ["agy"], frozenset()).replied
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
    monkeypatch.setattr(model_ping, "_run", lambda peer, command, argv, cwd, options: subprocess.CompletedProcess(
        argv, 0, json.dumps({"status": "SUCCESS", "response": "PONG"}), ""))
    monkeypatch.setattr(Path, "exists", lambda path: True)
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: f"selected model {selected}")
    observed = model_ping.ping_ag("gemini-pro-orchestrator", None, Path("."), ["agy"], frozenset())
    assert observed.replied and (observed.model == "gemini-pro-orchestrator") is expected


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

    def run(peer, command, argv, work_dir, options):
        assert work_dir == cwd and argv[argv.index("--log-file") + 1] == str(log_path)
        return subprocess.CompletedProcess(argv, 0, '{"status":"SUCCESS","response":"PONG"}', "")

    def read(path, **_):
        assert path == log_path
        return log

    monkeypatch.setattr(model_ping, "_run", run)
    monkeypatch.setattr(Path, "exists", lambda path: path == log_path)
    monkeypatch.setattr(Path, "read_text", read)
    assert model_ping.ping_ag("gemini-4-hydrogen-medium", None, cwd, ["agy"], frozenset()) == model_ping.Observation(
        "gemini-4-hydrogen-medium", replied=True
    )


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
    monkeypatch.setattr(model_ping, "_run", lambda peer, command, argv, cwd, options: subprocess.CompletedProcess(
        argv, 0, json.dumps({"status": "SUCCESS", "response": "PONG"}), ""))
    monkeypatch.setattr(Path, "exists", lambda path: True)
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: log)
    assert model_ping.main(["--peer", "ag", "--model", "gemini-4-hydrogen-high"]) == (0 if expected == "ok" else 1)
    assert ("PONG" if expected == "ok" else expected) in capsys.readouterr().out


def test_default_ping_skips_profiles_without_cli_handlers(monkeypatch, capsys):
    monkeypatch.setattr(model_ping, "list_profiles", lambda *a, **kw: [
        {"profile": f"{peer}.standard", "fields": {"selection_mode": {"value": "pinned"},
                                                   "model": {"value": f"{peer}-model"}, "effort": {"value": None}, "alias_of": {"value": None}}}
        for peer in ("cc", "ca", "oa", "ga")
    ])
    def ping_one(peer, profile, model, effort, *args, **kwargs):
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
    monkeypatch.setattr(model_ping, "list_profiles", lambda *a, **kw: [
        {"profile": name, "fields": {"model": {"value": model}, "effort": {"value": None}, "alias_of": {"value": None},
                                     "selection_mode": {"value": "pinned" if model else "cli_default"}}}
        for name, model in [("ag.default", None), ("cx.standard", "cx-model"), ("oa.standard", "oa-model")]
    ])
    launched = []
    monkeypatch.setattr(model_ping, "_ping_one", lambda peer, profile, *args, **kwargs: launched.append(profile) or 0)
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


@pytest.mark.parametrize("log,returncode,stdout,stderr,expected", [
    ("selected model model-x", 1, "", "RESOURCE_EXHAUSTED (429): Third-party quota reached", "pending-quota"),
    ("selected model model-other", 1, "", "429: Third-party quota reached", "mismatch"),
    ("requested model model-x", 1, "", "429: Third-party quota reached", "fail"),
    ("selected model model-x", 0, '{"status":"SUCCESS","response":"no PONG"}', "", "fail"),
    ("selected model model-x", 0, '{"status":"SUCCESS","response":"PONG"}', "", "pass"),
    ("", 1, None, "", "timeout"),
    ("selected model model-x", 1, None, "", "timeout"),
])
def test_evidence_records_attempt_outcome_and_sanitized_selection(
        monkeypatch, capsys, fake_probe_environment, log, returncode, stdout, stderr, expected):
    from io import StringIO

    monkeypatch.setenv("TEST_PROVIDER_TOKEN", "privatetoken123")
    real_exists, real_open = Path.exists, Path.open
    monkeypatch.setattr(Path, "exists", lambda path: bool(log) if path.name == "agy.log" else real_exists(path))
    def open_log(path, *args, **kwargs):
        return StringIO(log) if path.name == "agy.log" else real_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", open_log)

    def run(peer, command, argv, cwd, options):
        if stdout is None:
            raise subprocess.TimeoutExpired(argv, model_ping.TIMEOUT_S, stderr=b"private untrusted output")
        noise = " Bearer privatetoken123 " + chr(27) + "[31m hidden" if stderr else ""
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr + noise)

    monkeypatch.setattr(model_ping, "_run", run)
    assert model_ping.main(["--peer", "ag", "--model", "model-x", "--effort", "low"]) == (expected != "pass")
    row, = fake_probe_environment
    assert row["probe_version"] == profile_evidence.PROBE_VERSION
    assert row["started_at"] <= row["finished_at"]
    assert row["requested"] == {"model": "model-x", "effort": "low"}
    assert row["observed"] == {"model": log.split()[-1] if log.startswith("selected") else None, "effort": None}
    assert row["cli"] == {"binary": "agy", "identity": "test-executable", "version": "1.2.3"}
    assert row["outcome"] == expected
    assert "privatetoken123" not in str(row) and chr(27) not in str(row)
    if expected == "pending-quota":
        assert "429" in row["provider_cause"] and "Third-party quota reached" in row["provider_cause"]
        assert "PENDING/QUOTA" in capsys.readouterr().out
    if expected == "timeout":
        assert "private untrusted output" not in str(row)


def test_attempts_append_to_one_evidence_file(tmp_path):
    path = tmp_path / "evidence.json"
    first = {"started_at": "2026-12-03T01:00:00+00:00", "outcome": "timeout"}
    second = {"started_at": "2026-12-03T01:05:00+00:00", "outcome": "pass"}
    ids = [profile_evidence.record_attempt(path, row) for row in (first, second)]
    assert ids[0] != ids[1]
    evidence = profile_evidence.read_evidence(path)
    assert evidence["attempts"] == [{**row, "digest": identifier} for row, identifier in zip((first, second), ids)]


def test_missing_cli_identity_retains_quota_cause(monkeypatch):
    monkeypatch.setattr(model_ping, "executable_fingerprint", lambda *args: None)
    monkeypatch.setattr(model_ping, "run_provider_version", lambda *args, **kwargs: CliVersion("1.2.3"))
    monkeypatch.setitem(model_ping.PINGS, "cx", lambda *args: model_ping.Observation(
        "model-x", "high", quota=True, cause="429: Third-party quota reached",
    ))

    attempt = model_ping.probe("cx", None, "model-x", "high")
    assert attempt["outcome"] == "fail"
    assert "NO EVIDENCE of CLI identity or version" in attempt["provider_cause"]
    assert "429: Third-party quota reached" in attempt["provider_cause"]
