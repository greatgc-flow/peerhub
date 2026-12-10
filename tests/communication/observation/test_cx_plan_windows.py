"""cx plan-window addendum (X1-X5): a window the provider does not report is evidence, never usage."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from peerhub.core.store import CoreStore
from peerhub.extensions.adapters.profiles import packaged_defaults_meta
from peerhub.extensions.monitor_quota import mapped_quota
from peerhub.extensions.monitor_read_model import render_monitor_frame
from peerhub.extensions.observation_model import (
    NOT_REPORTED_REASON, EvidenceState, FreshnessPolicy, Observation, evaluate, instant_us,
)
from peerhub.extensions.quota_capture import refresh_quota

pytestmark = [pytest.mark.unit]

REASON = f"{NOT_REPORTED_REASON}; plan=prolite"


def _absent_observation(reason: str | None = REASON) -> Observation:
    return Observation(observation_id="o1", subject_ref="cx", resource_pool_ref="quota:cx:X-5H", kind="quota",
                       source="codex_app_server", state=EvidenceState.ABSENT,
                       payload={"reason": reason} if reason else {},
                       observed_at="2026-11-08T10:00:00Z", captured_at="2026-11-08T10:00:00Z")


def test_plan_omission_stays_absent_but_a_disabled_bucket_ages_after_ttl():
    # Owner rule: a window the plan omits stays n/a; a provider-disabled bucket is temporary (#328).
    base = instant_us("2026-11-08T10:00:00Z")
    policy = FreshnessPolicy(default_ttl_seconds=300)
    omitted = _absent_observation()
    assert evaluate(omitted, 1, base + 299 * 1_000_000, policy).state == EvidenceState.ABSENT
    assert evaluate(omitted, 1, base + 86400 * 1_000_000, policy).state == EvidenceState.ABSENT
    disabled = _absent_observation("disabled by provider: weekly limit reached")
    assert evaluate(disabled, 1, base + 299 * 1_000_000, policy).state == EvidenceState.ABSENT
    aged = evaluate(disabled, 1, base + 300 * 1_000_000, policy)
    assert aged.state == EvidenceState.STALE and aged.stored_state == EvidenceState.ABSENT


def test_other_absent_rows_keep_their_stored_state():
    for reason in (None, "something else"):
        view = evaluate(_absent_observation(reason), 1, instant_us("2026-11-09T10:00:00Z"), FreshnessPolicy())
        assert view.state == EvidenceState.ABSENT


def _row(pool, state, remaining=None, effective=1, reason=None):
    return {"pool_ref": f"quota:cx:{pool}", "pool_kind": "QUOTA", "state": state, "effective_at_us": effective,
            "measurements": {"remaining_fraction": remaining} if remaining is not None else None,
            "source": "codex_app_server", "age_seconds": 5.0, "reason": reason}


def test_mapped_quota_skips_not_reported_pool_and_uses_reported_one():
    q = mapped_quota(["X-5H", "X-7D"], [_row("X-5H", "ABSENT", reason=REASON), _row("X-7D", "MEASURED", 0.89)])
    assert q is not None
    assert (q["state"], q["pool_ref"], q["percent"]) == ("MEASURED", "quota:cx:X-7D", 89)


def test_mapped_quota_all_not_reported_is_unknown_never_full():
    q = mapped_quota(["X-5H", "X-7D"], [_row("X-5H", "ABSENT", reason=REASON), _row("X-7D", "ABSENT", reason=REASON)])
    assert q is not None
    assert q["state"] == "UNKNOWN" and q["pool_ref"] == "not_reported" and q["percent"] is None
    assert q["remaining_fraction"] is None


def test_mapped_quota_picks_freshest_row_per_pool_not_first():
    stale_first = _row("X-5H", "STALE", effective=1)
    fresh_absent = _row("X-5H", "ABSENT", effective=2, reason=REASON)
    q = mapped_quota(["X-5H", "X-7D"], [stale_first, fresh_absent, _row("X-7D", "MEASURED", 0.5)])
    assert q is not None and q["state"] == "MEASURED" and q["percent"] == 50


def test_mapped_quota_still_fails_closed_on_stale_missing_or_other_absent():
    measured = _row("X-7D", "MEASURED", 0.5)
    assert mapped_quota(["X-5H", "X-7D"], [_row("X-5H", "STALE"), measured])["state"] == "INCOMPLETE"
    assert mapped_quota(["X-5H", "X-7D"], [measured])["state"] == "INCOMPLETE"
    assert mapped_quota(["X-5H", "X-7D"], [_row("X-5H", "ABSENT"), measured])["state"] == "INCOMPLETE"  # no reason
    expired_not_reported = _row("X-5H", "STALE", reason=REASON)
    assert mapped_quota(["X-5H", "X-7D"], [expired_not_reported, measured])["state"] == "INCOMPLETE"


def test_refresh_persists_absent_pool_row_that_supersedes_the_stale_one(tmp_path):
    db = tmp_path / "core.db"
    CoreStore(db)

    def reading(state, scope, value=None, extra=None):
        return SimpleNamespace(
            evidence=SimpleNamespace(state=state, value=value, evidence_ref="probe:cx:app-server",
                                     source_tag="codex_app_server", observed_at=100, captured_at=100),
            extra=extra or {})

    measured = reading(EvidenceState.MEASURED, "X-7D", SimpleNamespace(
        quota_pool_scope="X-7D", remaining_fraction=0.89, window_started_at=100, resets_at=604900))
    absent = reading(EvidenceState.ABSENT, "X-5H", extra={"pool_scope": "X-5H", "reason": REASON})
    result = refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [measured, absent]},
                           version_checker=lambda kind: packaged_defaults_meta()["observed_versions"]["cx"])
    by_pool = {o["resource_pool_ref"]: o for o in result["observations"]}
    assert by_pool["quota:cx:X-5H"]["state"] == "ABSENT"
    assert by_pool["quota:cx:X-5H"]["payload"]["reason"] == REASON
    assert "remaining_fraction" not in by_pool["quota:cx:X-5H"]["payload"]
    assert by_pool["quota:cx:X-7D"]["state"] == "MEASURED"

    fresh = render_monitor_frame(str(db), ["capacity"], read_at=150)["groups"]["capacity"]["data"]["observations"]
    row = next(o for o in fresh if o["pool_ref"] == "quota:cx:X-5H")
    assert row["state"] == "ABSENT" and row["reason"] == REASON and row["measurements"] is None
    later = render_monitor_frame(str(db), ["capacity"], read_at=100 + 301)["groups"]["capacity"]["data"]["observations"]
    assert next(o for o in later if o["pool_ref"] == "quota:cx:X-5H")["state"] == "ABSENT"


def test_inconclusive_probe_keeps_the_last_conclusive_pool_reading(tmp_path, capsys):
    """#504: after a confirmed omission, a pool-scoped UNKNOWN (for example a partial cc /usage) keeps the window n/a."""
    import json

    from peerhub.cli.app import main

    db = tmp_path / "core.db"
    CoreStore(db)

    def reading(state, at, value=None, extra=None):
        return SimpleNamespace(
            evidence=SimpleNamespace(state=state, value=value, evidence_ref="probe:cx:app-server",
                                     source_tag="codex_app_server", observed_at=at, captured_at=at),
            extra=extra or {})

    def weekly(at):
        return reading(EvidenceState.MEASURED, at, SimpleNamespace(
            quota_pool_scope="X-7D", remaining_fraction=0.5, window_started_at=at - 3600, resets_at=at + 86400))

    version = packaged_defaults_meta()["observed_versions"]["cx"]
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [weekly(1000), reading(
        EvidenceState.ABSENT, 1000, extra={"pool_scope": "X-5H", "reason": REASON})]}, version_checker=lambda kind: version)
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [weekly(2000), reading(
        EvidenceState.UNKNOWN, 2000, extra={"pool_scope": "X-5H", "reason": "usage_partial"})]},
        version_checker=lambda kind: version)

    from peerhub.cli.monitor_view import render_grouped_frame

    frame = render_monitor_frame(str(db), ["capacity"], human=True, read_at=2010)
    raw = frame["groups"]["capacity"]["data"]["observations"]
    assert next(o for o in raw if o["pool_ref"] == "quota:cx:X-5H")["state"] == "UNKNOWN"  # the snapshot keeps the attempt
    assert next(o for o in frame["_human_observations"] if o["pool_ref"] == "quota:cx:X-5H")["state"] == "ABSENT"
    assert "X-5H" not in render_grouped_frame(frame, view="plain", width=120)
    expanded = render_grouped_frame(frame, view="plain", width=120, expand=True)
    assert [line for line in expanded.splitlines() if "X-5H" in line] == ["cx X-5H not reported (plan prolite)"]
    assert main(["--db", str(db), "diag", "--plan", "--json"]) == 0
    pools = {row["pool"]: row for row in json.loads(capsys.readouterr().out)["pools"]}
    assert pools["X-5H"]["action"] == "n/a" and pools["X-7D"]["gates"] == []


def test_inconclusive_probe_keeps_a_prior_measurement_on_the_monitor_screen(tmp_path):
    """#504: a measured pool followed by a pool-scoped UNKNOWN still shows its last value (aged) on screen."""
    from peerhub.cli.monitor_view import render_grouped_frame

    db = tmp_path / "core.db"
    CoreStore(db)

    def reading(state, at, value=None, extra=None):
        return SimpleNamespace(
            evidence=SimpleNamespace(state=state, value=value, evidence_ref="probe:cx:app-server",
                                     source_tag="codex_app_server", observed_at=at, captured_at=at),
            extra=extra or {})

    version = packaged_defaults_meta()["observed_versions"]["cx"]
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [reading(EvidenceState.MEASURED, 1500, SimpleNamespace(
        quota_pool_scope="X-7D", remaining_fraction=0.4, window_started_at=0, resets_at=600000))]},  # within 15 minutes
        version_checker=lambda kind: version)
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [reading(
        EvidenceState.UNKNOWN, 2000, extra={"pool_scope": "X-7D", "reason": "usage_partial"})]},
        version_checker=lambda kind: version)
    frame = render_monitor_frame(str(db), ["capacity"], human=True, read_at=2010)
    screen = render_grouped_frame(frame, view="plain", width=120, expand=True)
    assert "40%" in next(line for line in screen.splitlines() if "X-7D" in line)


def _poll(db, *readings):
    version = packaged_defaults_meta()["observed_versions"]["cx"]
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: list(readings)}, version_checker=lambda kind: version)


def _cx(state, at, value=None, extra=None):
    return SimpleNamespace(evidence=SimpleNamespace(state=state, value=value, evidence_ref="probe:cx:app-server",
                                                    source_tag="codex_app_server", observed_at=at, captured_at=at),
                           extra=extra or {})


def _measured(pool, at, fraction):
    return _cx(EvidenceState.MEASURED, at, SimpleNamespace(quota_pool_scope=pool, remaining_fraction=fraction,
                                                           window_started_at=0, resets_at=600000))


def _screen_row(db, pool, read_at):
    from peerhub.cli.monitor_view import render_grouped_frame

    frame = render_monitor_frame(str(db), ["capacity"], human=True, read_at=read_at)
    return next(line for line in render_grouped_frame(frame, view="plain", width=120, expand=True).splitlines()
                if pool in line)


def test_each_inconclusive_pool_keeps_its_measurement_whatever_its_siblings_did(tmp_path):
    db = tmp_path / "core.db"
    CoreStore(db)
    _poll(db, _measured("X-5H", 1500, .4), _measured("X-7D", 1500, .6))
    _poll(db, _cx(EvidenceState.UNKNOWN, 1700, extra={"pool_scope": "X-5H", "reason": "usage_partial"}),
          _measured("X-7D", 1700, .55))  # the sibling is newer in capture order
    assert "40%" in _screen_row(db, "X-5H", 1710)


def test_a_disabled_bucket_never_brings_back_an_older_measurement(tmp_path):
    db = tmp_path / "core.db"
    CoreStore(db)
    _poll(db, _measured("X-7D", 1500, .4))
    _poll(db, _cx(EvidenceState.ABSENT, 1600, extra={"pool_scope": "X-7D", "reason": "disabled by provider: paused"}))
    _poll(db, _cx(EvidenceState.UNKNOWN, 1700, extra={"pool_scope": "X-7D", "reason": "usage_partial"}))
    from peerhub.cli.monitor_view import render_grouped_frame

    def screen(read_at):
        frame = render_monitor_frame(str(db), ["capacity"], human=True, read_at=read_at)
        return render_grouped_frame(frame, view="plain", width=120, expand=True)

    # Within the TTL, the expanded explanation is its only mention.
    assert [line for line in screen(1710).splitlines() if "X-7D" in line] == [
        "cx X-7D disabled by provider: paused",
    ]
    assert not any("X-7D" in line and "40%" in line for line in screen(1600 + 400).splitlines())
