"""Unit and e2e tests for Slice 3: Quota refresh drift report.

Tests keep-unknown-agy-buckets, CLI version comparison vs observed_versions,
persistence in existing quota observation payload, and preservation of prior drift
on partial/failed refresh.
"""
from __future__ import annotations

import sqlite3
import json
from contextlib import closing, nullcontext
from threading import Event
from types import SimpleNamespace
from pathlib import Path
from typing import Any

import pytest

from peerhub.extensions.adapters.profiles import packaged_defaults_meta
from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_capture import refresh_quota
from peerhub.extensions.quota_probes.agy import _parse_agy_usage_output
from peerhub.core.store import CoreStore

pytestmark = [pytest.mark.unit]

OBS = packaged_defaults_meta()["observed_versions"]


def test_parse_agy_usage_keeps_unknown_bucket_ids():
    """S3: _parse_agy_usage_output keeps unknown agy bucket IDs instead of dropping them."""
    payload = json.dumps({
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "buckets": [
                            {"id": "gemini-5h", "remaining_fraction": 0.85, "reset_time": "2026-10-17T15:00:00Z"},
                            {"id": "gemini-experimental-custom", "remaining_fraction": 0.50, "reset_time": "2026-10-17T15:00:00Z"},
                        ]
                    }
                ]
            }
        }
    })
    parsed = _parse_agy_usage_output(payload)
    assert "gemini-5h" in parsed
    assert "gemini-experimental-custom" in parsed
    assert parsed["gemini-experimental-custom"]["remaining_fraction"] == 0.50


def test_refresh_quota_attaches_facts_report_to_observation(tmp_path):
    """S3: refresh_quota persists ONE bounded facts_report in quota observation payload."""
    db = tmp_path / "core.db"
    CoreStore(db)

    value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=0.80,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    reading = SimpleNamespace(evidence=evidence, extra={"unknown_pools": []})

    result = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["ag"],
    )
    assert result["status"] == "OK"
    obs = result["observations"][0]
    payload = obs["payload"]
    assert "facts_report" in payload

    report = payload["facts_report"]
    assert report["status"] == "ok"
    assert report["reasons"] == []
    assert report["checks"]["ag_pools"] == "ok"
    assert report["checks"]["ag_version"] == "ok"


def test_refresh_quota_detects_unknown_pool_drift(tmp_path):
    """S3: Unknown agy bucket ID causes facts_report status needs_recheck with ag: unknown_pool."""
    db = tmp_path / "core.db"
    CoreStore(db)

    value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=0.80,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    # Probe flagged an unknown pool
    reading = SimpleNamespace(evidence=evidence, extra={"unknown_pools": ["gemini-experimental"]})

    result = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["ag"],
    )
    obs = result["observations"][0]
    report = obs["payload"]["facts_report"]
    assert report["status"] == "needs_recheck"
    assert "ag: unknown_pool" in report["reasons"]
    assert report["checks"]["ag_pools"] == "drift"


def test_refresh_quota_detects_cli_version_drift(tmp_path):
    """S3: Discovered CLI version mismatch against observed_versions causes needs_recheck."""
    db = tmp_path / "core.db"
    CoreStore(db)

    value = SimpleNamespace(quota_pool_scope="X-5H", remaining_fraction=0.80,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:cx",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    reading = SimpleNamespace(evidence=evidence, extra={})

    # Simulate a codex-cli version that differs from the packaged observed version
    result = refresh_quota(
        db, ["cx"],
        pollers={"cx": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["cx"] + ".drift",
    )
    obs = result["observations"][0]
    report = obs["payload"]["facts_report"]
    assert report["status"] == "needs_recheck"
    assert "cx: version_drift" in report["reasons"]
    assert report["checks"]["cx_version"] == "drift"


def test_refresh_quota_partial_or_failed_refresh_preserves_prior_drift(tmp_path):
    """S3: A partial or failed refresh never clears prior drift."""
    db = tmp_path / "core.db"
    CoreStore(db)

    # Cycle 1: ag has drift
    value_ag = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=0.80,
                               window_started_at=100, resets_at=18100)
    ev_ag = SimpleNamespace(state=EvidenceState.MEASURED, value=value_ag, evidence_ref="probe:ag",
                            source_tag="fake_usage", observed_at=100, captured_at=100)
    reading_ag = SimpleNamespace(evidence=ev_ag, extra={"unknown_pools": ["gemini-surprise"]})

    res1 = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading_ag]},
        version_checker=lambda kind: OBS["ag"],
    )
    assert res1["observations"][0]["payload"]["facts_report"]["status"] == "needs_recheck"

    # Cycle 2: partial refresh for cx only (ag not probed)
    value_cx = SimpleNamespace(quota_pool_scope="X-5H", remaining_fraction=0.90,
                               window_started_at=200, resets_at=18200)
    ev_cx = SimpleNamespace(state=EvidenceState.MEASURED, value=value_cx, evidence_ref="probe:cx",
                            source_tag="fake_usage", observed_at=200, captured_at=200)
    reading_cx = SimpleNamespace(evidence=ev_cx, extra={})

    res2 = refresh_quota(
        db, ["cx"],
        pollers={"cx": lambda **kw: [reading_cx]},
        version_checker=lambda kind: OBS["cx"],
    )
    rep2 = res2["observations"][0]["payload"]["facts_report"]
    # ag_pools drift MUST be preserved from prior report!
    assert rep2["status"] == "needs_recheck"
    assert "ag: unknown_pool" in rep2["reasons"]
    assert rep2["checks"]["ag_pools"] == "drift"
    assert rep2["checks"]["cx_version"] == "ok"

    # Cycle 3: clean ag refresh clears the drift
    reading_ag_clean = SimpleNamespace(evidence=ev_ag, extra={"unknown_pools": []})
    res3 = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading_ag_clean]},
        version_checker=lambda kind: OBS["ag"],
    )
    rep3 = res3["observations"][0]["payload"]["facts_report"]
    assert rep3["status"] == "ok"
    assert "ag: unknown_pool" not in rep3["reasons"]
    assert rep3["checks"]["ag_pools"] == "ok"
    assert rep3["unknown_pools"] == []


@pytest.mark.parametrize("pool_changed", [False, True])
def test_incremental_cc_commit_before_ag_preserves_facts(monkeypatch, pool_changed):
    from peerhub.extensions import quota_capture
    from peerhub.extensions.quota_probes import common

    cc_committed = Event()
    committed = []
    old_date, new_date = "2026-10-19", "2026-10-20"
    old_pool, new_pool = "old-pool", "new-pool"
    prior = {
        "checks": {"ag_version": "drift", "ag_pools": "drift"},
        "check_dates": {"ag_version": old_date, "ag_pools": old_date},
        "reasons": ["ag: version_drift", "ag: unknown_pool"],
        "unknown_pools": [old_pool],
    }

    def poll_cc(ids, instance_id, profile_id, **options):
        return [common.fail_closed(ids, instance_id, profile_id, EvidenceState.ABSENT, 100, 300, peer="cc")]

    def poll_ag(**options):
        assert cc_committed.wait(5)
        value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=.8,
                                window_started_at=100, resets_at=18100)
        evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag",
                                   source_tag="fake_usage", observed_at=100, captured_at=100)
        return [SimpleNamespace(evidence=evidence, extra={"unknown_pools": [new_pool] if pool_changed else []})]

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE observations (capture_seq INTEGER PRIMARY KEY, kind TEXT, payload_json TEXT)")
        conn.execute("INSERT INTO observations (kind, payload_json) VALUES ('quota', ?)",
                     (json.dumps({"facts_report": prior}),))

        def persist(obs):
            conn.execute("INSERT INTO observations (kind, payload_json) VALUES (?, ?)",
                         (obs.kind, json.dumps(obs.payload)))
            committed.append(obs.subject_ref)
            if obs.subject_ref == "cc":
                cc_committed.set()

        store = SimpleNamespace(read_tx=lambda: nullcontext(conn), persist=persist, register_resource_pool=lambda _: None)
        monkeypatch.setattr(quota_capture, "ObservationStore", lambda *args, **kwargs: store)
        monkeypatch.setattr(quota_capture, "utc_now_iso", lambda: f"{new_date}T00:00:00Z")
        versions = {"cc": OBS["cc"] + ".drift", "ag": OBS["ag"] if pool_changed else None}
        result = refresh_quota(__file__, ["ag", "cc"], pollers={"ag": poll_ag, "cc": poll_cc},
                               version_checker=versions.__getitem__, incremental=True)
        final = quota_capture._read_latest_facts_report(store)

    assert result["status"] == "OK"
    assert committed == ["cc", "ag"]
    cc_report = result["observations"][1]["payload"]["facts_report"]
    assert cc_report["checks"]["ag_version"] == cc_report["checks"]["ag_pools"] == "drift"
    assert cc_report["unknown_pools"] == [old_pool]
    assert set(cc_report["reasons"]) == {*prior["reasons"], "cc: version_drift"}
    assert final == result["observations"][0]["payload"]["facts_report"]
    assert final["checks"]["cc_version"] == "drift"
    assert final["check_dates"]["cc_version"] == new_date
    assert final["checks"]["ag_version"] == ("ok" if pool_changed else "unknown")
    assert final["check_dates"].get("ag_version") == (new_date if pool_changed else None)
    assert final["checks"]["ag_pools"] == ("drift" if pool_changed else "ok")
    assert final["check_dates"]["ag_pools"] == new_date
    assert final["unknown_pools"] == ([new_pool] if pool_changed else [])
    assert final["reasons"] == (["ag: unknown_pool", "cc: version_drift"] if pool_changed else ["cc: version_drift"])


@pytest.mark.parametrize("outcome", ["ERROR", "UNKNOWN", "STALE", "ABSENT", "mixed", "empty", "exception", "measured"])
def test_failed_ag_probe_preserves_existing_pool_drift(tmp_path, monkeypatch, outcome):
    db = tmp_path / "core.db"
    CoreStore(db)
    value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=.8,
                            window_started_at=100, resets_at=18100)

    def reading(state=EvidenceState.MEASURED, unknown_pools=()):
        evidence = SimpleNamespace(state=state, value=value if state == EvidenceState.MEASURED else None,
                                   evidence_ref="probe:ag", source_tag="fake_usage", observed_at=100, captured_at=100)
        return SimpleNamespace(evidence=evidence, extra={"unknown_pools": list(unknown_pools)})

    monkeypatch.setattr("peerhub.extensions.quota_capture.utc_now_iso", lambda: "2026-10-19T00:00:00Z")
    seed = refresh_quota(db, ["ag"], pollers={"ag": lambda **kw: [reading(unknown_pools=["unknown_bucket"])]},
                         version_checker=lambda kind: None)
    prior = seed["observations"][0]["payload"]["facts_report"]
    monkeypatch.setattr("peerhub.extensions.quota_capture.utc_now_iso", lambda: "2026-10-20T00:00:00Z")

    def poll(**kw):
        if outcome == "exception":
            raise RuntimeError("probe failed")
        if outcome == "empty":
            return []
        if outcome == "mixed":
            return [reading(), reading(EvidenceState.ERROR)]
        return [reading(EvidenceState.MEASURED if outcome == "measured" else EvidenceState(outcome))]

    result = refresh_quota(db, ["ag"], pollers={"ag": poll}, version_checker=lambda kind: None)
    report = result["observations"][0]["payload"]["facts_report"]
    if outcome == "measured":
        assert report["checks"]["ag_pools"] == "ok"
        assert report["check_dates"]["ag_pools"] == "2026-10-20"
        assert report["unknown_pools"] == []
    else:
        assert report["checks"]["ag_pools"] == "drift"
        assert report["check_dates"]["ag_pools"] == prior["check_dates"]["ag_pools"]
        assert report["unknown_pools"] == prior["unknown_pools"]
        assert "ag: unknown_pool" in report["reasons"]


def test_refresh_quota_with_peer_alias_agy(tmp_path):
    """S3/CC review: key pool-drift/version checks on kind (aliases agy/claude/codex work)."""
    db = tmp_path / "core.db"
    CoreStore(db)

    value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=0.80,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    reading = SimpleNamespace(evidence=evidence, extra={"unknown_pools": ["custom-pool-1"]})

    result = refresh_quota(
        db, ["agy"],
        pollers={"ag": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["ag"],
    )
    obs = result["observations"][0]
    report = obs["payload"]["facts_report"]
    assert report["status"] == "needs_recheck"
    assert "ag: unknown_pool" in report["reasons"]
    assert report["checks"]["ag_pools"] == "drift"
    assert report["checks"]["ag_version"] == "ok"
    assert report["unknown_pools"] == ["custom-pool-1"]


def test_facts_report_sanitizes_and_caps_unknown_pools(tmp_path):
    """S3/CC review: up to 5 sanitized unknown pool IDs stored in report."""
    db = tmp_path / "core.db"
    CoreStore(db)

    value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=0.80,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    pools = ["bad pool @ 1", "pool-2", "pool-3", "pool-4", "pool-5", "pool-6", "pool-2"]
    reading = SimpleNamespace(evidence=evidence, extra={"unknown_pools": pools})

    result = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["ag"],
    )
    obs = result["observations"][0]
    report = obs["payload"]["facts_report"]
    assert len(report["unknown_pools"]) == 5
    assert "badpool1" in report["unknown_pools"]
    assert "pool-2" in report["unknown_pools"]


def test_facts_report_carries_per_check_date_and_unverified_status(tmp_path):
    """S3/CC review: carry per-check date forward without refreshing checked_at; overall unverified unless >=1 ok."""
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import Observation, epoch_to_iso
    import uuid

    db = tmp_path / "core.db"
    CoreStore(db)
    store = ObservationStore(db)

    # Seed an observation with check_dates from earlier
    prior_facts = {
        "status": "ok",
        "reasons": [],
        "checks": {"ag_pools": "ok", "ag_version": "ok", "cc_version": "unknown", "cx_version": "unknown"},
        "check_dates": {"ag_pools": "2026-10-10", "ag_version": "2026-10-10"},
        "checked_at": "2026-10-10",
        "unknown_pools": [],
    }
    store.persist(Observation(
        observation_id=uuid.uuid4().hex,
        subject_ref="ag",
        kind="quota",
        source="seed",
        state=EvidenceState.MEASURED,
        payload={"remaining_fraction": 0.9, "facts_report": prior_facts},
        observed_at="2026-10-10T12:00:00Z",
        captured_at="2026-10-10T12:00:00Z",
    ))

    # Probe cx only (no version returned)
    value_cx = SimpleNamespace(quota_pool_scope="X-5H", remaining_fraction=0.85,
                               window_started_at=200, resets_at=18200)
    ev_cx = SimpleNamespace(state=EvidenceState.MEASURED, value=value_cx, evidence_ref="probe:cx",
                            source_tag="fake", observed_at=200, captured_at=200)
    reading_cx = SimpleNamespace(evidence=ev_cx, extra={})

    res = refresh_quota(
        db, ["cx"],
        pollers={"cx": lambda **kw: [reading_cx]},
        version_checker=lambda kind: None,  # no version probe
    )
    rep = res["observations"][0]["payload"]["facts_report"]
    # Carried checks ag_pools and ag_version must keep their original 2026-10-10 dates!
    assert rep["check_dates"]["ag_pools"] == "2026-10-10"
    assert rep["check_dates"]["ag_version"] == "2026-10-10"
    assert rep["checks"]["ag_pools"] == "ok"
    assert rep["status"] == "ok"
    assert rep["checked_at"] == "2026-10-10"


def test_facts_report_clears_stale_unknown_pools_when_ag_pools_ok(tmp_path):
    """S3: When ag_pools check becomes ok, stale unknown_pools are cleared in the new report."""
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import Observation
    import uuid

    db = tmp_path / "core.db"
    CoreStore(db)
    store = ObservationStore(db)

    # Seed prior observation with ag_pools drift and stale unknown_pools
    prior_facts = {
        "status": "needs_recheck",
        "reasons": ["ag: unknown_pool"],
        "checks": {"ag_pools": "drift", "ag_version": "ok", "cc_version": "unknown", "cx_version": "unknown"},
        "check_dates": {"ag_pools": "2026-10-10", "ag_version": "2026-10-10"},
        "checked_at": "2026-10-10",
        "unknown_pools": ["custom-pool-old"],
    }
    store.persist(Observation(
        observation_id=uuid.uuid4().hex,
        subject_ref="ag",
        kind="quota",
        source="seed",
        state=EvidenceState.MEASURED,
        payload={"remaining_fraction": 0.9, "facts_report": prior_facts},
        observed_at="2026-10-10T12:00:00Z",
        captured_at="2026-10-10T12:00:00Z",
    ))

    # New probe returns no unknown pools (clean)
    value = SimpleNamespace(quota_pool_scope="G-5H", remaining_fraction=0.80,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    reading = SimpleNamespace(evidence=evidence, extra={"unknown_pools": []})

    res = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["ag"],
    )
    rep = res["observations"][0]["payload"]["facts_report"]
    assert rep["checks"]["ag_pools"] == "ok"
    assert "ag: unknown_pool" not in rep["reasons"]
    assert rep["unknown_pools"] == []


def test_facts_report_clears_prior_argon_unknown_pool_warning(tmp_path):
    """S3 / #149: Refreshing with gemini-argon-wtu-weekly mapped clears prior unknown_pool drift."""
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import Observation
    import uuid

    db = tmp_path / "core.db"
    CoreStore(db)
    obs_store = ObservationStore(db)

    prior_facts = {
        "status": "needs_recheck",
        "reasons": ["ag: unknown_pool"],
        "checks": {"ag_pools": "drift", "ag_version": "ok", "cc_version": "unknown", "cx_version": "unknown"},
        "check_dates": {"ag_pools": "2026-10-17"},
        "unknown_pools": ["gemini-argon-wtu-weekly"],
    }
    obs_store.persist(Observation(
        observation_id=uuid.uuid4().hex,
        subject_ref="ag",
        kind="quota",
        source="seed",
        state=EvidenceState.MEASURED,
        payload={"remaining_fraction": 0.9, "facts_report": prior_facts},
        observed_at="2026-10-17T12:00:00Z",
        captured_at="2026-10-17T12:00:00Z",
    ))

    # Probe returns measured reading for gemini-argon-wtu-weekly mapped to A-7D (clean, no unknown pools)
    value = SimpleNamespace(quota_pool_scope="A-7D", remaining_fraction=0.406,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:ag:usage",
                               source_tag="agy_cli_usage", observed_at=100, captured_at=100)
    reading = SimpleNamespace(evidence=evidence, extra={})

    res = refresh_quota(
        db, ["ag"],
        pollers={"ag": lambda **kw: [reading]},
        version_checker=lambda kind: OBS["ag"],
    )
    rep = res["observations"][0]["payload"]["facts_report"]
    assert rep["checks"]["ag_pools"] == "ok"
    assert "ag: unknown_pool" not in rep["reasons"]
    assert rep["unknown_pools"] == []



