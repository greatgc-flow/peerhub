"""Quota freshness vocabulary shared by the CLI (composition root) and the observation extension.

A neutral, dependency-free core module: the monitor's refresh scheduling and the freshness policy must read ONE number, and
it must stay importable when the first-party extensions are disabled (core-only mode).
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal

from .text import format_duration as format_duration, human_duration as human_duration

LOW_QUOTA_FRACTION = 0.10  # a pool with this fraction left or less is LOW in the monitor and diag (one source)
QUOTA_TTL_SECONDS = 300  # a quota reading is STALE (gray) at this age; the monitor refreshes before it, see MONITOR_REFRESH_LEAD_SECONDS
CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS = 120  # Allow startup and the transcript scan within one deadline.
QUOTA_PROBE_DEFAULT_TIMEOUT_SECONDS = 15
MONITOR_REFRESH_LEAD_SECONDS = 90
MONITOR_QUOTA_MAX_AGE_SECONDS = QUOTA_TTL_SECONDS - MONITOR_REFRESH_LEAD_SECONDS
# Allow the full usage read plus startup, publication and a UI tick before expiry.
CLAUDE_REFRESH_LEAD_SECONDS = CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS + 10
CLAUDE_QUOTA_MAX_AGE_SECONDS = QUOTA_TTL_SECONDS - CLAUDE_REFRESH_LEAD_SECONDS
assert 0 < MONITOR_REFRESH_LEAD_SECONDS < CLAUDE_REFRESH_LEAD_SECONDS < QUOTA_TTL_SECONDS
QUOTA_PROBE_TIMEOUT_HELP = (f"Probe timeout in seconds (default {CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS} for Claude, "
                            f"{QUOTA_PROBE_DEFAULT_TIMEOUT_SECONDS} for other providers)")
PLAN_SPEND_PACE_PT = 10.0  # spend at or below the negative threshold
PLAN_REST_PACE_PT = 20.0  # rest strictly above the positive threshold
PLAN_MIN_CLASS_SAMPLES = 5  # finished asks of one class before displaying its usable rate
QUOTA_PERCENT_DECIMALS = 2  # displayed reserve precision, never used for calculations
WHOLE_PERCENT_STEP = 0.01  # provider resolution expressed as a fraction
PACE_DECIMALS = 2  # displayed PACE digits: one step is ~10 min of a 7-day window (one digit was ~1h41m)


class PaceValue(float):
    """A PACE (percentage points) that keeps its exact decimal. JSON sees the float; every decision and every display
    (plan action, PACE band, `format_pace`) reads `.exact`, so a value one step inside a threshold is never moved across
    it, and what is printed never contradicts what was decided."""

    exact: Decimal

    def __new__(cls, exact: Decimal) -> PaceValue:
        value = super().__new__(cls, exact)
        value.exact = exact
        return value


def format_left_percent(fraction: float) -> str:
    """Compact display only: preserve a positive reserve below the last visible place."""
    if fraction == 0:
        return "0%"
    percent = fraction * 100
    step = 10 ** -QUOTA_PERCENT_DECIMALS
    if 0 < percent < step:
        return f"<{step:.{QUOTA_PERCENT_DECIMALS}f}%"
    return f"{percent:.{QUOTA_PERCENT_DECIMALS}f}".rstrip("0").rstrip(".") + "%"


def format_pace(pace: float, *, precision: int = PACE_DECIMALS) -> str:
    """Round pace in percentage points while preserving its side of each plan threshold."""
    exact = pace.exact if isinstance(pace, PaceValue) else Decimal(repr(float(pace)))
    unit = Decimal(1).scaleb(-precision)
    shown = exact.quantize(unit, rounding=ROUND_HALF_UP)
    spend, rest = Decimal(repr(PLAN_SPEND_PACE_PT)), Decimal(repr(PLAN_REST_PACE_PT))
    if exact > -spend and shown <= -spend:
        shown = exact.quantize(unit, rounding=ROUND_DOWN)
    elif exact > rest and shown <= rest:
        shown = exact.quantize(unit, rounding=ROUND_UP)
    return f"{shown:+.{precision}f}" if shown else f"{0:.{precision}f}"
