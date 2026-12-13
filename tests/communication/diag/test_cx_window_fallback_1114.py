"""Pinning tests for #1114: any measured cx window duration backs diag --plan, pace and pick."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from peerhub.cli.diag_cmd import render_plan_pick
from peerhub.cli.diag_plan_view import plan_decision, plan_pick_scan, render_plan_text
from peerhub.cli.monitor_format import pool_gap
from peerhub.cli.view import render_plan
from peerhub.extensions.diag import DiagnosticReport, Section
from peerhub.extensions.diag_read_model import plan_data
from peerhub.extensions.monitor_quota import mapped_quota
from peerhub.extensions.observation_model import NOT_REPORTED_REASON
from peerhub.extensions.pool_health import pace_gaps, pool_health

pytestmark = [pytest.mark.unit]

NOW = 1_765_644_200.0  # 2025-12-13T16:43:20Z
HOUR = 3600.0
DAY = 86400.0
WEEK = 7 * DAY
MONTH = 30 * DAY


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reading(peer: str, pool: str, remaining: float | None, *, span: float, elapsed: float,
             age: float = 0.0, state: str = "MEASURED", reason: str | None = None) -> dict[str, object]:
    observed = NOW - age
    payload: dict[str, object] = {}
    if remaining is not None:
        start = observed - elapsed
        payload = {"remaining_fraction": remaining, "window_started_at": start, "resets_at": start + span}
    if reason is not None:
        payload["reason"] = reason
    return {
        "kind": "quota", "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}",
        "source": "codex_app_server" if peer == "cx" else "fixture",
        "state": state, "stored_state": state, "age_seconds": age, "ttl_seconds": 300.0,
        "observed_at": _iso(observed), "captured_at": _iso(observed),
        "effective_at_us": int(observed * 1_000_000), "payload": payload,
    }


def _report(*items: dict[str, object]) -> DiagnosticReport:
    return DiagnosticReport(
        status="OK", read_at=NOW, snapshot={},
        sections={
            "observations": Section("observations", "OK", {"items": list(items)}),
            "resource_pools": Section("resource_pools", "OK", {"pools": []}),
        },
    )


def _profile_facts() -> dict[str, dict[str, object]]:
    return {
        "cx.effort": {"pools": ["X-7D"], "mapping": "verified", "tier": "standard", "card": None},
        "cx.standard": {"pools": ["X-7D"], "mapping": "verified", "tier": "standard", "card": None},
        "cc.effort": {"pools": ["C-7D"], "mapping": "verified", "tier": "standard", "card": None},
    }


def _profiles_by_pool() -> dict[str, list[str]]:
    return {"X-7D": ["cx.effort", "cx.standard"], "C-7D": ["cc.effort"]}


@pytest.mark.parametrize("pool,span,elapsed", [
    ("X-30D", MONTH, 12 * DAY),
    ("X-14D", 14 * DAY, 6 * DAY),
    ("X-5H", 5 * HOUR, 2 * HOUR),
])
def test_diag_plan_and_pick_use_any_measured_cx_window_when_7d_absent(pool: str, span: float, elapsed: float):
    rep = _report(
        _reading("cx", pool, 0.62, span=span, elapsed=elapsed),
        _reading("cx", "X-7D", None, span=WEEK, elapsed=0, state="ABSENT", reason=f"{NOT_REPORTED_REASON}; plan=pro"),
        _reading("cc", "C-7D", 0.50, span=WEEK, elapsed=3.5 * DAY),
    )
    data = plan_data(rep, {"path": "mem", "source": "test"}, profiles_by_pool=_profiles_by_pool(),
                     profile_facts=_profile_facts())
    by_ref = {row["resource_pool_ref"]: row for row in data["pools"]}
    assert by_ref[f"quota:cx:{pool}"]["profiles"] == ["cx.effort", "cx.standard"]
    assert by_ref["quota:cx:X-7D"]["group"] == "n/a"
    assert data["gaps"]["baseline"] == pool
    assert data["gaps"]["pools"]["C-7D"] is not None

    candidates, skipped = plan_pick_scan(data)
    cx_candidates = [c for c in candidates if c["profile"].startswith("cx.")]
    assert cx_candidates and all(c["pool"] == f"quota:cx:{pool}" for c in cx_candidates)
    assert "unmeasured pool" not in skipped

    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="test")
    assert decision["pick"] is not None
    assert "cx.effort" in decision["usable"]
    text = render_plan_text(decision, admission_lines=[])
    assert f"cx {pool}" in text

    all_text = render_plan(rep, profiles_by_pool=_profiles_by_pool(), profile_facts=_profile_facts())
    assert f"cx {pool}" in all_text
    assert "cx.effort" in all_text
    assert not any(line.startswith("unknown") for line in all_text.splitlines())


def test_newly_started_30d_window_rest_blocks_cx_with_rest_not_unmeasured():
    # Issue #1114: 63% left (37% used) after 5h elapsed of a 30d (720h) window -> pace = 100*(0.37 - 5/720) ~= +36.31pp.
    rep = _report(
        _reading("cx", "X-30D", 0.63, span=MONTH, elapsed=5 * HOUR),
        _reading("cx", "X-7D", None, span=WEEK, elapsed=0, state="ABSENT", reason=f"{NOT_REPORTED_REASON}; plan=pro"),
    )
    data = plan_data(rep, {"path": "mem", "source": "test"}, profiles_by_pool={"X-7D": ["cx.effort"]},
                     profile_facts={"cx.effort": {"pools": ["X-7D"], "mapping": "verified", "tier": "standard", "card": None}})
    x30 = next(row for row in data["pools"] if row["pool"] == "X-30D")
    assert x30["pace_pt"] == pytest.approx(100.0 * (0.37 - (5 * HOUR) / MONTH), abs=1e-9)
    assert x30["group"] == "rest"

    candidates, skipped = plan_pick_scan(data)
    assert candidates == []
    assert skipped == {"quota pace calls for rest": 1}
    assert "reason=quota pace calls for rest 1" in render_plan_pick(data)

    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="test")
    assert decision["next"]["action"] == "wait"
    assert decision["next"]["pool"] == "quota:cx:X-30D"


def test_x7d_and_x5h_keep_working_when_upstream_reports_them_again():
    rep = _report(
        _reading("cx", "X-7D", 0.74, span=WEEK, elapsed=2 * DAY),
        _reading("cx", "X-5H", 0.80, span=5 * HOUR, elapsed=1 * HOUR),
        _reading("cx", "X-30D", 0.93, span=MONTH, elapsed=1 * DAY, age=2 * DAY, state="STALE"),
        _reading("cc", "C-7D", 0.50, span=WEEK, elapsed=3.5 * DAY),
    )
    data = plan_data(rep, {"path": "mem", "source": "test"}, profiles_by_pool=_profiles_by_pool(),
                     profile_facts=_profile_facts())
    by_ref = {row["resource_pool_ref"]: row for row in data["pools"]}
    assert by_ref["quota:cx:X-7D"]["profiles"] == ["cx.effort", "cx.standard"]
    assert by_ref["quota:cx:X-30D"]["profiles"] == []
    assert by_ref["quota:cx:X-5H"]["parent"] == "X-7D"
    assert data["gaps"]["baseline"] == "X-7D"

    candidates, _ = plan_pick_scan(data)
    cx = next(c for c in candidates if c["profile"] == "cx.effort")
    assert cx["pool"] == "quota:cx:X-7D"


def test_short_cx_window_uses_longer_measured_cx_window_as_parent_and_baseline():
    rep = _report(
        _reading("cx", "X-30D", 0.62, span=MONTH, elapsed=12 * DAY),
        _reading("cx", "X-5H", 0.80, span=5 * HOUR, elapsed=1 * HOUR),
        _reading("cx", "X-7D", None, span=WEEK, elapsed=0, state="ABSENT", reason=f"{NOT_REPORTED_REASON}; plan=pro"),
        _reading("cc", "C-7D", 0.50, span=WEEK, elapsed=3.5 * DAY),
    )
    data = plan_data(rep, {"path": "mem", "source": "test"}, profiles_by_pool=_profiles_by_pool(),
                     profile_facts=_profile_facts())
    by_ref = {row["resource_pool_ref"]: row for row in data["pools"]}
    assert by_ref["quota:cx:X-5H"]["parent"] == "X-30D"
    assert by_ref["quota:cx:X-5H"]["routing_pace_pt"] == by_ref["quota:cx:X-30D"]["pace_pt"]
    assert data["gaps"]["baseline"] == "X-30D"


def test_all_cx_windows_absent_stays_unmeasured_and_no_pace_baseline():
    rep = _report(
        _reading("cx", "X-7D", None, span=WEEK, elapsed=0, state="ABSENT", reason=f"{NOT_REPORTED_REASON}; plan=pro"),
        _reading("cx", "X-5H", None, span=5 * HOUR, elapsed=0, state="ABSENT", reason=f"{NOT_REPORTED_REASON}; plan=pro"),
        _reading("cc", "C-7D", 0.50, span=WEEK, elapsed=3.5 * DAY),
    )
    data = plan_data(rep, {"path": "mem", "source": "test"}, profiles_by_pool={"X-7D": ["cx.effort"]},
                     profile_facts={"cx.effort": {"pools": ["X-7D"], "mapping": "verified", "tier": "standard", "card": None}})
    assert data["gaps"]["baseline"] is None
    candidates, skipped = plan_pick_scan(data)
    assert candidates == []
    assert skipped == {"unmeasured pool": 1}


def test_pace_gaps_and_monitor_pool_gap_label_use_measured_x30d_baseline():
    x30 = pool_health(_reading("cx", "X-30D", 0.60, span=MONTH, elapsed=12 * DAY), None, NOW)
    c7 = pool_health(_reading("cc", "C-7D", 0.50, span=WEEK, elapsed=3.5 * DAY), None, NOW)
    gaps = pace_gaps({"X-30D": x30, "C-7D": c7})
    assert gaps["baseline"] == "X-30D"
    assert gaps["pools"]["C-7D"] == pytest.approx(c7["pace_pt"] - x30["pace_pt"], abs=1e-12)

    lines = pool_gap([
        {"pool": "X-30D", "retired": False, "state": "ok", "reading": {"state": "MEASURED"}, "health": x30},
        {"pool": "C-7D", "retired": False, "state": "ok", "reading": {"state": "MEASURED"}, "health": c7},
    ], width=100, unicode=False)
    assert any(line.startswith("gap vs X-30D (pp): C-7D ") for line in lines)


def test_mapped_quota_falls_back_to_measured_cx_window_when_configured_absent():
    reason = f"{NOT_REPORTED_REASON}; plan=pro"
    absent_7d = {"pool_ref": "quota:cx:X-7D", "state": "ABSENT", "effective_at_us": 10, "reason": reason}
    measured_30d = {"pool_ref": "quota:cx:X-30D", "state": "MEASURED", "effective_at_us": 10,
                    "measurements": {"remaining_fraction": 0.62}, "source": "codex_app_server", "age_seconds": 1.0}
    q = mapped_quota(["X-7D"], [absent_7d, measured_30d])
    assert q is not None
    assert (q["state"], q["pool_ref"], q["percent"]) == ("MEASURED", "quota:cx:X-30D", 62.0)
