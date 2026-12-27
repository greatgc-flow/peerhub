"""Pure renderer for `peerhub statusline`."""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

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
from peerhub.cli.quota_format import BAR_CELLS, format_pool_left, format_pool_pace
from peerhub.cli.statusline_input import DEFAULT_COLUMNS, WIDTH_MARGIN, SessionInput
from peerhub.core.scalars import finite_number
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
    bar_cells: int = BAR_CELLS
    unmarked_pace: bool = True
    marked_bars: bool = True
    marked_pace: bool = True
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
    """Return True when a non-stale pool is low, out, or on the rest pace band."""
    raw_facts = row.get("health")
    if not isinstance(raw_facts, Mapping):
        return False
    facts = cast(Mapping[str, Any], raw_facts)
    if facts.get("stale"):
        return False
    return bool(facts.get("reserve") in {"low", "out"} or facts.get("pace_band") == "rest")


def _safe_text(value: object, unicode: bool) -> str:
    cleaned = clean_text(str(value) if value is not None else "")
    return cleaned if unicode else cell_text(cleaned, False, empty="", keep=None)


def _render_pool_entry(
    row: dict[str, Any],
    name: str,
    depth: int,
    *,
    show_bar: bool,
    bar_cells: int,
    show_pace: bool,
    unicode: bool,
    color: bool,
) -> tuple[str, str]:
    """Return `(plain, rendered)` for one pool entry."""
    facts = row["health"]
    stale = bool(facts.get("stale"))
    marked = pool_needs_attention(row)
    display_name = _safe_text(name, unicode)

    left_plain = format_pool_left(facts, None, unicode=unicode)
    if stale:
        left_plain = left_plain.removesuffix("!")
    reset = facts["state"] == "reset" or row["reading"].get("_reset_passed")
    pace_plain = format_pool_pace(facts["pace_pt"], unicode=unicode) if show_pace and not reset else ""
    bar_plain = pool_bar(row, bar_cells, unicode, child=(depth > 0)) if show_bar else ""
    age_val = finite_number(row.get("age_seconds"), overflow_is_missing=True) if stale else None
    age_plain = f"~{compact_age(age_val)}" if age_val is not None else ""

    plain_parts: list[str] = []
    if marked:
        plain_parts.append("!")
    plain_parts.append(display_name)
    if bar_plain:
        plain_parts.append(bar_plain)
    plain_parts.append(left_plain)
    if pace_plain:
        plain_parts.append(pace_plain)
    if age_plain:
        plain_parts.append(age_plain)
    plain = " ".join(plain_parts)

    if not color:
        return plain, plain
    if stale:
        return plain, paint_role(plain, "dim")

    ink_parts: list[str] = []
    if marked:
        ink_parts.append(paint_role("!", "out" if facts.get("reserve") == "out" else "warn"))
    ink_parts.append(display_name)
    if bar_plain:
        ink_parts.append(paint_pool_cell("BAR", bar_plain, row))
    ink_parts.append(paint_pool_cell("LEFT", left_plain, row, highlight_left=True))
    if pace_plain:
        ink_parts.append(paint_pool_cell("PACE(pp)", pace_plain, row))
    return plain, " ".join(ink_parts)


Cell = tuple[str, str]
PoolEntry = tuple[dict[str, Any], int, str, bool]


def _join(fields: Sequence[Cell]) -> Cell:
    return (
        FIELD_SEP.join(plain for plain, _ in fields),
        FIELD_SEP.join(rendered for _, rendered in fields),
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


def _pack(groups: Sequence[Cell], budget: int, max_lines: int) -> list[str] | None:
    lines: list[str] = []
    occupied = 0
    for plain, rendered in groups:
        width = cell_width(plain)
        if width > budget:
            return None
        if occupied and occupied + len(FIELD_SEP) + width <= budget:
            lines[-1] += FIELD_SEP + rendered
            occupied += len(FIELD_SEP) + width
        else:
            if len(lines) == max_lines:
                return None
            lines.append(rendered)
            occupied = width
    return lines


def _fit_pools(rows: Sequence[dict[str, Any]], budget: int, max_lines: int, *,
               unicode: bool, color: bool) -> list[str]:
    ordered = ordered_pools(list(rows), pending=True)
    if not ordered:
        return []
    names = pool_display_names([row for row, _ in ordered])
    entries: list[PoolEntry] = [
        (row, depth, name, pool_needs_attention(row)) for (row, depth), name in zip(ordered, names, strict=True)
    ]
    groups = pool_family_ranges(ordered)
    state = _PoolState()
    # Healthy pools from the end, then attention pools from the end: a warning outlasts every healthy pool.
    removal = sorted(range(len(entries)), key=lambda index: (entries[index][3], -index))

    def pack() -> list[str] | None:
        dropped = set(removal[:state.dropped])
        rendered: list[Cell] = []
        for start, stop in groups:
            fields: list[Cell] = []
            for index in range(start, stop):
                if index in dropped:
                    continue
                row, depth, name, marked_entry = entries[index]
                fields.append(_render_pool_entry(
                    row, name, depth, show_bar=marked_entry and state.marked_bars, bar_cells=state.bar_cells,
                    show_pace=state.marked_pace if marked_entry else state.unmarked_pace,
                    unicode=unicode, color=color,
                ))
            if fields:
                rendered.append(_join(fields))
        if state.dropped:
            count = f"+{state.dropped}"
            rendered.append((count, count))
        return _pack(rendered, budget, max_lines)

    # Shorten every entry first; then remove pools.
    steps = [
        ("bar_cells", SHORT_BAR_CELLS),
        ("unmarked_pace", False),
        ("marked_bars", False),
        ("marked_pace", False),
        *(("dropped", count) for count in range(1, len(entries) + 1)),
    ]
    result = pack()
    for attr, value in steps:
        if result is not None:
            return result
        setattr(state, attr, value)
        result = pack()
    return result or []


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
