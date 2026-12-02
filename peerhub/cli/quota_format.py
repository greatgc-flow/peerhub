"""Quota bars, durations, and percent cells for CLI views."""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone, tzinfo
from typing import TYPE_CHECKING

from peerhub.core.quota_policy import format_left_percent as format_left_percent, format_pace
from peerhub.core.text import format_duration as format_duration, human_duration as human_duration, strip_terminal_controls

if TYPE_CHECKING:
    from peerhub.extensions.pool_health import PoolHealth


BAR_CELLS = 8
EIGHTHS = "▏▎▍▌▋▊▉"  # the filled edge of a parent bar in unicode, one eighth of a cell per step
BAR_GLYPHS = {
    True: {"full": "█", "empty": "░", "cfull": "▬", "cempty": "╌", "none": "─"},
    False: {"full": "#", "empty": ".", "cfull": "=", "cempty": "-", "none": "-"},
}


def quota_fact_stamp(value: object, tz: tzinfo | None = timezone.utc, *, full_date: bool = False) -> str | None:
    from peerhub.extensions.observation_model import valid_epoch_seconds  # lazy: this module loads with extensions disabled

    if not isinstance(value, (int, float)) or not valid_epoch_seconds(value):
        return None
    try:
        stamp = datetime.fromtimestamp(value, tz) if tz is not None else datetime.fromtimestamp(value).astimezone()
    except (ValueError, OverflowError, OSError):
        return None
    day = "%Y-%m-%d" if full_date else "%m-%d"
    zone = stamp.strftime("%z")
    clock = stamp.strftime("%H:%M:%S")
    if stamp.microsecond:
        clock += f".{stamp.microsecond:06d}".rstrip("0")
    return f"{stamp.strftime(day)} {clock}{'Z' if zone == '+0000' else zone}"


def format_reset_credits(peer: object, count: object, expiry: object, state: object) -> str:
    from peerhub.extensions.quota_restarts import available_credit_count

    prefix = f"{strip_terminal_controls(peer or '?')} reset credits: "
    available = available_credit_count(count) if state == "MEASURED" else None
    if available is None:
        return prefix + "unknown"
    line = f"{prefix}{available} available"
    if available:
        line += f" (nearest expiry {quota_fact_stamp(expiry, full_date=True) or 'unknown'})"
    return line


def early_restart_lines(events: Iterable[Mapping[str, object]], now: float, tz: tzinfo | None = timezone.utc) -> list[str]:
    from peerhub.extensions.observation_model import valid_epoch_seconds
    from peerhub.extensions.quota_restarts import visible_early_restart

    lines: list[str] = []
    for event in events:
        start = event.get("restarted_at")
        if not isinstance(start, (int, float)) or not valid_epoch_seconds(start) or not visible_early_restart(start, now):
            continue
        restarted = quota_fact_stamp(start, tz)
        next_reset = quota_fact_stamp(event.get("next_resets_at"), tz)
        if restarted is None or next_reset is None:
            continue
        before, after = event.get("credit_count_before"), event.get("credit_count_after")
        if event.get("cause") == "credit_used":
            cause = "credit used"
        elif before == after == 0:
            cause = "zero available in both captures"
        elif isinstance(before, int) and isinstance(after, int):
            cause = "count fell, no redemption seen" if after < before else "no credit drop"
        else:
            cause = "cause unknown"
        peer, pool = strip_terminal_controls(event.get("peer") or "?"), strip_terminal_controls(event.get("pool") or "?")
        lines.append(f"{peer} {pool} restarted early {restarted} ({cause}); next reset {next_reset}")
    return lines


def _bar_body(fraction: float, cells: int, full: str, empty: str) -> str:
    filled = int(fraction * cells + 0.5)
    return full * filled + empty * (cells - filled)


def fraction_bar(used: float | None, cells: int, unicode: bool) -> str:
    if used is None:
        return "?" * cells
    glyphs = BAR_GLYPHS[unicode]
    return _bar_body(min(1.0, max(0.0, used)), cells, glyphs["full"], glyphs["empty"])


def quota_bar(remaining: float | None, cells: int = BAR_CELLS, unicode: bool = True,
              even_burn: float | None = None, *, child: bool = False, fine: bool = False) -> str:
    """Draw remaining quota with an even-burn tick, including on the filled edge.

    `fine` (unicode parent rows) draws the filled edge in eighths of a cell; the tick wins a collision with it.
    """
    glyphs = BAR_GLYPHS[unicode]
    if remaining is None or not 0 <= remaining <= 1:
        return f"[{glyphs['none'] * cells}]"
    full, empty = (glyphs["cfull"], glyphs["cempty"]) if child else (glyphs["full"], glyphs["empty"])
    if fine and unicode and not child:
        whole, part = divmod(int(remaining * cells * 8 + 0.5), 8)
        body = list(full * whole + (EIGHTHS[part - 1] if part and whole < cells else "") + empty * cells)[:cells]
    else:
        body = list(_bar_body(remaining, cells, full, empty))
    if remaining > 0 and cells > 0 and body[0] == empty:
        body[0] = full if child else ("▏" if unicode else ":")
    if even_burn is not None and cells > 0:
        tick = min(cells - 1, max(0, int(even_burn * cells)))
        body[tick] = "|"
    return f"[{''.join(body)}]"


def forecast_duration(seconds: float) -> str:
    """Round forecasts to minute precision."""
    return human_duration(seconds) if seconds >= 120 else f"{int(seconds / 60 + 0.5)}m"


def missing_pool_fact(unicode: bool = True) -> str:
    return "—" if unicode else "?"


def format_pool_pace(pace: float | None, *, unicode: bool = True) -> str:
    if pace is None:
        return missing_pool_fact(unicode)
    return format_pace(pace)


def account_qualifiers(rows: Iterable[tuple[str, str, str]]) -> list[str]:
    """For each pool row `(peer, pool, pool ref)` the account-qualified name (`first:X-7D`, the ref without `quota:`)
    when another row has the same peer and pool, else "". A pool name that more than one peer shows leads the
    qualifier with its peer (`cx first:X-7D`), as the LEFT step legend names an unqualified one. The row and the legend
    show this same text."""
    shown = [(strip_terminal_controls(peer), pool, strip_terminal_controls(ref).removeprefix("quota:")) for peer, pool, ref in rows]
    group: dict[tuple[str, str], set[str]] = {}
    peers_by_pool: dict[str, set[str]] = {}
    for peer, pool, ref in shown:
        group.setdefault((peer, pool), set()).add(ref)
        peers_by_pool.setdefault(pool, set()).add(peer)
    # The peer column already says the peer: drop it from the name unless that would make two names alike.
    short = {key: {ref.removeprefix(f"{key[0]}:") for ref in refs} for key, refs in group.items()}
    names = ["" if len(group[(peer, pool)]) < 2 else
             ref.removeprefix(f"{peer}:") if len(short[(peer, pool)]) == len(group[(peer, pool)]) else ref
             for peer, pool, ref in shown]
    return [f"{peer} {name}" if name and len(peers_by_pool[pool]) > 1 else name for (peer, pool, _), name in zip(shown, names)]


def left_step_legend(rows: Iterable[tuple[str, str, float | None, str]]) -> list[str]:
    """One line per reported LEFT resolution over the displayed pool rows `(peer, pool, step or None, qualifier)`, where
    the qualifier is the row's `account_qualifiers` text. A pool name shown for more than one peer is qualified with the
    peer, and two rows of one peer and pool are named by their qualifier, exactly as the rows show them."""
    shown = list(rows)
    peers_by_pool: dict[str, set[str]] = {}
    for peer, pool, _, _ in shown:
        peers_by_pool.setdefault(pool, set()).add(peer)
    by_step: dict[float, set[str]] = {}
    for peer, pool, step, qualifier in shown:
        if step is not None:
            by_step.setdefault(step, set()).add(qualifier or (f"{peer} {pool}" if len(peers_by_pool[pool]) > 1 else pool))
    return [f"LEFT step {format_left_percent(step)}: {', '.join(sorted(names))}"
            for step, names in sorted(by_step.items())]


def format_pool_left(facts: PoolHealth, age: float | None, *, unicode: bool = True) -> str:
    left = facts["left_pct"]
    if left is None or facts["state"] == "reset":
        text = missing_pool_fact(unicode)
    else:
        text = format_left_percent(left / 100) + ("!" if facts["reserve"] == "low" else "")
    if facts["stale"] and age is not None:
        text += f" ~{int(age // 60)}m"
    return text


def pool_duration(seconds: float) -> str:
    return format_duration(seconds).removesuffix("00m")


def format_exhaust_reset(facts: PoolHealth, *, unicode: bool = True) -> str:
    reset, exhaust = facts["reset_in_seconds"], facts["exhaust_in_seconds"]
    missing = missing_pool_fact(unicode)
    reset_text = missing if reset is None else "passed" if reset <= 0 else pool_duration(reset)
    if facts["reserve"] == "out":
        exhaust_text = "OUT"
    elif exhaust is None:
        exhaust_text = missing
    else:
        exhaust_text = "past est." if exhaust < 0 else pool_duration(exhaust)
        if exhaust_text == reset_text and reset is not None and exhaust != reset:
            exhaust_text = format_duration(exhaust, extra_unit=True)
            reset_text = format_duration(reset, extra_unit=True)
    alert = "!" if facts["exhaust_before_reset"] else ""
    margin = facts["exhaust_margin_seconds"]
    if alert and exhaust_text == reset_text and margin is not None:
        early_seconds = math.floor(-margin)
        alert += f"{early_seconds}s" if early_seconds else "<1s"
    return f"{exhaust_text}/{reset_text}{alert}"
