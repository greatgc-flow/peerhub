"""Quota JSON consumes evaluated snapshots without deriving a second projection."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from peerhub.extensions import diag_quota
from peerhub.extensions.diag import DiagnosticReport, Section
from peerhub.extensions.quota_projection import project_exhaustion, quota_used_fraction

pytestmark = [pytest.mark.unit, pytest.mark.diag]
FIELDS = {"pace_pt", "projected_at_reset", "state", "exhaustion_at", "measured_at", "anchor_basis", "reason"}


@pytest.mark.parametrize("peer,env_var,source", [("cx", "CODEX_HOME", "codex_app_server"),
                                                  ("cc", "CLAUDE_CONFIG_DIR", "claude_cli_usage")])
def test_ambient_config_root_change_mismatches_a_fresh_capture(monkeypatch, peer, env_var, source):
    from peerhub.extensions.quota_capture import _probe_account_scope  # pyright: ignore[reportPrivateUsage]

    monkeypatch.delenv("PEERHUB_CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(env_var, str(Path.cwd() / "capture-config"))
    scope = _probe_account_scope(peer)
    assert scope is not None and scope == diag_quota.probe_quota_scope(peer)
    now = datetime(2026, 12, 10, tzinfo=UTC)
    capture = {"account_scope": scope, "state": "MEASURED", "source": source, "capture_complete": True,
               "observed_at": now.isoformat(), "captured_at": now.isoformat(), "remaining_fraction": .8,
               "resets_at": (now + timedelta(hours=1)).timestamp()}
    monkeypatch.setenv(env_var, str(Path.cwd() / "reader-config"))
    assert diag_quota.quota_verdict(capture, account_scope=diag_quota.probe_quota_scope(peer),
                                   now=now, max_age_s=60) == ("unknown", "scope_mismatch")
    monkeypatch.setenv(env_var, str(Path.cwd() / "capture-config"))
    assert diag_quota.quota_verdict(capture, account_scope=diag_quota.probe_quota_scope(peer),
                                   now=now, max_age_s=60) == ("available", None)
    monkeypatch.setenv(env_var, "nested-config")
    workspace = Path.cwd() / "probe-workspace"
    assert _probe_account_scope(peer, workspace=workspace) == diag_quota.runtime_quota_scope(
        peer, config_root=workspace / "nested-config")
    assert _probe_account_scope(peer, workspace=workspace) != diag_quota.probe_quota_scope(peer)


def test_root_scoped_history_projects_as_aged_after_account_scope_is_available(monkeypatch):
    from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX

    stamp = "1970-01-01T00:04:00Z"
    payload = {"account_scope": "a" * 64, "window_started_at": 0, "resets_at": 1000,
               "remaining_fraction": .24, "capture_complete": True, "quota_capture_id": "before"}
    item = {"kind": "quota", "state": "MEASURED", "stored_state": "MEASURED", "payload": payload,
            "subject_ref": "cx", "resource_pool_ref": "quota:cx:X-7D", "source": "codex_app_server",
            "observed_at": stamp, "captured_at": stamp, "age_seconds": 10}
    report = DiagnosticReport("OK", 250, {}, {"observations": Section("observations", "OK", {"items": [item]}),
                                             "resource_pools": Section("resource_pools", "OK")})
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda _: QUOTA_ACCOUNT_SCOPE_PREFIX + "b" * 64)
    [group] = diag_quota.quota_report(__file__, read_at=250)["pools"]
    [row] = group["items"]
    assert row["state"] == "STALE" and row["historical_only"] and row["account_match"] is False
    assert (row["quota_state"], row["quota_reason"]) == ("unknown", "legacy_scope")
    assert row["projection"]["state"] == "stale" and row["projection"]["exhaustion_at"] is None
    assert item["state"] == "MEASURED" and item["payload"]["account_scope"] == "a" * 64


def test_collector_drops_readings_if_the_account_changes_during_the_probe(monkeypatch):
    from peerhub.core.load_limits import ResourceSample
    from peerhub.extensions import quota_capture

    scope = "account-v1:before"

    def poll(**_options):
        nonlocal scope
        scope = "account-v1:after"
        return ()

    def commit(_store, targets, accounts, _versions, *, account_scopes, **_options):
        [(peer, kind, result)] = targets
        assert peer == kind == "cx" and isinstance(result, RuntimeError)
        assert accounts == {} and account_scopes == {"cx": None}
        return {"status": "FAILED"}

    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *a, **kw: object())
    monkeypatch.setattr(quota_capture, "_probe_account_scope", lambda *a, **kw: scope)
    monkeypatch.setattr(quota_capture, "_commit_quota", commit)
    result = quota_capture.refresh_quota(__file__, ["cx"], pollers={"cx": poll}, version_checker=lambda _: None,
                                         resource_reader=lambda: ResourceSample(16 * 1024**3, 33.0, 12))
    assert result == {"status": "FAILED"}


@pytest.mark.parametrize("used,measured,frame,evidence,anchors,state", [
    (0.01, 79, 120, "MEASURED", True, "insufficient"),
    (0.4, 200, 200, "MEASURED", True, "threat"),
    (0.4, 200, 250, "MEASURED", True, "threat"),  # idle frame
    (0.4, 200, 500, "STALE", True, "stale"),
    (0.4, 200, 1000, "STALE", True, "expired"),
    (1.0, 1, 1, "MEASURED", True, "exhausted"),
    (1.0, 1, 301, "STALE", True, "stale"),
    (0.4, 200, 200, "MEASURED", False, "threat"),
    (None, 200, 200, "UNAVAILABLE", False, "unknown"),
])
def test_quota_json_projection_parity(monkeypatch, used, measured, frame, evidence, anchors, state):
    payload = {"window_started_at": 0, "resets_at": 1000,
               "anchor_basis": "provider_fixed_window"}
    if used is not None:
        payload["remaining_fraction"] = 1 - used
    item = {"kind": "quota", "state": evidence, "stored_state": "MEASURED",
            "subject_ref": "cx", "resource_pool_ref": "P", "source": "fixture",
            "observed_at": f"1970-01-01T00:{measured // 60:02d}:{measured % 60:02d}Z",
            "age_seconds": frame - measured, "payload": payload}
    report = DiagnosticReport("OK", frame, {}, {
        "observations": Section("observations", "OK", {"items": [item]}),
        "resource_pools": Section("resource_pools", "OK", {"pools": [
            {"resource_pool_id": "P", "kind": "QUOTA"},
            {"resource_pool_id": "empty", "kind": "QUOTA"},
        ]}),
    })

    def render(_self, sections, *, read_at):
        assert sections == ["resource_pools", "observations"]
        assert read_at == frame
        return report

    monkeypatch.setattr(diag_quota.ReadonlyDiag, "render", render)
    # An existing source file satisfies the existence guard; the reader is mocked.
    result = json.loads(json.dumps(diag_quota.quota_report(__file__, read_at=frame)))
    row = result["pools"][0]["items"][0]
    projection = row["projection"]
    assert set(projection) == FIELDS
    assert projection["state"] == state
    expected_used = quota_used_fraction(payload.get("remaining_fraction"))
    assert projection == project_exhaustion(expected_used, 0, measured, 1000, frame,
                                            evidence_state=evidence, anchor_basis="provider_fixed_window")
    assert not FIELDS.intersection(row.keys() - {"state", "projection"})
    missing = result["pools"][1]["items"][0]["projection"]
    assert set(missing) == FIELDS
    assert missing["state"] == "unknown"
    assert all(missing[k] is None for k in ("pace_pt", "projected_at_reset", "exhaustion_at", "measured_at", "anchor_basis"))


@pytest.mark.parametrize("suffix", ["Z", "z"])
def test_observed_time_is_not_reconstructed_from_capture_age(suffix):
    # Freshness may use captured_at; window-average math must use observed_at.
    item = {"state": "MEASURED", "observed_at": f"1970-01-01T00:03:20{suffix}", "age_seconds": 0,
            "payload": {"remaining_fraction": 0.6, "window_started_at": 0, "resets_at": 1000,
                        "anchor_basis": "provider_fixed_window"}}
    result = diag_quota.projection(item, 250)
    assert result["measured_at"] == 200
    assert result["pace_pt"] == 20
    item["observed_at"] = "invalid"
    assert diag_quota.projection(item, 250)["state"] == "unknown"


def test_weekly_cap_compares_unrounded_reserves(monkeypatch):
    parent_ref, child_ref = "quota:cc:C-7D", "quota:cc:F-7D"
    items = [
        {"kind": "quota", "subject_ref": "cc", "resource_pool_ref": ref, "state": "MEASURED",
         "observed_at": "1970-01-01T00:00:30Z", "age_seconds": 30, "source": "fixture",
         "payload": {"remaining_fraction": left, "resets_at": reset}}
        for ref, left, reset in ((parent_ref, .10001, 1000), (child_ref, .10002, 2000))
    ]
    report = DiagnosticReport("OK", 60, {}, {
        "observations": Section("observations", "OK", {"items": items}),
        "resource_pools": Section("resource_pools", "OK", {"pools": []}),
    })
    monkeypatch.setattr(diag_quota.ReadonlyDiag, "render", lambda *args, **kwargs: report)
    result = diag_quota.quota_report(__file__, read_at=60)
    parent, child = (group["items"][0] for group in result["pools"])
    assert parent["measurements"]["remaining_fraction"] == .10001
    assert child["measurements"]["remaining_fraction"] == .10002
    assert parent["derived"]["used_fraction"] == 1 - .10001
    assert child["derived"]["used_fraction"] == 1 - .10002
    assert child["window"]["resets_at"] == 2000
    assert child["effective"] == {"remaining_fraction": .10001, "resets_at": 1000, "limited_by": parent_ref}


def test_quota_json_omits_derived_full_use_for_a_positive_reserve(monkeypatch):
    from tests.communication.diag.test_diag_plan_339 import HOUR, NOW, _item, _report

    items = [_item("cx", pool, left, span=5 * HOUR, elapsed=2 * HOUR)
             for pool, left in (("X-5H", 1e-18), ("X-7D", 0))]
    for item in items:
        item["source"] = "fixture"
    monkeypatch.setattr(diag_quota.ReadonlyDiag, "render", lambda *args, **kwargs: _report(*items))
    report = json.loads(json.dumps(diag_quota.quota_report(__file__, read_at=NOW)))
    positive, zero = [pool["items"][0] for pool in report["pools"]]
    assert positive["measurements"]["remaining_fraction"] == 1e-18
    assert "used_fraction" not in positive["derived"] and positive["projection"]["state"] == "threat"
    assert zero["measurements"]["remaining_fraction"] == 0
    assert zero["derived"]["used_fraction"] == 1.0 and zero["projection"]["state"] == "exhausted"


def test_complement_and_pace_use_the_printed_decimals_not_binary_float_noise():
    from peerhub.extensions.quota_projection import exact_difference, exact_pace_pt

    assert (1 - 0.7, 1 - 0.28) != (0.3, 0.72)  # binary subtraction leaves residue
    assert quota_used_fraction(0.7) == 0.3 and quota_used_fraction(0.28) == 0.72 and quota_used_fraction(1e-18) == 1.0
    assert quota_used_fraction(True) is None and quota_used_fraction("0.7") is None
    assert exact_pace_pt(0.3, 0, 400, 1000) == -10.0 and exact_pace_pt(0.28, 0, 80, 1000) == 20.0
    assert exact_difference(0.3, 0.1) == 0.2 and 0.3 - 0.1 != 0.2
