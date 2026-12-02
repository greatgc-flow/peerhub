"""Quota freshness vocabulary shared by the CLI (composition root) and the observation extension.

A neutral, dependency-free core module: the monitor's refresh scheduling and the freshness policy must read ONE number, and
it must stay importable when the first-party extensions are disabled (core-only mode).
"""

from __future__ import annotations

import math
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal

LOW_QUOTA_FRACTION = 0.10  # a pool with this fraction left or less is LOW in the monitor and diag (one source)
QUOTA_TTL_SECONDS = 300  # a quota reading is STALE (gray) at this age; the monitor refreshes before it, see MONITOR_REFRESH_LEAD_SECONDS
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


def format_pace(pace: float) -> str:
    """Signed PACE text in percentage points, to the nearest hundredth but never on the other side of a plan threshold
    than the value itself (-9.996 is `hold`, so it reads -9.99, not -10.00); zero after rounding reads unsigned."""
    exact = pace.exact if isinstance(pace, PaceValue) else Decimal(repr(float(pace)))
    unit = Decimal(1).scaleb(-PACE_DECIMALS)
    shown = exact.quantize(unit, rounding=ROUND_HALF_UP)
    spend, rest = Decimal(repr(PLAN_SPEND_PACE_PT)), Decimal(repr(PLAN_REST_PACE_PT))
    if exact > -spend and shown <= -spend:
        shown = exact.quantize(unit, rounding=ROUND_DOWN)
    elif exact > rest and shown <= rest:
        shown = exact.quantize(unit, rounding=ROUND_UP)
    return f"{shown:+.{PACE_DECIMALS}f}" if shown else f"{0:.{PACE_DECIMALS}f}"


def format_duration(seconds: float, *, extra_unit: bool = False) -> str:
    total_minutes, secs = divmod(math.floor(seconds), 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d{hours:02d}h" + (f"{minutes:02d}m" if extra_unit else "")
    text = f"{hours}h{minutes:02d}m" if hours > 0 else f"{total_minutes}m"
    return text + (f"{secs:02d}s" if extra_unit else "")


def human_duration(seconds: float | None) -> str:
    """Round to minutes from two minutes onward; missing values stay explicit."""
    if seconds is None or seconds < 0:
        return "?"
    whole = int(seconds) if seconds < 120 else int(seconds / 60 + 0.5) * 60
    if whole >= 3600:
        return format_duration(whole)
    minutes, secs = divmod(whole, 60)
    if not minutes:
        return f"{secs}s"
    return f"{minutes}m{secs:02d}s" if secs else f"{minutes}m"
