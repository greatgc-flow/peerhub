"""Pin the FRAME requirements at the human document and viewport boundaries."""
from datetime import datetime, timezone
from pathlib import Path

import pytest

from peerhub.cli.compact_units import format_compact
from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.monitor_view import document_rows
from peerhub.cli.monitor_viewport import ViewState
from tests.communication.diag.test_monitor_activity_view import SOURCES_READ, anchor_pool, pool

READ_AT = datetime(2026, 12, 10, 13, 5, tzinfo=timezone.utc).timestamp()
GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "monitor" / "main-80.txt"


@pytest.fixture
def owner_frame():
    specs = [
        ("cx", "X-7D", .91, 6.48, 6 * 86400 + 19 * 3600, False),
        ("ag", "G-7D", .2714, 9.26, 2 * 86400 + 13 * 3600 + 7 * 60, True),
        ("ag", "G-5H", .9756, -49.60, 2 * 3600 + 23 * 60, False),
        ("cc", "C-7D", .57, 14.40, 4 * 86400 + 23 * 3600 + 50 * 60, True),
        ("cc", "F-7D", .78, -10, 4 * 86400 + 23 * 3600 + 50 * 60, False),
        # The owner capture does not show these final two windows.
        ("ag", "3P-7D", .52, 19, 4 * 86400, False),
        ("ag", "3P-5H", .51, -40, 30 * 60, False),
    ]
    observations = []
    for peer, name, left, pace, reset, fast in specs:
        row = pool(peer, name, left, fast=fast)
        row["resets_at"] = READ_AT + reset
        anchor_pool(row, READ_AT, pace)
        observations.append(row)
    profiles = [
        {"profile": profile, "fields": {"pools": {"value": pools}}}
        for profile, pools in [("ag.native", ["G-7D", "G-5H"]), ("cc.fable", ["C-7D", "F-7D"]),
                               ("cc.other", ["C-7D"]), ("ag.third", ["3P-7D", "3P-5H"])]
    ]
    return {
        "status": "PARTIAL", "errors": {"scope_cap": "truncated"}, "alert_sources": SOURCES_READ,
        "read_at": READ_AT, "display_elapsed_seconds": 0, "_live_refresh": {"failed_ago": 23},
        "_refresh_outcomes": {"ag": {"state": "failed", "reason": "probe_failed", "age_s": 23}},
        "store_selection": {"source": "env", "path": "/fixture/.peerhub/core.db"},
        "store": {"schema_version": 4, "database_size_bytes": 459_591_680},
        "_peerhub_version": "0.38.0", "configured_profiles": profiles,
        "selected_groups": ["activity", "capacity"], "groups": {
            "capacity": {"status": "OK", "data": {"observations": observations}},
            "activity": {"status": "OK", "data": {"counts": {"running": 4}}},
        },
    }


@pytest.mark.parametrize("expand", [False, True])
def test_m02_store_identity_once(owner_frame, expand):
    owner_frame["_store_note"] = "Explicit selection overrides PEERHUB_DB."
    rows = document_rows(owner_frame, width=80, expand=expand, adaptive=False)
    assert sum(row.text.count("DB env") for row in rows) == 1
    assert any("/fixture/.peerhub/core.db" in row.text for row in rows) is expand
    viewport = ViewState(rows, 12)
    viewport.handle("tab")
    assert viewport.focus_id == "head:status"
    viewport.handle("enter")
    assert viewport.pane and "460 MB" in " ".join(viewport.pane)
    assert "source  env" in viewport.pane
    assert "/fixture/.peerhub/core.db" in " ".join(viewport.pane)
    assert "overrides PEERHUB_DB" in " ".join(viewport.pane)
    viewport.handle("esc")
    assert viewport.focus_id == "head:status" and viewport.top == 0


def test_m03_format_bytes():
    expected = {0: "0 B", 999: "999 B", 1000: "1 KB", 459_591_680: "460 MB",
                999_600: "1 MB", 1_250_000: "1.2 MB", 1_000_000_000: "1 GB",
                1_000_000_000_000: "1 TB", None: "?"}
    assert {size: format_compact(size, unit="B") for size in expected} == expected


def test_m04_one_pool_table_per_view(owner_frame):
    order = None
    for view in ("plain", "rich"):
        for mode in ({"adaptive": False}, {"adaptive": True}, {"expand": True}):
            rows = document_rows(owner_frame, width=80, view=view, **mode)
            assert sum(row.id == "head:pools" for row in rows) == 1
            assert sum("PACE(pp)" in row.text for row in rows) == 1
            assert not any(row.group == "detail:capacity" or "QUOTA [" in row.text for row in rows)
            pool_rows = [row for row in rows if row.kind == "row" and row.group == "pools"]
            assert len({row.id for row in pool_rows}) == len(pool_rows)
            actual = [row.id for row in pool_rows]
            order = actual if order is None else order
            assert actual == order
            fable = next(row for row in pool_rows if row.id.endswith(":F-7D"))
            viewport = ViewState(rows, 15)
            viewport.focus_id = fable.id
            viewport.handle("enter")
            assert viewport.pane and any("parent C-7D" in line and "own 78%" in line for line in viewport.pane)
            assert any("reset" in line for line in viewport.pane)


@pytest.mark.parametrize("expand", [False, True])
def test_m05_no_empty_alerts(owner_frame, expand):
    rows = document_rows(owner_frame, width=80, expand=expand)
    assert not any("ATTN details" in row.text or row.group == "detail:alerts" for row in rows)
    assert sum(row.group == "header" and row.kind == "heading" for row in rows) == 2


def main_80(owner_frame):
    rows = document_rows(owner_frame, width=80, height=13)
    # POOLS is open by default (owner 2026-12-12): all seven windows, no pool fold; the viewport scrolls to the rest
    assert not any(row.id == "fold:pools" for row in rows)
    assert sum(row.group == "pools" and row.kind == "row" for row in rows) == 7
    viewport = ViewState(rows, 12)
    lines = [*(row.text for row in viewport.window()), viewport.footer()]
    assert all(cell_width(line) < 80 and "\x1b" not in line for line in lines)
    return "".join(f"{line}\n" for line in lines)


def test_m05_main_80_columns(owner_frame):
    assert main_80(owner_frame) == GOLDEN.read_text(encoding="utf-8")
