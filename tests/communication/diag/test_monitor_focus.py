"""Focus, keys and mouse for the live monitor (M3b). Every action is read-only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from peerhub import _console
from peerhub.cli import monitor
from peerhub.cli.monitor_focus import FocusState, find_targets
from peerhub.extensions import monitor_read_model
from tests.communication.diag.test_monitor_plain_golden import full_payload

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "monitor" / "frames.json"
DASHBOARD = json.loads(FIXTURES.read_bytes())["full-dashboard"]
EXPECTED_KINDS = {"attn", "db", "pools-help", "tokens", "group", "row", "result"}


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
    state = _state()
    seen = []
    for _ in state.targets:
        seen.append(_focused(state))
        state.handle("tab")
    assert EXPECTED_KINDS <= set(seen) and _focused(state) == seen[0]
    state.handle("shift-tab")
    assert state.index == len(state.targets) - 1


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
    state = _state()
    guide = next(t for t in state.targets if t.kind == "guide")
    db = next(t for t in state.targets if t.kind == "db")
    assert (guide.row, guide.start) != (db.row, db.start)
    state.handle(f"click:{guide.row + 1}:{guide.start + 1}")
    assert state.detail is not None and state.detail.kind == "guide"
    state.handle("esc")
    row = state.targets[3]
    state.update("\n".join(["x"] * 3 + [row.text]), rows=40, columns=100)
    state.handle(f"click:{4}:1")
    assert state.detail is not None and state.detail.text == row.text
    state.handle("esc")
    state.handle(f"click:{40}:1")
    assert state.detail is None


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


def _watch(monkeypatch, keys, *, render=None):
    reads, writes = [], []
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: writes.append(frame))
    monkeypatch.setattr(monitor, "_render_human_frame", render or (lambda *a, **kw: DASHBOARD))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: reads.append(1) or full_payload())
    monkeypatch.setattr(monitor, "_open_keys", lambda: keys)
    args = argparse.Namespace(db=__file__, db_source="explicit", json=False, view="plain", cycles=0, interval=3600,
                              peers=["cc"], no_probe=True, sys_dir=None, timeout=15, allow_agy_token_use=False)
    return args, reads, writes


def test_input_repaints_at_once_without_reading_the_store_and_cleans_up(monkeypatch):
    keys = FakeKeys([["tab"], ["enter"], ["esc"], ["down", "down"]])
    args, reads, writes = _watch(monkeypatch, keys)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    assert len(reads) == 1 and len(writes) == 1 + 4
    assert writes[2].startswith("DETAIL ") and "\x1b[7m" in writes[4]
    assert keys.closed and max(keys.timeouts) <= monitor.MONITOR_TICK_SECONDS


def test_cleanup_after_a_render_error(monkeypatch):
    keys = FakeKeys([])

    def boom(*a, **kw):
        raise RuntimeError("render")

    args, _, _ = _watch(monkeypatch, keys, render=boom)
    with pytest.raises(RuntimeError):
        monitor._run_monitor_grouped_watch(args, ["capacity"], {})
    assert keys.closed and not keys.timeouts


def test_no_input_handler_for_pipes_and_dumb_terminals(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert _console.KeyReader.open() is None
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setenv("TERM", "dumb")
    assert _console.KeyReader.open() is None
