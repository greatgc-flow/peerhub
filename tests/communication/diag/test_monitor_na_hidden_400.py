"""Both monitor views hide unavailable windows."""
from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

import pytest

from peerhub.cli.monitor_format import (
    BAR_CELLS,
    BAR_MAX_CELLS,
    BAR_MIDDLE_CELLS,
)
from peerhub.cli.monitor_layout import (
    RICH_GLYPHS,
    cell_width,
)
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.cli.quota_format import EIGHTHS, format_left_percent
from peerhub.extensions.observation_model import epoch_to_iso
from peerhub.extensions.quota_windows import FAMILIES
from tests.communication.diag.test_monitor_activity_view import NOW, pool
from tests.communication.diag.test_monitor_expand_rich import block, strip
from tests.communication.diag.test_monitor_plain_golden import _payload, full_payload

PROFILES = [{"profile": name, "fields": {"pools": {"value": pools}}} for name, pools in (
    ("cc.effort", ["C-5H", "C-7D"]), ("cx.effort", ["X-7D", "X-30D"]))]


def absent(peer: str, name: str) -> dict[str, Any]:
    item = pool(peer, name, None)
    item.update(state="ABSENT", stored_state="ABSENT", measurements=None, last_measurements=None,
                reason="not reported by provider; plan=prolite")
    return item


def na_payload(**over: Any) -> dict[str, Any]:
    observations = [pool("cc", "C-7D", .63, pace=-20), absent("cc", "C-5H"),
                    pool("cx", "X-7D", .42, pace=3), absent("cx", "X-30D")]
    return _payload([], observations, configured_profiles=PROFILES, min_quota=None, **over)


@pytest.mark.parametrize("age,reset", [(12 * 86400, -60), (31 * 86400, 86400)])
@pytest.mark.parametrize("expanded", [False, True])
def test_expired_reading_is_retired_and_does_not_age_header(age, reset, expanded):
    expired = pool("cx", "X-30D", .42, reset=reset)
    expired.update(state="STALE", age_seconds=age)
    payload = _payload([], [expired, pool("ag", "G-7D", .64)], selected_groups=["capacity"], read_at=NOW)
    screen = render_grouped_frame(payload, view="plain", width=100, expand=expanded)
    assert "X-30D" not in screen
    assert "POOLS 1" in screen and "G-7D" in screen and "quota 12d old" not in screen
    if expanded:
        assert "age 10s" in screen


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("mapped", [False, True])
def test_redraw_retires_exhaustion_alert_and_peer_summary(expanded, mapped):
    expired = pool("cx", "X-7D", 0, reset=20)
    observations = [expired, pool("cx", "X-30D", .64), pool("cc", "C-7D", 0)]
    payload = _payload([], observations, _human_observations=observations,
                       _human_peer_pools={"cx": ["X-7D", "X-30D"]} if mapped else {},
                       alerts=[{"code": "a3", "kind": "pool_out", "subject": f"{peer} {name}",
                                "age_s": None, "severity": "high"}
                               for peer, name in (("cc", "C-7D"), ("cx", "X-7D"))])
    cx = next(peer for peer in payload["groups"]["peers"]["data"]["peers"] if peer["peer_id"] == "cx")
    cx["quota"] = {"pool_ref": expired["pool_ref"], "state": "MEASURED", "remaining_fraction": 0}
    original = deepcopy(payload)

    def render(frame):
        return render_grouped_frame(frame, view="plain", width=120, expand=expanded)

    before = render(payload)
    assert "ATTN 2" in before.splitlines()[0]
    if expanded:
        assert "pool_out: cx X-7D" in before and "pool_out: cc C-7D" in before
        assert f"cx  quota: {format_left_percent(0.0)} (X-7D)" in before
    for frame in ({**payload, "display_elapsed_seconds": 21}, {**payload, "read_at": NOW + 21}):
        screen = render(frame)
        assert "ATTN 1" in screen.splitlines()[0]
        assert "pool_out: cx X-7D" not in screen
        if expanded:
            assert "pool_out: cc C-7D" in screen
            assert ("cx  quota: incomplete" if mapped else f"cx  quota: {format_left_percent(0.64)} (X-30D)") in screen
    assert payload == original


@pytest.mark.parametrize("expanded", [False, True])
def test_stored_relative_reset_expires_from_observation_time(expanded):
    relative = pool("cx", "X-30D", .42)
    relative.pop("resets_at")
    relative.update(age_seconds=60, observed_at=epoch_to_iso(NOW - 100), captured_at=epoch_to_iso(NOW - 60),
                    last_measurements={"remaining_fraction": .42, "reset_in_seconds": 105})
    payload = _payload([], [relative, pool("ag", "G-7D", .64)], selected_groups=["capacity"])
    options = dict(view="plain", width=120, expand=expanded)
    before = render_grouped_frame(payload, **options)
    assert "X-30D" in before and "POOLS 2" in before
    if expanded:
        assert "age 1m" in before
    payload["display_elapsed_seconds"] = 6
    screen = render_grouped_frame(payload, **options)
    assert "X-30D" not in screen
    assert "POOLS 1" in screen and "G-7D" in screen
    if expanded:
        assert "age 16s" in screen


@pytest.mark.parametrize("expanded", [False, True])
def test_hidden_duplicate_does_not_change_gap_or_parentage(expanded):
    duplicate = absent("cc", "C-7D")
    duplicate.update(pool_ref="quota:other-account:C-7D", observation_id="other-account-C-7D")
    observations = [duplicate, pool("cc", "C-5H", .30), pool("cc", "C-7D", .63, pace=-20),
                    pool("cx", "X-7D", .42, pace=3)]
    payload = _payload([], observations, selected_groups=["capacity"], configured_profiles=PROFILES)
    screen = render_grouped_frame(payload, view="plain", width=150, expand=expanded)
    assert "gap vs X-7D (pp): C-7D -23.0" in screen
    assert len(re.findall(r"(?m)^ +└─ C-5H +", screen)) == 1
    assert "C-7D n/a" not in screen


def wide_notes_payload() -> dict[str, Any]:
    profiles = [*PROFILES, {"profile": "cc.fable", "fields": {"pools": {"value": ["C-7D", "F-7D"]}}},
                {"profile": "ag.deepthink", "fields": {"pools": {"value": ["3P-5H", "3P-7D"]}}}]
    payload = na_payload(selected_groups=["capacity"])
    payload["configured_profiles"] = profiles
    observations = payload["groups"]["capacity"]["data"]["observations"]
    observations[0] = pool("cc", "C-7D", .09, pace=-2)
    observations.extend([
        pool("cc", "F-7D", .14, pace=3), absent("cx", "X-5H"),
        pool("ag", "3P-7D", .48, pace=2), absent("ag", "3P-5H"),
    ])
    return payload


@pytest.mark.parametrize("view", ["plain", "rich"])
def test_wide_parent_limit_stays_after_family_with_own_values_in_detail(view):
    payload = wide_notes_payload()
    note = "limited by C-7D (own 14%)"
    screen = strip(render_grouped_frame(payload, view=view, width=190, expand=True))
    header = next(line for line in screen.splitlines() if "POOLS 4 " in line)
    left_end = header.index("LEFT") + len("LEFT")
    rows = [line for line in screen.splitlines()
            if re.match(r"^\s*(?:\w+ +)?(?:[└├]─ )?F-7D {2,}", line)]
    assert len(rows) == 1, screen
    row = rows[0]
    assert row.index(f"{FAMILIES['F']}: ") < row.index(note)
    assert row.index("%") + 1 == left_end
    assert screen.count(note) == 1
    assert "parent C-7D · own 14% left, pace +3.00 pp" in screen
    assert all(cell_width(line) < 190 for line in screen.splitlines())
    narrow = render_grouped_frame(payload, view="plain", width=65, unicode=False, expand=True)
    assert re.search(r"(?m)^ *limited by C-7D \(own 14%\)$", narrow)


def test_rich_wide_header_aligns_with_cells_for_two_digit_pool_count():
    payload = na_payload(selected_groups=["capacity"])
    payload["groups"]["capacity"]["data"]["observations"].extend(
        pool("cx", f"X-{day}D", .5) for day in range(10, 18))
    screen = strip(render_grouped_frame(payload, view="rich", width=190, expand=True))
    header, *rows = block(screen, "pools")
    assert header.startswith("── POOLS 10 ")
    row = next(line for line in rows if "C-7D" in line)
    glyphs = RICH_GLYPHS[True]
    bar = re.search(f"[█{EIGHTHS}░|]+", row)  # the fill ends in eighths of a cell
    assert bar and len(bar[0]) == BAR_MAX_CELLS
    assert header[bar.start():bar.end()] == glyphs["rule"] * BAR_MAX_CELLS
    assert header.index("STATE") == row.index(glyphs["ok"])
    assert header.index("LEFT") + len("LEFT") == row.index("%") + 1
    assert header.index("PACE(pp)") == row.index("-20.0")
    assert header.index("FAMILY") == row.index(f"{FAMILIES['C']}: ")


# 0.29.2: below FAMILY (from 110 columns here) the bar takes the width left over; with FAMILY it keeps its middle stage
# and FAMILY's names take the rest
@pytest.mark.parametrize("width,family", [(91, False), (114, True)])
def test_bar_keeps_its_room_at_intermediate_widths(width, family):
    screen = render_grouped_frame(wide_notes_payload(), view="plain", unicode=False, width=width, expand=True)
    rows = [line for line in screen.splitlines() if re.match(r"^ ?cc C-7D {2,}", line)]
    assert len(rows) == 1
    row = rows[0]
    bar = re.search(r"[#.|]+", row)
    assert bar and (len(bar[0]) >= BAR_MIDDLE_CELLS if family else len(bar[0]) > BAR_CELLS)
    assert bool(re.search(r"claude: .*[+]\d+", row)) == family


@pytest.mark.parametrize("view,unicode", [("rich", True), ("rich", False), ("plain", False)])
@pytest.mark.parametrize("expand_mode", [False, True])
@pytest.mark.parametrize("height", [None, 40], ids=["append", "viewport"])
def test_pool_visibility_by_layout(view, unicode, expand_mode, height):
    payload = na_payload()
    observations = payload["groups"]["capacity"]["data"]["observations"]
    observations.extend([absent("ag", "A-7D"), absent("cx", "X-5H")])
    payload["_human_observations"] = observations
    options = dict(view=view, unicode=unicode, width=140, height=height, expand=expand_mode)
    screen = render_grouped_frame(payload, **options)
    assert re.search(r"POOLS 2\b", screen)
    assert "(+" not in screen.split("POOLS 2", 1)[1].splitlines()[0]
    for peer, name in (("cx", "X-30D"), ("cc", "C-5H"), ("ag", "A-7D"), ("cx", "X-5H")):
        assert not re.search(rf"(?m)^ +{peer} {name} +", screen)
        if expand_mode:
            assert f"{peer} {name} not reported (plan prolite)" in screen
        else:
            assert name not in screen
    assert all(name in screen for name in ("C-7D", "X-7D"))
    if expand_mode:
        assert "PEERS [" in screen
    gap = next(line for line in screen.splitlines() if line.startswith("gap vs "))
    assert "C-7D -23.0" in gap and "A-7D" not in gap


def test_expanded_peers_shows_measured_short_window_without_unavailable_family_note():
    observations = [pool("ag", "G-5H", .30), absent("ag", "3P-5H")]
    payload = _payload([], observations, _human_observations=observations)
    screen = render_grouped_frame(payload, view="plain", width=140, expand=True)
    peers = screen.split("PEERS [", 1)[1]
    assert f"quota: {format_left_percent(0.3)} (G-5H)" in peers
    assert "3P-5H" not in peers and "plan prolite: no 5h window" not in peers
    assert "ag 3P-5H not reported (plan prolite)" in screen.split("PEERS [", 1)[0]


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("expanded", [False, True])
def test_plan_omitted_windows_stay_hidden_after_their_ttl(view, expanded):
    # R-plan-omitted-na: the detail note stays ABSENT after its TTL and never becomes an aged or unknown row.
    payload = na_payload(selected_groups=["capacity"])
    for item in payload["groups"]["capacity"]["data"]["observations"]:
        if item["state"] == "ABSENT":
            item["age_seconds"] = 86400
    screen = render_grouped_frame(payload, view=view, width=140, expand=expanded)
    for peer, name in (("cc", "C-5H"), ("cx", "X-30D")):
        if expanded:
            assert [line for line in screen.splitlines() if name in line] == [f"{peer} {name} not reported (plan prolite)"]
        else:
            assert name not in screen
    assert "observation refresh" not in screen


@pytest.mark.parametrize("expanded", [False, True])
def test_gap_skips_weekly_absence_even_after_it_ages(expanded):
    payload = na_payload(selected_groups=["capacity"])
    aged_absence = absent("ag", "A-7D")
    aged_absence.update(state="STALE", age_seconds=3600)
    payload["groups"]["capacity"]["data"]["observations"].append(aged_absence)
    screen = render_grouped_frame(payload, view="plain", width=120, expand=expanded)
    assert any("A-7D" in line and "aged" in line for line in screen.splitlines())
    gap = next(line for line in screen.splitlines() if line.startswith("gap vs "))
    assert "C-7D -23.0" in gap and "A-7D" not in gap


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("expanded", [False, True])
def test_all_unavailable_pools_have_no_empty_tables_or_legend(view, expanded):
    payload = _payload([], [absent("ag", "A-7D")], selected_groups=["capacity"])
    screen = render_grouped_frame(payload, view=view, width=150, expand=expanded)
    assert "POOLS 0" in screen
    assert all(text not in screen for text in ("PACE(pp)", "PEER POOL", "gap vs ", "no quota evidence"))
    notes = [line for line in screen.splitlines() if "A-7D" in line]
    assert notes == (["ag A-7D not reported (plan prolite)"] if expanded else [])


def test_measured_child_is_visible_without_its_unavailable_parent():
    payload = na_payload()
    payload["groups"]["capacity"]["data"]["observations"] = [
        pool("cc", "C-5H", .30), absent("cc", "C-7D"), pool("cx", "X-7D", .42), absent("cx", "X-30D")]
    screen = render_grouped_frame(payload, view="plain", unicode=False, width=120, expand=True)
    quota = screen.splitlines()
    rows = [line for line in quota if "C-5H" in line]
    assert len(rows) == 1 and rows[0].lstrip().startswith("cc C-5H")
    assert [line for line in quota if "C-7D" in line] == ["cc C-7D not reported (plan prolite)"]


def test_aged_and_unknown_pools_stay_visible():
    payload = full_payload()
    payload["selected_groups"] = ["capacity"]
    screen = render_grouped_frame(payload, view="plain", unicode=False, width=100)
    assert "F-7D" in screen and "A-7D" in screen
    assert "(X-30D n/a)" not in screen
