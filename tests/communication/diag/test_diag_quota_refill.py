"""Plan, diag and monitor read the same refill from one store (#1368)."""

import json
import time
from datetime import datetime

import pytest

from peerhub.cli import diag_cmd
from peerhub.cli.monitor_quota_view import with_retained_quota
from peerhub.core.quota_policy import format_pace
from peerhub.extensions import diag_quota
from peerhub.extensions.diag_read_model import plan_report_after
from peerhub.extensions.monitor_read_model import render_monitor_frame
from peerhub.extensions.observation_model import epoch_to_iso
from peerhub.extensions.quota_projection import observation_projection
from tests.communication.diag.test_diag_plan_339 import NOW, _report
from tests.communication.diag.test_diag_plan_retry import _at, _data, _five, _iso, _window
from tests.communication.diag.test_quota_views_one_truth import _cli, _patch, _plan, _row
from tests.communication.observation.test_quota_refill import (
    AT, BASELINE, PACE, PEER, POOL, R, T, refill_store, reading, seed,
)

pytestmark = [pytest.mark.unit, pytest.mark.diag]


def test_slow_refill_uses_the_measurement_clock_in_plan_and_report(refill_store, monkeypatch, capsys):
    from tools.quota_report import build_report, read_samples

    real_snapshot = diag_quota.read_quota_snapshot
    _patch(monkeypatch, [], profiles={f"{PEER}.standard": [POOL.rsplit(":", 1)[1]]})
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", real_snapshot)
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **kw: {})
    monkeypatch.setattr(time, "time", lambda: T + 76)
    refill = reading(T, 1.)
    seed(refill_store, reading(T - 100, .03), (*refill[:-2], epoch_to_iso(T + 75), (T + 75) * 1_000_000))

    samples = read_samples(refill_store.db_path)
    (reported,) = build_report(samples, now=T + 76)["open_7d"]
    (planned,) = json.loads(_cli(capsys, "diag", "--plan", "--json", db=str(refill_store.db_path)))["pools"]
    assert reported.get("pace_since") == planned.get("pace_since") == BASELINE
    assert reported["pace_pp"] == planned["health"]["effective_pace_pt"] == 0


@pytest.fixture
def readers(refill_store, monkeypatch, capsys, request):
    real_snapshot = diag_quota.read_quota_snapshot
    _patch(monkeypatch, [], profiles={f"{PEER}.standard": [POOL.rsplit(":", 1)[1]]})
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", real_snapshot)
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **kw: {})
    monkeypatch.setattr(time, "time", lambda: AT + 2)
    first = .03 if getattr(request, "param", True) else 1.
    seed(refill_store, reading(T - 10, first), reading(T, 1.), reading(AT, .88))
    return lambda *argv: _cli(capsys, "diag", *argv, db=str(refill_store.db_path))


@pytest.mark.parametrize("surface", ["plan-text", "plan-json", "quota-json", "diag-json", "monitor-json"])
def test_readers_show_the_same_refill(refill_store, readers, capsys, surface):
    if surface == "plan-text":
        row, note = _row(readers("--plan"), "cx R-7D")
        assert note == "paced from 03-20 01:20Z refill (100% left)"
        assert "+4.00" in row
        return
    if surface == "plan-json":
        (row,) = json.loads(readers("--plan", "--json"))["pools"]
        baseline, pace = row.get("pace_since"), row["health"]["effective_pace_pt"]
        assert row["routing_pace_pt"] == pace
    elif surface == "quota-json":
        (group,) = json.loads(readers("quota", "--json"))["pools"]
        (row,) = group["items"]
        baseline, pace = row["window"].get("pace_since"), row["projection"]["pace_pt"]
    elif surface == "diag-json":
        (row,) = json.loads(readers("--json"))["sections"]["observations"]["data"]["items"]
        baseline, pace = row["payload"].get("pace_since"), row["projection"]["pace_pt"]
    else:
        frame = json.loads(_cli(capsys, "monitor", "--snapshot", "--group", "capacity", "--json",
                                db=str(refill_store.db_path)))
        (row,) = frame["groups"]["capacity"]["data"]["observations"]
        baseline, pace = row["measurements"].get("pace_since"), row["projection"]["pace_pt"]
    assert baseline == BASELINE
    assert pace == pytest.approx(PACE)


def test_child_prints_its_weekly_routing_pace_and_refill(monkeypatch, capsys):
    shift = NOW - 2 - AT
    weekly = _window("cc", "C-7D", .88, observed=AT + shift, age=2., reset=R + shift)
    child = _window("cc", "C-5H", .7, observed=AT + shift, age=2., elapsed=.5)
    profiles = {"cc.standard": ["C-5H", "C-7D"]}
    for baseline in (None, {**BASELINE, "at": T + shift}):
        if baseline is not None:
            weekly["payload"]["pace_since"] = baseline
        items = [weekly, child]
        plan = json.loads(_plan(monkeypatch, capsys, items, "--json", profiles=profiles))
        by_pool = {row["pool"]: row for row in plan["pools"]}
        routing_pace = by_pool["C-7D"]["routing_pace_pt"]
        assert by_pool["C-5H"]["routing_pace_pt"] == routing_pace
        assert by_pool["C-5H"]["health"]["effective_pace_pt"] != routing_pace
        assert by_pool["C-5H"].get("pace_since") == baseline
        row, note = _row(_plan(monkeypatch, capsys, items, profiles=profiles), "cc C-5H")
        assert format_pace(routing_pace) in row.split()
        if baseline is not None:
            assert routing_pace == pytest.approx(PACE)
            assert note == f"paced from {time.strftime('%m-%d %H:%MZ', time.gmtime(baseline['at']))} refill (100% left)"


@pytest.mark.parametrize("readers", [False], indirect=True, ids=["no-refill"])
def test_no_refill_keeps_the_plan_and_diag_output(readers):
    (plan,) = json.loads(readers("--plan", "--json"))["pools"]
    (quota,) = json.loads(readers("quota", "--json"))["pools"][0]["items"]
    (diag,) = json.loads(readers("--json"))["sections"]["observations"]["data"]["items"]
    assert all("pace_since" not in fields for fields in (plan, quota["window"], diag["payload"]))
    assert plan["health"]["effective_pace_pt"] == -32.8
    assert quota["projection"]["pace_pt"] == diag["projection"]["pace_pt"] == -32.8
    assert "paced from" not in readers("--plan")


def test_monitor_retains_the_refilled_prior_after_a_failed_probe(refill_store, readers):
    seed(refill_store, reading(AT + 1, None, state="ERROR"))
    frame = render_monitor_frame(str(refill_store.db_path), ["capacity"], read_at=AT + 2, human=True)
    (row,) = frame["_human_observations"]
    assert row["state"] == "ERROR"
    assert row["_prior_measurement"].get("pace_since") == BASELINE
    display = with_retained_quota(frame)
    (retained,) = display["groups"]["capacity"]["data"]["observations"]
    assert retained["last_measurements"]["pace_since"] == BASELINE
    held = {"payload": retained["last_measurements"], "observed_at": retained["observed_at"], "state": "MEASURED"}
    assert observation_projection(held, AT + 2)["pace_pt"] == pytest.approx(PACE)


@pytest.mark.parametrize("failed", [False, True], ids=["current", "failed-probe"])
def test_monitor_refill_keeps_the_statement_count(refill_store, readers, failed):
    if failed:
        seed(refill_store, reading(AT + 1, None, state="ERROR"))
    statements = []
    frame = render_monitor_frame(str(refill_store.db_path), ["capacity"], read_at=AT + 2,
                                 human=True, trace_callback=statements.append)
    assert frame["groups"]["capacity"]["status"] == "OK"
    # Capacity SELECT, batched evidence SELECT, optional absence check and ROLLBACK.
    assert len(statements) == (4 if failed else 3)


def test_pace_until_moves_the_refill_with_the_window(refill_store, readers):
    until = AT + 600
    plan = json.loads(readers("--plan", "--json", "--max-pace-pp", "2", "--pace-until", epoch_to_iso(until)))
    assert plan["pick"] is None
    assert plan["next"]["not_before"] == "2030-03-20T08:10:00Z"

    report = diag_quota.read_quota_snapshot(refill_store.db_path, read_at=AT + 2)
    (moved,) = plan_report_after(report, until).sections["observations"].data["items"]
    assert moved["payload"].get("pace_since") == {**BASELINE, "at": T - (until - report.read_at)}
    (reset,) = plan_report_after(report, R).sections["observations"].data["items"]
    assert "pace_since" not in reset["payload"]


def _assert_retry_eligibility(monkeypatch, capsys, report, step, flags, profiles):
    at = datetime.fromisoformat(step["not_before"]).timestamp()

    def pick(when):
        replay = plan_report_after(report, when)
        return _data(monkeypatch, capsys, replay.sections["observations"].data["items"], *flags,
                     profiles=profiles, read_at=replay.read_at)["pick"]

    assert pick(at - 0.000001) is None
    assert pick(at) is not None


def test_pace_until_finds_the_crossing_of_the_shown_refill_pace(refill_store, readers, monkeypatch, capsys):
    flags = ("--plan", "--max-pace-pp", "2", "--pace-until", epoch_to_iso(AT + 3 * 3600))
    output = readers(*flags)
    row, note = _row(output, "cx R-7D")
    assert "+4.00" in row
    assert note == "paced from 03-20 01:20Z refill (100% left)"
    plan = json.loads(readers(*flags, "--json"))
    assert plan["pick"] is None
    # The shown PACE reaches +2pp at 10% of the interval from the refill to reset.
    step = plan["next"]
    assert step["not_before"] == _iso(T + (R - T) / 10)
    assert "not before 09:40Z" in output
    report = diag_quota.read_quota_snapshot(refill_store.db_path, read_at=AT + 2)
    _assert_retry_eligibility(monkeypatch, capsys, report, step, flags[1:],
                              {f"{PEER}.standard": [POOL.rsplit(":", 1)[1]]})


def test_pace_until_replays_a_late_start_without_a_future_refill(monkeypatch, capsys):
    observed, start, refill, until = (_at(clock) for clock in ("10:44:00", "10:46:00", "10:47:00", "14:00:00"))
    item = _five(.5, None, start=start, observed=observed)
    item["payload"]["pace_since"] = {"at": refill, "remaining_fraction": 1.0}
    flags = ("--max-pace-pp=0", "--pace-until", _iso(until))
    profiles = {"ag.default": ["G-5H"]}
    plan = _data(monkeypatch, capsys, [item], *flags, profiles=profiles)
    assert plan["pick"] is None
    assert plan["pools"][0]["routing_pace_pt"] is None
    # Half the clamped 302-minute window has elapsed at 13:15.
    step = plan["next"]
    assert step["not_before"] == _iso(_at("13:15:00"))
    assert step["reason"].startswith("not before 13:15Z")
    _assert_retry_eligibility(monkeypatch, capsys, _report(item), step, flags, profiles)
