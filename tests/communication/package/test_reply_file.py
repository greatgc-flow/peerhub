"""The --response-out file: a failed write names its reason, and a short Windows lock is waited out."""
from __future__ import annotations

import errno
import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import ask_cmd
from peerhub.cli.app import main
from peerhub.extensions import ask as ask_module
from peerhub.extensions.runtime_contract import reply_evidence


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = dict(status="delivered", certainty="TERMINAL", record_id="ask", requested_record_id="ask",
                  response="peer reply", **reply_evidence(terminal=True, answer_loss=False))
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: stored.copy())


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(ask_cmd.time, "sleep", slept.append)
    return slept


def _ask(out: Path, *flags: str) -> int:
    return main(["--db", "unused.db", "ask", "cx", "brief", "--response-out", str(out), *flags])


def _failing_replace(monkeypatch: pytest.MonkeyPatch, error: Callable[[], OSError], times: int = 1000) -> list[int]:
    calls: list[int] = []
    replace = Path.replace

    def fake(self: Path, target: Path) -> Path:
        calls.append(1)
        if len(calls) <= times:
            raise error()
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fake)
    return calls


def _locked(winerror: int) -> OSError:
    error = PermissionError(errno.EACCES, "held by\nanother process")
    setattr(error, "winerror", winerror)  # POSIX has no such field; the CLI reads it where it exists
    return error


@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--verbose"], ["--json"], ["--final-only"]])
def test_failed_write_names_the_system_reason(flags, delivered, tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    _failing_replace(monkeypatch, lambda: OSError(errno.ENOSPC, "No space\nleft", str(tmp_path / "secret-name")))
    assert _ask(out, *flags) == 1
    printed = capsys.readouterr().out
    if "--json" in flags or "--final-only" in flags:
        assert json.loads(printed)["reason"] == "ENOSPC: No space left"
    else:
        assert ' reason="ENOSPC: No space left" ' in printed
    assert list(tmp_path.iterdir()) == []


def test_folder_removed_during_the_ask_fails_at_once_with_its_reason(waits, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "gone"
    folder.mkdir()

    def remove_folder_then_deliver(*args: Any, **kwargs: Any) -> dict[str, Any]:
        folder.rmdir()
        return dict(status="delivered", certainty="TERMINAL", record_id="ask", requested_record_id="ask",
                    response="peer reply", **reply_evidence(terminal=True, answer_loss=False))

    monkeypatch.setattr(ask_module, "ask", remove_folder_then_deliver)
    assert _ask(folder / "reply.txt", "--json") == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["cause"] == "write_error" and payload["reason"].startswith(("ENOENT: ", "WinError 3: "))
    assert waits == []


@pytest.mark.parametrize("winerror", [5, 32])
def test_short_lock_on_replace_is_waited_out(winerror, delivered, waits, tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    calls = _failing_replace(monkeypatch, lambda: _locked(winerror), times=2)
    assert _ask(out, "--json") == 0
    assert "reason" not in json.loads(capsys.readouterr().out)
    assert len(calls) == 3 and len(waits) == 2
    assert out.read_text() == "peer reply" and list(tmp_path.iterdir()) == [out]


def test_lasting_lock_fails_within_two_seconds_and_keeps_the_earlier_file(delivered, waits, tmp_path,
                                                                          monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    out.write_text("previous reply")
    _failing_replace(monkeypatch, lambda: _locked(32))
    assert _ask(out, "--json") == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "WinError 32: held by another process"
    assert 1.0 <= sum(waits) <= 2.0
    assert out.read_text() == "previous reply" and list(tmp_path.iterdir()) == [out]


def test_temporary_file_that_cannot_be_removed_does_not_hide_the_reason(delivered, waits, tmp_path,
                                                                        monkeypatch, capsys):
    _failing_replace(monkeypatch, lambda: _locked(32))

    def refused_unlink(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(errno.EACCES, "cannot remove")

    monkeypatch.setattr(Path, "unlink", refused_unlink)
    assert _ask(tmp_path / "reply.txt", "--json") == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "WinError 32: held by another process"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing flags")
@pytest.mark.parametrize("held", ["target", "temporary"])
def test_real_windows_lock_is_waited_out(held, delivered, tmp_path, monkeypatch, capsys):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    out = tmp_path / "reply.txt"
    out.write_text("previous reply")
    timers: list[threading.Timer] = []
    replace = Path.replace

    def hold_then_replace(self: Path, target: Path) -> Path:
        if not timers:
            # Read access that shares reading and writing but not deletion, as a scanner may open a fresh file.
            handle = kernel.CreateFileW(str(out if held == "target" else self), 0x80000000, 0x3, None, 3, 0x80, None)
            assert handle != wintypes.HANDLE(-1).value
            timers.append(threading.Timer(0.2, kernel.CloseHandle, [handle]))
            timers[0].start()
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", hold_then_replace)
    try:
        assert _ask(out, "--json") == 0
    finally:
        for timer in timers:
            timer.join()
    assert json.loads(capsys.readouterr().out)["response_out"] == str(out)
    assert out.read_text() == "peer reply" and list(tmp_path.iterdir()) == [out]
