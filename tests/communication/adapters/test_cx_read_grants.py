"""Read grants through the public PeerHub CLI, without live providers or ACL writes."""
from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from peerhub.cli import sandbox_cmd
from peerhub.cli.app import main
from peerhub.extensions.adapters.cx import CxSpec


@pytest.mark.parametrize("extra", [False, True], ids=["without-extra-root", "with-extra-root"])
def test_read_only_cx_ask_accepts_an_extra_root(extra, capsys) -> None:
    workspace = Path(__file__).resolve().parent
    unused_db = Path(os.environ["PEERHUB_CONFIG_HOME"]) / "unused.db"
    args = ["--db", str(unused_db), "ask", "cx", "review this", "-p", "cx.standard", "--class", "review",
            "--workspace", str(workspace), "--dry-run", "--json"]
    if extra:
        args += ["--add-dir", str(workspace.parent)]

    rc = main(args)
    output = capsys.readouterr().out
    assert rc == 0, output
    assert not unused_db.exists()


@pytest.mark.parametrize("session", [None, "prior"], ids=["fresh", "resume"])
def test_extra_read_only_input_never_reaches_codex_as_a_writable_root(session) -> None:
    root = str(Path(__file__).resolve().parent)
    spec = CxSpec()
    plain = spec.argv(None, None, "review this", vendor_session_id=session)
    added = spec.argv(None, None, "review this", vendor_session_id=session, add_dirs=(root,))
    assert added == plain
    if session is None:
        assert spec.enforces_read_only(added)
    else:
        assert "sandbox_mode='read-only'" in added


def mock_windows_acl(monkeypatch):
    """Exercise Windows path validation and command construction without native ACL calls."""
    calls: list[list[str]] = []

    class LocalPath(PureWindowsPath):
        def lstat(self):
            if self.name == "replaced-parent":
                raise NotADirectoryError(str(self))
            mode = stat.S_IFREG if self.name == "file.txt" else stat.S_IFDIR
            return SimpleNamespace(st_mode=mode)

    def system_directory(buffer, _size):
        buffer.value = r"C:\Windows\System32"
        return len(buffer.value)

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    kernel = SimpleNamespace(GetDriveTypeW=lambda _anchor: 3, GetSystemDirectoryW=system_directory)
    monkeypatch.setattr(sandbox_cmd, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(sandbox_cmd, "Path", LocalPath)
    monkeypatch.setattr(sandbox_cmd.ctypes, "WinDLL", lambda *_args, **_kwargs: kernel, raising=False)
    monkeypatch.setattr(sandbox_cmd, "socket", SimpleNamespace(gethostname=lambda: "test-host"))
    monkeypatch.setattr(sandbox_cmd, "subprocess", SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL))
    return calls


@pytest.mark.parametrize("valid", [True, False], ids=["directory", "file-control"])
def test_sandbox_grant_read_applies_and_records_only_rx(valid, capsys, monkeypatch) -> None:
    directory = r"C:\tools\interpreter"
    file = r"C:\tools\file.txt"
    calls = mock_windows_acl(monkeypatch)
    rc = main(["sandbox", "grant-read", directory if valid else file, "--json"])
    output = capsys.readouterr()
    if not valid:
        assert rc == 2
        assert calls == []
        return

    grants = [r"test-host\CodexSandboxUsers:(OI)(CI)(RX)", "*S-1-5-32-545:(OI)(CI)(RX)"]
    assert rc == 0, output.err
    [argv] = calls
    assert argv == [r"C:\Windows\System32\icacls.exe", directory, "/L", "/grant", *grants]
    assert json.loads(output.out) == {"status": "granted", "directory": directory, "grants": grants}
