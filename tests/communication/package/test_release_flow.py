"""Exercise the local release flow without GitHub or live providers."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from peerhub._version import __version__ as VERSION
from peerhub.extensions.diag import DiagnosticReport, Section
from tests.communication.harness.pkg_env import add_required_release_cases
from tools import live_gate, prerelease_check, release_evidence, release_flow
from tools.release_ci import REQUIRED_JOBS, candidate_runs_endpoint

# The package conftest stubs the gate for release-flow fakes; the checklist pins below use the real one.
REQUIRE_CHECKLIST = release_flow.require_checklist

pytestmark = [pytest.mark.package, pytest.mark.release]
TAG = f"v{VERSION}"
SHA = "a" * 40
OTHER_SHA = "b" * 40
REPO = "owner/peerhub"
RUN_ID = 42
RELEASE_ID = 217
NOTES = b"### Added\n\n- Candidate note.\n"
NAMES = (release_flow.release_receipt.RECEIPT_NAME,)


def _g3_key(directory: Path, name: str) -> Path:
    key = directory / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    return key


@pytest.mark.parametrize("command", ["run", "publish"])
@pytest.mark.parametrize("change", ["authentic", "failed-live", "forged-zero", "junit", "signer", "candidate",
                                    "run", "attempt", "repository", "stale", "future"])
def test_g3_capture_origin_at_release_entry_points(
    command: str, change: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    key = _g3_key(tmp_path, "capture-key")
    signers = tmp_path / "allowed-signers"
    signers.write_bytes(b"peerhub-g3 " + key.with_suffix(".pub").read_bytes())
    bundle = tmp_path / "capture"
    store = tmp_path / "quota.db"
    store.touch()
    now = datetime.now(UTC)
    row = {
        "kind": "quota", "subject_ref": "cx", "resource_pool_ref": "codex-primary",
        "state": "MEASURED", "source": "codex_app_server",
        "observed_at": now.isoformat(), "captured_at": now.isoformat(),
        "payload": {"account_scope": "test-account", "capture_complete": True, "remaining_fraction": 0.5,
                    "resets_at": (now + timedelta(hours=1)).timestamp()},
    }

    def read_quota(path: Path, *, read_at: float) -> DiagnosticReport:
        assert path == store
        return DiagnosticReport("OK", read_at, {}, {
            "observations": Section("observations", "OK", {"items": [row]}),
        })

    def run_live(args: list[str], **_kwargs: object) -> int:
        target = next(arg.removeprefix("--junitxml=") for arg in args if arg.startswith("--junitxml="))
        Path(target).write_bytes(b"<testsuites/>")
        return int(change == "failed-live")

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda _name: "installed")
    monkeypatch.setattr(live_gate.subprocess, "check_output",
                        lambda args, **_kw: SHA if args[1] == "rev-parse" else "")
    monkeypatch.setattr(live_gate.subprocess, "call", run_live)
    monkeypatch.setattr(live_gate.diag_quota, "read_quota_snapshot", read_quota)
    # The capture keeps only this process's accounts' rows (#823); the fixture row is this account's.
    monkeypatch.setattr(live_gate.diag_quota, "probe_quota_scope", lambda _peer: "test-account")
    signer = _g3_key(tmp_path, "substitute-key") if change == "signer" else key
    assert live_gate.main([
        "--yes", "--out", str(bundle), "--signing-key", str(signer), "--quota-store", str(store),
        "--repository", "other/repo" if change == "repository" else REPO,
        "--run-id", str(RUN_ID + int(change == "run")), "--attempt", "2" if change == "attempt" else "1",
    ]) == int(change == "failed-live")
    manifest = bundle / release_evidence.G3_MANIFEST
    if change == "forged-zero":
        quota = bundle / release_evidence.G3_QUOTA
        snapshot = json.loads(quota.read_bytes())
        assert snapshot["observations"][0]["resource_pool_ref"] == "codex-primary"
        assert snapshot["observations"][0]["remaining_fraction"] == 0.5
        snapshot["observations"][0]["remaining_fraction"] = 0
        quota.write_bytes(release_flow.release_receipt.canonical_json(snapshot))
        forged = json.loads(manifest.read_bytes())
        forged["sha256"] = release_evidence.g3_digests(bundle)
        manifest.write_bytes(release_flow.release_receipt.canonical_json(forged))
    elif change == "junit":
        (bundle / "g3.xml").write_bytes(b"<testsuites><testsuite/></testsuites>")
    elif change in ("stale", "future"):
        edited = json.loads(manifest.read_bytes())
        edited["captured_at"] = (now + timedelta(days=-8 if change == "stale" else 1)).isoformat()
        raw = release_flow.release_receipt.canonical_json(edited)
        manifest.write_bytes(raw)
        manifest.with_suffix(".json.sig").write_bytes(subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", release_evidence.G3_NAMESPACE],
            input=raw, capture_output=True, check=True,
        ).stdout)

    root = Path(__file__).resolve().parents[3]
    flow = release_flow.ReleaseFlow(VERSION, root, Fake(root), lambda _: None)
    flow.head, flow.repo = (OTHER_SHA if change == "candidate" else SHA), REPO
    state = release_flow.State(flow.head, RUN_ID)
    prepare_draft = Mock()
    publish = Mock()
    monkeypatch.setenv("PEERHUB_G3_ALLOWED_SIGNERS", str(signers))
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *_: flow)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", Mock())
    for name, replacement in {
        "lock": nullcontext, "checkout": Mock(), "release_state": Mock(return_value=(state, None)),
        "prepared": Mock(), "wait_for_ci": Mock(return_value=1), "prepare_draft": prepare_draft, "publish": publish,
    }.items():
        monkeypatch.setattr(flow, name, replacement)
    accepted = change in ("authentic", "failed-live")
    argv = [command, "--version", VERSION, "--g3-capture", str(bundle)]
    if command == "publish":
        argv.append("--publish")
    assert release_flow.main(argv) == int(not accepted)
    out, err = capsys.readouterr()
    if accepted:
        assert f"Authenticated G3 observation (live gate exit {int(change == 'failed-live')})." in out
        prepare_draft.assert_called_once()
        publish.assert_called_once_with(state, authorized=command == "publish")
    else:
        reason = {"forged-zero": "signature", "junit": "file digests", "signer": "signature",
                  "stale": "stale", "future": "future-dated"}.get(change, "scope")
        assert "G3 capture" in err and reason in err
        prepare_draft.assert_not_called()
        publish.assert_not_called()


class Fake:
    def __init__(self, root):
        self.root = root
        self.release = None
        self.extra_releases = []
        self.omit_release_list = False
        self.omit_release_graph = False
        self.hidden_id_reads = 0
        self.sleeps = []
        self.jobs = {1: [job(name) for name in sorted(REQUIRED_JOBS | release_flow.release_ci.ORACLE_JOBS)]}

    def __call__(self, cmd, **kwargs):
        pytest.fail(f"unexpected command {cmd}")

    def api(self, cmd, **kwargs):
        endpoint = cmd[-1].removeprefix(f"repos/{REPO}/")
        rows = ([self.release] if self.release else []) + self.extra_releases
        if endpoint == "graphql":
            result = [{"data": {"repository": {"releases": {"nodes": [
                {"databaseId": row["id"], "tagName": row["tag_name"]}
                for row in ([] if self.omit_release_graph else rows)
            ]}}}}]
        elif endpoint == "releases":
            result = [self.extra_releases, [] if self.omit_release_list else rows]
        elif endpoint == f"releases/tags/{TAG}":
            result = next((row for row in rows if row["draft"] is False), None)
        else:
            assert endpoint.startswith("releases/")
            result = next((row for row in rows if row["id"] == int(endpoint.split("/")[1])), None)
            if self.hidden_id_reads:
                self.hidden_id_reads -= 1
                result = None
        raw = json.dumps(result).encode()
        if "--include" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, raw)
        if result is None:
            return subprocess.CompletedProcess(cmd, 1, b"HTTP/2.0 404 Not Found\n\n{}")
        return subprocess.CompletedProcess(cmd, 0, b"HTTP/2.0 200 OK\n\n" + raw)


@pytest.mark.parametrize("failure", [None, "unavailable", "mismatch", "non-object", "blocking-process", "sharing-violation",
                                     "process-scan-failed"])
def test_host_upgrade_checks_leases_and_verifies_version(monkeypatch, capsys, failure):
    windows = sys.platform == "win32" or failure in (None, "blocking-process", "sharing-violation", "process-scan-failed")
    host = Path.cwd() / "host venv" / "Scripts"
    cli = host / ("peerhub.exe" if windows else "peerhub")
    python = host / ("python.exe" if windows else "python")
    old = b"peerhub 0.1.0\n"
    expected = f"peerhub {VERSION}\n".encode()
    version = [str(cli), "--version"]
    diag = [str(cli), "diag", "running", "--json"]
    pip = [str(python), "-m", "pip", "install", "-U", "--no-cache-dir", f"peerhub=={VERSION}"]
    report = {"status": "OK", "basis": "lease", "rows": [{"state": "active"}], "truncated": False}
    installed = old
    commands = []

    def run(cmd, *, cwd, timeout):
        nonlocal installed
        commands.append(cmd)
        assert cwd == (Path.cwd() if cmd == diag else host)
        assert timeout > 0
        if cmd == version:
            return subprocess.CompletedProcess(cmd, 0, installed)
        if cmd == diag:
            payload = [] if failure == "non-object" and not report["rows"] else report
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload).encode())
        assert cmd == pip
        if failure == "sharing-violation":
            return subprocess.CompletedProcess(cmd, 1, b"", b"ERROR: [WinError 32] The file is in use")
        installed = old if failure == "mismatch" else expected
        return subprocess.CompletedProcess(cmd, 0, b"")

    flow = release_flow.ReleaseFlow(VERSION, Path.cwd(), run, lambda _: None)
    monkeypatch.delenv("PEERHUB_HOST_UPGRADE_BLACKOUT", raising=False)
    flow.utc_now = lambda: datetime(2026, 1, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(release_flow, "os", SimpleNamespace(name="nt" if windows else "posix", environ=os.environ))
    def process(pid, image, *args):
        return SimpleNamespace(pid=pid, name=lambda: image.name, exe=lambda: str(image),
                               cmdline=lambda: [str(image), *args])

    foreign = host.parent.with_name("foreign venv") / host.name
    processes = [process(317, foreign / cli.name, "ask"), process(318, foreign / "codex.exe"),
                 process(319, foreign / "claude.exe")]
    if failure == "blocking-process":
        processes.append(process(321, cli, "monitor"))
    monkeypatch.setattr(release_flow.update.psutil, "process_iter", lambda: iter(processes))
    alias = Path.cwd() / "bin" / cli.name
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda path, **kw: cli if path == alias else resolve(path, **kw))
    monkeypatch.setattr(release_flow, "which", lambda name: str(alias) if name == "peerhub" else None)
    monkeypatch.setattr(Path, "is_file", lambda path: path in (cli, python, host.parent / "pyvenv.cfg"))
    with pytest.raises(release_flow.HostUpgradePending, match="host upgrade pending") as pending:
        flow.upgrade_host()
    retry = ("& " if windows else "") + release_flow.format_shell_command(pip)
    assert str(pending.value).splitlines()[-1] == retry
    assert commands == [version, diag]

    flow.host_python = python
    report["rows"] = []
    if failure == "non-object":
        with pytest.raises(release_flow.FlowError, match="peerhub diag running returned a non-object report"):
            flow.upgrade_host()
        assert commands == [version, diag] * 2
    elif failure == "unavailable":
        report["status"] = "UNAVAILABLE"
        with pytest.raises(release_flow.FlowError, match="could not verify lease-active asks"):
            flow.upgrade_host()
        assert commands == [version, diag] * 2
    elif failure == "mismatch":
        with pytest.raises(release_flow.FlowError, match="host peerhub --version returned"):
            flow.upgrade_host()
        assert commands == [version, diag, version, diag, pip, version]
    elif failure == "process-scan-failed":
        monkeypatch.setattr(release_flow.update, "blocking_processes", Mock(side_effect=PermissionError))
        with pytest.raises(release_flow.HostUpgradePending) as pending:
            flow.upgrade_host()
        message = str(pending.value)
        assert message.startswith("host upgrade pending (installation process scan failed (PermissionError)).")
        assert message.splitlines()[-1] == retry
        assert commands == [version, diag] * 2
    elif failure in ("blocking-process", "sharing-violation"):
        with pytest.raises(release_flow.HostUpgradePending, match="host upgrade pending") as pending:
            flow.upgrade_host()
        reason = "PID 321 peerhub monitor" if failure == "blocking-process" else "Windows reported a sharing violation (WinError 32)"
        assert reason in str(pending.value)
        assert "After closing blockers from this installation" in str(pending.value)
        assert str(pending.value).splitlines()[-1] == retry
        assert commands == [version, diag] * 2 + ([pip] if failure == "sharing-violation" else [])
    else:
        flow.upgrade_host()
        flow.upgrade_host()
        assert commands == [version, diag, version, diag, pip, version, version]
        assert "verified" in capsys.readouterr().out


@pytest.mark.parametrize(("clock", "override", "message"), [
    ("08:35", None, "UTC blackout window"), ("09:29", None, "UTC blackout window"),
    ("09:30", None, "lease-active asks"), ("09:33", None, "lease-active asks"),
    ("08:31", None, "UTC blackout window"), ("08:30", None, "UTC blackout window"), ("08:29:29", None, "lease-active asks"),
    ("12:00", "13:00-14:00", "lease-active asks"), ("12:00", "", "lease-active asks"),
    ("11:59:30", "12:00-12:02", "UTC blackout window"),
    ("12:00", "25:00-26:00", "invalid PEERHUB_HOST_UPGRADE_BLACKOUT"),
    ("12:00", "8:35-09:30", "invalid PEERHUB_HOST_UPGRADE_BLACKOUT"),
    ("12:00", "09:30-08:35", "invalid PEERHUB_HOST_UPGRADE_BLACKOUT"),
    ("12:00", "08:35-08:35", "invalid PEERHUB_HOST_UPGRADE_BLACKOUT"),
    ("12:00", " ", "invalid PEERHUB_HOST_UPGRADE_BLACKOUT"),
])
def test_host_upgrade_blackout_gate(monkeypatch, fake_host_upgrade, clock, override, message):
    host = fake_host_upgrade
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    now = datetime.strptime(clock, "%H:%M:%S" if clock.count(":") == 2 else "%H:%M").replace(
        year=2026, month=1, day=1, tzinfo=UTC)
    flow.utc_now = lambda: now
    if override is None:
        monkeypatch.delenv("PEERHUB_HOST_UPGRADE_BLACKOUT", raising=False)
    else:
        monkeypatch.setenv("PEERHUB_HOST_UPGRADE_BLACKOUT", override)
    monkeypatch.setattr(release_flow.update, "blocking_processes", lambda _: [])
    if "blackout" in message or "invalid" in message:
        with pytest.raises(release_flow.HostUpgradePending, match=re.escape(message)):
            flow.upgrade_host()
        assert host.trace == ["version"]
    else:
        host.lease.return_value = {**host.clear, "rows": [{"state": "active"}]}
        with pytest.raises(release_flow.HostUpgradePending, match="lease-active asks"):
            flow.upgrade_host()
        assert host.trace == ["version", "lease"]


PIN_MISSING = f"ERROR: No matching distribution found for peerhub=={VERSION}".encode()
PIN_SUMMARY = f"ERROR: Could not find a version that satisfies the requirement peerhub=={VERSION}".encode()


@pytest.fixture
def fake_host_upgrade(monkeypatch):
    monkeypatch.delenv("PEERHUB_HOST_UPGRADE_BLACKOUT", raising=False)
    monkeypatch.setattr(release_flow, "_utcnow", lambda: datetime(2026, 1, 1, 12, tzinfo=UTC))
    windows = sys.platform == "win32"
    scripts = Path.cwd() / "host venv" / ("Scripts" if windows else "bin")
    cli = scripts / ("peerhub.exe" if windows else "peerhub")
    python = scripts / ("python.exe" if windows else "python")
    expected = f"peerhub {VERSION}\n".encode()
    old = b"peerhub 0.1.0\n"
    clear = {"status": "OK", "basis": "lease", "rows": [], "truncated": False}
    trace = []
    sleeps = []
    pip_timeouts = []
    pip_envs = []
    version_timeouts = []
    elapsed = 0.0
    version = Mock(return_value=old)
    lease = Mock(return_value=clear)
    pip = Mock(return_value=(1, b"", PIN_MISSING))

    def runner(cmd, *, cwd, timeout, env=None):
        assert timeout > 0
        if cmd == [str(cli), "--version"]:
            assert cwd == scripts
            trace.append("version")
            version_timeouts.append(timeout)
            value = version()
            if isinstance(value, tuple):
                return subprocess.CompletedProcess(cmd, *value)
            return subprocess.CompletedProcess(cmd, 0, value)
        if cmd == [str(cli), "diag", "running", "--json"]:
            assert cwd == Path(".")
            trace.append("lease")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(lease()).encode())
        assert cmd == [str(python), "-m", "pip", "install", "-U", "--no-cache-dir", f"peerhub=={VERSION}"]
        assert cwd == scripts
        trace.append("pip")
        pip_timeouts.append(timeout)
        pip_envs.append(env)
        return subprocess.CompletedProcess(cmd, *pip())

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    def sleep(seconds):
        sleeps.append(seconds)
        advance(seconds)

    is_file = Path.is_file
    host_files = {python, cli, scripts.parent / "pyvenv.cfg"}
    monkeypatch.setattr(Path, "is_file", lambda path: path in host_files or is_file(path))
    monkeypatch.setattr(release_flow.update, "blocking_processes", lambda _: [])
    return SimpleNamespace(python=python, expected=expected, old=old, clear=clear, trace=trace, sleeps=sleeps,
                           pip_timeouts=pip_timeouts, pip_envs=pip_envs, version_timeouts=version_timeouts,
                           version=version, lease=lease, pip=pip, runner=runner, advance=advance, sleep=sleep,
                           clock=lambda: elapsed)


@pytest.mark.parametrize(("case", "reason"), [
    pytest.param("foreign", None, id="foreign"),
    pytest.param("host-image", "PID 317 uses the host installation", id="host-image"),
    pytest.param("host-command", "PID 317 uses the host installation", id="host-command"),
    pytest.param("host-script", "PID 317 uses the host installation", id="host-script"),
    pytest.param("host-script-hash-option", "PID 317 uses the host installation", id="host-script-hash-option"),
    pytest.param("blocking-process", "PID 317 uses the host installation", id="blocking-process"),
    pytest.param("missing-pid", "caller.ask_pid is missing or invalid", id="missing-pid"),
    pytest.param("invalid-pid", "caller.ask_pid is missing or invalid", id="invalid-pid"),
    pytest.param("dead", "PID 317 no longer exists", id="dead"),
    pytest.param("unreadable", "PID 317 process paths are unreadable", id="unreadable"),
    pytest.param("cmdline-denied", "PID 317 process paths are unreadable", id="cmdline-denied"),
    pytest.param("cmdline-empty", "PID 317 process paths are unreadable", id="cmdline-empty"),
    pytest.param("exe-denied", "PID 317 process paths are unreadable", id="exe-denied"),
    pytest.param("ambiguous", "PID 317 installation could not be determined", id="ambiguous"),
    pytest.param("other-namespace", "PID 317 belongs to another host or PID namespace", id="other-namespace"),
    pytest.param("orphan", "PID 317 exited while the lease is active", id="orphan"),
    pytest.param("truncated", "lease report is truncated", id="truncated"),
])
def test_host_upgrade_lease_ownership(monkeypatch, capsys, fake_host_upgrade, case, reason):
    host = fake_host_upgrade
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    scripts = host.python.parent
    other = scripts.parent.with_name("host venv other")
    other_python = other / scripts.name / host.python.name
    launcher = other_python.with_name("peerhub.exe" if sys.platform == "win32" else "peerhub")
    base_python = scripts.parent.with_name("base Python") / host.python.name
    is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: path == other / "pyvenv.cfg" or is_file(path))

    def denied():
        raise release_flow.psutil.AccessDenied(317)

    foreign = SimpleNamespace(exe=lambda: str(base_python), cmdline=lambda: [str(other_python), "-m", "peerhub", "ask"])
    process = foreign
    row = {"caller": {"ask_pid": 317}}
    if case == "host-image":
        process = SimpleNamespace(exe=lambda: str(scripts.parent / "lib" / "peerhub"), cmdline=denied)
    elif case == "host-command":
        process = SimpleNamespace(exe=lambda: str(base_python), cmdline=lambda: [str(host.python), "-m", "peerhub"])
    elif case in ("host-script", "host-script-hash-option"):
        option = ("-X", "dev") if case == "host-script" else ("--check-hash-based-pycs", "always")
        process = SimpleNamespace(exe=lambda: str(other_python), cmdline=lambda: [
            str(other_python), *option, str(scripts / launcher.name), "ask",
        ])
    elif case == "blocking-process":
        monkeypatch.setattr(release_flow.update, "blocking_processes", lambda _: [{"pid": 317, "command": "peerhub ask"}])
    elif case == "missing-pid":
        row["caller"] = {}
    elif case == "invalid-pid":
        row["caller"]["ask_pid"] = True
    elif case == "unreadable":
        process = SimpleNamespace(exe=denied, cmdline=denied)
    elif case in ("cmdline-denied", "cmdline-empty"):
        process = SimpleNamespace(exe=lambda: str(other_python), cmdline=denied if case == "cmdline-denied" else list)
    elif case == "exe-denied":
        process = SimpleNamespace(exe=denied, cmdline=foreign.cmdline)
    elif case == "ambiguous":
        process = SimpleNamespace(exe=lambda: str(base_python), cmdline=lambda: [
            str(base_python), "-m", "peerhub", "ask", "--query-file", str(launcher),
        ])
    elif case == "other-namespace":
        row.update(relation="other", relation_basis="ns")
    elif case == "orphan":
        row["state"] = "orphan running"

    processes = {317: process, 318: SimpleNamespace(exe=lambda: str(launcher), cmdline=lambda: [str(launcher), "ask"])}
    if case == "dead":
        del processes[317]

    def lookup(pid):
        if pid not in processes:
            raise release_flow.psutil.NoSuchProcess(pid)
        return processes[pid]

    monkeypatch.setattr(release_flow.psutil, "Process", lookup)
    host.lease.return_value = {**host.clear, "rows": [row, {"caller": {"ask_pid": 318}}], "truncated": case == "truncated"}
    host.pip.return_value = (0, b"", b"")
    host.version.side_effect = [host.old, host.expected]

    if reason is None:
        flow.upgrade_host()
        assert host.trace == ["version", "lease", "pip", "version"]
    else:
        with pytest.raises(release_flow.HostUpgradePending, match=re.escape(reason)) as pending:
            flow.upgrade_host()
        resume = release_flow.format_shell_command(["python", "-m", "tools.release_flow", "run", "--version", VERSION,
                                                   "--publish", "--host-python", str(host.python)])
        pip = release_flow.format_shell_command([str(host.python), "-m", "pip", "install", "-U", "--no-cache-dir",
                                                f"peerhub=={VERSION}"])
        if sys.platform == "win32":
            pip = "& " + pip
        assert str(pending.value).splitlines()[-3:] == [resume, "Exact pip command:", pip]
        assert host.trace == ["version", "lease"]
    ignored = 2 if case in ("foreign", "truncated") else 1
    assert [line for line in capsys.readouterr().out.splitlines() if "lease-active asks" in line] == [
        f"{ignored} lease-active asks from other installations ignored",
    ]


@pytest.mark.parametrize("start_minute,pips,message", [
    (54, 1, "UTC blackout window"),  # retry budget from 11:58:10 reaches 12:00
    (50, 2, "retry budget exhausted"),  # budget from 11:54:10 ends before 12:00, so pip retries
])
def test_host_upgrade_rechecks_blackout_after_first_pin_lag(monkeypatch, fake_host_upgrade, start_minute, pips, message):
    host = fake_host_upgrade
    monkeypatch.setenv("PEERHUB_HOST_UPGRADE_BLACKOUT", "12:00-12:02")
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    now = [datetime(2026, 1, 1, 11, start_minute, tzinfo=UTC)]
    flow.utc_now = lambda: now[0]

    def pin_lags():
        now[0] += timedelta(seconds=250)
        host.advance(250)
        return 1, b"", PIN_MISSING

    host.pip.side_effect = pin_lags
    with pytest.raises(release_flow.HostUpgradePending, match=message):
        flow.upgrade_host()
    assert host.trace.count("pip") == pips and host.trace[:4] == ["version", "lease", "pip", "version"]


def test_host_upgrade_already_current_ignores_invalid_blackout(monkeypatch, fake_host_upgrade, capsys):
    host = fake_host_upgrade
    host.version.return_value = host.expected
    monkeypatch.setenv("PEERHUB_HOST_UPGRADE_BLACKOUT", "invalid")
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    flow.upgrade_host()
    assert host.trace == ["version"]
    assert "verified" in capsys.readouterr().out


@pytest.mark.parametrize("outcome", ["lease", "already-installed", "exhausted", "elapsed-budget", "slow-install",
                                     "timeout", "retry-timeout", "slow-lease-check"])
def test_host_upgrade_bounds_retries_and_rechecks_host(monkeypatch, capsys, fake_host_upgrade, outcome):
    host = fake_host_upgrade
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args: flow)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "release_run", lambda **kw: flow.upgrade_host())

    def late_lease_check():
        if host.lease.call_count == 2:
            host.advance(175)
        return host.clear

    def slow_install():
        host.advance(240)
        return 0, b"", b""

    def elapsed_failure():
        host.advance(80)
        return host.pip.return_value

    delays = [5]
    timeouts = [300]
    trace = ["version", "lease", "pip"]
    code = release_flow.HOST_UPGRADE_PENDING_EXIT
    reason = "retry budget exhausted"
    if outcome == "lease":
        host.lease.side_effect = [host.clear, {**host.clear, "rows": [{"state": "active"}]}]
        trace += ["version", "lease"]
        reason = "lease-active asks"
    elif outcome == "already-installed":
        host.version.side_effect = [host.old, host.expected]
        trace += ["version"]
        code, reason = 0, "verified"
    elif outcome == "exhausted":
        delays = [5, 10, 20, 30, 30, 30, 30]
        timeouts = [300, 175, 165, 145, 115, 85, 55, 25]
        trace = trace * 8
    elif outcome == "elapsed-budget":
        host.pip.side_effect = elapsed_failure
        delays = [5, 10]
        timeouts = [300, 175, 85]
        trace = trace * 3
        reason = "retry budget exhausted after 3 pip attempts"
    elif outcome == "slow-install":
        host.pip.side_effect = slow_install
        host.version.side_effect = [host.old, host.expected]
        delays = []
        trace += ["version"]
        code, reason = 0, "verified"
    elif outcome == "timeout":
        host.pip.side_effect = subprocess.TimeoutExpired("pip", 300)
        delays = []
        code, reason = 1, "pip attempt 1 timed out"
    elif outcome == "retry-timeout":
        host.pip.side_effect = [host.pip.return_value, subprocess.TimeoutExpired("pip", 175)]
        timeouts = [300, 175]
        trace = trace * 2
        code, reason = 1, "pip attempt 2 timed out"
    else:
        host.lease.side_effect = late_lease_check
        trace += ["version", "lease"]

    args = ["run", "--version", VERSION, "--publish", "--host-python", str(host.python)]
    assert release_flow.main(args) == code
    output = capsys.readouterr()
    assert reason in (output.err if code else output.out)
    if code:
        assert f"--version {VERSION} --publish --host-python" in output.err
    if code == release_flow.HOST_UPGRADE_PENDING_EXIT:
        assert output.err.startswith("host upgrade pending (")
    if outcome in {"timeout", "retry-timeout"}:
        assert "The host install may be partial" in output.err
        assert "restore it in the selected venv" in output.err
        assert "checks version and leases before safely rerunning pip if an upgrade is still needed" in output.err
    assert host.trace == trace
    assert host.sleeps == delays
    assert host.pip_timeouts == timeouts


@pytest.mark.parametrize(("stderr", "stdout"), [
    (b"ERROR: [Errno 13] Permission denied", b""),
    (b"ERROR: THESE PACKAGES DO NOT MATCH THE HASHES", b""),
    (b"WARNING: Retrying after SSLCertVerificationError\nERROR: certificate verify failed", b""),
    (b"ERROR: Keine passende Distribution fuer peerhub gefunden", b""),
    (b"ERROR: Ignored the following versions that require a different python version", b""),
    (b"ERROR: Cannot install peerhub because its dependencies conflict", b""),
    (b"", b""),
    (PIN_MISSING, b"Installing collected packages: peerhub\n"),
], ids=["permission", "hash", "certificate", "locale", "incompatible-python",
        "dependency-conflict", "empty-output", "mutation-overrides-allowlist"])
def test_host_upgrade_rejects_other_install_failures(fake_host_upgrade, capsys, stderr, stdout):
    host = fake_host_upgrade
    host.pip.return_value = (1, stdout, stderr)
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    with pytest.raises(release_flow.FlowError) as exc:
        flow.upgrade_host()
    assert not isinstance(exc.value, release_flow.HostUpgradePending)
    message = str(exc.value)
    assert "host pip attempt 1 exited 1" in message
    assert f"--version {VERSION} --publish --host-python" in message
    assert capsys.readouterr().out == ""
    expected_lines = [line.rstrip() for line in b"\n".join(p for p in (stdout, stderr) if p).decode("utf-8", errors="replace").splitlines() if line.strip()]
    for line in expected_lines[-release_flow.HOST_INSTALL_OUTPUT_TAIL_LINES:]:
        assert line in message
    assert host.trace == ["version", "lease", "pip"]
    assert host.sleeps == []


@pytest.mark.parametrize("case", [
    "recover-missing-dist", "recover-unsatisfied", "recover-network", "exhaust-bounded-tail",
    "mutated-old-version", "mutated-target-version", "scrub-pip-quiet", "winerror-32", "wrong-version",
])
def test_host_upgrade_retries_nonzero_pip_and_reports_output_tail(monkeypatch, capsys, fake_host_upgrade, case):
    host = fake_host_upgrade
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args: flow)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "release_run", lambda **kw: flow.upgrade_host())
    args = ["run", "--version", VERSION, "--publish", "--host-python", str(host.python)]

    stdout = "\n".join(f"stdout line {index}" for index in range(1, 16)).encode()
    stderr = b"\n".join(
        [f"stderr line {index}".encode() for index in range(16, 29)]
        + [b"ERROR: HTTP error 503 while getting wheel \xff\xfe", b"ERROR: Read timed out (line 30)"]
    )
    if case in {"recover-missing-dist", "recover-unsatisfied", "recover-network"}:
        first_err = {
            "recover-missing-dist": PIN_MISSING + b"\nWARNING: index cache stale",
            "recover-unsatisfied": PIN_SUMMARY + f" (from versions: {VERSION}.0)".encode(),
            "recover-network": stderr,
        }[case]
        first_out = stdout if case == "recover-network" else b""

        def install_after_retry():
            if host.pip.call_count == 1:
                return 1, first_out, first_err
            host.version.return_value = host.expected
            return 0, b"", b""

        host.pip.side_effect = install_after_retry
        assert release_flow.main(args) == 0
        output = capsys.readouterr()
        assert "Host pip attempt 1 exited 1. Retrying in 5 s." in output.out
        if case == "recover-network":
            assert "stdout line 10" not in output.out
            assert "stdout line 11" in output.out
            assert "ERROR: HTTP error 503 while getting wheel \ufffd\ufffd" in output.out
            assert "ERROR: Read timed out (line 30)" in output.out
        assert "verified" in output.out
        assert host.sleeps == [5]
        assert host.trace == ["version", "lease", "pip", "version", "lease", "pip", "version"]
    elif case == "exhaust-bounded-tail":
        host.pip.return_value = (2, stdout, stderr)
        assert release_flow.main(args) == 1
        output = capsys.readouterr()
        assert "Host pip attempt 1 exited 2. Retrying in 5 s." in output.out
        assert "stdout line 10" not in output.out
        assert "stdout line 11" in output.out
        assert f"host pip attempt 8 exited 2 ({release_flow.HOST_INSTALL_RETRY_BUDGET_SECONDS} s retry budget exhausted)." in output.err
        assert "stdout line 10" not in output.err
        assert "stdout line 11" in output.err
        assert "ERROR: HTTP error 503 while getting wheel \ufffd\ufffd" in output.err
        assert "ERROR: Read timed out (line 30)" in output.err
        assert f"--version {VERSION} --publish --host-python" in output.err
        assert host.sleeps == [5, 10, 20, 30, 30, 30, 30]
    elif case in {"mutated-old-version", "mutated-target-version"}:
        def mutated_install():
            if case == "mutated-target-version":
                host.version.return_value = host.expected
            return (1, b"Collecting peerhub\nInstalling collected packages: peerhub, broken-dep\n",
                    b"ERROR: Read timed out after starting install")

        host.pip.side_effect = mutated_install
        assert release_flow.main(args) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert "host pip attempt 1 exited 1 after mutating the host venv." in output.err
        assert "Installing collected packages: peerhub, broken-dep" in output.err
        assert "ERROR: Read timed out after starting install" in output.err
        assert f"--version {VERSION} --publish --host-python" in output.err
        assert host.sleeps == []
        assert host.trace == ["version", "lease", "pip"]
    elif case == "scrub-pip-quiet":
        monkeypatch.setenv("PIP_QUIET", "1")
        monkeypatch.setenv("PIP_VERBOSE", "2")
        monkeypatch.setenv("PEERHUB_PARENT_MARKER", "present")
        captured_envs = []

        def fake_subprocess_run(cmd, *, cwd, env=None, **kwargs):
            if "-m" in cmd and "pip" in cmd:
                captured_envs.append(env)
                host.version.return_value = host.expected
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            return host.runner(cmd, cwd=cwd, timeout=kwargs["timeout"])

        monkeypatch.setattr(release_flow.subprocess, "run", fake_subprocess_run)
        flow.run = release_flow.run
        assert release_flow.main(args) == 0
        assert len(captured_envs) == 1 and captured_envs[0] is not None
        assert "PIP_QUIET" not in {key.upper() for key in captured_envs[0]}
        assert "PIP_VERBOSE" not in {key.upper() for key in captured_envs[0]}
        assert captured_envs[0]["PEERHUB_PARENT_MARKER"] == "present"
    elif case == "winerror-32":
        monkeypatch.setattr(release_flow, "os", SimpleNamespace(name="nt", environ=os.environ))
        host.pip.return_value = (1, b"", b"ERROR: Could not install packages due to an OSError: [WinError 32] in use")
        assert release_flow.main(args) == release_flow.HOST_UPGRADE_PENDING_EXIT
        output = capsys.readouterr()
        assert "WinError 32" in output.err
        assert host.sleeps == []
        assert host.trace == ["version", "lease", "pip"]
    else:
        host.pip.return_value = (1, b"", b"ERROR: Read timed out\xff")
        host.version.side_effect = [host.old, b"peerhub 0.2.0\n"]
        assert release_flow.main(args) == 1
        output = capsys.readouterr()
        assert "host peerhub --version returned b'peerhub 0.2.0'" in output.err
        assert "ERROR: Read timed out\ufffd" in output.err
        assert f"--version {VERSION} --publish --host-python" in output.err
        assert host.sleeps == [5]
        assert host.trace == ["version", "lease", "pip", "version"]


@pytest.mark.parametrize("case", [
    "rc0-probe-nonzero", "rc0-probe-timeout", "rc0-retry-budget-cap", "rc0-retry-budget-exhausted",
    "retry-probe-nonzero", "retry-probe-timeout",
])
def test_host_upgrade_post_pip_version_probe_bounds_and_resume(fake_host_upgrade, case):
    host = fake_host_upgrade
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python

    if case == "rc0-probe-nonzero":
        host.pip.return_value = (0, b"", b"")
        host.version.side_effect = [host.old, (2, b"", b"ImportError: broken entrypoint")]
        with pytest.raises(release_flow.FlowError) as exc:
            flow.upgrade_host()
        assert "host peerhub --version exited 2 after pip attempt 1." in str(exc.value)
        assert "ImportError: broken entrypoint" in str(exc.value)
        assert f"--version {VERSION} --publish --host-python" in str(exc.value)
        assert host.version_timeouts == [30, 30]
    elif case == "rc0-probe-timeout":
        host.pip.return_value = (0, b"", b"")
        host.version.side_effect = [host.old, subprocess.TimeoutExpired("peerhub", 30)]
        with pytest.raises(release_flow.FlowError) as exc:
            flow.upgrade_host()
        assert "host pip attempt 1 succeeded, but host peerhub --version verification timed out." in str(exc.value)
        assert f"--version {VERSION} --publish --host-python" in str(exc.value)
    elif case == "rc0-retry-budget-cap":
        def second_attempt_near_budget():
            if host.pip.call_count == 1:
                return 1, b"", PIN_MISSING
            host.advance(163)  # 180 - 5 (sleep) - 163 = 12 s left in retry budget
            return 0, b"", b""

        host.pip.side_effect = second_attempt_near_budget
        host.version.side_effect = [host.old, host.old, host.expected]
        flow.upgrade_host()
        assert host.version_timeouts == [30, 30, 12]
    elif case == "rc0-retry-budget-exhausted":
        def second_attempt_uses_remaining_budget():
            if host.pip.call_count == 1:
                return 1, b"", b"ERROR: HTTP error 503 while getting wheel"
            host.advance(175)  # 180 - 5 (sleep) - 175 = 0 s left after pip succeeds
            return 0, b"", b""

        host.pip.side_effect = second_attempt_uses_remaining_budget
        host.version.side_effect = [host.old, host.old]
        with pytest.raises(release_flow.FlowError) as exc:
            flow.upgrade_host()
        assert not isinstance(exc.value, release_flow.HostUpgradePending)
        message = str(exc.value)
        assert "host pip attempt 2 succeeded, but host peerhub --version verification timed out" in message
        assert "503" not in message and "exited 1" not in message
        assert f"--version {VERSION} --publish --host-python" in message
        assert host.version_timeouts == [30, 30]
    elif case == "retry-probe-nonzero":
        def lag_near_budget():
            if host.pip.call_count == 2:
                host.advance(158)  # 180 - 5 - 158 - 10 (sleep) = 7 s left for version probe
            return 1, b"", PIN_MISSING

        host.pip.side_effect = lag_near_budget
        host.version.side_effect = [host.old, host.old, (1, b"", b"launcher broken")]
        with pytest.raises(release_flow.FlowError) as exc:
            flow.upgrade_host()
        assert "host peerhub --version exited 1 after pip attempt 2." in str(exc.value)
        assert "launcher broken" in str(exc.value)
        assert f"--version {VERSION} --publish --host-python" in str(exc.value)
        assert host.version_timeouts == [30, 30, 7]
    else:
        host.version.side_effect = [host.old, subprocess.TimeoutExpired("peerhub", 30)]
        with pytest.raises(release_flow.FlowError) as exc:
            flow.upgrade_host()
        assert "host peerhub --version timed out after pip attempt 1." in str(exc.value)
        assert f"--version {VERSION} --publish --host-python" in str(exc.value)


def test_host_upgrade_caps_tail_bytes_and_escapes_for_cp1252(monkeypatch, fake_host_upgrade):
    host = fake_host_upgrade
    flow = release_flow.ReleaseFlow(VERSION, Path("."), host.runner, host.sleep, host.clock)
    flow.host_python = host.python
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args: flow)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "release_run", lambda **kw: flow.upgrade_host())

    # 1,000 malformed bytes are < 4 KiB in raw/UTF-8 but expand 6x to > 6 KiB in CP1252 backslashreplace.
    long_malformed = b"HTTP error 503: HEAD_OMITTED_" + (b"\xff" * 1000) + b"_BAD_\xff\xfe_TAIL_KEPT"
    sample = subprocess.CompletedProcess(["pip"], 1, b"", long_malformed)
    tail = release_flow._pip_output_tail(sample, encoding="cp1252")
    assert len(tail.encode("cp1252", errors="backslashreplace")) <= release_flow.HOST_INSTALL_OUTPUT_TAIL_BYTES
    assert "HEAD_OMITTED_" not in tail
    assert tail.endswith("_BAD_\ufffd\ufffd_TAIL_KEPT")

    host.pip.return_value = (1, b"", long_malformed)
    raw_out, raw_err = io.BytesIO(), io.BytesIO()
    strict_out = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
    strict_err = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", strict_out)
    monkeypatch.setattr(sys, "stderr", strict_err)

    args = ["run", "--version", VERSION, "--publish", "--host-python", str(host.python)]
    assert release_flow.main(args) == 1
    strict_out.flush()
    strict_err.flush()
    out_lines = raw_out.getvalue().splitlines()
    err_lines = raw_err.getvalue().splitlines()
    assert all(len(line) <= release_flow.HOST_INSTALL_OUTPUT_TAIL_BYTES for line in out_lines)
    assert all(len(line) <= release_flow.HOST_INSTALL_OUTPUT_TAIL_BYTES for line in err_lines)
    out_text = raw_out.getvalue().decode("cp1252")
    err_text = raw_err.getvalue().decode("cp1252")
    assert "HEAD_OMITTED_" not in out_text and "HEAD_OMITTED_" not in err_text
    assert r"_BAD_\ufffd\ufffd_TAIL_KEPT" in out_text
    assert r"_BAD_\ufffd\ufffd_TAIL_KEPT" in err_text
    assert f"--version {VERSION} --publish --host-python" in err_text


def job(name, conclusion="success"):
    return {"name": name, "run_id": RUN_ID, "head_sha": SHA, "status": "completed",
            "conclusion": conclusion}


def draft(target=SHA, *, is_draft=True, names=NAMES, tag=TAG, release_id=RELEASE_ID):
    return {"id": release_id, "tag_name": tag, "draft": is_draft, "target_commitish": target,
            "published_at": None if is_draft else "2026-12-05T00:00:00Z",
            "assets": [{"name": name} for name in names]}


@pytest.mark.parametrize("source", ["id", "list", "graphql", "tag"])
def test_release_discovery_checks_each_source(source):
    fake = Fake(Path("."))
    fake.release = draft(is_draft=source != "tag")
    fake.omit_release_list = source != "list"
    fake.omit_release_graph = source != "graphql"
    fake.hidden_id_reads = 2 if source == "id" else 0
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake.api, fake.sleeps.append)
    flow.repo, flow.head = REPO, SHA

    assert flow.release(RELEASE_ID if source == "id" else None) == fake.release
    assert fake.sleeps == ([release_flow.DRAFT_READ_SECONDS] * 2 if source == "id" else [])


def test_recorded_id_and_list_match_with_different_ids_are_ambiguous(monkeypatch):
    fake = Fake(Path("."))
    fake.release = draft()
    fake.omit_release_graph = True
    second_id = RELEASE_ID + 1
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake.api, fake.sleeps.append)
    flow.repo, flow.head = REPO, SHA
    read_release = flow.read_release

    def read_hidden_draft(endpoint):
        if endpoint == f"releases/{second_id}":
            return draft(release_id=second_id)
        return read_release(endpoint)

    monkeypatch.setattr(flow, "read_release", read_hidden_draft)
    with pytest.raises(release_flow.FlowError, match=fr"multiple GitHub releases match {TAG}: {RELEASE_ID}, {second_id}"):
        flow.release(second_id)


def test_duplicate_release_error_includes_recorded_id_when_discovery_finds_two():
    fake = Fake(Path("."))
    second_id = RELEASE_ID + 1
    recorded_id = second_id + 1
    fake.release = draft()
    fake.extra_releases = [draft(release_id=second_id)]
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake.api, fake.sleeps.append)
    flow.repo, flow.head = REPO, SHA
    with pytest.raises(release_flow.FlowError, match=fr"multiple GitHub releases match {TAG}: "
                      fr"{RELEASE_ID}, {second_id}, {recorded_id}$"):
        flow.release(recorded_id)
    assert not fake.sleeps


def test_only_http_404_is_treated_as_release_absence():
    def forbidden(cmd, *, cwd, log=None, timeout=None):
        return subprocess.CompletedProcess(cmd, 1, b"HTTP/2.0 403 Forbidden\n\r\n{}", b"gh: Forbidden (HTTP 403)")

    sleeps = []
    flow = release_flow.ReleaseFlow(VERSION, Path("."), forbidden, sleeps.append)
    flow.repo = REPO
    with pytest.raises(release_flow.FlowError, match="Forbidden"):
        flow.release_by_id(RELEASE_ID)
    assert not sleeps


@pytest.mark.parametrize("outcome", ["recovers", "exhausts", "client-error", "write", "mutation"])
def test_gh_reads_retry_transient_5xx_with_bounded_backoff(outcome):
    jobs = f"repos/{REPO}/actions/runs/{RUN_ID}/attempts/1/jobs"
    status = 404 if outcome == "client-error" else 502
    calls = []

    def run(cmd, *, cwd, timeout=None):
        calls.append(cmd)
        if outcome == "recovers" and len(calls) == 3:
            return subprocess.CompletedProcess(cmd, 0, b"[]")
        return subprocess.CompletedProcess(cmd, 1, b"", f"gh: Bad Gateway (HTTP {status})".encode())

    sleeps = []
    flow = release_flow.ReleaseFlow(VERSION, Path("."), run, sleeps.append)
    flow.repo = REPO
    if outcome == "recovers":
        assert flow.api(jobs.removeprefix(f"repos/{REPO}/"), "--paginate", "--slurp") == []
        assert sleeps == list(release_flow.release_ci.GH_RETRY_DELAYS[:2])
        return
    with pytest.raises(release_flow.FlowError, match=f"HTTP {status}"):
        if outcome == "write":
            flow.api("releases", "--method", "POST", "--input", "body.json")
        elif outcome == "mutation":
            flow.checked(flow.api_request("graphql", "-f", "query= mutation { addStar }"))
        else:
            flow.api(jobs.removeprefix(f"repos/{REPO}/"), "--paginate", "--slurp")
    expected = len(release_flow.release_ci.GH_RETRY_DELAYS) + 1 if outcome == "exhausts" else 1
    assert len(calls) == expected and len(sleeps) == expected - 1


def prepared_proof(head=SHA):
    return {
        "head": head,
        "checks": {name: {"head": head, "sha256": "c" * 64, "outcome": "passed"}
                   for name in ("cli-snapshot",)},
    }


def test_cli_capture_rejects_invalid_output():
    from tools import release_cli_capture

    capture = {name: "public help\n" for name in (*release_cli_capture.VARIANTS, "help")}
    assert release_cli_capture.capture_digest(capture)
    for output in ("", "Traceback (most recent call last):", "token=private-value"):
        with pytest.raises(ValueError):
            release_cli_capture.capture_digest(dict(capture, guide=output))
    capture.pop("guide")
    with pytest.raises(ValueError, match="variant"):
        release_cli_capture.capture_digest(capture)


def test_prepare_binds_cli_and_checks():
    proof = prepared_proof()
    release_flow.verify_preparation(proof, SHA)
    snapshot = proof["checks"]["cli-snapshot"]
    for change in ({"head": OTHER_SHA}, {"outcome": "failed"}, {"sha256": ""}):
        checks = {**proof["checks"], "cli-snapshot": dict(snapshot, **change)}
        with pytest.raises(release_flow.FlowError, match="cli-snapshot"):
            release_flow.verify_preparation(dict(proof, checks=checks), SHA)
    for name in proof["checks"]:
        checks = {key: value for key, value in proof["checks"].items() if key != name}
        with pytest.raises(release_flow.FlowError, match=name):
            release_flow.verify_preparation(dict(proof, checks=checks), SHA)


@pytest.mark.parametrize("matches", [0, 2])
def test_merged_pr_requires_one_match(monkeypatch, matches):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda root, head: None)
    rows = [{"number": n, "merge_commit_sha": SHA, "base": {"ref": "main"}} for n in range(1, matches + 1)]
    monkeypatch.setattr(flow, "api", lambda *args: [rows[:1], rows[1:]])
    with pytest.raises(release_flow.FlowError, match="expected one PR merged"):
        flow.merged_pr()


@pytest.mark.parametrize("failure, expected_sleeps", [
    ("Not Found (HTTP 404)", 2), ("Not Found again (HTTP 404)", release_flow.DISPATCH_READ_POLLS - 1),
    ("Forbidden (HTTP 403)", 0),
])
def test_dispatch_retries_only_http_404(monkeypatch, failure, expected_sleeps):
    reads = []
    sleeps = []
    repository = {"full_name": REPO}
    run = {"id": RUN_ID, "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
           "path": ".github/workflows/ci.yml", "repository": repository, "head_repository": repository}

    def runner(cmd, **kwargs):
        assert cmd[-1] == f"repos/{REPO}/actions/runs/{RUN_ID}"
        reads.append(cmd)
        if len(reads) <= 2 or failure != "Not Found (HTTP 404)":
            return subprocess.CompletedProcess(cmd, 1, b"", f"gh: {failure}\n".encode())
        return subprocess.CompletedProcess(cmd, 0, json.dumps(run).encode(), b"")

    flow = release_flow.ReleaseFlow(VERSION, Path("."), runner, sleeps.append)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "fetch_main", lambda: None)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *_: None)
    monkeypatch.setattr(flow, "post_json", Mock())
    dispatches = []
    monkeypatch.setattr(flow, "dispatch_workflow", lambda *args: dispatches.append(args) or RUN_ID)
    if failure == "Not Found (HTTP 404)":
        assert flow.ci_run(flow.dispatch(), event="workflow_dispatch") == run
    else:
        with pytest.raises(release_flow.FlowError, match=re.escape(failure)):
            flow.ci_run(flow.dispatch(), event="workflow_dispatch")
    assert len(dispatches) == 1 and len(reads) == expected_sleeps + 1
    assert sleeps == [release_flow.POLL_SECONDS] * expected_sleeps


@pytest.mark.parametrize("on_main", [True, False])
def test_dispatch_pins_candidate_after_main_advances(monkeypatch, on_main):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "fetch_main", Mock())
    monkeypatch.setattr(flow, "main_sha", lambda: OTHER_SHA)
    git = Mock()
    monkeypatch.setattr(flow, "git", git)
    branch = f"rel/ci-{SHA}"
    ref = f"refs/heads/{branch}"
    effects = Mock()
    effects.dispatch.return_value = RUN_ID
    monkeypatch.setattr(flow, "post_json", effects.post)
    monkeypatch.setattr(flow, "dispatch_workflow", effects.dispatch)
    repo = {"full_name": REPO}
    row = dict(id=RUN_ID, run_attempt=1, head_sha=SHA, head_branch=branch, event="workflow_dispatch",
               path=".github/workflows/ci.yml", repository=repo, head_repository=repo)
    monkeypatch.setattr(flow, "workflow_run", lambda *_args, **_kwargs: row)
    dispatched = dict(row, display_title="Release candidate CI")
    monkeypatch.setattr(flow, "api", Mock(side_effect=[[{"workflow_runs": []}], [{"workflow_runs": [dispatched]}]]))

    def require_on_main(root, head):
        flow.fetch_main.assert_called_once()
        assert (root, head) == (flow.root, SHA)
        if not on_main:
            raise ValueError("Candidate is not on the first-parent history of origin/main")

    monkeypatch.setattr(release_flow.release_ci, "require_on_main", require_on_main)
    if on_main:
        state = flow.dispatched_candidate()
        assert state == release_flow.State(SHA, RUN_ID, candidate_branch=branch)
        assert flow.state_ci_run(state) == row
        assert flow.dispatched_candidate() == state
        assert effects.mock_calls == [
            call.post("git/refs", {"ref": ref, "sha": SHA}),
            call.dispatch("ci.yml", branch, "full_matrix=true"),
        ]
    else:
        with pytest.raises(ValueError, match="not on the first-parent history"):
            flow.dispatched_candidate()
        assert effects.mock_calls == []
    git.assert_not_called()


def test_cli_capture_real_help_and_offline_views():
    from tools import release_cli_capture

    output = release_cli_capture.capture_checkout(release_flow.ROOT)
    assert "usage:" in output["help"]
    assert "usage:" in output["help monitor abandon"]
    assert json.loads(output["monitor-json"])["groups"]["system"]["data"] == {
        "version": VERSION, "ram_free_gb": 16, "ram_total_gb": 32, "cpu_busy_pct": 12,
        "disk_free_gb": 256, "disk_total_gb": 512, "gpus": [], "gpu_status": "unavailable",
        "gpu_reason": "utility_unavailable", "gpu_observed_at": None,
    }
    assert output["monitor-compact"] != output["monitor-expanded"]
    assert output == release_cli_capture.capture_checkout(release_flow.ROOT)


def test_cli_capture_matches_older_checkout_without_shared_tools(monkeypatch):
    from tools import release_cli_capture, release_receipt

    checkout = release_cli_capture.ROOT
    current = release_cli_capture.capture_checkout(checkout)
    run_child = subprocess.run

    def run_without_shared_tools(command, **kwargs):
        command = command.copy()
        script = command.index("-c") + 1
        command[script] = (
            "import sys; sys.modules['tools.cli_snapshot'] = None; "
            "sys.modules['tools.command_inventory'] = None;\n" + command[script]
        )
        return run_child(command, **kwargs)

    monkeypatch.setattr(release_cli_capture, "ROOT", checkout / "verifier")
    monkeypatch.setattr(release_cli_capture.subprocess, "run", run_without_shared_tools)
    older = release_cli_capture.capture_checkout(checkout)
    assert release_receipt.canonical_json(current) == release_receipt.canonical_json(older)
    # Fixture v3's digest pins the embedded script, including its monitor system samples.
    assert release_cli_capture.FIXTURE_DIGEST == "32dd4d2637faaf1bee432a0fb174aa47c17309487285405ec79a9e1a748b5647"


def test_cli_capture_is_host_independent(monkeypatch, tmp_path):
    from tools import release_cli_capture, release_receipt

    first_root = tmp_path / "first"
    second_root = tmp_path / "long second root é" / "nested"
    for root in (first_root, second_root):
        root.mkdir(parents=True)
    host_config = second_root / ".peerhub" / "config" / "models.toml"
    host_config.parent.mkdir(parents=True)
    host_config.write_text('[dispatch]\nexclude_peers = ["cx"]\n', encoding="utf-8")
    temporary_directory = release_cli_capture.TemporaryDirectory
    run_child = subprocess.run

    def capture(temp_root, ram, busy, cores):
        facts = (
            "import os, psutil; from types import SimpleNamespace; "
            f"psutil.virtual_memory = lambda: SimpleNamespace(available={ram}); "
            f"psutil.cpu_percent = lambda **kwargs: {busy}; "
            f"psutil.cpu_count = os.cpu_count = lambda: {cores};\n"
        )

        def run_on_host(command, **kwargs):
            child = command.copy()
            child[child.index("-c") + 1] = facts + child[child.index("-c") + 1]
            return run_child(child, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(release_cli_capture, "TemporaryDirectory",
                          lambda **kwargs: temporary_directory(dir=temp_root, **kwargs))
            patch.setattr(release_cli_capture.subprocess, "run", run_on_host)
            for key in ("HOME", "USERPROFILE", "TMP", "TEMP", "PEERHUB_CONFIG_HOME", "CLAUDE_CONFIG_DIR"):
                patch.setenv(key, str(temp_root))
            patch.setenv("COLUMNS", str(cores * 10))
            patch.setenv("PEERHUB_MONITOR_VIEW", "plain" if cores == 2 else "rich")
            patch.setenv("TZ", "EST5" if cores == 2 else "JST-9")
            return release_cli_capture.capture_checkout(release_flow.ROOT)

    first = capture(first_root, 2**30, 91.0, 2)
    second = capture(second_root, 32 * 2**30, 7.0, 16)
    differing = sorted(name for name in first.keys() | second.keys() if first.get(name) != second.get(name))
    assert release_receipt.canonical_json(first) == release_receipt.canonical_json(second), differing
    plan = json.loads(first["diag-plan-json"])
    assert (plan["load"]["ram_free_gb"], plan["load"]["cpu_busy_pct"], plan["load"]["cpu_logical_cores"]) == (16, 12, 8)
    assert plan["store_selection"]["path"].startswith("<fixture>/")
    assert all(entry["path"].startswith("<fixture>/") for entry in plan["config_files"])
    assert json.loads(first["monitor-json"])["store_selection"]["path"].startswith("<fixture>/")


def test_prepare_rejects_unassigned_changelog_changes(monkeypatch):
    root = Path(".")
    flow = release_flow.ReleaseFlow(VERSION, root, Fake(root), lambda _: None)
    changelog = (f"## [Unreleased]\n\n### Fixes\n\n- Unassigned change.\n\n"
                 f"## [{VERSION}] - 2026-12-03\n\n- Release notes.\n")
    flow.head = SHA
    monkeypatch.setattr(flow, "cut_files_at", lambda _: {"CHANGELOG.md": changelog})
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "pr", lambda number: pytest.fail("unassigned change reached PR verification"))
    with pytest.raises(release_flow.FlowError, match="Unreleased"):
        flow.prepare({}, 1)


def test_prepare_reruns_on_merged_sha(monkeypatch):
    proof = prepared_proof()
    with pytest.raises(release_flow.FlowError, match="head"):
        release_flow.verify_preparation(proof, OTHER_SHA)
    merged = prepared_proof(OTHER_SHA)
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = OTHER_SHA
    monkeypatch.setattr(flow, "cut_files_at", lambda _: {
        "CHANGELOG.md": f"## [Unreleased]\n\n## [{VERSION}] - 2026-12-03\n\n- Release notes.\n",
    })
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    monkeypatch.setattr(flow, "pr", lambda number: {"number": number, "merged": True, "merge_commit_sha": OTHER_SHA,
                                                  "labels": []})
    monkeypatch.setattr(flow, "check_pr", lambda *args, **kwargs: None)
    monkeypatch.setattr(flow, "classify_head", lambda *args: {
        "base": SHA, "tier": 3,
    })
    monkeypatch.setattr(flow, "first_parent", lambda: "d" * 40)
    monkeypatch.setattr(flow, "preparation_ci", lambda: {"head": OTHER_SHA, "run_id": RUN_ID, "attempt": 1})
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda root, head: None)
    records = {}
    monkeypatch.setattr(flow, "update_prepared", records.__setitem__)
    status = 1

    def snapshot(cmd, *, cwd):
        assert cmd == [sys.executable, "-m", "tools.cli_snapshot", "--check"]
        assert cwd == flow.root
        return subprocess.CompletedProcess(cmd, status, b"changed help" if status else b"", b"")

    monkeypatch.setattr(flow, "run", snapshot)
    with pytest.raises(release_flow.FlowError, match="changed help"):
        flow.prepare(merged, 12)
    assert not records
    status = 0
    with pytest.raises(release_flow.FlowError, match="head"):
        flow.prepare(proof, 12)
    assert not records
    record = flow.prepare(merged, 12)
    assert record["path"] == "post_merge"
    assert record["proof"]["checks"]["cli-snapshot"] == {
        "head": OTHER_SHA, "sha256": hashlib.sha256(b"").hexdigest(), "outcome": "passed",
    }
    assert set(records) == {OTHER_SHA}


def test_docs_only_cut_stops_before_bootstrap_tier_override(monkeypatch):
    flow = release_flow.ReleaseFlow(release_flow.release_ci.BOOTSTRAP_VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(flow, "intake", lambda: {
        "base_tag": release_flow.release_ci.BOOTSTRAP_BASE_TAG, "base": OTHER_SHA,
    })
    monkeypatch.setattr(flow, "main_sha", lambda: SHA)
    monkeypatch.setattr(flow, "main_pushes", lambda _: [{"conclusion": "success"}])
    entry = release_flow.release_classify.DiffEntry(b"README.md", "100644", OTHER_SHA, "100644", SHA)
    monkeypatch.setattr(release_flow.release_classify, "read_diff", lambda *_: [entry])
    with pytest.raises(release_flow.FlowError, match="without a package release"):
        flow.classify_head([], None)


def test_classify_head_treats_cancelled_main_push_as_unknown_health(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(flow, "intake", lambda: {"base_tag": "v0.46.0", "base": OTHER_SHA})
    monkeypatch.setattr(flow, "main_sha", lambda: SHA)
    monkeypatch.setattr(flow, "main_pushes", lambda _: [{"conclusion": "cancelled"}])
    entry = release_flow.release_classify.DiffEntry(b"peerhub/cli/main.py", "100644", OTHER_SHA, "100644", SHA)
    monkeypatch.setattr(release_flow.release_classify, "read_diff", lambda *_: [entry])
    record = flow.classify_head([], None)
    assert record["scope"]["main_health"] == "unknown"


@pytest.mark.parametrize("existing", [False, True])
def test_select_ci_dispatches_after_ordinary_sharded_push(monkeypatch, existing):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "_sharded", True)
    monkeypatch.setattr(release_flow, "version_changed", lambda *a, **k: False)
    push = {"id": RUN_ID, "run_attempt": 1, "status": "completed", "conclusion": "success"}
    repository = {"full_name": REPO}
    branch = "main" if existing else f"rel/ci-{SHA}"
    dispatch = dict(push, id=RUN_ID + 1, event="workflow_dispatch", head_branch=branch, head_sha=SHA,
                    repository=repository, head_repository=repository, display_title="Release candidate CI")
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(flow, "ci_run", lambda run_id, **kwargs: {RUN_ID: push, RUN_ID + 1: dispatch}[run_id])
    jobs = {name.replace("candidate-merge (", "windows-merge ("): "success" for name in REQUIRED_JOBS}
    monkeypatch.setattr(flow, "jobs", lambda *_a, **_kw: jobs)
    unrelated = dict(dispatch, id=RUN_ID + 2, display_title="CI")
    monkeypatch.setattr(flow, "api", lambda *args: [{"workflow_runs": [unrelated, dispatch] if existing else [unrelated]}])
    monkeypatch.setattr(flow, "dispatch", lambda: pytest.fail("duplicate dispatch") if existing else dispatch["id"])
    assert flow.select_ci(None).ci_run_id == dispatch["id"]


@pytest.mark.parametrize("has_reports", [True, False])
def test_select_ci_uses_complete_main_matrix_before_dispatch(monkeypatch, has_reports):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo, flow._sharded = SHA, REPO, True
    push = dict(id=RUN_ID, run_attempt=1, status="completed", conclusion="success")
    monkeypatch.setattr(release_flow, "version_changed", lambda *args, **kwargs: False)
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(flow, "ci_run", lambda *args, **kwargs: push)
    monkeypatch.setattr(flow, "jobs", lambda *args, **kwargs: dict.fromkeys(REQUIRED_JOBS, "success"))
    monkeypatch.setattr(release_flow.release_ci, "matrix_report_artifacts",
                        lambda *args: ({"report": 7}, {"report": "f" * 64}) if has_reports else None)
    monkeypatch.setattr(flow, "dispatched_candidate", lambda: release_flow.State(SHA, RUN_ID + 1))
    assert flow.select_ci(None).ci_run_id == (RUN_ID if has_reports else RUN_ID + 1)


@pytest.mark.parametrize("recover", [True, False])
def test_select_ci_stops_at_reuse_without_dispatching(monkeypatch, recover):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(release_flow, "version_changed", lambda *a, **k: True)
    push = {"id": RUN_ID, "run_attempt": 2, "status": "completed", "conclusion": "success"}
    source = dict(push, id=RUN_ID + 1, run_attempt=3, head_branch=f"rel/{VERSION}-ff1")
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(flow, "ci_run", lambda run_id, **kwargs: {RUN_ID: push, RUN_ID + 1: source}[run_id])
    monkeypatch.setattr(flow, "first_parent", lambda: OTHER_SHA)
    monkeypatch.setattr(release_flow.release_ci, "fetch_push_record",
                        lambda *args, **kwargs: reuse_push_record() if recover else None)
    monkeypatch.setattr(release_flow.release_ci, "verify_frozen_candidate", lambda *args, **kwargs: None)

    def jobs(run_id, attempt, *, attempts):
        attempts.update({"candidate-reuse": attempt, "ci-pass": attempt})
        return {"candidate-reuse": "success", "ci-pass": "success"}

    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "dispatch", lambda: pytest.fail("reuse must never dispatch"))
    if recover:
        assert flow.select_ci(None).ci_run_id == RUN_ID + 1
    else:
        with pytest.raises(release_flow.FlowError, match="reuse"):
            flow.select_ci(None)


@pytest.mark.parametrize("outcome", ["reuse", "ordinary", "failure", "cancelled", "foreign", "rerun", "timeout"])
def test_select_ci_waits_for_active_main_push(monkeypatch, capsys, outcome):
    elapsed = 0
    sleeps = []
    reads = []
    progress_times = []

    def sleep(seconds):
        nonlocal elapsed
        for line in capsys.readouterr().out.splitlines():
            assert f"main push CI run {RUN_ID} attempt 2" in line
            progress_times.append(elapsed)
        sleeps.append(seconds)
        elapsed += seconds

    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), sleep, clock=lambda: elapsed)
    flow.head, flow.repo = SHA, REPO
    repository = {"full_name": REPO}
    push = {"id": RUN_ID, "run_attempt": 2, "event": "push", "head_branch": "main", "head_sha": SHA,
            "path": ".github/workflows/ci.yml", "repository": repository, "head_repository": repository,
            "status": "in_progress", "conclusion": None}

    def api(endpoint, *flags):
        if endpoint == candidate_runs_endpoint(SHA):
            assert not reads, "selection should keep polling the identified run"
            return [{"workflow_runs": [push]}]
        if endpoint == f"{candidate_runs_endpoint(SHA)}&event=workflow_dispatch":
            return [{"workflow_runs": []}]
        if outcome == "ordinary" and endpoint == f"actions/runs/{RUN_ID + 1}":
            return dict(push, id=RUN_ID + 1, run_attempt=1, event="workflow_dispatch", head_branch=f"rel/ci-{SHA}")
        assert endpoint == f"actions/runs/{RUN_ID}"
        reads.append(elapsed)
        if not elapsed:
            return dict(push, status="queued")
        if elapsed < 7 * 60 or outcome == "timeout":
            return push
        if outcome == "foreign":
            return dict(push, head_repository={"full_name": "fork/peerhub"})
        conclusion = outcome if outcome in {"failure", "cancelled"} else "success"
        return dict(push, status="completed", conclusion=conclusion,
                    run_attempt=3 if outcome == "rerun" else 2)

    def jobs(run_id, attempt, *, attempts):
        assert (run_id, attempt) == (RUN_ID, 2)
        assert outcome in {"ordinary", "reuse"}
        if outcome == "reuse":
            attempts.update({"candidate-reuse": attempt, "ci-pass": attempt})
            return {"candidate-reuse": "success", "ci-pass": "success"}
        return {
            name.replace("candidate-merge (", "windows-merge ("): "success"
            for name in REQUIRED_JOBS
        }

    def adopt_reuse(run, job_results, job_attempts):
        assert outcome == "reuse" and elapsed == 7 * 60
        assert run["id"] == RUN_ID and run["run_attempt"] == 2
        assert job_results["candidate-reuse"] == "success" and job_attempts["candidate-reuse"] == 2
        return release_flow.State(SHA, RUN_ID + 2, initial_ci_attempt=3)

    def dispatch():
        assert outcome == "ordinary" and elapsed == 7 * 60
        return RUN_ID + 1

    monkeypatch.setattr(flow, "_sharded", True)
    monkeypatch.setattr(release_flow, "version_changed", lambda *args, **kwargs: False)
    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "adopt_reuse", adopt_reuse)
    monkeypatch.setattr(flow, "dispatch", dispatch)

    if outcome in {"reuse", "ordinary"}:
        state = flow.select_ci(None)
        expected = (RUN_ID + 2, 3) if outcome == "reuse" else (RUN_ID + 1, 1)
        assert (state.ci_run_id, state.initial_ci_attempt) == expected
    else:
        messages = {"failure": "concluded failure", "cancelled": "concluded cancelled",
                    "foreign": "identity mismatch", "rerun": "changed attempt", "timeout": "timed out"}
        with pytest.raises(release_flow.FlowError, match=messages[outcome]):
            flow.select_ci(None)

    assert sleeps and set(sleeps) == {60}
    assert not capsys.readouterr().out
    assert progress_times == list(range(0, elapsed, 5 * 60))
    if outcome == "timeout":
        assert elapsed == 30 * 60
    else:
        assert reads == list(range(0, 7 * 60 + 1, 60))


@pytest.mark.parametrize("outcome", ["success", "failure", "wrong-job", "stale-attempt"])
def test_pr_gate_binds_to_the_pull_request_run(monkeypatch, outcome):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    pr = {"number": 23, "state": "open", "head": {"sha": SHA}}
    freeze = {"head": SHA, "pr": pr["number"]}
    monkeypatch.setattr(flow, "freeze_path", SimpleNamespace(
        is_file=lambda: True, read_bytes=lambda: json.dumps(freeze).encode(),
    ))
    repository = {"full_name": REPO}
    pr_run = {"id": RUN_ID, "run_attempt": 2, "event": "pull_request", "head_sha": SHA,
              "path": ".github/workflows/ci.yml", "pull_requests": [{"number": pr["number"]}],
              "repository": repository, "head_repository": repository,
              "status": "completed", "conclusion": "success"}
    dispatch = dict(pr_run, id=RUN_ID + 1, event="workflow_dispatch")
    unrelated_pr = dict(pr_run, id=RUN_ID + 2, pull_requests=[{"number": 24}])

    def api(endpoint, *flags):
        if endpoint.startswith("commits/"):
            check = {"name": "ci-pass", "app": {"slug": "github-actions"}, "conclusion": "success"}
            return [{"check_runs": [check] * (2 if outcome == "success" else 1)}]
        if endpoint == candidate_runs_endpoint(SHA) + "&event=pull_request":
            return [{"workflow_runs": [unrelated_pr, dispatch, pr_run]}]
        if endpoint == f"actions/runs/{RUN_ID}/attempts/2/jobs":
            result = job("ci-pass", "failure" if outcome == "failure" else "success")
            result["run_id"] = RUN_ID + 1 if outcome == "wrong-job" else RUN_ID
            return [{"jobs": [result]}]
        assert endpoint == f"actions/runs/{RUN_ID}"
        return dict(pr_run, run_attempt=3) if outcome == "stale-attempt" else pr_run

    monkeypatch.setattr(flow, "api", api)
    if outcome == "success":
        flow.check_pr(pr, merged=False)
    else:
        with pytest.raises(release_flow.FlowError, match="PR .*CI|PR .*ci-pass"):
            flow.check_pr(pr, merged=False)


def reuse_push_record():
    return {"repository": REPO, "ref": "refs/heads/main", "before": OTHER_SHA, "after": SHA,
            "run_id": RUN_ID, "attempt": 2, "reuse_run_id": RUN_ID + 1, "reuse_run_attempt": 3}


@pytest.mark.parametrize("problem", [None, "missing-source", "wrong-push", "rerun", "earlier-job"])
def test_adoption_uses_the_verified_reuse_source(monkeypatch, problem):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    push = {"id": RUN_ID, "run_attempt": 2, "event": "push", "status": "completed", "conclusion": "success"}
    record = reuse_push_record()
    if problem == "missing-source":
        record.pop("reuse_run_id")
    elif problem == "wrong-push":
        record["attempt"] = 1
    branch = f"rel/{VERSION}-ff1"
    repository = {"full_name": REPO}
    source = {"id": RUN_ID + 1, "run_attempt": 4 if problem == "rerun" else 3,
              "head_sha": SHA, "head_branch": branch, "event": "workflow_dispatch",
              "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
              "repository": repository, "head_repository": repository}
    monkeypatch.setattr(flow, "first_parent", lambda: OTHER_SHA)
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(release_flow, "version_changed", lambda *args, **kwargs: True)
    monkeypatch.setattr(release_flow.release_ci, "verify_frozen_candidate", lambda *args, **kwargs: None)

    def fetch_push_record(repo, run_id, attempt, *, commit):
        assert (repo, run_id, attempt, commit) == (REPO, RUN_ID, 2, SHA)
        return record

    def api(endpoint, *flags):
        if endpoint == f"actions/runs/{RUN_ID}":
            return dict(push, head_sha=SHA, head_branch="main", path=".github/workflows/ci.yml",
                        repository=repository, head_repository=repository)
        assert endpoint == f"actions/runs/{RUN_ID + 1}"
        return source

    def jobs(run_id, attempt, *, attempts=None):
        assert (run_id, attempt) == (RUN_ID, 2)
        if attempts is not None:
            attempts.update({"candidate-reuse": 1 if problem == "earlier-job" else 2, "ci-pass": 2})
        return {"candidate-reuse": "success", "ci-pass": "success"}

    monkeypatch.setattr(release_flow.release_ci, "fetch_push_record", fetch_push_record)
    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "dispatch", lambda: pytest.fail("reuse must never dispatch"))
    monkeypatch.setattr(release_flow.release_ci, "find_reusable_candidate",
                        lambda *args, **kwargs: pytest.fail("adoption must use the verified source"))
    if problem:
        with pytest.raises(release_flow.FlowError, match="reuse"):
            flow.select_ci(None)
    else:
        state = flow.select_ci(None)
        assert (state.ci_run_id, state.initial_ci_attempt, state.candidate_branch) == (RUN_ID + 1, 3, branch)


@pytest.mark.parametrize("branch", [f"rel/{VERSION}-ff2", "rel/9.9.9-ff2"])
def test_ci_run_checks_frozen_branch_version(monkeypatch, branch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    repository = {"full_name": REPO}
    row = {"id": RUN_ID, "head_branch": branch, "head_sha": SHA, "event": "workflow_dispatch",
           "path": ".github/workflows/ci.yml", "repository": repository, "head_repository": repository}
    monkeypatch.setattr(flow, "api", lambda endpoint: row)
    if branch == f"rel/{VERSION}-ff2":
        assert flow.ci_run(RUN_ID, branch=branch) == row
    else:
        with pytest.raises(release_flow.FlowError, match="identity mismatch"):
            flow.ci_run(RUN_ID, branch=branch)


def test_prepared_map_survives_interruption_and_later_cuts(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    rows = {}
    interruption = True

    def put(name, value):
        nonlocal interruption
        assert name == "PEERHUB_RELEASE_PREPARED"
        rows.clear()
        rows.update(value)
        if interruption:
            interruption = False
            raise KeyboardInterrupt

    monkeypatch.setattr(flow, "read_variable", lambda name: dict(rows))
    monkeypatch.setattr(flow, "write_variable", put)
    from threading import Lock
    local_lock = Lock()
    monkeypatch.setattr(flow, "prepared_lock", lambda: local_lock)
    with pytest.raises(KeyboardInterrupt):
        flow.update_prepared(SHA, {"version": VERSION})
    heads = [digit * 40 for digit in "bcd"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda head: flow.update_prepared(head, {"version": VERSION}), heads))
    assert rows[SHA] == {"version": VERSION}
    assert set(rows) == {SHA, *heads}
    flow.update_prepared(heads[-1], {"version": VERSION}, closed={heads[0]})
    assert set(rows) == {SHA, *heads[1:]}
    monkeypatch.setattr(flow, "write_variable", lambda name, value: None)
    with pytest.raises(release_flow.FlowError, match="read back"):
        flow.update_prepared("e" * 40, {"version": VERSION})


CHECKLIST_DIGEST = hashlib.sha256(b"receipt").hexdigest()


def _checklist(path: Path, *, version: str = VERSION, ticked: bool = True) -> Path:
    report = prerelease_check.render(prerelease_check.Report(version, "v0.0.0", SHA, "now", [], [], [], [], [], []),
                                    receipt_sha256=CHECKLIST_DIGEST)
    path.write_text(report.replace("- [ ] ", "- [x] ") if ticked else report, encoding="utf-8")
    return path


@pytest.mark.parametrize("case", ["missing", "unticked", "one-unticked", "other-version", "signed"])
def test_publish_requires_signed_prerelease_checklist(tmp_path, case):
    path = None if case == "missing" else _checklist(tmp_path / "review.md", version="0.0.1" if case == "other-version" else VERSION,
                                                     ticked=case != "unticked")
    if case == "one-unticked":
        assert path is not None
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("- [x] b-cli-surface", "- [ ] b-cli-surface"), encoding="utf-8")
    if case == "signed":
        REQUIRE_CHECKLIST(path, VERSION, head=SHA, receipt_sha256=CHECKLIST_DIGEST)
        return
    with pytest.raises(release_flow.FlowError) as raised:
        REQUIRE_CHECKLIST(path, VERSION, head=SHA, receipt_sha256=CHECKLIST_DIGEST)
    message = str(raised.value)
    assert {"missing": "publishing needs --checklist", "unticked": "a-capability-guidance is not ticked",
            "one-unticked": "b-cli-surface is not ticked", "other-version": "Version does not match " + VERSION}[case] in message
    assert f"--receipt-sha256 {CHECKLIST_DIGEST}" in message
    assert f"python -m tools.release_flow run --version {VERSION} --publish --checklist FILE" in message


@pytest.mark.parametrize("command", ["run", "publish"])
def test_checklist_option_reaches_the_flow(monkeypatch, tmp_path, command):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *_: flow)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "release_run", Mock())
    path = tmp_path / "review.md"
    assert release_flow.main([command, "--version", VERSION, "--publish", "--checklist", str(path)]) == 0
    assert flow.checklist == path


@pytest.mark.parametrize("change", ["asset-id", "asset-digest", "metadata", "target", "carried-over", "none", "dry-run",
                                    "unsigned-checklist", "signed-checklist", "stale-head-checklist",
                                    "stale-receipt-checklist", "missing-head-checklist", "missing-receipt-checklist",
                                    "duplicate-head-checklist", "duplicate-receipt-checklist"])
def test_publish_rejects_changed_verified_draft(monkeypatch, tmp_path, capsys, change):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    if change.endswith("-checklist"):
        monkeypatch.setattr(release_flow, "require_checklist", REQUIRE_CHECKLIST)
        flow.checklist = _checklist(tmp_path / "review.md", ticked=change != "unsigned-checklist")
        head = f"Head: {SHA}\n"
        receipt = f"Receipt SHA256: {CHECKLIST_DIGEST}\n"
        binding = {
            "stale-head-checklist": f"Head: {OTHER_SHA}\n" + receipt,
            "stale-receipt-checklist": head + f"Receipt SHA256: {'a' * 64}\n",
            "missing-head-checklist": receipt,
            "missing-receipt-checklist": head,
            "duplicate-head-checklist": head + head + receipt,
            "duplicate-receipt-checklist": head + receipt + receipt,
        }.get(change, head + receipt)
        text = flow.checklist.read_text(encoding="utf-8")
        flow.checklist.write_text(text.replace(head + receipt, binding), encoding="utf-8")
    state = release_flow.State(SHA, RUN_ID, release_id=RELEASE_ID, staged_asset_id=99, dry_run_id=51)
    release = draft(names=())
    release.update(updated_at="2026-12-03T00:00:00Z", name="Release")
    for index, asset in enumerate(release["assets"], start=1):
        asset["id"] = index
    release["assets"].append({"name": "release-receipt.json", "id": 99})
    for asset in release["assets"]:
        asset.update(state="uploaded", size=5, digest=f"sha256:{hashlib.sha256(b'bytes').hexdigest()}")
    verified = dict(release, assets=[dict(asset) for asset in release["assets"]])
    if change == "target":
        verified["target_commitish"] = OTHER_SHA
    run = dict(id=51, head_sha=OTHER_SHA, head_branch="main", event="workflow_dispatch", path=".github/workflows/publish.yml",
               status="completed", conclusion="success", run_attempt=2, repository={"full_name": REPO},
               head_repository={"full_name": REPO})

    def api(endpoint, *flags):
        if endpoint == "actions/runs/51":
            return run
        if change == "asset-id":
            next(a for a in release["assets"] if a["name"] == "release-receipt.json")["id"] = 100
        elif change == "asset-digest":
            next(a for a in release["assets"] if a["name"] == "release-receipt.json")["digest"] = "sha256:" + "a" * 64
        elif change == "metadata":
            release["name"] = "Changed draft"
        return [{"jobs": [dict(name=name, head_sha=OTHER_SHA, run_id=51, status="completed", conclusion="success",
                               run_attempt=1 if change == "carried-over" and name == "staged-verification" else 2)
                          for name in ("verify", "draft-release", "candidate-ci", "staged-verification",
                                       "build", "release-evidence")]}]

    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "read_verified_draft", lambda *a: release_flow.release_ci.DraftReleaseSnapshot(
        verified, dict.fromkeys(release_flow.release_ci.REQUIRED_RELEASE_ASSETS, b"bytes")))
    monkeypatch.setattr(flow, "release_by_id", lambda rid: release)
    monkeypatch.setattr(flow, "receipt_asset", lambda *a: 99)
    monkeypatch.setattr(flow, "publication_receipt", lambda s: b"receipt")
    for method in ("check_publish_ancestry", "check_main_health_for_publish", "check_remote_tag",
                   "persist_receipt", "save_state", "wait_for_publish_run", "wait_for_pypi", "retire_candidate_ref", "gh"):
        monkeypatch.setattr(flow, method, lambda *a, **kw: subprocess.CompletedProcess([], 0, b""))
    def patch(*args):
        assert change in ("none", "signed-checklist"), "changed draft reached PATCH"
        assert args[0] == f"repos/{REPO}/releases/{RELEASE_ID}"
        release["draft"] = False
        return subprocess.CompletedProcess(args, 0, b"")

    monkeypatch.setattr(flow, "api_request", patch)
    if change == "dry-run":
        flow.publish(state, authorized=False)
        assert f"Head: {SHA}\nReceipt SHA256: {CHECKLIST_DIGEST}\n" in capsys.readouterr().out
        assert release["draft"] is True
    elif change in ("none", "signed-checklist"):
        flow.publish(state, authorized=True)
        assert release["draft"] is False
    else:
        with pytest.raises(release_flow.FlowError, match="verified draft|current.*staged-verification|must be a draft targeting"
                                                         "|not signed off"):
            flow.publish(state, authorized=True)
        assert release["draft"] is not False


@pytest.fixture
def publish_with_candidate_ref(monkeypatch):
    ref = f"refs/heads/rel/ci-{SHA}"
    url = f"https://github.com/{REPO}.git"
    release = draft(names=())
    remote = {"sha": SHA, "move": False, "reject": False}
    commands = []
    events = []

    def runner(cmd, **kwargs):
        commands.append(cmd)
        if cmd == ["git", "ls-remote", "--refs", url, ref]:
            assert events == ["bound"]
            observed = remote["sha"]
            if remote["move"]:
                remote["sha"] = OTHER_SHA
            return subprocess.CompletedProcess(cmd, 0, f"{observed}\t{ref}\n".encode())
        assert cmd == ["git", "push", "--no-follow-tags", f"--force-with-lease={ref}:{SHA}", url, f":{ref}"]
        if remote["reject"] or remote["sha"] != SHA:
            return subprocess.CompletedProcess(cmd, 1, b"", b"ref deletion rejected")
        remote["sha"] = ""
        return subprocess.CompletedProcess(cmd, 0, b"")

    flow = release_flow.ReleaseFlow(VERSION, Path("."), runner, lambda _: None)
    flow.head, flow.repo = SHA, REPO
    state = release_flow.State(SHA, RUN_ID, release_id=RELEASE_ID, staged_asset_id=99, dry_run_id=51)

    def read_receipt(draft_row, raw):
        if not draft_row["draft"]:
            events.append("bound")
        return 99

    def flip(*args):
        release["draft"] = False
        return subprocess.CompletedProcess(args, 0, b"")

    for method in ("check_publish_ancestry", "check_main_health_for_publish", "check_remote_tag",
                   "wait_for_publish_run", "verify_dry_run", "check_verified_draft"):
        monkeypatch.setattr(flow, method, lambda *a, **kw: None)
    monkeypatch.setattr(flow, "wait_for_pypi", lambda *a, **kw: events.append("pypi"))
    monkeypatch.setattr(flow, "release_by_id", lambda _: release)
    monkeypatch.setattr(flow, "publication_receipt", lambda _: b"receipt")
    monkeypatch.setattr(flow, "receipt_asset", read_receipt)
    monkeypatch.setattr(flow, "api_request", flip)
    monkeypatch.setattr(flow, "release_run", lambda **kw: flow.publish(state, authorized=kw["authorized"]))
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *a: flow)

    def publish():
        rc = release_flow.main(["run", "--version", VERSION, "--publish"])
        assert events == ["bound", "pypi"]
        return rc

    return publish, remote, commands


@pytest.mark.parametrize("reject", [False, True])
def test_ref_retired_after_bound_receipt(publish_with_candidate_ref, capsys, reject):
    publish, remote, commands = publish_with_candidate_ref
    remote["reject"] = reject
    assert publish() == 0
    assert [cmd[1] for cmd in commands] == ["ls-remote", "push"]
    assert remote["sha"] == (SHA if reject else "")
    assert ("ref deletion rejected" in capsys.readouterr().err) == reject


def test_ref_kept_when_sha_differs(publish_with_candidate_ref, capsys):
    publish, remote, commands = publish_with_candidate_ref
    remote["sha"] = OTHER_SHA
    assert publish() == 0
    assert [cmd[1] for cmd in commands] == ["ls-remote"]
    assert remote["sha"] == OTHER_SHA
    assert "changed" in capsys.readouterr().err


def test_ref_moved_between_inspection_and_delete_survives(publish_with_candidate_ref, capsys):
    publish, remote, commands = publish_with_candidate_ref
    remote["move"] = True
    assert publish() == 0
    assert [cmd[1] for cmd in commands] == ["ls-remote", "push"]
    assert remote["sha"] == OTHER_SHA
    assert "ref deletion rejected" in capsys.readouterr().err


def test_candidate_report_requires_topology(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(release_flow.release_ci, "verify_candidate_reports", lambda *args, **kwargs: {})
    with pytest.raises(TypeError, match="topology"):
        flow.check_report_provenance([], RUN_ID, {})


def test_candidate_report_rejects_none_topology(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(release_flow.release_ci, "verify_candidate_reports", lambda *args, **kwargs: {})
    with pytest.raises(TypeError, match="topology required"):
        flow.check_report_provenance([], RUN_ID, {}, topology=None)


def test_candidate_report_binds_effective_merge_attempt(tmp_path, monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    # No successful attempt-1 shard job is on record, so an attempt-2 merge cannot adopt attempt-1 suites.
    monkeypatch.setattr(release_flow.release_ci, "candidate_shard_history", lambda *_a, **_k: lambda *_: {})
    report = tmp_path / "g2-rc-matrix-windows-latest-py3.14.xml"
    suite = ET.fromstring(f"""<testsuite><properties>
        <property name="shard.commit" value="{SHA}" />
        <property name="shard.run_id" value="{RUN_ID}" />
        <property name="shard.attempt" value="1" />
        <property name="shard.cell" value="windows-latest-py3.14" />
        </properties></testsuite>""")
    add_required_release_cases(suite)
    ET.ElementTree(suite).write(report, encoding="utf-8")
    lane = "candidate-merge (windows-latest, 3.14)"
    topology = release_flow.release_ci.CandidateTopology({}, {"windows-latest-py3.14": lane})
    flow.check_report_provenance([report], RUN_ID, {lane: 1}, topology=topology)
    with pytest.raises(release_flow.FlowError, match="effective run, attempt or cell"):
        flow.check_report_provenance([report], RUN_ID, {lane: 2}, topology=topology)


@pytest.mark.parametrize("status", [403, 422, None])
def test_definitive_draft_rejection_allows_resume(monkeypatch, status):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    state = release_flow.State(SHA, RUN_ID)
    persisted = []
    monkeypatch.setattr(flow, "save_state", lambda row: persisted.append(row.create_sent))

    def request(path, *flags):
        if status is None:
            raise subprocess.TimeoutExpired("create", 10)
        return subprocess.CompletedProcess(("gh", "api"), 1, f"HTTP/2.0 {status} Rejected\r\n".encode(), b"denied")

    flow.repo = REPO
    flow.head = SHA
    monkeypatch.setattr(flow, "api_request", request)
    with pytest.raises((release_flow.FlowError, subprocess.TimeoutExpired)):
        flow.create_draft(state, Path("notes.md"))
    assert persisted == ([True] if status is None else [True, False])


def test_timing_keeps_retries_and_wall_time():
    events = [
        {"stage": "candidate", "attempt": 1, "queued": 10, "started": 12, "finished": 20, "outcome": "cancelled"},
        {"stage": "candidate", "attempt": 2, "queued": 20, "started": 24, "finished": 30, "outcome": "success"},
        {"stage": "candidate", "attempt": 1, "queued": 13, "started": 13, "finished": 26, "outcome": "success"},
    ]
    timing = release_flow.timing_report(events, classified=0, frozen=10, pypi=35)
    assert [row["queue_seconds"] for row in timing["attempts"]] == [2, 4, 0]
    assert [row["execution_seconds"] for row in timing["attempts"]] == [8, 6, 13]
    assert timing["verify_wall_seconds"] == 20
    assert timing["frozen_to_pypi_seconds"] == 25
    assert timing["classify_to_pypi_seconds"] == 35


@pytest.mark.parametrize("retained_attempt", [1, None])
def test_carried_over_job_keeps_its_own_attempt_locally(monkeypatch, retained_attempt):
    fake = Fake(Path("."))
    flow = release_flow.ReleaseFlow(VERSION, Path("."), fake, lambda _: None)
    flow.repo = REPO
    flow.head = SHA
    original = dict(fake.jobs[1][0], id=1, started_at="2026-12-10T11:00:00Z",
                    completed_at="2026-12-10T11:03:00Z")
    carried = dict(original, id=2, run_attempt=retained_attempt)
    later = [dict(item, run_attempt=2) for item in fake.jobs[1][1:]]
    monkeypatch.setattr(flow, "api", lambda path, *flags: [
        {"jobs": [carried, *later] if path.endswith("/2/jobs") else [original]},
    ])
    attempts: dict[str, int] = {}
    flow.jobs(RUN_ID, 2, attempts=attempts)
    assert attempts[carried["name"]] == 1
    assert all(attempts[item["name"]] == 2 for item in later)




@pytest.mark.parametrize("first_status", ["queued", "in_progress", "completed"])
def test_preparation_waits_for_exact_main_ci(monkeypatch, first_status):
    sleeps = []
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), sleeps.append)
    flow.head, flow.repo = SHA, REPO
    repository = {"full_name": REPO}
    green = dict(id=RUN_ID, head_sha=SHA, event="push", head_branch="main", repository=repository,
                 head_repository=repository, path=".github/workflows/ci.yml", status="completed",
                 conclusion="success", run_attempt=1)
    first = dict(green, status=first_status)
    rows = iter([first, green, green] if first_status != "completed" else [green, green])
    monkeypatch.setattr(flow, "main_pushes", lambda: [first])
    monkeypatch.setattr(flow, "api", lambda *args: next(rows))
    monkeypatch.setattr(flow, "jobs", lambda run_id, attempt: dict.fromkeys(
        REQUIRED_JOBS | release_flow.release_ci.ORACLE_JOBS, "success"))
    assert flow.preparation_ci() == {"head": SHA, "run_id": RUN_ID, "attempt": 1}
    assert sleeps == ([] if first_status == "completed" else [release_flow.PUSH_ROUTE_POLL_SECONDS])


@pytest.mark.parametrize("missing", ["ci-pass", *sorted(release_flow.release_ci.ORACLE_JOBS)])
def test_preparation_rejects_incomplete_hosted_coverage(monkeypatch, missing):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    green = dict(id=RUN_ID, run_attempt=1, status="completed", conclusion="success")
    monkeypatch.setattr(flow, "main_pushes", lambda: [green])
    monkeypatch.setattr(flow, "ci_run", lambda *args, **kwargs: green)
    monkeypatch.setattr(flow, "jobs", lambda *args: dict.fromkeys(
        (REQUIRED_JOBS | release_flow.release_ci.ORACLE_JOBS) - {missing}, "success"))
    with pytest.raises(release_flow.FlowError, match="green full-suite and pyright CI"):
        flow.preparation_ci()


@pytest.mark.parametrize("has_reports", [True, False])
def test_select_ci_adopts_exact_tree_reports_before_dispatch(monkeypatch, has_reports):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    push = dict(id=RUN_ID, run_attempt=1, status="completed", conclusion="success")
    target_jobs = release_flow.release_ci.ORACLE_JOBS | {"plan", "ci-pass", "compatibility-smoke"}
    monkeypatch.setattr(release_flow, "version_changed", lambda *args, **kwargs: False)
    monkeypatch.setattr(flow, "_sharded", True)
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(flow, "ci_run", lambda *args, **kwargs: push)
    monkeypatch.setattr(flow, "jobs", lambda *args, **kwargs: dict.fromkeys(target_jobs, "success"))
    tree = {"tested": OTHER_SHA, "push_run_id": RUN_ID, "push_attempt": 1, "artifacts": {"report": 11},
            "artifact_digests": {"report": "0" * 64}}
    selection = (tree, {"source": {"run_id": RUN_ID + 1, "attempt": 2}}) if has_reports else None
    monkeypatch.setattr(release_flow.release_ci, "select_tree_candidate", lambda *args, **kwargs: selection)
    dispatched = []
    monkeypatch.setattr(flow, "dispatched_candidate",
                        lambda: dispatched.append(True) or release_flow.State(SHA, RUN_ID + 2))
    state = flow.select_ci(None)
    if has_reports:
        assert (state.ci_run_id, state.initial_ci_attempt, state.tree_source) == (RUN_ID + 1, 2, tree)
        assert not dispatched
    else:
        assert state.ci_run_id == RUN_ID + 2
        assert dispatched == [True]


def test_release_preparation_folds_notes_once_and_rejects_conflicting_versions():
    paths = {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n\nHistorical v1.2.3.\n",
        "CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n## [1.2.3] - 2026-12-01\n\n- Old.\n",
        "changelog.d/z-last.md": "- Last.\n",
        "changelog.d/a-first.md": "- First.\n- Second.\n",
    }
    changes = release_flow.preparation_files(paths, "1.2.4", "2026-12-05")
    assert changes == {
        "peerhub/_version.py": '__version__ = "1.2.4"\n',
        "docs/STATUS.md": "## Current source: v1.2.4\n\nHistorical v1.2.3.\n",
        "CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n## [1.2.4] - 2026-12-05\n\n- First.\n- Second.\n- Last.\n\n"
                        "## [1.2.3] - 2026-12-01\n\n- Old.\n",
        "changelog.d/a-first.md": None,
        "changelog.d/z-last.md": None,
    }
    prepared = {path: data for path, data in changes.items() if data is not None}
    assert release_flow.preparation_files(prepared, "1.2.4", "2026-12-06") == {}
    assert release_flow.preparation_files({**prepared, "changelog.d/next.md": "- Later.\n"},
                                          "1.2.4", "2026-12-06") == {}
    with pytest.raises(release_flow.FlowError, match="conflicting"):
        release_flow.preparation_files({**prepared, "docs/STATUS.md": "## Current source: v1.2.5\n"},
                                       "1.2.4", "2026-12-05")
    with pytest.raises(release_flow.FlowError, match="a-first.md"):
        release_flow.preparation_files({**paths, "changelog.d/a-first.md": "## Not a bullet\n"},
                                       "1.2.4", "2026-12-05")


def test_merged_cut_keeps_fragments_added_after_preparation(monkeypatch):
    flow = release_flow.ReleaseFlow("1.2.4", Path("."), Fake(Path(".")), lambda _: None)
    original = {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n",
        "changelog.d/cut.md": "- Included.\n",
    }
    prepared = {
        "peerhub/_version.py": '__version__ = "1.2.4"\n',
        "docs/STATUS.md": "## Current source: v1.2.4\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.4] - 2026-12-05\n\n- Included.\n\n## [1.2.3]\n\n- Old.\n",
    }
    later = {"changelog.d/later.md": "- Next release.\n"}
    changes_on_main = {"docs/STATUS.md": "\nStatus updated on main.\n", "CHANGELOG.md": "- Prior release correction.\n"}
    main = original | later | {path: original[path] + extra for path, extra in changes_on_main.items()}
    merged = prepared | later | {path: prepared[path] + extra for path, extra in changes_on_main.items()}
    trees = {"base": original, "pr": prepared, "main": main, "merged": merged}
    monkeypatch.setattr(flow, "cut_files_at", trees.__getitem__)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *_: None)

    def git(*args):
        if args[0] == "rev-list":
            commit = args[-1]
            return f"{commit} " + {"pr": "base", "merged": "main"}[commit]
        assert args[:4] == ("diff", "--no-renames", "--name-only", "-z")
        before, after = (trees[ref] for ref in args[4:6])
        return "\0".join(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))

    monkeypatch.setattr(flow, "git", git)
    flow.verify_cut_commit("merged", source="pr")
    del trees["merged"]["changelog.d/later.md"]
    with pytest.raises(release_flow.FlowError, match="conflicting edits"):
        flow.verify_cut_commit("merged", source="pr")


def _lesson_files(monkeypatch, updated, fixes=None):
    """lessons.toml and the reference the real generator renders from it, for {id: updated or None}."""
    from peerhub.cli import lessons

    catalog = [{"id": ident, "title": ident, "keywords": [], "symptom": "s", "fix": (fixes or {}).get(ident, "f"),
                "issue": "#1", **({} if value is None else {"updated": value})} for ident, value in updated.items()]
    source = "".join("[[lessons]]\n" + "".join(f"{key} = {json.dumps(value)}\n" for key, value in row.items()) + "\n"
                     for row in catalog)
    with monkeypatch.context() as patch:
        patch.setattr(lessons, "load_lessons", lambda: catalog)
        return dict(zip(release_flow.LESSON_PATHS, (source, lessons.render_lessons_reference())))


def _released(monkeypatch, flow, catalog):
    """The last release tag's lessons.toml; None makes git fail to read it."""
    monkeypatch.setattr(flow, "intake", lambda: {"base_tag": "v1.2.3", "base": OTHER_SHA})

    def run(cmd, **_):
        assert cmd[:2] == ["git", "show"] and cmd[-1] == f"{OTHER_SHA}^{{commit}}:{release_flow.LESSON_PATHS[0]}"
        return subprocess.CompletedProcess(cmd, 128 if catalog is None else 0, (catalog or "").encode(), b"")

    monkeypatch.setattr(flow, "run", run)


def _cut_at_prepare(monkeypatch, lesson_files, released):
    """A flow whose main holds these lessons, ready for prepare_cut."""
    flow = release_flow.ReleaseFlow("1.2.4", Path("not-the-checkout"), Fake(Path("not-the-checkout")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "release_state", lambda **_: (None, None))
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    monkeypatch.setattr(flow, "api", lambda _, *flags: [[]] if flags else [])
    monkeypatch.setattr(flow, "check_main", lambda: None)
    monkeypatch.setattr(flow, "classify_head", lambda *_: {})
    monkeypatch.setattr(flow, "git", lambda *_: "base-tree")
    monkeypatch.setattr(flow, "cut_files_at", lambda _: {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n",
        "changelog.d/cut.md": "- Included.\n",
    } | lesson_files)
    _released(monkeypatch, flow, released)
    monkeypatch.setattr(flow, "post_json", lambda *_: pytest.fail("wrote to GitHub"))
    return flow


def test_preparation_stamps_lessons_that_differ_from_the_last_release(monkeypatch):
    released = _lesson_files(monkeypatch, {"stale": "1.2.0", "bare": None, "marked": "1.2.0", "same": "1.2.0"})
    # "stale" is finding 1: new text under the version that an earlier preparation wrote.
    current = {"stale": "1.2.3", "bare": None, "marked": "unreleased", "same": "1.2.0", "new": "1.2.0"}
    fixes = {"stale": "reworded", "bare": "reworded"}
    flow = _cut_at_prepare(monkeypatch, _lesson_files(monkeypatch, current, fixes),
                           released[release_flow.LESSON_PATHS[0]])
    trees = []

    class Written(Exception):
        pass

    def post_json(endpoint, payload):
        trees.append({row["path"]: row.get("content") for row in payload["tree"]})
        raise Written

    monkeypatch.setattr(flow, "post_json", post_json)
    with pytest.raises(Written):
        flow.prepare_cut()
    stamped = _lesson_files(monkeypatch, current | dict.fromkeys(["stale", "bare", "marked", "new"], "1.2.4"), fixes)
    actual = {path: trees[0][path] for path in release_flow.LESSON_PATHS}
    # A lesson without an `updated` line gets one directly under its id, so compare the parsed catalog.
    catalog, reference = release_flow.LESSON_PATHS
    assert tomllib.loads(actual[catalog]) == tomllib.loads(stamped[catalog])
    assert actual[reference] == stamped[reference]


@pytest.mark.parametrize("released", [None, "not toml ["], ids=["unreadable", "unparsable"])
def test_preparation_refuses_an_unreadable_release_catalog_before_writing(monkeypatch, released):
    flow = _cut_at_prepare(monkeypatch, _lesson_files(monkeypatch, {"edited": "1.2.0"}), released)
    with pytest.raises(release_flow.FlowError, match="cannot read the lesson catalog of release v1.2.3"):
        flow.prepare_cut()


@pytest.mark.parametrize("entry", [
    pytest.param('id = "edited"\nfix = """\nupdated = "x"\n"""\nupdated = "unreleased"\n', id="marker-line-in-text"),
    pytest.param('id = "edited"\nfix = """\n[[lessons]]\n"""\nupdated = "unreleased"\n', id="table-line-in-text"),
])
def test_preparation_refuses_a_lesson_it_cannot_stamp_before_writing(monkeypatch, entry):
    source = "[[lessons]]\n" + entry
    flow = _cut_at_prepare(monkeypatch, {release_flow.LESSON_PATHS[0]: source}, source)
    with pytest.raises(release_flow.FlowError, match="cannot stamp lesson edited"):
        flow.prepare_cut()


def test_every_packaged_lesson_can_be_stamped():
    """Any lesson can be in a release's set, so this fails in the feature PR when one cannot be stamped."""
    root = Path(__file__).resolve().parents[3]
    catalog, reference = release_flow.LESSON_PATHS
    files = {path: (root / path).read_text(encoding="utf-8") for path in (catalog, reference)}
    ids = {row["id"] for row in tomllib.loads(files[catalog])["lessons"]}
    stamped = release_flow.stamp_lessons(files, "999.0.0", ids)
    assert {row["updated"] for row in tomllib.loads(stamped[catalog])["lessons"]} == {"999.0.0"}
    assert stamped[reference].count("\n- Updated: 999.0.0\n") == len(ids)


def test_merged_cut_keeps_a_lesson_edited_after_preparation(monkeypatch, tmp_path):
    flow = release_flow.ReleaseFlow("1.2.4", tmp_path, Fake(tmp_path), lambda _: None)
    original = {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n",
        "changelog.d/cut.md": "- Included.\n",
    } | _lesson_files(monkeypatch, {"edited": "1.2.0"}, {"edited": "reworded"})
    prepared = {
        "peerhub/_version.py": '__version__ = "1.2.4"\n',
        "docs/STATUS.md": "## Current source: v1.2.4\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.4] - 2026-12-05\n\n- Included.\n\n## [1.2.3]\n\n- Old.\n",
    } | _lesson_files(monkeypatch, {"edited": "1.2.4"}, {"edited": "reworded"})
    later = {"edited": "1.2.0", "later": "unreleased"}
    main = original | _lesson_files(monkeypatch, later, {"edited": "reworded"})
    merged = prepared | _lesson_files(monkeypatch, later | {"edited": "1.2.4"}, {"edited": "reworded"})
    _released(monkeypatch, flow, _lesson_files(monkeypatch, {"edited": "1.2.0"})[release_flow.LESSON_PATHS[0]])
    trees = {"base": original, "pr": prepared, "main": main, "merged": merged}
    monkeypatch.setattr(flow, "cut_files_at", trees.__getitem__)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *_: None)

    def git(*args):
        if args[0] == "rev-list":
            return f"{args[-1]} " + {"pr": "base", "merged": "main"}[args[-1]]
        before, after = (trees[ref] for ref in args[4:6])
        return "\0".join(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))

    monkeypatch.setattr(flow, "git", git)
    flow.verify_cut_commit("merged", source="pr")
    trees["merged"] = merged | {path: original[path] for path in release_flow.LESSON_PATHS}
    with pytest.raises(release_flow.FlowError, match="conflicting edits"):
        flow.verify_cut_commit("merged", source="pr")


def test_release_transports_preserve_runner_contracts(monkeypatch):
    root = Path(".")
    raw = "café\r\n\0\n".encode("utf-8")

    def runner(cmd, *, cwd, timeout=None):
        assert cwd == root
        if cmd[0] == "gh":
            assert cmd == ["gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{REPO}/releases"]
            assert timeout == 60
            return subprocess.CompletedProcess(cmd, 0, b"[]")
        assert cmd[:3] == ["git", "show", "--end-of-options"]
        assert cmd[3] in {f"{SHA}^{{commit}}:{path}" for path in release_flow.CUT_PATHS}
        assert timeout is None
        return subprocess.CompletedProcess(cmd, 0, raw)

    flow = release_flow.ReleaseFlow(VERSION, root, runner, lambda _: None)
    flow.repo = REPO
    monkeypatch.setattr(flow, "git", lambda *_: "")
    assert flow.api("releases", "--method", "GET") == []
    assert flow.cut_files_at(SHA) == dict.fromkeys(release_flow.CUT_PATHS, raw.decode("utf-8"))


def test_cut_files_at_reads_git_tree_with_or_without_fragments(tmp_path):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, check=True, timeout=30).stdout

    git("init", "--quiet")
    files = {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n",
    }

    def commit(contents):
        for name, text in contents.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        git("add", "--", *contents)
        git("-c", "user.name=Release Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
            "commit", "--quiet", "-m", "Test tree")
        return git("rev-parse", "HEAD").decode().strip()

    base = commit(files)
    # Non-ASCII names require the NUL-delimited output to avoid Git path quoting.
    fragments = {"changelog.d/café.md": "- First.\n", "changelog.d/next.md": "- Second.\n"}
    head = commit(fragments)
    flow = release_flow.ReleaseFlow("1.2.4", tmp_path, release_flow.run, lambda _: None)
    assert flow.cut_files_at(base) == files
    assert flow.cut_files_at(head) == files | fragments
    lessons = dict.fromkeys(release_flow.LESSON_PATHS, "text\n")
    assert flow.cut_files_at(commit(lessons)) == files | fragments | lessons


def test_update_to_prepared_cut_fetches_the_original_pr_head(monkeypatch):
    root = Path(".")
    flow = release_flow.ReleaseFlow(VERSION, root, Fake(root), lambda _: None)
    calls = []
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    monkeypatch.setattr(flow, "fetch_main", lambda: None)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *_: None)
    monkeypatch.setattr(flow, "git", lambda *args: calls.append(args))
    monkeypatch.setattr(flow, "verify_cut_commit", lambda commit, *, source: calls.append(("verify", commit, source)))

    flow.update_to_prepared_cut({"number": 9, "merge_commit_sha": SHA, "head": {"sha": OTHER_SHA}})

    assert calls == [
        ("fetch", "--no-tags", "origin", "refs/pull/9/head"),
        ("verify", SHA, OTHER_SHA),
        ("merge", "--ff-only", SHA),
    ]


def test_release_checkout_requires_preparation_when_only_fragments_are_pending(monkeypatch):
    root = Path(".")
    flow = release_flow.ReleaseFlow("1.2.4", root, Fake(root), lambda _: None)
    monkeypatch.setattr(flow, "fetch_main", lambda: None)
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    answers = {("rev-parse", "HEAD"): SHA, ("remote", "get-url", "origin"): f"https://github.com/{REPO}.git"}
    monkeypatch.setattr(flow, "git", lambda *args: answers[args])
    monkeypatch.setattr(flow, "cut_files_at", lambda _: {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n",
        "changelog.d/pending.md": "- Pending.\n",
    })

    with pytest.raises(release_flow.UnpreparedCut, match="needs a release preparation PR"):
        flow.checkout()


def test_prepare_cut_deletes_fragments_in_the_release_tree(monkeypatch):
    flow = release_flow.ReleaseFlow("1.2.4", Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "release_state", lambda **_: (None, None))
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    monkeypatch.setattr(flow, "api", lambda _, *flags: [[]] if flags else [])
    monkeypatch.setattr(flow, "check_main", lambda: None)
    monkeypatch.setattr(flow, "classify_head", lambda *_: {})
    monkeypatch.setattr(flow, "git", lambda *_: "base-tree")
    monkeypatch.setattr(flow, "cut_files_at", lambda _: {
        "peerhub/_version.py": '__version__ = "1.2.3"\n',
        "docs/STATUS.md": "## Current source: v1.2.3\n",
        "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n",
        "changelog.d/cut.md": "- Included.\n",
    })
    pr = {"number": 9, "head": {"sha": OTHER_SHA}, "merged": True}
    monkeypatch.setattr(flow, "pr", lambda _: pr)
    monkeypatch.setattr(flow, "update_to_prepared_cut", lambda _: None)
    requests = {}

    def post(endpoint, payload):
        requests[endpoint] = payload
        return {"sha": OTHER_SHA} if endpoint.startswith("git/") else pr

    monkeypatch.setattr(flow, "post_json", post)
    flow.prepare_cut()
    entries = {entry["path"]: entry for entry in requests["git/trees"]["tree"]}
    assert entries["changelog.d/cut.md"] == {"path": "changelog.d/cut.md", "type": "blob", "mode": "100644", "sha": None}
    assert "- Included.\n" in entries["CHANGELOG.md"]["content"]
    assert set(requests) == {"git/trees", "git/commits", "git/refs", "pulls"}


def test_release_preparation_reuses_the_open_pr_after_interrupting(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    ref = f"refs/heads/rel/{VERSION}-prepare"
    pr = {"number": 9, "head": {"sha": OTHER_SHA}, "state": "open", "merged": False, "auto_merge": None}
    monkeypatch.setattr(Path, "is_file", lambda path: False)
    monkeypatch.setattr(flow, "release", lambda: None)
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    monkeypatch.setattr(flow, "api", lambda endpoint, *flags: (
        [[pr]] if endpoint.startswith("pulls?") else [{"ref": ref, "object": {"sha": OTHER_SHA}}]
    ))
    monkeypatch.setattr(flow, "post_json", lambda *args: pytest.fail("created a duplicate release PR or ref"))
    verified, merged = [], []
    monkeypatch.setattr(flow, "git", lambda *args: "")
    monkeypatch.setattr(flow, "verify_cut_commit", verified.append)
    monkeypatch.setattr(flow, "pr", lambda number: pr)
    monkeypatch.setattr(flow, "update_to_prepared_cut", merged.append)

    def gh(*args):
        assert args == ("pr", "merge", "9", "--auto", "--squash", "--match-head-commit", OTHER_SHA)
        pr.update(merged=True)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(flow, "gh", gh)
    flow.prepare_cut()
    assert verified == [OTHER_SHA]
    assert merged == [pr]


class Reached(Exception):
    pass


@pytest.mark.parametrize(("has_open", "branch_exists", "abandon", "outcome"), [
    (False, False, False, "--abandon-stale"),
    (False, False, True, "create"),
    (False, True, True, "still exists"),
    (False, True, True, "resume"),
    (True, True, False, "wait #9"),
])
def test_release_preparation_recuts_closed_pr_only_when_branch_is_gone(
        monkeypatch, has_open, branch_exists, abandon, outcome):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    ref = f"refs/heads/rel/{VERSION}-prepare"
    # List rows lack `merged`; the flow must read each PR to tell closed from merged.
    rows = [{"number": 8, "state": "closed"}] + ([{"number": 9, "state": "open"}] if has_open else [])
    full = {8: {"number": 8, "state": "closed", "merged": False},
            9: {"number": 9, "state": "open", "merged": False, "head": {"sha": OTHER_SHA}, "auto_merge": {"merge_method": "squash"}}}
    # The interrupted re-cut left the branch at a new commit; the still-exists case reuses the closed head.
    full[8]["head"] = {"sha": SHA if outcome == "resume" else OTHER_SHA}
    monkeypatch.setattr(flow, "release_state", lambda **_: (None, None))
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    monkeypatch.setattr(flow, "check_main", Mock(side_effect=Reached("create")))
    monkeypatch.setattr(flow, "git", lambda *_: "")
    if outcome == "resume":
        monkeypatch.setattr(flow, "verify_cut_commit", lambda *_: (_ for _ in ()).throw(Reached("resume")))
    else:
        monkeypatch.setattr(flow, "verify_cut_commit", lambda *_: None)
    monkeypatch.setattr(flow, "pr", full.__getitem__)
    monkeypatch.setattr(flow, "sleep", Mock(side_effect=Reached("wait #9")))
    monkeypatch.setattr(flow, "api", lambda endpoint, *flags: ([rows] if flags else rows) if endpoint.startswith("pulls?") else
                        ([{"ref": ref, "object": {"sha": OTHER_SHA}}] if branch_exists else []))
    expected = Reached if outcome in ("create", "wait #9", "resume") else release_flow.FlowError
    with pytest.raises(expected, match=outcome):
        flow.prepare_cut(abandon_stale=abandon)


def test_release_preparation_resumes_a_merged_pr_listed_as_closed(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    merged = {"number": 7, "state": "closed", "merged": True}
    monkeypatch.setattr(flow, "release_state", lambda **_: (None, None))
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    monkeypatch.setattr(flow, "api", lambda _, *flags: [[{"number": 7, "state": "closed"}]] if flags else [{"number": 7, "state": "closed"}])
    monkeypatch.setattr(flow, "pr", lambda _: merged)
    update = Mock()
    monkeypatch.setattr(flow, "update_to_prepared_cut", update)
    flow.prepare_cut()
    update.assert_called_once_with(merged)


def test_release_preparation_finds_merged_pr_on_second_page(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    rows = [[{"number": 8, "state": "closed"}], [{"number": 7, "state": "closed"}]]
    merged = {"number": 7, "state": "closed", "merged": True}
    monkeypatch.setattr(flow, "release_state", lambda **_: (None, None))
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    calls = []
    monkeypatch.setattr(flow, "api", lambda endpoint, *flags: calls.append((endpoint, flags)) or rows)
    monkeypatch.setattr(flow, "pr", lambda number: merged if number == 7 else {"number": number, "state": "closed", "merged": False})
    update = Mock()
    monkeypatch.setattr(flow, "update_to_prepared_cut", update)
    flow.prepare_cut()
    update.assert_called_once_with(merged)
    assert calls[0][1] == ("--paginate", "--slurp")


def mock_stale_files(flow, state):
    archive = MagicMock(spec=Path)
    archive.__truediv__.side_effect = (flow.state_path.parent / "archive").joinpath
    for name in ("state_path", "live_path", "evidence_dir"):
        original = getattr(flow, name)
        path = MagicMock(spec=Path, name=original.name)
        path.name = original.name
        path.__str__ = Mock(return_value=str(original))
        path.__truediv__.side_effect = original.joinpath
        setattr(flow, name, path)
    flow.state_path.is_file.return_value = True
    flow.state_path.read_bytes.return_value = json.dumps(asdict(state)).encode()
    flow.state_path.with_name.return_value = archive
    return archive


def test_prepare_cut_archives_stale_state_before_resuming_pr(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    archive = mock_stale_files(flow, release_flow.State(OTHER_SHA, RUN_ID))
    ancestry = Mock()
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", ancestry)
    write = Mock()
    monkeypatch.setattr(flow, "write_atomic", write)
    monkeypatch.setattr(flow, "release", lambda _: None)
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    pr = {"number": 9, "merged": True}
    monkeypatch.setattr(flow, "api", lambda _, *flags: [[pr]] if flags else [pr])
    monkeypatch.setattr(flow, "pr", lambda _: pr)

    def resume(row):
        write.assert_called_once_with(archive / flow.state_path.name, flow.state_path.read_bytes())
        flow.state_path.unlink.assert_called_once_with()
        assert row == pr

    update = Mock(side_effect=resume)
    monkeypatch.setattr(flow, "update_to_prepared_cut", update)
    flow.prepare_cut(abandon_stale=True)
    update.assert_called_once_with(pr)
    ancestry.assert_called_once_with(flow.root, SHA)


@pytest.mark.parametrize(("interrupt", "publish_first", "host_upgrade_case"), [
    pytest.param("create", False, None, id="create-False"),
    pytest.param("upload", False, None, id="upload-False"),
    pytest.param("dispatch", False, None, id="dispatch-False"),
    pytest.param("dry-run", False, None, id="dry-run-False"),
    pytest.param(None, False, None, id="None-False"),
    pytest.param(None, True, None, id="None-True"),
    pytest.param(None, True, "lag", id="host_upgrade_lag"),
    pytest.param(None, True, "pending", id="host_upgrade_pending"),
])
def test_run_resumes_and_publishes_by_id(monkeypatch, capsys, request, interrupt, publish_first, host_upgrade_case):
    remote = {}
    stored = {}
    actions = []
    receipt = b"canonical receipt"
    hosted_id = 51
    crashed = False
    checkout_head = SHA
    branch = "main"

    def construct(*args, **kwargs):
        flow = real_flow(*args, **kwargs)
        flow.head, flow.repo = checkout_head, REPO
        monkeypatch.setattr(flow, "git", git)
        flow.state_path = SimpleNamespace(
            is_file=lambda: bool(stored), read_bytes=lambda: json.dumps(stored).encode(),
        )
        monkeypatch.setattr(flow, "lock", nullcontext)
        for method in ("checkout", "check_publish_ancestry", "check_remote_tag",
                       "check_main_health_for_publish", "persist_receipt", "write_atomic", "retire_candidate_ref"):
            monkeypatch.setattr(flow, method, lambda *a: None)
        monkeypatch.setattr(flow, "notes", NOTES.decode)
        monkeypatch.setattr(flow, "prepared", lambda **kw: actions.append("prepare"))
        monkeypatch.setattr(flow, "select_ci", lambda _: release_flow.State(SHA, RUN_ID))
        monkeypatch.setattr(flow, "wait_for_ci", lambda state: 1)
        monkeypatch.setattr(flow, "state_ci_run", lambda _: {
            "status": "completed", "conclusion": "success", "run_attempt": 1,
        })
        monkeypatch.setattr(flow, "save_state", lambda state: stored.update(asdict(state)))
        monkeypatch.setattr(flow, "release", lambda rid=None: remote or None)
        monkeypatch.setattr(flow, "release_by_id", lambda rid: remote if rid == RELEASE_ID else pytest.fail(rid))
        monkeypatch.setattr(flow, "publication_receipt", lambda _: receipt)
        monkeypatch.setattr(flow, "api_bytes", asset_request)
        monkeypatch.setattr(flow, "upload_asset", upload)
        monkeypatch.setattr(flow, "api_request", release_request)
        monkeypatch.setattr(flow, "publish_runs", lambda *args: [{"id": hosted_id}] if "dispatch" in actions else [])
        monkeypatch.setattr(flow, "dispatch_workflow", dispatch)
        monkeypatch.setattr(flow, "wait_for_publish_run", wait)
        monkeypatch.setattr(flow, "verify_dry_run", lambda *args: None)
        monkeypatch.setattr(flow, "check_verified_draft", lambda *args: None)
        if host_upgrade_case is None:
            monkeypatch.setattr(flow, "upgrade_host", upgrade_host)
        return flow

    def git(*args):
        assert args == ("branch", "--show-current")
        return branch

    def release_request(endpoint, method, verb, *flags):
        nonlocal crashed
        if verb == "POST":
            assert endpoint == f"repos/{REPO}/releases"
            assert stored["create_sent"]
            actions.append("create")
            remote.update(draft(names=()), body=NOTES.decode())
            if interrupt == "create" and not crashed:
                crashed = True
                raise subprocess.TimeoutExpired("create", 1)
            return subprocess.CompletedProcess([], 0, f'HTTP/2.0 201 Created\n\n{{"id":{RELEASE_ID}}}'.encode())
        assert endpoint == f"repos/{REPO}/releases/{RELEASE_ID}" and verb == "PATCH"
        assert remote["draft"]
        actions.append("flip")
        remote["draft"] = False
        return subprocess.CompletedProcess([], 0, b"")

    def upload(rid, name):
        nonlocal crashed
        assert rid == RELEASE_ID
        if interrupt == "upload" and not crashed:
            crashed = True
            remote["assets"].append(dict(id=98, name=name, state="starter"))
            raise release_flow.FlowError("interrupted upload")
        actions.append("upload")
        remote["assets"].append(dict(id=99, name=name, state="uploaded"))

    def asset_request(endpoint, *flags):
        if flags == ("--method", "DELETE"):
            assert endpoint == "releases/assets/98" and remote["draft"]
            remote["assets"].pop()
            return b""
        assert endpoint == "releases/assets/99"
        return receipt

    def dispatch(workflow, ref, *inputs):
        nonlocal crashed
        assert (workflow, ref, *inputs) == (
            "publish.yml", "main", f"release_id={RELEASE_ID}", f"release_tag={TAG}", f"release_sha={SHA}",
        )
        actions.append("dispatch")
        if interrupt == "dispatch" and not crashed:
            crashed = True
            raise subprocess.TimeoutExpired("dispatch", 1)
        return hosted_id

    def wait(run_id, event, **kwargs):
        nonlocal crashed
        if event == "release":
            actions.append("pypi")
            return
        assert (run_id, event) == (hosted_id, "workflow_dispatch")
        assert stored["dry_run_id"] == hosted_id
        actions.append("dry-run")
        if interrupt == "dry-run" and not crashed:
            crashed = True
            raise KeyboardInterrupt

    def upgrade_host(*, released_head):
        assert released_head == SHA
        actions.append("host")
        if actions.count("host") == 1:
            raise release_flow.HostUpgradePending("host upgrade pending")

    real_flow = release_flow.ReleaseFlow
    monkeypatch.setattr(release_flow, "ReleaseFlow", construct)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *args: None)
    monkeypatch.setattr(release_flow.release_ci, "verify_remote_tag", lambda *args: None)
    args = ["run", "--version", VERSION]
    if host_upgrade_case is not None:
        host = request.getfixturevalue("fake_host_upgrade")
        if host_upgrade_case == "pending":
            host.lease.return_value = {**host.clear, "rows": [{"state": "active"}]}
            publish_args = [*args, "--publish", "--host-python", str(host.python)]
            resume = release_flow.format_shell_command(["python", "-m", "tools.release_flow", *publish_args])

            def run_pending():
                assert release_flow.main(publish_args, root=Path("."), runner=host.runner,
                                         sleep=host.sleep, clock=host.clock) == release_flow.HOST_UPGRADE_PENDING_EXIT
                assert remote["draft"] is False
                return capsys.readouterr().err.splitlines()

            lines = run_pending()
            start = lines.index(resume)
            assert lines[start - 1:start + 2] == [f"git switch --detach {SHA}", resume, "git switch -"]

            checkout_head = OTHER_SHA
            assert release_flow.main(publish_args, root=Path("."), runner=host.runner) == 1
            assert f"git switch --detach {SHA}" in capsys.readouterr().err

            checkout_head = SHA
            branch = ""
            lines = run_pending()
            assert resume in lines
            assert not any(line.startswith("git switch ") for line in lines)
            host.version.return_value = host.expected
            assert release_flow.main(publish_args, root=Path("."), runner=host.runner) == 0
            assert actions.count("flip") == 1
            return
        host.version.side_effect = [host.old, host.old, host.old, host.expected]
        host.pip.side_effect = [
            (1, b"Looking in indexes: https://example.invalid/simple\n",
             PIN_SUMMARY + b" (from versions: 0.0.1)\n" + PIN_MISSING),
            (1, b"", PIN_SUMMARY + b" (from versions: none)\n" + PIN_MISSING
             + b"\n\n[notice] A new release of pip is available: 26.0 -> 26.1\n"
             b"[notice] To update, run: python -m pip install --upgrade pip"),
            (0, b"", b""),
        ]

        def runner(*args, **kwargs):
            assert actions[-2:] == ["flip", "pypi"]
            return host.runner(*args, **kwargs)

        assert release_flow.main([*args, "--publish", "--host-python", str(host.python)], root=Path("."),
                                 runner=runner, sleep=host.sleep, clock=host.clock) == 0
        assert actions == ["prepare", "create", "upload", "dispatch", "dry-run", "flip", "pypi"]
        assert not remote["draft"]
        assert host.trace == ["version", "lease", "pip"] * 3 + ["version"]
        assert host.pip_timeouts == [300, 175, 165]
        assert host.sleeps == [5, 10]
        assert f"Host peerhub {VERSION} verified" in capsys.readouterr().out
        return
    if interrupt:
        assert release_flow.main(args, root=Path(".")) == 1
        assert "Next:" not in capsys.readouterr().err
    if not publish_first:
        assert release_flow.main(args, root=Path(".")) == 0
        assert remote["draft"]
        assert f"python -m tools.release_flow run --version {VERSION} --publish" in capsys.readouterr().out
    assert release_flow.main([*args, "--publish"], root=Path(".")) == release_flow.HOST_UPGRADE_PENDING_EXIT
    assert "host upgrade pending" in capsys.readouterr().err
    assert release_flow.main([*args, "--publish"], root=Path(".")) == 0
    assert not remote["draft"]
    assert all(actions.count(action) == 1 for action in ("create", "upload", "dispatch", "flip"))
    assert actions[-5:] == ["flip", "pypi", "host", "pypi", "host"]


@pytest.mark.parametrize("history_rewritten", [False, True])
def test_release_keeps_pinned_sha_when_main_advances(monkeypatch, history_rewritten):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    state = release_flow.State(SHA, RUN_ID)
    main = SHA

    def require_on_main(root, head):
        assert head == SHA
        if main == OTHER_SHA and history_rewritten:
            raise ValueError(f"Candidate {head} is not on the first-parent history of origin/main")

    def wait_for_ci(bound):
        nonlocal main
        assert bound is state
        main = OTHER_SHA
        return 1

    for name in ("checkout", "fetch_main", "check_checkout", "check_remote_tag", "write_atomic", "prepared"):
        monkeypatch.setattr(flow, name, Mock())
    flow.state_path = SimpleNamespace(is_file=lambda: False)
    monkeypatch.setattr(flow, "main_sha", lambda: main)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", require_on_main)
    monkeypatch.setattr(flow, "release", lambda: None)
    monkeypatch.setattr(flow, "select_ci", lambda _: state)
    monkeypatch.setattr(flow, "save_state", Mock())
    monkeypatch.setattr(flow, "wait_for_ci", wait_for_ci)
    monkeypatch.setattr(flow, "state_ci_run", lambda _: dict(run_attempt=1, status="completed", conclusion="success"))
    monkeypatch.setattr(flow, "notes", NOTES.decode)
    monkeypatch.setattr(flow, "create_draft", Mock(return_value=RELEASE_ID))
    monkeypatch.setattr(flow, "release_by_id", lambda _: dict(draft(), body=NOTES.decode()))
    monkeypatch.setattr(flow, "publish", Mock())
    if history_rewritten:
        with pytest.raises(ValueError, match=f"{SHA}.*origin/main"):
            flow.release_run(authorized=True)
        flow.create_draft.assert_not_called()
        flow.publish.assert_not_called()
    else:
        flow.release_run(authorized=True)
        flow.create_draft.assert_called_once()
        flow.publish.assert_called_once_with(state, authorized=True)
    assert flow.save_state.call_args_list[0].args == (state,)
    assert state.head == SHA and flow.head == SHA


@pytest.mark.parametrize(("scenario", "error"), [
    ("draft", None),
    ("deleted", None),
    ("published", "must be an unpublished draft"),
    ("third-target", "must be an unpublished draft"),
    ("missing-publication-status", "must be an unpublished draft"),
    ("pending-creation", "draft creation may be pending"),
    ("unrecorded-id", "does not match a recorded draft ID"),
    ("different-id", "multiple GitHub releases"),
    ("different-tag", "and tag 'v0.0.0'"),
    ("unreadable", "is unreadable"),
    ("delete-failed", "delete rejected"),
    ("still-visible", "still visible after deleting draft"),
])
def test_run_abandons_only_verified_stale_drafts(monkeypatch, capsys, scenario, error):
    root = Path(".")
    fake = Fake(root)
    if scenario != "deleted":
        fake.release = draft(
            target="c" * 40 if scenario == "third-target" else OTHER_SHA,
            is_draft=scenario != "published",
            tag="v0.0.0" if scenario == "different-tag" else TAG,
            release_id=RELEASE_ID + 1 if scenario == "different-id" else RELEASE_ID,
        )
        if scenario == "missing-publication-status":
            del fake.release["published_at"]
    if scenario == "unreadable":
        fake.hidden_id_reads = release_flow.DRAFT_READ_POLLS
    actions = []

    def runner(cmd, **kwargs):
        assert cmd[0] == "gh"
        if "DELETE" in cmd:
            assert cmd[-1] == f"repos/{REPO}/releases/{RELEASE_ID}"
            assert scenario in {"draft", "delete-failed", "still-visible"} and fake.release["draft"]
            assert [action for action in actions if action != "read"] == ["copy-state", "move-live", "move-evidence"]
            actions.append("delete")
            if scenario == "delete-failed":
                return subprocess.CompletedProcess(cmd, 1, b"", b"delete rejected")
            if scenario == "draft":
                fake.release = None
            return subprocess.CompletedProcess(cmd, 0, b"")
        if "POST" in cmd:
            assert cmd[-1] == f"repos/{REPO}/releases"
            assert f"target_commitish={SHA}" in cmd and fake.release is None
            assert "clear-state" in actions
            actions.append("create")
            fake.release = dict(draft(release_id=RELEASE_ID + 1), body=NOTES.decode())
            return subprocess.CompletedProcess(cmd, 0, b"HTTP/2 201 Created\n\n" + json.dumps(fake.release).encode())
        actions.append("read")
        return fake.api(cmd, **kwargs)

    flow = release_flow.ReleaseFlow(VERSION, root, runner, lambda _: None)
    flow.head, flow.repo = SHA, REPO
    old = release_flow.State(OTHER_SHA, RUN_ID, release_id=None if scenario == "unrecorded-id" else RELEASE_ID,
                             create_sent=scenario == "pending-creation")
    archive = mock_stale_files(flow, old)
    def write(path, raw):
        if path == archive / flow.state_path.name:
            assert raw == flow.state_path.read_bytes()
            actions.append("copy-state")

    flow.live_path.rename.side_effect = lambda _: actions.append("move-live")
    flow.evidence_dir.rename.side_effect = lambda _: actions.append("move-evidence")
    flow.state_path.unlink.side_effect = lambda: actions.append("clear-state")
    for name in ("checkout", "check_checkout", "check_remote_tag", "check_publish_ancestry",
                 "prepared", "save_state", "publish"):
        monkeypatch.setattr(flow, name, Mock())
    monkeypatch.setattr(flow, "write_atomic", write)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "notes", NOTES.decode)
    monkeypatch.setattr(flow, "state_ci_run", lambda _: job("ci-pass", "success") | {"run_attempt": 1})
    monkeypatch.setattr(flow, "wait_for_ci", lambda _: 1)
    selected = release_flow.State(SHA, RUN_ID + 1)
    select = Mock(return_value=selected)
    monkeypatch.setattr(flow, "select_ci", select)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *args: None)
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args: flow)

    args = ["run", "--version", VERSION]
    assert release_flow.main(args, runner=runner, root=root) == 1
    message = capsys.readouterr().err.splitlines()
    assert len(message) == 1
    recorded_id = "unrecorded" if old.release_id is None else str(old.release_id)
    assert all(word in message[0] for word in (
        OTHER_SHA, SHA, f"draft ID {recorded_id}", "--abandon-stale",
        f"state-{VERSION}.json", f"live-{VERSION}.json", f"evidence-{VERSION}",
    ))
    if scenario == "published":
        assert "If already published" in message[0]
        assert f"git switch --detach {OTHER_SHA}" in message[0]
        assert f"python -m tools.release_flow run --version {VERSION} --publish" in message[0]
        assert "git switch -`" in message[0]
    assert actions == []
    remote = fake.release
    paths = (flow.live_path, flow.evidence_dir)
    archived = ["copy-state", "move-live", "move-evidence"]
    result = release_flow.main([*args, "--abandon-stale"], runner=runner, root=root)
    if error:
        assert result == 1 and error in capsys.readouterr().err
        assert fake.release is remote
        if scenario in {"delete-failed", "still-visible"}:
            assert [action for action in actions if action != "read"] == [*archived, "delete"]
            for path in paths:
                path.rename.assert_called_once_with(archive / path.name)
        else:
            assert set(actions) <= {"read"}
            archive.mkdir.assert_not_called()
            for path in paths:
                path.rename.assert_not_called()
        select.assert_not_called()
        flow.state_path.unlink.assert_not_called()
    else:
        assert result == 0, capsys.readouterr().err
        assert [action for action in actions if action != "read"] == (
            [*archived, "delete", "clear-state", "create"] if scenario == "draft"
            else [*archived, "clear-state", "create"]
        )
        archive.mkdir.assert_called_once_with()
        for path in paths:
            path.rename.assert_called_once_with(archive / path.name)
        assert fake.release["target_commitish"] == SHA
        assert selected.release_id == RELEASE_ID + 1


def test_run_checks_main_before_release_discovery(monkeypatch):
    root = Path(".")
    flow = release_flow.ReleaseFlow(VERSION, root, Fake(root), lambda _: None)
    flow.head = SHA
    mock_stale_files(flow, release_flow.State(SHA, RUN_ID, release_id=RELEASE_ID))
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", Mock(side_effect=ValueError("off main")))
    with pytest.raises(ValueError, match="off main"):
        flow.release_run(authorized=False)


@pytest.mark.parametrize("alive", [False, True])
def test_release_lock_owner(tmp_path, monkeypatch, alive):
    flow = release_flow.ReleaseFlow(VERSION, tmp_path, Fake(tmp_path), lambda _: None)
    flow.lock_path.parent.mkdir(parents=True)
    flow.lock_path.write_text("1234\n", encoding="ascii")
    monkeypatch.setattr(release_flow.psutil, "pid_exists", lambda pid: alive)
    if alive:
        with pytest.raises(release_flow.FlowError, match="PID 1234 is running"), flow.lock():
            pytest.fail("lock stolen from active process")
    else:
        with flow.lock():
            assert flow.lock_path.read_text(encoding="ascii").strip() != "1234"
        assert not flow.lock_path.exists()


def test_write_variable_sends_large_values_as_a_request_file_and_prunes_old_records(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    sent = []

    def request(path, *flags):
        body = json.loads(Path(flags[flags.index("--input") + 1]).read_bytes())
        sent.append((path, flags[:2], body))
        return subprocess.CompletedProcess([], 0, b"", b"")

    monkeypatch.setattr(flow, "api_request", request)
    flow.repo = "owner/repo"
    big = {"x" * 40: {"blob": "y" * 40_000}}
    flow.write_variable("PEERHUB_RELEASE_PREPARED", big)
    path, method, body = sent[-1]
    assert path.endswith("/actions/variables/PEERHUB_RELEASE_PREPARED") and method == ("-X", "PATCH")
    assert json.loads(body["value"]) == big
    rows = {str(n) * 40: {"prepared_at": f"2026-12-0{n}"} for n in range(1, 8)}
    written = {}
    monkeypatch.setattr(flow, "read_variable", lambda name: dict(written or rows))
    monkeypatch.setattr(flow, "write_variable", lambda name, value: written.update(value) or written.clear() or written.update(value))
    from threading import Lock
    monkeypatch.setattr(flow, "prepared_lock", lambda: Lock())
    flow.update_prepared("a" * 40, {"version": VERSION, "prepared_at": "2026-12-09"})
    assert "a" * 40 in written and len(written) <= release_flow.PREPARED_KEEP + 1
    assert "1" * 40 not in written
