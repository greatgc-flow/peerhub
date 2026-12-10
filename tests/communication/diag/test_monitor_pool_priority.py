"""R-monitor-pool-priority: the bar is the highest-priority POOLS column; static facts give way first (0.29.2)."""
from __future__ import annotations

import re

import pytest

from peerhub._console import ANSI_ESCAPE
from peerhub.cli import monitor_format, monitor_layout, monitor_view as mv
from peerhub.cli.monitor_legend import POOL_MARGIN_COLUMN
from tests.communication.diag.test_monitor_pool_health import frame, pool_cells, reading

# The maintainer's order (2026-11-30), first dropped first. AGE is QUOTA's and sits after FAMILY.
DROP_ORDER = ("FAMILY", "AGE", POOL_MARGIN_COLUMN, "EXH/RESET", "PACE(pp)", "STATE", "LEFT")
BAR = re.compile(r"[#.:=|\-█░▬╌▏▎▍▌▋▊▉]+")


def _data() -> dict[str, object]:
    profiles = {"cc.effort": ["C-7D"], "cc.fable": ["C-7D", "F-7D"], "cc.fast": ["C-7D"], "cc.raw": ["C-7D"],
                "cx.effort": ["X-7D"]}
    return frame(reading("cc", "C-7D", .26, 12), reading("cc", "F-7D", .65, 0), reading("cx", "X-7D", .40, -3),
                 profiles=profiles)


def _shown(screen: str) -> list[str]:
    header = next(line for line in ANSI_ESCAPE.sub("", screen).splitlines() if re.match(r"^[─ ]*POOLS \d", line))
    return [name for name in DROP_ORDER if name in header.split()]


def test_priority_is_declared_once_in_the_maintainers_order() -> None:
    columns = [name for name, _ in monitor_format.POOL_WIDTH_PRIORITY if name not in {"BAR", monitor_format.POOL_NOTES,
                                                                                        monitor_format.FAMILY_NAMES}]
    assert tuple(reversed(columns)) == DROP_ORDER
    stages = [cells for name, cells in monitor_format.POOL_WIDTH_PRIORITY if name == "BAR"]
    assert stages == [monitor_format.BAR_CELLS, monitor_format.BAR_MIDDLE_CELLS, monitor_format.BAR_MAX_CELLS]
    names = [name for name, _ in monitor_format.POOL_WIDTH_PRIORITY]
    # the legend and gap lines go after FAMILY and before MARGIN; the bar's middle stage comes before FAMILY
    assert names.index(POOL_MARGIN_COLUMN) < names.index(monitor_format.POOL_NOTES) < names.index("FAMILY")
    assert names.index("BAR", 1) < names.index("FAMILY")


@pytest.mark.parametrize("view", ["plain", "rich"])
def test_narrowing_drops_static_facts_first_and_keeps_the_bar(view: str) -> None:
    data = _data()
    seen_drop: list[str] = []
    for width in range(160, 27, -1):
        screen = mv.render_grouped_frame(data, view=view, width=width, unicode=view == "rich", expand=False)
        assert all(monitor_layout.cell_width(line) < width for line in screen.splitlines()), width
        shown = _shown(screen)
        dropped = [name for name in DROP_ORDER if name not in shown and name != "AGE"]
        # what is shown is always a suffix of the drop order: a column goes only after every more static one
        assert dropped == [name for name in DROP_ORDER if name != "AGE"][:len(dropped)], (width, shown)
        for name in dropped:
            if name not in seen_drop:
                seen_drop.append(name)
        [cells] = pool_cells(screen, "C-7D")
        bar = next((cell for cell in cells if BAR.fullmatch(cell)), "")
        assert len(bar) >= monitor_format.BAR_CELLS, (width, cells)
        if "FAMILY" in shown:
            assert len(bar) >= monitor_format.BAR_MIDDLE_CELLS, (width, cells)
        text = ANSI_ESCAPE.sub("", screen)
        # the legend and gap lines (fixed text) go with MARGIN
        assert ("gap vs" in text) == (POOL_MARGIN_COLUMN in shown), width
        assert "use first" not in text or "FAMILY" in shown, width  # the hint names FAMILY's list; it needs spare width
    assert seen_drop[:3] == ["FAMILY", POOL_MARGIN_COLUMN, "EXH/RESET"]


def test_quota_table_follows_the_same_priority_and_discloses_drops_in_that_order() -> None:
    """The unified POOLS table uses the same priority with inline quota detail."""
    data = _data()
    compact = mv.render_grouped_frame(data, view="plain", width=60, unicode=False)
    expanded = mv.render_grouped_frame(data, view="plain", width=60, unicode=False, expand=True)
    assert _shown(expanded) == _shown(compact) == ["EXH/RESET", "PACE(pp)", "STATE", "LEFT"]
    assert len(re.findall(r"^POOLS \d", expanded, re.MULTILINE)) == 1
    assert "QUOTA [" not in expanded
    assert pool_cells(compact, "C-7D") == pool_cells(expanded, "C-7D")
    assert re.search(r"^ cc C-7D .*\n  .* left, pace ", expanded, re.MULTILINE)


def test_family_names_take_what_is_left_once_the_bar_has_its_middle_stage() -> None:
    def walk(room: int) -> tuple[set[str], bool, dict[str, int]]:
        sizes = {"LEFT": 5, "STATE": 4, "PACE(pp)": 8, "EXH/RESET": 10, POOL_MARGIN_COLUMN: 8, "AGE": 3, "FAMILY": 6,
                 "BAR": 0}
        shown, notes = monitor_format._claim_pool_widths(sizes, room, 20)  # pyright: ignore[reportPrivateUsage]
        return shown, notes, sizes

    # columns with gaps take 58 cells, the bar's middle stage 26: FAMILY's full names (20 cells) need 98
    shown, notes, sizes = walk(97)
    assert "FAMILY" in shown and notes and (sizes["FAMILY"], sizes["BAR"]) == (19, 24)  # elastic: one cell short
    assert walk(98)[2]["FAMILY"] == 20 and walk(98)[2]["BAR"] == 24
    assert walk(99)[2]["BAR"] == 25  # then the bar grows again, up to its largest stage
    assert walk(200)[2]["BAR"] == monitor_format.BAR_MAX_CELLS
    shown, notes, sizes = walk(83)  # one cell short of the middle stage plus FAMILY: the bar takes the rest
    assert "FAMILY" not in shown and sizes["BAR"] >= monitor_format.BAR_MIDDLE_CELLS
    shown, notes, sizes = walk(10)  # only the bar is left
    assert shown == {"BAR"} and not notes and sizes["BAR"] == 8
