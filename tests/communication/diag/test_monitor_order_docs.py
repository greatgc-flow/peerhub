"""The docs and packaged lessons follow the monitor section catalog (#430, #436)."""
from __future__ import annotations

from pathlib import Path

from peerhub.cli.monitor_format import POOLS_USE_FIRST_ASCENDING
from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.cli.monitor_quota_view import POOLS_USE_FIRST_HINT

ROOT = Path(__file__).resolve().parents[3]
MONITOR_DOC = "docs/monitor.md"


def test_docs_list_the_frame_sections_in_the_code_order() -> None:
    text = (ROOT / MONITOR_DOC).read_text(encoding="utf-8")
    flat = " ".join(text.split())
    expected = "POOLS, RUNNING, SESSIONS, SYSTEM and RECENT below the header"
    assert expected in flat, f"{MONITOR_DOC}: {expected} not found"


def test_monitor_docs_list_expanded_details_in_catalog_order() -> None:
    text = (ROOT / MONITOR_DOC).read_text(encoding="utf-8")
    expected = "opens ATTN and DB details, lists every loaded pool and adds quota, peer, execution, session, usage and context details"
    assert expected in " ".join(text.split())


def test_monitor_docs_describe_height_priority_and_pool_order() -> None:
    text = " ".join((ROOT / MONITOR_DOC).read_text(encoding="utf-8").split())
    direction = "ascending" if POOLS_USE_FIRST_ASCENDING else "descending"
    assert "Short frames give up optional details and extra rows as space runs out." in text
    assert (f"{FRAME_SECTIONS['pools']} sorts families by {direction} 7D PACE of the parent, "
            "then shows unknown PACE and finally `out` pools.") in text
    assert f"The heading shows `{POOLS_USE_FIRST_HINT}` when there is room." in text


def _flat(path: str) -> str:
    return " ".join((ROOT / path).read_text(encoding="utf-8").split())


def test_docs_name_the_height_order_and_shrink_order_of_the_document() -> None:
    from peerhub.cli.monitor_document import SHRINK_ORDER

    text = _flat(MONITOR_DOC)
    assert "POOLS, RUNNING, SESSIONS, SYSTEM and RECENT below the header" in text
    assert "POOLS_CAP counts rows and admits whole families" in text
    assert f"Blocks shrink in this order: {', '.join(SHRINK_ORDER)}." in text


def test_docs_list_every_viewport_key_of_the_live_watch() -> None:
    from peerhub.cli.monitor_viewport import KEY_HELP

    text = _flat(MONITOR_DOC)
    for key in ("Up", "Down", "PgUp", "PgDn", "Home", "End", "Tab", "Shift-Tab", "Enter", "Left", "Right", "`e`", "`?`", "`q`"):
        assert key in text, key
    assert "`>` marker" in text and "focus follows the row id" in text
    assert KEY_HELP[0] == "Keys"


def test_docs_describe_the_budgeted_diag_plan_view() -> None:
    text = _flat("docs/commands.md")
    for needle in ("--tier top", "--plan --all", "--monitor summary", "--monitor all", "2,000 bytes", "`streams`"):
        assert needle in text, needle


def test_design_08_marks_packages_c_d_e_done_with_prs_and_follow_ups() -> None:
    text = _flat("docs/design/roadmap-2026-12/08-monitor-tui.md")
    for needle in ("#795", "#800", "#797", "#796", "#799"):
        assert needle in text, needle
    assert "| C · Order and document | DONE" in text and "| D · Viewport, focus and live loop | DONE" in text
    assert "| E · Diag view | DONE" in text
