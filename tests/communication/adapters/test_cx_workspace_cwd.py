"""R-cx-workspace-cwd: a cx ask whose Windows sandbox cannot enter the workspace fails closed before launch."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.extensions.adapters import cli_runtime, cx
from peerhub.extensions.adapters.registry import CX_SPEC
from peerhub.extensions.runtime_contract import PrespawnError

pytestmark = pytest.mark.real_cx_cwd


def _process(monkeypatch: pytest.MonkeyPatch, stdout: bytes, returncode: int = 0) -> Mock:
    result = SimpleNamespace(returncode=returncode, timed_out=False, drain_timed_out=False, stdout=stdout)
    process = Mock(return_value=Mock(wait=Mock(return_value=result)))
    monkeypatch.setattr(cx, "BoundedProcess", process)
    return process


def test_sandbox_cwd_probe_runs_cmd_in_the_asks_sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    process = _process(monkeypatch, b"C:\\Program Files\\PowerShell\\7\r\n")
    for writable, mode in ((False, "read-only"), (True, "workspace-write")):
        assert cx._sandbox_cwd(["codex.cmd"], str(tmp_path), {}, writable) == "C:\\Program Files\\PowerShell\\7"
        assert process.call_args.args[0] == ["codex.cmd", "-c", f"sandbox_mode='{mode}'", "sandbox", "--",
                                             "cmd.exe", "/d", "/c", "cd"]
        assert process.call_args.kwargs["cwd"] == str(tmp_path)
    for stdout, code in ((b"", 0), (b"Access is denied.\r\n", 0), (str(tmp_path).encode(), 1), (b"a\r\nb\r\n", 0)):
        _process(monkeypatch, stdout, code)
        assert cx._sandbox_cwd(["codex.cmd"], str(tmp_path), {}, False) is None, stdout  # no answer


def test_preflight_refuses_a_mismatch_and_passes_the_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    note = Mock()
    run = {"base": ["codex.cmd"], "workspace": str(tmp_path), "env": {}, "writable": False, "note": note}
    monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: str(tmp_path.parent / "pwsh"))
    with pytest.raises(PrespawnError, match="^cx_workspace_unreachable: .*Next: run `peerhub sandbox grant-read") as caught:
        CX_SPEC.workspace_preflight(**run)  # pyright: ignore[reportAttributeAccessIssue]
    assert caught.value.reason == cx.WORKSPACE_UNREACHABLE
    spellings = (str(tmp_path).upper(), str(tmp_path) + "\\") if os.name == "nt" else ()  # cmd's spellings
    for observed in (str(tmp_path), str(tmp_path) + "/.", *spellings):
        monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args, observed=observed: observed)
        CX_SPEC.workspace_preflight(**run)  # pyright: ignore[reportAttributeAccessIssue]
    assert not note.called
    monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: None)
    CX_SPEC.workspace_preflight(**run)  # pyright: ignore[reportAttributeAccessIssue]
    note.assert_called_once_with("workspace_preflight", status="indeterminate")
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(cx, "_sandbox_cwd", Mock(side_effect=AssertionError("POSIX has no Windows sandbox probe")))
    CX_SPEC.workspace_preflight(**run)  # pyright: ignore[reportAttributeAccessIssue]


def test_mismatch_fails_the_ask_before_cx_starts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The live probe saw cx answer from the pwsh install folder; the ask must refuse instead of replying."""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    marker = tmp_path / "launched"
    fake = [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cx, "_sandbox_cwd", lambda *args: str(tmp_path / "pwsh"))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", Mock(side_effect=AssertionError("cx must not launch")))
    for writable in (False, True):
        target = cli_runtime.CliRuntimeTarget(CX_SPEC.kind, workspace, command=fake, writable=writable)
        record = SimpleNamespace(record_id="r", body="hello", metadata={}, stream_id="")
        with pytest.raises(PrespawnError, match="cx_workspace_unreachable") as caught:
            list(target.deliver(target.create_session(), record, []))
        assert caught.value.reason == cx.WORKSPACE_UNREACHABLE
    assert not marker.exists()
