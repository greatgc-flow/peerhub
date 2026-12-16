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
_ARGS = ["-c", "sandbox_mode='read-only'", "sandbox", "--", "cmd.exe", "/u", "/d", "/c", "cd"]


def _result(stdout: bytes, **fields: object) -> SimpleNamespace:
    values: dict[str, object] = dict(returncode=0, timed_out=False, drain_timed_out=False, tree_exited=True,
                                     stdout_truncated=False, output_truncated=False)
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
    probe = Mock(return_value=_result(_utf16(found)))  # the runtime's contained read-only probe, when given
    assert cx._sandbox_cwd(["codex.cmd"], str(tmp_path), {}, False, probe) == found
    assert probe.call_args.args == (["codex.cmd"], _ARGS) and probe.call_args.kwargs["cwd"] == str(tmp_path)


@pytest.mark.parametrize("result", [
    _result(b""), _result(b"\x00\xd8"), _result(b"C:\\x\r"),  # empty; strict UTF-16LE errors (lone surrogate, odd)
    _result(_utf16("a\r\nb\r\n")), _result(_utf16("relative")), _result(_utf16("Access is denied.")),
    _result(_utf16("C:\\x"), returncode=1), _result(_utf16("C:\\x"), timed_out=True),
    _result(_utf16("C:\\x"), tree_exited=False), _result(_utf16("C:\\x"), stdout_truncated=True),
], ids=["empty", "lone-surrogate", "odd-length", "two-lines", "relative", "message", "exit-1", "timeout", "tree-alive", "truncated"])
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
    message = str(caught.value)
    assert caught.value.reason == cx.WORKSPACE_UNREACHABLE and message.startswith("cx_workspace_unreachable: ")
    # S4: the action leads with moving the workspace; grant-read is conditional and names a placeholder only.
    action = message.split("Next: ", 1)[1]
    assert action.startswith("move the workspace to a folder with a normal inherited ACL, or, if local Users may "
                             "read that tree, run `peerhub sandbox grant-read WORKSPACE`")
    assert message.index("Next: ") < message.index(str(workspace))  # the action is not cut after a long path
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


@pytest.mark.parametrize("outcome", ["none", "spawn-failure", "tree-alive", "missing-directory"])
def test_preflight_refuses_an_unverified_cwd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str) -> None:
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    if outcome == "spawn-failure":
        process = Mock(return_value=Mock(start=Mock(side_effect=SpawnFailure("cannot spawn"))))
        monkeypatch.setattr(cx, "BoundedProcess", process)
    elif outcome == "tree-alive":  # S2: a matching cwd from a tree not confirmed exited is no evidence
        _process(monkeypatch, _result(_utf16(str(tmp_path)), tree_exited=False))
    else:
        missing = str(tmp_path / "gone")
        monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: None if outcome == "none" else missing)
    with pytest.raises(PrespawnError, match="^cx_workspace_unverified: .*Next: retry the ask") as caught:
        _preflight(tmp_path)
    assert caught.value.reason == cx.WORKSPACE_UNVERIFIED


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
