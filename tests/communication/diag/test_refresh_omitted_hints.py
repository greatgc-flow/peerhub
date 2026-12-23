"""#1201: a pool the newest, still fresh refresh left out gets no refresh hint from diag or ask."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest

from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
from peerhub.extensions.diag import REFRESH_OMITTED_KEY, ReadonlyDiag
from peerhub.extensions.observation_model import epoch_to_iso, instant_us
from tests.communication.diag.test_diag_plan_339 import HOUR, NOW

pytestmark = [pytest.mark.unit]

PARTIAL_AGE = 30.0
OLD_AGE = 8 * HOUR
OMITTED = "quota:ag:3P-5H"


def _snapshot(scope: str | None, *, partial_age: float = PARTIAL_AGE, complete: bool = False, failed_after: bool = False,
              source: str = "agy_cli_usage"):
    """3P-5H was last read 8 h ago; the newest capture (G-5H, 3P-7D) answered without it."""
    def open_snapshot(_path: object) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE observations (capture_seq INTEGER PRIMARY KEY, observation_id TEXT, subject_ref TEXT, "
                     "resource_pool_ref TEXT, kind TEXT, source TEXT, state TEXT, payload_json TEXT, observed_at TEXT, "
                     "captured_at TEXT, effective_at_us INTEGER)")
        rows = [(OMITTED, OLD_AGE, "old", True, .96, NOW - OLD_AGE + 5 * HOUR),
                ("quota:ag:G-5H", partial_age, "new", complete, .99, NOW + 4 * HOUR),
                ("quota:ag:3P-7D", partial_age, "new", complete, .87, NOW + 100 * HOUR)]
        for seq, (ref, age, capture, done, left, reset) in enumerate(rows, 1):
            stamp = epoch_to_iso(NOW - age)
            window = 5 * HOUR if ref.endswith("5H") else 168 * HOUR
            payload = {"account_scope": scope, "quota_capture_id": capture, "capture_complete": done,
                       "evidence_ref": "probe:ag:usage", "remaining_fraction": left, "resets_at": reset,
                       "window_started_at": reset - window}
            conn.execute("INSERT INTO observations VALUES (?, ?, 'ag', ?, 'quota', ?, 'MEASURED', ?, ?, ?, ?)",
                         (seq, str(seq), ref, "agy_cli_usage" if capture == "old" else source, json.dumps(payload),
                          stamp, stamp, instant_us(stamp)))
        if failed_after:
            stamp = epoch_to_iso(NOW - 5)
            payload = {"account_scope": scope, "quota_capture_id": "err", "capture_complete": False, "condition": "probe_failed"}
            conn.execute("INSERT INTO observations VALUES (4, '4', 'ag', NULL, 'quota', 'quota_probe:ag', 'ERROR', ?, ?, ?, ?)",
                         (json.dumps(payload), stamp, stamp, instant_us(stamp)))
        return conn
    return open_snapshot


@pytest.fixture
def scope(monkeypatch):
    from peerhub.extensions.diag_quota import probe_quota_scope

    monkeypatch.setattr("peerhub.extensions.diag.time.time", lambda: NOW)
    return probe_quota_scope("ag")


def _items(open_snapshot) -> dict[str, dict[str, object]]:
    report = ReadonlyDiag(__file__, connection_factory=open_snapshot).render(["observations"], read_at=NOW)
    return {item["resource_pool_ref"]: item for item in report.sections["observations"].data["items"]}


def test_only_a_fresh_partial_capture_marks_the_pools_it_left_out(scope):
    items = _items(_snapshot(scope))
    assert items[OMITTED][REFRESH_OMITTED_KEY] == PARTIAL_AGE
    assert all(REFRESH_OMITTED_KEY not in items[ref] for ref in ("quota:ag:G-5H", "quota:ag:3P-7D"))
    # A complete capture, an aged one, or a failed refresh after it says nothing about the missing pool.
    # Nor does an unscoped capture: the statusline fallback is always partial and exists because /usage failed.
    for snapshot in (_snapshot(scope, complete=True), _snapshot(scope, partial_age=QUOTA_TTL_SECONDS + 1),
                     _snapshot(scope, failed_after=True), _snapshot(None), _snapshot(scope, source="agy_statusline")):
        assert all(REFRESH_OMITTED_KEY not in item for item in _items(snapshot).values())


def _warning(monkeypatch, open_snapshot) -> str | None:
    from peerhub.extensions import dispatch_policy

    monkeypatch.setattr(dispatch_policy, "inspect_profile", lambda *a, **k: {"fields": {}})
    monkeypatch.setattr(dispatch_policy, "known_model_pools", lambda *a: {})
    monkeypatch.setattr(dispatch_policy, "profile_pool_mapping", lambda *a: (["G-5H", "3P-5H", "3P-7D"], "verified"))
    return dispatch_policy.stale_pool_warning(__file__, [("ag", "ag", "ag.opus", Path.cwd())], open_snapshot)


def test_ask_warning_names_the_left_out_pool_without_suggesting_a_refresh(monkeypatch, scope):
    assert _warning(monkeypatch, _snapshot(scope)) == (
        f"Warning: stale pool reading: {OMITTED}. Not reported by the last refresh: {OMITTED}.")
    aged = _warning(monkeypatch, _snapshot(scope, partial_age=QUOTA_TTL_SECONDS + 1))
    assert aged is not None and aged.endswith("Refresh: peerhub observation refresh --peers ag")
    assert "Not reported" not in aged


def test_diag_views_drop_the_refresh_hint_for_a_left_out_pool(monkeypatch, scope):
    from peerhub.cli.diag_plan_view import REFRESH_OMITTED_TEXT, _pool_lines
    from peerhub.cli.view import render_plan, render_view
    from peerhub.extensions import diag_quota

    report = ReadonlyDiag(__file__, connection_factory=_snapshot(scope)).render(
        ["peers", "streams", "resource_pools", "observations"], read_at=NOW)
    view = render_view(report, width=200)
    assert re.search(r"^ag 3P-5H last observed \S+ ago \(not reported by the last refresh\)$", view, re.M)
    assert "refresh --peers ag" not in view
    plan = render_plan(report, width=200)
    assert "3P-5H (not reported by the last refresh)" in plan and "refresh --peers ag" not in plan

    pool = {"ref": OMITTED, "peer": "ag", "depth": 0, "state": "aged", "left_pct": 96.0, "pace_pp": None,
            "resets_in_s": None, "resets_at": None, "action": "hold", "group": "stale", "effective_left_pct": 96.0,
            "effective_resets_in_s": None, "effective_resets_at": None, "limited_by": None}
    assert _pool_lines([{**pool, REFRESH_OMITTED_KEY: PARTIAL_AGE}], NOW)[1].endswith(REFRESH_OMITTED_TEXT)
    assert _pool_lines([pool], NOW)[1].endswith("| peerhub observation refresh --peers ag")

    quota_only = ReadonlyDiag(__file__, connection_factory=_snapshot(scope)).render(["observations"], read_at=NOW)
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **k: quota_only)
    table = diag_quota.format_quota_table(diag_quota.quota_report(__file__, peer="ag", read_at=NOW))
    assert "not reported by the last refresh" in table and "refresh --peers ag" not in table
