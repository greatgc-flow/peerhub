"""Read-time quota refill derivation and projection (#1368)."""

import json
import sqlite3
from contextlib import closing
from itertools import permutations

import pytest

from peerhub.extensions.observation_model import epoch_to_iso
from peerhub.extensions.pool_health import pool_health
from peerhub.extensions.quota_projection import project_exhaustion
from tests.communication.diag.test_monitor_capacity_projection_contract import _pool, _row
from tests.communication.harness.observation import ObservationHarness

pytestmark = [pytest.mark.unit, pytest.mark.observation]

S, R, T, AT = 1900000000, 1900500000, 1900200000, 1900224000  # invented window and refill
PEER, POOL, SOURCE = "cx", "quota:cx:R-7D", "fixture-quota-probe"
BASELINE = {"at": T, "remaining_fraction": 1.0}
PACE = 100 * (0.12 - (AT - T) / (R - T))
INSERT = ("INSERT INTO observations (observation_id, subject_ref, resource_pool_ref, kind, source, state, "
          "payload_json, observed_at, captured_at, effective_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")


def reading(at, left, *, source=SOURCE, scope=None, reset=R, state="MEASURED"):
    payload = ({"remaining_fraction": left, "window_started_at": S, "resets_at": reset}
               if left is not None else {"condition": "fixture_probe_failed"})
    if scope is not None:
        payload["account_scope"] = scope
    return (f"{at}/{left}/{source}/{scope}/{reset}", PEER, POOL, "quota", source, state,
            json.dumps(payload), epoch_to_iso(at), epoch_to_iso(at), at * 1_000_000)


@pytest.fixture
def refill_store(tmp_path):
    h = ObservationHarness(tmp_path / "workspace")
    h.register_pool(_pool(POOL))
    return h


def seed(h, *rows):
    with closing(sqlite3.connect(h.db_path)) as conn, conn:
        conn.executemany(INSERT, rows)


def test_refill_is_invariant_under_all_insert_orders(refill_store):
    from peerhub.extensions.quota_refill import quota_refill_sql

    rows = (
        reading(T - 20, .07), reading(T - 10, .05), reading(T, 1.0, scope=""), reading(AT, .44),
        reading(T + 10, .45), reading(T + 10, .95), reading(AT - 10, .98, source="other-probe"),
        reading(AT - 9, .97, scope="a" * 64), reading(AT - 8, .99, reset=R + 61),
    )
    query = f"SELECT {quota_refill_sql('q')} FROM observations q WHERE q.observation_id = ?"
    # Every order of seven rows (the other two before or after them), each on an identical store state.
    with closing(sqlite3.connect(refill_store.db_path)) as conn:
        conn.execute("SAVEPOINT permutation")
        for index, order in enumerate(permutations(rows[:7])):
            conn.executemany(INSERT, order + rows[7:] if index % 2 else rows[7:] + order)
            (result,) = conn.execute(query, (rows[3][0],)).fetchone()
            assert result is not None and json.loads(result) == [epoch_to_iso(T), 1.0]
            conn.execute("ROLLBACK TO permutation")


@pytest.mark.parametrize(("baseline", "at", "left", "pace", "forecast"), [
    pytest.param(1., AT, .88, PACE, "insufficient", id="pace"),
    pytest.param(1., AT, .64, PACE + 24, "threat", id="threat"),
    pytest.param(1., T, 1., 0., "insufficient", id="just-refilled"),
    pytest.param(.5, AT, .52, 100 * (-.02 - .5 * (AT - T) / (R - T)), "insufficient", id="signed-burn"),
    pytest.param(.5, T + 60_000, .30, 100 * (.20 - .5 * 60_000 / (R - T)), "threat", id="partial-refill"),
])
def test_projection_from_refill(baseline, at, left, pace, forecast):
    payload = {"window_started_at": S, "resets_at": R, "remaining_fraction": left,
               "pace_since": {"at": T, "remaining_fraction": baseline}}
    health = pool_health({"payload": payload, "state": "MEASURED", "observed_at": epoch_to_iso(at)}, None, at)
    assert health["pace_pt"] == pytest.approx(pace)
    assert health["forecast"] == forecast
    assert health["even_left_pct"] == pytest.approx(100 * left + pace)
    if left == .64:
        assert health["exhaust_in_seconds"] == pytest.approx(42666.667, abs=.5)
        assert health["exhaust_margin_seconds"] == pytest.approx(-233333.333, abs=.5)


@pytest.mark.parametrize(("earlier", "later"), [
    pytest.param(reading(T - 10, .40), reading(T, .42), id="two-points"),
    pytest.param(reading(T - 10, .41), reading(T, .44), id="exactly-three-points"),
    pytest.param(reading(T - 10, .01, source="other-probe"), reading(T, 1.), id="other-source"),
    pytest.param(reading(T - 10, .01, scope="a" * 64), reading(T, 1.), id="other-scope"),
    pytest.param(reading(T - 10, .01, reset=R + 61), reading(T, 1.), id="other-reset"),
    pytest.param(reading(S - 1, .01), reading(T, 1.), id="before-window-start"),
    pytest.param(reading(T - 10, .95), reading(T, .9), id="steady-burn"),
])
def test_without_refill_capacity_keeps_the_original_projection(refill_store, earlier, later):
    seed(refill_store, earlier, later, reading(AT, .35))
    row = _row(refill_store, read_at=AT, pool=POOL)
    assert "pace_since" not in row["measurements"]
    assert row["projection"] == project_exhaustion(.65, S, AT, R, AT, remaining_fraction=.35)
