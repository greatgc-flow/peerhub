"""Render profile measurements and ask receipts for the terminal."""
from __future__ import annotations

from typing import Any, Mapping

from peerhub._console import visible_len


def metric_cell(value: int | float | None, suffix: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, int):
        return f"{value}{suffix}"
    return f"{value:.3f}".rstrip("0").rstrip(".") + suffix


PROFILE_STATS_LEGEND = "TOK% = share of asks with both input and output token telemetry (not reply length)"
USABLE_LEGEND = "OK% = finished asks with a usable reply (not empty, no error, not marked rejected/retried); POOL/OK = pp per one"
_REQUIRED_STAT_COLUMNS = 2  # always keep PROFILE and N


def _duration_cell(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if 0 < seconds < 1:
        return "<1s"
    minutes, remaining_seconds = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{remaining_seconds:02d}s"
    return f"{remaining_seconds}s"


def _tokens_cell(tokens: float | None) -> str:
    if tokens is None:
        return "-"
    if round(tokens / 1000) >= 1000:
        return f"{round(tokens / 1_000_000)}M"
    if round(tokens) >= 1000:
        return f"{round(tokens / 1000)}k"
    return str(round(tokens))


def _percent_cell(value: float | None) -> str:
    return "-" if value is None else f"{round(value)}%"


def render_profile_stats(stats: list[dict[str, Any]]) -> str:
    from peerhub._console import format_text_cell

    if not stats:
        return "(no profiles)"
    rows = [("PROFILE", "N", "P50", "CACHE%", "IN/ASK", "OUT/ASK", "OK%", "POOL/OK", "BENCH", "STALE", "TOK%")]
    for row in stats:
        tokens = row["tokens_per_ask"]
        rows.append((row["profile"], str(row["n"]), _duration_cell(row["p50_wall_seconds"]),
                     _percent_cell(row["cache_read_pct"]), _tokens_cell(tokens["input_tokens"]),
                     _tokens_cell(tokens["output_tokens"]), _percent_cell(row.get("usable_pct")),
                     metric_cell(row.get("pool_pct_per_usable_answer"), "pp"),
                     (row["last_benchmark_run"] or "-")[:10], "yes" if row["stale"] else "-",
                     _percent_cell(row["token_coverage_pct"])))
    keep = [index for index in range(len(rows[0]))
            if index < _REQUIRED_STAT_COLUMNS or any(row[index] != "-" for row in rows[1:])]
    rows = [tuple(row[index] for index in keep) for row in rows]
    widths = [max(map(visible_len, column)) for column in zip(*rows)]
    profile_width = min(widths[0], 119 - sum(widths[1:]) - 2 * (len(widths) - 1))
    lines = [
        "  ".join([format_text_cell(name, profile_width),
                   *(cell.rjust(width) for cell, width in zip(cells, widths[1:]))])
        for name, *cells in rows
    ]
    if "TOK%" in rows[0]:
        lines.append(PROFILE_STATS_LEGEND)
    if "OK%" in rows[0] or "POOL/OK" in rows[0]:
        lines.append(USABLE_LEGEND)
    return "\n".join(lines)


def render_ask_receipt(ask_id: str | None, profile: str | None, metrics: Mapping[str, Any], *, db: str | None = None) -> str:
    profile = metrics.get("profile") or profile or "-"
    wall = metric_cell(metrics.get("wall_seconds"), "s")
    tokens_in, tokens_out = (metric_cell(metrics.get(key)) for key in ("input_tokens", "output_tokens"))
    cache = metric_cell(metrics.get("cache_read_pct"), "%")
    pool = metric_cell(metrics.get("pool_delta_pp"), "pp")
    receipt = f"{ask_id or '-'} - {profile} - {wall} - tokens {tokens_in}/{tokens_out}/{cache} - {pool}"
    return f"{receipt} | mark if unusable: {outcome_command(ask_id, db=db)}" if ask_id else receipt


def outcome_command(ask_id: str, *, db: str | None = None) -> str:
    """How to record that an ask's reply was not used (a usable reply counts without a mark; `accepted` stays valid).

    The choices are bracketed, so a pasted hint is a shell syntax error instead of a pipeline that records a choice.
    """
    # single quotes: backslashes, spaces and `$` stay literal in bash and PowerShell; a path with `'` falls back to `"`
    store = "" if db is None else f"--db '{db}' " if "'" not in db else f'--db "{db}" '
    return f"peerhub {store}outcome {ask_id} {MARK_CHOICES}"


MARK_CHOICES = "<rejected|retried>"
USABLE_LINE_BYTES = 200  # the most diag --plan spends on the usable line each AI turn (ASCII, so bytes = cells)


def _compact_tokens(tokens: float | None) -> str:
    if tokens is None:
        return "?"
    if tokens >= 999_500:
        return f"{tokens / 1_000_000:.1f}M"
    return f"{round(tokens / 1000)}k" if tokens >= 1000 else str(round(tokens))


def _usable_parts(rows: list[dict[str, Any]]) -> list[str]:
    return [f"{row['profile']} {round(row['usable_pct'])}% {row['failed']}/{row['usable'] + row['failed']} "
            f"{_compact_tokens(row['input_per_usable'])}" for row in rows if row["usable"] + row["failed"]]


def usable_line(rows: list[dict[str, Any]], *, width: int, unicode: bool, hours: float) -> str | None:
    """`usable 24h (failed/asks, in/ok): cx.effort 98% 1/52 1.9M · ...` in at most `width` cells, cut at a profile
    boundary with an omitted count; None when nothing finished or not even the count fits."""
    parts = _usable_parts(rows)
    if not parts:
        return None
    sep = " · " if unicode else " | "
    head = f"usable {hours:g}h (failed/asks, in/ok): "
    for count in range(len(parts), -1, -1):
        tail = f"{sep if count else ''}+{len(parts) - count}" if count < len(parts) else ""
        line = head + sep.join(parts[:count]) + tail
        if visible_len(line) <= width:
            return line
    return None


def usable_lines(rows: list[dict[str, Any]], *, width: int, unicode: bool, hours: float) -> list[str]:
    """Every profile, wrapped at profile boundaries (the expanded view has the room)."""
    parts = _usable_parts(rows)
    if not parts:
        return []
    sep = " · " if unicode else " | "
    lines = [f"usable {hours:g}h (failed/asks, in/ok):"]
    for part in parts:
        candidate = f"{lines[-1]}{sep if lines[-1][-1] != ':' else ' '}{part}"
        lines[-1:] = [candidate] if visible_len(candidate) <= width else [lines[-1], "  " + part]
    return lines
