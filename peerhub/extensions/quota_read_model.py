"""Project quota pool rows for the diagnostic plan and the grouped monitor."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NotRequired, TypedDict, cast

from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX
from peerhub.core.scalars import finite_converted_number, finite_number
from peerhub.extensions.observation_model import ABSENT_FACT_REASONS
from peerhub.extensions.pool_health import (
    PoolHealth, PoolState, Reading, limit_pool_health, measured_pool_state, parent_strictness, pool_health,
)
from peerhub.extensions.quota_windows import quota_reset_is_anchored, scoped_weekly_parents


class PoolReading(TypedDict):
    peer: str
    pool: str
    pool_ref: str
    profiles: tuple[str, ...]
    retired: bool
    reading: Reading
    state: NotRequired[PoolState]


@dataclass(frozen=True)
class PoolRow:
    source: PoolReading
    own_health: PoolHealth
    health: PoolHealth
    parent: PoolReading | None


def project_pool_rows(readings: list[PoolReading], frame_time: float, *,
                      exclude_unavailable: bool = False, require_consumers: bool = True,
                      scoped_statusline: bool = False) -> list[PoolRow]:
    """Project each reading and apply the scoped weekly dependency to its effective facts."""
    healths = [pool_health(row["reading"], None, frame_time) for row in readings]
    descriptors: list[PoolReading] = readings
    if exclude_unavailable:
        descriptors = [{**row, "state": own["state"]} for row, own in zip(readings, healths)]
    health_by_row = {id(row): own for row, own in zip(descriptors, healths)}

    parents = scoped_weekly_parents(descriptors, require_consumers=require_consumers,
                                    strictness=lambda row: parent_strictness(health_by_row[id(row)]))
    result: list[PoolRow] = []
    for row, own in zip(descriptors, healths):
        parent = parents.get(id(row))
        effective = own
        if parent is not None:
            parent_health = health_by_row[id(parent)]
            effective = (_statusline_parent_health(row, own, parent, parent_health) if scoped_statusline else
                         limit_pool_health(own, parent_health, parent["pool_ref"]))
        result.append(PoolRow(row, own, effective, parent))
    return result


def _statusline_parent_health(child: PoolReading, own: PoolHealth, parent: PoolReading,
                              health: PoolHealth) -> PoolHealth:
    child_reading, parent_reading = child["reading"], parent["reading"]
    child_raw, parent_raw = child_reading.get("payload"), parent_reading.get("payload")
    child_payload: Reading = cast(Mapping[str, object], child_raw) if isinstance(child_raw, Mapping) else {}
    parent_payload: Reading = cast(Mapping[str, object], parent_raw) if isinstance(parent_raw, Mapping) else {}
    scope, parent_scope = child_payload.get("account_scope"), parent_payload.get("account_scope")
    reset = health["reset_in_seconds"]
    if (scope or parent_scope) and scope != parent_scope:
        return own
    if not isinstance(scope, str) or not scope.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX) or reset is None:
        return limit_pool_health(own, health, parent["pool_ref"])
    if ((own["stale"] and not quota_reset_is_anchored(child_reading, child_payload))
            or (health["stale"] and not quota_reset_is_anchored(parent_reading, parent_payload))):
        return own
    for reading in (child_reading, parent_reading):
        age = finite_number(reading.get("age_seconds"))
        skew = finite_number(reading.get("skew_seconds"))
        if age is None or age < 0 or (skew is not None and skew > age):
            return own
    remaining, cap = own["remaining_fraction"], health["remaining_fraction"]
    if remaining is None or cap is None or own["state"] == "reset":
        return own
    if reset <= 0:
        child_age = finite_number(child_reading.get("age_seconds"))
        child_skew = finite_number(child_reading.get("skew_seconds")) or 0
        if cap < remaining and child_age is not None and child_age - child_skew >= -reset:
            return {**own, "state": "reset", "left_pct": None, "remaining_fraction": None,
                    "reset_in_seconds": reset}
        return own
    return limit_pool_health(own, health, parent["pool_ref"], allow_stale=True)


def monitor_reading(item: Reading, read_at: float, elapsed: float) -> Reading:
    """Adapt a monitor observation and advance its age for a redraw."""
    measurements: Reading = {}
    for key in ("last_measurements", "measurements", "payload"):
        candidate = item.get(key)
        if isinstance(candidate, Mapping) and candidate:
            measurements = cast(Mapping[str, object], candidate)
            break
    age = finite_converted_number(item.get("age_seconds"))
    return {**item, "resource_pool_ref": item.get("pool_ref"), "read_at": read_at,
            "age_seconds": None if age is None else max(0, age + elapsed),
            "payload": {**measurements, "reason": item.get("reason", measurements.get("reason"))}}


LastKnown = dict[str, tuple[float, float | None]]  # observation_id -> (validated fraction, resets_at) of a STALE row


def pool_states(observations: list[dict[str, Any]], last_known: LastKnown | None = None,
                now: float | None = None, samples: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Display state of every quota pool row and its unrounded percent left. A fresh (MEASURED) row is out, low, fast, ok or
    reset; a STALE row with a last-known fraction is `aged` (never out, low or fast, so a3 stays fresh-only), or `reset` once
    its resets_at passed; anything else is `?`. `fresh` marks a MEASURED row with a valid fraction; `na` marks a window the
    provider says it does not have or has disabled (ABSENT with one of ABSENT_FACT_REASONS, also when aged).

    `shown` is what the POOLS table shows (precedence n/a ? reset out low fast aged ok): `state` for a fresh row; for a STALE
    row aged at 0, low above 0 through `LOW_QUOTA_FRACTION`, fast on a threat projection, else aged. `fast` needs two projection
    samples, as in the human pool rows: the item's `projection_samples`, else `samples[observation_id]`, else 0."""
    pools: list[dict[str, Any]] = []
    for item in observations:
        if item.get("kind") != "quota" or item.get("pool_ref") is None:
            continue
        pool = str(item.get("pool_ref")).split(":")[-1]
        evidence = item.get("state")
        if evidence == "STALE" and item.get("stored_state", "MEASURED") != "MEASURED":
            evidence = item.get("stored_state")  # an aged ABSENT or failed reading is not a stale measurement
        raw_m: object = item.get("measurements")
        measured = cast(dict[str, Any], raw_m) if isinstance(raw_m, dict) else {}
        remaining = finite_number(measured.get("remaining_fraction"), overflow_is_missing=True) if evidence == "MEASURED" else None
        if remaining is not None and not 0 <= remaining <= 1:
            remaining = None
        fresh = remaining is not None
        raw_p: object = item.get("projection")
        projection = cast(dict[str, Any], raw_p) if isinstance(raw_p, dict) else {}
        reset_in = finite_number(item.get("reset_in_seconds"), overflow_is_missing=True)
        count = finite_number(item.get("projection_samples"), overflow_is_missing=True)
        if count is None:
            count = finite_number((samples or {}).get(str(item.get("observation_id"))), overflow_is_missing=True)
        known = (last_known or {}).get(str(item.get("observation_id"))) if evidence == "STALE" else None
        if known is not None:
            remaining, resets_at = known
            passed = resets_at is not None and now is not None and resets_at <= now
            state, remaining = ("reset", None) if passed else ("aged", remaining)
            shown = state if remaining is None else measured_pool_state(
                remaining, stale=True, forecast=projection.get("state"), samples=count or 0)
        elif remaining is None:
            state = shown = "?"
        elif reset_in is not None and reset_in <= 0:
            state, remaining = "reset", None
            shown = state
        else:
            state = shown = measured_pool_state(
                remaining, stale=False, forecast=projection.get("state"), samples=count or 0)
        pools.append({"pool": f"{item.get('peer_id')} {pool}", "left_pct": None if remaining is None else remaining * 100,
                      "state": state, "shown": shown, "window": pool.rpartition("-")[2] if "-" in pool else "?",
                      "evidence": evidence, "fresh": fresh,
                      "na": evidence == "ABSENT" and str(item.get("reason") or "").startswith(ABSENT_FACT_REASONS)})
    return pools
