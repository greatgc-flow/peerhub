"""Render compact and expanded monitor views of running asks."""
from __future__ import annotations

import re
from typing import Any, cast

from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_layout import (
    Column,
    ACTIVITY_SNIPPET_COLS,
    RICH_GLYPHS,
    as_dict,
    cell_text,
    column_painter,
    compact_age,
    dict_items,
    fit_table,
    format_count,
    heading_rule,
    view_separator,
    pack_fields,
    paint_role,
    rich_entry,
    rich_section,
    rich_section_entries,
    table_columns,
    timestamp_text,
    wrap_text,
)
from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.cli.monitor_links import link_query, query_painter
from peerhub.extensions.diag_running import STALL_HINT
from peerhub.extensions.liveness import ORPHAN_RUNNING


RUNNING_CAP = 5
_RUNNING_FLAG = Column("flag")
_RUNNING_COLUMNS = (
    Column("ask"), Column("elapsed", right=True, kind="age", missing="?"),
    Column("profile", kind="text"), Column("lead", kind="text"),
    Column("prompt", elastic_floor=12, kind="text", max_width=ACTIVITY_SNIPPET_COLS),
    Column("name", kind="text"),
)
_RUN_MARKS = {"": ("run", "", "ok"), "!gone": ("gone", " gone", "bad"), "!overdue": ("", "! overdue", "warn"),
              "!orphan": ("gone", " orphan", "bad"), "stall": ("", "stall", "warn"), "?": ("", "?", "warn")}  # glyph, word, colour


def _flag(row: dict[str, Any]) -> str:
    if row.get("state") == ORPHAN_RUNNING:
        return "!orphan"
    if row.get("state") == "overdue":
        return "!overdue"
    if row.get("stall") is True:
        return "stall"
    if row.get("alive") is False:
        return "!gone"
    return "?" if row.get("alive") is None else ""


def _is_open(row: dict[str, Any]) -> bool:
    return row.get("ended_at") is None and row.get("state") in ("run", "overdue", ORPHAN_RUNNING)


def ask_split(data: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Running, ended and superseded rows, each in the order the read model gives."""
    asks = dict_items(data.get("asks"))
    main = [row for row in asks if not row.get("superseded")]
    return ([row for row in main if _is_open(row)], [row for row in main if not _is_open(row)],
            [row for row in asks if row.get("superseded")])


def running_total(data: dict[str, Any], running: list[dict[str, Any]]) -> int:
    number = finite_number(as_dict(data.get("counts")).get("running"))
    return int(number) if number is not None and number >= 0 else len(running)


def _short_id(row: dict[str, Any]) -> str:
    record_id = str(row.get("_ask_id") or "-")
    return record_id[4:] if re.fullmatch(r"rec-[0-9a-f]{12}", record_id) else record_id


def running_head(data: dict[str, Any], running: list[dict[str, Any]], unicode: bool,
                  keep: str | None = None) -> tuple[str, int]:
    total = running_total(data, running)
    by_peer = as_dict(as_dict(data.get("counts")).get("by_peer"))
    peers = " ".join(f"{cell_text(peer, unicode, '-', keep)} {format_count(n)}" for peer, n in by_peer.items())
    return f"{FRAME_SECTIONS['running']} {total}" + (f" | {peers}" if peers and total else ""), total


def _ask_fields(row: dict[str, Any], unicode: bool = True, keep: str | None = None, sep: str = " | ") -> list[str]:
    """Every field of one ask row (#374 C): the expand view hides nothing the read model gives. Text is made plain-view
    safe here, before packing, so a replaced character can never widen a packed line (A5)."""

    def txt(value: object, empty: str = "?") -> str:
        return cell_text(value, unicode, empty, keep)

    flag = _flag(row)
    left = finite_number(row.get("lease_left_s"))
    reason = (f"lease expired {compact_age(-left)} ago" if flag == "!overdue" and left is not None and left < 0
              else "lease expired" if flag == "!overdue" else "caller process gone" if flag == "!gone"
              else "provider process still alive" if flag == "!orphan" else STALL_HINT if flag == "stall"
              else txt(row.get("alive_reason"), "liveness unknown") if flag == "?" else "caller alive")
    if not flag and left is not None and left > 0:
        reason = sep.join(("lease active", "caller alive", "provider liveness unknown"))
    fields = [f"ID {_short_id(row)}", f"flag {flag or 'none'} ({reason})", f"state {txt(row.get('state'))}",
              f"elapsed {compact_age(finite_number(row.get('elapsed_s')))}", f"started {timestamp_text(row.get('started_at'))}",
              "lease ?" if left is None else f"lease left {compact_age(left)}" if left >= 0
              else f"lease expired {compact_age(-left)} ago"]
    if "_lease_age_s" in row:
        age = finite_number(row["_lease_age_s"])
        fields.append("lease confirmed -" if age is None else f"lease confirmed {compact_age(age)} ago")
    lead = as_dict(row.get("lead"))
    tokens = as_dict(row.get("tokens"))
    fields += [f"profile {txt(row.get('profile'))}", f"peer {txt(row.get('peer'))}",
               f"model {txt(row.get('model'))}", f"effort {txt(row.get('effort'))}",
               f"lead {txt(lead.get('label'))} ({txt(lead.get('tool'))} {txt(lead.get('id'))})" if lead else "lead none",
               f"name {txt(row.get('name'))}", f"stream {txt(row.get('stream'))}",
               f"tokens in {format_count(tokens.get('input'))} out {format_count(tokens.get('output'))}" if tokens else "tokens ?"]
    if row.get("note"):
        fields.append(f"note {txt(row['note'])}")
    reasons = [txt(reason) for reason in cast(list[object], row.get("reasons") or []) if reason]
    if reasons:
        fields.append("reasons " + ", ".join(reasons))
    return fields


def _ask_lines(row: dict[str, Any], fields_width: int, text_width: int, unicode: bool = True, keep: str | None = None,
               sep: str = " | ", *, links: bool = False) -> list[str]:
    lines = pack_fields(_ask_fields(row, unicode, keep, sep), max(1, fields_width), sep)
    text = cell_text(row.get("ask_line_long"), unicode, "-", keep)
    wrapped = wrap_text(f"ask: {text}", max(1, text_width))
    if links and wrapped[0].startswith("ask:"):
        wrapped[0] = link_query(row, "ask") + wrapped[0][3:]
    return lines + wrapped


def running_order(running: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every running ask, overdue first, then by ask ID: the order of the uncapped RUNNING rows."""
    return sorted(running, key=lambda row: (row.get("state") != "overdue", str(row.get("_ask_id") or "")))


def compact_running(data: dict[str, Any], width: int, unicode: bool, keep: str | None = None, *,
                    rich: bool = False, paint: bool = False, links: bool = False,
                    adaptive: bool = False) -> tuple[list[str], int]:
    """Render the RUNNING header and capped table, and return the total before the cap."""
    glyphs = RICH_GLYPHS[unicode]

    running = ask_split(data)[0]
    head, total = running_head(data, running, unicode, keep)
    shown = running_order(running) if adaptive else running_order(running)[:RUNNING_CAP]  # overdue first (D1)
    flags = [_flag(row) for row in shown]
    flagged = any(flags)
    first = 1 if flagged else 0
    columns = (_RUNNING_FLAG, *_RUNNING_COLUMNS) if flagged else _RUNNING_COLUMNS
    values = [(_short_id(row), row.get("elapsed_s"), row.get("profile") or row.get("peer"),
               as_dict(row.get("lead")).get("label"), row.get("ask_line"), row.get("name")) for row in shown]
    table = [[column.format(value, unicode, keep)
              for column, value in zip(columns, (flag, *row) if flagged else row)]
             for flag, row in zip(flags, values)]
    painter = None
    if rich and table:
        marks = [_RUN_MARKS[flag] for flag in flags]
        marked = [[glyphs.get(glyph, "") + word, *row[first:]] for (glyph, word, _), row in zip(marks, table)]
        marked_columns = (_RUNNING_FLAG, *_RUNNING_COLUMNS)
        if (table_columns(marked, width - 1, marked_columns)[0] - 1
                >= table_columns(table, width - 1, columns)[0] - first):
            table, first = marked, 1
            columns = marked_columns
            painter = column_painter(0, [colour for _, _, colour in marks]) if paint else None
    if links:
        painter = query_painter(shown, first + 4, painter)
    rows = [" " + line for line in fit_table(table, width - 1, unicode, columns, paint=painter)]
    return [heading_rule(head, width, unicode, paint) if rich else head, *rows], total


def expanded_running(data: dict[str, Any], width: int, unicode: bool, keep: str | None, *,
                     rich: bool, paint: bool, links: bool, sizes: list[int] | None = None) -> list[str]:
    """`sizes` receives the line count of each ask, in the order printed."""
    glyphs = RICH_GLYPHS[unicode]
    sep = view_separator(unicode, rich)
    inner = max(1, width - 3)
    running, _, _ = ask_split(data)
    head, _ = running_head(data, running, unicode, keep)
    rows: list[str] = []
    for row in running:
        if rich:
            glyph, word, colour = _RUN_MARKS[_flag(row)]
            mark = glyphs.get(glyph) or word.strip()[:1]
            entry = _ask_lines(row, inner, inner, unicode, keep, sep, links=links)
            entry = rich_entry(paint_role(mark, colour) if paint else mark, entry)
        else:
            first, *rest = _ask_lines(row, width - 2, width, unicode, keep)
            entry = ["- " + first, *rest]
        rows.extend(entry)
        if sizes is not None:
            sizes.append(sum(map(len, rich_section_entries(head, entry, width, unicode, paint)[1])) if rich else len(entry))
    return rich_section(head, rows, width, unicode, paint) if rich else [head, *rows]
