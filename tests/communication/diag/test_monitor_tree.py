"""Presentation-only quota trees, traffic lights and persistent ASCII selection."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import re
from typing import Any

import pytest

from peerhub._console import ANSI_ESCAPE
from peerhub.cli import monitor_format, monitor_layout, monitor_links, monitor_view as mv
from peerhub.cli.monitor import register_monitor_parser, validate_monitor_args
from peerhub.cli.quota_format import format_left_percent
from peerhub.core.quota_policy import LOW_QUOTA_FRACTION


def frame_for(members: dict[str, list[str]]) -> dict[str, Any]:
    pools = sorted({pool for names in members.values() for pool in names})
    return {"status": "OK", "read_at": 1000, "selected_groups": ["capacity"],
            "configured_profiles": [{"profile": name, "fields": {"pools": {"value": names}}}
                                    for name, names in members.items()],
            "groups": {"capacity": {"status": "OK", "data": {"observations": [
                {"peer_id": "cc", "pool_ref": f"quota:cc:{pool}", "state": "MEASURED",
                 "age_seconds": 10, "ttl_seconds": 300,
                 "measurements": {"remaining_fraction": (i + 1) / 10, "reset_in_seconds": 9000},
                 "projection": {"state": "on_pace", "pace_pt": -2.5}}
                for i, pool in enumerate(pools)]}}}}


def pool_lines(screen: str) -> list[str]:
    """Select table rows, excluding the inline evidence and POOLS notes."""
    return [line for line in screen.splitlines() if re.search(
        r"^ (?:\w+ +| +)?(?:[└├]─ |[\x60|]- )?(?:[\w:-]+:)?(?:C|F|X)-\d+[HD] {2,}",
        ANSI_ESCAPE.sub("", line))]


def _view(expand: bool) -> str:
    return "plain" if expand else "rich"


EXPAND_ONLY = pytest.mark.parametrize("expand", [True])


@EXPAND_ONLY
@pytest.mark.parametrize("unicode", [False, True])
def test_weekly_family_nests_short_window_and_limited_pool(expand: bool, unicode: bool) -> None:
    frame = frame_for({"cc.effort": ["C-5H", "C-7D", "C-30D"],
                       "cc.fable": ["C-5H", "C-7D", "C-30D", "F-7D"]})
    screen = mv.render_grouped_frame(frame, view="plain", unicode=unicode, width=180, expand=expand)
    rows = pool_lines(screen)
    assert len(rows) == 4
    assert [re.search(r"[CF]-\d+[HD]", row)[0] for row in rows] == ["C-30D", "C-7D", "C-5H", "F-7D"]  # type: ignore[index]
    tee, end = ("├─", "└─") if unicode else ("|-", "`-")
    assert rows[0].startswith(" cc C-30D") and rows[1].startswith(" cc C-7D")
    assert tee + " C-5H" in rows[2] and end + " F-7D" in rows[3]
    assert rows[2].index("C-5H") == rows[3].index("F-7D") > rows[1].index("C-7D")
    assert "limited by C-7D (own 40%)" in rows[3]
    assert re.search(r"  parent C-7D [·|] own 40% left", screen)


@pytest.mark.parametrize("members,expected", [
    ({"cc.a": ["C-7D", "C-5H"], "cc.b": ["C-7D", "F-7D"], "cc.c": ["F-7D"]}, ["C-7D", "C-5H", "F-7D"]),
    ({"cc.a": ["C-7D", "C-5H"], "cc.b": ["C-30D", "C-5H"]}, ["C-30D", "C-7D", "C-5H"]),
])
def test_crossing_profiles_keep_short_windows_with_their_weekly_family(members: dict[str, list[str]], expected: list[str]) -> None:
    frame = frame_for(members)
    for expand in (False, True):
        screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=180, expand=expand)
        rows = pool_lines(screen)
        assert any("\x60- C-5H" in row for row in rows)
        assert all(row.startswith(" cc ") for row in rows if "C-5H" not in row)
        assert [re.search(r"[CF]-\d+[HD]", row)[0] for row in rows] == expected  # type: ignore[index]


@pytest.mark.parametrize("expand", [False, True])
def test_equal_sets_equal_windows_are_roots_without_name_tiebreak(expand: bool) -> None:
    frame = frame_for({"cc.a": ["C-7D", "F-7D"]})
    rows = pool_lines(mv.render_grouped_frame(frame, view=_view(expand), unicode=False, expand=expand, width=180))
    assert len(rows) == 2 and all("|-" not in row and "`-" not in row for row in rows)


@EXPAND_ONLY
def test_short_window_uses_its_weekly_family_when_profiles_are_tied(expand: bool) -> None:
    frame = frame_for({"cc.a": ["C-5H", "C-7D", "F-7D"]})
    rows = pool_lines(mv.render_grouped_frame(frame, view=_view(expand), unicode=False, expand=expand, width=180))
    assert len(rows) == 3
    assert " cc C-7D" in rows[0] and "\x60- C-5H" in rows[1] and " cc F-7D" in rows[2]


@EXPAND_ONLY
def test_short_window_without_a_weekly_family_stays_a_root(expand: bool) -> None:
    frame = frame_for({"cc.a": ["C-5H", "C-30D", "F-7D"], "cc.b": ["F-7D"]})
    rows = pool_lines(mv.render_grouped_frame(frame, view=_view(expand), unicode=False, expand=expand, width=180))
    assert [re.search(r"[CF]-\d+[HD]", row)[0] for row in rows] == ["C-30D", "C-5H", "F-7D"]  # type: ignore[index]
    assert all(row.startswith(" cc ") for row in rows)


@EXPAND_ONLY
def test_weekly_family_rows_use_shared_cells(expand: bool) -> None:
    frame = frame_for({"cc.a": ["C-7D", "C-5H"], "cc.b": ["C-7D", "F-7D"], "cc.c": ["F-7D"]})
    rows = pool_lines(mv.render_grouped_frame(frame, view="plain", unicode=False, width=180, expand=expand))
    # C1/G: the unanchored fixture has reserve and reset. M5 lists configured profiles.
    expected = [("C-7D", "ok", "20%", "claude: cc.a,cc.b"),
                ("C-5H", "low", "10%!", "claude: cc.a"),
                ("F-7D", "ok", "30%", "fable: cc.b,cc.c")]
    assert len(rows) == len(expected)
    for row, (pool, state, left, family) in zip(rows, expected):
        assert {pool, state, left, f"{monitor_format.missing_pool_fact(False)}/2h30m"} <= set(row.split()) and family in row


@pytest.mark.parametrize("expand", [False, True])
def test_tree_keeps_each_pools_own_capacity_and_encoding_width(expand: bool) -> None:
    frame = frame_for({"cc.a": ["C-5H", "C-7D", "C-30D"]})
    ascii_rows = pool_lines(mv.render_grouped_frame(frame, view="plain", unicode=False, width=180, expand=expand))
    rich_rows = pool_lines(mv.render_grouped_frame(frame, view=_view(expand), unicode=True, width=180, expand=expand))
    for pool, value in (("C-30D", "10%"), ("C-5H", "20%"), ("C-7D", "30%")):
        row = next(row for row in ascii_rows if pool in row)
        assert value in [cell.rstrip("!") for cell in row.split()]
        assert value in [cell.rstrip("!") for cell in next(row for row in rich_rows if pool in row).split()]
    # P21: the compact rich rows carry the state glyph and the bar, so the width parity of the two glyph sets is
    # checked inside one view (the plain --expand rows are the same with either glyph set).
    same_view = pool_lines(mv.render_grouped_frame(frame, view=_view(expand), unicode=False, width=180, expand=expand))
    assert [monitor_layout.cell_width(row) for row in rich_rows] == [monitor_layout.cell_width(row) for row in same_view]
    if expand:
        assert same_view == ascii_rows


@EXPAND_ONLY
def test_retired_pools_are_hidden_in_quota(expand: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-5H", "C-7D", "C-30D"]})
    for item in frame["groups"]["capacity"]["data"]["observations"]:
        if not item["pool_ref"].endswith("C-7D"):
            item.update(state="ABSENT", reason="not reported by provider", display_retired=True, display_plan="pro")
    screen = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=expand)
    assert all(name not in screen for name in ("C-5H", "C-30D", "not reported by plan"))


@EXPAND_ONLY
@pytest.mark.parametrize("width", [20, 40, 60, 80, 100])
def test_hidden_unavailable_children_preserve_quota_numbers(expand: bool, width: int) -> None:
    frame = frame_for({"cc.a": ["C-7D", "C-5H"], "cc.b": ["C-7D", "C-30D"]})
    # Disjoint child sets; both have the one inclusion-minimal parent C-7D.
    frame["configured_profiles"][1]["fields"]["pools"]["value"][-1] = "F-7D"
    observations = frame["groups"]["capacity"]["data"]["observations"]
    for item in observations:
        if item["pool_ref"].endswith("C-30D"):
            item["pool_ref"] = "quota:cc:F-7D"
        if not item["pool_ref"].endswith("C-7D"):
            item.update(state="ABSENT", reason="not reported by provider", measurements=None)
    before = json.dumps(frame, sort_keys=True)
    screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=width, expand=expand)
    for pool in ("C-5H", "F-7D"):
        assert all(pool not in row for row in pool_lines(screen))
        assert pool in screen  # the absent-window reason is available under POOLS
    assert "30%" in screen if width >= 60 else True  # narrower expanded tables may drop REM whole
    assert all(monitor_layout.cell_width(line) < width for line in screen.splitlines())
    assert json.dumps(frame, sort_keys=True) == before


@EXPAND_ONLY
@pytest.mark.parametrize("with_peers", [False, True])
def test_expanded_pools_stay_dense_and_label_each_family_root(expand: bool, with_peers: bool) -> None:
    frame = frame_for({"cc.a": ["C-5H", "C-7D"]})
    rows = frame["groups"]["capacity"]["data"]["observations"]
    rows.extend([{**item, "peer_id": "cx", "pool_ref": item["pool_ref"].replace("cc:C", "cx:X")} for item in rows[:]])
    frame["configured_profiles"].append({"profile": "cx.a", "fields": {"pools": {"value": ["X-5H", "X-7D"]}}})
    if with_peers:
        frame["selected_groups"].append("peers")
        frame["groups"]["peers"] = {"status": "OK", "data": {"peers": [
            {"peer_id": peer} for peer in ("cc", "cx")]}}
    full = mv.render_grouped_frame(frame, view="plain", unicode=False, width=100, height=200, expand=expand)
    lines = [line for line in full.splitlines() if not line.startswith(f"{monitor_links.GUIDE_TEXT}: ")]
    pools = pool_lines(full)
    assert len(pools) == 4 and "\n\n" not in full
    assert pools[0].startswith(" cc C-7D") and pools[2].startswith(" cx X-7D")
    assert all("\x60-" in pools[i] for i in (1, 3))
    for height in range(len(lines) + 2, 3, -1):
        screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=100, height=height, expand=expand)
        assert len(screen.splitlines()) < height
        kept = [line for line in screen.splitlines()
                if not line.startswith(("+", "Coverage:", f"{monitor_links.GUIDE_TEXT}: "))]
        body = [line for line in lines if not line.startswith("Coverage:")]
        if 9 + monitor_layout.FRAME_TRAILING_ROWS < height and kept != body:
            assert "rows hidden" in screen
        original = iter(body)
        assert all(line in original for line in kept)


@pytest.mark.parametrize("reason,detail", [
    ("disabled by provider", "disabled by provider"),
    ("not reported by provider; plan=pro", "not reported (plan pro)"),
])
def test_expanded_unavailable_child_has_a_note_without_a_table_row(reason: str, detail: str) -> None:
    frame = frame_for({"cc.a": ["C-7D", "C-5H"], "cc.b": ["C-7D", "C-5H", "F-7D"]})
    item = next(item for item in frame["groups"]["capacity"]["data"]["observations"]
                if item["pool_ref"].endswith("F-7D"))
    item.update(state="ABSENT", reason=reason, measurements=None)
    screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=180, expand=True)
    assert all("F-7D" not in row for row in pool_lines(screen))
    assert f"cc F-7D {detail}" in screen


@pytest.mark.parametrize("state", ["mystery", "UNAVAILABLE"])
def test_c1_unmeasured_zero_uses_unknown_state_and_dim_colour(state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-5H"]})
    frame["groups"]["capacity"]["data"]["observations"][0].update(
        state=state, last_measurements={"remaining_fraction": 0})
    screen = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=True)
    assert screen.count(f"\x1b[{monitor_layout.RICH_SGR['dim']}m○ ?\x1b[0m") == 1


@pytest.mark.parametrize("expand", [False, True])
def test_c1_explicit_stale_without_ttl_keeps_the_stale_reserve(expand: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-5H"]})
    item = frame["groups"]["capacity"]["data"]["observations"][0]
    item.update(state="STALE", ttl_seconds=None, last_measurements={"remaining_fraction": 0})
    screen = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=expand)
    assert f"\x1b[{monitor_layout.RICH_SGR['out']}m" not in screen
    assert screen.count(f"\x1b[{monitor_layout.RICH_SGR['dim']}m○ aged\x1b[0m") == 1
    if expand:
        assert "last observed: cc:C-5H" in screen
        assert screen.count("next: peerhub observation refresh") == 1
        assert "next: peerhub observation refresh --peers cc" in screen


@pytest.mark.parametrize("reset,elapsed", [(0, 0), (10, 10)])
def test_measurement_at_reset_time_colour_matches_between_views(
        reset: int, elapsed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-5H", "C-7D"]})
    item = frame["groups"]["capacity"]["data"]["observations"][0]
    item["measurements"]["reset_in_seconds"] = reset
    frame["display_elapsed_seconds"] = elapsed
    cell = f"\x1b[{monitor_layout.RICH_SGR['dim']}mreset · refresh pending\x1b[0m"
    for expand in (False, True):
        screen = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=expand)
        assert screen.count(cell) == screen.count("C-5H") == 1


@pytest.mark.parametrize("expand", [False, True])
def test_unavailable_root_has_no_marker(expand: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-5H"]})
    frame["groups"]["capacity"]["data"]["observations"][0].update(
        state="ABSENT", reason="not reported by provider", measurements=None)
    screen = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=expand)
    assert "POOLS 0" in ANSI_ESCAPE.sub("", screen) and not pool_lines(screen)
    assert ("C-5H" in screen) == expand


def parse_monitor(argv: list[str]) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser()
    register_monitor_parser(parser.add_subparsers(dest="command"))
    return parser, parser.parse_args(["monitor", *argv])


@pytest.mark.parametrize("view", ["auto", "rich", "plain"])
def test_persistent_view_default_and_explicit_override(view: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEERHUB_MONITOR_VIEW", view)
    parser, args = parse_monitor([])
    validate_monitor_args(parser, args)
    assert args.view == view
    parser, args = parse_monitor(["--view", "rich"])
    validate_monitor_args(parser, args)
    assert args.view == "rich"


def test_bad_view_env_is_usage_error_naming_variable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PEERHUB_MONITOR_VIEW", "broken")
    with pytest.raises(SystemExit) as exc:
        parser, args = parse_monitor([])
        validate_monitor_args(parser, args)
    assert exc.value.code == 2 and "PEERHUB_MONITOR_VIEW" in capsys.readouterr().err
    parser, args = parse_monitor(["--view", "plain"])
    validate_monitor_args(parser, args)
    assert args.view == "plain"


def test_bad_explicit_view_is_choice_error_naming_option(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PEERHUB_MONITOR_VIEW", "broken")
    with pytest.raises(SystemExit) as exc:
        parse_monitor(["--view", "bogus"])
    error = capsys.readouterr().err
    assert exc.value.code == 2
    assert "argument --view: invalid choice: 'bogus'" in error
    assert "PEERHUB_MONITOR_VIEW" not in error


@pytest.mark.parametrize("expand", [False, True])
def test_tree_height_sweep_keeps_bounds_and_never_shows_child_without_parent(expand: bool) -> None:
    frame = frame_for({"cc.a": ["C-30D", "C-7D", "C-5H"]})
    before = deepcopy(frame)
    for width in (20, 40, 60, 80, 100):
        for height in range(2, 35):
            screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=width, height=height, expand=expand)
            assert len(screen.splitlines()) < height
            assert all(monitor_layout.cell_width(line) < width for line in screen.splitlines())
            pools = "\n".join(pool_lines(screen))
            assert "\x60- C-7D" not in pools or "C-30D" in pools
            assert "C-5H" not in pools or "C-7D" in pools
    assert frame == before


@EXPAND_ONLY
def test_duplicate_pool_names_keep_each_observations_capacity(expand: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-7D", "C-5H"]})
    observations = frame["groups"]["capacity"]["data"]["observations"]
    original = next(item for item in observations if item["pool_ref"].endswith("C-7D"))
    original["measurements"]["remaining_fraction"] = .05
    observations.append({**deepcopy(original), "pool_ref": "other:cc:C-7D",
                         "measurements": {"remaining_fraction": .87, "reset_in_seconds": 3000}})
    # Skipped probe rows must not shift the source association of table rows.
    observations.insert(0, {"peer_id": "cc", "pool_ref": "quota", "state": "ERROR"})
    before = deepcopy(frame)
    screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=180, expand=expand)
    rows = pool_lines(screen)
    assert len(rows) == 3
    assert "`- C-5H" in rows[1]
    first, second = [row for row in rows if "C-7D" in row]
    assert "5%" in first and "87%" in second
    assert frame == before
    compact = mv.render_grouped_frame(frame, view="plain", unicode=False, width=180)  # each keeps its own value
    assert " 5%" in compact and "87%" in compact and "10%" in compact
    rich = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=expand)
    quota_rows = [row for row in pool_lines(rich) if "C-7D" in row]
    assert len(quota_rows) == 2
    for row, state, left, colour in zip(quota_rows, ("▼ low", "● ok"), ("5%", "87%"), ("warn", "ok")):
        assert re.search(rf"{state}.*{left}", ANSI_ESCAPE.sub("", row))
        assert f"\x1b[{monitor_layout.RICH_SGR[colour]}m{state}\x1b[0m" in row
    assert frame == before


def test_compact_pools_have_no_blank_lines_between_peers() -> None:
    frame = frame_for({"cc.a": ["C-5H", "C-7D"]})
    rows = frame["groups"]["capacity"]["data"]["observations"]
    rows.extend([{**item, "peer_id": "cx", "pool_ref": item["pool_ref"].replace("cc:C", "cx:X")} for item in rows[:]])
    screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=100)
    assert "\n\n" not in screen and all(pool in screen for pool in ("C-7D", "C-5H", "X-7D", "X-5H"))


@pytest.mark.parametrize("expand", [False, True])
def test_error_evidence_keeps_alarm_colour(expand: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    frame = frame_for({"cc.a": ["C-5H"]})
    frame["groups"]["capacity"]["data"]["observations"][0].update(state="ERROR", measurements=None)
    screen = mv.render_grouped_frame(frame, view="rich", color=True, width=180, expand=expand)
    cell = f"\x1b[{monitor_layout.RICH_SGR['bad']}m○ ?\x1b[0m"
    assert screen.count(cell) == 1
    if expand:  # the compact state word hides the evidence state: a note names it
        assert re.search(r"^ cc C-5H .*\n(?:  .*\n)*?  evidence ERROR$", ANSI_ESCAPE.sub("", screen), re.MULTILINE)
        assert screen.count("next: peerhub observation refresh") == 1
        assert "next: peerhub observation refresh --peers cc" in screen
        plain = mv.render_grouped_frame(frame, view="plain", color=True, unicode=False, width=180, expand=True)
        assert "\x1b" not in plain
        assert re.search(r"^ cc C-5H .*\n(?:  .*\n)*?  evidence ERROR$", plain, re.MULTILINE)


@pytest.mark.parametrize("remaining,low", [(.05, True), (LOW_QUOTA_FRACTION, True), (LOW_QUOTA_FRACTION + .01, False)])
def test_m1_remaining_fraction_marks_reserve_at_the_shared_threshold(remaining: float, low: bool) -> None:
    frame = frame_for({"cc.a": ["C-5H"]})
    item = frame["groups"]["capacity"]["data"]["observations"][0]
    item["measurements"]["remaining_fraction"] = remaining
    screen = mv.render_grouped_frame(frame, view="plain", width=180, expand=True)
    assert all((format_left_percent(remaining) + ("!" if low else "")) in row.split() for row in pool_lines(screen))


def test_empty_view_env_defaults_to_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEERHUB_MONITOR_VIEW", "")
    parser, args = parse_monitor([])
    validate_monitor_args(parser, args)
    assert args.view == "auto"


@pytest.mark.parametrize("expand", [False, True])
@pytest.mark.parametrize("unicode", [False, True])
def test_deep_tree_two_column_fallback_stays_in_public_viewport(expand: bool, unicode: bool) -> None:
    frame = frame_for({"cc.a": [f"C-{days}D" for days in range(1, 9)]})
    for height in (None, 40):
        for view in ("plain", "rich"):
            screen = mv.render_grouped_frame(frame, view=view, unicode=unicode, width=20, height=height, expand=expand)
            assert all(monitor_layout.cell_width(line) < 20 for line in screen.splitlines()), (view, height)


@pytest.mark.parametrize("width", [82, 83])
@pytest.mark.parametrize("unicode", [False, True])
def test_expanded_table_is_dense_at_and_below_exact_full_fit(width: int, unicode: bool) -> None:
    frame = frame_for({"cc.a": ["C-5H", "C-7D"]})
    observations = frame["groups"]["capacity"]["data"]["observations"]
    observations.extend({**item, "peer_id": "cx", "pool_ref": item["pool_ref"].replace("cc:C", "cx:X")}
                        for item in observations[:])
    frame["configured_profiles"].append({"profile": "cx.a", "fields": {"pools": {"value": ["X-5H", "X-7D"]}}})
    frame["selected_groups"].append("peers")
    frame["groups"]["peers"] = {"status": "OK", "data": {"peers": [{"peer_id": p} for p in ("cc", "cx")]}}
    before = deepcopy(frame)
    roomy = mv.render_grouped_frame(frame, view="plain", unicode=unicode, width=width, height=200, expand=True)
    assert "\n\n" not in roomy and "rows hidden" not in roomy
    data_lines = [line for line in roomy.splitlines() if not line.startswith(f"{monitor_links.GUIDE_TEXT}: ")]
    exact_height = len(data_lines) + monitor_layout.FRAME_TRAILING_ROWS
    exact = mv.render_grouped_frame(frame, view="plain", unicode=unicode, width=width, height=exact_height, expand=True)
    assert exact.splitlines() == data_lines
    assert data_lines[-1].startswith("Coverage:")  # one row short, only this line gives way
    short = mv.render_grouped_frame(frame, view="plain", unicode=unicode, width=width, height=exact_height - 1,
                                    expand=True)
    assert short.splitlines() == data_lines[:-1]
    for height in range(exact_height - 3, exact_height - 1):  # below it the bottom goes, with a count (#412)
        screen = mv.render_grouped_frame(frame, view="plain", unicode=unicode, width=width, height=height, expand=True)
        assert len(screen.splitlines()) < height and "rows hidden" in screen
        assert "\n\n" not in screen
    assert frame == before


@pytest.mark.parametrize("height", [1, 2, 3])
def test_tiny_heights_keep_the_title_and_db_status_when_they_fit(height: int) -> None:
    frame = frame_for({"cc.deepthink": ["C-5H", "C-7D"], "cc.fable": ["F-7D", "C-7D"]})
    screen = mv.render_grouped_frame(frame, view="plain", unicode=False, width=100, height=height, expand=True)
    lines = screen.splitlines()
    assert len(lines) == (2 if height >= 3 else 0)
    if lines:
        assert lines[0].startswith("PeerHub") and lines[0].endswith("0 alerts?")
        assert lines[1] == "DB unknown ok"
