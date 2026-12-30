"""Pure renderer for `peerhub statusline`."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from peerhub.cli.compact_units import format_compact
from peerhub.cli.host_format import cpu_ram_fields, gpu_fields, gpu_readings, run_line
from peerhub.cli.monitor_format import (
    ordered_pools,
    paint_pool_cell,
    pool_bar,
    pool_display_names,
    pool_family_ranges,
)
from peerhub.cli.monitor_layout import (
    as_dict,
    cell_text,
    cell_width,
    compact_age,
    fit_text,
    paint_role,
)
from peerhub.cli.monitor_leads_view import (
    context_cell,
    paint_context_cell,
)
from peerhub.cli.monitor_system_view import running_counts
from peerhub.cli.quota_format import BAR_CELLS, quota_bar
from peerhub.cli.statusline_input import DEFAULT_COLUMNS, WIDTH_MARGIN, SessionInput
from peerhub.core.quota_policy import format_pace
from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX
from peerhub.core.scalars import finite_number, is_finite_number
from peerhub.core.text import clean_text

FIELD_SEP = "  "
SHORT_BAR_CELLS = 5
FALLBACK_LABEL = "peerhub"
DEFAULT_BUDGET = DEFAULT_COLUMNS - WIDTH_MARGIN


@dataclass(frozen=True)
class StatuslineData:
    """All facts needed to render a statusline frame (no I/O)."""

    session: SessionInput = field(default_factory=SessionInput)
    activity: Mapping[str, Any] = field(default_factory=dict[str, Any])
    host: Mapping[str, Any] = field(default_factory=dict[str, Any])
    pools: Sequence[dict[str, Any]] = field(default_factory=tuple)


@dataclass
class _Line1State:
    meter: bool = True
    zero_peers: bool = True
    tokens: bool = True
    peer_counts: bool = True
    mine: bool = True
    only_first_gpu: bool = False
    ram_free_label: bool = True
    model_limit: int = 24
    cpu: bool = True
    ram: bool = True
    run: bool = True
    gpu: bool = True


@dataclass
class _PoolState:
    separator: str = FIELD_SEP
    bar_cells: int = 0
    dropped: int = 0


def use_color(
    mode: str,
    *,
    stdout_is_tty: bool,
    stdin_is_tty: bool,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Decide whether to emit ANSI colours. `NO_COLOR` present always wins."""
    source = os.environ if env is None else env
    if "NO_COLOR" in source:
        return False
    if mode == "always":
        return True
    if mode == "never":
        return False
    return stdout_is_tty or not stdin_is_tty


def use_unicode(mode: str, *, stdout_encoding: str | None) -> bool:
    """Decide whether to use Unicode glyphs."""
    if mode == "unicode":
        return True
    if mode == "ascii":
        return False
    return (stdout_encoding or "").lower().startswith("utf")


def pool_needs_attention(row: Mapping[str, Any]) -> bool:
    """Whether the drawable reserve or fresh pace warrants a warning."""
    if not isinstance(row.get("health"), Mapping):
        return False
    return _pool_entry(dict(row), 0, "").marked


def _safe_text(value: object, unicode: bool) -> str:
    cleaned = clean_text(str(value) if value is not None else "")
    return cleaned if unicode else cell_text(cleaned, False, empty="", keep=None)


Cell = tuple[str, str]


@dataclass(frozen=True)
class _PoolEntry:
    row: dict[str, Any]
    depth: int
    name: str
    seconds: float | None
    left: float | None
    stale: bool
    marked: bool
    untimed: bool

    @property
    def shared(self) -> bool:
        return self.left is not None and not self.stale and self.seconds is not None


def _pool_entry(row: dict[str, Any], depth: int, name: str) -> _PoolEntry:
    facts, reading = as_dict(row.get("health")), as_dict(row.get("reading"))
    reserve_reading = as_dict(row.get("reserve_reading"))
    if reserve_reading:
        reading = reserve_reading
    raw = as_dict(reading.get("payload"))
    reset = finite_number(facts.get("reset_in_seconds"), overflow_is_missing=True)
    if (facts.get("state") == "reset" or reading.get("_reset_passed") or (reset is not None and reset <= 0)
            or reading.get("reason") in {"scope_mismatch", "legacy_scope"}):
        return _PoolEntry(row, depth, name, None, None, False, False, False)
    left = finite_number(facts.get("left_pct"), overflow_is_missing=True)
    seconds = finite_number(row.get("age_seconds"), overflow_is_missing=True)
    if reserve_reading:
        parent_age = finite_number(reserve_reading.get("age_seconds"), overflow_is_missing=True)
        seconds = max(seconds, parent_age) if seconds is not None and parent_age is not None else None
    ttl = finite_number(reading.get("ttl_seconds"), overflow_is_missing=True)
    stale = bool(facts.get("stale")) or (seconds is not None and ttl is not None and seconds >= ttl)
    scope = raw.get("account_scope")
    anchored_reset = finite_number(raw.get("resets_at")) is not None or (
        isinstance(reading.get("observed_at"), str) and finite_number(raw.get("reset_in_seconds")) is not None)
    window_known = (isinstance(scope, str) and scope.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX)
                    and anchored_reset and reset is not None and reset > 0)
    skew = finite_number(reading.get("skew_seconds"), overflow_is_missing=True)
    future = seconds is not None and (seconds < 0 or (skew is not None and skew > seconds))
    if seconds is None and reading.get("effective_at_us") is not None:
        future = True  # Stored observations have a required clock. Missing evaluated age means it is ahead.
    untimed = seconds is None and window_known and reading.get("observed_at") is None and not future
    if future or left is None or not 0 <= left <= 100 or (stale and not window_known) or (seconds is None and not untimed):
        return _PoolEntry(row, depth, name, seconds if stale and not future else None, None, stale and not future, False, False)
    marked = not untimed and (facts.get("reserve") in {"low", "out"} or (not stale and facts.get("pace_band") == "rest"))
    return _PoolEntry(row, depth, name, seconds, left, stale, marked, untimed)


def _compact_left(left: float | None) -> str:
    if left is None:
        return "?"
    shown = int(Decimal(str(left)).to_integral_value(rounding=ROUND_HALF_UP))
    if shown == 0 and left > 0:
        return "<1%"
    if shown == 100 and left < 100:
        return ">99%"
    return f"{shown}%"


def _render_pool_entry(
    entry: _PoolEntry, *, bar_cells: int, unicode: bool, color: bool,
) -> Cell:
    row = entry.row
    facts = row["health"]
    stale, left = entry.stale, entry.left
    pace = None if stale or entry.untimed or left is None else facts["pace_pt"]
    left_text = _compact_left(left)
    if is_finite_number(pace, overflow_is_missing=True):
        pace_text = format_pace(pace, precision=0)
        if pace_text == "0":
            pace_text = "+0"
    else:
        pace_text = "?" if left is not None else ""
    mark = "!" if entry.marked else ""
    bar = ""
    if entry.marked and bar_cells and left is not None:
        bar = (quota_bar(left / 100, bar_cells, unicode, child=entry.depth > 0, fine=True)[1:-1] if stale
               else pool_bar(row, bar_cells, unicode, child=entry.depth > 0))
    age = "~?" if entry.untimed else (
        f"~{compact_age(entry.seconds)}" if not entry.shared and entry.seconds is not None else "")
    value = left_text + pace_text + ("*" if stale else "")
    plain = " ".join(filter(None, (mark + entry.name, bar, value, age)))
    if not color:
        return plain, plain
    mark_ink = paint_role(mark, "out" if facts["reserve"] == "out" or left == 0 else "warn") if mark else ""
    if stale:
        details = paint_role(" ".join(filter(None, (bar, value, age))), "dim")
        return plain, f"{mark_ink}{entry.name} {details}"
    bar_ink = paint_pool_cell("BAR", bar, row) if bar else ""
    value_ink = paint_pool_cell("LEFT", left_text, row, highlight_left=True)
    if pace_text:
        value_ink += paint_pool_cell("PACE(pp)", pace_text, row)
    age_ink = paint_role(age, "dim") if age else ""
    return plain, " ".join(filter(None, (mark_ink + entry.name, bar_ink, value_ink, age_ink)))


def _join(fields: Sequence[Cell], separator: str = FIELD_SEP) -> Cell:
    return (
        separator.join(plain for plain, _ in fields),
        separator.join(rendered for _, rendered in fields),
    )


def _line1_fields(data: StatuslineData, state: _Line1State, *, unicode: bool, color: bool) -> list[Cell]:
    fields: list[Cell] = []
    session = data.session
    name = _safe_text(session.model, unicode)
    # The first visible character survives every limit: its own width plus the mark's cell.
    floor = next((width for char in name if (width := cell_width(char))), 0) + 1
    model = fit_text(name, max(state.model_limit, floor), unicode)
    effort = fit_text(_safe_text(session.effort, unicode), 6, unicode)
    label = "/".join(filter(None, (model, effort)))
    if label:
        fields.append((label, label))

    context = ""
    painted = ""
    if session.used_pct is not None:
        context = context_cell(session.used_pct, None, unicode, meter=state.meter)
        painted = paint_context_cell(context, session.used_pct) if color else context
    elif session.input_tokens is not None:
        context = painted = context_cell(None, session.input_tokens, unicode)
    if state.tokens and session.input_tokens is not None and session.context_window_size is not None:
        counts = f"{format_compact(session.input_tokens)}/{format_compact(session.context_window_size)}"
        context = f"{context if session.used_pct is not None else 'ctx'} {counts}"
        painted = f"{painted if session.used_pct is not None else 'ctx'} {counts}"
    if context:
        fields.append((context, painted))

    if state.run and data.activity:
        total, peers = running_counts(data.activity)
        if total != "?":
            shown = [(_safe_text(peer, unicode), count) for peer, count in peers
                     if state.zero_peers or count != "0"] if state.peer_counts else []
            mine = as_dict(data.activity.get("counts")).get("mine") if state.mine else None
            run = run_line(total, shown, mine=mine, compact=True)
            fields.append((run, run))

    cpu = data.host.get("cpu_busy_pct")
    ram = data.host.get("ram_free_gb")
    cpu_field, ram_field = cpu_ram_fields(cpu, ram, None, short=True, show_free=state.ram_free_label)
    if state.cpu and finite_number(cpu, overflow_is_missing=True) is not None:
        fields.append((cpu_field, cpu_field))
    if state.ram and finite_number(ram, overflow_is_missing=True) is not None:
        fields.append((ram_field, ram_field))
    if state.gpu:
        readings = gpu_readings(data.host)
        if state.only_first_gpu:
            readings = readings[:1]
        for item in readings:
            if item["index"] is not None:
                item["index"] = _safe_text(item["index"], unicode)
        fields.extend((text, text) for text in gpu_fields(readings, short=True))

    return fields


# Fields are drawn in order of importance; model/effort and context are never removed. While line 1 is too
# wide: shorten the fields right of context, remove them from the right, then shorten context and model name.
_LINE1_STEPS: tuple[tuple[str, bool | int], ...] = (
    ("only_first_gpu", True),
    ("ram_free_label", False),
    ("zero_peers", False),
    ("peer_counts", False),
    ("mine", False),
    ("gpu", False),
    ("ram", False),
    ("cpu", False),
    ("run", False),
    ("meter", False),
    ("tokens", False),
    *(("model_limit", cells) for cells in range(16, 1, -1)),
)


def _fit_line1(data: StatuslineData, budget: int, *, unicode: bool, color: bool) -> str:
    state = _Line1State()
    plain, rendered = _join(_line1_fields(data, state, unicode=unicode, color=color))
    for attr, value in _LINE1_STEPS:
        if cell_width(plain) <= budget:
            return rendered
        setattr(state, attr, value)
        plain, rendered = _join(_line1_fields(data, state, unicode=unicode, color=color))
    return fit_text(rendered, budget, unicode, painted=True)


def _pack(groups: Sequence[Cell], budget: int, max_lines: int, separator: str) -> list[str] | None:
    lines: list[str] = []
    occupied = 0
    for plain, rendered in groups:
        width = cell_width(plain)
        if width > budget:
            return None
        if occupied and occupied + len(separator) + width <= budget:
            lines[-1] += separator + rendered
            occupied += len(separator) + width
        else:
            if len(lines) == max_lines:
                return None
            lines.append(rendered)
            occupied = width
    return lines


def _fit_pools(rows: Sequence[dict[str, Any]], budget: int, max_lines: int, *,
               unicode: bool, color: bool) -> list[str]:
    # Unlike the monitor table, a compact quota line keeps elapsed-reset placeholders for every window.
    visible = [{**row, "state": "reset"} if as_dict(row.get("reading")).get("_reset_passed") else row for row in rows]
    ordered = ordered_pools(visible, pending=True)
    if not ordered:
        return []
    names = [_safe_text(name, unicode) for name in pool_display_names([row for row, _ in ordered])]
    compact = [
        name[:-3] if name.upper().endswith("-7D") else re.sub(r"-(\d+[a-z]+)$", r"\1", name, flags=re.IGNORECASE)
        for name in names
    ]
    if len(set(compact)) == len(compact):
        names = compact
    entries = [_pool_entry(row, depth, name) for (row, depth), name in zip(ordered, names, strict=True)]
    oldest = max((entry.seconds for entry in entries if entry.shared and entry.seconds is not None), default=None)
    shared_age = f"~{compact_age(oldest)}" if oldest is not None else ""
    age_cell = (shared_age, paint_role(shared_age, "dim") if shared_age and color else shared_age)
    groups = pool_family_ranges(ordered)
    state = _PoolState()
    # A warning outlasts every healthy pool.
    removal = sorted(range(len(entries)), key=lambda index: (entries[index].marked, -index))

    def render_entries() -> list[Cell]:
        return [
            _render_pool_entry(entry, bar_cells=state.bar_cells, unicode=unicode, color=color)
            for entry in entries
        ]

    def pack(cells: Sequence[Cell], line_limit: int = max_lines) -> list[str] | None:
        dropped = set(removal[:state.dropped])
        has_shared = any(entry.shared for index, entry in enumerate(entries) if index not in dropped)
        rendered: list[Cell] = []
        for start, stop in groups:
            fields = [cells[index] for index in range(start, stop) if index not in dropped]
            if fields:
                if has_shared and not rendered:
                    fields.insert(0, age_cell)
                rendered.append(_join(fields, state.separator))
        if state.dropped:
            count = f"+{state.dropped}"
            rendered.append((count, count))
        return _pack(rendered, budget, line_limit, state.separator)

    cells = render_entries()
    result = pack(cells)
    if result is None:
        state.separator = " "
        result = pack(cells)
    if result is None:
        for count in range(1, len(entries) + 1):
            state.dropped = count
            result = pack(cells)
            if result is not None:
                return result
        return []

    if any(entry.marked for entry in entries):
        for bar_cells in (BAR_CELLS, SHORT_BAR_CELLS):
            state.bar_cells = bar_cells
            with_bars = pack(render_entries(), len(result))
            if with_bars is not None:
                return with_bars
    return result


def render_statusline(
    data: StatuslineData,
    *,
    budget: int = DEFAULT_BUDGET,
    max_lines: int = 2,
    color: bool = False,
    unicode: bool = True,
) -> str:
    """Render the terminal and host row followed by intact quota groups."""
    budget = max(1, budget)
    line1 = _fit_line1(data, budget, unicode=unicode, color=color) or fit_text(FALLBACK_LABEL, budget, unicode)
    pools = _fit_pools(data.pools, budget, max(1, max_lines), unicode=unicode, color=color)
    return "\n".join([line1, *pools])
