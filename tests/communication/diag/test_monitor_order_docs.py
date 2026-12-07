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
    expected = "POOLS, SYSTEM, SESSIONS and WORK below the header"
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
