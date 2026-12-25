"""Pure renderer for `peerhub statusline` (two-line, bars, compact)."""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from peerhub.cli.host_format import cpu_ram_fields, gpu_fields, gpu_readings, run_line
from peerhub.cli.monitor_format import (
    ordered_pools,
    paint_pool_cell,
    pool_bar,
    pool_display_names,
)
from peerhub.cli.monitor_layout import (
    cell_text,
    cell_width,
    compact_age,
    fit_text,
    paint_role,
)
from peerhub.cli.monitor_leads_view import (
    context_cell,
    format_token_count,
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
    only_first_gpu: bool = False
    gpu: bool = True
    cpu_ram: bool = True
    run: bool = True
    ctx_pct: bool = True
    effort: bool = True


@dataclass
class _PoolState:
    bar_cells: int = BAR_CELLS
    unmarked_bars: bool = False
    unmarked_pace: bool = True
    marked_bars: bool = True
    marked_pace: bool = True
    dropped_unmarked: int = 0
    dropped_marked: int = 0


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
    pace_plain = format_pool_pace(facts["pace_pt"], unicode=unicode) if show_pace else ""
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
    if age_plain:
        ink_parts.append(paint_role(age_plain, "dim"))
    return plain, " ".join(ink_parts)


def _line1_fields(
    data: StatuslineData,
    state: _Line1State,
    *,
    unicode: bool,
    color: bool,
) -> list[tuple[str, str]]:
    """Return `(plain, rendered)` fields for line 1."""
    fields: list[tuple[str, str]] = []
    session = data.session

    if session.model:
        model = _safe_text(session.model, unicode)
        if state.effort and session.effort:
            label = f"{model}/{_safe_text(session.effort, unicode)}"
        else:
            label = model
        fields.append((label, label))

    ctx_plain_parts: list[str] = []
    ctx_ink_parts: list[str] = []
    if state.ctx_pct and session.used_pct is not None:
        raw_ctx = context_cell(session.used_pct, None, unicode, meter=state.meter)
        ctx_plain_parts.append(raw_ctx)
        ctx_ink_parts.append(paint_context_cell(raw_ctx, session.used_pct) if color else raw_ctx)
    if state.tokens and session.input_tokens is not None and session.context_window_size is not None:
        tok = f"{format_token_count(session.input_tokens)}/{format_token_count(session.context_window_size)}"
        if not ctx_plain_parts:
            tok = f"ctx {tok}"
        ctx_plain_parts.append(tok)
        ctx_ink_parts.append(tok)
    if ctx_plain_parts:
        fields.append((" ".join(ctx_plain_parts), " ".join(ctx_ink_parts)))

    if state.run and data.activity:
        total, peers = running_counts(data.activity)
        if total != "?":
            if state.peer_counts:
                shown_peers = [
                    (_safe_text(peer, unicode), count)
                    for peer, count in peers
                    if state.zero_peers or count != "0"
                ]
                run_text = run_line(total, shown_peers, compact=True)
            else:
                run_text = f"RUN {total}"
            fields.append((run_text, run_text))

    if data.host:
        if state.cpu_ram:
            cpu_val = finite_number(data.host.get("cpu_busy_pct"), overflow_is_missing=True)
            ram_free = finite_number(data.host.get("ram_free_gb"), overflow_is_missing=True)
            cpu_field, ram_field = cpu_ram_fields(
                data.host.get("cpu_busy_pct"),
                data.host.get("ram_free_gb"),
                data.host.get("ram_total_gb"),
                short=True,
            )
            added_cpu_ram = False
            if cpu_val is not None:
                fields.append((cpu_field, cpu_field))
                added_cpu_ram = True
            if ram_free is not None:
                fields.append((ram_field, ram_field))
                added_cpu_ram = True
            cpu_ram_age = finite_number(data.host.get("cpu_ram_age_seconds"), overflow_is_missing=True)
            if added_cpu_ram and cpu_ram_age is not None and cpu_ram_age > 30:
                age_text = f"(age {compact_age(cpu_ram_age)})"
                fields.append((age_text, age_text))
        if state.gpu:
            readings = gpu_readings(data.host)
            if state.only_first_gpu:
                readings = readings[:1]
            cleaned_readings = [
                {**item, "index": _safe_text(item["index"], unicode) if item.get("index") is not None else None}
                for item in readings
            ]
            shown_gpus = gpu_fields(cleaned_readings, short=True)
            for field_text in shown_gpus:
                cleaned_field = clean_text(field_text)
                fields.append((cleaned_field, cleaned_field))
            gpu_age = finite_number(data.host.get("gpu_age_seconds"), overflow_is_missing=True)
            if shown_gpus and gpu_age is not None and gpu_age > 30:
                age_text = f"(age {compact_age(gpu_age)})"
                fields.append((age_text, age_text))

    return fields


def _prepare_pools(rows: Sequence[dict[str, Any]]) -> list[tuple[dict[str, Any], int, str, bool]]:
    """Order pools with the monitor's POOLS order and attach flat names and attention marks."""
    ordered = ordered_pools(list(rows), pending=True)
    if not ordered:
        return []
    names = pool_display_names([row for row, _ in ordered])
    return [
        (row, depth, name, pool_needs_attention(row))
        for (row, depth), name in zip(ordered, names, strict=True)
    ]


def _pool_fields(
    items: Sequence[tuple[dict[str, Any], int, str, bool]],
    state: _PoolState,
    *,
    unicode: bool,
    color: bool,
) -> list[tuple[str, str]]:
    """Return `(plain, rendered)` pool entries plus any `+N` drop count."""
    if not items:
        return []
    unmarked_indices = [i for i, item in enumerate(items) if not item[3]]
    marked_indices = [i for i, item in enumerate(items) if item[3]]
    dropped: set[int] = set()
    if state.dropped_unmarked:
        dropped.update(unmarked_indices[-state.dropped_unmarked:])
    if state.dropped_marked:
        dropped.update(marked_indices[:state.dropped_marked])

    fields: list[tuple[str, str]] = []
    for index, (row, depth, name, marked) in enumerate(items):
        if index in dropped:
            continue
        show_bar = state.marked_bars if marked else state.unmarked_bars
        show_pace = state.marked_pace if marked else state.unmarked_pace
        fields.append(_render_pool_entry(
            row,
            name,
            depth,
            show_bar=show_bar,
            bar_cells=state.bar_cells,
            show_pace=show_pace,
            unicode=unicode,
            color=color,
        ))
    if dropped:
        count = f"+{len(dropped)}"
        fields.append((count, count))
    return fields


def _join(fields: Sequence[tuple[str, str]]) -> tuple[str, str]:
    return (
        FIELD_SEP.join(plain for plain, _ in fields),
        FIELD_SEP.join(rendered for _, rendered in fields),
    )


def _line1_steps(state: _Line1State) -> list[Any]:
    return [
        lambda: setattr(state, "meter", False),
        lambda: setattr(state, "zero_peers", False),
        lambda: setattr(state, "tokens", False),
        lambda: setattr(state, "peer_counts", False),
        lambda: setattr(state, "only_first_gpu", True),
        lambda: setattr(state, "gpu", False),
        lambda: setattr(state, "cpu_ram", False),
        lambda: setattr(state, "run", False),
        lambda: setattr(state, "ctx_pct", False),
        lambda: setattr(state, "effort", False),
    ]


def _pool_steps(
    state: _PoolState,
    *,
    is_bars: bool,
    unmarked_count: int,
    marked_count: int,
) -> list[Any]:
    steps: list[Any] = []
    if state.bar_cells > SHORT_BAR_CELLS:
        steps.append(lambda: setattr(state, "bar_cells", SHORT_BAR_CELLS))
    if is_bars:
        steps.append(lambda: setattr(state, "unmarked_bars", False))
    steps.append(lambda: setattr(state, "unmarked_pace", False))
    for k in range(1, unmarked_count + 1):
        steps.append(lambda count=k: setattr(state, "dropped_unmarked", count))
    steps.append(lambda: setattr(state, "marked_bars", False))
    steps.append(lambda: setattr(state, "marked_pace", False))
    for k in range(1, marked_count + 1):
        steps.append(lambda count=k: setattr(state, "dropped_marked", count))
    return steps


def _fit_line1(
    data: StatuslineData,
    budget: int,
    *,
    unicode: bool,
    color: bool,
) -> str:
    state = _Line1State()
    plain, rendered = _join(_line1_fields(data, state, unicode=unicode, color=color))
    for step in _line1_steps(state):
        if cell_width(plain) <= budget:
            return rendered
        step()
        plain, rendered = _join(_line1_fields(data, state, unicode=unicode, color=color))
    if cell_width(plain) <= budget:
        return rendered
    if data.session.model:
        return fit_text(_safe_text(data.session.model, unicode), budget, unicode)
    return ""


def _fit_line2(
    items: Sequence[tuple[dict[str, Any], int, str, bool]],
    budget: int,
    *,
    is_bars: bool,
    unicode: bool,
    color: bool,
) -> str:
    if not items:
        return ""
    unmarked_count = sum(1 for item in items if not item[3])
    marked_count = len(items) - unmarked_count
    state = _PoolState(bar_cells=BAR_CELLS, unmarked_bars=is_bars)
    plain, rendered = _join(_pool_fields(items, state, unicode=unicode, color=color))
    for step in _pool_steps(state, is_bars=is_bars, unmarked_count=unmarked_count, marked_count=marked_count):
        if cell_width(plain) <= budget:
            return rendered
        step()
        plain, rendered = _join(_pool_fields(items, state, unicode=unicode, color=color))
    if cell_width(plain) <= budget:
        return rendered
    return ""


def _fit_compact(
    data: StatuslineData,
    items: Sequence[tuple[dict[str, Any], int, str, bool]],
    budget: int,
    *,
    unicode: bool,
    color: bool,
) -> str:
    line1_state = _Line1State()
    pool_state = _PoolState(bar_cells=SHORT_BAR_CELLS, unmarked_bars=False)
    unmarked_count = sum(1 for item in items if not item[3])
    marked_count = len(items) - unmarked_count

    l1_steps = _line1_steps(line1_state)
    p_steps = _pool_steps(pool_state, is_bars=False, unmarked_count=unmarked_count, marked_count=marked_count)
    # Compact: line 1 steps up to CPU and RAM (first 7), then pool steps, then rest of line 1 steps.
    steps = [*l1_steps[:7], *p_steps, *l1_steps[7:]]

    def build() -> tuple[str, str]:
        combined = [
            *_line1_fields(data, line1_state, unicode=unicode, color=color),
            *_pool_fields(items, pool_state, unicode=unicode, color=color),
        ]
        return _join(combined)

    plain, rendered = build()
    for step in steps:
        if cell_width(plain) <= budget:
            return rendered
        step()
        plain, rendered = build()
    if cell_width(plain) <= budget:
        return rendered
    if data.session.model:
        return fit_text(_safe_text(data.session.model, unicode), budget, unicode)
    return ""


def render_statusline(
    data: StatuslineData,
    *,
    fmt: str = "two-line",
    budget: int = DEFAULT_BUDGET,
    color: bool = False,
    unicode: bool = True,
) -> str:
    """Render `peerhub statusline` output within `budget` display cells."""
    effective_budget = budget if not isinstance(budget, bool) and budget >= 1 else DEFAULT_BUDGET
    items = _prepare_pools(data.pools)

    if fmt == "compact":
        line = _fit_compact(data, items, effective_budget, unicode=unicode, color=color)
        return line if line else fit_text(FALLBACK_LABEL, effective_budget, unicode)

    is_bars = fmt == "bars"
    line1 = _fit_line1(data, effective_budget, unicode=unicode, color=color)
    line2 = _fit_line2(items, effective_budget, is_bars=is_bars, unicode=unicode, color=color)
    lines = [line for line in (line1, line2) if line]
    if not lines:
        return fit_text(FALLBACK_LABEL, effective_budget, unicode)
    return "\n".join(lines)
