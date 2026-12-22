"""The compact and expanded monitor share the same frame section order."""
from __future__ import annotations

import pytest

from peerhub.cli.monitor_legend import FRAME_HEADS, FRAME_SECTIONS
from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.extensions.pool_health import PACE_GAP_BASELINE
from tests.communication.diag.test_monitor_expand_rich import detail_payload, heads


# DECIDE needs quota evidence that this payload does not carry; test_profile_cost_view.py covers its place and height.
_COMPACT = tuple(head for head in FRAME_HEADS if head != FRAME_SECTIONS["decide"])
_SCOPED_CATALOG = (*_COMPACT, "PEERS", "EXECUTION", "SESSIONS", "USAGE", "CONTEXT")


def _all_sections_payload():
    payload = detail_payload()
    activity = payload["groups"]["activity"]["data"]
    activity["leads"] = activity["leads"][:1]  # leave room for LEADS within the compact line budget
    activity["asks"] = [activity["asks"][0], activity["asks"][-1]]
    activity["counts"]["running"] = 1
    payload["groups"]["capacity"]["data"]["reset_credits"] = []  # the credit fact line (#546) would take a compact line from RECENT
    return payload


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("expand", [False, True], ids=["compact", "expand"])
def test_full_frame_section_order(view: str, expand: bool) -> None:
    screen = render_grouped_frame(_all_sections_payload(), view=view, unicode=view == "rich", width=120, expand=expand)
    catalog = _SCOPED_CATALOG
    shown = tuple(head for head in heads(screen) if head in catalog)

    compact = _COMPACT
    assert shown == (catalog if expand else compact)


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("expand", [False, True], ids=["compact", "expand"])
def test_height_evicts_sections_from_the_bottom(view: str, expand: bool) -> None:
    payload = _all_sections_payload()
    options = {"view": view, "unicode": view == "rich", "width": 120, "expand": expand}
    compact = _COMPACT
    catalog = _SCOPED_CATALOG if expand else compact
    full = render_grouped_frame(payload, **options)
    assert tuple(head for head in heads(full) if head in catalog) == catalog

    smallest_height = {}
    for height in range(len(full.splitlines()) + FRAME_TRAILING_ROWS, -1, -1):
        screen = render_grouped_frame(payload, height=height, **options)
        lines = screen.splitlines()
        assert len(lines) <= max(0, height - FRAME_TRAILING_ROWS)
        shown = tuple(head for head in heads(screen) if head in catalog)
        assert shown == catalog[:len(shown)], (height, shown)
        for head in shown:
            smallest_height[head] = height
        if any(line.startswith(f"gap vs {PACE_GAP_BASELINE}") for line in lines):
            assert FRAME_SECTIONS["pools"] in shown
        if height == 4 + FRAME_TRAILING_ROWS:  # the heading, row and gap cannot fit together
            assert lines[0].startswith("PeerHub") and "ATTN 2" in lines[0]
            assert lines[1] == "DB env ok"

    for key in ("recent", "running"):
        assert smallest_height[FRAME_SECTIONS["pools"]] < smallest_height[FRAME_SECTIONS[key]]
