"""R-cx-workspace-cwd: a Windows cx ask launches only when its sandbox is confirmed to start in the workspace."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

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
_ARGS = ["-c", "sandbox_mode='read-only'", "sandbox", "--", "cmd.exe", "/u", "/d", "/c", "cd"]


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


def test_sandbox_cwd_probe_runs_contained_cmd_in_the_asks_sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    found = str(tmp_path / "Prüfung ü")
    process = _process(monkeypatch, _result(_utf16(found + "\r\n")))
    for writable, mode in ((False, "read-only"), (True, "workspace-write")):
        assert cx._sandbox_cwd(["codex.cmd"], str(tmp_path), {}, writable) == found  # non-ASCII via cmd /u
        assert process.call_args.args[0] == ["codex.cmd", *_ARGS[:1], f"sandbox_mode='{mode}'", *_ARGS[2:]]
        assert process.call_args.kwargs["cwd"] == str(tmp_path)
        process.return_value.start.assert_called_with(suspended=True, contain_tree=True)
    probe = Mock(return_value=_result(_utf16(found + "\u00a0\r\n")))  # the runtime's contained read-only probe
    assert cx._sandbox_cwd(["codex.cmd"], str(tmp_path), {}, False, probe) == found + "\u00a0"  # taken verbatim
    assert probe.call_args.args == (["codex.cmd"], _ARGS) and probe.call_args.kwargs["cwd"] == str(tmp_path)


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
def test_sandbox_cwd_without_a_complete_answer_is_none(monkeypatch: pytest.MonkeyPatch, result: SimpleNamespace) -> None:
    _process(monkeypatch, result)
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False) is None


def _preflight(workspace: Path) -> None:
    CX_SPEC.workspace_preflight(base=["codex.cmd"], workspace=str(workspace), env={},  # pyright: ignore[reportAttributeAccessIssue]
                                writable=False, note=Mock())


def test_preflight_needs_the_same_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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
def test_preflight_refuses_an_unverified_cwd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str) -> None:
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


def test_probe_timeout_scales_with_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1247: a busy host gets a longer probe timeout than the fixed 15 s."""
    process = _process(monkeypatch, _result(_utf16("C:\\ws\r\n")))
    for factor, seconds in ((1.0, 15), (2.0, 30)):
        _load(monkeypatch, factor)
        assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False) == "C:\\ws"
        assert process.call_args.kwargs["timeout_s"] == seconds


def test_probe_timeout_retries_once_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    _load(monkeypatch, 1.0)
    waits = [_result(b"", timed_out=True, returncode=None), _result(_utf16("C:\\ws\r\n"))]
    process = Mock(return_value=Mock(wait=Mock(side_effect=waits)))
    monkeypatch.setattr(cx, "BoundedProcess", process)
    cause: list[str] = []
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False, None, cause) == "C:\\ws" and not cause
    assert process.call_count == 2


def test_probe_timeout_twice_records_cause_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    _load(monkeypatch, 2.0)
    process = _process(monkeypatch, _result(b"", timed_out=True, returncode=None))
    cause: list[str] = []
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False, None, cause) is None
    assert process.call_count == 2 and cause == ["timeout_after_30s_after_retry"]


@pytest.mark.parametrize("result, expected", [
    (_result(_CWD, returncode=1), "exit_code_1"), (_result(_CWD, stdout_eof=False), "incomplete_capture"),
    (_result(_CWD, timed_out=True, tree_exited=False), "timeout_tree_alive"), (_result(_CWD, aborted=True), "aborted"), (_result(_CWD, aborted=True, timed_out=True), "aborted"),
    (_result(b"\x00\xd8"), "undecodable_output"), (_result(_utf16("relative\r\n")), "unexpected_output")])
def test_other_failures_are_final_and_named(monkeypatch: pytest.MonkeyPatch, result: SimpleNamespace, expected: str) -> None:
    _load(monkeypatch, 1.0)
    process = _process(monkeypatch, result)
    cause: list[str] = []
    assert cx._sandbox_cwd(["codex.cmd"], "C:\\ws", {}, False, None, cause) is None
    assert process.call_count == 1 and cause == [expected]  # no retry: only a clean timeout is retried


def test_unverified_refusal_names_the_cause(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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
