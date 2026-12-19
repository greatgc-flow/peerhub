"""An unused agy pool (reset_time 1970-01-01, or no reset_time on agy 1.6.1) has no running window: it must not fail the probe."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_probes.agy import _agy_report_is_clean  # pyright: ignore[reportPrivateUsage]
from tests.communication.observation.test_agy_disabled_bucket import OBSERVED, by_pool, poll, usage

pytestmark = [pytest.mark.unit]

EPOCH = "1970-01-01T00:00:00Z"


def test_unused_pool_with_epoch_reset_reads_as_a_full_window_starting_now(monkeypatch, tmp_path):
    text = usage({"id": "3p-5h", "remaining_fraction": 1, "reset_time": EPOCH}, five_h_ok=False)
    text = text.replace('"remaining_fraction": 0.0, "reset_time": "2026-10-05T04:24:42Z"',
                        f'"remaining_fraction": 1, "reset_time": "{EPOCH}"')
    pools = by_pool(poll(monkeypatch, tmp_path, text))
    assert all(pools[pool].evidence.state == EvidenceState.MEASURED for pool in ("G-7D", "G-5H", "3P-7D", "3P-5H"))
    for pool, hours in (("3P-5H", 5), ("3P-7D", 168)):
        value = pools[pool].evidence.value
        assert value.remaining_fraction == 1.0
        assert (value.window_started_at, value.resets_at) == (OBSERVED, OBSERVED + hours * 3600)
    assert pools["G-7D"].evidence.value.remaining_fraction == 0.5


def test_a_used_pool_with_epoch_reset_is_malformed_without_dropping_the_others(monkeypatch, tmp_path):
    text = usage({"id": "3p-5h", "remaining_fraction": 0.4, "reset_time": EPOCH}, five_h_ok=False)
    pools = by_pool(poll(monkeypatch, tmp_path, text))
    assert "3P-5H" not in pools  # malformed: no reading and no ABSENT inference
    assert pools["G-7D"].evidence.state == EvidenceState.MEASURED
    assert pools["3P-7D"].evidence.state == EvidenceState.MEASURED


# #1201: agy 1.6.1 `/usage` live payload (2026-12-19 08:35Z) one minute after a used 3P-5H window lapsed. The bucket
# reports `remaining_fraction: 1` and no `reset_time` member; every capture without this rule was incomplete.
LAPSED = Path(__file__).parents[1] / "fixtures" / "telemetry" / "agy-usage-lapsed-5h-1.6.1.json"


def _lapsed(**bucket):
    payload = json.loads(LAPSED.read_text(encoding="utf-8"))
    five_h = payload["command"]["data"]["groups"][1]["buckets"][1]
    assert five_h["id"] == "3p-5h" and "reset_time" not in five_h
    five_h.update(bucket)
    return json.dumps(payload)


def test_live_lapsed_window_without_reset_reads_as_a_full_window_and_completes_the_capture(monkeypatch, tmp_path):
    text = LAPSED.read_text(encoding="utf-8")
    assert _agy_report_is_clean(text)
    rows = poll(monkeypatch, tmp_path, text)
    pools = by_pool(rows)
    lapsed = pools["3P-5H"].evidence.value
    assert pools["3P-5H"].evidence.state == EvidenceState.MEASURED
    assert (lapsed.remaining_fraction, lapsed.window_started_at, lapsed.resets_at) == (1.0, OBSERVED, OBSERVED + 5 * 3600)
    assert pools["3P-7D"].evidence.value.remaining_fraction == pytest.approx(0.3755948543548584)
    assert all(r.extra["capture_complete"] is True for r in rows if r.evidence.state == EvidenceState.MEASURED)
    assert pools["A-7D"].evidence.state == EvidenceState.ABSENT  # a complete report again infers the unreported pool


@pytest.mark.parametrize("bucket", [{"reset_time": None}, {"remaining_fraction": 1.0}], ids=["null-reset", "float-one"])
def test_full_bucket_with_null_or_missing_reset_is_idle(monkeypatch, tmp_path, bucket):
    pools = by_pool(poll(monkeypatch, tmp_path, _lapsed(**bucket)))
    assert pools["3P-5H"].evidence.value.window_started_at == OBSERVED


@pytest.mark.parametrize("bucket", [{"remaining_fraction": 0.4}, {"remaining_fraction": 0.0}, {"reset_time": ""},
                                    {"reset_in_seconds": -5}], ids=["partial", "empty", "blank-reset", "relative-reset"])
def test_a_bucket_without_a_usable_reset_is_not_read_as_idle(monkeypatch, tmp_path, bucket):
    """Fail closed: only a full fraction without any reset means no running window."""
    text = _lapsed(**bucket)
    rows = poll(monkeypatch, tmp_path, text)
    pools = by_pool(rows)
    assert "3P-5H" not in pools  # no reading, and no ABSENT inference
    assert all(r.extra["capture_complete"] is False for r in rows if r.evidence.state == EvidenceState.MEASURED)


def test_statusline_fallback_still_needs_a_reset(tmp_path):
    """The idle-without-reset reading is /usage evidence only: a statusline bucket without a reset gives no reading."""
    import os

    from peerhub.extensions.quota_probes import poll_agy_usage
    from tests.communication.observation.test_quota_probes import DummyIdSource

    log = tmp_path / "statusline.json"
    log.write_text(json.dumps({"quota": {"3p-5h": {"remaining_fraction": 1},
                                         "3p-weekly": {"remaining_fraction": .5, "reset_time": "2026-10-05T04:24:42Z"}}}),
                   encoding="utf-8")
    os.utime(log, (OBSERVED, OBSERVED))
    pools = by_pool(poll_agy_usage(DummyIdSource(), "ag", "standard", clock=lambda: OBSERVED, log_path=log))
    assert "3P-5H" not in pools and pools["3P-7D"].evidence.state == EvidenceState.MEASURED
