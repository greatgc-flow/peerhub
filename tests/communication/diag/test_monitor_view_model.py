import sqlite3

import pytest

from peerhub.cli.monitor_refresh import RefreshSchedule
from peerhub.extensions.monitor_activity import merge_activity_leads
from peerhub.extensions.monitor_view_model import build_monitor_view_model, lead_tally


def test_monitor_lead_coverage_and_tally():
    def assess(*, extra=(), running=None):
        sessions = [{"key": "busy", "alive": True, "_requires_caller": True},
                    {"key": "idle", "alive": True}, *extra]
        activity = {"_local_callers": {"busy"}, "leads": [], "asks": [],
                    "_run_health": {"caller_unknown": 0}}
        merge_activity_leads(activity, lambda **_: (sessions, {"state": "read", "unreadable": 0, "not_read": 0}),
                             now=100, text_on=False, process_probe=None)
        return lead_tally(activity, {"busy": True} if running is None else running, 100)

    complete = assess(extra=[{"key": "idle", "alive": True}])
    assert (complete["verified_busy"], complete["verified_live"], complete["coverage"]) == (1, 2, "complete")
    incomplete = assess(extra=[{"key": "sdk", "alive": True, "_requires_caller": True},
                               {"key": "future", "alive": True, "active_at": 101}])
    assert (incomplete["verified_live"], incomplete["unregistered"], incomplete["unknown"]) == (2, 1, 1)
    assert incomplete["coverage"] == "partial"
    assert assess(running={})["verified_busy"] == 0


@pytest.mark.parametrize(("errors", "state", "affected"), [
    ({"scope_cap": "truncated"}, "ok", []),
    ({"capacity": "OperationalError"}, "partial", ["capacity"]),
], ids=["sampled", "query-error"])
def test_monitor_independent_health_axes(errors, state, affected):
    snapshot = {"status": "PARTIAL", "errors": errors,
                "selected_groups": ["activity", "capacity"],
                "groups": {"activity": {"data": {"counts": {"running": 4}}}}}
    model = build_monitor_view_model(snapshot, read_at=10, profile_inputs={}, store_selection={},
                                     refresh={"ag": {"state": "failed"}})
    assert model.decision["db_read"] == {"state": state, "affected": affected, "history_sampled": not affected}
    assert model.decision["coverage"]["system"] == "not_selected"
    assert model.decision["runs"]["open"] == 4
    assert model.decision["quota_refresh"]["live"]["ag"]["state"] == "failed"
    snapshot["groups"]["activity"] = {"status": "ERROR", "data": None}
    model = build_monitor_view_model(snapshot, read_at=11, profile_inputs={}, store_selection={})
    assert model.decision["runs"]["open"] is None
    assert model.decision["coverage"]["activity"] == "query_error"


def test_monitor_probe_outcome_retry_and_recovery():
    ref = "quota:ag:G-7D"
    schedule = RefreshSchedule({"ag": {ref}})
    schedule.update([], 100)
    assert schedule.outcomes(100, active=("ag",), started=98)["ag"]["state"] == "refreshing"
    schedule.deferred(("ag",), 101)
    assert schedule.outcomes(101)["ag"]["state"] == "lock_deferred"
    item = {"kind": "quota", "subject_ref": "ag", "resource_pool_ref": ref, "state": "ERROR",
            "payload": {"reason": "quota_probe_delayed_by_load"}}
    schedule.completed(("ag",), {"status": "FAILED", "observations": [item]}, 102)
    delayed = schedule.outcomes(103)["ag"]
    assert delayed["state"] == "delayed_by_load" and delayed["age_s"] == 1 and delayed["retry_in_s"] > 0
    schedule.completed(("ag",), {"status": "OK", "observations": []}, 104)
    assert schedule.outcomes(104)["ag"]["reason"] == "missing_windows"
    measurement = {**item, "state": "MEASURED", "stored_state": "MEASURED", "age_seconds": 0,
                   "payload": {"remaining_fraction": .7}}
    schedule.update([measurement], 105)
    schedule.completed(("ag",), {"status": "OK", "observations": [measurement]}, 105)
    assert schedule.outcomes(105)["ag"] == {"state": "measured", "reason": None, "age_s": 0, "retry_in_s": None}
    assert not schedule.failed("ag")


def test_monitor_decision_quota_error_preserves_legacy_json(tmp_path, monkeypatch):
    from peerhub.cli.monitor_view import decision_payload
    from peerhub.extensions import monitor_quota
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from tests.communication.harness.observation import ObservationHarness

    harness = ObservationHarness(tmp_path / "quota")

    def fail_quota_read(*_args):
        raise sqlite3.OperationalError("decision quota query failed")

    monkeypatch.setattr(monitor_quota, "read_human_quota", fail_quota_read)
    db = str(harness.db_path)
    before = render_monitor_frame(db, ["capacity"], read_at=1796913000)
    assert before["status"] == before["groups"]["capacity"]["status"] == "OK"
    frame = render_monitor_frame(db, ["capacity"], read_at=1796913000, decision_evidence=True)
    wire = decision_payload(frame, [])
    decision = wire.pop("decision")
    assert wire == before
    assert decision["db_read"] == {"state": "partial", "affected": ["capacity"], "history_sampled": False,
                                  "errors": {"capacity": "OperationalError"}}
    assert decision["coverage"]["capacity"] == "query_error"


def test_monitor_shared_pool_uses_own_reading_behind_foreign_rollup(tmp_path, monkeypatch):
    from peerhub.cli.monitor_view import decision_payload
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from peerhub.extensions.observation_model import EvidenceState, Observation, ResourcePool, epoch_to_iso
    from tests.communication.harness.observation import ObservationHarness

    harness = ObservationHarness(tmp_path / "quota")
    ref = "quota:cx:X-7D"
    now = 1796913000
    harness.obs.register_resource_pool(ResourcePool(resource_pool_id=ref, provider="cx", kind="QUOTA"))
    monkeypatch.setattr("peerhub.extensions.diag_quota.probe_quota_scope", lambda _peer: "local")
    monkeypatch.setattr("peerhub.cli.monitor_quota_view.probe_quota_scope", lambda _peer: "local")
    for label, age, left in [("local", 20, .65), ("foreign", 10, .15)]:
        harness.obs.persist(Observation(observation_id=label, subject_ref="cx", resource_pool_ref=ref,
            kind="quota", source="test", state=EvidenceState.MEASURED, observed_at=epoch_to_iso(now - age),
            captured_at=epoch_to_iso(now - age),
            payload={"remaining_fraction": left, "resets_at": now + 600, "account_scope": label}))
    frame = render_monitor_frame(str(harness.db_path), ["capacity"], read_at=now, decision_evidence=True)
    wire = decision_payload(frame, [])
    reading, = wire["decision"]["pools"]
    assert reading["left_pct"] == 65 and reading["age_s"] == 20
    assert "account_scope" not in str(wire)
