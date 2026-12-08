"""POOLS shows the usable weekly families in use-first order."""
from __future__ import annotations

import re
from copy import deepcopy

import pytest

from peerhub.cli import monitor_compact, monitor_format, monitor_layout, monitor_view as mv
from peerhub.cli import monitor_legend, monitor_quota_view
from tests.communication.diag.test_monitor_activity_view import pool
from tests.communication.diag.test_monitor_plain_golden import _payload


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("expand", [False, True], ids=["compact", "expand"])
@pytest.mark.parametrize("reverse", [False, True], ids=["configured", "reversed"])
def test_pools_use_parent_pace_keep_the_tree_and_cap_the_tail(view: str, expand: bool, reverse: bool, monkeypatch) -> None:
    if reverse:
        monkeypatch.setattr(monitor_format, "POOLS_USE_FIRST_ASCENDING", not monitor_format.POOLS_USE_FIRST_ASCENDING)
    # The binding C-5H puts its family in the out bucket, regardless of weekly PACE.
    known = [
        ("ag", "B-7D", .40, -20.24), ("ag", "A-7D", .40, -20.24), ("zz", "Z-7D", .40, -20.24),
        ("cx", "X-7D", .80, 15), ("ag", "G-7D", .02, 30),
    ]
    payload = _payload([], [pool(peer, name, left, pace=pace) for peer, name, left, pace in reversed(known)] + [
        pool("cc", "C-7D", .60, pace=-20.49), pool("cc", "F-7D", .30, pace=-60),
        pool("cc", "C-5H", 0), pool("ag", "U-7D", .90),
        pool("cx", "O-7D", 0, pace=-70), pool("ag", "E-7D", 0),
    ], configured_profiles=[
        {"profile": "cc.effort", "fields": {"pools": {"value": ["C-7D", "C-5H"]}}},
        {"profile": "cc.fable", "fields": {"pools": {"value": ["C-7D", "F-7D"]}}},
    ])
    payload["alerts"] = [{"code": "a3", "kind": "pool_out", "subject": "cc C-5H", "severity": "high"}]
    original = deepcopy(payload)
    render = {"view": view, "unicode": view == "rich", "expand": expand, "width": 100}
    screen = mv.render_grouped_frame(payload, **render)
    pools = screen.split("QUOTA [", 1)[0].split(monitor_legend.FRAME_SECTIONS["pools"], 1)[1]
    direction = 1 if monitor_format.POOLS_USE_FIRST_ASCENDING else -1
    expected = [row[1] for row in sorted(known, key=lambda row: (direction * row[3], *row[:2]))]
    expected.extend(("U-7D", "E-7D", "C-7D", "C-5H", "F-7D", "O-7D"))
    shown = re.findall(r"(?m)^ +(?:\S+ +)?([A-Z]+-(?:7D|5H))(?= +)", pools)
    assert shown == (expected if expand else expected[:7])
    assert (re.findall(r"(?m)^\+(\d+) pools \((\d+) families\)", pools) ==
            ([] if expand else [("4", "2")]))
    assert ("needs C-7D" in pools) == expand
    assert "ATTN 1" in screen and "pool_out: cc C-5H" in screen
    assert payload == original


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("expand", [False, True], ids=["compact", "expand"])
def test_pools_hint_only_uses_spare_heading_width(view: str, expand: bool) -> None:
    payload = _payload([], [pool("cc", "C-7D", .60, pace=-20)])
    hint = monitor_quota_view.POOLS_USE_FIRST_HINT
    # The 24-cell middle bar and LEFT take the spare cells at 100 columns.
    for width in (48, 120):
        screen = mv.render_grouped_frame(payload, view=view, expand=expand, width=width)
        heading = next(line for line in screen.splitlines() if monitor_legend.FRAME_SECTIONS["pools"] in line)
        assert (hint in heading) == (width == 120)
        assert screen.count(hint) == (width == 120)
        assert ("FAMILY" in heading) == (width == 120) and monitor_layout.cell_width(heading) < width  # G4


@pytest.mark.parametrize("expand", [False, True], ids=["compact", "expand"])
def test_a_monthly_pool_without_a_weekly_parent_sorts_by_its_own_pace(expand: bool) -> None:
    payload = _payload([], [pool("cx", "X-7D", .60, pace=-3), pool("ag", "A-7D", .90, pace=8),
                            pool("cx", "X-30D", .93, pace=5)])
    screen = mv.render_grouped_frame(payload, view="plain", expand=expand, width=100)
    pools = screen.split("QUOTA [", 1)[0].split(monitor_legend.FRAME_SECTIONS["pools"], 1)[1]
    assert re.findall(r"(?m)^ +(?:\S+ +)?([A-Z]+-(?:30D|7D|5H))(?= +)", pools) == ["X-7D", "X-30D", "A-7D"]


@pytest.mark.parametrize("view", ["plain", "rich"])
def test_quota_groups_peers_and_families_by_pools_rank(view: str) -> None:
    payload = _payload([], [pool("ag", "A-7D", .50, pace=-10), pool("cc", "C-7D", .50, pace=-15),
                            pool("cx", "X-30D", .50, pace=5), pool("ag", "G-5H", .20, reset=3600),
                            pool("ag", "G-7D", .50, pace=-20), pool("cx", "X-7D", .50, pace=-30)])
    for expand in (False, True):
        screen = mv.render_grouped_frame(payload, view=view, unicode=True, expand=expand, width=140)
        heads = monitor_legend.FRAME_SECTIONS
        pools = screen.split("QUOTA [", 1)[0].split(heads["pools"], 1)[1]
        assert re.findall(r"(?m)^ +(?:\S+ +)?([A-Z]+-(?:30D|7D|5H)) +", pools) == [
            "X-7D", "G-7D", "G-5H", "C-7D", "A-7D", "X-30D"]
        if expand:
            quota = screen.split(heads["capacity"], 1)[1].split(heads["peers"], 1)[0]
            assert re.findall(r"(?m)^ *(?:(\w+) +|([└├]─) )?([A-Z]+-(?:30D|7D|5H)) +", quota) == [
                ("cx", "", "X-7D"), ("", "", "X-30D"), ("ag", "", "G-7D"), ("", "└─", "G-5H"),
                ("", "", "A-7D"), ("cc", "", "C-7D")]


def test_quota_does_not_nest_ag_weekly_families_without_cap_evidence() -> None:
    from peerhub.cli.monitor_format import quota_layout

    rows = [
        {"peer": "ag", "pool": name, "pool_ref": f"quota:ag:{account}:{name}", "state": "ok", "profiles": profiles}
        for account in ("primary", "alternate")
        for name, profiles in (("G-7D", ["ag.standard", "ag.sonnet"]), ("3P-7D", ["ag.sonnet"]))
    ]
    assert not any(row["display_child"] for row in quota_layout(rows, False))


def test_quota_family_ranks_by_its_best_member_not_its_root() -> None:
    """A 30D root whose 7D child ranks first in POOLS leads QUOTA ahead of a family ranked between them (R16)."""
    from peerhub.cli.monitor_format import quota_layout

    def row(name: str, profiles: list[str]) -> dict[str, object]:
        return {"peer": "cx", "pool": name, "pool_ref": f"quota:cx:{name}", "state": "ok", "profiles": profiles}

    rows = [row("A-30D", ["cx.a", "cx.b"]), row("A-7D", ["cx.a"]), row("B-7D", ["cx.c"])]
    order = {("cx", "quota:cx:A-7D"): 0, ("cx", "quota:cx:B-7D"): 1, ("cx", "quota:cx:A-30D"): 2}
    layout = quota_layout(rows, False, order=order)
    assert [r["display_pool"].split()[-1] if " " in r["display_pool"] else r["display_pool"] for r in layout] == [
        "A-30D", "A-7D", "B-7D"]


@pytest.mark.parametrize("view", ["plain", "rich"])
def test_quota_nests_same_named_windows_under_their_own_accounts(view: str) -> None:
    observations = [
        {**pool("cc", name, left, pace=pace), "pool_ref": f"quota:cc:{account}:{name}"}
        for account, name, left, pace in (
            ("a", "C-5H", .20, 0), ("b", "C-7D", .80, -10),
            ("b", "C-5H", .40, 0), ("a", "C-7D", .60, 10),
        )
    ]
    payload = _payload([], observations)
    screen = mv.render_grouped_frame(payload, view=view, unicode=True, expand=True, width=140)
    pools, quota = screen.split("QUOTA [", 1)
    # Rows of two accounts that share peer and pool carry the account (`a:C-7D`), as the LEFT step legend names them.
    pattern = r"(?m)^ *(?:cc +)?(└─ )?(?:[a-z]+:)?(C-(?:7D|5H)) +[^\n]*? (\d+(?:\.\d+)?)%"
    expected = [("", "C-7D", "80"), ("└─ ", "C-5H", "40"), ("", "C-7D", "60"), ("└─ ", "C-5H", "20")]
    assert re.findall(pattern, pools) == expected
    assert re.findall(pattern, quota) == expected


@pytest.mark.parametrize("layout", ["compact", "expand", "adaptive"])
def test_human_layouts_share_family_pace_order(layout: str) -> None:
    payload = _payload([], [
        pool("ag", "P-7D", .80, pace=-18),
        pool("cc", "N-7D", .75, pace=-4),
        pool("cx", "L-7D", .04, pace=24),
        pool("ag", "U-7D", .80),
        pool("cc", "O-7D", 0, pace=-45),
    ])
    screen = mv.render_grouped_frame(payload, view="plain", width=120, height=40,
                                     expand=layout == "expand", adaptive=layout == "adaptive")
    pools = screen.split("QUOTA [", 1)[0].split(monitor_legend.FRAME_SECTIONS["pools"], 1)[1]
    names = re.findall(r"(?m)^ +(?:\S+ +)?([A-Z]+-7D)(?= +)", pools)
    assert names == ["P-7D", "N-7D", "L-7D", "U-7D", "O-7D"]


def test_cap_admits_whole_families_only():
    ordered = [({"pool": f"{family}-{index}"}, int(index > 0))
               for family, size in enumerate((2, 3, 4, 1)) for index in range(size)]
    assert monitor_format.limit_pool_families(ordered, 8) == ordered[:5]


def test_first_family_larger_than_cap_is_shown_whole():
    ordered = [({"pool": f"A-{index}"}, int(index > 0)) for index in range(10)]
    ordered.append(({"pool": "B-0"}, 0))
    assert monitor_format.limit_pool_families(ordered, 8) == ordered[:10]


@pytest.mark.parametrize("mode", ["compact", "adaptive", "expand"])
def test_short_height_never_splits_a_pool_family(mode: str) -> None:
    payload = _payload([], [
        pool("ag", "A-7D", .70, pace=-10), pool("ag", "A-5H", .30),
        pool("cx", "X-7D", .70, pace=10), pool("cx", "X-5H", .20),
    ])
    budgeted = set()
    for height in range(5, 21):
        screen = mv.render_grouped_frame(payload, view="plain", width=120, height=height,
                                         adaptive=mode == "adaptive", expand=mode == "expand")
        pools = screen.split("QUOTA [", 1)[0]
        shown = frozenset(re.findall(r"(?m)^ +(?:\S+ +)?([AX]-(?:7D|5H))(?= +)", pools))
        assert shown in (frozenset(), {"A-7D", "A-5H"}, {"A-7D", "A-5H", "X-7D", "X-5H"})
        budgeted.add(shown)
    assert frozenset({"A-7D", "A-5H", "X-7D", "X-5H"}) in budgeted


def test_compact_reports_all_families_when_the_first_cannot_fit() -> None:
    payload = _payload([], [
        pool("ag", "A-7D", .70, pace=-10), pool("ag", "A-5H", .30),
        pool("cx", "X-7D", .70, pace=10),
    ])
    screen = mv.render_grouped_frame(payload, view="plain", width=100, height=6)
    assert re.search(r"(?m)^POOLS 3\b", screen)
    assert "+3 pools (2 families) (--expand)" in screen
    assert not any(re.match(r"^ +(?:ag |cx |`- )", row) for row in screen.splitlines())


def test_out_family_sorts_last_even_when_only_a_child_is_out() -> None:
    payload = _payload([], [pool("cc", "C-7D", .63, pace=-20), pool("cc", "C-5H", 0.0),
                            pool("ag", "A-7D", .79, pace=14), pool("cx", "X-7D", .50)])
    rows = monitor_compact.FrameFacts.read(payload).pools
    ordered = monitor_format.ordered_pools(rows)
    assert [(row["pool"], depth) for row, depth in ordered] == [("A-7D", 0), ("X-7D", 0), ("C-7D", 0), ("C-5H", 1)]
