"""#366 M1b: monitor shows the facts_report of the newest capacity row (highest capture_seq), not the first in query order."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub.cli.monitor_expanded import render_expanded_frame as render_grouped_frame
from peerhub.cli.monitor_view import render_grouped_frame as render_compact
from peerhub.extensions.adapters.common import CliVersion
from peerhub.extensions.adapters.profiles import packaged_defaults_meta
from peerhub.extensions.monitor_read_model import render_monitor_frame
from peerhub.extensions.observation import ObservationStore
from peerhub.extensions.observation_model import EvidenceState, ResourcePool, epoch_to_iso
from peerhub.extensions.quota_capture import refresh_quota
from tests.communication.bridge_helpers import bseed
from tests.communication.fakes.observation import FakeObservationSource, measured
from tests.communication.harness.bridge import BridgeHarness

pytestmark = pytest.mark.unit
OK = {"status": "ok", "reasons": [], "checks": {"ag_pools": "ok"}}
DRIFT = {"status": "needs_recheck", "reasons": ["ag: unknown_pool"], "checks": {"ag_pools": "drift"},
         "unknown_pools": ["new-pool"]}


@pytest.fixture
def store(tmp_path, monkeypatch):
    expected = packaged_defaults_meta()["observed_versions"]
    checked_at = datetime.fromisoformat("2026-11-14T12:00:00+00:00").timestamp()
    monkeypatch.setattr("peerhub.extensions.monitor_read_model.real_command", lambda peer, _: [peer])
    monkeypatch.setattr("peerhub.extensions.monitor_read_model.read_cached_cli_version",
                        lambda argv, _: CliVersion(expected[argv[0]], cached_at=checked_at))
    harness = BridgeHarness(tmp_path / "workspace")
    bseed(harness, peers=("a", "ag", "cc"), stream="s")
    obs = ObservationStore(harness.db_path, clock=harness.clock.now)
    for pool, provider in (("quota:ag:G-5H", "ag"), ("quota:cc:C-5H", "cc")):  # as refresh_quota registers them
        obs.register_resource_pool(ResourcePool.model_validate(
            {"schema_version": "1.0", "resource_pool_id": pool, "provider": provider, "kind": "QUOTA", "metadata": {}}))
    return SimpleNamespace(harness=harness, obs=obs)


def _capture(store, peer: str, pool: str | None, age_seconds: int, facts: dict[str, Any] | None) -> None:
    payload: dict[str, Any] = {"remaining_fraction": 0.85}
    if facts is not None:
        payload["facts_report"] = facts
    observed_at = epoch_to_iso(store.harness.clock.now() - age_seconds)
    store.obs.capture(peer, "quota", FakeObservationSource(measured(payload, observed_at=observed_at)),
                      resource_pool_ref=pool)


def _facts(store) -> tuple[dict[str, Any], str, str]:
    harness = store.harness
    frame = render_monitor_frame(harness.db_path, ["peers"], read_at=harness.clock.now() + 5, workspace=harness.workspace)
    # #374: the compact facts footer is gone; a needs_recheck report is an alert on line 1 (the verdict).
    return (frame["groups"]["peers"]["data"]["facts_report"], render_grouped_frame(frame, view="plain", width=120),
            render_compact(frame, view="plain", width=120).splitlines()[0])


def test_old_null_pool_drift_does_not_hide_newer_ok_reports(store):
    _capture(store, "ag", None, 300, DRIFT)  # NULL pool sorts first in the capacity query
    _capture(store, "ag", "quota:ag:G-5H", 200, OK)
    _capture(store, "cc", "quota:cc:C-5H", 100, OK)
    report, expanded, compact = _facts(store)
    assert report["status"] == "ok"
    assert "Facts: ok (version check 2026-11-14)" in expanded
    assert "unknown_pool" not in expanded
    assert "facts:" not in compact and not compact.startswith("ATTN")


def test_newer_drift_report_wins_over_older_ok_reports(store):
    _capture(store, "ag", "quota:ag:G-5H", 200, OK)
    _capture(store, "cc", "quota:cc:C-5H", 100, DRIFT)
    report, expanded, compact = _facts(store)
    assert report["status"] == "needs_recheck"
    assert "Facts: needs_recheck (ag: unknown_pool: new-pool)" in expanded
    assert compact.startswith("ATTN 1? | facts: ag: unknown_pool")  # A7: `peers` alone does not read the asks


def test_no_capacity_row_with_report_keeps_the_fallback(store):
    _capture(store, "ag", "quota:ag:G-5H", 200, DRIFT)
    _capture(store, "ag", "quota:ag:G-5H", 100, None)  # supersedes the reported row in the capacity read
    report, expanded, _ = _facts(store)
    assert report["unknown_pools"] == DRIFT["unknown_pools"]
    assert report["checks"]["ag_pools"] == "drift"
    assert "Facts: needs_recheck (ag: unknown_pool: new-pool)" in expanded


def test_partial_refresh_keeps_historical_drift_but_monitor_uses_the_current_version(store):
    observed = packaged_defaults_meta()["observed_versions"]

    def reading(scope: str):
        value = SimpleNamespace(quota_pool_scope=scope, remaining_fraction=0.8, window_started_at=100, resets_at=18100)
        evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe", source_tag="fake",
                                   observed_at=100, captured_at=100)
        return SimpleNamespace(evidence=evidence, extra={})

    db = store.harness.db_path
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [reading("X-5H")]},
                  version_checker=lambda kind: observed["cx"] + ".drift")
    result = refresh_quota(db, ["cc"], pollers={"cc": lambda **kw: [reading("C-5H")]},
                           version_checker=lambda kind: observed["cc"])
    stored = result["observations"][0]["payload"]["facts_report"]
    assert stored["checks"]["cc_version"] == "ok"
    assert stored["checks"]["cx_version"] == "drift"
    report, expanded, _ = _facts(store)
    assert report["checks"]["cx_version"] == "ok"
    assert "cx: version_drift" not in expanded
