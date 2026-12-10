"""Focus, keys and mouse for the live monitor (M3b). Every action is read-only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from peerhub import _console
from peerhub.cli import monitor
from peerhub.cli.monitor_document import Row
from peerhub.cli.monitor_view import document_rows
from peerhub.cli.monitor_viewport import ViewState
from tests.communication.diag.test_monitor_expand_rich import detail_payload
from peerhub.cli.monitor_focus import FocusState, find_targets
from peerhub.extensions import monitor_read_model
from tests.communication.diag.fake_console import FakeKernel32, key
from tests.communication.diag.test_monitor_plain_golden import full_payload

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "monitor" / "frames.json"
DASHBOARD = json.loads(FIXTURES.read_bytes())["full-dashboard"]


def _state(text: str = DASHBOARD, rows: int = 40) -> FocusState:
    state = FocusState()
    state.update(text, rows=rows, columns=100)
    return state


def _focused(state: FocusState) -> str:
    return state.targets[state.index].kind


def test_parse_keys_maps_console_input():
    keys = _console.parse_keys("\t\x1b[Z\r \x1b[A\x1b[B\x1b[5~\x1b[6~\x1b\x1b[<0;7;3M\x1b[<0;7;3m\x1b[<64;7;3M\x03")
    assert keys == ["tab", "shift-tab", "enter", "space", "up", "down", "pgup", "pgdn", "esc", "click:3:7", "ctrl-c"]


def test_tab_reaches_every_target_kind_without_mouse():
    rows = document_rows(detail_payload(), width=100)
    state = ViewState(rows, height=16)
    heads = [row.id for row in rows if row.kind == "heading"]
    assert {"head:attn", "head:status", "head:pools", "head:running", "head:recent"} <= set(heads)
    for head in heads:
        assert state.focus_id == head
        state.handle("tab")
    assert state.focus_id == heads[0]
    state.handle("shift-tab")
    assert state.focus_id == heads[-1]
    state.handle("home")
    state.handle("tab")
    state.handle("enter")
    assert state.pane and state.pane[0] == "DB detail"
    state.handle("esc")
    assert state.focus_id == "head:status"


def test_arrows_and_pages_reach_the_last_row_including_gpus():
    state = _state()
    assert any("GPU" in target.text for target in state.targets)
    for _ in range(len(state.targets)):
        state.handle("pgdn")
    assert state.index == len(state.targets) - 1
    gpu = next(n for n, target in enumerate(state.targets) if "GPU" in target.text)
    while state.index > gpu:
        state.handle("up")
    assert "GPU" in state.targets[state.index].text


def test_enter_opens_detail_and_esc_returns_focus():
    state = _state()
    state.handle("down")
    before, key = state.index, state.key
    assert state.handle("enter") and state.detail is not None
    assert state.paint().startswith("DETAIL ") and not state.handle("down")
    assert state.handle("esc") and state.detail is None
    assert (state.index, state.key) == (before, key) and "\x1b[7m" in state.paint()
    assert state.handle("space") and state.detail is not None


def test_ctrl_c_exits():
    with pytest.raises(KeyboardInterrupt):
        _state().handle("ctrl-c")


def test_guide_and_result_are_in_app_targets(monkeypatch):
    monkeypatch.setenv("PEERHUB_GUIDE_URL", "https://example.test/monitor.md")
    state = _state()
    while _focused(state) != "guide":
        state.handle("tab")
    state.handle("enter")
    assert "https://example.test/monitor.md" in state.paint()
    state.handle("esc")
    while "000000000003" not in state.targets[state.index].text:
        state.handle("tab")
    state.handle("enter")
    state.handle("esc")
    while _focused(state) != "result":
        state.handle("tab")
    state.handle("enter")
    assert "monitor open 000000000003" in state.paint()


def test_focus_is_stable_across_ticks_and_resize():
    state = _state()
    while "000000000002" not in state.targets[state.index].text:
        state.handle("down")
    before = state.index
    state.update(DASHBOARD.replace("elapsed 5m", "elapsed 6m"), rows=30, columns=80)
    assert state.index == before and "000000000002" in state.targets[state.index].text
    state.update("short\nframe\n", rows=10, columns=40)
    assert state.index == 1


def test_click_runs_the_enter_action_once_and_hit_regions_follow_the_frame():
    rows = document_rows(detail_payload(), width=100)
    state = ViewState(rows, height=16)
    db = next(row for row in rows if row.id == "head:status")
    state.handle(f"click:{state.window().index(db) + 1}:1")
    assert state.focus_id == db.id and state.pane == list(db.details)
    state.handle("esc")
    state.handle("end")
    pool = next(row for row in rows if row.group == "pools" and row.kind == "row")
    state.update([Row("head:status", "header", "heading", "DB env"), pool])
    state.handle("click:2:1")
    assert state.focus_id == pool.id and state.pane == list(pool.details)
    state.handle("esc")
    state.handle("click:40:1")
    assert state.pane is None


def test_header_guide_link_gets_its_own_span():
    targets = find_targets(["ATTN 0", "PeerHub Monitor | [DB:explicit]      Guide", "row"])
    assert [t.kind for t in targets] == ["attn", "db", "guide", "row"]
    assert targets[2].start > targets[1].start


class FakeKeys:
    def __init__(self, batches, interrupt=True):
        self.batches, self.timeouts, self.closed, self.interrupt = list(batches), [], False, interrupt

    def wait(self, timeout):
        self.timeouts.append(timeout)
        if self.batches:
            return self.batches.pop(0)
        raise KeyboardInterrupt

    def close(self):
        self.closed = True


def _text_rows(text):
    """A rendered frame as document rows: the live loop windows rows, so its loop tests feed it a fixed text."""
    return [Row(f"line:t:{n}", "t", "heading" if n == 0 else "row", line) for n, line in enumerate(text.splitlines())]


def _watch(monkeypatch, keys, *, render=None):
    reads, writes = [], []
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)

    def write(self, frame):
        writes.append(frame)
        return True

    monkeypatch.setattr(_console.FrameOutput, "write", write)
    make = render or (lambda *a, **kw: DASHBOARD)
    monkeypatch.setattr(monitor, "_human_rows", lambda *a, **kw: _text_rows(make(*a, **kw)))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: reads.append(1) or full_payload())
    monkeypatch.setattr(monitor, "_open_keys", lambda trace: keys)
    args = argparse.Namespace(db=__file__, db_source="explicit", json=False, view="plain", cycles=0, interval=3600,
                              peers=["cc"], no_probe=True, sys_dir=None, timeout=15, allow_agy_token_use=False)
    return args, reads, writes


def test_input_repaints_at_once_without_reading_the_store_and_cleans_up(monkeypatch):
    keys = FakeKeys([["tab"], ["enter"], ["esc"], ["down", "down"]])
    args, reads, writes = _watch(monkeypatch, keys)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    assert len(reads) == 1 and len(writes) == 1 + 4
    assert "Esc closes" in writes[2] and "\x1b[7m" in writes[4]
    assert keys.closed and max(keys.timeouts) <= monitor.MONITOR_TICK_SECONDS


def test_fold_keys_rebuild_from_the_shown_read(monkeypatch):
    human_rows = monitor._human_rows
    args, reads, writes = _watch(monkeypatch, FakeKeys([["e"], ["e"]]))
    args.expand = True
    usable_reads = []
    monkeypatch.setattr(monitor, "_human_rows", human_rows)
    monkeypatch.setattr(monitor, "_usable_rows", lambda store: usable_reads.append(store) or [])
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    assert len(reads) == len(usable_reads) == 1 and len(writes) == 3


def test_cleanup_after_a_render_error(monkeypatch):
    keys = FakeKeys([])

    def boom(*a, **kw):
        raise RuntimeError("render")

    args, _, _ = _watch(monkeypatch, keys, render=boom)
    with pytest.raises(RuntimeError):
        monitor._run_monitor_grouped_watch(args, ["capacity"], {})
    assert keys.closed and not keys.timeouts


def test_cleanup_after_focus_initialization_error(monkeypatch):
    keys = FakeKeys([])
    args, _, _ = _watch(monkeypatch, keys)

    def boom(*a, **kw):
        raise RuntimeError("focus initialization")

    monkeypatch.setattr("peerhub.cli.monitor_viewport.ViewState", boom)
    with pytest.raises(RuntimeError, match="focus initialization"):
        monitor._run_monitor_grouped_watch(args, ["capacity"], {})
    assert keys.closed


def test_no_input_handler_for_pipes_and_dumb_terminals(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert _console.KeyReader.open() is None
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setenv("TERM", "dumb")
    assert _console.KeyReader.open() is None


@pytest.mark.parametrize("enabled", [False, True])
def test_live_loop_trace_records_focus_resize_and_repaint(monkeypatch, capsys, enabled):
    kernel = FakeKernel32([key(0x28), key(0x22), key(0x41, "%")], [key(0x28)], [key(0x51, "q")])
    open_keys = monitor._open_keys
    args, reads, writes = _watch(monkeypatch, None, render=lambda *a, **kw: DASHBOARD + "\nprivate-lane-id\n")
    monkeypatch.setattr(monitor, "_open_keys", open_keys)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("PEERHUB_MONITOR_KEY_TRACE", "1" if enabled else "0")
    open_reader = _console.KeyReader.open
    monkeypatch.setattr(_console.KeyReader, "open", lambda **kw: open_reader(kernel=kernel, **kw))

    now, calls = 0.0, 0
    wait = _console.KeyReader.wait

    def advance(reader, remaining):
        nonlocal now, calls
        calls += 1
        assert calls <= 5, "the q key must quit the watch"
        if calls in (2, 4):
            now += remaining
            return []
        return wait(reader, remaining)

    monkeypatch.setattr(_console.KeyReader, "wait", advance)
    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 30 if now < 2 else 20)))
    cleanup = []
    monkeypatch.setattr(_console.FrameOutput, "close", lambda self: cleanup.append(kernel.mode))
    emit = _console.KeyTrace.emit

    def emit_after_restore(trace):
        assert cleanup == [0x0207]
        emit(trace)

    monkeypatch.setattr(_console.KeyTrace, "emit", emit_after_restore)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    assert len(reads) == 1 and len(writes) == 5
    err = capsys.readouterr().err
    if not enabled:
        assert err == ""
        return
    assert "private-lane-id" not in err and "%" not in err
    events = [json.loads(line) for line in err.splitlines()]
    assert events[0]["stage"] == "open" and events[0]["backend"] == "win-records"
    changes = [e for e in events if e["stage"] == "apply"]
    assert [e["cause"] for e in changes] == ["tick", "key:down", "key:pgdn", "tick", "key:down", "resize"]
    assert [e["repaint_count"] for e in changes] == [1, 1, 2, 3, 4, 5]
    assert changes[1]["before"]["row"] != changes[1]["after"]["row"]
    assert changes[-1]["before"]["body_height"] > changes[-1]["after"]["body_height"]
    assert all(point["top"] >= 0 and point["row"][1:].isdigit()
               for event in changes for point in (event["before"], event["after"]) if point["row"])
    assert events[-1] == {"stage": "restore", "backend": "win-records", "ok": True}


def test_live_trace_does_not_count_suppressed_terminal_writes(monkeypatch, capsys):
    now = 0.0
    write = _console.FrameOutput.write

    class ClampedKeys(FakeKeys):
        def wait(self, timeout):
            nonlocal now
            if len(self.batches) == 2:
                return self.batches.pop(0)
            if now == 0:
                now += timeout
                return []
            return self.batches.pop(0)

    args, _, _ = _watch(monkeypatch, ClampedKeys([["up"], ["q"]]))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("PEERHUB_MONITOR_KEY_TRACE", "1")
    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    monkeypatch.setattr(_console.FrameOutput, "write", write)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    changes = [e for e in events if e["stage"] == "apply"]
    assert [(e["cause"], e["repainted"], e["repaint_count"]) for e in changes] == [
        ("tick", True, 1), ("key:up", False, 1), ("tick", False, 1),
    ]


def test_live_trace_records_pane_scroll_and_restores_console_after_write_error(monkeypatch, capsys):
    kernel = FakeKernel32([key(0xBF, "?")], [key(0x22)])
    open_keys = monitor._open_keys
    args, reads, writes = _watch(monkeypatch, None)
    monkeypatch.setattr(monitor, "_open_keys", open_keys)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("PEERHUB_MONITOR_KEY_TRACE", "1")
    open_reader = _console.KeyReader.open
    monkeypatch.setattr(_console.KeyReader, "open", lambda **kw: open_reader(kernel=kernel, **kw))
    monkeypatch.setattr(monitor, "monotonic", lambda: 0.0)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 8)))

    def write(self, frame):
        if len(writes) == 2:
            raise RuntimeError("frame write")
        writes.append(frame)
        return True

    restored_modes = []
    monkeypatch.setattr(_console.FrameOutput, "write", write)
    monkeypatch.setattr(_console.FrameOutput, "close", lambda self: restored_modes.append(kernel.mode))
    with pytest.raises(RuntimeError, match="frame write"):
        monitor._run_monitor_grouped_watch(args, ["capacity"], {})
    assert len(reads) == 1 and restored_modes == [0x0207]
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    scroll = next(event for event in events if event.get("cause") == "key:pgdn")
    assert scroll["after"]["top"] > scroll["before"]["top"] == 0
    assert not scroll["repainted"] and scroll["repaint_count"] == 2
    assert events[-1]["stage"] == "restore" and events[-1]["ok"]


def test_lookalike_rows_keep_distinct_focus_identity():
    state = FocusState(rows=10, columns=40)
    state.update("ATTN ok\nsession 1 busy\nsession 2 busy\n", rows=10, columns=40)
    state.move(2)
    assert state.targets[state.index].text == "session 2 busy"
    state.update("ATTN ok\nsession 1 busy\nsession 3 busy\n", rows=10, columns=40)
    assert state.targets[state.index].text == "session 3 busy"
