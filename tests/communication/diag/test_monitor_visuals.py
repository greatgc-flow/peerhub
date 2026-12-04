"""Monitor visuals: compact LEFT, finer bars, the usable line and a denser expand view."""
from __future__ import annotations

from copy import deepcopy

import pytest

from peerhub.cli import monitor_format
from peerhub.cli.monitor_leads_view import compact_leads, plain_leads, rich_leads
from peerhub.cli.monitor_recent_view import _recent_expand_lines  # pyright: ignore[reportPrivateUsage]
from peerhub.cli.monitor_sections import group_lines
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.cli.quota_format import BAR_CELLS, EIGHTHS, format_left_percent, quota_bar
from tests.communication.diag.test_monitor_plain_golden import empty_payload, full_payload

USABLE = [dict(profile="cx.effort", n=52, usable=51, failed=1, open=0, usable_pct=51 / 52 * 100, input_per_usable=1_900_000),
          dict(profile="ag.neon", n=30, usable=28, failed=2, open=0, usable_pct=28 / 30 * 100, input_per_usable=25_400)]


@pytest.mark.parametrize("expand", [False, True])
def test_both_lead_layouts_survive_oversized_context_counts(expand):
    data = {"leads": [{"label": "lead", "session": {
        "state": "busy", "context_tokens": 10**400, "context_window": 10**400, "context_pct": 100.0,
    }}]}
    if expand:
        lines = plain_leads(data, 0, 120, False, None)
        assert any("lead" in row and "busy" in row for row in lines)
        assert any("ctx ##### 100%!" in row for row in lines)
        assert any("100%!" in row for row in rich_leads(data, 0, 120, False, False, None))
    else:
        lines, count = compact_leads({"activity": {"data": data}}, 0, 120, False)
        assert count == 1 and lines and any("lead" in row and "ctx ##### 100%!" in row for row in lines)


def test_left_uses_up_to_two_decimals_and_preserves_tiny_positive_reserves() -> None:
    assert [format_left_percent(value) for value in (0, -0.0, 1e-18, 0.0004, 0.001, 0.86836, 0.97, 1)] == [
        "0%", "0%", "<0.01%", "0.04%", "0.1%", "86.84%", "97%", "100%"]


@pytest.mark.parametrize("expand", [False, True])
def test_monitor_left_step_legend_names_each_displayed_pool_once(expand):
    from tests.communication.diag.test_monitor_activity_view import pool
    from tests.communication.diag.test_monitor_plain_golden import quiet_payload

    payload = quiet_payload()
    observations = payload["groups"]["capacity"]["data"]["observations"]
    for reading in observations:
        reading["last_measurements"]["remaining_step"] = 0.01
    observations.append(pool("ag", "G-7D", 0.86836))
    screen = render_grouped_frame(payload, view="plain", unicode=False, width=120, expand=expand)
    assert screen.count("LEFT step 1%: C-7D, X-7D") == 1
    assert "63%" in screen and "63.0%" not in screen
    assert "86.84%" in screen
    for reading in observations:
        reading["last_measurements"].pop("remaining_step", None)
    assert "LEFT step" not in render_grouped_frame(payload, view="plain", unicode=False, width=120, expand=expand)


@pytest.mark.parametrize("expand", [False, True])
@pytest.mark.parametrize("width,shows_left", [(18, False), (60, True)])
def test_monitor_step_legend_yields_with_pool_notes(expand, width, shows_left):
    from tests.communication.diag.test_monitor_plain_golden import quiet_payload

    payload = quiet_payload()
    for reading in payload["groups"]["capacity"]["data"]["observations"]:
        reading["last_measurements"]["remaining_step"] = .01
    screen = render_grouped_frame(payload, view="plain", unicode=False, width=width, expand=expand)
    heading = next(line for line in screen.splitlines() if line.startswith("POOLS"))
    assert ("LEFT" in heading) == shows_left
    assert "LEFT step" not in screen
    assert all(len(line) < width for line in screen.splitlines())


@pytest.mark.parametrize("expand", [False, True])
def test_monitor_drops_step_legend_when_its_only_row_is_popped(expand):
    from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, _item
    from tests.communication.diag.test_monitor_pool_health import frame, pool_cells

    readings = [_item("ag", pool, .7, span=7 * DAY, elapsed=HOUR)
                for pool in ("A-7D", "B-7D", "G-7D", "3P-7D", "Q-7D")]
    quota = _item("cx", "X-7D", .6, span=7 * DAY, elapsed=HOUR)
    quota["payload"]["remaining_step"] = .01
    payload = frame(*readings, quota)
    options = {"view": "plain", "unicode": False, "width": 120, "expand": expand}
    short = render_grouped_frame(payload, height=10, **options)
    assert "LEFT" in next(line for line in short.splitlines() if line.startswith("POOLS "))
    assert not pool_cells(short, "X-7D")
    assert "LEFT step" not in short
    assert len(short.splitlines()) <= 9
    full = render_grouped_frame(payload, **options)
    assert any("X-7D" in line and "60%" in line for line in full.splitlines())
    assert "LEFT step 1%: X-7D" in full


def test_parent_bar_resolves_eighths_child_and_plain_keep_whole_cells() -> None:
    assert monitor_format.BAR_MIDDLE_CELLS == 24 and BAR_CELLS == 8 and monitor_format.BAR_MAX_CELLS == 40
    assert quota_bar(0.52, 24, True, fine=True) == "[" + "█" * 12 + "▌" + "░" * 11 + "]"
    assert quota_bar(0.52, 24, True, 0.54, fine=True) == "[" + "█" * 12 + "|" + "░" * 11 + "]"  # the tick wins
    assert not set(quota_bar(0.52, 24, True, child=True, fine=True)) & set(EIGHTHS)
    assert quota_bar(0.52, 24, False, fine=True) == "[" + "#" * 12 + "." * 12 + "]"
    assert quota_bar(1, 24, True, fine=True) == "[" + "█" * 24 + "]" and quota_bar(0, 24, True, fine=True) == "[" + "░" * 24 + "]"


def test_both_views_show_the_usable_line_under_recent() -> None:
    for expand, make in ((False, empty_payload), (True, full_payload)):  # payloads whose frames print RECENT
        payload = deepcopy(make())
        payload["_usable_rows"] = deepcopy(USABLE)
        lines = render_grouped_frame(payload, view="plain", unicode=False, width=120, expand=expand).splitlines()
        recent = next(index for index, line in enumerate(lines) if line.startswith("RECENT"))
        assert lines[recent + 1] == "usable 24h (failed/asks, in/ok): cx.effort 98% 1/52 1.9M | ag.neon 93% 2/30 25k", expand
        assert not any(line.startswith("usable 24h") for line in
                       render_grouped_frame(deepcopy(make()), view="plain", unicode=False, width=120,
                                            expand=expand).splitlines())  # no rows, no line


def test_expanded_recent_names_the_outcome_syntax_once_and_keeps_each_ask_id() -> None:
    rows = [{"state": "ok", "peer": "cx", "name": f"s{index}", "_ask_id": f"rec-{index:04d}"} for index in range(3)]
    lines = _recent_expand_lines(rows, 120, False, None)
    assert sum("peerhub outcome" in line for line in lines) == 1
    assert all(any(f"rec-{index:04d}" in line for line in lines) for index in range(3))


def test_expanded_sessions_and_usage_are_summarized_with_the_heaviest_three() -> None:
    sessions = [{"peer_id": "cx", "state": "ACTIVE", "handle": f"sess_{index}", "generation": 1 + index % 2, "uses": index,
                 "telemetry": {"usage": {"normalized": {"provider_input_tokens": 1000 * index, "cached_input_tokens": 500 * index}}}}
                for index in range(1, 8)]
    rows, _ = group_lines("sessions", {"data": {"items": sessions}}, width=120, unicode=False, expand=True)
    assert rows[0] == "cx: 7 sampled | 4 resumed (gen > 1)"
    assert [row.split(" | ")[1] for row in rows[1:4]] == ["sess_7", "sess_6", "sess_5"] and rows[4] == "+4 sessions in --json"
    usage, _ = group_lines("usage", {"data": {"sessions": [{"peer_id": "cx", "handle": item["handle"],
                                                            "telemetry": item["telemetry"]["usage"]} for item in sessions]}},
                           width=120, unicode=False, expand=True)
    heaviest = [row for row in usage if row.startswith("heaviest ")]
    assert [row.split()[2].rstrip(":") for row in heaviest] == ["sess_7", "sess_6", "sess_5"]


def test_every_hyperlink_carries_a_stable_id_so_terminals_reuse_its_entry() -> None:
    """A monitor left open for days rewrote linked rows every second; without an id, xterm.js (VS Code) kept a new
    link entry per write and the terminal slowed down."""
    from peerhub.cli.monitor_links import osc_link, osc_open

    first, again = osc_link("https://x.test/docs#a", "A"), osc_link("https://x.test/docs#a", "again")
    assert first.startswith("\x1b]8;id=ph") and first.split(";")[1] == again.split(";")[1]
    assert osc_link("https://x.test/docs#b", "B").split(";")[1] != first.split(";")[1]
    assert first == osc_open("https://x.test/docs#a") + "A\x1b]8;;\x1b\\"


def test_an_exhausted_bar_stays_bold_red_without_a_filled_cell() -> None:
    from peerhub.cli.monitor_format import _paint_bar  # pyright: ignore[reportPrivateUsage]
    from peerhub.cli.monitor_layout import RICH_SGR

    painted = _paint_bar("░░░░|░░░", "out")
    assert f"\x1b[{RICH_SGR['out']}m░░░░\x1b[0m" in painted and f"\x1b[{RICH_SGR['dim']}m" not in painted


def test_a_failed_usable_read_is_not_cached(monkeypatch, tmp_path) -> None:
    from peerhub.cli import monitor
    from peerhub.extensions import profile_stats

    store = tmp_path / "core.db"
    store.write_bytes(b"")
    calls = []

    def flaky(path):
        calls.append(path)
        if len(calls) == 1:
            raise __import__("sqlite3").OperationalError("database is locked")
        return [{"profile": "p"}]

    monkeypatch.setattr(profile_stats, "usable_by_profile", flaky)
    monitor._usable_rows_cached.cache_clear()  # pyright: ignore[reportPrivateUsage]
    assert monitor._usable_rows(store) == []  # pyright: ignore[reportPrivateUsage]
    assert monitor._usable_rows(store) == [{"profile": "p"}]  # pyright: ignore[reportPrivateUsage]
