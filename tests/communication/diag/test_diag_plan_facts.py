"""Extra JSON evidence for planning a wave from stored quota readings."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.view import PLAN_EARLY_TAG, render_plan, render_view
from peerhub.extensions.diag_read_model import PLAN_GATE_TAG, dashboard_data, plan_data
from peerhub.extensions.quota_windows import FAMILIES
from peerhub.core.load_limits import PLAN_NA_POOLS_LABEL, PLAN_NA_POOLS_LIMIT, ResourceSample, load_snapshot
from peerhub.core.quota_policy import PLAN_SPEND_PACE_PT, QUOTA_TTL_SECONDS, format_pace
from peerhub.extensions.diag import ReadonlyDiag
from peerhub.core.quota_policy import LOW_QUOTA_FRACTION
from peerhub.extensions.observation_model import epoch_to_iso, instant_us
from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, NOW, _item, _report

FRESH_AGE = QUOTA_TTL_SECONDS / 2
AGED = QUOTA_TTL_SECONDS * 2
SHORT = 5 * HOUR
WEEK = 7 * DAY
FACT_FIELDS = {"age_seconds", "ttl_seconds", "fast", "family", "parent", "gates"}
HEALTH_FIELDS = {"even_left_pct", "exhaust_in_seconds", "exhaust_before_reset", "stale", "limited_by", "own_left_pct"}
WEEKLY_PROFILES = {"C-7D": ["cc.standard", "cc.fable"], "F-7D": ["cc.fable"]}


def _rows(report, profiles=None):
    return {r["resource_pool_ref"]: r for r in plan_data(report, {}, profiles_by_pool=profiles)["pools"]}


@pytest.mark.parametrize("peer,parent_pool,child_pool,consumers", [
    ("cc", "C-7D", "F-7D", WEEKLY_PROFILES),
    ("ag", "G-7D", "G-5H", {"G-7D": ["ag.deepthink"], "G-5H": ["ag.deepthink"]}),
])
@pytest.mark.parametrize("parent_left", [None, .7])
def test_plan_child_routes_with_its_weekly_parent(peer, parent_pool, child_pool, consumers, parent_left):
    from peerhub.cli.diag_plan_view import plan_decision

    parent = _item(peer, parent_pool, parent_left, span=WEEK, elapsed=WEEK / 2,
                   state="UNKNOWN" if parent_left is None else "MEASURED")
    child = _item(peer, child_pool, .6, span=WEEK if child_pool.endswith("7D") else SHORT, elapsed=HOUR)
    data = plan_data(_report(parent, child), {}, profiles_by_pool=consumers, profile_facts={})
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="test")
    pools = {row["ref"]: row for row in decision["pools"]}
    parent_row, child_row = pools[parent["resource_pool_ref"]], pools[child["resource_pool_ref"]]
    assert child_row["parent"] == parent_pool
    assert child_row["pace_pp"] == parent_row["pace_pp"] == (None if parent_left is None else -20)
    if parent_left is None:
        assert child_row["state"] == "?" and child_row["action"] == "wait" and not child_row["pick_ready"]


@pytest.mark.parametrize("peer,pool,short,expected", [
    ("cx", "X-7D", None, "cx.effort"),
    ("cc", "C-7D", "C-5H", "cc.deepthink"),
    ("ag", "G-7D", "G-5H", "ag.deepthink"),
    ("ag", "3P-7D", "3P-5H", "ag.opus"),
])
def test_pick_uses_packaged_mapping_for_a_usable_pool(monkeypatch, peer, pool, short, expected):
    from peerhub.cli.diag_cmd import _diagnostic_profiles, render_plan_pick
    from peerhub.extensions.adapters import profiles
    from peerhub.extensions.diag_read_model import plan_profile_facts

    layer = profiles.packaged_profile_layer()
    monkeypatch.setattr(profiles, "_load_layers", lambda _: [("packaged", layer)])
    catalog = []
    _, consumers = _diagnostic_profiles(catalog)
    evidence = [_item(peer, pool, .8, span=WEEK, elapsed=WEEK / 2)]
    if short:
        evidence.append(_item(peer, short, .8, span=SHORT, elapsed=SHORT / 2))
    data = plan_data(_report(*evidence), {}, profiles_by_pool=consumers,
                     profile_facts=plan_profile_facts(catalog, []))
    assert render_plan_pick(data).startswith(f"PICK profile={expected} pool=")


def test_pick_prefers_lowest_pace_over_rate_and_reserve():
    from peerhub.cli.diag_cmd import render_plan_pick

    report = _report(_item("cc", "C-7D", .7, span=WEEK, elapsed=WEEK * .7),
                     _item("cx", "X-7D", .8, span=WEEK, elapsed=WEEK / 2))
    profiles = {"cc.standard": {"pools": ["C-7D"], "mapping": "verified", "usable_pct": 80},
                "cx.standard": {"pools": ["X-7D"], "mapping": "verified", "usable_pct": 100}}
    assert render_plan_pick(plan_data(report, {}, profile_facts=profiles)).startswith("PICK profile=cc.standard ")


def test_pace_inputs_keep_the_measured_pool_and_effective_parent_separate():
    parent = _item("cc", "C-7D", 0.7, span=WEEK, elapsed=0.4 * WEEK, age=0)
    child = _item("cc", "F-7D", 0.9, span=WEEK, elapsed=0.5 * WEEK, age=0)
    row = _rows(_report(parent, child), WEEKLY_PROFILES)[child["resource_pool_ref"]]
    own, effective = row["pace_inputs"]["own"], row["pace_inputs"]["effective"]
    assert own["remaining_fraction"] == 0.9
    assert effective["resource_pool_ref"] == parent["resource_pool_ref"]
    assert effective["remaining_fraction"] == 0.7
    assert (effective["measured_at"] - effective["window_started_at"]) / (effective["resets_at"] - effective["window_started_at"]) == 0.4
    assert row["health"]["effective_pace_pt"] == -10
    weekly = _item("cx", "X-7D", 0.9, span=WEEK, elapsed=5.5 * HOUR, age=0)
    row = _rows(_report(weekly))[weekly["resource_pool_ref"]]
    assert row["pace_inputs"]["own"] == row["pace_inputs"]["effective"]
    assert row["target_pct_per_hour"] == pytest.approx(90 / 162.5)


def test_dashboard_ignores_a_weekly_cap_after_a_relative_reset():
    parent = _item("cc", "C-7D", 0, span=WEEK, elapsed=WEEK - 30, age=60)
    parent["payload"].pop("resets_at")
    parent["payload"]["reset_in_seconds"] = 30
    child = _item("cc", "F-7D", .8, span=WEEK, elapsed=WEEK / 2)
    report = _report(parent, child)
    row = _rows(report, WEEKLY_PROFILES)[child["resource_pool_ref"]]
    assert row["limited_by"] is None and row["left_pct"] == 80
    rendered = render_view(report, width=140, profiles_by_pool=WEEKLY_PROFILES)
    line = next(line for line in rendered.splitlines() if line.startswith("cc   F-7D"))
    assert "80%" in line and "exhausted" not in line and "(cap C-7D)" not in line
    assert dashboard_data(report, profiles_by_pool=WEEKLY_PROFILES)["threats"]["exhausted_pools"] == []


def test_dashboard_uses_the_effective_reset_for_a_weekly_cap_forecast():
    parent = _item("cc", "C-7D", .11, span=WEEK, elapsed=.8 * WEEK, age=0)
    child = _item("cc", "F-7D", .8, span=WEEK, elapsed=WEEK - 3 * HOUR, age=0)
    report = _report(parent, child)
    row = _rows(report, WEEKLY_PROFILES)[child["resource_pool_ref"]]
    assert row["limited_by"] == parent["resource_pool_ref"]
    assert row["health"]["effective_reset_in_seconds"] == 3 * HOUR
    assert row["exhaust_in_seconds"] > 10 * HOUR and not row["exhaust_before_reset"]
    rendered = render_view(report, width=140, profiles_by_pool=WEEKLY_PROFILES)
    line = next(line for line in rendered.splitlines() if line.startswith("cc   F-7D"))
    assert "11%" in line and "3h" in line and "= on pace (cap C-7D)" in line
    assert dashboard_data(report, profiles_by_pool=WEEKLY_PROFILES)["threats"]["threatened_pools"] == [parent["resource_pool_ref"]]


def _flash_windows():
    return (_item("ag", "G-5H", .3, span=SHORT, elapsed=SHORT - FRESH_AGE / 2, age=FRESH_AGE),
            _item("ag", "G-7D", .5, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE),
            _item("ag", "A-5H", 0, span=SHORT, elapsed=HOUR, age=FRESH_AGE))


@pytest.mark.parametrize("with_profiles", [False, True])
def test_reset_short_window_holds_without_gating_and_keeps_a_placeholder_row_in_both_views(with_profiles):
    from peerhub.cli.monitor_view import render_grouped_frame
    from tests.communication.diag.test_monitor_activity_view import pool
    from tests.communication.diag.test_monitor_plain_golden import _payload

    report = _report(*_flash_windows())
    profiles = {"G-5H": ["ag.effort"], "G-7D": ["ag.effort"]} if with_profiles else None
    rows = _rows(report, profiles)
    weekly, short, argon = (rows[f"quota:ag:{pool}"] for pool in ("G-7D", "G-5H", "A-5H"))
    assert short["action"] == "hold" and short["reason"] == "window reset; refresh"
    assert short["left_pct"] == 30 and short["pace_pt"] is None and short["resets_in_seconds"] == -FRESH_AGE / 2
    assert weekly["action"] == "hold" and weekly["binding"] == weekly["pool"] and weekly["gates"] == []
    assert weekly["parent"] is None and short["parent"] == weekly["pool"]
    assert weekly["family"] == short["family"] == FAMILIES["G"]
    assert argon["family"] == FAMILIES["A"] and argon["parent"] is None
    assert short["gates"] == argon["gates"] == []
    assert weekly["age_seconds"] == FRESH_AGE and weekly["ttl_seconds"] == QUOTA_TTL_SECONDS

    out = render_plan(report, width=100, profiles_by_pool=profiles)
    assert "stale (refresh: peerhub observation refresh --peers ag): ag G-5H" in out
    assert "ag G-7D  hold" in out

    payload = _payload([], [pool("ag", "G-5H", .3, reset=-FRESH_AGE / 2), pool("ag", "G-7D", .5)],
                       selected_groups=["capacity"])
    options = dict(view="plain", width=120)
    for expand in (False, True):
        lines = render_grouped_frame(payload, expand=expand, **options).splitlines()
        parent = next(i for i, line in enumerate(lines) if " G-7D " in line)
        children = [i for i, line in enumerate(lines) if re.fullmatch(r" +└─ G-5H reset · refresh pending", line)]
        assert len(children) == 1
        child = children[0]
        assert parent < child
        between = lines[parent + 1:child]
        if expand:
            assert any(line.lstrip().startswith("reset ") for line in between)
            assert all(line.startswith("  ") for line in between)
        else:
            assert not between
    assert "ag G-5H n/a (quota window expired)" not in render_grouped_frame(payload, expand=True, **options)


def test_weekly_gates_use_each_siblings_own_action_and_skip_na_reset_and_other_accounts():
    _, weekly, _ = _flash_windows()
    rested = _item("ag", "G-5H", .3, span=SHORT, elapsed=HOUR, age=FRESH_AGE)
    usable = _item("ag", "G-1H", .9, span=HOUR, elapsed=HOUR / 2, age=FRESH_AGE)
    absent = _item("ag", "G-1D", None, span=DAY, elapsed=HOUR, state="ABSENT",
                   reason="not reported by provider", age=FRESH_AGE)
    other_account = {**rested, "resource_pool_ref": "quota:other:G-2H"}
    reset = _item("ag", "G-3H", .3, span=3 * HOUR, elapsed=3 * HOUR - FRESH_AGE / 2, age=FRESH_AGE)
    report = _report(weekly, rested, usable, absent, other_account, reset)
    rows = _rows(report)
    assert rows[usable["resource_pool_ref"]]["action"] == "rest"  # inherits the 5H action
    assert rows[absent["resource_pool_ref"]]["action"] == "n/a"
    gates = rows[weekly["resource_pool_ref"]]["gates"]
    rested_row = _rows(_report(rested))[rested["resource_pool_ref"]]
    assert gates == [
        {"pool": rested_row["pool"], "action": rested_row["action"], "reason": rested_row["reason"]},
    ]
    assert rows[reset["resource_pool_ref"]]["action"] == "hold"
    text = render_plan(report, width=120)
    assert "ag G-7D 50% (gate: G-5H)" in next(line for line in text.splitlines() if line.startswith("rest:"))
    assert rows[other_account["resource_pool_ref"]]["parent"] is None


def test_registry_only_window_has_unknown_age_and_the_policy_ttl():
    report = _report()
    pools = report.sections["resource_pools"]
    ref = "quota:cc:C-7D"
    report.sections["resource_pools"] = replace(pools, data={"pools": [
        {"resource_pool_id": ref, "provider": "cc", "kind": "QUOTA"}
    ]})
    row = _rows(report)[ref]
    assert row["age_seconds"] is None and row["ttl_seconds"] == QUOTA_TTL_SECONDS
    assert row["family"] == FAMILIES["C"] and row["fast"] is False and row["gates"] == []


@pytest.mark.parametrize("peer,pool", [("cx", "X-7D"), ("cc", "C-7D")])
@pytest.mark.parametrize("prior", ["own", "elapsed", "missing", "unscoped"])
@pytest.mark.parametrize("poolless", [False, True])
def test_scoped_plan_explains_failed_capture_without_using_its_prior(monkeypatch, peer, pool, prior, poolless):
    from peerhub.cli.diag_plan_view import plan_candidates, plan_decision, plan_summary, render_plan_text
    from peerhub.extensions import diag_quota

    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _peer: "local")
    failed = _item(peer, pool, None, span=WEEK, elapsed=HOUR, state="ERROR", age=10)
    ref = failed["resource_pool_ref"]
    failed["payload"] = {"account_scope": "local", "condition": "probe_failed"}
    if poolless:
        failed["resource_pool_ref"] = None
    foreign = _item(peer, pool, .8, span=WEEK, elapsed=HOUR, age=5)
    foreign["payload"]["account_scope"] = "foreign"
    own = _item(peer, pool, .24, span=WEEK, elapsed=HOUR, age=FRESH_AGE)
    if prior != "unscoped":
        own["payload"]["account_scope"] = "local"
    if prior == "elapsed":
        own["payload"]["resets_at"] = NOW - 1
    if poolless:
        report = _report(foreign, failed)
        if prior != "missing":
            field = "conclusive_priors" if prior == "unscoped" else "items"
            report.sections["observations"].data.setdefault(field, []).append(own)
    else:
        conn = _observation_connection()
        items = (foreign, failed) if prior == "missing" else (own, foreign, failed)
        for seq, item in enumerate(items, 1):
            conn.execute("INSERT INTO observations VALUES (?, ?, ?, ?, 'quota', 'test', ?, ?, ?, ?, ?)",
                         (seq, str(seq), peer, ref, item["state"], json.dumps(item["payload"]), item["observed_at"],
                          item["observed_at"], instant_us(item["observed_at"])))
        report = ReadonlyDiag(":memory:", connection_factory=lambda _: conn, quota_scope=diag_quota.probe_quota_scope).render(
            ["observations"], NOW)

    profiles = {f"{peer}.standard": {"mapping": "verified", "pools": [pool]}}
    data = plan_data(report, {}, profile_facts=profiles)
    row, = data["pools"]
    expected = ({"left_pct": 24, "age_seconds": FRESH_AGE, "resets_at": own["payload"]["resets_at"]}
                if prior in {"own", "elapsed"} else None)
    expected_reason = "scope_mismatch" if poolless and prior == "missing" else "probe_failed"
    assert row["resource_pool_ref"] == ref and row["quota_reason"] == expected_reason
    assert row["last_observation"] == expected
    assert row["left_pct"] is row["effective_left_pct"] is row["target_pct_per_hour"] is None
    assert row["action"] == "blocked" and plan_candidates(data) == []
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    evidence = plan_summary(decision)["pool_evidence"][ref]
    assert evidence == {"quota_reason": expected_reason, "last_observation": expected}
    text = render_plan_text(decision, admission_lines=[])
    assert expected_reason.replace("_", " ") in text and "80%" not in text
    assert ("last 24% aged" in text) == (expected is not None)
    if expected is not None:
        assert "observed reset" in text and "next: none known" in text


@pytest.mark.parametrize("busy,reason,expected_left", [
    (True, "quota_probe_delayed_by_load", 66),
    (False, "claude_usage_timeout", None),
])
def test_plan_shows_cc_timeout_reason_and_retains_readings_during_load(monkeypatch, busy, reason, expected_left):
    from peerhub.cli.diag_plan_view import plan_decision, plan_summary, render_plan_text
    from peerhub.core.load_limits import ResourceSample
    from peerhub.extensions import diag_quota, quota_capture
    from peerhub.extensions.observation_model import EvidenceState
    from peerhub.extensions.quota_probes.common import fail_closed

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        def persist(self, obs):
            pass

    def timeout(ids, instance_id, profile_id, **options):
        return [fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR, NOW - 10, 300,
                            peer=instance_id, extra={"reason": "claude_usage_timeout"})]

    monkeypatch.setattr(quota_capture, "ObservationStore", Store)
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda store: None)
    monkeypatch.setattr(quota_capture, "_probe_account_scope", lambda *a, **kw: "local")
    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _: "local")
    capture = quota_capture.refresh_quota(__file__, ["cc"], pollers={"cc": timeout},
                                          version_checker=lambda _: None,
                                          resource_reader=lambda: ResourceSample(cpu_busy_pct=100 if busy else 10))
    failed, = capture["observations"]
    assert failed["payload"]["reason"] == reason
    assert failed["resource_pool_ref"] is None
    failed["age_seconds"] = 10

    fable = _item("cc", "F-7D", .66, span=WEEK, elapsed=HOUR, state="STALE", age=420)
    fable["payload"]["account_scope"] = "local"
    report = _report(failed, fable)
    data = plan_data(report, {}, profiles_by_pool=WEEKLY_PROFILES, profile_facts={})
    row, = data["pools"]
    assert row["left_pct"] == expected_left
    assert row["probe_reason"] == reason
    assert row["age_seconds"] == (420 if busy else 10)
    assert row["group"] == ("stale" if busy else "unknown")
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    assert plan_summary(decision)["pool_evidence"]["quota:cc:F-7D"]["probe_reason"] == reason
    line = next(line for line in render_plan_text(decision, admission_lines=[]).splitlines()
                if line.startswith("cc F-7D"))
    assert ("66%" in line if busy else "?" in line)
    assert ("probe delayed by load" if busy else "claude_usage_timeout") in line


def test_scoped_monitor_ages_own_prior_and_masks_foreign_prior(monkeypatch):
    from peerhub.cli import monitor_quota_view
    from peerhub.cli.monitor_view import render_grouped_frame

    monkeypatch.setattr(monitor_quota_view, "probe_quota_scope", lambda _peer: "local")
    failed = {"observation_id": "failed", "peer_id": "cc", "pool_ref": "quota:cc:C-7D", "state": "ERROR",
              "age_seconds": 10, "ttl_seconds": QUOTA_TTL_SECONDS, "reason": "timeout",
              "last_measurements": {"account_scope": "local"},
              "_prior_age": FRESH_AGE, "_prior_measurement": {"account_scope": "local", "remaining_fraction": .24,
                                                               "resets_at": NOW + HOUR}}
    foreign = {"observation_id": "foreign", "peer_id": "cc", "pool_ref": "quota:cc:C-5H", "state": "MEASURED",
               "age_seconds": 5, "last_measurements": {"account_scope": "foreign", "remaining_fraction": .8,
                                                       "resets_at": NOW + HOUR}}
    payload = {"read_at": NOW, "selected_groups": ["capacity"], "_human_observations": [failed, foreign],
               "groups": {"capacity": {"status": "OK", "data": {"observations": [failed, foreign]}}}}
    display = monitor_quota_view.with_retained_quota(monitor_quota_view.display_retired_windows(payload))
    _, _, rows = monitor_quota_view.frame_pools(display, {})
    by_pool = {row["pool"]: row for row in rows}
    assert by_pool["C-7D"]["remaining"] == .24 and by_pool["C-7D"]["state"] == "aged"
    assert by_pool["C-7D"]["reset_seconds"] == HOUR
    assert by_pool["C-5H"]["remaining"] is None and by_pool["C-5H"]["reason"] == "scope_mismatch"
    assert display["_quota_probe_notes"] and failed["state"] == "ERROR"
    retained = display["_human_observations"][0]
    assert retained["ttl_seconds"] == QUOTA_TTL_SECONDS and retained["measurements"] is None
    for expand in (False, True):
        text = render_grouped_frame(payload, view="plain", width=120, expand=expand)
        assert "24%" in text and "aged" in text and "80%" not in text
    failed["_prior_measurement"]["remaining_fraction"] = 0
    display = monitor_quota_view.with_retained_quota(monitor_quota_view.display_retired_windows(payload))
    rows = monitor_quota_view.frame_pools(display, {})[2]
    assert any(row["remaining"] == 0 and row["state"] == "aged" for row in rows)
    assert "pool_out" not in {alert["kind"] for alert in monitor_quota_view.with_quota_verdict(display, rows)["alerts"]}
    failed["_prior_measurement"]["account_scope"] = "foreign"
    display = monitor_quota_view.with_retained_quota(monitor_quota_view.display_retired_windows(payload))
    assert all(row["remaining"] is None for row in monitor_quota_view.frame_pools(display, {})[2])


@pytest.mark.parametrize("age,state", [(QUOTA_TTL_SECONDS - 1, "fast"), (QUOTA_TTL_SECONDS, "aged")])
def test_plan_and_monitor_snapshot_share_fast_aged_boundary(monkeypatch, capsys, age, state):
    from peerhub.cli import diag_cmd, monitor_quota_view, store_select
    from peerhub.extensions import diag_quota, monitor_read_model
    from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY

    reading = _item("cc", "C-7D", .4, span=WEEK, elapsed=DAY, age=age,
                    state="MEASURED" if age < QUOTA_TTL_SECONDS else "STALE")
    reading["payload"]["account_scope"] = "local"
    reading["projection_samples"] = 2
    delay = {**reading, "resource_pool_ref": None, "state": "ERROR", "age_seconds": 10,
             "observed_at": epoch_to_iso(NOW - 10),
             "payload": {"account_scope": "local", "reason": QUOTA_PROBE_LOAD_DELAY}}
    observations = [{**item, "peer_id": item["subject_ref"], "pool_ref": item["resource_pool_ref"],
                     "stored_state": "MEASURED" if item is reading else "ERROR",
                     "reason": item["payload"].get("reason"), "last_measurements": item["payload"]}
                    for item in (reading, delay)]
    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _: "local")
    monkeypatch.setattr(monitor_quota_view, "probe_quota_scope", lambda _: "local")
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **k: _report(reading, delay))
    monkeypatch.setattr(diag_cmd, "_diagnostic_profiles", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **k: {})
    monkeypatch.setattr(store_select, "report_missing_store", lambda *a, **k: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **k: {
        "status": "OK", "read_at": NOW, "errors": {}, "_human_observations": observations,
        "groups": {"capacity": {"status": "OK", "data": {"observations": observations}}}})

    assert main(["--db", __file__, "diag", "--plan"]) == 0
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("cc C-7D"))
    assert main(["--db", __file__, "monitor", "--snapshot", "--json"]) == 0
    pool, = json.loads(capsys.readouterr().out)["decision"]["pools"]
    assert line.split()[2] == pool["state"] == state


def test_unknown_reader_scope_keeps_measured_quota_and_pick(monkeypatch):
    from peerhub.cli.diag_plan_view import plan_candidates
    from peerhub.extensions import diag_quota

    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _peer: None)
    reading = _item("ag", "G-7D", .8, span=WEEK, elapsed=WEEK / 2)
    reading["payload"]["account_scope"] = "stored-scope"
    failed = _item("ag", "G-7D", None, span=WEEK, elapsed=HOUR, state="ERROR", age=0)
    failed["resource_pool_ref"] = None
    failed["payload"] = {"account_scope": "stored-scope"}
    profiles = {"ag.standard": {"pools": ["G-7D"], "mapping": "verified"}}
    data = plan_data(_report(reading, failed), {}, profile_facts=profiles)
    row, = data["pools"]
    assert row["left_pct"] == 80 and "quota_reason" not in row
    assert [candidate["profile"] for candidate in plan_candidates(data)] == ["ag.standard"]


@pytest.mark.parametrize("scoped", [False, True])
def test_scoped_elapsed_reset_uses_observed_time_without_countdown(monkeypatch, scoped):
    from peerhub.cli.diag_plan_view import plan_decision, render_plan_text
    from peerhub.extensions import diag_quota

    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _peer: "local")
    reading = _item("cc", "C-7D", .24, span=WEEK, elapsed=WEEK)
    if scoped:
        reading["payload"]["account_scope"] = "local"
    data = plan_data(_report(reading), {}, profile_facts={})
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    text = render_plan_text(decision, admission_lines=[])
    [pool] = decision["pools"]
    assert instant_us(pool["resets_at"]) == round(reading["payload"]["resets_at"] * 1e6)
    assert pool["resets_in_s"] is None and "passed" in text and "next: refresh cc C-7D" in text
    assert ("reset elapsed" in next(line for line in text.splitlines() if line.startswith("cc C-7D"))) is scoped


def test_scoped_plan_preserves_observed_zero_and_provider_absence(monkeypatch):
    from peerhub.cli.diag_plan_view import plan_candidates
    from peerhub.extensions import diag_quota

    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _peer: "local")
    zero = _item("cx", "X-7D", 0, span=WEEK, elapsed=HOUR)
    omitted = _item("cx", "X-5H", None, span=SHORT, elapsed=HOUR, state="ABSENT", age=AGED,
                    reason="not reported by provider")
    for item in (zero, omitted):
        item["payload"]["account_scope"] = "local"
    report = _report(zero, omitted)
    profiles = {"cx.standard": {"pools": ["X-5H", "X-7D"], "mapping": "verified"}}
    data = plan_data(report, {}, profile_facts=profiles)
    rows = {row["pool"]: row for row in data["pools"]}
    assert (rows["X-7D"]["left_pct"], rows["X-7D"]["action"]) == (0, "blocked")
    assert (rows["X-5H"]["group"], rows["X-5H"]["gates"]) == ("n/a", [])
    assert plan_candidates(data) == []


def test_scoped_weekly_parent_follows_configured_consumers():
    common = _item("cc", "C-7D", .5, span=WEEK, elapsed=WEEK / 2)
    fable = _item("cc", "F-7D", .5, span=WEEK, elapsed=WEEK / 2)
    ref = fable["resource_pool_ref"]
    report = _report(common, fable)
    profiles = {"C-7D": ["cc.standard", "cc.fable"], "F-7D": ["cc.fable"]}
    assert _rows(report, profiles)[ref]["parent"] == "C-7D"
    assert _rows(report, {**profiles, "C-7D": ["cc.fable"]})[ref]["parent"] is None
    assert _rows(report, {**profiles, "F-7D": ["cc.eff"],
                          "C-7D": ["cc.effort", "cc.fable", "cc.standard"]})[ref]["parent"] is None


def _observation_connection():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE observations (capture_seq INTEGER PRIMARY KEY, observation_id TEXT, subject_ref TEXT, "
                 "resource_pool_ref TEXT, kind TEXT, source TEXT, state TEXT, payload_json TEXT, observed_at TEXT, "
                 "captured_at TEXT, effective_at_us INTEGER)")
    return conn


def test_dispatch_stale_warning_retains_the_readers_scope_behind_a_foreign_rollup(monkeypatch):
    from peerhub.extensions import dispatch_policy
    from peerhub.extensions.diag_quota import probe_quota_scope

    monkeypatch.setenv("CODEX_HOME", str(Path.cwd() / "dispatch-config"))
    monkeypatch.setattr("peerhub.extensions.diag.time.time", lambda: NOW)
    monkeypatch.setattr(dispatch_policy, "inspect_profile", lambda *a, **k: {"fields": {}})
    monkeypatch.setattr(dispatch_policy, "known_model_pools", lambda *a: {})
    monkeypatch.setattr(dispatch_policy, "profile_pool_mapping", lambda *a: (["X-7D"], "verified"))
    ref = "quota:cx:X-7D"
    scope = probe_quota_scope("cx")
    assert scope is not None

    def open_snapshot(_):
        conn = _observation_connection()
        conn.execute("CREATE TABLE observation_rollups (subject_ref, kind, pool_key, latest_capture_seq)")
        conn.execute("INSERT INTO observation_rollups VALUES ('cx', 'quota', ?, 2)", (ref,))
        for seq, account, age in ((1, scope, AGED + 10), (2, "foreign", AGED)):
            stamp = epoch_to_iso(NOW - age)
            payload = {"account_scope": account, "remaining_fraction": .4, "resets_at": NOW + HOUR}
            conn.execute("INSERT INTO observations VALUES (?, ?, 'cx', ?, 'quota', 'codex_app_server', 'MEASURED', ?, ?, ?, ?)",
                         (seq, str(seq), ref, json.dumps(payload), stamp, stamp, instant_us(stamp)))
        return conn

    assert dispatch_policy.stale_pool_warning(__file__, [("cx", "cx", "cx.standard", Path.cwd())], open_snapshot) == (
        "Warning: stale pool reading: quota:cx:X-7D. Refresh: peerhub observation refresh --peers cx")


@pytest.mark.parametrize("peer,pool,env_var,source", [("cx", "X-7D", "CODEX_HOME", "codex_app_server"),
                                                       ("cc", "C-7D", "CLAUDE_CONFIG_DIR", "claude_cli_usage"),
                                                       ("cc", "C-7D", "PEERHUB_CLAUDE_CONFIG_DIR", "claude_cli_usage")])
@pytest.mark.parametrize("relation", ["same-account", "other-account", "switched-account", "legacy-root"])
def test_plan_reads_fresh_capture_from_collector_environment(monkeypatch, peer, pool, env_var, source, relation):
    from peerhub.cli.diag_plan_view import plan_decision, render_plan_text
    from peerhub.extensions import diag_quota
    from peerhub.extensions.quota_capture import _probe_account_scope  # pyright: ignore[reportPrivateUsage]

    monkeypatch.delenv("PEERHUB_CLAUDE_CONFIG_DIR", raising=False)
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        monkeypatch.delenv(var, raising=False)
    collector_root = Path.cwd() / "collector-config"
    reader_root = Path.cwd() / "reader-config"
    filename, section, field = (("auth.json", "tokens", "account_id") if peer == "cx"
                                else (".claude.json", "oauthAccount", "accountUuid"))
    raw_id = "fictional-account-123"
    auth_files = {reader_root / filename: {section: {field: "other-account" if relation == "other-account" else raw_id}}}
    if relation != "legacy-root":
        auth_files[collector_root / filename] = {section: {field: raw_id}}
    real_open = Path.open

    def open_auth(path, *args, **kwargs):
        if path in auth_files:
            return BytesIO(json.dumps(auth_files[path]).encode())
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_auth)
    ref = f"quota:{peer}:{pool}"
    conn = _observation_connection()  # Only observations are stored, with no account bindings table.
    with monkeypatch.context() as collector:
        collector.setenv(env_var, str(collector_root))
        scope = _probe_account_scope(peer)
        assert scope is not None
        payload = {"account_scope": scope, "capture_complete": True, "quota_capture_id": "capture",
                   "remaining_fraction": .8, "resets_at": NOW + WEEK / 2, "window_started_at": NOW - WEEK / 2}
        assert raw_id not in json.dumps(payload)
        stamp = epoch_to_iso(NOW - 10)
        conn.execute("INSERT INTO observations VALUES (1, 'reading', ?, ?, 'quota', ?, 'MEASURED', ?, ?, ?, ?)",
                     (peer, ref, source, json.dumps(payload), stamp, stamp, round((NOW - 10) * 1e6)))
    if relation == "switched-account":
        auth_files[collector_root / filename] = {section: {field: "other-account"}}
        reader_root = collector_root
    monkeypatch.setenv(env_var, str(reader_root))
    reader = ReadonlyDiag(":memory:", connection_factory=lambda _: conn, quota_scope=diag_quota.probe_quota_scope)
    report = reader.render(["observations"], NOW, include_quota_samples=True)
    assert report.sections["observations"].data["items"][0]["state"] == "MEASURED"
    profiles = {f"{peer}.standard": {"pools": [pool], "mapping": "verified"}}
    data = plan_data(report, {}, profile_facts=profiles)
    row, = data["pools"]
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    text = render_plan_text(decision, admission_lines=[])
    if relation == "same-account":
        assert scope == diag_quota.probe_quota_scope(peer)
        assert row["left_pct"] == 80 and decision["pick"]["profile"] == f"{peer}.standard"
        assert "80%" in text
    else:
        assert row["left_pct"] is row["last_observation"] is decision["pick"] is None
        assert "80%" not in text
        if relation == "legacy-root":
            assert row["quota_reason"] == "legacy_scope" and row["group"] == "stale" and row["age_seconds"] == 10
            assert decision["pools"][0]["state"] == "aged" and "PICK  -  aged account scope 1" in text
        else:
            assert row["quota_reason"] == "scope_mismatch" and "PICK  -  account scope mismatch 1" in text


@pytest.mark.parametrize("history,remaining,age,fast", [
    ("distinct", .4, FRESH_AGE, True),
    ("duplicate", .4, FRESH_AGE, False),
    ("other window", .4, FRESH_AGE, False),
    ("distinct", LOW_QUOTA_FRACTION, FRESH_AGE, False),
    ("distinct", .4, AGED, False),
])
def test_fast_matches_monitor_state_from_stored_samples(history, remaining, age, fast):
    conn = _observation_connection()
    ref = "quota:ag:G-5H"
    latest = NOW - age
    for seq, at in enumerate((latest if history == "duplicate" else latest - 1, latest), 1):
        start = latest - HOUR - (SHORT if seq == 1 and history == "other window" else 0)
        payload = {"remaining_fraction": remaining, "window_started_at": start, "resets_at": start + SHORT}
        stamp = epoch_to_iso(at)
        conn.execute("INSERT INTO observations VALUES (?, ?, 'ag', ?, 'quota', 'test', 'MEASURED', ?, ?, ?, ?)",
                     (seq, str(seq), ref, json.dumps(payload), stamp, stamp, round(at * 1e6)))
    diag = ReadonlyDiag(":memory:", connection_factory=lambda _: conn)
    report = diag.render(["observations"], NOW, include_quota_samples=True)
    row = _rows(report)[ref]
    assert row["forecast"] == ("stale" if age == AGED else "threat")
    assert row["fast"] is fast
    text = render_plan(report, width=100)
    prefix = "stale (" if age == AGED else "rest:"
    line = next(line for line in text.splitlines() if line.startswith(prefix))
    assert "ag G-5H" in line and ("(fast)" in line) is fast


def test_cli_plan_json_facts_are_compact(capsys, monkeypatch):
    absent = _item("ag", "G-1D", None, span=DAY, elapsed=HOUR, state="ABSENT",
                   reason="not reported by provider", age=FRESH_AGE)
    running_profile = "ag.standard"
    profile_pools = {running_profile: ("G-7D", "G-5H", "G-1D", "G-2D"), "ag.fast": ("G-7D",)}
    profile_reads = []
    running = [{"peer_id": "ag", "profile": running_profile, "relation": relation} for relation in ("mine", "other")]
    running.append({"peer_id": "ag", "profile": None, "relation": "unknown"})

    def render(self, sections, read_at=None, *, include_quota_samples):
        assert include_quota_samples
        return _report(absent, *_flash_windows())

    def list_profiles(workspace, **options):
        profile_reads.append(workspace)
        return [{"profile": name, "card": None, "fields": {"pools": {"value": pools, "source": "workspace"},
                 "model": {"source": "workspace"}, "pools_source": {"value": "unverified", "source": "workspace"}}}
                for name, pools in profile_pools.items()]

    monkeypatch.setattr(ReadonlyDiag, "render", render)
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles", list_profiles)
    monkeypatch.setattr("peerhub.extensions.diag_running.running_report",
                        lambda *args, **kwargs: {"status": "OK", "rows": running, "truncated": False,
                                                 "reader_identified": True})
    argv = ["--db", str(Path(__file__).resolve()), "diag", "--plan"]
    assert main([*argv, "--json"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["pools"] and all(FACT_FIELDS | HEALTH_FIELDS | {"health"} <= row.keys() for row in data["pools"])
    assert data["gaps"]["baseline"] is None
    assert out == json.dumps(data, separators=(",", ":"), ensure_ascii=True) + "\n"
    assert profile_reads == [Path.cwd()]
    for row in data["pools"]:
        assert row["profiles"] == sorted(name for name, pools in profile_pools.items() if row["pool"] in pools)

    by_pool = dict.fromkeys(profile_pools[running_profile], len(running) - 1)
    assert data["load"]["by_pool"] == by_pool
    assert data["load"]["unmapped"] == 1
    assert data["load"]["active_by_relation"] == {"mine": 1, "other": 1, "unknown": 1}
    assert data["running"]["used"] == 3 and data["running"]["mine"] == 1

    assert main(argv) == 0
    assert any(line.startswith("RUN") and "(mine 1)" in line for line in capsys.readouterr().out.splitlines())

    monkeypatch.setenv("COLUMNS", "180")
    assert main([*argv, "--all"]) == 0
    out = capsys.readouterr().out
    assert all(field not in out for field in FACT_FIELDS - {"fast"})
    weekly = next(row for row in data["pools"] if row["pool"] == "G-7D")
    assert weekly["gates"] == [] and f"({PLAN_GATE_TAG}: G-5H)" not in out
    assert profile_reads == [Path.cwd(), Path.cwd(), Path.cwd()]
    load = next(line for line in out.splitlines() if line.startswith("load:"))
    assert "active asks 3" in load and "asks owned by another caller 1" in load
    assert "owner unknown 1" in load and "free RAM" in load
    assert "per-pool asks in flight G-1D 2, G-2D 2, G-5H 2, G-7D 2 unmapped 1" in load
    assert "in-flight n/a pools: G-1D, G-2D" in load


def test_plan_host_uses_cached_latest_offline(monkeypatch, tmp_path):
    import time
    from peerhub.cli.diag_plan_view import _host
    from peerhub.cli.update import latest_cache_path

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    now = time.time()
    latest_cache_path().write_text(json.dumps({"latest": "1.2.3", "checked_at": now - 120}), encoding="utf-8")
    monkeypatch.setattr("peerhub.cli.diag_plan_view.time.time", lambda: now)
    host = _host(None, "0.1.0")
    assert host["latest"].startswith("1.2.3 (checked 2m ago)")


@pytest.mark.parametrize("latest,shown", [("0.47.9", False), ("0.47.12", False), ("0.47.13", True)])
def test_plan_host_hides_non_newer_cached_latest(monkeypatch, latest, shown):
    from peerhub.cli import update
    from peerhub.cli.diag_plan_view import plan_decision, render_plan_text

    monkeypatch.setattr(update, "read_latest_cache", lambda: {"latest": latest, "checked_at": NOW})
    data = plan_data(_report(), {}, profile_facts={})
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="0.47.12")
    line = render_plan_text(decision, admission_lines=[]).splitlines()[0]
    assert line.startswith("HOST  peerhub 0.47.12")
    if shown:
        assert f"(latest {latest} (checked " in line
    else:
        assert "(latest unknown)" in line and f"(latest {latest}" not in line


@pytest.mark.parametrize("overflow", [None, 0, 2])
def test_load_names_only_mapped_in_flight_na_pools_and_caps_the_list(overflow):
    cap = PLAN_NA_POOLS_LIMIT
    count = 1 if overflow is None else cap + overflow
    pools = sorted(f"X-{i}H" for i in range(1, count + 1))
    idle_pool = "X-7D"
    report = _report(*(_item("cx", pool, None, span=SHORT, elapsed=HOUR, state="ABSENT",
                             reason="not reported by provider", age=FRESH_AGE) for pool in [*pools, idle_pool]))
    load = load_snapshot({"cx": 1}, ResourceSample(), dict.fromkeys(reversed(pools), 1))
    names = ", ".join(pools[:cap])
    suffix = f" +{overflow}" if overflow else ""
    load_line = render_plan(report, load=load, width=180).splitlines()[-1]
    assert load_line.startswith("load: ")
    assert load_line.endswith(f" | {PLAN_NA_POOLS_LABEL} {names}{suffix}")
    assert idle_pool not in load_line
    assert plan_data(report, {}, load=load)["load"] == load


def test_explain_parallel_quota_links_to_the_json_row_facts(capsys):
    assert main(["explain", "parallel-quota"]) == 0
    assert "docs/batch.md#parallel-work-over-the-least-quota" in capsys.readouterr().out
    guide = Path("docs/batch.md").read_text(encoding="utf-8").split("### Size a parallel wave", 1)[1]
    assert FACT_FIELDS <= set(re.findall(r"\w+", guide))
    assert "JSON preserves numeric precision." in guide


def test_cli_plan_holds_stale_headroom_and_leaves_exhaustion_unknown(capsys, monkeypatch):
    aged = _item("ag", "G-7D", .84, span=WEEK, elapsed=WEEK / 2, age=AGED)
    fresh = _item("cx", "X-7D", .84, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    monkeypatch.setattr(ReadonlyDiag, "render", lambda *_args, **_kwargs: _report(aged, fresh))
    monkeypatch.setattr("peerhub.extensions.diag_running.running_report",
                        lambda *_args, **_kwargs: {"status": "OK", "rows": [], "truncated": False})
    assert main(["--db", str(Path(__file__).resolve()), "diag", "--plan", "--json"]) == 0
    rows = {row["pool"]: row for row in json.loads(capsys.readouterr().out)["pools"]}
    stale = rows["G-7D"]
    assert stale["stale"] and stale["pace_pt"] < -PLAN_SPEND_PACE_PT
    assert (stale["action"], stale["reason"]) == ("hold", "(stale) quota reading aged; refresh")
    assert stale["exhaust_margin_seconds"] is stale["exhaust_before_reset"] is None
    assert rows["X-7D"]["action"] == "spend" and rows["X-7D"]["exhaust_before_reset"] is False
    assert main(["--db", str(Path(__file__).resolve()), "diag", "--plan"]) == 0
    row = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("ag G-7D"))
    assert " aged " in row and "  hold |" in row
    assert row.endswith("| peerhub observation refresh --peers ag")


@pytest.mark.parametrize("older_age,expected", [(AGED + 1, "cx X-7D"), (AGED, "cc C-7D")])
def test_plan_empty_pick_names_best_aged_pool_to_refresh(older_age, expected):
    from peerhub.cli.diag_plan_view import plan_decision, plan_json_fields, render_plan_text

    report = _report(_item("ag", "G-7D", .65, span=WEEK, elapsed=DAY, age=AGED),
                     _item("cc", "C-7D", .90, span=WEEK, elapsed=DAY, age=older_age),
                     _item("cx", "X-7D", .79, span=WEEK, elapsed=DAY, age=AGED))
    # Only the weekly windows were reported. Each profile also needs a short window.
    profiles = {f"{peer}.standard": {"pools": [f"{family}-5H", f"{family}-7D"], "mapping": "verified"}
                for peer, family in [("ag", "G"), ("cc", "C"), ("cx", "X")]}
    data = plan_data(report, {}, profile_facts=profiles)
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    footer = render_plan_text(decision, admission_lines=[]).splitlines()[-1]
    assert footer == (f"USABLE 0/3 profiles confirmed; all pool readings aged; next: refresh {expected}"
                      " | peerhub observation refresh --peers ag cc cx")
    assert plan_json_fields(decision)["next"] == {"action": "refresh", "pool": "quota:" + expected.replace(" ", ":"),
                                                  "reason": "all pool readings aged"}


@pytest.mark.parametrize("left,elapsed", [(0, DAY), (.79, WEEK)])
def test_plan_aged_refresh_hint_excludes_exhausted_or_elapsed_readings(left, elapsed):
    from peerhub.cli.diag_plan_view import plan_decision, render_plan_text

    report = _report(_item("cx", "X-7D", left, span=WEEK, elapsed=elapsed, age=AGED),
                     _item("ag", "G-7D", .65, span=WEEK, elapsed=DAY, age=AGED))
    profiles = {"cx.standard": {"pools": ["X-5H", "X-7D"], "mapping": "verified"}}
    data = plan_data(report, {}, profile_facts=profiles)
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    footer = render_plan_text(decision, admission_lines=[]).splitlines()[-1]
    assert "all pool readings aged" not in footer
    assert ("next: refresh cx X-7D" if elapsed == WEEK else "next: none known") in footer


def test_elapsed_ag_pool_needs_a_refresh_even_with_unverified_profile_mappings():
    from peerhub.cli.diag_plan_view import plan_decision, plan_json_fields, plan_summary, render_plan_text

    report = _report(_item("ag", "3P-5H", .5, span=SHORT, elapsed=SHORT),
                     _item("cc", "C-7D", .8, span=WEEK, elapsed=DAY, age=AGED))
    profiles = {"ag.sonnet": {"pools": ["3P-5H", "3P-7D"], "mapping": "unverified"}}
    data = plan_data(report, {}, profile_facts=profiles)
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    step = {"action": "refresh", "pool": "quota:ag:3P-5H", "reason": "quota reset elapsed"}
    assert plan_json_fields(decision)["next"] == plan_summary(decision)["next"] == step
    assert render_plan_text(decision, admission_lines=[]).splitlines()[-1] == (
        "USABLE 0/1 profiles confirmed; quota reset elapsed; next: refresh ag 3P-5H | peerhub observation refresh --peers ag")


def test_plan_empty_pick_guides_mapping_and_tier_without_unrelated_reset():
    from peerhub.cli.diag_plan_view import plan_decision, render_plan_text

    report = _report(_item("ag", "G-7D", 0, span=WEEK, elapsed=WEEK / 2),
                     _item("cc", "F-7D", .84, span=WEEK, elapsed=WEEK / 2))
    profiles = {"ag.standard": {"pools": ["G-7D"], "mapping": "unverified"},
                "cc.fable": {"pools": ["F-7D"], "mapping": "verified", "tier": "top"}}
    frame = {"alerts": [{"code": "a1", "kind": "empty", "subject": "ag.standard", "ask": "rec-empty"},
                        {"code": "a2", "kind": "overdue", "subject": "cx.standard", "ask": "rec-running"}]}
    data = plan_data(report, {}, profile_facts=profiles)
    decision = plan_decision(data, frame=frame, admission={}, deferred_kinds=frozenset(), version="fixture")
    lines = render_plan_text(decision, admission_lines=[]).splitlines()
    assert "ALERT ag.standard: empty -> peerhub result rec-empty" in lines
    assert "ALERT cx.standard: overdue -> peerhub monitor open rec-running" in lines
    assert lines[-2] == ("PICK  -  top tier 1, unverified mapping 1 | peerhub diag --plan --pick --tier top"
                         " | pool mappings: peerhub explain parallel-quota")
    assert lines[-1] == "USABLE 0/2 profiles; next: none known (top tier 1, unverified mapping 1)"  # #877
    profiles["ag.standard"]["mapping"] = "verified"
    data = plan_data(report, {}, profile_facts=profiles)
    decision = plan_decision(data, frame=frame, admission={}, deferred_kinds=frozenset(), version="fixture")
    assert "next: ag G-7D resets in" in render_plan_text(decision, admission_lines=[]).splitlines()[-1]


def test_plan_text_empty_pool_table_is_one_line_and_next_reads_as_none_known():
    # #877 A1:diag-plan-text: no header over an empty table; the empty next step does not read "unknown".
    from peerhub.cli.diag_plan_view import EMPTY_POOLS_LINE, plan_decision, render_plan_text

    data = plan_data(_report(), {}, profile_facts={})
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    lines = render_plan_text(decision, admission_lines=[]).splitlines()
    assert lines[-3:] == [EMPTY_POOLS_LINE, "PICK  -  no profiles in scope",
                          "USABLE 0/0 profiles; next: none known (no profiles in scope)"]
    assert not any("STATE" in line for line in lines)
    assert decision["next"] == {"action": "unknown", "pool": None, "reason": "no profiles in scope"}  # JSON unchanged


def test_plan_all_unknown_pool_list_wraps_within_the_width():
    # #877 A1:diag-all e301: the collapsed unknown-pool list wraps at the plan width; every pool stays listed.
    pools = [f"LONG-FAMILY-{index:02d}-7D" for index in range(12)]
    facts = {f"ag.p{index}": {"pools": [pool]} for index, pool in enumerate(pools)}
    out = render_plan(_report(), width=100, profile_facts=facts)
    lines = out.splitlines()
    assert any(line.startswith("unknown (refresh: peerhub observation refresh --peers ag): ") for line in lines)
    assert len(", ".join(f"ag {pool}" for pool in pools)) > 100 and max(map(len, lines)) <= 100
    joined = " ".join(out.split())
    assert all(f"ag {pool}" in joined for pool in pools)


def test_plan_next_reset_is_the_earliest_that_clears_a_profiles_blockers():
    from peerhub.cli.diag_plan_view import plan_decision, plan_json_fields, render_plan_text

    report = _report(_item("ag", "3P-5H", .5, span=SHORT, elapsed=HOUR),
                     _item("ag", "3P-7D", 0, span=WEEK, elapsed=5 * DAY),
                     _item("cc", "C-7D", 0, span=WEEK, elapsed=6 * DAY),
                     _item("cx", "X-5H", 0, span=SHORT, elapsed=SHORT))
    profiles = {"ag.third": {"pools": ["3P-5H", "3P-7D"], "mapping": "verified"}}

    def check_reset(peer, pool):
        data = plan_data(report, {}, profile_facts=profiles)
        decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
        step = plan_json_fields(decision)["next"]
        assert (step["action"], step["pool"]) == ("wait", f"quota:{peer}:{pool}")
        assert step["reason"].startswith("resets in ")
        assert render_plan_text(decision, admission_lines=[]).endswith(f"next: {peer} {pool} {step['reason']}")

    check_reset("ag", "3P-7D")
    profiles["cc.standard"] = {"pools": ["C-7D"], "mapping": "verified"}
    check_reset("cc", "C-7D")
    profiles["cc.standard"]["pools"].append("C-5H")
    check_reset("ag", "3P-7D")


def test_a_stale_window_keeps_its_own_stale_flag_when_a_sibling_decides_the_reason():
    from tests.communication.diag.test_diag_plan_339 import HOUR, DAY, _by_pool, _item, _report
    rows = _by_pool(_report(_item("ag", "G-5H", .84, span=5 * HOUR, elapsed=2 * HOUR, state="STALE", age=2000.0),
                            _item("ag", "G-7D", .60, span=7 * DAY, elapsed=3.5 * DAY)))
    five, seven = rows[("ag", "G-5H")], rows[("ag", "G-7D")]
    assert "stale" in five["reason"], five["reason"]
    assert "stale" not in seven["reason"]


def test_the_stale_tag_leads_the_reason_so_a_narrow_terminal_cannot_cut_it_off():
    from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, _item, _report
    report = _report(_item("ag", "G-5H", .84, span=5 * HOUR, elapsed=2 * HOUR, state="STALE", age=2000.0),
                     _item("ag", "G-7D", .60, span=7 * DAY, elapsed=3.5 * DAY))
    lines = render_plan(report, width=80, store_path="x", store_source="explicit").splitlines()
    row = next(line for line in lines if line.startswith("stale ("))
    assert "ag G-5H" in row and "--peers ag" in row and "84%" not in row


@pytest.mark.parametrize("age,remaining_time,expected_state,expected_reason", [
    (FRESH_AGE, HOUR, "out", "out"),
    (QUOTA_TTL_SECONDS, HOUR, "aged", "stale zero; refresh"),
    (FRESH_AGE, -FRESH_AGE / 2, "reset", "window reset; refresh"),
])
def test_zero_reason_uses_shared_state(age, remaining_time, expected_state, expected_reason):
    item = _item("cc", "C-7D", 0, span=WEEK, elapsed=WEEK - age - remaining_time, age=age)
    row = _rows(_report(item))[item["resource_pool_ref"]]
    assert row["reason"] == expected_reason and row["action"] == ("hold" if expected_state == "reset" else "blocked")
    assert row["health"]["state"] == expected_state


def test_limited_child_agrees_with_health_and_keeps_own_pace_and_reset():
    from peerhub.extensions.diag_quota import projection
    from peerhub.extensions.pool_health import pool_health
    from tests.communication.diag.test_pool_health import CHILD_LEFT

    parent = _item("cc", "C-7D", 0, span=WEEK, elapsed=WEEK * 3 / 4)
    child = _item("cc", "F-7D", CHILD_LEFT, span=WEEK, elapsed=WEEK / 2)
    report = _report(parent, child)
    profiles = {"C-7D": ["cc.standard", "cc.fable"], "F-7D": ["cc.fable"]}
    row = _rows(report, profiles)[child["resource_pool_ref"]]
    facts = pool_health(child, parent, report.read_at)
    assert row["pace_pt"] == projection(child, NOW)["pace_pt"] != facts["pace_pt"]
    assert row["resets_in_seconds"] == child["payload"]["resets_at"] - NOW != facts["reset_in_seconds"]
    assert {field: row[field] for field in HEALTH_FIELDS} == {field: facts[field] for field in HEALTH_FIELDS}
    assert row["health"] == {
        "state": "blocked", "pace_band": facts["pace_band"], "reserve": "out",
        "effective_pace_pt": facts["pace_pt"], "effective_reset_in_seconds": facts["reset_in_seconds"],
    }
    text = render_plan(report, profiles_by_pool=profiles)
    assert "cc F-7D LEFT 0% limited by C-7D" in text
    assert row["action"] == "blocked" and row["reason"] == f"gate: {parent['resource_pool_ref'].rsplit(':', 1)[1]} out"


def test_limited_child_budget_uses_effective_left_and_nearer_reset():
    parent_pool, child_pool = "C-7D", "F-7D"
    parent = _item("cc", parent_pool, .07, span=WEEK, elapsed=WEEK / 2)
    child = _item("cc", child_pool, .26, span=WEEK, elapsed=WEEK * .75)
    profiles = {parent_pool: ["cc.standard", "cc.fable"], child_pool: ["cc.fable"]}
    report = _report(parent, child)
    rows = _rows(report, profiles)
    own = rows[child["resource_pool_ref"]]
    effective = rows[parent["resource_pool_ref"]]
    text = render_plan(report, width=120, profiles_by_pool=profiles)
    assert f"cc {child_pool}" in next(line for line in text.splitlines() if line.startswith("rest:"))
    hrs = own["health"]["effective_reset_in_seconds"] / HOUR
    assert effective["left_pct"] < own["left_pct"]
    assert own["target_pct_per_hour"] == pytest.approx(own["left_pct"] / hrs)
    child_label = next(label for label in text.splitlines() if label.startswith("rest:")).split(f"cc {child_pool} ")[1]
    assert child_label == f"7% limited by {parent_pool}" and own["action"] == "rest"


@pytest.mark.parametrize("whole_percent_reporter", ["parent", "child"])
def test_limited_child_left_and_step_follow_the_same_reporter(whole_percent_reporter):
    from peerhub.cli.monitor_quota_view import frame_consumers, frame_pools
    from peerhub.cli.monitor_view import render_grouped_frame
    from tests.communication.diag.test_monitor_pool_health import frame, pool_cells

    parent = _item("cc-alt", "C-7D", .07, span=WEEK, elapsed=WEEK / 2)
    child = _item("cc", "F-7D", .26, span=WEEK, elapsed=WEEK * .75)
    parent["resource_pool_ref"] = "quota:cc:C-7D"
    items = {"parent": parent, "child": child}
    items[whole_percent_reporter]["payload"]["remaining_step"] = .01
    # A second reporter on the same parent pool establishes the shared consumer in both views.
    secondary_parent = {**parent, "subject_ref": "cc",
                        "payload": {**parent["payload"], "remaining_fraction": .9}}
    secondary_parent["payload"].pop("remaining_step", None)
    report = _report(parent, child, secondary_parent)
    plan_profiles = {"C-7D": ["cc-alt.standard", "cc.fable"], "F-7D": ["cc.fable"]}
    report_for_monitor = frame(parent, child, secondary_parent,
                               profiles={"cc-alt.standard": ["C-7D"], "cc.fable": ["C-7D", "F-7D"]})
    own_step = .01 if whole_percent_reporter == "child" else None
    effective_step = .01 if whole_percent_reporter == "parent" else None
    plan = _rows(report, plan_profiles)[child["resource_pool_ref"]]
    assert (plan["left_pct"], plan.get("remaining_step")) == (26, own_step)
    assert (plan["effective_left_pct"], plan.get("effective_remaining_step")) == (.07 * 100, effective_step)
    text = render_plan(report, width=120, profiles_by_pool=plan_profiles, peers=frozenset({"cc"}))
    assert "cc F-7D 7% limited by C-7D" in text
    assert ("LEFT step 1%: F-7D" in text) == (effective_step is not None)
    assert "LEFT step 1%: C-7D" not in text
    _, _, rows = frame_pools(report_for_monitor, frame_consumers(report_for_monitor))
    monitor_child = next(row for row in rows if row["pool"] == "F-7D")
    assert (monitor_child["remaining"], monitor_child["remaining_step"]) == (.07, effective_step)
    for expand in (False, True):
        screen = render_grouped_frame(report_for_monitor, view="plain", width=120, expand=expand)
        assert any("7%!" in cells for cells in pool_cells(screen, "F-7D"))
        assert "LEFT step" not in screen


def test_dashboard_json_keeps_reported_step_and_relative_reset(monkeypatch, capsys):
    row = _item("cx", "X-7D", .6, span=WEEK, elapsed=WEEK / 2)
    payload = row["payload"]
    relative_reset = payload.pop("resets_at") - (NOW - row["age_seconds"])
    payload.update(remaining_step=.01, reset_in_seconds=relative_reset)
    monkeypatch.setattr(ReadonlyDiag, "render", lambda *_args, **_kwargs: _report(row))
    assert main(["--db", __file__, "diag", "--json"]) == 0
    raw = json.loads(capsys.readouterr().out)
    observation, = raw["sections"]["observations"]["data"]["items"]
    assert observation["payload"]["remaining_step"] == .01
    assert observation["payload"]["reset_in_seconds"] == relative_reset
    assert observation["projection"]["state"] == "on_pace"


def test_plan_step_legend_omits_a_reset_row_that_has_no_displayed_left():
    row = _item("cx", "X-5H", .6, span=SHORT, elapsed=SHORT + 1)
    row.pop("observed_at")
    row["payload"]["remaining_step"] = .01
    text = render_plan(_report(row))
    assert "cx X-5H  hold  —" in text
    assert "LEFT step" not in text


@pytest.mark.parametrize("width", [99, 140])
def test_bare_diag_labels_a_past_forecast(width):
    row = _item("ag", "G-5H", 1e-18, span=SHORT, elapsed=2 * HOUR)
    raw = render_view(_report(row), width=width)
    lines = raw.splitlines()
    assert "past est." in next(line for line in lines if line.startswith("Threats:"))
    assert "past est." in next(line for line in lines if line.startswith("ag   G-5H"))
    assert "(in 0m)" not in raw


def test_plan_formats_pace_exhaustion_and_gaps_from_health():
    from peerhub.core.quota_policy import PLAN_REST_PACE_PT
    from tests.communication.diag.test_pool_health import HALF, OVER_BOUNDARY

    def item(peer, pool, pace):
        return _item(peer, pool, HALF, span=WEEK, elapsed=WEEK * (HALF - pace / 100), age=0)

    absent = _item("ag", "A-7D", None, span=WEEK, elapsed=HOUR, state="ABSENT",
                   reason="not reported by provider")
    unknown = _item("ag", "3P-7D", .5, span=WEEK, elapsed=HOUR)
    del unknown["payload"]["window_started_at"]
    report = _report(item("ag", "G-7D", PLAN_REST_PACE_PT + OVER_BOUNDARY),
                     item("cx", "X-7D", -OVER_BOUNDARY),
                     item("cc", "C-7D", PLAN_REST_PACE_PT), absent, unknown)
    gaps = plan_data(report, {})["gaps"]
    assert gaps["baseline"] == "X-7D"
    assert gaps["pools"]["A-7D"] is None and gaps["pools"]["3P-7D"] is None
    lines = render_plan(report, width=100).splitlines()
    assert "ag G-7D" in next(line for line in lines if line.startswith("rest:"))
    assert "ag A-7D" in next(line for line in lines if line.startswith("n/a:"))
    assert any(line.startswith("ag 3P-7D  hold  50%  —") for line in lines)
    assert any(line.startswith("cx X-7D") and "  0.00  " in line for line in lines)


def test_exhaustion_and_reset_cells_keep_independent_fallbacks():
    item = _item("cc", "C-7D", .9, span=WEEK, elapsed=HOUR)
    assert "EXH unknown | RESET in " in render_plan(_report(item))
    unavailable = {**item, "payload": {"remaining_fraction": .9}}
    assert "EXH unknown | RESET unknown" in render_plan(_report(unavailable))


def test_exhaustion_cell_formats_whole_hours_and_tags_early_forecasts():
    from tests.communication.diag.test_pool_health import HALF

    hours_to_exhaust, hours_to_reset = 26, 28
    item = _item("cc", "C-7D", HALF, span=(hours_to_exhaust + hours_to_reset) * HOUR,
                 elapsed=hours_to_exhaust * HOUR, age=0)
    text = render_plan(_report(item))
    assert "EXH in 1d02h | RESET in 1d04h!" in text and PLAN_EARLY_TAG in text


def test_early_fact_keeps_existing_hold_advice_below_projection_threat_threshold():
    from tests.communication.diag.test_pool_health import HALF

    item = _item("cc", "C-7D", HALF, span=WEEK, elapsed=WEEK * (HALF - .01))
    row = _rows(_report(item))[item["resource_pool_ref"]]
    assert row["action"] == "hold" and row["forecast"] == "on_pace"
    assert row["exhaust_before_reset"]


def test_exhausted_profile_window_gates_all_its_pools_in_its_account_only():
    gate, parent, child, sibling, unrelated = "C-5H", "C-7D", "F-7D", "F-5H", "C-1H"
    profile, standard = "cc.fable", "cc.standard"
    profiles = {gate: [profile], parent: [profile, standard], child: [profile], sibling: [profile],
                unrelated: [standard]}
    empty = _item("cc", gate, 0, span=SHORT, elapsed=2 * HOUR)
    pairs = [(parent, WEEK), (child, WEEK), (sibling, SHORT), (unrelated, HOUR)]
    items = [_item("cc", pool, .8, span=span, elapsed=span / 2) for pool, span in pairs]
    other_account = {**items[0], "resource_pool_ref": f"quota:another-account:{parent}"}
    other_peer = _item("ag", parent, .8, span=WEEK, elapsed=WEEK / 2)
    unmapped_gate = _item("ag", "G-5H", 0, span=SHORT, elapsed=2 * HOUR)
    unmapped_week = _item("ag", "G-7D", .8, span=WEEK, elapsed=WEEK / 2)
    report = _report(empty, *items, other_account, other_peer, unmapped_gate, unmapped_week)
    rows = _rows(report, profiles)
    alone = _rows(_report(*items), profiles)
    text = render_plan(report, profiles_by_pool=profiles, width=140)
    reason = f"{PLAN_GATE_TAG}: {gate} out"
    for item in items[:3]:
        ref = item["resource_pool_ref"]
        row = rows[ref]
        assert (row["action"], row["binding"], row["reason"]) == ("blocked", gate, reason)
        assert f"{row['peer']} {row['pool']} ({reason}" in next(line for line in text.splitlines() if line.startswith("blocked:"))
        for field in ("left_pct", "resets_in_seconds", "pace_pt", "target_pct_per_hour"):
            assert row[field] == alone[ref][field]
    unblocked = _rows(_report(*items, other_account, other_peer, unmapped_week), profiles)
    for item in (items[-1], other_account, other_peer, unmapped_week):
        row = rows[item["resource_pool_ref"]]
        assert row["action"] == "spend" and row["binding"] == unblocked[item["resource_pool_ref"]]["binding"]
        assert gate not in row["reason"]


@pytest.mark.parametrize("parent_left,gate_left,gate_action,expected_action", [
    (.7, .8, "spend", "spend"),
    (.2, .8, "spend", "rest"),
    (.7, .5, "hold", "hold"),
    (.7, .2, "rest", "rest"),
    (.7, 0, "blocked", "blocked"),
])
def test_limited_weekly_pool_combines_scoped_gates(parent_left, gate_left, gate_action, expected_action):
    parent, child, gate, sibling = "C-7D", "F-7D", "F-5H", "F-3H"
    other_profile, other_account_pool = "F-2H", "F-1H"
    fable, standard = "cc.fable", "cc.standard"
    profiles = {parent: [fable, standard], child: [fable], gate: [fable],
                sibling: [fable], other_profile: [standard], other_account_pool: [fable]}
    common = _item("cc", parent, parent_left, span=WEEK, elapsed=WEEK / 2)
    limited = _item("cc", child, .8, span=WEEK, elapsed=WEEK / 2)
    short = _item("cc", gate, gate_left, span=SHORT, elapsed=SHORT / 2)
    spare = _item("cc", sibling, .8, span=3 * HOUR, elapsed=1.5 * HOUR)
    unrelated = _item("cc", other_profile, 0, span=2 * HOUR, elapsed=HOUR)
    other_account = {**short, "resource_pool_ref": f"quota:another-account:{other_account_pool}",
                     "payload": {**short["payload"], "remaining_fraction": 0}}
    report = _report(common, limited, short, spare, unrelated, other_account)

    row = _rows(report, profiles)[limited["resource_pool_ref"]]
    assert row["limited_by"] == common["resource_pool_ref"]
    assert row["action"] == expected_action
    winning_pool = parent if gate_action == "spend" else gate
    assert row["binding"] == winning_pool and winning_pool in row["reason"]
    gates = {entry["pool"]: entry for entry in row["gates"]}
    assert gates[gate]["action"] == gate_action
    assert gates[sibling]["action"] == "spend"
    if winning_pool == gate:
        assert row["reason"] == f"{PLAN_GATE_TAG}: {gate} {gates[gate]['reason']}"
    assert {other_profile, other_account_pool}.isdisjoint(gates)
    text = render_plan(report, profiles_by_pool=profiles, width=400)  # one unwrapped line per collapsed group
    prefix = f"{expected_action}:" if expected_action in {"blocked", "rest"} else f"cc {child}  {expected_action}"
    line = next(line for line in text.splitlines() if line.startswith(prefix) and f"cc {child}" in line)
    assert f"limited by {parent}" in line and common["resource_pool_ref"] not in line


@pytest.mark.parametrize("parent_left,parent_elapsed,child_left,child_elapsed,child_age,gate_left,winner,expected", [
    (.7, WEEK / 2, .75, WEEK / 5, FRESH_AGE, .8, "child", "rest"),
    (.2, WEEK / 2, .75, WEEK / 2, FRESH_AGE, .8, "parent", "rest"),
    (.4, WEEK * .7, .5, WEEK / 2, FRESH_AGE, .2, "gate", "rest"),
    (.7, WEEK / 2, 0, WEEK / 2, AGED, 0, "child", "blocked"),
], ids=["child-rest", "parent-rest", "gate-rest", "stale-zero"])
def test_child_action_ranks_its_own_parent_and_gate_actions(
    parent_left, parent_elapsed, child_left, child_elapsed, child_age, gate_left, winner, expected,
):
    parent, child, gate = "C-7D", "F-7D", "F-5H"
    profile = "cc.fable"
    profiles = {parent: ["cc.standard", profile], child: [profile], gate: [profile]}
    items = {
        "parent": _item("cc", parent, parent_left, span=WEEK, elapsed=parent_elapsed, age=FRESH_AGE),
        "child": _item("cc", child, child_left, span=WEEK, elapsed=child_elapsed, age=child_age),
        "gate": _item("cc", gate, gate_left, span=SHORT, elapsed=SHORT / 2, age=FRESH_AGE),
    }
    report = _report(*items.values())
    rows = _rows(report, profiles)
    child_ref = items["child"]["resource_pool_ref"]
    parent_ref = items["parent"]["resource_pool_ref"]
    winner_ref = items[winner]["resource_pool_ref"]
    own_winner = _rows(_report(items[winner]))[winner_ref]
    row = rows[child_ref]
    assert row["limited_by"] == (None if child_age == AGED else parent_ref)
    assert row["action"] == own_winner["action"] == expected
    assert row["binding"] == own_winner["pool"]
    if winner == "child":
        assert row["reason"] == own_winner["reason"]
        if child_age == AGED:
            assert row["stale"] and "refresh" in row["reason"]
            assert any(entry["pool"] == gate and entry["action"] == "blocked" for entry in row["gates"])
        else:
            assert {"pool": child, "action": row["action"], "reason": row["reason"]} in rows[parent_ref]["gates"]
    else:
        binding_gate = next(entry for entry in row["gates"] if entry["pool"] == row["binding"])
        assert binding_gate["action"] == row["action"]
        assert binding_gate["reason"] == own_winner["reason"]
        prefix = f"{parent}:" if winner == "parent" else f"{PLAN_GATE_TAG}: {gate}"
        assert row["reason"] == f"{prefix} {binding_gate['reason']}"
    text = render_plan(report, profiles_by_pool=profiles, width=140)
    prefix = "stale (" if child_age == AGED else "rest:"
    assert f"cc {child}" in next(line for line in text.splitlines() if line.startswith(prefix))


def test_family_gate_binding_agrees_with_the_action_even_when_another_pool_has_less_left():
    weekly = _item("ag", "G-7D", .7, span=WEEK, elapsed=WEEK / 2)
    short = _item("ag", "G-5H", .75, span=SHORT, elapsed=SHORT / 5)
    rows = _rows(_report(weekly, short))
    row = rows[weekly["resource_pool_ref"]]
    own_gate = _rows(_report(short))[short["resource_pool_ref"]]
    assert row["action"] == own_gate["action"] == "rest"
    assert row["binding"] == own_gate["pool"]
    assert f"{row['binding']}: {own_gate['reason']}" == row["reason"]
    assert {"pool": row["binding"], "action": row["action"], "reason": own_gate["reason"]} in row["gates"]


def test_parent_forecast_votes_when_only_its_state_limits_the_child():
    parent, child = "C-7D", "F-7D"
    common = _item("cc", parent, .6, span=WEEK, elapsed=WEEK / 4)
    common["projection_samples"] = 2
    limited = _item("cc", child, .5, span=WEEK, elapsed=WEEK * .7)
    profiles = {parent: ["cc.standard", "cc.fable"], child: ["cc.fable"]}
    row = _rows(_report(common, limited), profiles)[limited["resource_pool_ref"]]
    assert row["health"]["state"] == "fast" and row["limited_by"] == common["resource_pool_ref"]
    assert row["health"]["effective_pace_pt"] == row["pace_pt"]
    assert row["action"] == "rest" and row["binding"] == parent
    (gate,) = row["gates"]
    assert gate["action"] == row["action"] and gate["pool"] == row["binding"]
    assert row["reason"] == f"{PLAN_GATE_TAG}: {parent} {gate['reason']}"


@pytest.mark.parametrize("age,elapsed,action", [(AGED, HOUR, "blocked"), (FRESH_AGE, SHORT - FRESH_AGE / 2, "hold")])
def test_stale_or_reset_zero_does_not_gate_the_profile(age, elapsed, action):
    gate, pool = "G-5H", "G-7D"
    empty = _item("ag", gate, 0, span=SHORT, elapsed=elapsed, age=age)
    available = _item("ag", pool, .8, span=WEEK, elapsed=WEEK / 2)
    profiles = dict.fromkeys((gate, pool), ["ag.neon"])
    rows = _rows(_report(empty, available), profiles)
    assert rows[empty["resource_pool_ref"]]["action"] == action
    weekly = rows[available["resource_pool_ref"]]
    assert weekly["action"] == "spend" and weekly["binding"] == pool


REPORTER_TIME_GAP = 5
SPARE_WEEKLY_LEFT = .8


@pytest.mark.parametrize("reporter_offset,own_left,shared_left", [
    (-REPORTER_TIME_GAP, 0, 0),
    (REPORTER_TIME_GAP, 0, 0),
    (-REPORTER_TIME_GAP, SPARE_WEEKLY_LEFT, 0),
    (REPORTER_TIME_GAP, 0, SPARE_WEEKLY_LEFT),
], ids=["older-reporter", "newer-reporter", "only-other-out", "newer-nonzero"])
def test_shared_pool_reporters_keep_a_fresh_profile_gate(reporter_offset, own_left, shared_left):
    gate, pool = "C-5H", "C-7D"
    profiles = dict.fromkeys((gate, pool), ["cc.standard"])
    own = _item("cc", gate, own_left, span=SHORT, elapsed=HOUR, age=FRESH_AGE)
    shared = _item("other", gate, shared_left, span=SHORT, elapsed=HOUR, age=FRESH_AGE - reporter_offset)
    shared["resource_pool_ref"] = own["resource_pool_ref"]
    weekly = _item("cc", pool, SPARE_WEEKLY_LEFT, span=WEEK, elapsed=WEEK / 2)
    report = _report(own, shared, weekly)

    row = _rows(report, profiles)[weekly["resource_pool_ref"]]
    assert (row["action"], row["binding"], row["reason"]) == ("blocked", gate, f"{PLAN_GATE_TAG}: {gate} out")
    assert row["gates"] == [{"pool": gate, "action": "blocked", "reason": "out"}]
    text = render_plan(report, profiles_by_pool=profiles, width=120)
    assert f"cc {pool} ({row['reason']}" in next(line for line in text.splitlines() if line.startswith("blocked:"))


@pytest.mark.parametrize("window_offset,earlier_age,expected_state", [
    (0, 1, "fast"),
    (0, 1.125, "fast"),
    (SHORT, SHORT, "ok"),
], ids=["same-window", "fractional-observation-clock", "next-window"])
def test_relative_reset_samples_only_count_within_one_window(window_offset, earlier_age, expected_state):
    from peerhub.cli.monitor_view import render_grouped_frame
    from tests.communication.diag.test_monitor_pool_health import frame, pool_cells

    peer, pool = "ag", "G-5H"
    latest = _item(peer, pool, .4, span=SHORT, elapsed=HOUR, age=0)
    earlier = _item(peer, pool, .4, span=SHORT, elapsed=HOUR + window_offset - earlier_age, age=earlier_age)
    conn = _observation_connection()
    for seq, item in enumerate((earlier, latest), 1):
        payload = item["payload"]
        at = NOW - item["age_seconds"]
        payload["reset_in_seconds"] = payload.pop("resets_at") - at
        observed, captured_at = epoch_to_iso(at), at
        if item is earlier and not float(earlier_age).is_integer():
            observed = observed.replace("T", "t").replace("Z", "z")
            captured_at += .25
        conn.execute("INSERT INTO observations VALUES (?, ?, ?, ?, 'quota', 'test', 'MEASURED', ?, ?, ?, ?)",
                     (seq, str(seq), peer, item["resource_pool_ref"], json.dumps(payload), observed,
                      epoch_to_iso(captured_at), round(captured_at * 1e6)))

    diag = ReadonlyDiag(":memory:", connection_factory=lambda _: conn)
    report = diag.render(["observations"], NOW, include_quota_samples=True)
    row = _rows(report)[latest["resource_pool_ref"]]
    assert row["forecast"] == "threat"
    assert row["health"]["state"] == expected_state
    assert row["fast"] is (expected_state == "fast")
    line = next(line for line in render_plan(report).splitlines() if line.startswith("rest:"))
    assert f"{peer} {pool}" in line and ("(fast)" in line) is row["fast"]
    monitor_frame = frame(*report.sections["observations"].data["items"])
    for expand in (False, True):
        cells = pool_cells(render_grouped_frame(monitor_frame, view="plain", width=120, expand=expand), pool)
        assert cells and all(cell[0] == expected_state for cell in cells)


def test_plan_and_health_agree_when_display_rounds_up_to_spend_boundary():
    """The name is pinned by R-view-only-rounding: the display now stays at -9.99 instead of rounding up to -10.00."""
    pool, left = "C-7D", .45
    boundary = WEEK * (1 - left + PLAN_SPEND_PACE_PT / 100)
    item = _item("cc", pool, left, span=WEEK, elapsed=boundary - 1, age=0)  # one second short of -10
    report = _report(item)
    row = _rows(report)[item["resource_pool_ref"]]
    assert -PLAN_SPEND_PACE_PT < row["pace_pt"] < -9.999
    assert row["health"]["pace_band"] == "ok" and row["action"] == "hold"
    text = render_plan(report, width=120)
    assert "cc C-7D  hold" in text and "  -9.99  " in text and "-10.00" not in text
    exact = _item("cc", pool, left, span=WEEK, elapsed=boundary, age=0)
    on_boundary = _rows(_report(exact))[exact["resource_pool_ref"]]
    assert on_boundary["pace_pt"] == -PLAN_SPEND_PACE_PT and on_boundary["action"] == "spend"
    assert on_boundary["reason"] == "10.00pp above even share"


@pytest.mark.parametrize("pool,span,left,elapsed_share,action", [
    ("X-7D", WEEK, .70, .40, "spend"),  # PACE is exactly -10: the inclusive spend boundary
    ("X-5H", 5 * HOUR, .72, .08, "hold"),  # PACE is exactly +20: rest needs strictly more
])
def test_pace_on_a_plan_threshold_is_not_moved_across_it_by_float_noise(pool, span, left, elapsed_share, action):
    item = _item("cx", pool, left, span=span, elapsed=span * elapsed_share, age=0)
    row = _rows(_report(item))[item["resource_pool_ref"]]
    assert row["pace_pt"] in (-10.0, 20.0)
    assert row["action"] == action
    assert row["health"]["pace_band"] == ("spend" if action == "spend" else "ok")


@pytest.mark.parametrize("pace,shown", [
    (-9.996, "-9.99"), (-9.9951, "-9.99"), (-9.994, "-9.99"), (-10.0, "-10.00"), (-10.004, "-10.00"),
    (20.0, "+20.00"), (19.996, "+20.00"), (20.004, "+20.01"), (20.006, "+20.01"), (12.345, "+12.35"),
    (-0.004, "0.00"), (0.0, "0.00"),
])
def test_format_pace_stays_on_the_decisions_side_of_each_plan_threshold(pace, shown):
    assert format_pace(pace) == shown


@pytest.mark.parametrize("state, reason, age, action", [
    ("UNKNOWN", "probe incomplete", FRESH_AGE, "blocked"),
    ("ABSENT", "not reported by provider; plan=unknown", AGED, "n/a"),
    ("ABSENT", "disabled by provider: weekly limit reached", AGED, "blocked"),
    ("ABSENT", "not reported by provider; plan=prolite", FRESH_AGE, "n/a"),
    ("STALE", None, AGED, "blocked"),
])
@pytest.mark.parametrize("peer, family", [("cc", "C"), ("cx", "X")])
def test_unknown_short_window_never_appears_as_a_weekly_gate(state, reason, age, action, peer, family):
    short_name, weekly_name = f"{family}-5H", f"{family}-7D"
    short = _item(peer, short_name, 0.0 if state == "STALE" else None, span=SHORT, elapsed=HOUR,
                  state=state, age=age, reason=reason)
    weekly = _item(peer, weekly_name, .5, span=WEEK, elapsed=WEEK / 2)
    profiles = dict.fromkeys((short_name, weekly_name), [f"{peer}.standard"])
    report = _report(short, weekly)
    rows = _rows(report, profiles)

    assert rows[short["resource_pool_ref"]]["action"] == action
    row = rows[weekly["resource_pool_ref"]]
    assert (row["action"], row["binding"], row["gates"]) == ("hold", weekly_name, [])
    rendered = render_plan(report, width=140, profiles_by_pool=profiles)
    line = next(line for line in rendered.splitlines() if line.split()[:2] == [peer, weekly_name])
    assert "gate:" not in line


@pytest.mark.parametrize("same_pool", [True, False])
def test_diag_shared_parent_keeps_consumers_when_alias_is_the_displayed_report(same_pool):
    common = _item("cc", "C-7D", .8, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    child = _item("cc", "F-7D", .9, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    alias = _item("cc2", "C-7D", .25, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE - 1)
    if same_pool:
        alias["resource_pool_ref"] = common["resource_pool_ref"]
    report = _report(common, child, alias)

    rows = _rows(report, WEEKLY_PROFILES)
    parent = rows[common["resource_pool_ref"]]
    assert parent["peer"] == ("cc2" if same_pool else "cc")
    assert parent["profiles"] == WEEKLY_PROFILES["C-7D"]
    assert rows[child["resource_pool_ref"]]["limited_by"] == common["resource_pool_ref"]
    rendered = render_view(report, width=140, profiles_by_pool=WEEKLY_PROFILES)
    line = next(line for line in rendered.splitlines() if line.startswith("cc   F-7D"))
    assert ("25%" if same_pool else "80%") in line


def test_alias_report_of_a_shared_parent_keeps_the_stricter_fresh_cap():
    # #504: cc reads C-7D at 5% and the alias a moment later at 80%; the stricter fresh reading caps F-7D.
    common = _item("cc", "C-7D", .05, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    alias = _item("cc2", "C-7D", .8, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE - 2)
    alias["resource_pool_ref"] = common["resource_pool_ref"]
    child = _item("cc", "F-7D", .9, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    report = _report(common, alias, child)
    rows = _rows(report, WEEKLY_PROFILES)
    assert rows[common["resource_pool_ref"]]["left_pct"] == 5
    assert rows[child["resource_pool_ref"]]["limited_by"] == common["resource_pool_ref"]
    assert rows[child["resource_pool_ref"]]["health"]["state"] == "low"
    line = next(line for line in render_view(report, width=140, profiles_by_pool=WEEKLY_PROFILES).splitlines()
                if line.startswith("cc   F-7D"))
    assert "5%" in line and "80%" not in line


def test_alias_report_of_the_weekly_pool_keeps_a_measured_short_gate():
    # #504: a newer alias report of the same weekly pool must not erase the short window's measured gate.
    short = _item("cc", "C-5H", .15, span=SHORT, elapsed=HOUR, age=FRESH_AGE)
    weekly = _item("cc", "C-7D", .5, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    profiles = dict.fromkeys(("C-5H", "C-7D"), ["cc.standard"])
    before = _rows(_report(short, weekly), profiles)[weekly["resource_pool_ref"]]
    alias = _item("cc2", "C-7D", .5, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE - 1)
    alias["resource_pool_ref"] = weekly["resource_pool_ref"]
    after = _rows(_report(short, weekly, alias), profiles)[weekly["resource_pool_ref"]]
    assert before["action"] == "rest" and before["binding"] == "C-5H"
    assert (after["action"], after["binding"]) == (before["action"], before["binding"])


def test_alias_report_of_the_weekly_pool_stays_the_short_windows_parent():
    # #504: plan parentage is per account scope, so an alias weekly report is still the 5H window's parent.
    short = _item("cc", "C-5H", .6, span=SHORT, elapsed=HOUR, age=FRESH_AGE)
    alias = _item("cc2", "C-7D", .5, span=WEEK, elapsed=WEEK / 2, age=FRESH_AGE)
    alias["resource_pool_ref"] = "quota:cc:C-7D"
    rows = _rows(_report(short, alias))
    assert rows[short["resource_pool_ref"]]["parent"] == "C-7D"


def test_a_reading_past_its_reset_never_wins_as_the_stricter_one():
    # #504: an alias reading from the previous window (reset passed) loses to a newer measurement of the new window.
    old = _item("cc2", "C-7D", 0.0, span=WEEK, elapsed=WEEK + HOUR, age=FRESH_AGE)
    old["resource_pool_ref"] = "quota:cc:C-7D"
    new = _item("cc", "C-7D", .95, span=WEEK, elapsed=HOUR, age=FRESH_AGE - 2)
    assert _rows(_report(old, new))["quota:cc:C-7D"]["left_pct"] == 95


def test_a_relative_reset_that_passed_never_wins_as_the_stricter_one():
    # #504: the same as an absolute reset, for a reading that carries reset_in_seconds.
    old = _item("cc2", "C-7D", 0.0, span=WEEK, elapsed=WEEK / 2, age=60)
    old["resource_pool_ref"] = "quota:cc:C-7D"
    old["payload"] = {"remaining_fraction": 0.0, "reset_in_seconds": 10}
    new = _item("cc", "C-7D", .95, span=WEEK, elapsed=HOUR, age=30)  # newer than the expired reading
    assert _rows(_report(old, new))["quota:cc:C-7D"]["left_pct"] == 95


def test_parent_cap_compares_stored_fractions_not_scaled_percentages():
    from peerhub.extensions.pool_health import pool_health

    parent = _item("cc", "C-7D", .35, span=WEEK, elapsed=WEEK / 2)
    parent["payload"]["remaining_step"] = .01
    child = _item("cc", "F-7D", .35000000000000003, span=WEEK, elapsed=WEEK / 2)
    assert .35 * 100 == .35000000000000003 * 100  # scaled first, the two reserves collapse into one
    facts = pool_health(child, parent, NOW)
    assert facts["limited_by"] == parent["resource_pool_ref"] and facts["remaining_fraction"] == .35
    assert facts["remaining_step"] == .01 and facts["own_left_pct"] == .35000000000000003 * 100
    row = _rows(_report(parent, child), WEEKLY_PROFILES)[child["resource_pool_ref"]]
    assert row["limited_by"] == parent["resource_pool_ref"] and row["effective_remaining_step"] == .01
    assert "remaining_step" not in row


def _step_rows(*, alt_step):
    first = _item("cx", "X-7D", .6, span=WEEK, elapsed=HOUR)
    second = _item("cx-alt", "X-7D", .6002, span=WEEK, elapsed=HOUR)
    first["payload"]["remaining_step"] = .01
    if alt_step:
        second["payload"]["remaining_step"] = .01
    return first, second


@pytest.mark.parametrize("left,elapsed", [(0.23492063492063492, 523200), (0.26666666666666666, 504000)])
def test_displayed_pace_never_contradicts_the_hold_decision(left, elapsed):
    """Exact PACE is just above -10, so the plan holds; every PACE display takes the exact value and reads -9.99, not -10.00."""
    from peerhub.cli.diag_plan_view import plan_decision, render_plan_text
    from peerhub.cli.monitor_view import render_grouped_frame
    from tests.communication.diag.test_monitor_pool_health import frame

    item = _item("cc", "C-7D", left, span=WEEK, elapsed=elapsed, age=0.0)
    row = _rows(_report(item), None)[item["resource_pool_ref"]]
    assert row["action"] == "hold" and row["health"]["pace_band"] == "ok" and row["pace_pt"] == -10.0
    assert format_pace(row["pace_pt"]) == "-9.99"
    text = render_plan(_report(item), width=120)
    assert "-9.99" in text and "-10.00" not in text
    data = plan_data(_report(item), {}, profile_facts={"cc.standard": {"mapping": "verified", "pools": ["C-7D"]}})
    decision = plan_decision(data, frame=None, admission={}, deferred_kinds=frozenset(), version="fixture")
    compact = render_plan_text(decision, admission_lines=[])
    assert "-9.99pp" in compact and "-10.00" not in compact
    for expand in (False, True):
        screen = render_grouped_frame(frame(item), view="plain", unicode=False, width=120, expand=expand)
        assert "-10.00" not in screen and "-9.99" in screen
    assert format_pace(-10.0) == "-10.00"  # a plain float on the line is still what it prints as


def test_step_legend_names_the_pool_ref_when_two_accounts_share_peer_and_pool():
    from peerhub.cli.monitor_view import render_grouped_frame
    from tests.communication.diag.test_monitor_pool_health import frame

    first, second = _step_rows(alt_step=False)
    for item, account in ((first, "first"), (second, "second")):
        item["subject_ref"], item["resource_pool_ref"] = "cx", f"quota:{account}:X-7D"
    legend = "LEFT step 1%: first:X-7D"
    plan = render_plan(_report(first, second), width=120)
    assert legend in plan.splitlines()
    # The rows carry the same qualifier as the legend, so a reader can match them; no row reads a bare `cx X-7D`.
    assert "cx first:X-7D" in plan and "cx second:X-7D" in plan and "cx X-7D" not in plan
    for expand in (False, True):
        screen = render_grouped_frame(frame(first, second), view="plain", unicode=False, width=120, expand=expand)
        assert "LEFT step" not in screen
        assert "cx first:X-7D" in screen and "cx second:X-7D" in screen and "cx X-7D" not in screen


def test_left_step_legend_qualifies_only_where_rows_repeat():
    from peerhub.cli.quota_format import account_qualifiers, left_step_legend

    assert account_qualifiers([("cx", "X-7D", "quota:a:X-7D"), ("cx", "X-7D", "quota:b:X-7D")]) == ["a:X-7D", "b:X-7D"]
    assert account_qualifiers([("cx", "X-7D", "quota:cx:X-7D"), ("cc", "C-7D", "quota:cc:C-7D")]) == ["", ""]
    assert account_qualifiers([("cx", "X-7D", "quota:\x9b31ma:X-7D"), ("cx", "X-7D", "quota:b:X-7D")]) == ["a:X-7D", "b:X-7D"]
    assert left_step_legend([("cx", "X-7D", .01, "a:X-7D"), ("cx", "X-7D", None, "b:X-7D")]) == ["LEFT step 1%: a:X-7D"]
    assert left_step_legend([("cx", "X-7D", .01, ""), ("cc", "C-7D", .01, "")]) == ["LEFT step 1%: C-7D, X-7D"]
    assert left_step_legend([("cx", "X-7D", .01, ""), ("ag", "X-7D", None, "")]) == ["LEFT step 1%: cx X-7D"]


def test_an_account_qualifier_names_its_peer_when_the_pool_name_repeats_across_peers():
    from peerhub.cli.quota_format import account_qualifiers, left_step_legend

    rows = [("cx", "X-7D", "quota:a:X-7D"), ("cx", "X-7D", "quota:b:X-7D"),
            ("cc", "X-7D", "quota:a:X-7D"), ("cc", "X-7D", "quota:b:X-7D"), ("ag", "X-7D", "quota:ag:X-7D"), ("ga", "G-5H", "quota:ga:G-5H")]
    qualifiers = account_qualifiers(rows)
    assert qualifiers == ["cx a:X-7D", "cx b:X-7D", "cc a:X-7D", "cc b:X-7D", "", ""]  # cc a and cx a are told apart
    legend = left_step_legend([(peer, pool, .01, name) for (peer, pool, _), name in zip(rows, qualifiers)])
    assert legend == ["LEFT step 1%: G-5H, ag X-7D, cc a:X-7D, cc b:X-7D, cx a:X-7D, cx b:X-7D"]
    assert account_qualifiers([("cx", "X-7D", "quota:a:X-7D"), ("cx", "X-7D", "quota:b:X-7D")]) == ["a:X-7D", "b:X-7D"]  # one peer: unchanged


@pytest.mark.parametrize("alt_step,legend", [
    (False, "LEFT step 1%: cx X-7D"),
    (True, "LEFT step 1%: cx X-7D, cx-alt X-7D"),
])
def test_step_legend_names_the_peer_when_a_pool_name_repeats_across_peers(alt_step, legend):
    from peerhub.cli.monitor_view import render_grouped_frame
    from tests.communication.diag.test_monitor_pool_health import frame

    first, second = _step_rows(alt_step=alt_step)
    assert legend in render_plan(_report(first, second), width=120).splitlines()
    for expand in (False, True):
        screen = render_grouped_frame(frame(first, second), view="plain", unicode=False, width=120, expand=expand)
        assert "LEFT step" not in screen
