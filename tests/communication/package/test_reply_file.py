"""The --response-out file: a failed write names its reason, and a short Windows lock is waited out."""
from __future__ import annotations

import errno
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub.cli import ask_cmd
from peerhub.cli.app import main
from peerhub.extensions import ask as ask_module
from peerhub.extensions.runtime_contract import reply_evidence


def _deliver(monkeypatch: pytest.MonkeyPatch, during: Callable[[], object] = lambda: None, **facts: Any) -> None:
    stored = dict(status="delivered", certainty="TERMINAL", record_id="ask", requested_record_id="ask",
                  response="peer reply", **reply_evidence(terminal=True, answer_loss=False), **facts)

    def ask(*args: Any, **kwargs: Any) -> dict[str, Any]:
        during()
        return stored.copy()

    monkeypatch.setattr(ask_module, "ask", ask)


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> None:
    _deliver(monkeypatch)


class _Clock:
    """A fake monotonic clock; every sleep takes `oversleep` seconds longer than asked."""

    def __init__(self) -> None:
        self.now, self.oversleep, self.slept = 100.0, 0.0, list[float]()

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds + self.oversleep


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(ask_cmd, "time", SimpleNamespace(monotonic=fake.monotonic, sleep=fake.sleep))
    return fake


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
def test_failed_write_names_the_system_code(flags, delivered, tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    text = "\uc561\uc138\uc2a4 ask=other " + str(tmp_path / "secret-name")
    _failing_replace(monkeypatch, lambda: OSError(errno.ENOSPC, text, str(tmp_path / "secret-name")))
    assert _ask(out, *flags) == 1
    printed = capsys.readouterr().out
    if "--json" in flags or "--final-only" in flags:
        payload = json.loads(printed)
        assert payload["response_output_code"] == f"errno_{errno.ENOSPC}" and payload.get("reason") is None
    else:
        assert f" response_output_code=errno_{errno.ENOSPC} " in printed
        assert " reason=" not in printed and "ask=other" not in printed and "secret-name" not in printed
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("flags", [["--json"], ["--final-only"], []])
def test_failed_write_keeps_the_delivery_reason(flags, tmp_path, monkeypatch, capsys):
    _deliver(monkeypatch, reason="recovered_after_restart")
    _failing_replace(monkeypatch, lambda: OSError(errno.ENOSPC, "full"))
    seen: list[Any] = []
    write_code = ask_cmd._write_code
    monkeypatch.setattr(ask_cmd, "_write_code", lambda exc: seen.append(exc) or write_code(exc))
    assert _ask(tmp_path / "reply.txt", *flags) == 1
    printed = capsys.readouterr().out
    assert len(seen) == 1 and f"errno_{errno.ENOSPC}" in printed
    if "--json" in flags:
        assert json.loads(printed)["reason"] == "recovered_after_restart"


def test_folder_removed_during_the_ask_fails_at_once(clock, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "gone"
    folder.mkdir()
    _deliver(monkeypatch, during=folder.rmdir)
    assert _ask(folder / "reply.txt", "--json") == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["cause"] == "write_error"
    assert payload["response_output_code"] in (f"errno_{errno.ENOENT}", "winerror_3")
    assert clock.slept == []


def test_folder_that_appears_at_the_target_fails_within_the_budget(clock, tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    _deliver(monkeypatch, during=out.mkdir)
    assert _ask(out, "--json") == 1
    assert json.loads(capsys.readouterr().out)["cause"] == "write_error"
    assert sum(clock.slept) <= 2.0
    assert out.is_dir() and list(tmp_path.iterdir()) == [out]


def test_eacces_without_a_windows_code_is_not_retried(delivered, clock, tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    out.write_text("previous reply")
    calls = _failing_replace(monkeypatch, lambda: PermissionError(errno.EACCES, "denied"))
    assert _ask(out, "--json") == 1
    assert json.loads(capsys.readouterr().out)["response_output_code"] == f"errno_{errno.EACCES}"
    assert len(calls) == 1 and clock.slept == []
    assert out.read_text() == "previous reply" and list(tmp_path.iterdir()) == [out]


@pytest.mark.parametrize("winerror", [5, 32])
def test_short_lock_on_replace_is_waited_out(winerror, delivered, clock, tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    calls = _failing_replace(monkeypatch, lambda: _locked(winerror), times=2)
    assert _ask(out, "--json") == 0
    assert "response_output_code" not in json.loads(capsys.readouterr().out)
    assert len(calls) == 3 and len(clock.slept) == 2
    assert out.read_text() == "peer reply" and list(tmp_path.iterdir()) == [out]


@pytest.mark.parametrize("winerror", [5, 32])
def test_lasting_error_stops_at_two_seconds_and_keeps_the_earlier_file(winerror, delivered, clock, tmp_path,
                                                                       monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    out.write_text("previous reply")
    attempted: list[float] = []

    def refuse() -> OSError:
        attempted.append(clock.now - 100.0)
        return _locked(winerror)

    _failing_replace(monkeypatch, refuse)
    assert _ask(out, "--json") == 1
    assert json.loads(capsys.readouterr().out)["response_output_code"] == f"winerror_{winerror}"
    assert sum(clock.slept) == pytest.approx(2.0) and max(attempted) < 2.0
    assert out.read_text() == "previous reply" and list(tmp_path.iterdir()) == [out]


def test_oversleep_starts_no_attempt_after_the_deadline(delivered, clock, tmp_path, monkeypatch, capsys):
    clock.oversleep = 5.0
    calls = _failing_replace(monkeypatch, lambda: _locked(32))
    assert _ask(tmp_path / "reply.txt", "--json") == 1
    assert len(calls) == 1 and len(clock.slept) == 1


def test_interrupt_during_the_wait_keeps_the_earlier_file(tmp_path, monkeypatch):
    out = tmp_path / "reply.txt"
    out.write_text("previous reply")
    _failing_replace(monkeypatch, lambda: _locked(32))

    def interrupt(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(ask_cmd, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=interrupt))
    with pytest.raises(KeyboardInterrupt):
        ask_cmd._write_response(out, b"new reply")
    assert out.read_text() == "previous reply" and list(tmp_path.iterdir()) == [out]


def test_temporary_file_that_cannot_be_removed_does_not_hide_the_code(delivered, clock, tmp_path,
                                                                      monkeypatch, capsys):
    _failing_replace(monkeypatch, lambda: _locked(32))

    def refused_unlink(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(errno.EACCES, "cannot remove")

    monkeypatch.setattr(Path, "unlink", refused_unlink)
    assert _ask(tmp_path / "reply.txt", "--json") == 1
    assert json.loads(capsys.readouterr().out)["response_output_code"] == "winerror_32"
    leftover, = tmp_path.iterdir()
    assert leftover.name.startswith(".peerhub-reply-") and leftover.read_text() == "peer reply"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing flags")
@pytest.mark.parametrize(("held", "winerror"), [("target", 5), ("temporary", 32)])
def test_real_windows_lock_is_waited_out(held, winerror, delivered, tmp_path, monkeypatch, capsys):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    out = tmp_path / "reply.txt"
    out.write_text("previous reply")
    handles: list[int] = []
    attempts: list[int | None] = []
    replace = Path.replace

    def release(*_: object) -> None:
        while handles:
            kernel.CloseHandle(handles.pop())

    def hold_then_replace(self: Path, target: Path) -> Path:
        if not attempts:
            # Read access that shares reading and writing but not deletion, as a scanner may open a fresh file.
            handle = kernel.CreateFileW(str(out if held == "target" else self), 0x80000000, 0x3, None, 3, 0x80, None)
            assert handle != wintypes.HANDLE(-1).value
            handles.append(handle)
        try:
            result = replace(self, target)
        except OSError as exc:
            attempts.append(getattr(exc, "winerror", None))
            raise
        attempts.append(None)
        return result

    monkeypatch.setattr(Path, "replace", hold_then_replace)
    monkeypatch.setattr(ask_cmd, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=release))
    try:
        assert _ask(out, "--json") == 0
    finally:
        release()
    assert attempts == [winerror, None]
    assert json.loads(capsys.readouterr().out)["response_out"] == str(out)
    assert out.read_text() == "peer reply" and list(tmp_path.iterdir()) == [out]
