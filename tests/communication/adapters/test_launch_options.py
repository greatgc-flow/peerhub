"""R-launch-options: packaged names, activation, adapter delivery and durable measurement."""
from __future__ import annotations

import json
import tempfile
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from uuid import uuid4

from peerhub.extensions.adapters import SPECS, CliRuntimeTarget, cli_runtime, profiles
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.common import launch_environment
from peerhub.extensions.adapters.process import ProcessResult, check_argv
from peerhub.extensions.runtime_contract import PrespawnError
from tests.communication.adapters.conftest import FAKE
from tests.communication.adapters.test_native_resume_adapters import CC, CX
from tests.communication.helpers import READ_ONLY_HOST

WORKSPACE = Path(__file__).parent
PROBE_OPTIONS = {
    "cc": {"setting_sources", "restricted", "disable_claude_mds", "no_session_persistence", "structured_output",
           "no_write_tools"},
    "cx": {"ephemeral", "bounded_retries", "structured_output"},
    "ag": {"sandbox_read_only", "sandbox_writable", "read_only_tools"},
}


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)


def test_packaged_launch_options_are_named_switchable_and_gated(monkeypatch):
    from peerhub.extensions import launch_probe

    default_on = {"cc": {"no_chrome", "add_dir"}, "cx": {"disable_analytics", "disable_workspace_network", "add_dir"},
                  "ag": {"add_dir"}}
    assert set(launch_probe.PROBES) == {f"{kind}.{option}" for kind, options in PROBE_OPTIONS.items() for option in options}
    for kind, on in default_on.items():
        assert profiles.launch_option_states(kind, WORKSPACE) == {
            **dict.fromkeys(on, "on"), **dict.fromkeys(PROBE_OPTIONS[kind], "probe")
        }
        assert profiles.enabled_launch_options(kind, WORKSPACE) == on

    packaged = profiles._load_layers(None)[0]  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(profiles, "_load_layers", lambda _workspace: [
        packaged,
        ("global", {"launch_options": {"cx": {"disable_analytics": "on", "ephemeral": "off"}}}),
        ("workspace", {"launch_options": {"cx": {"disable_analytics": "off", "ephemeral": "probe", "add_dir": "off"}}}),
    ])
    monkeypatch.setattr(profiles, "read_launch_probe_results", lambda: {"cx": {
        "ephemeral": {"status": "PASS", "evidence": "no session file"},
        "bounded_retries": {"status": "FAIL", "evidence": "still reconnecting"},
    }})
    assert profiles.enabled_launch_options("cx", WORKSPACE) == {"ephemeral", "disable_workspace_network"}
    assert "analytics.enabled=false" not in SPECS["cx"].launch_prefix(WORKSPACE)
    runtime = CliRuntimeTarget("cx", WORKSPACE, writable=True, add_dirs=[WORKSPACE.parent])
    with pytest.raises(PrespawnError, match="disabled by launch_options"):
        runtime.validate_execution_policy()


def test_cx_config_override_argv() -> None:
    cx = SPECS["cx"]
    options = frozenset({"disable_analytics", "disable_workspace_network"})
    assert cx.launch_prefix(options=options) == [
        "-c", "check_for_update_on_startup=false", "-c", "analytics.enabled=false",
    ]
    argv = cx.argv("model", "high", "question", writable=True, vendor_session_id="session",
                  options=options, add_dirs=("extra",), web=True)
    assert [argv[i + 1] for i, arg in enumerate(argv) if arg == "-c"] == [
        "sandbox_mode='workspace-write'", "approval_policy='never'", "model_reasoning_effort=high",
        "sandbox_workspace_write.writable_roots=['extra']", "web_search='live'",
        "sandbox_workspace_write.network_access=false",
    ]
    for session in (None, "session"):  # R-permissions-doc: with the option off, writable cx keeps Codex's network setting
        off = cx.argv("model", "high", "question", writable=True, vendor_session_id=session, options=frozenset())
        assert not any("network_access" in arg for arg in off), off


@pytest.mark.parametrize("session", [None, "session"])
@pytest.mark.parametrize("writable", [False, True])
def test_every_cx_turn_turns_approvals_off(session: str | None, writable: bool) -> None:
    """With `approvals_reviewer = "auto_review"` in the user's config, Codex 0.179.0 ran a command of a read-only turn
    outside the sandbox after its own reviewer allowed it."""
    cx = SPECS["cx"]
    argv = cx.argv("model", None, "question", writable=writable, vendor_session_id=session)
    assert [arg for arg in argv if arg.startswith("approval_policy")] == ["approval_policy='never'"]


def test_a_read_only_cx_turn_needs_approvals_off() -> None:
    cx = SPECS["cx"]
    argv = cx.argv("model", None, "question")
    assert cx.enforces_read_only(argv)
    at = argv.index("approval_policy='never'")
    assert not cx.enforces_read_only([*argv[:at - 1], *argv[at + 1:]])
    assert not cx.enforces_read_only([*argv[:at], "approval_policy='on-request'", *argv[at + 1:]])
    assert not cx.enforces_read_only([*argv[:-1], "-c", "approval_policy='on-request'", argv[-1]])


@pytest.mark.parametrize("session", [None, "session"])
@pytest.mark.parametrize("web", [False, True])
def test_cx_argv_passes_cmd_shim_check(monkeypatch: pytest.MonkeyPatch, session: str | None, web: bool) -> None:
    """#983: when codex.cmd cannot be unwrapped, cmd.exe runs it, so check_argv refuses `"`; cx config uses TOML literals."""
    cx = SPECS["cx"]
    monkeypatch.setattr("peerhub.extensions.adapters.process.sys", SimpleNamespace(platform="win32"))
    options = frozenset({"disable_analytics", "disable_workspace_network"})
    argv = cx.argv("model", "high", "question", writable=True, vendor_session_id=session, options=options,
                   add_dirs=(r"D:\lane dir",), web=web)
    check_argv(["codex.cmd", *cx.launch_prefix(options=options), *argv])


@pytest.mark.parametrize("selectors", [["cx.standard"], ["--peer", "cx", "--model", "example"]])
def test_structured_ping_resolves_options_for_the_selected_workspace(monkeypatch, selectors):
    from contextlib import nullcontext

    from peerhub.extensions.adapters.common import CliVersion
    from tools import model_ping

    workspace = WORKSPACE / "selected-workspace"
    global_home = WORKSPACE / "global-config"
    probe_cwd = WORKSPACE / "isolated-probe"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(global_home))
    assert profiles.launch_probe_path() == global_home / "launch-option-probes.json"

    packaged = profiles.packaged_profile_layer()
    monkeypatch.setattr(profiles, "_load_layers", lambda selected: [
        ("packaged", packaged),
        ("workspace", {"launch_options": {"cx": {"disable_analytics": "off"}}} if selected == workspace else {}),
    ])
    monkeypatch.setattr(profiles, "read_launch_probe_results", lambda: {
        "cx": {"ephemeral": {"status": "PASS", "evidence": "verified"}},
    })
    monkeypatch.setattr(model_ping.tempfile, "TemporaryDirectory", lambda **kwargs: nullcontext(str(probe_cwd)))
    monkeypatch.setattr(model_ping, "real_command", lambda *args: ["test-cli"])
    monkeypatch.setattr(model_ping, "executable_fingerprint", lambda *args: "test-executable")

    version_argv = []
    turn_argv = []

    def version(argv, **kwargs):
        version_argv.extend(argv)
        return CliVersion("1.2.3")

    def run(argv, **kwargs):
        turn_argv.extend(argv)
        assert kwargs["cwd"] == str(probe_cwd)
        return ProcessResult(1, 0, b'{"type":"turn.completed"}\n'
                             b'{"type":"item.completed","item":{"type":"agent_message","text":"PONG"}}',
                             b"", False, False, 0)

    standard = packaged["profiles"]["cx.standard"]
    model, effort = (standard["model"], standard["reasoning_effort"]) if selectors == ["cx.standard"] else ("example", "low")
    monkeypatch.setattr(model_ping, "run_provider_version", version)
    monkeypatch.setattr(model_ping, "run_bounded", run)
    monkeypatch.setattr(model_ping, "_codex_selection", lambda thread: (model, effort))
    attempts = []
    monkeypatch.setattr(model_ping, "record_attempt", lambda path, attempt: attempts.append(attempt))
    assert model_ping.main([*selectors, "--workspace", str(workspace)]) == 0
    assert version_argv == ["test-cli", "-c", "check_for_update_on_startup=false"]
    assert turn_argv[:4] == [*version_argv, "exec"]
    assert {"analytics.enabled=false", "--ephemeral", "sandbox_workspace_write.network_access=false"}.isdisjoint(turn_argv)
    assert attempts[0]["outcome"] == "pass" and attempts[0]["observed"]["model"] == model


def test_adapter_flags_follow_ask_scope_and_transport():
    cc = SPECS["cc"]
    cc_enabled = frozenset({"no_chrome", *PROBE_OPTIONS["cc"]})
    vote = cc.applicable_options(cc_enabled, writable=False, task_class="vote")
    assert vote == cc_enabled - {"setting_sources"}
    review = cc.applicable_options(cc_enabled, writable=False, task_class="review")
    assert review == cc_enabled - {"restricted", "no_session_persistence", "setting_sources"}
    assert cc.applicable_options(cc_enabled, writable=False, task_class="review", file_only=True) == vote - {"no_session_persistence"}
    writable_review = cc.applicable_options(cc_enabled, writable=True, task_class="review", file_only=True)
    assert writable_review == review - {"no_write_tools"}
    assert "--disallowedTools" not in cc.argv(None, None, "p", writable=True, options=writable_review)
    cc_args = cc.argv(None, None, "p", options=vote, add_dirs=("one", "two"))
    assert {"--restricted", "--no-session-persistence", "--no-chrome"} <= set(cc_args)
    # #981: the variadic list ends at the next option, so it names exactly the three write tools.
    start = cc_args.index("--disallowedTools") + 1
    assert cc_args[start:start + 4] == ["Write", "Edit", "NotebookEdit", "--add-dir"]
    review_args = cc.argv("m", None, "p", options=review)
    start = review_args.index("--disallowedTools") + 1
    assert review_args[start:start + 4] == ["Write", "Edit", "NotebookEdit", "--model"]
    assert cc_args.count("--add-dir") == 2 and "--setting-sources" not in cc_args
    assert "--setting-sources=" in review_args
    inherited = {"claude_code_disable_claude_mds": "1"}
    assert launch_environment(cc, inherited, model_turn=True, options=vote)["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert launch_environment(cc, inherited, model_turn=True).keys().isdisjoint(inherited)

    cx = SPECS["cx"]
    cx_enabled = frozenset({"disable_workspace_network", "disable_analytics", *PROBE_OPTIONS["cx"]})
    assert cx.applicable_options(cx_enabled, writable=False, task_class="review") == {
        "bounded_retries", "disable_analytics", "structured_output"}
    writable = cx.applicable_options(cx_enabled, writable=True, task_class="vote")
    args = cx.argv(None, None, "p", writable=True, options=writable)
    assert {"sandbox_workspace_write.network_access=false", "--ephemeral", "unbounded_connection_retries"} <= set(args)
    assert "analytics.enabled=false" in cx.launch_prefix(options=writable)

    ag = AgSpec()
    for writable, expected in ((False, {"sandbox_read_only", "read_only_tools"}), (True, {"sandbox_writable"})):
        options = ag.applicable_options(frozenset(PROBE_OPTIONS["ag"]), writable=writable, task_class="review")
        assert options == expected
        for args in (ag.argv(None, None, "p", writable, "old", options=options, add_dirs=("extra",)),
                     ag.stream_argv(None, None, writable, "old", options=options, add_dirs=("extra",))):
            assert args.count("--sandbox") == 1 and args[args.index("--add-dir") + 1] == "extra"
            assert args[args.index("--conversation") + 1] == "old"


@pytest.mark.parametrize("kind,sample,option,flag", [
    ("cc", CC, "no_session_persistence", "--no-session-persistence"),
    ("cx", CX, "ephemeral", "--ephemeral"),
])
def test_cli_runtime_does_not_bind_nonpersistent_votes(monkeypatch, kind, sample, option, flag):
    monkeypatch.setattr(profiles, "read_launch_probe_results",
                        lambda: {kind: {option: {"status": "PASS", "evidence": "verified"}}})
    launches = []

    def process(argv, **kwargs):
        launches.append(argv)
        stdin = kwargs["stdin"]
        result = ProcessResult(123, 0, sample.encode(), b"", False, False, 0.1,
                               stdin_state="complete", stdin_bytes_written=len(stdin))
        return SimpleNamespace(pid=123, start=lambda **_: None, cancel_launch=lambda: None, wait=lambda: result)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    runtime = CliRuntimeTarget(kind, WORKSPACE, task_class="vote", command=["fake.exe"])
    session = runtime.create_session()
    assert not runtime.resumable and runtime.resume_session(session, vendor_session_id="prior") == "unsupported"
    assert option in runtime.execution_metadata()["launch_options"]
    events = list(runtime.deliver(session, SimpleNamespace(body="question", stream_id="generic"), []))
    assert flag in launches[0] and events[-1][0] == "terminal" and "vendor_session" not in events[-1][1]


def test_batch_vote_argv_reaches_the_ask_with_ephemeral_enabled(monkeypatch, capsys):
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module, batch

    monkeypatch.setattr(profiles, "read_launch_probe_results",
                        lambda: {"cx": {"ephemeral": {"status": "PASS", "evidence": "verified"}}})
    task = batch.Task("vote", "cx", "p", WORKSPACE, None, False, 10, "vote")
    db = Path(tempfile.gettempdir()) / f"peerhub-{uuid4().hex}" / "unused-launch-option-store.db"  # #1052: outside the workspace
    argv = batch.default_argv_builder(task, stream="test", request_id="test", db=str(db), query_file=Path(__file__))
    targets = []
    original = ask_module.build_ask_target

    def build(*args, **kwargs):
        target = original(*args, **kwargs)
        targets.append(target)
        return target

    monkeypatch.setattr(ask_module, "build_ask_target", build)
    assert main([*argv[argv.index("--db"):], "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["store_exists"] is False
    [target] = targets
    assert "ephemeral" in target.execution_metadata()["launch_options"]
    assert target.resumable is False and not db.exists()


@READ_ONLY_HOST
def test_launch_options_are_recorded_and_switchable_in_profile_stats(tmp_path, capsys, monkeypatch):
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module

    db = tmp_path / "core.db"
    logs = tmp_path / "launch.jsonl"
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", "--template="], cwd=workspace, check=True, capture_output=True)
    config = workspace / ".peerhub" / "config"
    config.mkdir(parents=True)
    original = ask_module.CliRuntimeTarget
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, workspace, **kw: original(
        kind, workspace, command=[sys.executable, FAKE],
        env_extra={"FAKE_KIND": kind, "FAKE_LAUNCH_LOG": str(logs)}, **kw))
    monkeypatch.setattr(profiles, "read_launch_probe_results",
                        lambda: {"cc": {"restricted": {"status": "PASS", "evidence": "verified"}}})
    prompt = "Read-only. No tools; answer in chat.\nReview this packet."
    ask_options = dict(workspace=workspace, profile="cc.standard", task_class="review", timeout_s=120)
    first = ask_module.ask(db, "cc", prompt, request_id="first", **ask_options)
    (config / "models.toml").write_text('[launch_options.cc]\nno_chrome = "off"\nrestricted = "off"\n', encoding="utf-8")
    second = ask_module.ask(db, "cc", prompt, request_id="second", **ask_options)
    replay = ask_module.ask(db, "cc", prompt, request_id="first", **ask_options)
    assert first["status"] == second["status"] == "delivered"
    assert first["launch_options"] == replay["launch_options"] == ["no_chrome", "restricted"]
    assert second["launch_options"] == []
    a, b = [json.loads(line)["argv"] for line in logs.read_text(encoding="utf-8").splitlines()]
    assert {"--no-chrome", "--restricted"} <= set(a) and {"--no-chrome", "--restricted"}.isdisjoint(b)
    assert main(["--db", str(db), "profile", "stats", "--workspace", str(workspace), "--class", "review", "--json"]) == 0
    profile = next(row for row in json.loads(capsys.readouterr().out)["profiles"] if row["profile"] == "cc.standard")
    assert [(row["launch_options"], row["n"], row["replies"]["usable"]) for row in profile["launch_option_cohorts"]] == [
        ([], 1, 1), (["no_chrome", "restricted"], 1, 1),
    ]
