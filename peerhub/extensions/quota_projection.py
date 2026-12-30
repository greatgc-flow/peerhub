"""Pure quota policy and conditional window-average projection; no I/O or clock reads."""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Context, Decimal
from typing import Literal, TypeGuard, TypedDict, cast

from peerhub.core.quota_policy import PaceValue as PaceValue

ProjectionState = Literal["unknown", "stale", "expired", "exhausted", "insufficient", "on_pace", "threat"]
LONG_WINDOW_SECONDS = 86400.0
MIN_ELAPSED_SHORT = 0.10
MIN_ELAPSED_LONG = 0.20
MIN_EARLY_USED_FRACTION = 0.25
MIN_USED_FRACTION = 0.05
THREAT_PROJECTED_PERCENT = 105.0


class ExhaustionProjection(TypedDict):
    pace_pt: float | None
    projected_at_reset: float | None
    state: ProjectionState
    exhaustion_at: float | None
    measured_at: float | None
    anchor_basis: str | None
    reason: str | None


SCOPED_PARENTS = {"F-7D": "C-7D"}  # cc: the Fable weekly window is also limited by the all-models weekly window (#394)


def scoped_parent_ref(pool_ref: str) -> str | None:
    """The pool a scoped weekly window depends on (`quota:cc:F-7D` -> `quota:cc:C-7D`), or None."""
    head, sep, name = pool_ref.rpartition(":")
    parent = SCOPED_PARENTS.get(name)
    return None if parent is None else head + sep + parent


def limit_by_parent(left: float | None, reset: float | None, parent_left: float | None, parent_reset: float | None
                    ) -> tuple[float | None, float | None, bool]:
    """(effective left, effective reset, limited): left = min(own, parent); when the parent has less left the reset is
    the nearer of the two, otherwise the window's own values stay. Every value is of fresh evidence; the caller decides."""
    if left is None or parent_left is None or parent_left >= left:
        return left, reset, False
    resets = [value for value in (reset, parent_reset) if value is not None]
    return parent_left, min(resets) if resets else None, True


def _is_finite_num(val: object) -> TypeGuard[int | float]:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    try:
        return math.isfinite(val)
    except OverflowError:
        return False


class PaceSince(TypedDict):
    at: float
    remaining_fraction: float


def parse_pace_since(value: object) -> PaceSince | None:
    if isinstance(value, Mapping):
        fields = cast(Mapping[str, object], value)
        at, remaining = fields.get("at"), fields.get("remaining_fraction")
        if _is_finite_num(at) and _is_finite_num(remaining) and 0 < remaining <= 1:
            return {"at": at, "remaining_fraction": remaining}
    return None


def projection_baseline(value: object, start: object, measured: object, reset: object) -> PaceSince | None:
    baseline = parse_pace_since(value)
    if (baseline is not None and _is_finite_num(start) and _is_finite_num(measured) and _is_finite_num(reset)
            and start <= min(baseline["at"], measured) and measured < reset and baseline["at"] - measured < 60):
        return baseline
    return None


_EXACT = Context(prec=80)  # wide enough that subtracting two repr-exact floats loses nothing


def _exact(value: float | int) -> Decimal:
    """The decimal a float prints as (its shortest round-trip form), so 0.7 is 7/10, not 0.6999999999999999556."""
    return Decimal(repr(float(value)))


def quota_used_fraction(remaining: object) -> int | float | None:
    """`1 - remaining` without binary float noise: 0.7 left is exactly 0.3 used, not 0.30000000000000004."""
    if not isinstance(remaining, (int, float)) or isinstance(remaining, bool):
        return None
    return float(_EXACT.subtract(Decimal(1), _exact(remaining)))


def exact_difference(left: float, right: float) -> float:
    """`left - right` on the printed decimals of both, for percentage-point gaps shown beside exact PACE values."""
    return float(_EXACT.subtract(_exact(left), _exact(right)))


def exact_used_share(used_fraction: float, remaining_fraction: object = None) -> Decimal:
    """The used share as an exact decimal: `1 - remaining` of the stored reserve when it is a usable fraction (so a
    reserve of 0.19999999999999998 is 0.80000000000000002 used, not the float 0.8), else the printed used fraction."""
    if _is_finite_num(remaining_fraction) and 0 <= remaining_fraction <= 1:
        return _EXACT.subtract(Decimal(1), _exact(remaining_fraction))
    return _exact(used_fraction)


def exact_pace(used: Decimal, window_start: float, measured_at: float, reset_at: float) -> Decimal:
    """PACE in percentage points = 100 * (used - elapsed/duration) on the printed decimals of its inputs, so a value
    exactly on a plan threshold (70% left at 40% elapsed = -10) is not moved across it by float rounding."""
    elapsed = _EXACT.subtract(_exact(measured_at), _exact(window_start))
    duration = _EXACT.subtract(_exact(reset_at), _exact(window_start))
    share = _EXACT.divide(elapsed, duration)
    return _EXACT.multiply(Decimal(100), _EXACT.subtract(used, share))


def exact_pace_pt(used_fraction: float, window_start: float, measured_at: float, reset_at: float) -> float:
    """`exact_pace` of a float used fraction, as a float for JSON and display."""
    return float(exact_pace(_exact(used_fraction), window_start, measured_at, reset_at))


def project_quota_payload(payload: Mapping[str, object], used_fraction: float | int | None, measured_at: float | None,
                          read_at: float, *, evidence_state: object) -> ExhaustionProjection:
    """Project a window from its raw anchors and evaluated evidence."""
    return project_exhaustion(
        used_fraction, payload.get("window_started_at"), measured_at, payload.get("resets_at"), read_at,
        evidence_state=evidence_state, anchor_basis=payload.get("anchor_basis"),
        remaining_fraction=payload.get("remaining_fraction"),
        pace_since=payload.get("pace_since"),
    )


def observation_measured_at(item: Mapping[str, object]) -> float | None:
    """The projection timestamp, including a synthetic sample in a plan replay."""
    from peerhub.extensions.observation_model import instant_us

    replay_at = item.get("_plan_measured_at")
    if _is_finite_num(replay_at):
        return float(replay_at)
    try:
        return instant_us(str(item["observed_at"])) / 1_000_000 if item.get("observed_at") else None
    except (ValueError, OverflowError):
        return None


def observation_projection(item: Mapping[str, object], now: float) -> ExhaustionProjection:
    """Project a reading that carries its measurement timestamp and raw payload."""
    payload = cast("Mapping[str, object]", item["payload"])
    return project_quota_payload(payload, quota_used_fraction(payload.get("remaining_fraction")),
                                 observation_measured_at(item), now, evidence_state=item["state"])


def project_exhaustion(
    used_fraction: object,
    window_start: object,
    measured_at: object,
    resets_at: object,
    now: float | int | None,
    *,
    evidence_state: object = "MEASURED",
    anchor_basis: object = None,
    remaining_fraction: object = None,
    pace_since: object = None,
) -> ExhaustionProjection:
    """Derive one projection at a frame timestamp from evaluated evidence.

    Callers supply read-time freshness (MEASURED/STALE/etc.), never stored state.
    Anchor consistency is derived here; inferred anchors remain conditional,
    without asserting validated provider window semantics. Fresh measured
    exhaustion precedes support/anchor gates because it is observed, not forecast.
    Supported ETAs are conditional window averages, not demonstrated accuracy.
    """
    result: ExhaustionProjection = {
        "pace_pt": None, "projected_at_reset": None, "state": "unknown",
        "exhaustion_at": None,
        "measured_at": float(measured_at) if _is_finite_num(measured_at) else None,
        "anchor_basis": anchor_basis if isinstance(anchor_basis, str) and anchor_basis.strip() else None,
        "reason": None,
    }

    def suppress(state: ProjectionState, reason: str) -> ExhaustionProjection:
        result["state"], result["reason"] = state, reason
        return result

    if not _is_finite_num(now) or not _is_finite_num(measured_at):
        return suppress("unknown", "frame and measurement timestamps must be finite numbers")
    frame, meas = float(now), float(measured_at)
    if meas > frame:
        return suppress("unknown", "measurement timestamp is after the frame timestamp")
    no_usage = evidence_state == "MEASURED" and _is_finite_num(used_fraction) and used_fraction == 0
    if not no_usage and _is_finite_num(window_start) and window_start > meas:
        return suppress("unknown", "window start is after the measurement timestamp")
    if _is_finite_num(resets_at) and meas >= resets_at:
        return suppress("unknown", "measurement must precede reset")
    expired = _is_finite_num(resets_at) and frame >= resets_at
    if evidence_state not in ("MEASURED", "STALE"):
        if expired:
            return suppress("expired", "quota window has reset")
        return suppress("unknown", "fresh measured evidence is required")
    if not _is_finite_num(used_fraction) or not 0.0 <= used_fraction <= 1.0:
        if expired:
            return suppress("expired", "quota window has reset")
        return suppress("unknown", "used_fraction must be a finite number in [0, 1]")
    u = float(used_fraction)
    if any(v is not None and not _is_finite_num(v) for v in (window_start, resets_at)):
        return suppress("unknown", "provided window anchors must be finite numbers")
    consistent = False
    refill = None
    if _is_finite_num(window_start) and _is_finite_num(resets_at):
        start, reset = float(window_start), float(resets_at)
        if no_usage and start > meas:
            # An unused window has not started; a provider clock a few seconds ahead of ours (agy reports
            # reset = its now + window) must not hide PACE. Not started = nothing elapsed = even burn.
            start = meas
        duration, elapsed = reset - start, meas - start
        consistent = math.isfinite(duration) and math.isfinite(elapsed) and duration > 0 and start <= meas < reset
        if consistent:
            result["anchor_basis"] = result["anchor_basis"] or "reset_minus_duration_inferred"
            used = exact_used_share(u, remaining_fraction)
            baseline = projection_baseline(pace_since, window_start, meas, reset)
            if baseline is None:
                result["pace_pt"] = PaceValue(exact_pace(used, start, meas, reset))
            else:
                refill_at = min(baseline["at"], meas)
                budget = _exact(baseline["remaining_fraction"])
                burn = _EXACT.subtract(used, _EXACT.subtract(Decimal(1), budget))
                refill = (refill_at, budget, burn)
                elapsed_share = _EXACT.divide(_EXACT.subtract(_exact(meas), _exact(refill_at)),
                                              _EXACT.subtract(_exact(reset), _exact(refill_at)))
                result["pace_pt"] = PaceValue(_EXACT.multiply(Decimal(100),
                    _EXACT.subtract(burn, _EXACT.multiply(budget, elapsed_share))))
    if expired:
        return suppress("expired", "quota window has reset")
    if evidence_state == "STALE":
        return suppress("stale", "measurement is stale at the frame timestamp")
    if evidence_state != "MEASURED":
        return suppress("unknown", "fresh measured evidence is required")
    if u == 0.0 and refill is None:
        return suppress("insufficient", "no usage yet")
    # Subtracting a small positive reserve from 1 can produce an apparent 100% used.
    exhausted = remaining_fraction == 0 if _is_finite_num(remaining_fraction) else u == 1.0
    if exhausted:
        result.update(state="exhausted", exhaustion_at=meas)
        return result
    if not _is_finite_num(window_start) or not _is_finite_num(resets_at):
        return suppress("unknown", "window anchors must be finite numbers")
    start, reset = float(window_start), float(resets_at)
    duration, elapsed = reset - start, meas - start
    if not consistent:
        return suppress("unknown", "window ordering must satisfy start <= measurement < reset")
    long_window = duration >= LONG_WINDOW_SECONDS
    if refill is not None:
        refill_at, budget, burn = refill
        duration, elapsed = reset - refill_at, meas - refill_at
        if burn <= 0:
            return suppress("insufficient", "no usage since the refill")
        u = float(_EXACT.divide(burn, budget))
    e = elapsed / duration
    if e == 0.0:
        return suppress("insufficient", "no elapsed time yet")
    minimum_elapsed = MIN_ELAPSED_LONG if long_window else MIN_ELAPSED_SHORT
    early_burn = long_window and u >= MIN_EARLY_USED_FRACTION
    # Compare in seconds: division can put an exact 10% boundary one ULP below it.
    if u < MIN_USED_FRACTION or (elapsed < minimum_elapsed * duration and not early_burn):
        elapsed_support = f">={minimum_elapsed:.0%} elapsed"
        if long_window:
            elapsed_support = f"({elapsed_support} or >={MIN_EARLY_USED_FRACTION * 100:g} percentage points used)"
        return suppress("insufficient", f"not enough data: requires {elapsed_support} and "
                        f">={MIN_USED_FRACTION * 100:g} percentage points used")
    pace, projected = result["pace_pt"] or 0.0, 100.0 * u / e
    if refill is None:
        exhaustion = start + elapsed / u
    else:
        _, budget, burn = refill
        exhaustion = meas + float(_EXACT.subtract(budget, burn)) * elapsed / float(burn)
    if not all(math.isfinite(v) for v in (pace, projected, exhaustion)):
        return suppress("unknown", "projection is not finite")
    result.update(pace_pt=pace, projected_at_reset=projected,
                  state="threat" if projected >= THREAT_PROJECTED_PERCENT else "on_pace", exhaustion_at=exhaustion)
    return result
