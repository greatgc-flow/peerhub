"""Read grants through the public PeerHub CLI, without live providers or ACL writes."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL command")
@pytest.mark.parametrize("valid", [True, False], ids=["directory", "file-control"])
def test_sandbox_grant_read_applies_and_records_only_rx(valid, capsys, monkeypatch) -> None:
    file = Path(__file__).resolve()
    directory = file.parent
    calls: list[list[str]] = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(socket, "gethostname", lambda: "test-host")
    monkeypatch.setattr(subprocess, "run", run)
    try:
        rc = main(["sandbox", "grant-read", str(directory if valid else file), "--json"])
    except SystemExit as exc:
        rc = exc.code
    output = capsys.readouterr()
    if not valid:
        assert rc == 2
        assert calls == []
        return

    grants = [r"test-host\CodexSandboxUsers:(OI)(CI)(RX)", "*S-1-5-32-545:(OI)(CI)(RX)"]
    assert rc == 0, output.err
    [argv] = calls
    assert Path(argv[0]).is_absolute() and Path(argv[0]).name.lower() == "icacls.exe"
    assert argv[1:] == [str(directory), "/L", "/grant", *grants]
    assert json.loads(output.out) == {"status": "granted", "directory": str(directory), "grants": grants}
