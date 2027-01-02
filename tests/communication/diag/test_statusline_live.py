"""Row 91 prerequisite with a disposable project and an explicit live opt-in."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from contextlib import closing, nullcontext
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from peerhub.extensions import win_job
from peerhub.extensions.quota_probes import claude, common


@pytest.fixture
def marker_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    settings = project / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    marker = project / "session-started"
    hook = project / "mark.py"
    hook.write_text(
        "from pathlib import Path\n"
        "with Path(__file__).with_name('session-started').open('a') as output:\n"
        "    output.write('start\\n')\n",
        encoding="utf-8",
    )
    command = shlex.join([Path(sys.executable).as_posix(), hook.as_posix()])
    settings.write_text(json.dumps({"hooks": {"SessionStart": [{
        "hooks": [{"type": "command", "command": command}],
    }]}}), encoding="utf-8")
    return project, marker


def _run_owned(
    command: list[str], cwd: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    *, blocked: bool = False,
) -> tuple[int, str, str]:
    jobs: list[win_job.Job] = []
    cleanup_verified: list[bool] = []
    with monkeypatch.context() as patch:
        if os.name == "nt":
            create_job = win_job.Job
            resolve_resume = win_job.resolve_resume_process

            class VerifiedJob(create_job):
                def __init__(self, handle: int) -> None:
                    super().__init__(handle)
                    jobs.append(self)

                def terminate_and_close(self) -> None:
                    try:
                        self.terminate()
                        deadline = time.monotonic() + 5
                        while self.active() and time.monotonic() < deadline:
                            time.sleep(.01)
                        cleanup_verified.append(not self.active())
                    finally:
                        self.close()

            def guarded_resume():
                resume = resolve_resume()

                def run(handle: int) -> None:
                    if not jobs:
                        raise win_job.ProbeResumeError("launcher job assignment failed before execution")
                    resume(handle)

                return run

            patch.setattr(win_job, "Job", VerifiedJob)
            patch.setattr(win_job, "resolve_resume_process", guarded_resume)

        with closing(common.ProbeCancellation()) as owner:
            try:
                process = owner.spawn(command, cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as exc:
                pytest.fail(f"prerequisite failed: owned launcher unavailable ({type(exc).__name__})", pytrace=False)
            try:
                stdout, stderr = process.communicate(timeout=3 if blocked else 35)
            except subprocess.TimeoutExpired:
                owner.finish(process)
                if not blocked:
                    pytest.fail("prerequisite failed: owned launcher timed out", pytrace=False)
                try:
                    stdout, stderr = process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    pytest.fail("prerequisite failed: cleanup left a descendant pipe open", pytrace=False)
            else:
                assert not blocked, "prerequisite failed: fake launcher did not remain blocked"
            finally:
                owner.finish(process)
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()
            assert process.poll() is not None, "prerequisite failed: launcher did not exit"
            assert not jobs or cleanup_verified == [True], (
                "prerequisite failed: could not verify exit of the owned launcher job")
            return process.returncode, stdout, stderr


def _login(text: str) -> tuple[str, object]:
    payload = common.json_object_from_output(text)
    if payload is None or payload.get("loggedIn") is not True:
        pytest.fail("prerequisite failed: auth status did not confirm login", pytrace=False)
    for key in ("accountUuid", "email"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return key, value
    pytest.fail("prerequisite failed: auth status supplies no comparable login identity", pytrace=False)


def test_cc_auth_failure_does_not_expose_payload() -> None:
    with pytest.raises(pytest.fail.Exception) as failure:
        _login('{"loggedIn":false,"email":"synthetic-private@example.invalid"}')
    assert failure.value.pytrace is False
    assert "synthetic-private" not in str(failure.value)


def _project_hook_exposed(argv: list[str], cwd: Path, project: Path) -> bool:
    return cwd.is_relative_to(project) or "--setting-sources=" not in argv


@pytest.mark.parametrize(("in_project", "restricted", "exposed"), [
    (True, False, True), (True, True, True), (False, False, True), (False, True, False),
])
def test_cc_fixture_detects_each_missing_isolation_control(in_project: bool, restricted: bool, exposed: bool) -> None:
    project = Path("fixture-project")
    flags = ["--setting-sources="] if restricted else []
    assert _project_hook_exposed([*flags, "/usage"], project if in_project else Path("fixture-scratch"), project) is exposed


@pytest.mark.parametrize("live", [
    pytest.param(False, id="fake"),
    pytest.param(True, id="live", marks=[pytest.mark.live, pytest.mark.real_home]),
])
def test_cc_project_start_hook_isolation(
    live: bool, tmp_path: Path, marker_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not live:
        _fake_refresh(tmp_path, *marker_project, monkeypatch, capsys)
        return
    if os.environ.get("PEERHUB_SL98_LIVE") != "1" or os.environ.get("PEERHUB_LIVE") != "1" or os.environ.get("CI"):
        pytest.fail("local opt-in requires PEERHUB_SL98_LIVE=1 and PEERHUB_LIVE=1 outside CI", pytrace=False)
    project, marker = marker_project
    for ancestor in project.parents:
        assert not (ancestor / ".claude").exists(), "prerequisite failed: scratch is under Claude project discovery"
    launch = common.launch_command("cc")
    assert launch, "prerequisite failed: no Claude launcher resolved"
    env = common.launch_env("cc")
    config = (env.get("PEERHUB_CLAUDE_CONFIG_DIR") or env.get("PEERHUB_SL98_CC_CONFIG_DIR")
              or env.get("CLAUDE_CONFIG_DIR"))
    if config:
        env["CLAUDE_CONFIG_DIR"] = str((Path.cwd() / Path(config).expanduser()).resolve())

    code, _, _ = _run_owned([*launch, "--no-session-persistence", "-p", "Reply with OK."], project, env, monkeypatch)
    assert code == 0 and marker.is_file() and marker.read_bytes(), (
        "prerequisite failed: ordinary project start did not write the marker")
    marker.unlink()

    with pytest.MonkeyPatch.context() as patch:
        # Outside the marker project, with no project settings in the ancestor chain.
        cwd = tmp_path / "isolated"
        cwd.mkdir()
        code, baseline, _ = _run_owned([*launch, "auth", "status"], cwd, env, patch)
        assert code == 0, "prerequisite failed: baseline auth status failed"
        original_login = _login(baseline)

        code, stdout, stderr = _run_owned(
            [*launch, "--setting-sources=", "--no-session-persistence", "/usage"], cwd, env, patch,
        )
        quotas, _, _ = claude._parse_claude_usage(stdout + "\n" + stderr, datetime.now().astimezone())
        if code != 0 or not quotas:
            pytest.fail("prerequisite failed: restricted /usage gave no usable quota", pytrace=False)
        assert not marker.exists(), "prerequisite failed: restricted /usage wrote the project marker"

        code, auth, diagnostic = _run_owned([*launch, "--setting-sources=", "auth", "status"], cwd, env, patch)
        if claude._settings_sources_rejected(subprocess.CompletedProcess([], code, auth, diagnostic)):
            code, auth, _ = _run_owned([*launch, "auth", "status"], cwd, env, patch)
        assert code == 0, "prerequisite failed: isolated auth status failed"
        if _login(auth) != original_login:
            pytest.fail("prerequisite failed: isolated launcher lost the original login", pytrace=False)
        code, version, _ = _run_owned([*launch, "--setting-sources=", "--version"], cwd, env, patch)
        if code != 0 or not version.strip():
            pytest.fail("prerequisite failed: isolated version lookup failed", pytrace=False)
        assert not marker.exists(), "prerequisite failed: an isolated companion call wrote the project marker"
        assert not list(cwd.iterdir()), "prerequisite failed: launcher left files in its isolated cwd"
        cwd.rmdir()

    _verify_live_refresh(project, marker, env, original_login, monkeypatch, capsys)


def _capture_auth(run, outputs):
    def capture_auth(self, args, timeout, cancellation, **options):
        result = run(self, args, timeout, cancellation, **options)
        if args[-2:] == ["auth", "status"] and result.returncode == 0:
            outputs.append(result.stdout or "")
        return result

    return capture_auth


def test_live_auth_capture_wrapper_forwards_usage_diagnostics():
    from unittest.mock import Mock

    outputs = []
    attempt = object()
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "fixture", ""))
    wrapper = _capture_auth(run, outputs)
    wrapper(None, ["/usage"], 1, None, attempt=attempt)
    run.assert_called_once_with(None, ["/usage"], 1, None, attempt=attempt)
    assert outputs == []
    wrapper(None, ["auth", "status"], 1, None)
    assert outputs == ["fixture"]


def _verify_live_refresh(
    project: Path, marker: Path, env: dict[str, str], baseline_login: tuple[str, object],
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from peerhub.cli.app import main
    from peerhub.core import load_limits
    from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX, quota_account_scope
    from tests.communication.harness.observation import ObservationHarness

    harness = ObservationHarness(project)
    sys_dir = project / "_sys"
    login_root = env.get("CLAUDE_CONFIG_DIR")
    expected_scope = quota_account_scope("cc", config_root=login_root, env=env)
    if not expected_scope or not expected_scope.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX):
        pytest.fail("prerequisite failed: Claude login has no verified quota scope", pytrace=False)
    auth_outputs: list[str] = []
    with monkeypatch.context() as patch:
        patch.chdir(project)
        patch.setattr(load_limits, "read_resources", load_limits.ResourceSample)
        patch.delenv("PEERHUB_CLAUDE_CONFIG_DIR", raising=False)
        if login_root:
            patch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", login_root)
        patch.setattr(claude.ClaudeProbeLauncher, "run", _capture_auth(claude.ClaudeProbeLauncher.run, auth_outputs))
        try:
            result = main(["--db", str(harness.db_path), "observation", "refresh",
                           "--peers", "cc", "--system-dir", str(sys_dir)])
        finally:
            capsys.readouterr()  # Keep live quota values and provider diagnostics out of failure reports.
    if not auth_outputs or any(_login(output) != baseline_login for output in auth_outputs):
        pytest.fail("production refresh used a different Claude login", pytrace=False)
    with harness.obs.read_tx() as conn:
        measurements = conn.execute(
            "SELECT payload_json FROM observations WHERE subject_ref = 'cc' AND kind = 'quota' AND state = 'MEASURED'"
        ).fetchall()
    if result != 0 or not measurements or any(
        json.loads(row["payload_json"]).get("account_scope") != expected_scope for row in measurements
    ):
        pytest.fail("production refresh did not store a measurement for the selected Claude login", pytrace=False)
    if marker.exists():
        pytest.fail("production refresh wrote the Claude project hook marker", pytrace=False)


def test_live_refresh_rejects_wrong_auth_identity_with_matching_stored_scope(monkeypatch, capsys) -> None:
    from peerhub.cli import app
    from peerhub.core import peer_kinds
    from tests.communication.harness import observation

    scope = peer_kinds.QUOTA_ACCOUNT_SCOPE_PREFIX + "fixture-scope"
    rows = [{"payload_json": json.dumps({"account_scope": scope})}]
    connection = SimpleNamespace(execute=lambda _: SimpleNamespace(fetchall=lambda: rows))
    harness = SimpleNamespace(db_path="fixture-db", obs=SimpleNamespace(read_tx=lambda: nullcontext(connection)))
    monkeypatch.setattr(observation, "ObservationHarness", lambda _: harness)
    monkeypatch.setattr(peer_kinds, "quota_account_scope", lambda *_a, **_k: scope)
    monkeypatch.setattr(claude.ClaudeProbeLauncher, "run", lambda _self, args, *_a, **_k: subprocess.CompletedProcess(
        args, 0, '{"loggedIn":true,"accountUuid":"synthetic-wrong-account"}', ""))

    def refresh(_args):
        claude.ClaudeProbeLauncher(None).run(["--setting-sources=", "auth", "status"], 1, None)
        return 0

    monkeypatch.setattr(app, "main", refresh)
    project = Path.cwd()
    with pytest.raises(pytest.fail.Exception, match="production refresh used a different Claude login") as failure:
        _verify_live_refresh(project, project / "unused-marker", {}, ("accountUuid", "fixture-baseline"), monkeypatch, capsys)
    assert failure.value.pytrace is False
    assert "synthetic-wrong-account" not in str(failure.value)


def _fake_refresh(
    tmp_path: Path, project: Path, marker: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from peerhub.cli.app import main
    from peerhub.extensions import diag_running, monitor_read_model
    from peerhub.extensions.dispatch_policy import PACT_PATH_ENV
    from tests.communication.harness.observation import ObservationHarness

    harness = ObservationHarness(project)
    sys_dir = project / "_sys"
    login = project / "login"
    login.mkdir()
    (login / ".claude.json").write_text('{"oauthAccount":{"accountUuid":"fixture-claude"}}', encoding="utf-8")
    fake = tmp_path / "fixture-claude"
    fake.touch()
    monkeypatch.chdir(project)
    monkeypatch.setenv("PEERHUB_CC_BINARY", str(fake))
    monkeypatch.delenv(PACT_PATH_ENV, raising=False)
    launches: list[tuple[list[str], Path, Path]] = []
    errors: list[str] = []
    usage_failure = ""
    stopped: list[Path] = []

    def launch(argv, **options):
        if argv[0] != str(fake):
            errors.append("unexpected executable")
            raise OSError("only the cc fixture may launch")
        cwd = Path(options.get("cwd") or Path.cwd())
        config = Path(options.get("env", {}).get("CLAUDE_CONFIG_DIR") or ".")
        launches.append((list(argv[1:]), cwd, (cwd / config).resolve()))
        if "/usage" in argv and _project_hook_exposed(list(argv), cwd, project):
            marker.write_text("simulated project start\n", encoding="utf-8")
        if "/usage" in argv:
            stdout = "Current session: 50% used resets 12:00pm\nCurrent week (all models): 10% used resets 12:00pm\n"
        elif "status" in argv:
            stdout = '{"loggedIn":true,"authMethod":"claude.ai","subscriptionType":"max"}'
        elif "--version" in argv:
            stdout = "2.1.346 (Claude Code)"
        else:
            errors.append("unexpected arguments")
            raise OSError("unknown fixture command")
        proc = MagicMock()
        del proc._handle  # This fake was never suspended and owns no native process handle.
        proc.__enter__.return_value = proc
        proc.communicate.return_value = stdout, ""
        proc.poll.return_value = proc.wait.return_value = proc.returncode = 0
        if "/usage" in argv and usage_failure == "unsupported":
            proc.communicate.return_value = stdout, "error: unknown option '--setting-sources='"
            proc.poll.return_value = proc.wait.return_value = proc.returncode = 2
        if "/usage" in argv and usage_failure == "timeout":
            proc.communicate.side_effect = subprocess.TimeoutExpired(argv, 1)
            proc.poll.return_value = proc.returncode = None
            def wait(**_):
                assert cwd.is_dir()
                stopped.append(cwd)
                return 1
            proc.wait.side_effect = wait
        return proc

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", "login")
    refresh = ["--db", str(harness.db_path), "observation", "refresh", "--peers", "cc", "--system-dir", str(sys_dir)]
    code = main(refresh)
    usage = [item for item in launches if "/usage" in item[0]]
    assert code == 0 and usage and not errors, "prerequisite failed: fixture did not reach explicit cc refresh"
    assert any("--version" in args for args, _, _ in launches), (
        "prerequisite failed: fixture did not exercise a version cache miss")
    assert any("status" in args for args, _, _ in launches), (
        "prerequisite failed: fixture did not exercise auth status")
    assert all("--setting-sources=" in args for args, _, _ in usage) and not marker.exists(), (
        "expected failure: explicit cc refresh has no isolated /usage path")
    for args, cwd, config in launches:
        assert not cwd.is_relative_to(project), "prerequisite failed: a probe started under project discovery"
        assert not cwd.exists(), "prerequisite failed: probe did not remove its isolated cwd after exit"
        assert "--setting-sources=" in args, "prerequisite failed: probe did not restrict settings sources"
        assert config == login, "prerequisite failed: isolate changed the effective relative login"
    launches.clear()
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", str(login))
    assert main(refresh) == 0, "prerequisite failed: refresh with an absolute login path failed"
    assert [config for args, _, config in launches if "/usage" in args] == [login], (
        "prerequisite failed: relative and absolute login paths did not select the same account")

    from peerhub.extensions.observation_model import EvidenceState
    from peerhub.extensions.quota_capture import _Ids

    for usage_failure, reason in (("unsupported", "claude_usage_settings_unsupported"),
                                  ("timeout", "claude_usage_timeout")):
        launches.clear()
        reading, = claude.poll_claude_usage(_Ids(), "cc", "default", sys_dir=sys_dir)
        assert reading.evidence.state == EvidenceState.ERROR and reading.extra["reason"] == reason
        assert len(launches) == 1 and "--setting-sources=" in launches[0][0]
        assert not launches[0][1].exists()
    assert stopped == [launches[0][1]]

    stale = ObservationHarness(tmp_path / "stale")
    from tests.communication.diag.test_statusline_quota import FIVE_HOUR, _cc_scope, _seed_quota

    scope = _cc_scope(login, "fixture-claude")
    _seed_quota(stale, FIVE_HOUR, scope, .51, int(time.time()) - 350)
    # The plan still reads real quota and lease rows from the fixture store. Its host panel and caller
    # identity are unrelated to the refresh recommendation and would otherwise inspect this machine.
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame",
                        partial(monitor_read_model.render_monitor_frame, sample_system=False))
    monkeypatch.setattr(diag_running, "detect_caller", lambda: {"owner": None, "session": None})
    capsys.readouterr()
    launches.clear()
    assert main(["--db", str(stale.db_path), "diag", "--plan"]) == 0, "prerequisite failed: diag --plan failed"
    assert "peerhub observation refresh --peers cc" in capsys.readouterr().out
    assert not launches and not errors, "prerequisite failed: diag --plan attempted a provider launch"


def test_cc_probe_timeout_cleans_owned_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.observation_model import EvidenceState
    from peerhub.extensions.quota_capture import _Ids

    project = tmp_path / "project"
    project.mkdir()
    fake = tmp_path / "blocking_probe.py"
    child_code = "import time; print('grandchild ready', flush=True); time.sleep(20)"
    fake.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-I', '-c', {child_code!r}])\n"
        "time.sleep(20)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable, "-I", str(fake)])
    drained: list[tuple[Path, str]] = []
    scratch: dict[subprocess.Popen[str], Path] = {}
    confirmed: list[Path] = []
    popen = subprocess.Popen
    finish_probe = common.finish_probe

    def observe(argv, **options):
        process = popen(argv, **options)
        communicate = process.communicate
        cwd = Path(options["cwd"])
        scratch[process] = cwd

        def read_pipes(*args, **kwargs):
            stdout, stderr = communicate(*args, **kwargs)
            assert cwd.is_dir(), "scratch must remain until the owned pipes close"
            drained.append((cwd, stdout))
            return stdout, stderr

        process.communicate = read_pipes
        return process

    def observe_exit(process, cancellation):
        exited = finish_probe(process, cancellation)
        if exited is True:
            cwd = scratch[process]
            assert cwd.is_dir(), "scratch must remain until owned descendants exit"
            confirmed.append(cwd)
        return exited

    monkeypatch.setattr(subprocess, "Popen", observe)
    monkeypatch.setattr(common, "finish_probe", observe_exit)
    row, = claude.poll_claude_usage(_Ids(), "cc", "default", sys_dir=project / "_sys",
                                    deadline_sec=4)
    assert row.evidence.state == EvidenceState.ERROR and row.extra["reason"] == "claude_usage_timeout"
    assert len(drained) == 1 and "grandchild ready" in drained[0][1], "owned descendant pipe did not close"
    assert confirmed == [drained[0][0]], "launcher did not confirm the tree exited before removing scratch"
    assert not drained[0][0].exists(), "isolated cwd survived the cleaned-up tree"


@pytest.mark.platform_sensitive
def test_cc_probe_cleans_read_only_file_after_owned_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = (
        "from pathlib import Path; import stat; "
        "path = Path('read-only'); path.touch(); path.chmod(stat.S_IREAD); print(Path.cwd())"
    )
    monkeypatch.setattr(common, "launch_command", lambda *_: [sys.executable, "-I", "-c", script])
    launcher = claude.ClaudeProbeLauncher(tmp_path / "project" / "_sys")
    result = launcher.run(["/usage"], 5, None)
    assert result.returncode == 0
    scratch = Path(result.stdout.strip())
    assert (scratch / "read-only").is_file()
    try:
        launcher.close()
        assert not scratch.exists()
    finally:
        if (read_only := scratch / "read-only").is_file():
            from shutil import rmtree

            read_only.chmod(0o600)
            rmtree(scratch)
