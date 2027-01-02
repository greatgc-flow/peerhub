"""R-cx-workspace-cwd: a Windows cx ask launches only when its sandbox is confirmed to start in the workspace."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.cli.app import main
from peerhub.extensions import monitor_system
from peerhub.extensions.adapters import cli_runtime, cx
from peerhub.extensions.adapters.process import SpawnFailure
from peerhub.extensions.adapters.registry import CX_SPEC
from peerhub.extensions.runtime_contract import PrespawnError

pytestmark = pytest.mark.real_cx_cwd
_SANDBOX_CWD = cx._sandbox_cwd
# S4: each action leads with a sandbox-readable folder approved for the material; grant-read only if local Users may read.
FOLDER = "use a workspace folder the Codex sandbox can read whose access is approved for this material"
UNREACHABLE_ACTION = (f"cx_workspace_unreachable: Next: {FOLDER}, or if local Users may read it: "
                      "peerhub sandbox grant-read WORKSPACE.")
UNVERIFIED_ACTION = f"cx_workspace_unverified: Next: retry the ask; if it repeats, {FOLDER}."
_CMD_ARGS = ["/u", "/d", "/c", "cd"]


@pytest.fixture
def system_cmd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    system = tmp_path / "Windows system directory"
    system.mkdir()
    shell = system / "cmd.exe"
    shell.touch()
    monkeypatch.setattr(cx, "_windows_system_directory", lambda: system)
    return shell


def _result(stdout: bytes, **fields: object) -> SimpleNamespace:
    values: dict[str, object] = dict(returncode=0, timed_out=False, drain_timed_out=False, tree_exited=True,
                                     aborted=False, stdout_eof=True, stderr_eof=True, stdout_truncated=False,
                                     output_truncated=False, output_exceeded=False)
    return SimpleNamespace(stdout=stdout, **{**values, **fields})


def _process(monkeypatch: pytest.MonkeyPatch, result: SimpleNamespace) -> Mock:
    process = Mock(return_value=Mock(wait=Mock(return_value=result)))
    monkeypatch.setattr(cx, "BoundedProcess", process)
    return process


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def test_sandbox_cwd_probe_runs_contained_cmd_in_the_asks_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system_cmd: Path,
) -> None:
    workspace = tmp_path / "Prüfung ü"
    workspace.mkdir()
    found = str(workspace)
    (workspace / "cmd.exe").touch()
    env = {"PATH": found, "ComSpec": str(workspace / "cmd.exe"), "SystemRoot": found}
    command = ["sandbox", "--", str(system_cmd), *_CMD_ARGS]
    process = _process(monkeypatch, _result(_utf16(found + "\r\n")))
    for writable, mode in ((False, "read-only"), (True, "workspace-write")):
        settings = ["-c", f"sandbox_mode='{mode}'", *command]
        assert cx._sandbox_cwd(["codex.cmd"], found, env, writable) == found  # non-ASCII via cmd /u
        assert process.call_args.args[0] == ["codex.cmd", *settings]
        assert process.call_args.kwargs["cwd"] == found
        process.return_value.start.assert_called_with(suspended=True, contain_tree=True)
        probe = Mock(return_value=_result(_utf16(found + "\u00a0\r\n")))  # the runtime's contained probe
        assert cx._sandbox_cwd(["codex.cmd"], found, env, writable, probe) == found + "\u00a0"  # taken verbatim
        assert probe.call_args.args == (["codex.cmd"], settings) and probe.call_args.kwargs["cwd"] == found


if sys.platform == "win32":
    def test_sandbox_cwd_runs_the_native_system_cmd(tmp_path: Path) -> None:
        system_cmd = monitor_system._windows_system_directory() / "cmd.exe"

        def probe(_base: list[str], args: list[str], *, cwd: str, timeout_s: float, **_kwargs: object):
            command = args[args.index("--") + 1:]
            assert command == [str(system_cmd), *_CMD_ARGS]
            result = subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=timeout_s, check=True)
            return _result(result.stdout)

        assert cx._sandbox_cwd(["codex"], str(tmp_path), dict(os.environ), False, probe) == str(tmp_path)


@pytest.mark.parametrize("failure", ["missing", "directory", "unavailable"])
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_sandbox_cwd_missing_system_cmd_refuses_before_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system_cmd: Path, failure: str, json_output: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fallback = workspace / "cmd.exe"
    fallback.touch()
    env = {"PATH": str(workspace), "ComSpec": str(fallback), "SystemRoot": str(workspace)}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(cli_runtime.registry, "resolve_binary", lambda _: [sys.executable])
    system_cmd.unlink()
    if failure == "directory":
        system_cmd.mkdir()
    if failure == "unavailable":
        system_cmd.touch()
        monkeypatch.setattr(cx, "_windows_system_directory", Mock(side_effect=OSError(f"query failed at {system_cmd}")))
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    process = _process(monkeypatch, _result(_utf16(f"{workspace}\r\n")))
    injected = Mock(return_value=_result(_utf16(f"{workspace}\r\n")))
    notes = []
    for probe in (None, injected):
        note = Mock()
        with pytest.raises(PrespawnError) as caught:
            CX_SPEC.workspace_preflight(base=["codex.cmd"], workspace=str(workspace), env=env,  # pyright: ignore[reportAttributeAccessIssue]
                                        writable=False, note=note, probe=probe)
        assert caught.value.reason == cx.WORKSPACE_UNVERIFIED
        notes.append(note)
    process.assert_not_called()
    injected.assert_not_called()

    provider = Mock(side_effect=AssertionError("cx must not launch"))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", provider)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)
    args = ["--db", str(tmp_path / "core.db"), "ask", "cx", "work", "--writable", "--workspace", str(workspace),
            "--stream", "s", "--request-id", "r"]
    assert main([*args, *(["--json"] if json_output else [])]) != 0
    captured = capsys.readouterr()
    if json_output:
        receipt = json.loads(captured.out)
        assert receipt["reason"] == cx.WORKSPACE_UNVERIFIED
        message = receipt["error"]["message"]
    else:
        receipt = captured.out + captured.err
        assert f"class={cx.WORKSPACE_UNVERIFIED}" in receipt
        message, _ = json.JSONDecoder().raw_decode(receipt.split(" reason=", 1)[1])
    assert "cx was not launched because the Windows system command interpreter is unavailable." in message
    assert str(tmp_path) not in message
    provider.assert_not_called()
    process.assert_not_called()
    for note in notes:
        note.assert_called_once_with("workspace_preflight", status="unverified", cause="system_cmd_unavailable")


_CWD = _utf16("C:\\x\r\n")


@pytest.mark.parametrize("result", [
    _result(b""), _result(b"\x00\xd8"), _result(b"C:\\x\r"),  # empty; strict UTF-16LE errors (lone surrogate, odd)
    _result(_utf16("a\r\nb\r\n")), _result(_utf16("relative\r\n")), _result(_utf16("Access is denied.\r\n")),
    _result(_utf16("C:\\x")), _result(_utf16("C:\\x\n")), _result(_utf16("C:\\x\r\n\r\n")),  # one CRLF record only
    _result(_CWD, returncode=1), _result(_CWD, timed_out=True), _result(_CWD, tree_exited=False),
    _result(_CWD, stdout_truncated=True), _result(_CWD, stdout_eof=False), _result(_CWD, stderr_eof=False),
    _result(_CWD, aborted=True),
], ids=["empty", "lone-surrogate", "odd-length", "two-lines", "relative", "message", "no-crlf", "lf", "blank-record",
        "exit-1", "timeout", "tree-alive", "truncated", "stdout-open", "stderr-open", "aborted"])
def test_sandbox_cwd_without_a_complete_answer_is_none(
    monkeypatch: pytest.MonkeyPatch, result: SimpleNamespace, system_cmd: Path,
) -> None:
    _process(monkeypatch, result)
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False) is None


def _preflight(workspace: Path) -> None:
    CX_SPEC.workspace_preflight(base=["codex.cmd"], workspace=str(workspace), env={},  # pyright: ignore[reportAttributeAccessIssue]
                                writable=False, note=Mock())


def test_preflight_needs_the_same_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system_cmd: Path) -> None:
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    workspace = tmp_path / "a long workspace path" / "with spaces in every part"
    other = tmp_path / "pwsh"
    workspace.mkdir(parents=True)
    other.mkdir()
    monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: str(other))
    with pytest.raises(PrespawnError) as caught:
        _preflight(workspace)
    assert caught.value.reason == cx.WORKSPACE_UNREACHABLE
    assert str(caught.value).startswith(UNREACHABLE_ACTION)  # receipt wording: test_compact_ask
    if sys.platform == "win32":  # S3: a sibling whose name only adds U+00A0 is another directory
        sibling = Path(str(workspace) + " ")
        sibling.mkdir()
        _process(monkeypatch, _result(_utf16(f"{sibling}\r\n")))
        monkeypatch.setattr(cx, "_sandbox_cwd", _SANDBOX_CWD)
        with pytest.raises(PrespawnError) as caught:
            _preflight(workspace)
        assert caught.value.reason == cx.WORKSPACE_UNREACHABLE
    same = [str(workspace), str(workspace) + "/.", str(tmp_path / "a long workspace path" / ".." /
                                                    "a long workspace path" / "with spaces in every part")]
    if sys.platform == "win32":
        import _winapi
        junction = tmp_path / "junction"
        _winapi.CreateJunction(str(workspace), str(junction))
        same += [str(workspace).upper(), str(junction)]  # cmd prints a junction path unresolved
    for observed in same:
        monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args, observed=observed: observed)
        _preflight(workspace)
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(cx, "_sandbox_cwd", Mock(side_effect=AssertionError("POSIX has no Windows sandbox probe")))
    _preflight(workspace)


@pytest.mark.parametrize("outcome", ["none", "spawn-failure", "tree-alive", "stdout-open", "missing-directory"])
def test_preflight_refuses_an_unverified_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str, system_cmd: Path,
) -> None:
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    if outcome == "spawn-failure":
        process = Mock(return_value=Mock(start=Mock(side_effect=SpawnFailure("cannot spawn"))))
        monkeypatch.setattr(cx, "BoundedProcess", process)
    elif outcome in ("tree-alive", "stdout-open"):  # a matching cwd from a live tree or an open pipe is no evidence
        _process(monkeypatch, _result(_utf16(f"{tmp_path}\r\n"), **{"tree_exited" if outcome == "tree-alive"
                                                                    else "stdout_eof": False}))
    else:
        missing = str(tmp_path / "gone")
        monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: None if outcome == "none" else missing)
    with pytest.raises(PrespawnError) as caught:
        _preflight(tmp_path)
    assert caught.value.reason == cx.WORKSPACE_UNVERIFIED and str(caught.value).startswith(UNVERIFIED_ACTION)


@pytest.mark.parametrize("observed, reason", [("other", cx.WORKSPACE_UNREACHABLE), (None, cx.WORKSPACE_UNVERIFIED)])
def test_refusal_stops_the_ask_before_cx_starts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                observed: str | None, reason: str) -> None:
    """The live probe saw cx answer from the pwsh install folder; fresh and resumed asks must refuse instead."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (tmp_path / "other").mkdir()
    marker = tmp_path / "launched"
    fake = [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: observed and str(tmp_path / observed))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", Mock(side_effect=AssertionError("cx must not launch")))
    for writable in (False, True):
        for resume in (False, True):
            target = cli_runtime.CliRuntimeTarget(CX_SPEC.kind, workspace, command=fake, writable=writable)
            if resume:
                target.resume_session("session", vendor_session_id="vendor-session")
            record = SimpleNamespace(record_id="r", body="hello", metadata={}, stream_id="")
            with pytest.raises(PrespawnError) as caught:
                list(target.deliver("session" if resume else target.create_session(), record, []))
            assert caught.value.reason == reason, (writable, resume)
    assert not marker.exists()


def _load(monkeypatch: pytest.MonkeyPatch, factor: float) -> None:
    monkeypatch.setattr(cx, "probe_timeout_factor", lambda: factor)


def test_probe_timeout_scales_with_load(monkeypatch: pytest.MonkeyPatch, system_cmd: Path) -> None:
    """#1247: a busy host gets a longer probe timeout than the fixed 15 s."""
    process = _process(monkeypatch, _result(_utf16("C:\\ws\r\n")))
    for factor, seconds in ((1.0, 15), (2.0, 30)):
        _load(monkeypatch, factor)
        assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False) == "C:\\ws"
        assert process.call_args.kwargs["timeout_s"] == seconds


def test_probe_timeout_retries_once_then_succeeds(monkeypatch: pytest.MonkeyPatch, system_cmd: Path) -> None:
    _load(monkeypatch, 1.0)
    waits = [_result(b"", timed_out=True, returncode=None), _result(_utf16("C:\\ws\r\n"))]
    process = Mock(return_value=Mock(wait=Mock(side_effect=waits)))
    monkeypatch.setattr(cx, "BoundedProcess", process)
    cause: list[str] = []
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False, None, cause) == "C:\\ws" and not cause
    assert process.call_count == 2


def test_probe_timeout_twice_records_cause_and_stops(monkeypatch: pytest.MonkeyPatch, system_cmd: Path) -> None:
    _load(monkeypatch, 2.0)
    process = _process(monkeypatch, _result(b"", timed_out=True, returncode=None))
    cause: list[str] = []
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False, None, cause) is None
    assert process.call_count == 2 and cause == ["timeout_after_30s_after_retry"]


@pytest.mark.parametrize("result, expected", [
    (_result(_CWD, returncode=1), "exit_code_1"), (_result(_CWD, stdout_eof=False), "incomplete_capture"),
    (_result(_CWD, timed_out=True, tree_exited=False), "timeout_tree_alive"), (_result(_CWD, aborted=True), "aborted"), (_result(_CWD, aborted=True, timed_out=True), "aborted"),
    (_result(b"\x00\xd8"), "undecodable_output"), (_result(_utf16("relative\r\n")), "unexpected_output")])
def test_other_failures_are_final_and_named(
    monkeypatch: pytest.MonkeyPatch, result: SimpleNamespace, expected: str, system_cmd: Path,
) -> None:
    _load(monkeypatch, 1.0)
    process = _process(monkeypatch, result)
    cause: list[str] = []
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False, None, cause) is None
    assert process.call_count == 1 and cause == [expected]  # no retry: only a clean timeout is retried


def test_unverified_refusal_names_the_cause(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system_cmd: Path) -> None:
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    _load(monkeypatch, 1.0)
    _process(monkeypatch, _result(b"", timed_out=True, returncode=None))
    note = Mock()
    with pytest.raises(PrespawnError) as caught:
        CX_SPEC.workspace_preflight(base=["codex.cmd"], workspace=str(tmp_path), env={},  # pyright: ignore[reportAttributeAccessIssue]
                                    writable=False, note=note)
    assert caught.value.reason == cx.WORKSPACE_UNVERIFIED
    assert "(cause: timeout_after_15s_after_retry)" in str(caught.value)
    assert note.call_args.kwargs["cause"] == "timeout_after_15s_after_retry"
