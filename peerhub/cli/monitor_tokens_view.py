"""Render the monitor's per-profile token window."""
from __future__ import annotations

from typing import Any

from peerhub.cli.monitor_layout import Column, as_dict, cell_text, fit_table
from peerhub.cli.profile_stats import compact_tokens
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.extensions.profile_stats import RELIABILITY_WINDOW_HOURS

_COLUMNS = (Column("profile"), Column("model", elastic_floor=8), Column("in", right=True),
            Column("out", right=True), Column("cache read"), Column("wr", right=True),
            Column("hit", right=True), Column("uses", right=True), Column("fresh-in", right=True))


def monitor_token_lines(rows: list[dict[str, Any]], width: int, unicode: bool) -> list[str]:
    entries: list[list[str]] = []
    for row in rows:
        facts = as_dict(row.get("tokens"))
        if not facts:
            continue
        share = finite_number(facts.get("cache_read_pct"))
        read = "?"
        if share is not None and 0 <= share <= 100:
            filled = round(share / 10)
            read = f"[{'#' * filled}{'.' * (10 - filled)}] {share:.0f}%"
        hits, uses = facts.get("cache_hits"), facts.get("uses")
        entries.append([" " + cell_text(row.get("profile"), unicode, "?"), cell_text(facts.get("model"), unicode, "?"),
                        compact_tokens(finite_number(facts.get("input_tokens"))),
                        compact_tokens(finite_number(facts.get("output_tokens"))), read,
                        compact_tokens(finite_number(facts.get("cache_write_tokens"))),
                        f"{hits}/{facts['asks']}" if hits is not None else "?", f"u{uses}" if uses is not None else "?",
                        compact_tokens(finite_number(facts.get("fresh_in")))])
    if not entries:
        return []
    head = [f"TOKENS {RELIABILITY_WINDOW_HOURS}h", *(column.name for column in _COLUMNS[1:])]
    return fit_table([head, *entries], min(width, 100), unicode, _COLUMNS)
