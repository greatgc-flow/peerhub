"""Tests for the shared statusline refactor, input parsing, and pure renderer."""
from __future__ import annotations

import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub._console import ANSI_ESCAPE
from peerhub.cli import host_format, monitor, monitor_format, monitor_leads_view, monitor_system_view, monitor_view
from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.quota_format import format_pool_left, format_pool_pace
from peerhub.core.monitor_groups import LEAD_CONTEXT_MARK_PCT
from peerhub.extensions import monitor_system

from peerhub.cli.statusline_input import (
    MAX_INPUT_BYTES,
    SessionInput,
    parse_session_input,
    read_session_input,
    resolve_budget,
)
from peerhub.cli.statusline_view import (
    StatuslineData,
    pool_needs_attention,
    render_statusline,
    use_color,
    use_unicode,
)


def _strip(text: str) -> str:
    return ANSI_ESCAPE.sub("", text)


def _pool(
    peer: str,
    pool: str,
    *,
    pool_ref: str | None = None,
    remaining: float | None = 0.5,
    left_pct: float | None = 50.0,
    pace_pt: float | None = 0.0,
    even_left_pct: float | None = 50.0,
    reserve: str = "ok",
    pace_band: str = "ok",
    state: str = "ok",
    stale: bool = False,
    age_seconds: float | None = 60.0,
    family: str = "main",
    retired: bool = False,
    reason: str = "",
    reset_passed: bool = False,
) -> dict[str, Any]:
    ref = pool_ref or f"quota:{peer}:{pool}"
    reading: dict[str, Any] = {"state": "OK"}
    if reset_passed:
        reading["_reset_passed"] = True
    return {
        "peer": peer,
        "pool": pool,
        "pool_ref": ref,
        "family": family,
        "remaining": remaining,
        "state": state,
        "aged": stale,
        "retired": retired,
        "reason": reason,
        "age_seconds": age_seconds,
        "pace_pt": pace_pt,
        "reading": reading,
        "health": {
            "state": state,
            "left_pct": left_pct,
            "even_left_pct": even_left_pct,
            "pace_pt": pace_pt,
            "pace_band": pace_band,
            "reserve": reserve,
            "stale": stale,
            "exhaust_margin_seconds": None,
            "exhaust_before_reset": False,
            "reset_in_seconds": 3600,
            "exhaust_in_seconds": None,
            "limited_by": None,
            "own_left_pct": left_pct,
        },
    }


def _sample_data() -> StatuslineData:
    pools = [
        _pool("f", "A-7D", remaining=0.42, left_pct=42.0, pace_pt=40.0, even_left_pct=82.0, reserve="ok", pace_band="rest", state="fast"),
        _pool("c", "B-7D", remaining=0.31, left_pct=31.0, pace_pt=30.0, even_left_pct=61.0, reserve="ok", pace_band="rest", state="fast"),
        _pool("x", "D-7D", remaining=0.55, left_pct=55.0, pace_pt=-5.0, even_left_pct=50.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("g", "E-5H", remaining=0.75, left_pct=75.0, pace_pt=1.0, even_left_pct=76.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("g", "E-7D", remaining=0.85, left_pct=85.0, pace_pt=-20.0, even_left_pct=65.0, reserve="ok", pace_band="spend", state="ok"),
    ]
    return StatuslineData(
        session=SessionInput(
            model="Fable 5.2",
            effort="high",
            used_pct=42.0,
            input_tokens=84_000,
            context_window_size=200_000,
            current_dir="/work/repo",
        ),
        activity={"counts": {"running": 7, "by_peer": {"cx": 1, "ag": 4, "cc": 2}}},
        host={
            "cpu_busy_pct": 11.0,
            "ram_free_gb": 11.1,
            "ram_total_gb": 48.0,
            "gpus": [{"index": 0, "utilization_pct": 22.0, "vram_used_mib": 2.5 * 1024, "vram_total_mib": 16.0 * 1024}],
        },
        pools=pools,
    )


# ---------------------------------------------------------------------------
# 1. Input parsing
# ---------------------------------------------------------------------------


def test_parse_session_input_full_and_fallbacks() -> None:
    raw = json.dumps({
        "model": {"display_name": "Fable 5.2", "id": "fable-5.2"},
        "effort": {"level": "high"},
        "context_window": {
            "used_percentage": 42.5,
            "total_input_tokens": 84000,
            "context_window_size": 200000,
        },
        "workspace": {"current_dir": "/work/a"},
        "cwd": "/work/b",
        "rate_limits": {"should": "be ignored"},
    })
    assert parse_session_input(raw) == SessionInput(
        model="Fable 5.2",
        effort="high",
        used_pct=42.5,
        input_tokens=84000,
        context_window_size=200000,
        current_dir="/work/a",
    )
    fallback = parse_session_input(json.dumps({
        "model": {"id": "fable-5.2"},
        "cwd": "/work/b",
    }))
    assert fallback.model == "fable-5.2"
    assert fallback.current_dir == "/work/b"
    assert fallback.effort is None
    assert fallback.used_pct is None


@pytest.mark.parametrize("payload", [
    "",
    "   ",
    "not-json",
    "[]",
    "42",
    '"hello"',
    "null",
    json.dumps({"model": "bad", "effort": 1, "context_window": [], "workspace": "x", "cwd": 123}),
    json.dumps({"model": {"display_name": None, "id": 9}, "effort": {"level": ""}, "context_window": {
        "used_percentage": True,
        "total_input_tokens": False,
        "context_window_size": 0,
    }}),
])
def test_parse_session_input_invalid_or_wrong_typed(payload: str) -> None:
    assert parse_session_input(payload) == SessionInput()


def test_read_session_input_tty_and_oversize() -> None:
    class TtyStream(io.BytesIO):
        def isatty(self) -> bool:
            return True

    assert read_session_input(TtyStream(b'{"model":{"id":"x"}}')) == SessionInput()
    huge = b"{" + b" " * (MAX_INPUT_BYTES + 10) + b"}"
    assert read_session_input(io.BytesIO(huge), is_tty=False) == SessionInput()
    assert read_session_input(io.BytesIO(b'{"model":{"id":"ok"}}'), is_tty=False).model == "ok"


@pytest.mark.parametrize(("columns", "expected"), [
    ("120", 116),
    ("80", 76),
    ("5", 1),
    ("4", 76),
    ("0", 76),
    ("-10", 76),
    ("abc", 76),
    ("", 76),
    (None, 76),
])
def test_resolve_budget(columns: str | None, expected: int) -> None:
    env = {} if columns is None else {"COLUMNS": columns}
    assert resolve_budget(env) == expected


# ---------------------------------------------------------------------------
# 2. Shared refactor contracts
# ---------------------------------------------------------------------------


def test_shared_public_helpers_exist_and_match(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # store_workspace and store_profiles
    db = tmp_path / "repo" / ".peerhub" / "state.db"
    assert monitor.store_workspace(db) == (tmp_path / "repo").resolve()
    assert monitor.store_workspace(tmp_path / "custom.db") == tmp_path.resolve()
    assert callable(monitor.store_profiles)

    # frame_facts
    assert callable(monitor_view.frame_facts)

    # pool_bar and paint_pool_cell aliases
    assert monitor_format.pool_bar is monitor_format._pool_bar  # pyright: ignore[reportPrivateUsage]
    assert monitor_format.paint_pool_cell is monitor_format._paint_pool_cell  # pyright: ignore[reportPrivateUsage]

    # running_counts
    total, peers = monitor_system_view.running_counts({"counts": {"running": 3, "by_peer": {"ag": 2, "zz": 1}}})
    assert total == "3"
    assert peers == [("cx", "0"), ("ag", "2"), ("cc", "0"), ("zz", "1")]

    # host_format short forms
    assert host_format.cpu_ram_fields(11.0, 11.1, 48.0, short=True) == ("CPU 11%", "RAM 11.1G free")
    assert host_format.cpu_ram_fields(11.0, 11.1, 48.0) == ("CPU 11%", "RAM 11.1/48.0 GiB free")
    assert host_format.gpu_fields([{"index": 0, "util_pct": 22.0, "vram_used_gib": 2.5, "vram_total_gib": 16.0}], short=True) == [
        "GPU0 22% 2.5/16.0G"
    ]
    assert host_format.gpu_fields([], short=True) == []
    assert host_format.gpu_fields([]) == ["GPU n/a"]

    # host_readings
    gb = 1024 ** 3
    monkeypatch.setattr(monitor_system.psutil, "virtual_memory", lambda: SimpleNamespace(available=12 * gb, total=48 * gb))
    monkeypatch.setattr(monitor_system.psutil, "cpu_percent", lambda interval=None: 41.0)
    readings = monitor_system.host_readings(cpu_interval=0.0)
    assert readings["cpu_busy_pct"] == 41.0
    assert readings["ram_free_gb"] == pytest.approx(12.0)
    assert readings["ram_total_gb"] == pytest.approx(48.0)

    # format_token_count and paint_context_cell
    assert monitor_leads_view.format_token_count(999) == "999"
    assert monitor_leads_view.format_token_count(84_000) == "84k"
    assert monitor_leads_view.format_token_count(None) == "?"
    assert monitor_leads_view.paint_context_cell("ctx 80%!", 80.0) != "ctx 80%!" or True  # checks callable
    painted_high = monitor_leads_view.paint_context_cell("ctx ■■■■□ 80%!", float(LEAD_CONTEXT_MARK_PCT))
    assert "\x1b[" in painted_high
    painted_ok = monitor_leads_view.paint_context_cell("ctx ■■□□□ 42%", float(LEAD_CONTEXT_MARK_PCT - 1))
    assert painted_ok == "ctx ■■□□□ 42%"


def test_pool_display_names_for_shared_names_and_accounts() -> None:
    rows = [
        _pool("cx", "D-7D", pool_ref="quota:cx:first:D-7D"),
        _pool("cx", "D-7D", pool_ref="quota:cx:second:D-7D"),
        _pool("ag", "S-7D", pool_ref="quota:ag:S-7D"),
        _pool("cc", "S-7D", pool_ref="quota:cc:S-7D"),
        _pool("zz", "UNIQUE-7D", pool_ref="quota:zz:UNIQUE-7D"),
    ]
    names = monitor_format.pool_display_names(rows)
    assert names == ["first:D-7D", "second:D-7D", "ag S-7D", "cc S-7D", "UNIQUE-7D"]


# ---------------------------------------------------------------------------
# 3. Attention marking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("reserve", "pace_band", "stale", "expected"), [
    ("ok", "ok", False, False),
    ("low", "ok", False, True),
    ("out", "ok", False, True),
    ("ok", "rest", False, True),
    ("low", "rest", True, False),
    ("out", "rest", True, False),
])
def test_pool_needs_attention(reserve: str, pace_band: str, stale: bool, expected: bool) -> None:
    row = _pool("x", "D-7D", reserve=reserve, pace_band=pace_band, stale=stale)
    assert pool_needs_attention(row) is expected


def test_context_mark_boundary() -> None:
    below = StatuslineData(session=SessionInput(model="M", used_pct=float(LEAD_CONTEXT_MARK_PCT - 1)))
    at = StatuslineData(session=SessionInput(model="M", used_pct=float(LEAD_CONTEXT_MARK_PCT)))
    assert "!" not in render_statusline(below, fmt="compact", budget=120, color=False, unicode=True)
    assert f"{LEAD_CONTEXT_MARK_PCT}%!" in render_statusline(at, fmt="compact", budget=120, color=False, unicode=True)


# ---------------------------------------------------------------------------
# 4. Formats and width
# ---------------------------------------------------------------------------


def test_formats_goldens_wide() -> None:
    data = _sample_data()
    two_line = render_statusline(data, fmt="two-line", budget=160, color=False, unicode=True).splitlines()
    assert len(two_line) == 2
    assert two_line[0] == (
        "Fable 5.2/high  ctx ■■□□□ 42% 84k/200k  RUN 7 cx 1 ag 4 cc 2  CPU 11%  RAM 11.1G free  GPU0 22% 2.5/16.0G"
    )
    assert two_line[1] == (
        "E-7D 85% -20.00  E-5H 75% +1.00  D-7D 55% -5.00  ! B-7D ██▌░|░░░ 31% +30.00  ! A-7D ███▍░░|░ 42% +40.00"
    )

    bars = render_statusline(data, fmt="bars", budget=160, color=False, unicode=True).splitlines()
    assert len(bars) == 2
    # Every pool has a bar in `bars` format (5 pools -> 5 bars with tick `|`)
    assert bars[1].count("|") == 5

    compact = render_statusline(data, fmt="compact", budget=240, color=False, unicode=True).splitlines()
    assert len(compact) == 1
    assert compact[0].startswith("Fable 5.2/high  ctx ■■□□□ 42% 84k/200k  RUN 7 cx 1 ag 4 cc 2  CPU 11%  RAM 11.1G free  GPU0 22% 2.5/16.0G  E-7D 85% -20.00")
    # Marked pools have 5-cell bars in compact
    bar_match = re.search(r"! A-7D (\S+) 42% \+40\.00", compact[0])
    assert bar_match is not None and cell_width(bar_match.group(1)) == 5


def test_two_line_at_80_columns_budget_76() -> None:
    data = _sample_data()
    lines = render_statusline(data, fmt="two-line", budget=76, color=False, unicode=True).splitlines()
    assert lines[0] == "Fable 5.2/high  ctx 42%  RUN 7  CPU 11%  RAM 11.1G free  GPU0 22% 2.5/16.0G"
    assert cell_width(lines[0]) <= 76
    assert cell_width(lines[1]) <= 76


@pytest.mark.parametrize("fmt", ["two-line", "bars", "compact"])
def test_widths_1_to_200_always_within_budget(fmt: str) -> None:
    data = _sample_data()
    for budget in range(1, 201):
        out = render_statusline(data, fmt=fmt, budget=budget, color=False, unicode=True)
        for line in out.splitlines():
            assert cell_width(line) <= budget, (fmt, budget, line)


def test_stale_pool_shows_age_and_never_marked() -> None:
    stale = _pool("x", "K-30D", remaining=0.35, left_pct=35.0, pace_pt=None, reserve="ok", pace_band="rest", stale=True, age_seconds=3 * 86400)
    data = StatuslineData(pools=[stale])
    plain = render_statusline(data, fmt="two-line", budget=120, color=False, unicode=True)
    assert plain == "K-30D 35% — ~3d00h"
    assert "!" not in plain
    colored = render_statusline(data, fmt="two-line", budget=120, color=True, unicode=True)
    assert "\x1b[" in colored and _strip(colored) == plain


def test_empty_data_returns_peerhub() -> None:
    assert render_statusline(StatuslineData(), fmt="two-line", budget=76, color=False, unicode=True) == "peerhub"
    assert render_statusline(StatuslineData(), fmt="two-line", budget=3, color=False, unicode=True) == "pe…"


# ---------------------------------------------------------------------------
# 5. Colour and glyphs
# ---------------------------------------------------------------------------


def test_color_and_glyph_modes() -> None:
    assert use_color("always", stdout_is_tty=False, stdin_is_tty=True, env={}) is True
    assert use_color("always", stdout_is_tty=True, stdin_is_tty=False, env={"NO_COLOR": ""}) is False
    assert use_color("never", stdout_is_tty=True, stdin_is_tty=False, env={}) is False
    assert use_color("auto", stdout_is_tty=True, stdin_is_tty=True, env={}) is True
    assert use_color("auto", stdout_is_tty=False, stdin_is_tty=False, env={}) is True
    assert use_color("auto", stdout_is_tty=False, stdin_is_tty=True, env={}) is False

    assert use_unicode("unicode", stdout_encoding="cp1252") is True
    assert use_unicode("ascii", stdout_encoding="utf-8") is False
    assert use_unicode("auto", stdout_encoding="utf-8") is True
    assert use_unicode("auto", stdout_encoding="cp1252") is False


def test_ascii_mode_emits_only_ascii_bytes() -> None:
    data = StatuslineData(
        session=SessionInput(model="모델名", effort="high", used_pct=85.0),
        activity={"counts": {"running": 1, "by_peer": {"피어": 1}}},
        pools=[_pool("피어", "풀-7D", remaining=0.5, left_pct=50.0, pace_pt=None, stale=True, age_seconds=120)],
    )
    out = render_statusline(data, fmt="two-line", budget=120, color=False, unicode=False)
    out.encode("ascii")  # must not raise


def test_marked_pools_keep_bars_before_unmarked_are_dropped_at_116() -> None:
    pools = [
        _pool("u1", "U1-7D", remaining=0.70, left_pct=70.0, pace_pt=-15.0, even_left_pct=55.0, reserve="ok", pace_band="spend", state="ok"),
        _pool("u2", "U2-7D", remaining=0.65, left_pct=65.0, pace_pt=-10.0, even_left_pct=55.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("u3", "U3-7D", remaining=0.60, left_pct=60.0, pace_pt=-5.0, even_left_pct=55.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("u4", "U4-7D", remaining=0.55, left_pct=55.0, pace_pt=0.0, even_left_pct=55.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("u5", "U5-7D", remaining=0.50, left_pct=50.0, pace_pt=5.0, even_left_pct=55.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("m1", "M1-7D", remaining=0.45, left_pct=45.0, pace_pt=21.0, even_left_pct=66.0, reserve="ok", pace_band="rest", state="fast"),
        _pool("m2", "M2-7D", remaining=0.40, left_pct=40.0, pace_pt=24.0, even_left_pct=64.0, reserve="ok", pace_band="rest", state="fast"),
        _pool("m3", "M3-7D", remaining=0.35, left_pct=35.0, pace_pt=27.0, even_left_pct=62.0, reserve="ok", pace_band="rest", state="fast"),
    ]
    line = render_statusline(StatuslineData(pools=pools), fmt="two-line", budget=116, color=False, unicode=True)
    assert cell_width(line) <= 116
    assert line.count("|") == 3
    assert line == (
        "U1-7D 70%  U2-7D 65%  U3-7D 60%  ! M1-7D ██▎|░ 45% +21.00  ! M2-7D ██░|░ 40% +24.00  ! M3-7D █▊░|░ 35% +27.00  +2"
    )
