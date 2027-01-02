import json
import os
import shutil
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from peerhub.extensions.quota_probes import (
    resolve_sys_dir,
    poll_claude_usage,
    poll_codex_usage,
    poll_agy_usage,
)
from peerhub.extensions.quota_probes import claude, common
from peerhub.extensions.quota_probes.agy import _parse_agy_usage_output
from peerhub.extensions.quota_probes.common import _real_binary
from peerhub.extensions.observation_model import EvidenceState

class DummyIdSource:
    def new_id(self, prefix: str) -> str:
        return f"{prefix}-123"


@pytest.mark.parametrize("launcher_name", ["claude", "claude.cmd"])
def test_claude_launcher_absolutizes_relative_lookup(monkeypatch, launcher_name):
    monkeypatch.delenv("PEERHUB_CC_BINARY", raising=False)
    monkeypatch.delenv("PEERHUB_NPM_GLOBAL_DIR", raising=False)
    monkeypatch.setattr(common, "which", lambda _: str(Path("fixture-bin") / launcher_name))
    command = claude.ClaudeProbeLauncher(None).command
    assert command and Path(command[0]).is_absolute()
    assert Path(command[0]).parent == Path.cwd() / "fixture-bin"


@pytest.mark.parametrize("caller, reject_fallback", [
    (".git", False), (".claude", False), ("missing", False), ("usable", False), (".git", True),
    ("missing", True),
], ids=["git-project", "claude-project", "missing-temp", "usable-temp", "both-rejected", "missing-and-rejected"])
def test_claude_quota_temp_fallback(tmp_path, monkeypatch, caller, reject_fallback):
    from types import SimpleNamespace
    from unittest.mock import Mock

    caller_temp = tmp_path / "caller" / "temp"
    if caller != "missing":
        caller_temp.mkdir(parents=True)
    if caller in (".git", ".claude"):
        (caller_temp.parent / caller).mkdir()
    appdata = tmp_path / "local-app-data"
    fallback = appdata / "Temp"
    fallback.mkdir(parents=True)
    if reject_fallback:
        (appdata / ".git").mkdir()
    known_folder = Mock(return_value=appdata)
    monkeypatch.setattr(claude, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(claude, "gettempdir", lambda: str(caller_temp))
    monkeypatch.setattr(claude, "windows_known_folder", known_folder, raising=False)
    monkeypatch.setattr(common, "launch_command", lambda *_: ["claude-fixture"])
    monkeypatch.setattr(common, "finish_probe", lambda *_: True)
    launches = []

    def spawn(_cancellation, argv, *, cwd, **_options):
        assert argv[-1] == "/usage"
        scratch = Path(cwd)
        assert scratch.is_dir()
        launches.append(scratch)
        return SimpleNamespace(communicate=lambda **_: ("Current session: 50% used resets 12:00pm", ""), returncode=0)

    monkeypatch.setattr(common, "spawn_probe", spawn)
    rows = poll_claude_usage(DummyIdSource(), "instance", "profile", configured_pools=[])
    if caller == "usable":
        known_folder.assert_not_called()
    else:
        known_folder.assert_called_once_with("f1b32785-6fba-4fcf-9d55-7b8e7f157091", flags=0x4000)
    if reject_fallback:
        assert not launches
        assert rows[0].evidence.state == EvidenceState.ERROR
        error = "FileNotFoundError" if caller == "missing" else "OSError"
        assert rows[0].extra["reason"] == "claude_usage_spawn_failed"
    else:
        assert rows[0].evidence.state == EvidenceState.MEASURED
        scratch, = launches
        assert scratch.parent == (caller_temp if caller == "usable" else fallback).resolve()
        assert not scratch.exists()


def test_claude_posix_fallback_is_the_system_temp_folder(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(claude, "sys", SimpleNamespace(platform="linux"))
    assert claude._system_temp_parent() == Path("/tmp")


def test_claude_refresh_records_scope_from_the_frozen_login(monkeypatch):
    from peerhub.core import peer_kinds
    from peerhub.extensions import quota_capture, quota_probes

    old, new = Path.cwd() / "first-fixture-login", Path.cwd() / "second-fixture-login"
    alias = Path.cwd() / "config-link"
    target = old
    resolve = Path.resolve
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", str(alias))
    monkeypatch.setattr(Path, "resolve", lambda path, *a, **k: target if path == alias else resolve(path, *a, **k))
    monkeypatch.setattr(peer_kinds, "_quota_auth_identity", lambda _kind, root, **_: root.name)
    original = quota_probes.ClaudeProbeLauncher
    used = []

    def switch_login(sys_dir):
        nonlocal target
        launcher = original(sys_dir)
        used.append(launcher.env["CLAUDE_CONFIG_DIR"])
        target = new
        return launcher

    expected = peer_kinds.quota_account_scope("cc", config_root=old)
    assert expected != peer_kinds.quota_account_scope("cc", config_root=new)
    monkeypatch.setattr(quota_probes, "ClaudeProbeLauncher", switch_login)
    monkeypatch.setattr(quota_probes, "poll_claude_usage", lambda **_: [])
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *_a, **_k: None)
    monkeypatch.setattr(quota_capture, "_commit_quota", lambda *_a, **k: {"scopes": k["account_scopes"]})
    result = quota_capture.refresh_quota(__file__, ["cc"], version_checker=lambda _: None, account_pollers={})
    assert used == [str(old)]
    assert result["scopes"] == {"cc": expected}


@pytest.mark.parametrize("retarget", ["before-launch", "during-wait", "after-launch"])
def test_claude_refresh_rejects_retargeted_default_login(monkeypatch, retarget):
    from contextlib import nullcontext
    from threading import Condition
    from types import SimpleNamespace

    from peerhub.core import peer_kinds
    from peerhub.extensions import quota_capture, quota_probes

    home = Path.cwd() / "fixture-home"
    default = home / ".claude"
    old, new = home / "first-login", home / "second-login"
    target = old
    resolve = Path.resolve
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    for key in ("PEERHUB_CLAUDE_CONFIG_DIR", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "resolve", lambda path, *a, **k: target if path == default else resolve(path, *a, **k))
    monkeypatch.setattr(peer_kinds, "_quota_auth_identity", lambda _kind, root, **_: root.name)
    original = quota_probes.ClaudeProbeLauncher
    launches = []

    def make_launcher(sys_dir):
        nonlocal target
        launcher = original(sys_dir)
        monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext("owned-fixture"))
        if retarget == "before-launch":
            target = new
        if retarget == "during-wait":
            class ExitConfirmation(Condition):
                def wait(self, timeout=None):
                    nonlocal target
                    target = new
                    launcher._finishing = 0
                    return True

            monkeypatch.setattr(launcher, "_lock", ExitConfirmation())
            monkeypatch.setattr(launcher, "_finishing", 1)
        return launcher

    def spawn(*_a, env, **_k):
        nonlocal target
        assert "CLAUDE_CONFIG_DIR" not in env
        launches.append(target)
        target = new
        return SimpleNamespace(communicate=lambda **_: ("Current session: 50% used resets 12:00pm", ""), returncode=0)

    def commit(_store, readings, *_a, account_scopes, **_k):
        assert account_scopes == {"cc": None}
        assert isinstance(readings[0][2], Exception)
        return {"warnings": []}

    monkeypatch.setattr(quota_probes, "ClaudeProbeLauncher", make_launcher)
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", lambda *_: True)
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *_a, **_k: None)
    monkeypatch.setattr(quota_capture, "_commit_quota", commit)
    quota_capture.refresh_quota(__file__, ["cc"], version_checker=lambda _: None, account_pollers={})
    assert launches == ([old] if retarget == "after-launch" else [])


def test_claude_launcher_expands_login_home_in_original_context(monkeypatch):
    home = Path.cwd() / "fixture-home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", "~/other-login")
    launcher = claude.ClaudeProbeLauncher(None)
    assert Path(launcher.env["CLAUDE_CONFIG_DIR"]) == home / "other-login"


def _assert_default_claude_home_scope(monkeypatch, home: Path) -> None:
    import hashlib
    from unittest.mock import Mock

    from peerhub.core import peer_kinds
    from peerhub.extensions import diag_quota, quota_capture, quota_probes

    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    for key in ("PEERHUB_CLAUDE_CONFIG_DIR", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        monkeypatch.delenv(key, raising=False)
    expected = "account-v1:" + hashlib.sha256(b'["cc","synthetic-home"]').hexdigest()
    store = Mock()
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *_a, **_k: store)
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda _: None)

    def poll(**kwargs):
        launcher = kwargs["launcher"]
        assert "CLAUDE_CONFIG_DIR" not in launcher.env
        monkeypatch.setattr(launcher, "run", lambda *_, **_options: subprocess.CompletedProcess(
            [], 0, "Current session: 50% used resets 12:00pm", ""))
        monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
        return poll_claude_usage(**kwargs)

    monkeypatch.setattr(quota_probes, "poll_claude_usage", poll)
    quota_capture.refresh_quota(__file__, ["cc"], version_checker=lambda _: None, account_pollers={}, cc_pools=[])
    observation = store.persist.call_args.args[0]
    assert observation.state == EvidenceState.MEASURED
    assert observation.payload["account_scope"] == expected
    env = dict(os.environ)
    root = peer_kinds.quota_config_path("cc", env, workspace=Path.cwd())
    assert diag_quota.runtime_quota_scope("cc", config_root=root, env=env) == expected


def test_claude_default_home_scope_ignores_resolved_junction_parent(monkeypatch):
    from io import BytesIO

    home = Path.cwd() / "fixture-home"
    target = Path.cwd() / "fixture-other-parent" / "config"
    files = {home / ".claude.json": b'{"oauthAccount":{"accountUuid":"synthetic-home"}}',
             target.parent / ".claude.json": b'{"oauthAccount":{"accountUuid":"synthetic-target"}}'}
    resolve, exists, open_file = Path.resolve, Path.exists, Path.open
    monkeypatch.setattr(Path, "resolve", lambda path, *a, **k: target if path == home / ".claude" else resolve(path, *a, **k))
    monkeypatch.setattr(Path, "exists", lambda path, *a, **k: path in files or exists(path, *a, **k))
    monkeypatch.setattr(Path, "open", lambda path, *a, **k: BytesIO(files[path]) if path in files else open_file(path, *a, **k))
    _assert_default_claude_home_scope(monkeypatch, home)


def test_claude_default_home_scope_with_native_directory_link(tmp_path, monkeypatch):
    from tests.communication.test_accounts_registry import link_dir

    home = tmp_path / "home"
    target = tmp_path / "other-parent" / "config"
    home.mkdir()
    target.mkdir(parents=True)
    (home / ".claude.json").write_text('{"oauthAccount":{"accountUuid":"synthetic-home"}}', encoding="utf-8")
    (target.parent / ".claude.json").write_text('{"oauthAccount":{"accountUuid":"synthetic-target"}}', encoding="utf-8")
    link_dir(home / ".claude", target)
    _assert_default_claude_home_scope(monkeypatch, home)


def test_strict_probe_job_observes_empty_tree_before_close():
    from types import SimpleNamespace

    steps = []
    active = iter([True, True, False])

    def check():
        value = next(active)
        steps.append(("active", value))
        return value

    job = SimpleNamespace(active=check, terminate=lambda: steps.append("terminate"),
                          close=lambda: steps.append("close"))
    proc = SimpleNamespace(wait=lambda **_: steps.append("wait"))
    assert common.ProbeCancellation._finish_strict_job(proc, job)
    assert steps == [("active", True), "terminate", ("active", True), ("active", False), "wait", "close"]


def test_real_claude_version_lookup_uses_restricted_launcher(monkeypatch):
    from peerhub.extensions import quota_capture, quota_probes
    from peerhub.extensions.adapters import common as adapters

    called = []
    monkeypatch.setattr(common, "real_command", lambda *_: [sys.executable])
    monkeypatch.setattr(adapters, "cached_cli_version", lambda _cmd, _env, probe, **_: probe())
    monkeypatch.setattr(quota_probes, "run_text_probe", lambda *_a, **_k: pytest.fail("unisolated version lookup"))

    def run(_self, argv, _timeout, _cancellation, **_options):
        called.append(argv)
        return subprocess.CompletedProcess(argv, 0, "2.1.346 (Claude Code)", "")

    monkeypatch.setattr(claude.ClaudeProbeLauncher, "run", run)
    assert quota_capture._probe_cli_version("cc", None) == "2.1.346"
    assert called == [["--setting-sources=", "--version"]]


@pytest.mark.parametrize("diagnostic", ["option --setting-sources is not supported",
                                        "--setting-sources: expected one argument",
                                        "error: option '--setting-sources <sources>' argument missing"])
def test_claude_explicit_option_rejection_disallows_quota_and_retries_auth(monkeypatch, diagnostic):
    calls = []
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])

    def run(_self, argv, _timeout, _cancellation, **_options):
        calls.append((argv, _timeout))
        if "--setting-sources=" in argv:
            return subprocess.CompletedProcess(argv, 2, "Current session: 50% used resets 12:00pm",
                                               diagnostic)
        return subprocess.CompletedProcess(argv, 0, '{"loggedIn":true,"authMethod":"claude.ai"}', "")

    monkeypatch.setattr(claude.ClaudeProbeLauncher, "run", run)
    rows = poll_claude_usage(DummyIdSource(), "cc", "default")
    assert rows[0].evidence.state == EvidenceState.ERROR
    assert rows[0].extra["reason"] == "claude_usage_settings_unsupported"
    assert claude.poll_claude_account().state == EvidenceState.MEASURED
    assert calls == [(["--setting-sources=", "--no-session-persistence", "/usage"], 120),
                     (["--setting-sources=", "auth", "status"], 10), (["auth", "status"], 10)]


@pytest.mark.parametrize("retry", [False, True], ids=["initial-auth", "auth-retry"])
def test_claude_auth_deadline_expires_during_companion_wait(monkeypatch, retry):
    from contextlib import nullcontext
    from threading import Condition
    from types import SimpleNamespace

    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    launcher = claude.ClaudeProbeLauncher(None)
    monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext("owned-fixture"))
    now = 0.0
    waits = []
    launches = []
    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))

    class ExitConfirmation(Condition):
        def wait(self, timeout=None):
            nonlocal now
            waits.append(timeout)
            now = 10.0
            launcher._finishing = 0
            return True

    monkeypatch.setattr(launcher, "_lock", ExitConfirmation())
    monkeypatch.setattr(launcher, "_finishing", 0 if retry else 1)

    def spawn(_cancellation, argv, **_options):
        launches.append(argv[1:])
        if "--setting-sources=" in argv:
            return SimpleNamespace(communicate=lambda **_: ("", "unknown option --setting-sources"), returncode=2)
        return SimpleNamespace(communicate=lambda **_: ('{"loggedIn":true}', ""), returncode=0)

    def finish(_proc, _cancellation):
        nonlocal now
        if retry and len(launches) == 1:
            now = 2.0
            launcher._finishing += 1  # A companion is also confirming exit when auth reaches its retry.
        return True

    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", finish)
    result = claude.poll_claude_account(launcher=launcher, deadline_sec=10)
    assert launches == ([["--setting-sources=", "auth", "status"]] if retry else [])
    assert waits == ([8.0] if retry else [10.0])
    assert result.state == EvidenceState.ERROR
    assert result.payload["reason"] == "timeout"


@pytest.mark.parametrize("construction_seconds", [4, 10], ids=["lookup-expires", "construction-expires"])
@pytest.mark.parametrize("cancel", [False, True], ids=["timeout", "cancel"])
def test_auth_discovery_consumes_original_deadline(monkeypatch, construction_seconds, cancel):
    from contextlib import nullcontext
    from types import SimpleNamespace

    now = 0.0
    lookups = []
    starts = []
    launcher = claude.ClaudeProbeLauncher(None)
    owner = common.ProbeCancellation()

    def construct(_sys_dir):
        nonlocal now
        now += construction_seconds
        if cancel and now == 10:
            owner.stop()
        return launcher

    def discover(*_):
        nonlocal now
        lookups.append(now)
        now = 10.0
        if cancel:
            owner.stop()
        return [sys.executable]

    def spawn(*_a, **_k):
        starts.append(now)
        return SimpleNamespace(communicate=lambda **_: ('{"loggedIn":true}', ""), returncode=0)

    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(claude, "ClaudeProbeLauncher", construct)
    monkeypatch.setattr(common, "launch_command", discover)
    monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext("owned-fixture"))
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", lambda *_: True)

    if cancel:
        with pytest.raises(common.ProbeInterrupted), owner.probe():
            claude.poll_claude_account(cancellation=owner)
    else:
        reading = claude.poll_claude_account(cancellation=owner)
        assert reading.payload["reason"] == "timeout"
    assert starts == []
    assert lookups == ([4] if construction_seconds == 4 else [])


@pytest.mark.parametrize("mode", ["usage", "auth"])
@pytest.mark.parametrize("phase", ["construction-error", "lookup-error", "scratch-error", "scratch-deadline", "login"])
def test_claude_prelaunch_cancellation_does_not_return_failure(monkeypatch, mode, phase):
    from contextlib import contextmanager
    from types import SimpleNamespace

    now = 0.0
    owner = common.ProbeCancellation()
    launcher = claude.ClaudeProbeLauncher(None)

    def stop_and_raise(*_):
        owner.stop()
        raise OSError("prelaunch fixture error")

    def lookup(*_):
        if phase == "lookup-error":
            stop_and_raise()
        return [sys.executable]

    @contextmanager
    def scratch(*_):
        nonlocal now
        if phase == "scratch-error":
            stop_and_raise()
        if phase == "scratch-deadline":
            now = 10.0
            owner.stop()
        yield "owned-fixture"

    def login():
        if phase == "login":
            owner.stop()
            return False
        return True

    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(claude, "ClaudeProbeLauncher", stop_and_raise if phase == "construction-error" else lambda _: launcher)
    monkeypatch.setattr(common, "launch_command", lookup)
    monkeypatch.setattr(launcher, "_cwd", scratch)
    monkeypatch.setattr(launcher, "login_path_matches", login)
    monkeypatch.setattr(common, "spawn_probe", lambda *a, **kw: pytest.fail("spawned after cancellation"))
    with pytest.raises(common.ProbeInterrupted), owner.probe():
        if mode == "usage":
            claude.poll_claude_usage(DummyIdSource(), "cc", "default", cancellation=owner, deadline_sec=10)
        else:
            claude.poll_claude_account(cancellation=owner, deadline_sec=10)


def test_usage_cancellation_during_empty_command_lookup(monkeypatch):
    owner = common.ProbeCancellation()

    def lookup(*_):
        owner.stop()
        return None

    monkeypatch.setattr(common, "launch_command", lookup)
    monkeypatch.setattr(common, "spawn_probe", lambda *a, **kw: pytest.fail("spawned after cancellation"))
    with pytest.raises(common.ProbeInterrupted), owner.probe():
        claude.poll_claude_usage(DummyIdSource(), "cc", "default", cancellation=owner)


def test_auth_retry_never_rebases_deadline(monkeypatch):
    from contextlib import nullcontext
    from threading import Condition
    from types import SimpleNamespace

    now = 0.0
    deadlines, budgets, waits = [], [], []
    launcher = claude.ClaudeProbeLauncher(None)
    original_run = launcher.run

    class ExitConfirmation(Condition):
        def wait(self, timeout=None):
            nonlocal now
            waits.append(timeout)
            now += 1
            launcher._finishing = 0

    def run(args, timeout, cancellation, *, attempt=None):
        nonlocal now
        now += 1
        deadlines.append((attempt.started if attempt is not None else now) + timeout)
        launcher._finishing = 1
        return original_run(args, timeout, cancellation, attempt=attempt)

    def spawn(_cancellation, argv, **_options):
        nonlocal now
        now += 1
        rejected = "--setting-sources=" in argv

        def communicate(timeout):
            budgets.append(timeout)
            return ("", "unknown option --setting-sources") if rejected else ('{"loggedIn":true}', "")

        return SimpleNamespace(communicate=communicate, returncode=2 if rejected else 0)

    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext("owned-fixture"))
    monkeypatch.setattr(launcher, "_lock", ExitConfirmation())
    monkeypatch.setattr(launcher, "run", run)
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", lambda *_: True)

    assert claude.poll_claude_account(launcher=launcher).state == EvidenceState.MEASURED
    assert deadlines == [10, 10]
    assert waits == [9, 6]
    assert budgets == [7, 4]


@pytest.mark.parametrize("retry", [False, True], ids=["initial-auth", "auth-retry"])
def test_auth_cancelled_during_companion_wait_starts_nothing(monkeypatch, retry):
    from contextlib import nullcontext
    from threading import Condition
    from types import SimpleNamespace

    launcher = claude.ClaudeProbeLauncher(None)
    cancellation = common.ProbeCancellation()
    waits, starts, failures = [], [], []
    failure = common.account_failure

    class ExitConfirmation(Condition):
        def wait(self, timeout=None):
            waits.append(timeout)
            cancellation.stop()
            launcher._finishing = 0

    def spawn(_cancellation, argv, **_options):
        starts.append((argv[1:], cancellation.cancelled()))
        return SimpleNamespace(communicate=lambda **_: ("", "unknown option --setting-sources"), returncode=2)

    def finish(*_):
        launcher._finishing += 1
        return True

    def record_failure(*args):
        failures.append(args)
        return failure(*args)

    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: 0.0))
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext("owned-fixture"))
    monkeypatch.setattr(launcher, "_lock", ExitConfirmation())
    monkeypatch.setattr(launcher, "_finishing", 0 if retry else 1)
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", finish)
    monkeypatch.setattr(common, "account_failure", record_failure)

    reading = None
    try:
        reading = claude.poll_claude_account(launcher=launcher, cancellation=cancellation)
    except common.ProbeInterrupted:
        pass
    assert starts == ([(["--setting-sources=", "auth", "status"], False)] if retry else [])
    assert reading is None and failures == []
    assert len(waits) == 1 and 0 < waits[0] <= 0.1


def test_native_finish_none_blocks_cleanup_and_reuse(monkeypatch):
    from types import SimpleNamespace

    launcher = claude.ClaudeProbeLauncher(None)
    starts, removals = [], []
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    monkeypatch.setattr(launcher, "_directory", SimpleNamespace(
        name="owned-fixture", cleanup=lambda: removals.append(True)))

    def spawn(*_a, **_k):
        starts.append(True)
        return SimpleNamespace(communicate=lambda **_: ('{"loggedIn":true}', ""), returncode=0)

    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "is_native_probe", lambda _: True)
    monkeypatch.setattr(common, "finish_probe", lambda *_: None)

    reading = claude.poll_claude_account(launcher=launcher)
    second = claude.poll_claude_account(launcher=launcher)
    warning = launcher.close()
    assert [reading.payload.get("reason"), second.payload.get("reason")] == ["tree_exit_unconfirmed"] * 2
    assert starts == [True] and removals == []
    assert warning == "claude_probe_scratch_cleanup_failed"


@pytest.mark.parametrize("primary", [None, subprocess.TimeoutExpired, common.ProbeInterrupted,
                                     KeyboardInterrupt, SystemExit])
def test_native_finish_exception_preserves_primary_failure(monkeypatch, primary):
    from types import SimpleNamespace

    launcher = claude.ClaudeProbeLauncher(None)
    starts = []
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    monkeypatch.setattr(launcher, "_directory", SimpleNamespace(name="owned-fixture", cleanup=lambda: None))

    def communicate(timeout):
        if primary is subprocess.TimeoutExpired:
            raise primary("fixture", timeout)
        if primary is common.ProbeInterrupted:
            raise primary("fixture")
        return "", ""

    def spawn(*_a, **_k):
        starts.append(True)
        return SimpleNamespace(communicate=communicate, returncode=0)

    def finish(*_):
        if primary in (KeyboardInterrupt, SystemExit):
            raise primary()
        raise OSError("finish failed")

    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "is_native_probe", lambda _: True)
    monkeypatch.setattr(common, "finish_probe", finish)

    with pytest.raises(primary or common.ProbeTreeExitUnconfirmed):
        launcher.run_version(1, None)
    assert launcher._finishing == launcher._active == 0
    with pytest.raises(common.ProbeTreeExitUnconfirmed):
        launcher.run_version(1, None)
    assert starts == [True]
    assert launcher.close() == "claude_probe_scratch_cleanup_failed"


def test_deferred_close_warns_once_without_removal(monkeypatch, caplog):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Condition, Event
    from types import SimpleNamespace

    launcher = claude.ClaudeProbeLauncher(None)
    finishing, waiting, resume = Event(), Event(), Event()
    starts, removals = [], []

    class ExitConfirmation(Condition):
        def wait(self, timeout=None):
            waiting.set()
            return super().wait(timeout)

    def spawn(*_a, **_k):
        starts.append(True)
        return SimpleNamespace(communicate=lambda **_: ("", ""), returncode=0)

    def finish(*_):
        finishing.set()
        assert resume.wait(10)
        return False

    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    monkeypatch.setattr(launcher, "_directory", SimpleNamespace(
        name="owned-fixture", cleanup=lambda: removals.append(True)))
    monkeypatch.setattr(launcher, "_lock", ExitConfirmation())
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "is_native_probe", lambda _: True)
    monkeypatch.setattr(common, "finish_probe", finish)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(launcher.run_version, 10, None)
        try:
            assert finishing.wait(10)
            companion = executor.submit(launcher.run_version, 10, None)
            assert waiting.wait(10)
            assert launcher.close() is None
        finally:
            resume.set()
        for result in (first, companion):
            with pytest.raises(common.ProbeTreeExitUnconfirmed):
                result.result(timeout=10)

    warning = "claude_probe_scratch_cleanup_failed"
    assert caplog.messages.count(warning) == 1
    assert launcher.close() == launcher.close() == warning
    assert caplog.messages.count(warning) == 1
    assert starts == [True] and removals == []


def test_claude_refresh_reports_scratch_cleanup_failure_without_masking_commit(monkeypatch):
    from peerhub.extensions import quota_capture, quota_probes

    events = []
    launchers = []
    original = quota_probes.ClaudeProbeLauncher

    def denied():
        events.append("cleanup")
        raise PermissionError("fixture")

    class Directory(str):
        name = "owned-fixture"

        def cleanup(self):
            denied()

    directory = Directory("owned-fixture")

    def make_launcher(sys_dir):
        launcher = original(sys_dir)
        launcher._directory = directory
        launchers.append(launcher)
        return launcher

    def commit(*_a, **_k):
        events.append("commit")
        return {"status": "OK", "warnings": []}

    monkeypatch.setattr(quota_probes, "ClaudeProbeLauncher", make_launcher)
    monkeypatch.setattr(claude, "rmtree", lambda _: denied(), raising=False)
    monkeypatch.setattr(quota_probes, "poll_claude_usage", lambda **_: [])
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *_a, **_k: None)
    monkeypatch.setattr(quota_capture, "_commit_quota", commit)
    result = quota_capture.refresh_quota(__file__, ["cc"], version_checker=lambda _: None, account_pollers={})
    assert result == {"status": "OK", "warnings": ["claude_probe_scratch_cleanup_failed"]}
    assert events == ["commit", "cleanup"]
    assert launchers[0]._directory is directory


@pytest.mark.parametrize("outcome", ["exit", "crash", "timeout", "exception"])
def test_claude_probe_preserves_scratch_if_tree_exit_is_unconfirmed(monkeypatch, outcome):
    from contextlib import contextmanager
    from types import SimpleNamespace

    launcher = claude.ClaudeProbeLauncher(None)
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    lease_released = []
    errors = {"timeout": subprocess.TimeoutExpired("fixture", 1), "exception": OSError("fixture")}

    def communicate(timeout):
        if outcome in errors:
            raise errors[outcome]
        return "", ""

    @contextmanager
    def cwd(attempt):
        try:
            yield "owned-fixture"
        finally:
            launcher.close()

    monkeypatch.setattr(launcher, "_cwd", cwd)
    monkeypatch.setattr(launcher, "_directory", SimpleNamespace(
        name="owned-fixture", cleanup=lambda: lease_released.append(True)))
    monkeypatch.setattr(common, "spawn_probe", lambda *_a, **_k: SimpleNamespace(
        communicate=communicate, returncode=1 if outcome == "crash" else 0))
    monkeypatch.setattr(common, "finish_probe", lambda *_: False)
    expected = type(errors[outcome]) if outcome in errors else common.ProbeTreeExitUnconfirmed
    with pytest.raises(expected) as failure:
        launcher.run(["/usage"], 1, None)
    if outcome in errors:
        assert failure.value is errors[outcome]
    assert lease_released == []


@pytest.mark.parametrize("during_finish", [False, True], ids=["after-finish", "during-finish"])
def test_claude_companion_cannot_spawn_after_tree_exit_becomes_unconfirmed(monkeypatch, during_finish):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Condition, Event
    from types import SimpleNamespace

    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])
    launcher = claude.ClaudeProbeLauncher(None)
    monkeypatch.setattr(launcher, "_directory", SimpleNamespace(name="owned-fixture", cleanup=lambda: None))
    admitted, resume = Event(), Event()
    reached_launch_check = Event()
    spawned = []

    class LaunchCondition(Condition):
        def wait(self, timeout=None):
            reached_launch_check.set()
            return super().wait(timeout)

    original_cwd = launcher._cwd

    @contextmanager
    def cwd(attempt):
        with original_cwd(attempt) as path:
            if not admitted.is_set():
                admitted.set()
                assert resume.wait(10), "companion launch was not resumed"
            yield path

    def spawn(_cancellation, argv, **_options):
        spawned.append(argv[-1])
        if argv[-1] == "--version":
            reached_launch_check.set()
        return SimpleNamespace(communicate=lambda **_: ("", ""), returncode=0, arg=argv[-1])

    def finish(proc, _cancellation):
        if during_finish and proc.arg == "/usage":
            resume.set()
            assert reached_launch_check.wait(10), "companion did not reach the spawn check during exit confirmation"
        return False

    monkeypatch.setattr(launcher, "_lock", LaunchCondition())
    monkeypatch.setattr(launcher, "_cwd", cwd)
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", finish)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            companion = executor.submit(launcher.run_version, 1, None)
            try:
                assert admitted.wait(10), "companion did not reach the launch gap"
                with pytest.raises(common.ProbeTreeExitUnconfirmed):
                    launcher.run(["/usage"], 1, None)
            finally:
                resume.set()
            with pytest.raises(common.ProbeTreeExitUnconfirmed):
                companion.result(timeout=10)
        assert spawned == ["/usage"]
    finally:
        launcher.close()


def test_provider_discovery_stub_leaves_system_executable_lookup_available():
    assert common.which(sys.executable) is None
    assert shutil.which(sys.executable) is not None


def test_version_cache_uses_script_identity_and_retries_only_after_timeout_backoff(monkeypatch, tmp_path):
    from peerhub.extensions import quota_capture, quota_probes
    from peerhub.extensions.adapters import CliRuntimeTarget, common as adapter_common

    first, second = (tmp_path / name for name in ("first.py", "second.py"))
    first.touch()
    second.touch()
    cmd = [sys.executable, str(first)]
    output = "codex-cli 1.2.3"
    calls = []

    def probe(command, **options):
        calls.append(command)
        if output is None:
            raise subprocess.TimeoutExpired(command, options["timeout"], output="codex-cli 8.8.8")
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(quota_probes, "real_command", lambda *a: cmd)
    monkeypatch.setattr(quota_probes, "run_text_probe", probe)

    def version():
        return quota_capture._probe_cli_version("cx", None)

    assert version() == version() == "1.2.3"
    launch = ["-c", "check_for_update_on_startup=false", "-c", "analytics.enabled=false"]
    assert calls == [[*cmd, *launch, "--version"]]
    cmd = [sys.executable, str(second)]
    output = "codex-cli 2.3.4"
    assert version() == "2.3.4" and calls[-1] == [*cmd, *launch, "--version"]

    identity = adapter_common.command_identity(cmd, os.environ)
    assert identity is not None
    cache_file = adapter_common.probe_cache_path("cli-version-v2", identity, os.environ)
    expired = time.time() - adapter_common.VERSION_CACHE_MAX_AGE_SECONDS - 1
    os.utime(cache_file, (expired, expired))
    output = None
    assert version() is None
    assert json.loads(cache_file.read_text(encoding="utf-8")) == {
        "failure": "timed_out", "timeout_s": quota_capture.VERSION_PROBE_TIMEOUT_SECONDS,
    }

    output = "codex-cli 3.4.5"
    assert version() is None
    assert len(calls) == 3
    monkeypatch.setattr(adapter_common, "probe_cli", lambda *args, **kwargs: pytest.fail("discovery re-probed during back-off"))
    discovered = CliRuntimeTarget("cx", tmp_path, command=cmd).discover()
    assert (discovered["available"], discovered["version"], discovered["reason"]) == (False, None, "timeout")

    expired = time.time() - adapter_common.VERSION_PROBE_BACKOFF_SECONDS - 1
    os.utime(cache_file, (expired, expired))
    assert version() == version() == "3.4.5"
    assert len(calls) == 4


@pytest.mark.parametrize("notice", [
    "Warning: a newer release is available",
    "A newer release 9.9.9 is available. " + "Run the updater to install it. " * 4,
], ids=["short-notice", "long-notice-naming-a-newer-release"])
def test_version_probe_reads_the_version_line_after_a_startup_notice(tmp_path, notice):
    """A notice printed before the version line neither hides the version nor supplies another one."""
    from types import SimpleNamespace

    from peerhub.extensions.adapters import common as adapter_common

    result = SimpleNamespace(timed_out=False, silence_timed_out=False, drain_timed_out=False, aborted=False,
                             stdout_truncated=False, output_truncated=False, returncode=0,
                             stdout=f"{notice}\n2.1.300 (Claude Code)\n".encode(), stderr=b"")
    observed = adapter_common.run_version_probe(["claude"], env={}, cwd=str(tmp_path), timeout_s=1, max_bytes=4096,
                                                probe=lambda *args, **kwargs: result)
    assert (observed.version, observed.line) == ("2.1.300", "2.1.300 (Claude Code)")


def test_version_line_falls_back_to_the_capped_first_line():
    """Output without a version-shaped line keeps reading its first line, capped at 120 characters."""
    from peerhub.extensions.adapters.common import parse_cli_version

    observed = parse_cli_version("release 1.2.3 of the tool " + "x" * 200 + "\nbuilt today")
    assert observed.version == "1.2.3"
    assert observed.line is not None and observed.line.endswith("x...[truncated]") and len(observed.line) == 134


@pytest.mark.parametrize(("output", "version"), [
    ("A new release is available:\n  9.9.9\n2.1.300 (Claude Code)", None),
    ("Latest 9.9.9\ncodex-cli 0.50.0", None),
    ("Latest 9.9.9\nsometool 0.2.3 [stable]", None),
    ("A new release is available:\nsee 9.9.9\nor 9.9.8", None),
    ("agy version 1.2.3\nVersion 2.0.0 is available", None),
    ("agy version 1.2.3", "1.2.3"),
    ("2.1.300\n2.1.300 (Claude Code)", "2.1.300"),
    ("2.1.300 (Claude Code)\nUpdate available: 2.2.0", "2.1.300"),
    ("tool 1.2.3 (runtime 20.1.0)", "1.2.3"),
], ids=["bare-number-notice", "name-and-number-notice", "notice-before-a-tagged-version", "two-sentences",
        "name-version-number-and-notice", "name-version-number",
        "lines-that-agree", "trailing-sentence", "one-line-two-numbers"])
def test_version_is_read_only_when_no_other_line_can_be_taken_for_it(output, version):
    """A notice never supplies the version: lines that look like version lines and disagree give none."""
    from peerhub.extensions.adapters.common import parse_cli_version

    assert parse_cli_version(output).version == version


def test_text_probe_decodes_utf8_on_a_non_utf8_host(monkeypatch):
    """Probe output is read as UTF-8, not as the host code page."""
    text = "plan \u201cMax\u201d \ud55c\uae00"
    monkeypatch.setattr(subprocess, "_text_encoding", lambda: "cp949")  # the default of a Korean Windows host
    write = f"import sys; sys.stdout.buffer.write(bytes({list(text.encode('utf-8'))}))"
    done = common.run_text_probe([sys.executable, "-c", write], timeout=30, cancellation=None)
    assert done.stdout == text


def test_pretty_json_after_a_launcher_banner_is_read():
    """A banner before a pretty-printed reply does not discard it, and a nested one-line object is not taken for it."""
    output = 'Using the team launcher\n{\n  "loggedIn": true,\n  "orgs": [\n    {"id": 1}\n  ]\n}\n'
    assert common.json_object_from_output(output) == {"loggedIn": True, "orgs": [{"id": 1}]}


_PRETTY_NOTICE = '{\n  "notice": "update available"\n}\n'


@pytest.mark.parametrize(("output", "expected"), [
    ('{"loggedIn": true}\n' + _PRETTY_NOTICE, {"loggedIn": True}),
    # The same shape as the case above, so it reads the same way (as 0.47.13 did): a one-line object wins.
    ('{"level": "info"}\n{\n  "loggedIn": true\n}\n', {"level": "info"}),
    ('{"level": "info"}\n{"loggedIn": true}\n', {"loggedIn": True}),
    ('{starting}\n{\n  "loggedIn": true,\n  "orgs": [\n    {"id": 1}\n  ]\n}\ndone\n', {"loggedIn": True, "orgs": [{"id": 1}]}),
    ('banner\r\n{\r\n  "loggedIn": true\r\n}\r\n' + _PRETTY_NOTICE, {"loggedIn": True}),
], ids=["reply-then-pretty-notice", "banner-object-then-pretty-reply", "banner-object-then-one-line-reply",
        "pretty-reply-then-text", "two-pretty-objects"])
def test_json_reply_among_other_output(output, expected):
    assert common.json_object_from_output(output) == expected


def test_json_reply_after_many_log_lines_costs_memory_linear_in_the_output():
    import tracemalloc

    log = "".join(f'{{"log": {index}, "text": "{"x" * 80}"}}\n' for index in range(1000))
    output = log + '{"loggedIn": true}\n'
    tracemalloc.start()
    try:
        observed = common.json_object_from_output(output)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert observed == {"loggedIn": True}
    assert peak < 5 * len(output)


def test_relative_binary_override_does_not_become_a_path_lookup(monkeypatch, tmp_path):
    """A `./name` binary override launches that file, never a same-named program found on PATH."""
    (tmp_path / "codex.exe").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PEERHUB_CX_BINARY", "./codex.exe")
    assert common.real_command("cx", tmp_path / "_sys") == [str(tmp_path / "codex.exe")]


@pytest.mark.parametrize("reused", [False, True], ids=["group-outlives-leader", "leader-pid-reused"])
def test_posix_probe_cleanup_after_the_leader_exited(monkeypatch, reused):
    """The group of an exited probe is still killed, unless another process now holds the leader's pid."""
    from types import SimpleNamespace

    import psutil

    class ExitedLeader:
        pid = 4242

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    killed = []
    proc = ExitedLeader()
    monkeypatch.setattr(common, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(common, "kill_process_tree", lambda target, **kwargs: killed.append(target) or True)
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: reused)
    common.ProbeCancellation._terminate(proc, None)  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    assert killed == ([] if reused else [proc])


@pytest.mark.parametrize("group_exits", [True, False])
def test_posix_strict_cleanup_confirms_empty_group(monkeypatch, group_exits):
    from types import SimpleNamespace

    class Probe:
        pid = 4242

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    events = []
    elapsed = [0.0]

    def verify(pid, signal):
        assert pid == Probe.pid and signal == 0
        events.append("verify")
        if group_exits and events.count("verify") == 2:
            raise ProcessLookupError

    monkeypatch.setattr(common, "os", SimpleNamespace(name="posix", killpg=verify))
    monkeypatch.setattr(common, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(common, "sleep", lambda duration: elapsed.__setitem__(0, elapsed[0] + duration))
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: Probe())
    monkeypatch.setattr(common, "is_native_probe", lambda _: True)
    monkeypatch.setattr(common, "kill_process_tree", lambda *_a, **_k: events.append("kill") or True)
    owner = common.ProbeCancellation()
    proc = owner.spawn(["fixture"], require_tree=True)
    assert owner.finish(proc) is group_exits
    assert events[0] == "kill" and events.count("verify") >= 2


def test_command_identity_rejects_invalid_paths(monkeypatch):
    from peerhub.extensions.adapters import common as adapter_common

    def invalid_path(*args, **kwargs):
        raise ValueError("invalid path")

    monkeypatch.setattr(Path, "resolve", invalid_path)
    assert adapter_common.command_identity([sys.executable], {}) is None


def test_version_probe_handles_discovery_and_subprocess_errors(monkeypatch):
    from peerhub.extensions import quota_capture, quota_probes

    def discovery_failure(*args):
        raise ValueError("invalid executable override")

    def probe_failure(*args, **kwargs):
        raise OSError("executable could not start")

    monkeypatch.setattr(quota_probes, "real_command", discovery_failure)
    assert quota_capture._probe_cli_version("cx", None) is None
    monkeypatch.setattr(quota_probes, "real_command", lambda *args: ["fake-codex"])
    monkeypatch.setattr(quota_probes, "run_text_probe", probe_failure)
    assert quota_capture._probe_cli_version("cx", None) is None


def test_version_probe_propagates_cancellation(monkeypatch):
    from peerhub.extensions import quota_capture, quota_probes

    cancellation = common.ProbeCancellation()

    def cancel_probe(command, **options):
        cancellation.stop()
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(quota_probes, "real_command", lambda *args: ["fake-codex"])
    monkeypatch.setattr(quota_probes, "run_text_probe", cancel_probe)
    with pytest.raises(OSError, match="quota collection cancelled"):
        quota_capture._probe_cli_version("cx", None, cancellation=cancellation)


@pytest.mark.parametrize("cancelled", [False, True])
def test_incremental_refresh_leaves_caller_cancellation_open(monkeypatch, cancelled):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from peerhub.extensions import quota_capture

    cancellation = Mock(spec=common.ProbeCancellation)
    cancellation.cancelled.return_value = cancelled
    cancellation.probe.side_effect = nullcontext

    def interrupted(**options):
        raise KeyboardInterrupt

    monkeypatch.setattr(quota_capture, "ObservationStore", Mock())
    with pytest.raises(OSError if cancelled else KeyboardInterrupt):
        quota_capture.refresh_quota(__file__, ["cc"], pollers={"cc": interrupted}, version_checker=lambda _: None,
                                    cancellation=cancellation, incremental=True)
    cancellation.close.assert_not_called()
    cancellation.stop.assert_not_called()


def test_explicit_parallel_collection_owns_probes_and_keeps_ag_exit_grace(monkeypatch):
    from threading import Barrier, get_ident
    from types import SimpleNamespace

    from peerhub.extensions import quota_capture, quota_probes
    from peerhub.extensions.quota_probes import agy

    overlap = Barrier(2, timeout=5)
    owners = {}
    committed = []
    caller = get_ident()
    budget = 10

    def ag_usage(command, *, timeout, cancellation, **options):
        assert timeout == budget + agy.AGY_USAGE_EXIT_GRACE_SECONDS
        assert command[-1] == f"{budget}s"
        owners["ag"] = cancellation
        overlap.wait()
        return subprocess.CompletedProcess(command, 1, "", "")

    def claude_usage(*, cancellation, **options):
        owners["cc"] = cancellation
        overlap.wait()
        return []

    def persist(observation):
        assert get_ident() == caller
        committed.append(observation.subject_ref)

    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    monkeypatch.setattr(agy, "_agy_cwd_refusal", lambda cwd: None)
    monkeypatch.setattr(common, "real_command", lambda *a: ["fake-agy"])
    monkeypatch.setattr(common, "run_text_probe", ag_usage)
    monkeypatch.setattr(quota_probes, "poll_claude_usage", claude_usage)
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *a, **kw: SimpleNamespace(persist=persist))
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda store: None)
    monkeypatch.setattr(quota_capture, "probe_timeout_factor", lambda reader: 1.0)

    quota_capture.refresh_quota(__file__, ["cc", "ag"], account_pollers={}, deadline_sec=budget,
                                version_checker=lambda _: None)
    assert committed == ["cc", "ag"] and not overlap.broken
    assert owners["ag"] is owners["cc"]
    with pytest.raises(OSError, match="quota collection cancelled"):
        owners["ag"].spawn(["fake-agy"])


def test_real_binary_returns_literal_path_not_resolved(monkeypatch, tmp_path):
    # On this portable install, env/nodejs/npm-global is a junction whose
    # .resolve() target contains "&" -- a cmd.exe command separator that
    # breaks .cmd/.bat invocation (.cmd files always run through cmd.exe).
    # Regression guard: _real_binary must return the literal candidate
    # path, never Path.resolve()'s output, regardless of what it resolves to.
    sys_dir = tmp_path / "_sys"
    (sys_dir / "env" / "nodejs" / "npm-global").mkdir(parents=True)
    cand = sys_dir / "env" / "nodejs" / "npm-global" / "claude.cmd"
    cand.write_text("@echo off\n")

    poisoned = tmp_path / "D-drive-stand-in & poisoned" / "claude.cmd"

    def fake_resolve(self):
        if self == cand:
            return poisoned
        return self

    monkeypatch.setenv("PEERHUB_CC_BINARY", str(cand))
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    result = _real_binary("cc", sys_dir)

    assert result == str(cand)
    assert result != str(poisoned)


@pytest.mark.parametrize(
    ("peer", "binary_name"),
    (("ag", "agy.exe"), ("cc", "claude.cmd"), ("cx", "codex.cmd")),
)
def test_real_binary_falls_back_to_path_without_portable_runtime(
    monkeypatch, tmp_path, peer, binary_name
):
    standalone_binary = tmp_path / "host-bin" / binary_name
    standalone_binary.parent.mkdir()
    standalone_binary.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common.which",
        lambda name: str(standalone_binary) if name == binary_name else None,
    )

    assert _real_binary(peer, tmp_path / "missing-sys") == str(standalone_binary)

def test_poll_claude_usage_timeout_fail_closed(monkeypatch):
    class FakeProc:
        pid = 9999
        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="dummy.exe", timeout=timeout)

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    ids = DummyIdSource()
    res = poll_claude_usage(ids, "inst-1", "prof-1")

    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.ERROR
    assert obs.evidence.value is None
    assert obs.extra["reason"] == "claude_usage_timeout"  # the stored ERROR says WHY (a loaded machine vs. a changed CLI)


def test_monitor_keeps_last_good_cc_pools_after_usage_timeout(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from peerhub.cli.monitor_view import render_grouped_frame
    from peerhub.core.store import CoreStore
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from peerhub.extensions.quota_capture import refresh_quota

    now = 1792300000
    timed_out = False
    monkeypatch.setattr(time, "time", lambda: now)

    class FakeProc:
        pid = 9999

        def communicate(self, timeout=None):
            if timed_out:
                raise subprocess.TimeoutExpired(cmd="claude -p /usage", timeout=timeout)
            return ("Current session: 25% used resets 12:00pm\n"
                    "Current week (all models): 40% used resets Oct 24, 12:00pm\n", "")

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr("peerhub.extensions.quota_probes.common._cleanup_probe", lambda _: None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda *a: ["claude"])
    monkeypatch.setattr("peerhub.extensions.quota_probes.claude._parse_claude_usage_reset",
                        lambda *a, **kw: datetime.fromtimestamp(now + 3600, timezone.utc))
    db = tmp_path / "core.db"
    CoreStore(db)
    pollers = {"cc": lambda **kw: poll_claude_usage(**kw, clock=lambda: now)}
    refresh_quota(db, ["cc"], pollers=pollers, version_checker=lambda _: None)
    now += 30
    timed_out = True
    refresh_quota(db, ["cc"], pollers=pollers, version_checker=lambda _: None)
    frame = render_monitor_frame(str(db), ["capacity"], read_at=now)
    frame["selected_groups"] = ["capacity"]
    rows = frame["groups"]["capacity"]["data"]["observations"]
    good = {row["pool_ref"]: row for row in rows if row["state"] == "MEASURED"}
    assert set(good) == {"quota:cc:C-5H", "quota:cc:C-7D"}
    assert all(row["age_seconds"] == 30 for row in good.values())
    assert any(row["reason"] == "claude_usage_timeout" for row in rows)
    for view in ("plain", "rich"):
        compact = render_grouped_frame(frame, view=view, width=120, height=30)
        assert "cc probe timeout" in compact, compact
        assert any("C-7D" in line and "60%" in line for line in compact.splitlines()), compact
        text = render_grouped_frame(frame, view=view, width=120, height=30, expand=True)
        assert text.count("POOLS ") == 1 and "QUOTA [" not in text
        lines = text.splitlines()
        for pool, percent in (("C-5H", "75%"), ("C-7D", "60%")):
            row = next(i for i, line in enumerate(lines) if pool in line and percent in line)
            assert lines[row + 2].strip().startswith("age 30s"), text


def test_poll_claude_usage_spawn_failure_records_the_error_type(monkeypatch):
    def boom(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common._real_binary", lambda _peer, _sys_dir=None: "dummy.exe")
    obs = poll_claude_usage(DummyIdSource(), "inst-1", "prof-1")[0]
    assert obs.evidence.state == EvidenceState.ERROR and obs.extra["reason"] == "claude_usage_spawn_failed"


def test_poll_claude_usage_unparseable_output_fail_closed(monkeypatch):
    class FakeProc:
        pid = 9999
        def communicate(self, timeout=None):
            return ("garbled nonsense", "")

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    ids = DummyIdSource()
    res = poll_claude_usage(ids, "inst-1", "prof-1")

    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.ERROR
    assert obs.evidence.value is None
    assert obs.extra["reason"] == "claude_usage_unparseable"

@pytest.mark.parametrize("used,step,remaining", [
    ("50", 0.01, 0.5), ("50.0", None, 0.5), ("17", 0.01, 0.83),
    ("99.9999999999999999", None, 1e-18),
])
def test_poll_claude_usage_success_parsing(monkeypatch, used, step, remaining):
    class FakeProc:
        pid = 9999
        returncode = 0  # a successful /usage run (ABSENT is only inferred from one)
        def communicate(self, timeout=None):
            return (f"Current session: {used}% used resets 12:00pm\n", "")

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )
    monkeypatch.setattr("peerhub.extensions.quota_probes.claude._parse_claude_usage_reset", lambda *args, **kwargs: __import__('datetime').datetime(2026, 8, 17, 12, 0, tzinfo=__import__('datetime').timezone.utc))

    ids = DummyIdSource()
    res = poll_claude_usage(ids, "inst-1", "prof-1")

    assert [r.extra["pool_scope"] for r in res if r.evidence.state == EvidenceState.ABSENT] == ["C-7D", "F-7D"]  # P4
    res = [r for r in res if r.evidence.state == EvidenceState.MEASURED]
    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.MEASURED
    assert obs.evidence.value.quota_pool_scope == "C-5H"
    assert obs.evidence.value.used_fraction == float(used) / 100
    assert obs.evidence.value.remaining_fraction == remaining
    assert obs.evidence.value.remaining_step == step

CLAUDE_2_1_346_USAGE = """\
You are currently using your subscription to power your Claude Code usage

Current week (all models): 56% used · day 4 of 7 · resets Dec 15, 10pm (Asia/Seoul)
Current week (Fable): 29% used · resets Dec 15, 10pm (Asia/Seoul)

What's contributing to your usage?
Approximate · sessions on this machine only · shares overlap

Last 24h · 1366 requests · 31 sessions
  47%  Check which models your subagents use · share covers whole sessions, not only subagents
  Top skills: /release-peerhub 1%
  Top subagents: general-purpose 8%
"""


def test_parse_claude_usage_2_1_346_day_segment_and_no_session_row():
    from datetime import datetime, timezone
    from peerhub.extensions.quota_probes.claude import _parse_claude_usage

    rows, complete, tz_error = _parse_claude_usage(CLAUDE_2_1_346_USAGE, datetime(2026, 12, 12, tzinfo=timezone.utc))

    assert tz_error is None and complete
    assert {r["label"]: r["used_frac"] for r in rows} == {"C-7D": 0.56, "F-7D": 0.29}


@pytest.mark.parametrize(("reset", "expected"), [
    ("Feb 8, 9pm", "2033-02-08T21:00:00+00:00"),
    ("Feb 8, 2033, 9pm", "2033-02-08T21:00:00+00:00"),
    ("Dec 18, 9:25pm", "2032-12-18T21:25:00+00:00"),
    ("Dec 18, 2033, 9:25pm", "2033-12-18T21:25:00+00:00"),
    ("Feb 8, 2032, 9:25pm", "2032-02-08T21:25:00+00:00"),
    ("Feb 29, 2036, 9pm", "2036-02-29T21:00:00+00:00"),
    ("Feb 29, 2033, 9pm", None),
    ("9pm", "2032-12-19T21:00:00+00:00"),
    ("9:25pm", "2032-12-19T21:25:00+00:00"),
    ("2033, 9pm", None),
    ("2033, 9:25pm", None),
])
def test_parse_claude_usage_reset_optional_year(reset, expected):
    from datetime import datetime, timezone

    now = datetime(2032, 12, 18, 23, tzinfo=timezone.utc)

    parsed = claude._parse_claude_usage_reset(reset, now)

    assert (parsed.isoformat() if parsed is not None else None) == expected


def test_parse_claude_usage_measures_both_weekly_pools_with_reset_year():
    from datetime import datetime, timedelta, timezone

    usage = """\
Current week (all models): 16% used · day 3 of 7 · resets Jan 3, 2033, 8pm (Asia/Seoul)
Current week (Fable): 23% used · resets Jan 3, 2033, 8:35pm (Asia/Seoul)
"""
    now = datetime(2032, 12, 30, tzinfo=timezone.utc)

    rows, complete, tz_error = claude._parse_claude_usage(usage, now)

    assert tz_error is None and complete
    seoul = timezone(timedelta(hours=9))
    assert {row["label"]: (row["used_frac"], row["reset_at"]) for row in rows} == {
        "C-7D": (0.16, datetime(2033, 1, 3, 20, tzinfo=seoul)),
        "F-7D": (0.23, datetime(2033, 1, 3, 20, 35, tzinfo=seoul)),
    }


def test_poll_claude_usage_2_1_346_measures_weekly_and_marks_missing_session_absent(monkeypatch):
    class FakeProc:
        pid = 9999
        returncode = 0
        def communicate(self, timeout=None):
            return (CLAUDE_2_1_346_USAGE, "")

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProc())
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    res = poll_claude_usage(DummyIdSource(), "inst-1", "prof-1")

    measured = {r.evidence.value.quota_pool_scope: r for r in res if r.evidence.state == EvidenceState.MEASURED}
    assert set(measured) == {"C-7D", "F-7D"}
    assert all(r.extra["capture_complete"] is True for r in measured.values())
    assert [r.extra["pool_scope"] for r in res if r.evidence.state == EvidenceState.ABSENT] == ["C-5H"]


@pytest.mark.parametrize("line", [
    "Current week (all models): 56% used · resets Dec 15, 10pm (Asia/Seoul)",
    "Current week (all models): 56% used · day 4 of 7 · resets Dec 15, 10pm (Asia/Seoul)",
    "Current week (all models): 56% used, day 4 of 7, resets Dec 15, 10pm (Asia/Seoul)",
    "Current week (all models): 56% used resets Dec 15, 10pm (Asia/Seoul)",
])
def test_parse_claude_usage_tolerates_extra_segments_before_resets(line):
    from datetime import datetime, timezone
    from peerhub.extensions.quota_probes.claude import _parse_claude_usage

    rows, complete, _ = _parse_claude_usage(line, datetime(2026, 12, 12, tzinfo=timezone.utc))

    assert complete and [r["label"] for r in rows] == ["C-7D"]


def test_poll_codex_usage_timeout_fail_closed(monkeypatch):
    import time

    class FakeProc:
        def __init__(self):
            self.stdin = None
            self.stdout = self
            self.pid = 9999
        def readline(self):
            time.sleep(0.5)
            return ""
        def poll(self):
            return None

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    ids = DummyIdSource()
    res = poll_codex_usage(ids, "inst-1", "prof-1", deadline_sec=0.1)

    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.ERROR
    assert obs.evidence.value is None

def test_poll_codex_usage_malformed_response(monkeypatch):
    class FakeStdout:
        def __init__(self):
            self.lines = [
                b'{"id": 0, "result": {}}\n',
                b'{"id": 1, "result": "not a dict"}\n',
                b""
            ]
        def readline(self):
            if not self.lines:
                return ""
            return self.lines.pop(0)

    class FakeProc:
        def __init__(self):
            class FakeStdin:
                def write(self, _): pass
                def flush(self): pass
            self.stdin = FakeStdin()
            self.stdout = FakeStdout()
            self.pid = 9999
        def poll(self):
            return None

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    ids = DummyIdSource()
    res = poll_codex_usage(ids, "inst-1", "prof-1", deadline_sec=0.5)

    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.ERROR
    assert obs.evidence.value is None

@pytest.mark.parametrize("used,remaining", [
    (100, 0), (100.0, 0), ("100", 0), (17, 0.83),
    ("99.9999999999999999", 1e-18),
    pytest.param(Decimal("99.9999999999999999"), 1e-18, id="decimal-json-number"),
    (None, None), ("NaN", None), (-1, None), (101, None),
])
def test_poll_codex_usage_success_parsing(monkeypatch, used, remaining):
    # Shape captured from a real `codex app-server` response: primary/
    # secondary live nested under "rateLimits", not on the result envelope
    # directly (a prior version of this poller read them off the envelope
    # and so always found neither key, silently returning ERROR).
    class FakeStdout:
        def __init__(self):
            # real Popen call uses text=True, so readline() yields str, not
            # bytes -- match that here (unlike the malformed-response fixture
            # above, whose byte literals never reach json.loads as valid JSON
            # either way, which is why that test still passes for ERROR).
            quota = {"windowDurationMins": 10080, "resetsAt": 1787200158}
            if used is not None:
                quota["usedPercent"] = str(used) if isinstance(used, Decimal) else used
            result = json.dumps({"id": 1, "result": {"rateLimits": {"limitId": "codex", "primary": quota,
                                                                 "secondary": None}, "rateLimitsByLimitId": {}}})
            if isinstance(used, Decimal):
                result = result.replace(json.dumps(str(used)), str(used))
            self.lines = [
                '{"id": 0, "result": {"codexHome": "/whatever"}}\n',
                result + "\n",
                "",
            ]
        def readline(self):
            if not self.lines:
                return ""
            return self.lines.pop(0)

    class FakeProc:
        def __init__(self):
            class FakeStdin:
                def write(self, _): pass
                def flush(self): pass
            self.stdin = FakeStdin()
            self.stdout = FakeStdout()
            self.pid = 9999
        def poll(self):
            return None

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    ids = DummyIdSource()
    res = [r for r in poll_codex_usage(ids, "inst-1", "prof-1", deadline_sec=1.0) if hasattr(r, "evidence")]  # reset credits: test_reset_credits.py

    # A malformed window never yields ABSENT; a complete 7d-only response also records X-5H as not reported (X1).
    valid = remaining is not None
    assert len(res) == (2 if valid else 1)
    obs = res[0]
    if not valid:
        assert obs.evidence.state == EvidenceState.UNKNOWN and obs.evidence.value is None
        return
    assert obs.evidence.state == EvidenceState.MEASURED
    assert obs.evidence.value.quota_pool_scope == "X-7D"
    assert obs.evidence.value.used_fraction == float(used) / 100
    assert obs.evidence.value.remaining_fraction == remaining
    assert obs.evidence.value.remaining_step == (0.01 if type(used) is int else None)
    assert obs.evidence.value.resets_at == 1787200158
    assert res[1].evidence.state == EvidenceState.ABSENT and res[1].extra["pool_scope"] == "X-5H"


def _poll_cx(monkeypatch, rate_limits):
    """Run poll_codex_usage against a fake app-server answering account/rateLimits/read with `rate_limits`."""
    class FakeStdout:
        def __init__(self):
            self.lines = [
                '{"id": 0, "result": {"codexHome": "/whatever"}}\n',
                json.dumps({"id": 1, "result": {"rateLimits": rate_limits, "rateLimitsByLimitId": {}}}) + "\n",
                "",
            ]
        def readline(self):
            return self.lines.pop(0) if self.lines else ""

    class FakeProc:
        def __init__(self):
            class FakeStdin:
                def write(self, _): pass
                def flush(self): pass
            self.stdin = FakeStdin()
            self.stdout = FakeStdout()
            self.pid = 9999
        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *a, **k: None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common._real_binary", lambda _peer, _sys_dir=None: "dummy.exe")
    return [r for r in poll_codex_usage(DummyIdSource(), "inst-1", "prof-1", deadline_sec=1.0) if hasattr(r, "evidence")]


def test_poll_codex_usage_records_unreported_5h_pool_as_absent_with_plan(monkeypatch):
    """X1/X5: primary-only 7d window + secondary null on plan prolite -> MEASURED X-7D plus ABSENT X-5H."""
    res = _poll_cx(monkeypatch, {"planType": "prolite", "primary": {"usedPercent": 11, "windowDurationMins": 10080,
                                                                    "resetsAt": 1787200158}, "secondary": None})
    assert [r.evidence.state for r in res] == [EvidenceState.MEASURED, EvidenceState.ABSENT]
    assert res[0].evidence.value.quota_pool_scope == "X-7D" and res[0].evidence.value.used_fraction == pytest.approx(0.11)
    absent = res[1]
    assert absent.evidence.value is None and absent.evidence.freshness_ttl == res[0].evidence.freshness_ttl
    assert absent.extra == {"pool_scope": "X-5H", "reason": "not reported by provider; plan=prolite"}


def test_codex_step_legend_lists_only_the_integer_window(monkeypatch):
    from peerhub.cli.monitor_view import render_grouped_frame
    from peerhub.cli.view import render_plan
    from tests.communication.diag.test_diag_plan_339 import HOUR, NOW, _item, _report
    from tests.communication.diag.test_monitor_pool_health import frame

    quota = _poll_cx(monkeypatch, {
        "primary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": NOW + 150 * HOUR},
        "secondary": {"usedPercent": 12.5, "windowDurationMins": 300, "resetsAt": NOW + 2 * HOUR},
    })
    rows = []
    for reading in quota:
        value = reading.evidence.value
        span = value.resets_at - value.window_started_at
        row = _item("cx", value.quota_pool_scope, value.remaining_fraction,
                    span=span, elapsed=NOW - value.window_started_at)
        if value.remaining_step is not None:
            row["payload"]["remaining_step"] = value.remaining_step
        rows.append(row)
    plan = render_plan(_report(*rows), width=120)
    monitor = render_grouped_frame(frame(*rows), view="plain", width=120, expand=True)
    for text in (plan, monitor):
        assert "X-5H" in text and "87.5%" in text and "60%" in text
    assert [line for line in plan.splitlines() if line.startswith("LEFT step")] == ["LEFT step 1%: X-7D"]
    assert "LEFT step" not in monitor


def test_poll_codex_usage_absent_plan_is_sanitised_and_defaults_to_unknown(monkeypatch):
    window = {"usedPercent": 11, "windowDurationMins": 10080, "resetsAt": 1787200158}
    res = _poll_cx(monkeypatch, {"planType": "pro\x1b[31m lite\n", "primary": window, "secondary": None})
    assert res[1].extra["reason"] == "not reported by provider; plan=pro31mlite"
    res = _poll_cx(monkeypatch, {"primary": window, "secondary": None})
    assert res[1].extra["reason"] == "not reported by provider; plan=unknown"


def test_poll_codex_usage_both_windows_reported_records_no_absent(monkeypatch):
    res = _poll_cx(monkeypatch, {"planType": "pro",
                                 "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 1787200158},
                                 "secondary": {"usedPercent": 20, "windowDurationMins": 10080, "resetsAt": 1787200158}})
    assert [r.evidence.value.quota_pool_scope for r in res] == ["X-5H", "X-7D"]


@pytest.mark.parametrize("secondary", [
    {"usedPercent": None, "windowDurationMins": 300, "resetsAt": 1787200158},   # malformed present window
    {"usedPercent": 10, "resetsAt": 1787200158},                                  # duration cannot be trusted
])
def test_poll_codex_usage_incomplete_response_never_records_absent(monkeypatch, secondary):
    res = _poll_cx(monkeypatch, {"planType": "pro",
                                 "primary": {"usedPercent": 10, "windowDurationMins": 10080, "resetsAt": 1787200158},
                                 "secondary": secondary})
    assert res and EvidenceState.ABSENT not in [r.evidence.state for r in res]

def test_poll_codex_usage_fallback_rate_limits_by_limit_id(monkeypatch):
    class FakeStdout:
        def __init__(self):
            self.lines = [
                '{"id": 0, "result": {"codexHome": "/whatever"}}\n',
                (
                    '{"id": 1, "result": {"rateLimits": null, '
                    '"rateLimitsByLimitId": {"codex": {"usedPercent": 50, "windowDurationMins": 300, "resetsAt": 1787200159}}}}\n'
                ),
                "",
            ]
        def readline(self):
            if not self.lines:
                return ""
            return self.lines.pop(0)

    class FakeProc:
        def __init__(self):
            class FakeStdin:
                def write(self, _): pass
                def flush(self): pass
            self.stdin = FakeStdin()
            self.stdout = FakeStdout()
            self.pid = 9999
        def poll(self):
            return None

    def fake_popen(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common._real_binary",
        lambda _peer, _sys_dir=None: "dummy.exe",
    )

    ids = DummyIdSource()
    res = [r for r in poll_codex_usage(ids, "inst-1", "prof-1", deadline_sec=1.0) if hasattr(r, "evidence")]  # reset credits: test_reset_credits.py

    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.MEASURED
    assert obs.evidence.value.quota_pool_scope == "X-5H"
    assert obs.evidence.value.used_fraction == 0.5
    assert obs.evidence.value.resets_at == 1787200159


import json


AGY_USAGE_JSON = json.dumps({
    "status": "SUCCESS",
    "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"id": "gemini-weekly", "remaining_fraction": 0.0938, "reset_time": "2026-09-30T02:26:19Z"},
                        {"id": "gemini-5h", "remaining_fraction": 0.9995, "reset_time": "2026-09-28T09:11:04Z"},
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {"id": "3p-weekly", "remaining_fraction": 1.0, "reset_time": "2026-10-05T04:24:42Z"},
                        {"id": "3p-5h", "remaining_fraction": 1.0, "reset_time": "2026-09-28T09:24:42Z"},
                    ],
                },
            ]
        },
    },
})


def test_parse_agy_usage_output_preserves_all_four_windows():
    parsed = _parse_agy_usage_output(AGY_USAGE_JSON)
    assert set(parsed) == {"gemini-weekly", "gemini-5h", "3p-weekly", "3p-5h"}
    assert parsed["gemini-weekly"]["remaining_fraction"] == pytest.approx(0.0938)
    assert parsed["gemini-weekly"]["reset_time"] == "2026-09-30T02:26:19Z"


def _agy_json_with_separator() -> str:
    """One envelope line with a raw U+2028 inside a JSON string value, after a launcher line."""
    envelope = json.loads(AGY_USAGE_JSON)
    envelope["command"]["data"]["groups"][0]["name"] = "Gemini\u2028Models"
    return "launcher: starting\n" + json.dumps(envelope, ensure_ascii=False) + "\n"


def test_parse_agy_usage_output_fallback_keeps_line_separator_inside_json_string():
    text = _agy_json_with_separator()
    assert "\u2028" in text
    parsed = _parse_agy_usage_output(text)
    assert set(parsed) == {"gemini-weekly", "gemini-5h", "3p-weekly", "3p-5h"}
    assert parsed["gemini-weekly"]["group"] == "Gemini\u2028Models"


def test_agy_envelope_fallback_keeps_line_separator_inside_json_string():
    from peerhub.extensions.quota_probes.common import json_object_from_output

    envelope = json_object_from_output(_agy_json_with_separator())
    assert envelope is not None
    assert envelope["command"]["data"]["groups"][0]["name"] == "Gemini\u2028Models"


def test_poll_agy_usage_prefers_live_slash_command(monkeypatch, tmp_path):
    class Completed:
        returncode = 0
        stdout = AGY_USAGE_JSON
        stderr = ""

    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return Completed()

    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common.real_command",
        lambda peer, _sys_dir=None: ["agy.exe"] if peer == "ag" else None,
    )
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", fake_run)
    ids = DummyIdSource()
    observed_at = 1_790_000_000

    res = poll_agy_usage(
        ids,
        "ag",
        "standard",
        clock=lambda: observed_at,
        sys_dir=tmp_path / "_sys",
    )

    assert captured["argv"][1:4] == ["-p", "/usage", "--output-format"]
    assert [obs.extra["pool_scope"] for obs in res if obs.evidence.state == EvidenceState.ABSENT] == ["A-7D"]
    res = [obs for obs in res if obs.evidence.state == EvidenceState.MEASURED]
    assert len(res) == 4
    scopes = {obs.evidence.value.quota_pool_scope: obs for obs in res}
    assert scopes["G-7D"].evidence.value.remaining_fraction == pytest.approx(0.0938)
    assert scopes["G-7D"].evidence.value.resets_at == 1790735179
    assert all(obs.evidence.source_tag == "agy_cli_usage" for obs in res)

def test_poll_agy_usage_missing_file(tmp_path):
    ids = DummyIdSource()
    res = poll_agy_usage(ids, "inst-1", "prof-1", log_path=tmp_path / "nonexistent.json")
    assert len(res) == 1
    assert res[0].evidence.state == EvidenceState.ABSENT

def test_poll_agy_usage_stale_file(tmp_path, monkeypatch):
    import time
    log_file = tmp_path / "ag.json"
    log_file.write_text('{"quota": {}}', encoding="utf-8")

    # fake clock to be far in the future
    clock = lambda: time.time() + 1000

    ids = DummyIdSource()
    res = poll_agy_usage(ids, "inst-1", "prof-1", clock=clock, freshness_ttl=60, log_path=log_file)
    assert len(res) == 1
    assert res[0].evidence.state == EvidenceState.STALE

def test_poll_agy_usage_malformed_json(tmp_path):
    log_file = tmp_path / "ag.json"
    log_file.write_text('{not valid json', encoding="utf-8")

    ids = DummyIdSource()
    res = poll_agy_usage(ids, "inst-1", "prof-1", log_path=log_file)
    assert len(res) == 1
    assert res[0].evidence.state == EvidenceState.ERROR

def test_poll_agy_usage_success(tmp_path):
    log_file = tmp_path / "ag.json"
    log_file.write_text(json.dumps({
        "quota": {
            "gemini-5h": {
                "remaining_fraction": 0.2,
                "reset_in_seconds": 3600
            },
            "3p-weekly": {
                "remaining_fraction": 0.8,
                "reset_time": "2026-08-18T12:00:00Z"
            }
        }
    }), encoding="utf-8")

    ids = DummyIdSource()
    res = poll_agy_usage(ids, "inst-1", "prof-1", log_path=log_file)
    assert len(res) == 2

    scopes = {obs.evidence.value.quota_pool_scope: obs for obs in res}

    assert "G-5H" in scopes
    obs_g = scopes["G-5H"]
    assert obs_g.evidence.state == EvidenceState.MEASURED
    assert obs_g.evidence.value.used_fraction == pytest.approx(0.8)

    assert "3P-7D" in scopes
    obs_3p = scopes["3P-7D"]
    assert obs_3p.evidence.state == EvidenceState.MEASURED
    assert obs_3p.evidence.value.used_fraction == pytest.approx(0.2)


def test_real_binary_default_and_overrides(monkeypatch, tmp_path):
    # Implicit legacy layout is ignored, even when it exists.
    sys_dir = tmp_path / "_sys"
    default_npm = sys_dir / "env" / "nodejs" / "npm-global"
    default_npm.mkdir(parents=True)
    cc_default = default_npm / "claude.cmd"
    cc_default.write_text("@echo off\n")
    cx_default = default_npm / "codex.cmd"
    cx_default.write_text("@echo off\n")

    monkeypatch.delenv("PEERHUB_NPM_GLOBAL_DIR", raising=False)
    monkeypatch.delenv("PEERHUB_CC_BINARY", raising=False)
    monkeypatch.delenv("PEERHUB_CX_BINARY", raising=False)

    monkeypatch.setattr("peerhub.extensions.quota_probes.common.which", lambda name: None)
    assert _real_binary("cc", sys_dir) is None
    assert _real_binary("cx", sys_dir) is None

    # 2. PEERHUB_NPM_GLOBAL_DIR override
    custom_npm = tmp_path / "custom_npm"
    custom_npm.mkdir(parents=True)
    cc_custom_npm = custom_npm / "claude.cmd"
    cc_custom_npm.write_text("@echo off\n")
    cx_custom_npm = custom_npm / "codex.cmd"
    cx_custom_npm.write_text("@echo off\n")

    monkeypatch.setenv("PEERHUB_NPM_GLOBAL_DIR", str(custom_npm))
    assert _real_binary("cc", sys_dir) == str(cc_custom_npm)
    assert _real_binary("cx", sys_dir) == str(cx_custom_npm)

    # 3. Direct binary overrides PEERHUB_CC_BINARY / PEERHUB_CX_BINARY
    direct_cc = tmp_path / "bin" / "my_claude.exe"
    direct_cc.parent.mkdir(parents=True, exist_ok=True)
    direct_cc.write_text("")
    direct_cx = tmp_path / "bin" / "my_codex.exe"
    direct_cx.write_text("")

    monkeypatch.setenv("PEERHUB_CC_BINARY", str(direct_cc))
    monkeypatch.setenv("PEERHUB_CX_BINARY", str(direct_cx))
    assert _real_binary("cc", sys_dir) == str(direct_cc)
    assert _real_binary("cx", sys_dir) == str(direct_cx)


def test_poll_claude_usage_leaves_no_transcript(monkeypatch, tmp_path):
    """#1344: every probe added one transcript file to the project folder of its working directory."""
    commands: list[list[str]] = []

    def spawn(_cancellation, command, **_kwargs):
        commands.append(command)
        raise OSError("spy")

    monkeypatch.setattr("peerhub.extensions.quota_probes.common.spawn_probe", spawn)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda _peer, _sys_dir=None: ["dummy.exe"])
    poll_claude_usage(DummyIdSource(), "inst-1", "prof-1", sys_dir=tmp_path / "project" / "_sys")
    assert commands == [["dummy.exe", "--setting-sources=", "--no-session-persistence", "/usage"]]


def test_poll_claude_usage_config_dir_override(monkeypatch, tmp_path):
    captured_envs = []

    class FakeProc:
        pid = 1234
        def communicate(self, timeout=None):
            return "Usage: 50%", ""

    def fake_popen(*args, **kwargs):
        if args and args[0] and "/usage" in args[0]:
            captured_envs.append(kwargs.get("env", {}))
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common.real_command",
        lambda _peer, _sys_dir=None: ["dummy.exe"],
    )

    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    ids = DummyIdSource()

    # Existing _sys does not override vendor configuration.
    monkeypatch.delenv("PEERHUB_CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    poll_claude_usage(ids, "inst-1", "prof-1", sys_dir=sys_dir)
    assert "CLAUDE_CONFIG_DIR" not in captured_envs[-1]

    # Override: PEERHUB_CLAUDE_CONFIG_DIR
    custom_cfg = tmp_path / "custom_claude_config"
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", str(custom_cfg))
    poll_claude_usage(ids, "inst-1", "prof-1", sys_dir=sys_dir)
    assert captured_envs[-1]["CLAUDE_CONFIG_DIR"] == str(custom_cfg)


def test_poll_claude_usage_standalone_does_not_inject_portable_config(
    monkeypatch, tmp_path
):
    captured_envs = []

    class FakeProc:
        pid = 1234

        def communicate(self, timeout=None):
            return "unparseable", ""

    def fake_popen(*args, **kwargs):
        captured_envs.append(kwargs.get("env", {}))
        return FakeProc()

    monkeypatch.delenv("PEERHUB_CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "peerhub.extensions.quota_probes.common.real_command",
        lambda _peer, _sys_dir=None: ["claude.cmd"],
    )

    poll_claude_usage(
        DummyIdSource(), "cc", "standard", sys_dir=tmp_path / "missing-sys"
    )

    assert "CLAUDE_CONFIG_DIR" not in captured_envs[-1]


def test_poll_agy_usage_log_path_override(monkeypatch, tmp_path):
    custom_log = tmp_path / "custom_ag.json"
    custom_log.write_text(json.dumps({
        "quota": {
            "gemini-5h": {
                "remaining_fraction": 0.5,
                "reset_in_seconds": 1800
            }
        }
    }), encoding="utf-8")

    monkeypatch.setenv("PEERHUB_AG_STATUSLINE_LOG", str(custom_log))
    ids = DummyIdSource()
    res = poll_agy_usage(ids, "inst-1", "prof-1", log_path=None)
    assert len(res) == 1
    assert res[0].evidence.state == EvidenceState.MEASURED


def test_resolve_sys_dir_does_not_infer_layout_from_interpreter(monkeypatch, tmp_path):
    portable_sys = tmp_path / "portable" / "_sys"
    interpreter = portable_sys / "env" / "venv" / "Scripts" / "python.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b"python")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_SYS_DIR", raising=False)
    monkeypatch.setattr(sys, "executable", str(interpreter))

    assert resolve_sys_dir() == tmp_path / "_sys"


@pytest.fixture(autouse=True)
def _mock_probe_cleanup(monkeypatch):
    # Fake PIDs must never reach the OS; dedicated tests verify the shared helper.
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.kill_process_tree", lambda proc: True)


@pytest.mark.parametrize("peer", ["ag", "cc", "cx"])
def test_missing_explicit_binary_never_searches_path(monkeypatch, tmp_path, peer):
    key = f"PEERHUB_{peer.upper()}_BINARY"
    monkeypatch.setenv(key, str(tmp_path / "missing"))
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.which",
                        lambda name: pytest.fail("explicit override must not fall through"))
    with pytest.raises(FileNotFoundError, match=key):
        _real_binary(peer)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, -0.1, 1.5, 101])
def test_ag_invalid_fraction_is_never_measured(value, tmp_path):
    import json
    path = tmp_path / "quota.json"
    path.write_text(json.dumps({"quota": {"gemini-5h": {
        "remaining_fraction": value, "reset_in_seconds": 1800}}}), encoding="utf-8")
    obs = poll_agy_usage(DummyIdSource(), "ag", "standard", log_path=path)[0]
    assert obs.evidence.state == EvidenceState.ERROR
    assert obs.evidence.value is None
    envelope = {"command": {"name": "usage", "data": {"groups": [{"buckets": [
        {"id": "gemini-5h", "remaining_fraction": value, "reset_time": "2026-10-10T12:00:00Z"},
        {"id": "gemini-weekly", "remaining_fraction": 0.5, "reset_time": "2026-10-10T12:00:00Z"}
    ]}]}}}
    assert _parse_agy_usage_output(json.dumps(envelope)) == {}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, -0.1, 101])
def test_claude_invalid_percent_is_never_measured(value, monkeypatch):
    from peerhub.extensions.quota_probes.claude import _claude_usage_emit
    from datetime import datetime, timezone
    now = datetime(2026, 10, 10, tzinfo=timezone.utc)
    assert _claude_usage_emit("current session", value, "1pm", now) is None
    class Proc:
        pid = 9999
        def communicate(self, timeout):
            return f"Current session: {value}% used resets 1pm", ""
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda *a: ["claude"])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Proc())
    obs = poll_claude_usage(DummyIdSource(), "cc", "standard", clock=lambda: now.timestamp())[0]
    assert obs.evidence.state == EvidenceState.ERROR and obs.evidence.value is None


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_fraction_boundaries_are_valid(value):
    from peerhub.extensions.quota_probes.common import valid_fraction
    assert valid_fraction(value)


@pytest.mark.parametrize("value", [0, 1.5, 100])
def test_claude_percent_boundaries_are_valid(value):
    from peerhub.extensions.quota_probes.claude import _claude_usage_emit
    assert _claude_usage_emit("current session", value, "1pm")["used_frac"] == value / 100


def test_claude_probe_uses_shared_posix_tree_cleanup(monkeypatch):
    from types import SimpleNamespace

    from peerhub.extensions import process_tree
    calls, groups = [], []
    class Proc:
        pid = 12345
        def poll(self):
            return None
        def wait(self, timeout=None):
            return -9
        def communicate(self, timeout):
            raise subprocess.TimeoutExpired("claude", timeout)
    monkeypatch.setattr(claude.sys, "platform", "linux")
    monkeypatch.setattr(common, "os", SimpleNamespace(name="posix", environ=common.os.environ))
    monkeypatch.setattr(common, "kill_process_tree", process_tree.kill_process_tree)
    monkeypatch.setattr(process_tree.os, "killpg", lambda pid, sig: groups.append(pid), raising=False)
    monkeypatch.setattr(process_tree.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(common, "real_command", lambda *a: ["claude"])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: (calls.append(k) or Proc()))
    obs = poll_claude_usage(DummyIdSource(), "cc", "standard")[0]
    assert obs.evidence.state == EvidenceState.ERROR
    assert calls[0]["start_new_session"] is True and groups == [12345]


def test_ag_does_not_read_implicit_legacy_log(monkeypatch, tmp_path):
    import json
    path = tmp_path / "_sys" / "data" / "temp" / "ag_statusline_stdin.log"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"quota": {"gemini-5h": {
        "remaining_fraction": 0.5, "reset_in_seconds": 1800}}}), encoding="utf-8")
    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda *a: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_SYS_DIR", raising=False)
    obs = poll_agy_usage(DummyIdSource(), "ag", "standard")[0]
    assert obs.evidence.state == EvidenceState.UNKNOWN and obs.evidence.value is None


def test_claude_usage_reset_resolves_known_timezone_abbreviations():
    from datetime import datetime, timezone, timedelta
    from peerhub.extensions.quota_probes.claude import _parse_claude_usage_reset

    # Now in KST (+09:00): 2026-10-12 19:00 KST = 2026-10-12 10:00 UTC = 2026-10-12 06:00 EDT
    kst = timezone(timedelta(hours=9))
    now_kst = datetime(2026, 10, 12, 19, 0, 0, tzinfo=kst)

    # 1. EDT (UTC-4)
    dt_edt = _parse_claude_usage_reset("5:00pm (EDT)", now=now_kst)
    assert dt_edt is not None
    assert dt_edt.utcoffset() == timedelta(hours=-4)
    # 5:00pm EDT is Oct 12 17:00 EDT = Oct 12 21:00 UTC
    assert dt_edt.astimezone(timezone.utc) == datetime(2026, 10, 12, 21, 0, 0, tzinfo=timezone.utc)

    # 2. EST (UTC-5)
    dt_est = _parse_claude_usage_reset("5:00pm (EST)", now=now_kst)
    assert dt_est is not None
    assert dt_est.utcoffset() == timedelta(hours=-5)
    assert dt_est.astimezone(timezone.utc) == datetime(2026, 10, 12, 22, 0, 0, tzinfo=timezone.utc)

    # 3. PDT (UTC-7)
    dt_pdt = _parse_claude_usage_reset("5:00pm (PDT)", now=now_kst)
    assert dt_pdt is not None
    assert dt_pdt.utcoffset() == timedelta(hours=-7)
    assert dt_pdt.astimezone(timezone.utc) == datetime(2026, 10, 13, 0, 0, 0, tzinfo=timezone.utc)

    # 4. PST (UTC-8)
    dt_pst = _parse_claude_usage_reset("5:00pm (PST)", now=now_kst)
    assert dt_pst is not None
    assert dt_pst.utcoffset() == timedelta(hours=-8)
    assert dt_pst.astimezone(timezone.utc) == datetime(2026, 10, 13, 1, 0, 0, tzinfo=timezone.utc)

    # 5. UTC
    dt_utc = _parse_claude_usage_reset("5:00pm (UTC)", now=now_kst)
    assert dt_utc is not None
    assert dt_utc.utcoffset() == timedelta(0)


def test_claude_usage_reset_midnight_boundaries():
    from datetime import datetime, timezone, timedelta
    from peerhub.extensions.quota_probes.claude import _parse_claude_usage_reset

    # Case A: Local system is in KST, already past midnight (Oct 12 05:00 KST),
    # but in EDT (UTC-4) it is still previous day: Oct 11 16:00 EDT!
    kst = timezone(timedelta(hours=9))
    now = datetime(2026, 10, 12, 5, 0, 0, tzinfo=kst)
    # Reset is 5:00pm EDT. In EDT, 5:00pm today (Oct 11) is 1 hour in the future!
    res = _parse_claude_usage_reset("5:00pm (EDT)", now=now)
    assert res is not None
    assert res.year == 2026 and res.month == 10 and res.day == 11
    assert res.hour == 17 and res.minute == 0
    assert res.utcoffset() == timedelta(hours=-4)
    # In UTC, Oct 11 17:00 EDT = Oct 11 21:00 UTC
    assert res.astimezone(timezone.utc) == datetime(2026, 10, 11, 21, 0, 0, tzinfo=timezone.utc)

    # Case B: Reset time was earlier than now in EDT -> rolls over midnight to next calendar day
    edt = timezone(timedelta(hours=-4))
    now_late = datetime(2026, 10, 11, 23, 50, 0, tzinfo=edt)
    res_next = _parse_claude_usage_reset("12:15am (EDT)", now=now_late)
    assert res_next is not None
    assert res_next.year == 2026 and res_next.month == 10 and res_next.day == 12
    assert res_next.hour == 0 and res_next.minute == 15
    assert res_next - now_late == timedelta(minutes=25)


def test_claude_usage_rejects_unsupported_explicit_timezone(monkeypatch):
    import subprocess
    from peerhub.extensions.quota_probes import UnsupportedTimezoneError
    from peerhub.extensions.quota_probes.claude import _parse_claude_usage_reset
    from peerhub.extensions.observation_model import EvidenceState

    # Direct parse raises UnsupportedTimezoneError
    with pytest.raises(UnsupportedTimezoneError, match="unsupported timezone: UNSUPPORTED_TZ"):
        _parse_claude_usage_reset("5:00pm (UNSUPPORTED_TZ)")

    # Probe poll fails closed with UNAVAILABLE evidence
    class FakeProc:
        pid = 9999
        def communicate(self, timeout=None):
            return ("Current session: 50% used resets 5:00pm (UNSUPPORTED_TZ)\n", "")

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr("peerhub.extensions.quota_probes.common._real_binary", lambda *a, **k: "dummy.exe")

    res = poll_claude_usage(DummyIdSource(), "inst-1", "prof-1")
    assert len(res) == 1
    obs = res[0]
    assert obs.evidence.state == EvidenceState.UNAVAILABLE
    assert obs.extra["reason"] == "unsupported_timezone"


@pytest.mark.parametrize(
    ("zone", "now_text", "reset_text", "expected_utc", "offset_hours"),
    [
        ("Asia/Seoul", "2026-10-12T10:00:00+00:00", "8pm", "2026-10-12T11:00:00+00:00", 9),
        ("Asia/Seoul", "2026-10-12T15:05:00+00:00", "12:15am", "2026-10-12T15:15:00+00:00", 9),
        ("Asia/Seoul", "2026-10-12T14:50:00+00:00", "12:15am", "2026-10-12T15:15:00+00:00", 9),
        ("Asia/Seoul", "2026-12-31T15:05:00+00:00", "Jan 1, 12:15am", "2026-12-31T15:15:00+00:00", 9),
        ("America/New_York", "2026-03-07T17:00:00+00:00", "5pm", "2026-03-07T22:00:00+00:00", -5),
        ("America/New_York", "2026-03-08T16:00:00+00:00", "5pm", "2026-03-08T21:00:00+00:00", -4),
        ("America/New_York", "2026-03-08T04:50:00+00:00", "3:15am", "2026-03-08T07:15:00+00:00", -4),
        ("America/New_York", "2026-10-31T16:00:00+00:00", "5pm", "2026-10-31T21:00:00+00:00", -4),
        ("America/New_York", "2026-11-01T17:00:00+00:00", "5pm", "2026-11-01T22:00:00+00:00", -5),
        ("America/New_York", "2026-11-01T03:50:00+00:00", "2:15am", "2026-11-01T07:15:00+00:00", -5),
        ("America/New_York", "2026-10-12T00:00:00+00:00", "9pm", "2026-10-12T01:00:00+00:00", -4),
        ("America/Los_Angeles", "2026-01-12T18:00:00+00:00", "5pm", "2026-01-13T01:00:00+00:00", -8),
        ("America/Los_Angeles", "2026-07-12T17:00:00+00:00", "5pm", "2026-07-13T00:00:00+00:00", -7),
        ("America/Los_Angeles", "2026-10-12T06:50:00+00:00", "12:15am", "2026-10-12T07:15:00+00:00", -7),
    ],
)
def test_claude_iana_reset_dates_and_dst(zone, now_text, reset_text, expected_utc, offset_hours):
    from datetime import datetime, timedelta, timezone
    from peerhub.extensions.quota_probes.claude import _parse_claude_usage_reset

    reset = _parse_claude_usage_reset(
        f"{reset_text} ({zone})", now=datetime.fromisoformat(now_text)
    )

    assert reset is not None
    assert reset.astimezone(timezone.utc) == datetime.fromisoformat(expected_utc)
    assert reset.utcoffset() == timedelta(hours=offset_hours)


@pytest.mark.parametrize(
    ("abbreviation", "offset_hours"),
    [("EDT", -4), ("EST", -5), ("PDT", -7), ("PST", -8),
     ("CDT", -5), ("CST", -6), ("MDT", -6), ("MST", -7),
     ("UTC", 0), ("GMT", 0), ("KST", 9), ("JST", 9)],
)
def test_claude_abbreviations_work_without_timezone_database(monkeypatch, abbreviation, offset_hours):
    from datetime import datetime, timedelta, timezone

    def missing_zone(name):
        pytest.fail(f"fixed offsets must not require a timezone database: {name}")

    monkeypatch.setattr(common, "ZoneInfo", missing_zone)
    reset = claude._parse_claude_usage_reset(
        f"5pm ({abbreviation})", now=datetime(2026, 10, 12, tzinfo=timezone.utc)
    )
    assert reset is not None
    assert reset.utcoffset() == timedelta(hours=offset_hours)


@pytest.mark.parametrize("output", [
    "Current session: 50% used resets 8pm (Asia/Seoul)\n",
    "Current session\n50% used\nResets 8pm (Asia/Seoul)\n"
    "Current week (all models)\n25% used\nResets Oct 16, 12pm (Asia/Seoul)\n",
])
def test_claude_provider_output_with_iana_zone_is_measured(monkeypatch, output):
    from datetime import datetime, timezone

    class FakeProc:
        pid = 9999
        returncode = 0

        def communicate(self, timeout=None):
            return output, ""

    monkeypatch.setattr(common, "real_command", lambda *a: ["claude"])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProc())
    now = datetime(2026, 10, 12, 10, tzinfo=timezone.utc)
    observations = poll_claude_usage(
        DummyIdSource(), "inst-1", "prof-1", clock=lambda: now.timestamp()
    )

    measured = [obs for obs in observations if obs.evidence.state == EvidenceState.MEASURED]
    assert len(measured) == (2 if "Current week" in output else 1)
    absent = sorted(obs.extra["pool_scope"] for obs in observations if obs.evidence.state == EvidenceState.ABSENT)
    assert absent == (["F-7D"] if "Current week" in output else ["C-7D", "F-7D"])  # exactly the declared pools the report omits (P4)
    assert len(observations) == len(measured) + len(absent)  # nothing else (no ERROR/UNKNOWN rows)
    measurement = observations[0].evidence.value
    assert measurement is not None
    assert measurement.quota_pool_scope == "C-5H"
    assert measurement.used_fraction == 0.5
    assert measurement.resets_at == int(datetime(2026, 10, 12, 11, tzinfo=timezone.utc).timestamp())


def test_claude_missing_timezone_database_is_unavailable(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError

    def missing_zone(name):
        raise ZoneInfoNotFoundError(name)

    class FakeProc:
        pid = 9999

        def communicate(self, timeout=None):
            return "Current session: 50% used resets 8pm (Asia/Seoul)\n", ""

    monkeypatch.setattr(common, "ZoneInfo", missing_zone)
    monkeypatch.setattr(common, "real_command", lambda *a: ["claude"])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProc())

    observations = poll_claude_usage(DummyIdSource(), "inst-1", "prof-1")

    assert len(observations) == 1
    assert observations[0].evidence.state == EvidenceState.UNAVAILABLE
    assert observations[0].evidence.value is None
    assert observations[0].extra["reason"] == "timezone_database_missing"
    assert observations[0].extra["probe_failure"]["phase"] == "parse"
    assert observations[0].extra["probe_failure"]["detail"] == "timezone_database_missing"


def test_claude_bad_weekly_zone_keeps_valid_session_without_a_zero_row_diagnostic(monkeypatch):
    output = ("Current session: 50% used resets 8pm (UTC)\n"
              "Current week (all models): 25% used resets Oct 16, 12pm (UNSUPPORTED_TZ)\n")
    monkeypatch.setattr(common, "real_command", lambda *a: ["claude"])
    monkeypatch.setattr(claude.ClaudeProbeLauncher, "run",
                        lambda *a, **kw: subprocess.CompletedProcess([], 0, output, ""))
    readings = poll_claude_usage(DummyIdSource(), "inst-1", "prof-1")
    assert readings[0].evidence.value.quota_pool_scope == "C-5H"
    assert not readings[0].extra["capture_complete"]
    assert [row.evidence.state for row in readings] == [EvidenceState.MEASURED, EvidenceState.UNKNOWN, EvidenceState.UNKNOWN]
    assert all("probe_failure" not in row.extra for row in readings)


def test_agy_argon_weekly_bucket_maps_to_a_7d_without_unknown_pools(monkeypatch, tmp_path):
    import json

    payload = {
        "status": "SUCCESS",
        "num_turns": 0,
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-5h", "remaining_fraction": 0.9, "reset_time": "2026-10-18T07:00:00Z"},
                            {"id": "gemini-weekly", "remaining_fraction": 0.85, "reset_time": "2026-10-24T00:00:00Z"},
                        ],
                    },
                    {
                        "name": "Gemini 4 Argon",
                        "buckets": [
                            {"id": "gemini-argon-wtu-weekly", "remaining_fraction": 0.98, "reset_time": "2026-10-23T06:00:00Z"},
                        ],
                    },
                ]
            },
        },
    }

    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    monkeypatch.setattr(common, "real_command", lambda peer, _s=None: ["agy.exe"] if peer == "ag" else None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe",
        lambda *a, **k: subprocess.CompletedProcess(args=["agy.exe"], returncode=0, stdout=json.dumps(payload), stderr=""),
    )

    observations = poll_agy_usage(DummyIdSource(), "ag", "standard", clock=lambda: 1_790_000_000, sys_dir=sys_dir)
    pools = {obs.evidence.value.quota_pool_scope: obs for obs in observations if obs.evidence.value is not None}
    assert set(pools.keys()) == {"G-5H", "G-7D", "A-7D"}
    argon_obs = pools["A-7D"]
    assert argon_obs.evidence.state == EvidenceState.MEASURED
    assert argon_obs.evidence.value.remaining_fraction == pytest.approx(0.98)
    assert argon_obs.evidence.value.used_fraction == pytest.approx(0.02)
    assert "unknown_pools" not in argon_obs.extra


def test_parse_agy_usage_output_against_live_fixture():
    fixture_path = Path(__file__).parents[1] / "fixtures" / "telemetry" / "agy-usage-fixture.json"
    text = fixture_path.read_text(encoding="utf-8")
    parsed = _parse_agy_usage_output(text)

    # 5 buckets present across the 3 groups
    assert set(parsed.keys()) == {
        "gemini-weekly",
        "gemini-5h",
        "3p-weekly",
        "3p-5h",
        "gemini-argon-wtu-weekly",
    }

    # Derived pool labels
    assert parsed["gemini-weekly"]["label"] == "G-7D"
    assert parsed["gemini-5h"]["label"] == "G-5H"
    assert parsed["3p-weekly"]["label"] == "3P-7D"
    assert parsed["3p-5h"]["label"] == "3P-5H"
    assert parsed["gemini-argon-wtu-weekly"]["label"] == "A-7D"

    # Remaining fractions preserved losslessly from payload
    assert parsed["gemini-weekly"]["remaining_fraction"] == pytest.approx(0.1249094307422638)
    assert parsed["gemini-5h"]["remaining_fraction"] == pytest.approx(0.9966447353363037)
    assert parsed["3p-weekly"]["remaining_fraction"] == pytest.approx(0.1329655945301056)
    assert parsed["3p-5h"]["remaining_fraction"] == pytest.approx(1.0)
    assert parsed["gemini-argon-wtu-weekly"]["remaining_fraction"] == pytest.approx(0.40645745396614075)

    # Resets preserved losslessly
    assert parsed["gemini-weekly"]["reset_time"] == "2026-10-24T00:19:08Z"
    assert parsed["gemini-5h"]["reset_time"] == "2026-10-18T11:30:40Z"
    assert parsed["3p-weekly"]["reset_time"] == "2026-10-21T00:10:27Z"
    assert parsed["3p-5h"]["reset_time"] == "2026-10-18T11:38:40Z"
    assert parsed["gemini-argon-wtu-weekly"]["reset_time"] == "2026-10-24T16:47:06Z"


def test_poll_agy_usage_with_fixture_measures_all_five_pools_without_drift(monkeypatch, tmp_path):
    fixture_path = Path(__file__).parents[1] / "fixtures" / "telemetry" / "agy-usage-fixture.json"
    text = fixture_path.read_text(encoding="utf-8")

    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda peer, _s=None: ["agy.exe"] if peer == "ag" else None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe",
        lambda *a, **k: subprocess.CompletedProcess(args=["agy.exe"], returncode=0, stdout=text, stderr=""),
    )

    observations = poll_agy_usage(DummyIdSource(), "ag", "standard", clock=lambda: 1_790_000_000, sys_dir=sys_dir)
    pools = {obs.evidence.value.quota_pool_scope: obs for obs in observations if obs.evidence.value is not None}
    assert set(pools.keys()) == {"G-5H", "G-7D", "3P-5H", "3P-7D", "A-7D"}
    for pool_id, obs in pools.items():
        assert obs.evidence.state == EvidenceState.MEASURED
        assert obs.evidence.value.remaining_step is None
        assert "unknown_pools" not in obs.extra


def test_poll_agy_usage_preserves_unregistered_bucket_as_drift_without_mapping_pool_label(monkeypatch, tmp_path):
    payload = {
        "status": "SUCCESS",
        "num_turns": 0,
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-weekly", "remaining_fraction": 0.85, "reset_time": "2026-10-24T00:00:00Z"},
                            {"id": "gemini-new-preview-5h", "window": "5h", "remaining_fraction": 0.95, "reset_time": "2026-10-18T12:00:00Z"},
                        ],
                    }
                ]
            },
        },
    }
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda peer, _s=None: ["agy.exe"] if peer == "ag" else None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe",
        lambda *a, **k: subprocess.CompletedProcess(args=["agy.exe"], returncode=0, stdout=json.dumps(payload), stderr=""),
    )

    observations = poll_agy_usage(DummyIdSource(), "ag", "standard", clock=lambda: 1_790_000_000, sys_dir=sys_dir)
    # Only registered bucket gemini-weekly gets a pool label; unfamiliar gemini-new-preview-5h does NOT get mapped to G-5H
    scopes = [obs.evidence.value.quota_pool_scope for obs in observations if obs.evidence.value is not None]
    assert scopes == ["G-7D"]
    for obs in observations:
        if obs.evidence.value is not None:  # every measurement still carries the drift annotation
            assert obs.extra.get("unknown_pools") == ["gemini-new-preview-5h"]
    # Drift (unknown bucket id): the other declared pools are NOT inferred absent - they may merely be renamed.
    assert EvidenceState.ABSENT not in [obs.evidence.state for obs in observations]
    assert len(observations) == 1


def test_poll_agy_usage_emits_conflict_observation_on_envelope_group_conflict(monkeypatch, tmp_path):
    payload = {
        "status": "SUCCESS",
        "num_turns": 0,
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            # gemini-weekly is registered as G-7D (Gemini Models), but here appears under Claude and GPT models!
                            {"id": "gemini-weekly", "remaining_fraction": 0.85, "reset_time": "2026-10-24T00:00:00Z"},
                            {"id": "3p-weekly", "remaining_fraction": 0.50, "reset_time": "2026-10-24T00:00:00Z"},
                        ],
                    }
                ]
            },
        },
    }
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda peer, _s=None: ["agy.exe"] if peer == "ag" else None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe",
        lambda *a, **k: subprocess.CompletedProcess(args=["agy.exe"], returncode=0, stdout=json.dumps(payload), stderr=""),
    )

    observations = poll_agy_usage(DummyIdSource(), "ag", "standard", clock=lambda: 1_790_000_000, sys_dir=sys_dir)
    # Fixed label G-7D must NOT be silently trusted for conflicting bucket
    measured = {obs.evidence.value.quota_pool_scope: obs for obs in observations if obs.evidence.value is not None}
    assert "G-7D" not in measured
    assert "3P-7D" in measured
    assert measured["3P-7D"].evidence.state == EvidenceState.MEASURED

    # Conflicting bucket emits an ERROR observation with conflict details and flags drift
    conflict_obs = [obs for obs in observations if obs.evidence.state == EvidenceState.ERROR]
    assert len(conflict_obs) == 1
    assert conflict_obs[0].evidence.evidence_ref == "probe:ag:conflict"
    assert conflict_obs[0].extra.get("reason") == "envelope_consistency_conflict"
    assert conflict_obs[0].extra.get("bucket") == "gemini-weekly"
    assert "Claude and GPT models" in conflict_obs[0].extra.get("conflict", "")
    assert "gemini-weekly" in conflict_obs[0].extra.get("unknown_pools", [])


def test_poll_agy_usage_emits_conflict_observation_on_envelope_window_conflict(monkeypatch, tmp_path):
    payload = {
        "status": "SUCCESS",
        "num_turns": 0,
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            # gemini-weekly is registered as 7D, but here appears with window 5h!
                            {"id": "gemini-weekly", "window": "5h", "remaining_fraction": 0.85, "reset_time": "2026-10-24T00:00:00Z"},
                        ],
                    }
                ]
            },
        },
    }
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.real_command", lambda peer, _s=None: ["agy.exe"] if peer == "ag" else None)
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.run_text_probe",
        lambda *a, **k: subprocess.CompletedProcess(args=["agy.exe"], returncode=0, stdout=json.dumps(payload), stderr=""),
    )

    observations = poll_agy_usage(DummyIdSource(), "ag", "standard", clock=lambda: 1_790_000_000, sys_dir=sys_dir)
    measured = [obs for obs in observations if obs.evidence.value is not None]
    assert len(measured) == 0
    conflict_obs = [obs for obs in observations if obs.evidence.state == EvidenceState.ERROR]
    assert len(conflict_obs) == 1
    assert conflict_obs[0].extra.get("bucket") == "gemini-weekly"
    assert "window" in conflict_obs[0].extra.get("conflict", "")




@pytest.mark.parametrize("spawn_seconds,expected_budget", [(4, 11), (16, None)])
def test_claude_startup_counts_against_usage_deadline(tmp_path, monkeypatch, spawn_seconds, expected_budget):
    from contextlib import nullcontext
    from types import SimpleNamespace

    now = 1.0
    communicated = []
    finished = []
    launcher = claude.ClaudeProbeLauncher(None)
    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext(str(tmp_path.resolve())))
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable])

    def communicate(timeout):
        communicated.append(timeout)
        return "ok", ""

    def spawn(*a, **k):
        nonlocal now
        now += spawn_seconds
        return SimpleNamespace(communicate=communicate, returncode=0)

    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", lambda *_: finished.append(True) or True)
    if expected_budget is None:
        with pytest.raises(subprocess.TimeoutExpired):
            launcher.run(["/usage"], 15, None)
        assert communicated == []
    else:
        assert launcher.run(["/usage"], 15, None).stdout == "ok"
        assert communicated == [expected_budget]
    assert finished == [True]
