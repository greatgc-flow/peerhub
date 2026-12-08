"""Exercise the real console reader with a scriptable Win32 input record queue."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from peerhub import _console
from tests.communication.diag.fake_console import FakeKernel32, key, mouse


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Streams:
    def __init__(self) -> None:
        self.stdin = _Terminal()
        self.stdout = _Terminal()

    @property
    def stderr(self):
        return sys.stderr


@pytest.fixture(autouse=True)
def _terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_console, "sys", _Streams())
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("PEERHUB_MONITOR_KEY_TRACE", raising=False)


@contextmanager
def _reader(kernel: FakeKernel32, *, mouse_reporting: bool = False, trace: _console.KeyTrace | None = None
            ) -> Iterator[_console.KeyReader]:
    reader = _console.KeyReader.open(kernel=kernel, mouse=mouse_reporting, trace=trace)
    assert reader is not None
    try:
        yield reader
    finally:
        reader.close()


def test_windows_vk_records_decode_every_navigation_key() -> None:
    vk = [0x09, 0x28, 0x22, 0x21, 0x24, 0x23, 0x25, 0x26, 0x27, 0x0D, 0x20, 0x1B]
    records = [key(code) for code in vk]
    records += [key(0x09, state=0x0010), key(char="?"), key(char="e"), key(char="q"), key(0x28, down=False)]
    with _reader(FakeKernel32(records)) as reader:
        assert reader.wait(0) == ["tab", "down", "pgdn", "pgup", "home", "end", "left", "up", "right",
                                  "enter", "space", "esc", "shift-tab", "?", "e", "q"]


def test_windows_vt_character_records_decode() -> None:
    kernel = FakeKernel32([key(char=char) for char in "\x1b[B\x1b[6~\x1bOH"], stuck_vt=True)
    with _reader(kernel) as reader:
        assert reader.wait(0) == ["down", "pgdn", "home"]


def test_install_clears_vt_input_and_reads_back() -> None:
    kernel = FakeKernel32(mode=0x0207)
    with _reader(kernel):
        assert kernel.mode == 0x0001
        assert kernel.calls == [("handle", 0), ("get", 0x0207), ("set", 0x0001), ("get", 0x0001)]
        for api in (kernel.GetStdHandle, kernel.GetConsoleMode, kernel.SetConsoleMode, kernel.WaitForSingleObject,
                    kernel.GetNumberOfConsoleInputEvents, kernel.ReadConsoleInputW):
            assert api.argtypes and api.restype is not None


def test_repeat_count_emits_one_key_per_repeat() -> None:
    with _reader(FakeKernel32([key(0x28, repeat=3), key(0x28, repeat=2, down=False)])) as reader:
        assert reader.wait(0) == ["down", "down", "down"]


def test_split_escape_sequence_across_reads() -> None:
    kernel = FakeKernel32(*([key(char=char)] for char in "\x1b[6~"), stuck_vt=True)
    with _reader(kernel) as reader:
        assert [reader.wait(0) for _ in range(4)] == [[], [], [], ["pgdn"]]
    now = 1.0
    decoder = _console.KeyDecoder(clock=lambda: now)
    assert decoder.feed("\x1b") == []
    now += 0.029
    assert decoder.expire() == []
    now += 0.002
    assert decoder.expire() == ["esc"]
    assert decoder.expire() == []


@pytest.mark.parametrize("exit_cause", ["q", "ctrl-c", "render-error", "set-failure", "readback-failure"])
def test_mode_restored_on_every_exit_path(exit_cause: str) -> None:
    failures = {"set-failure": {"set": 1}, "readback-failure": {"get": 2}}.get(exit_cause)
    char = "\x03" if exit_cause == "ctrl-c" else "q"
    kernel = FakeKernel32([key(char=char)], mode=0x0207, fail_at=failures)
    if failures:
        assert _console.KeyReader.open(kernel=kernel, mouse=True) is None
        assert kernel.calls[-2:] == [("set", 0x0207), ("get", 0x0207)]
        assert _console.sys.stdout.getvalue() == ""
    elif exit_cause == "render-error":
        with pytest.raises(OSError, match="render failed"), _reader(kernel, mouse_reporting=True):
            raise OSError("render failed")
    else:
        with _reader(kernel, mouse_reporting=True) as reader:
            assert reader.wait(0) == [exit_cause]
    assert kernel.mode == 0x0207
    if not failures:
        assert _console.sys.stdout.getvalue() == _console.MOUSE_ON + _console.MOUSE_OFF


def test_key_trace_names_the_failing_stage(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("PEERHUB_MONITOR_KEY_TRACE", "1")
    trace = _console.KeyTrace()
    assert _console.KeyReader.open(kernel=FakeKernel32(fail_at={"get": 1}), trace=trace) is None
    assert trace.open_error == "GetConsoleMode failed"
    with _reader(FakeKernel32([key(char="Ω"), key(0x28)]), trace=trace) as reader:
        assert reader.wait(0) == ["down"]
    assert capsys.readouterr().err == ""
    trace.emit()
    stderr = capsys.readouterr().err
    assert "open" in stderr and "GetConsoleMode" in stderr
    assert "decode" in stderr and "dropped" in stderr and "down" in stderr
    assert "Ω" not in stderr and "937" not in stderr


def test_trace_is_silent_by_default(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("TERM", "dumb")
    assert _console.KeyReader.open() is None
    assert _console.parse_keys("\x03") == ["ctrl-c"]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("fail_install", [False, True])
def test_trace_open_failure_restores_input_mode(fail_install: bool) -> None:
    class BrokenTrace(_console.KeyTrace):
        def opened(self, *args, **kwargs) -> None:
            raise RuntimeError("trace fault")

    kernel = FakeKernel32(fail_at={"set": 1} if fail_install else {})
    with pytest.raises(RuntimeError, match="trace fault"):
        _console.KeyReader.open(kernel=kernel, trace=BrokenTrace(enabled=True))
    assert kernel.mode == 0x0207


def test_enabled_console_is_silent_without_trace(capsys) -> None:
    trace = _console.KeyTrace()
    with _reader(FakeKernel32([key(char="x"), key(0x28)]), trace=trace) as reader:
        assert reader.wait(0) == ["down"]
    trace.emit()
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("fault", ["wait", "count", "read"])
def test_failed_console_calls_do_not_decode_or_read_past_the_result(fault: str) -> None:
    kernel = FakeKernel32([key(0x28)], fail_at={fault: 1})
    with _reader(kernel) as reader:
        assert reader.wait(0) == []
        assert [name for name, _ in kernel.calls][4:] == ["wait", "count", "read"][:["wait", "count", "read"].index(fault) + 1]
        assert reader.wait(0) == ["down"]


def test_windows_records_and_vt_mouse_use_the_same_coordinates() -> None:
    with _reader(FakeKernel32([mouse(6, 2), mouse(7, 3, flags=1)]), mouse_reporting=True) as reader:
        assert reader.wait(0) == ["click:3:7"]
    kernel = FakeKernel32([key(char=char) for char in "\x1b[<0;7;3M"], stuck_vt=True)
    with _reader(kernel, mouse_reporting=True) as reader:
        assert reader.wait(0) == ["click:3:7"]


def test_key_trace_has_bounded_private_view_ids(capsys) -> None:
    trace = _console.KeyTrace(enabled=True)
    for i in range(300):
        before = _console.TraceView(f"secret-caller-{i}", "row", i, 20)
        after = _console.TraceView(f"secret-caller-{i + 1}", "row", i + 1, 20)
        trace.view("key:down", before, after, repainted=True)
    trace.emit()
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 256
    assert not any("secret-caller" in line for line in lines)
    assert '"row":"r301"' in lines[-1] and '"repaint_count":300' in lines[-1]


def test_unknown_control_sequences_and_bracketed_paste_do_not_send_keys() -> None:
    decoder = _console.KeyDecoder()
    assert decoder.feed("\x1b[999q\x1b[200~quit?\x1b[") == []
    assert decoder.feed("201~\x1b[D") == ["left"]


@pytest.mark.parametrize("stuck_vt", [False, True], ids=["records", "vt"])
def test_native_repeat_debt_is_bounded_and_keeps_event_order(stuck_vt: bool) -> None:
    repeat = 0xFFFF
    if stuck_vt:
        first, second = key(char="e", repeat=repeat), key(char="?")
        name, next_name = "e", "?"
    else:
        first, second = key(0x28, repeat=repeat), key(0x23)
        name, next_name = "down", "end"
    kernel = FakeKernel32([first, second], [key(0x09, "\t")], stuck_vt=stuck_vt)
    with _reader(kernel) as reader:
        keys: list[str] = []
        for _ in range(repeat + 3):
            batch = reader.wait(0)
            assert len(batch) <= 128
            if not batch:
                break
            keys.extend(batch)
        else:
            pytest.fail("repeat debt did not drain")
    assert keys == [name] * repeat + [next_name, "tab"]
    assert sum(name == "read" for name, _ in kernel.calls) == 2


@pytest.mark.parametrize("stuck_vt", [False, True], ids=["records", "vt"])
def test_native_ctrl_c_precedes_a_large_repeat_debt(stuck_vt: bool) -> None:
    repeated = key(0x28, "e", repeat=0xFFFF)
    with _reader(FakeKernel32([repeated, key(char="\x03")], stuck_vt=stuck_vt)) as reader:
        first_batch = reader.wait(0)
    assert first_batch[0] == "ctrl-c"
    assert len(first_batch) <= 128


def test_vt_trace_keeps_pending_prefixes_and_key_releases_out_of_dropped_events(capsys) -> None:
    kernel = FakeKernel32(*([key(char=char)] for char in "\x1b[B"), [key(char="B", down=False)], stuck_vt=True)
    trace = _console.KeyTrace(enabled=True)
    with _reader(kernel, trace=trace) as reader:
        assert [reader.wait(0) for _ in range(4)] == [[], [], ["down"], []]
    trace.emit()
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [event["key"] for event in events if event["stage"] == "decode"] == ["down"]
    assert any(not event["down"] for event in events if "down" in event)


@pytest.mark.parametrize("reject_restore", [True, False], ids=["setter-fails", "readback-mismatch"])
def test_transient_restore_failure_retries_and_verifies_saved_mode(reject_restore: bool) -> None:
    fail_at = {"set": 2} if reject_restore else None
    kernel = FakeKernel32(mode=0x0207, fail_at=fail_at, ignore_set=[2])
    with _reader(kernel):
        assert kernel.mode == 0x0001
    assert kernel.mode == 0x0207
    assert kernel.calls[-2:] == [("set", 0x0207), ("get", 0x0207)]
    assert kernel.set_count == 3


def test_repeated_restore_failure_is_bounded_and_an_explicit_close_retries() -> None:
    kernel = FakeKernel32(mode=0x0207, ignore_set=[2, 3])
    reader = _console.KeyReader.open(kernel=kernel)
    assert reader is not None
    reader.close()
    assert kernel.set_count == 3 and kernel.mode == 0x0001
    reader.close()
    assert kernel.set_count == 4 and kernel.mode == 0x0207
    reader.close()
    assert kernel.set_count == 4


@pytest.mark.parametrize(("suffix", "expected"), [("[B", ["down"]), ("OH", ["home"]), ("q", [])])
def test_buffered_vt_suffix_does_not_expire_escape_while_repeat_debt_drains(
    suffix: str, expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1.0
    monkeypatch.setattr(_console, "monotonic", lambda: now)
    buffered = [key(char="e", repeat=127), key(char="\x1b"), *(key(char=char) for char in suffix)]
    with _reader(FakeKernel32(buffered, stuck_vt=True)) as reader:
        assert reader.wait(0) == ["e"] * 127
        now += 0.031
        assert reader.wait(0) == expected
        assert reader.wait(0) == []


def test_unbuffered_vt_escape_still_expires_during_repeat_debt(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1.0
    monkeypatch.setattr(_console, "monotonic", lambda: now)
    buffered = [key(char="e", repeat=127), key(char="\x1b")]
    with _reader(FakeKernel32(buffered, stuck_vt=True)) as reader:
        assert reader.wait(0) == ["e"] * 127
        now += 0.029
        assert reader.wait(0) == []
        now += 0.002
        assert reader.wait(0) == ["esc"]
        assert reader.wait(0) == []
