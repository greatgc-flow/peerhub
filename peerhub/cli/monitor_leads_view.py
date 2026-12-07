"""Render compact and expanded monitor views of lead sessions."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text
from peerhub.cli.monitor_layout import (
    Column,
    LEAD_LABEL_COLS,
    RICH_GLYPHS,
    as_dict,
    cell_text,
    compact_age,
    dict_items,
    group_data,
    fit_table,
    format_count,
    heading_rule,
    view_separator,
    pack_fields,
    paint_role,
    rich_entry,
    rich_section,
    table_columns,
    timestamp_text,
    wrap_text,
)
from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.cli.profile_stats import compact_tokens
from peerhub.extensions.monitor_activity import LEAD_CONTEXT_MARK_PCT


LEADS_CAP = 3
_LEAD_LABEL = Column("lead", kind="text", max_width=LEAD_LABEL_COLS, missing="?")
_LEAD_MODEL = Column("model", kind="text", max_width=16)
_LEAD_COLUMNS = (_LEAD_LABEL, Column("state"), Column("age", right=True), Column("context"),
                 Column("running"), _LEAD_MODEL)
_LEAD_TITLE = Column("title", elastic_floor=12, kind="text", missing="")
_LEAD_TITLE_WITH_USAGE = replace(_LEAD_TITLE, elastic_floor=20)
_LEAD_GROWTH = Column("growth")
_LEAD_USAGE_COLUMNS = (Column("cache"), Column("output"), Column("start"))
METER_CELLS = 5  # the context meter of a LEADS row


def _leads_header(data: dict[str, Any], leads: list[dict[str, Any]]) -> str:
    """Count the displayed entries and matched sessions separately; a found session need not be confirmed alive.

    Keep read warnings before the session statistic so they survive a narrow frame. With no rows after an incomplete
    read the entry count stays `?`; an older payload with no read evidence must not claim zero sessions were found.
    """
    count = len(leads)
    read = as_dict(data.get("leads_read"))
    state = read.get("state")
    notes = [f"{format_count(read.get(key))} {words}" for key, words in (("unreadable", "unreadable"), ("not_read", "not read"))
             if (finite_number(read.get(key)) or 0) > 0]
    note = (" | partial" + (f" ({', '.join(notes)})" if notes else "") if state == "partial"
            else " | read failed" if state == "error" else "")
    if note and count == 0:
        return f"{FRAME_SECTIONS['leads']} ?{note}"
    header = f"{FRAME_SECTIONS['leads']} {count} {'entry' if count == 1 else 'entries'}{note}"
    sessions = sum(bool(as_dict(lead.get("session"))) for lead in leads)
    if sessions or state in {"read", "partial", "error"}:
        header += f" | {sessions} {'session' if sessions == 1 else 'sessions'} found"
    return header


def context_cell(pct: float | None, count: object, unicode: bool, *, meter: bool = False) -> str:
    if pct is not None:
        cell = f"ctx {int(pct)}%" + ("!" if pct >= LEAD_CONTEXT_MARK_PCT else "")
        return _ctx_meter(cell, pct, unicode) if meter else cell
    tokens = finite_number(count, overflow_is_missing=True)
    if tokens is not None and tokens >= 0:
        return f"ctx {int(tokens) // 1000}k" if tokens >= 1000 else f"ctx {int(tokens)}"
    return "ctx ?"


def _lead_context(item: dict[str, Any]) -> tuple[float | None, Any, Any, Any]:
    evidence = as_dict(item.get("_context_evidence"))
    if evidence:
        return finite_number(evidence.get("percent")), evidence.get("tokens"), evidence.get("window"), evidence.get("at")
    return finite_number(item.get("context_pct")), item.get("context_tokens"), item.get("context_window"), item.get("context_at")


def _lead_usage(item: dict[str, Any]) -> list[str]:
    if "session_start_tokens" not in item:
        return []
    read, write, output, start = (compact_tokens(finite_number(item.get(key), overflow_is_missing=True)) for key in
                                  ("cache_read_tokens", "cache_write_tokens", "output_tokens", "session_start_tokens"))
    return [f"cache r/w {read}/{write}", f"out {output}", f"start {start}"]


def _growth_cell(item: dict[str, Any]) -> str:
    growth = finite_number(item.get("context_growth"), overflow_is_missing=True)
    if growth is None or abs(growth) < 1000:
        return ""
    # Choose units before formatting to keep two significant figures and a short cell.
    amount = float(f"{growth / 1000:.2g}")
    if abs(amount) < 1000:
        return f"{amount:+g}k/call"
    amount /= 1000
    return f"{amount:+g}M/call" if abs(amount) < 1000 else ""


def _lead_cells(lead: dict[str, Any], now: float, unicode: bool, keep: str | None) -> list[str]:
    """label, state with the flag, age of the last activity, ctx, running asks, model, title (empty when unknown)."""
    label = _LEAD_LABEL.format(lead.get("label"), unicode, keep)
    run = f"{format_count(lead.get('running'))} run"
    item = as_dict(lead.get("session"))
    if not item:
        return [label, "-", "-", "-", run, "-", ""]
    known = cell_text(item.get("state"), unicode, "", keep)
    state = ("?" if item.get("alive") is None else "") + known if known else "?"  # the flag only on a known state
    active = finite_number(item.get("active_at"))
    model = re.sub(r"^claude-", "", clean_text(item.get("model") or ""))
    pct, tokens, _, _ = _lead_context(item)
    return [label, state, "-" if active is None else compact_age(now - active), context_cell(pct, tokens, unicode), run,
            _LEAD_MODEL.format(model or None, unicode, keep), _LEAD_TITLE.format(item.get("title"), unicode, keep)]


def _ctx_meter(cell: str, pct: float | None, unicode: bool) -> str:
    """The ctx cell with its meter (P21): `ctx ■■□□□ 46%`; a cell without a percent (`ctx 106k`, `ctx ?`) gets the
    meter without a value, and a lead without a session keeps its `-`."""
    if not cell.startswith("ctx "):
        return cell
    glyphs = RICH_GLYPHS[unicode]
    if pct is None:
        return f"ctx {glyphs['none'] * METER_CELLS} {cell[4:]}"
    filled = min(METER_CELLS, max(0, int(pct / 100 * METER_CELLS + 0.5)))
    return f"ctx {glyphs['on'] * filled}{glyphs['off'] * (METER_CELLS - filled)} {cell[4:]}"


def _lead_rows(lead: dict[str, Any], now: float | None, width: int, unicode: bool = True,
               keep: str | None = None, *, sep: str = " | ", meter: bool = False, paint: bool = False) -> list[str]:
    """Lay out the lead, process, context, asks and transcript fields.

    Show a meter for known occupancy. The rich view also reserves meter space for unknown occupancy.
    """

    def txt(value: object) -> str:
        return cell_text(value, unicode, "?", keep)

    head = [txt(lead.get("label")), f"{txt(lead.get('tool'))} {txt(lead.get('id'))}"]
    asks = [f"running {format_count(lead.get('running'))}", f"asks 24h {format_count(lead.get('asks_24h'))}",
            f"last ask {timestamp_text(lead.get('last_ask_at'))}"]
    item = as_dict(lead.get("session"))
    if not item:
        why = ("no session found (ended, or its Claude folder is not in PEERHUB_LEAD_DIRS)" if lead.get("tool") == "cc"
               else str(lead["registration_reason"]).replace("_", " ") if lead.get("registration_reason")
               else "no session (not a Claude Code lead)")
        return pack_fields([*head, why, *asks], width, sep)
    active = finite_number(item.get("active_at"))
    pct, raw_tokens, raw_window, context_at = _lead_context(item)
    tokens = finite_number(raw_tokens, overflow_is_missing=True)
    window = finite_number(raw_window, overflow_is_missing=True)
    if tokens is not None and window is not None and pct is not None:
        ctx = context_cell(pct, raw_tokens, unicode, meter=True) + f" ({format_count(raw_tokens)} / {format_count(raw_window)} tokens)"
    elif pct is not None or tokens is None:
        ctx = context_cell(pct, tokens, unicode, meter=True)
    else:
        ctx = f"ctx {format_count(raw_tokens)} (window unknown)"
    if meter and pct is None:
        ctx = _ctx_meter(ctx, pct, unicode)
    evidence = as_dict(item.get("_context_evidence"))
    if evidence.get("basis") == "last_call_input" and evidence.get("source") == "cx.rollout.token_count":
        reading = (f"{format_count(raw_tokens)} last-call input tokens"
                   if tokens is not None else "last-call input ?")
        window_detail = (f"{format_count(raw_window)} token reported window"
                         if window is not None else "window unknown")
        why = str(evidence.get("reason") or "").replace("_", " ")
        return pack_fields([*head, reading, window_detail, timestamp_text(context_at), *([why] if why else []), *asks],
                           width, sep)
    first = [*head, f"{txt(item.get('state'))} since {timestamp_text(item.get('state_since'))}",  # A-4: with the date
             "active ?" if active is None or now is None else f"active {compact_age(now - active)} ago",
             "alive" if item.get("alive") is True else "alive ?", f"pid {txt(item.get('pid'))}",
             f"entry {txt(item.get('entry'))}", f"claude {txt(item.get('version'))}",
             f"started {timestamp_text(item.get('started_at'), '%Y-%m-%d %H:%MZ')}"]
    second = [f"model {txt(item.get('model'))}", ctx + ("" if tokens is None and pct is None else f" at {timestamp_text(context_at)}"),
              *_lead_usage(item), *asks]
    if width >= 60 and (growth := _growth_cell(item)):
        with_growth = [*second, growth]
        if len(pack_fields(with_growth, width, sep)) == len(pack_fields(second, width, sep)):
            second = with_growth
    ref = item.get("_efficiency_ref")
    if isinstance(ref, str) and len(ref) + len("inspect ") <= width:
        second.append(f"inspect {ref}")
    third = [*([f"name {txt(item['name'])}"] if item.get("name") else []), f"cwd {txt(item.get('cwd'))}"]
    packed = [pack_fields(part, width, sep) for part in (first, second, third)]
    role = (None if not (meter and paint) else "dim" if pct is None
            else "bad" if pct >= LEAD_CONTEXT_MARK_PCT else None)
    if role:  # a meter cut off its `ctx` stays plain
        cells = ctx.split(" ")[1]
        for index, line in enumerate(packed[1]):
            at = line.find(f"ctx {cells} ")
            if at >= 0:
                packed[1][index] = line[:at + 4] + paint_role(cells, role) + line[at + 4 + len(cells):]
                break
    rows = [line for part in packed for line in part]
    for label, key in (("title", "title"), ("prompt", "prompt_line"), ("said", "said_line")):
        if item.get(key):
            rows.extend(wrap_text(f"{label}: {txt(item[key])}", width))
    return rows


def _activity_notes(data: dict[str, Any], width: int, sep: str = " | ") -> list[str]:
    """What the activity sample left out: a truncated sample, and why a workspace generation was not read."""
    rows: list[str] = []
    if data.get("truncated"):
        rows.extend(pack_fields([f"sample truncated: {format_count(data.get('scopes_total'))} scopes",
                           f"superseded not read {format_count(data.get('superseded_omitted'))}"], width, sep))
    if data.get("reason"):
        rows.extend(pack_fields([f"workspace generation: {clean_text(data['reason'])}"], width, sep))
    return rows


def compact_leads(groups: dict[str, Any], now: float, width: int, unicode: bool, keep: str | None = None, *,
                   rich: bool = False, paint: bool = False, adaptive: bool = False) -> tuple[list[str] | None, int]:
    """LEADS (header and at most LEADS_CAP rows of the leads with a session or a running ask, the total before the cap),
    or None when there is no such lead and the lead sessions were read completely. The rich view (P21) draws the head
    as a rule and the context as a meter, unless the meter would cost a column."""
    data = group_data(groups, "activity")
    leads = [lead for lead in dict_items(data.get("leads")) if lead.get("session") or (finite_number(lead.get("running")) or 0) > 0]
    header = _leads_header(data, leads)
    if not leads and as_dict(data.get("leads_read")).get("state") not in {"partial", "error"}:
        return None, 0
    shown = leads if adaptive else leads[:LEADS_CAP]
    table = [_lead_cells(lead, now, unicode, keep) for lead in shown]
    titled = any(row[-1] for row in table)
    table = [row if titled else row[:-1] for row in table]
    columns = (*_LEAD_COLUMNS, _LEAD_TITLE) if titled else _LEAD_COLUMNS
    items = [as_dict(lead.get("session")) for lead in shown]
    usage = [_lead_usage(item) for item in items]
    if any(usage):
        if titled:
            columns = (*_LEAD_COLUMNS, _LEAD_TITLE_WITH_USAGE)
        table = [[*row, *(fields or [""] * len(_LEAD_USAGE_COLUMNS))]
                 for row, fields in zip(table, usage)]
        columns = (*columns, *_LEAD_USAGE_COLUMNS)
    pcts = [_lead_context(item)[0] for item in items]
    metered = [[*row[:3], _ctx_meter(row[3], pct, unicode) if pct is not None or rich else row[3], *row[4:]]
               for row, pct in zip(table, pcts)]
    meters = table_columns(metered, width - 1, columns)[0] >= table_columns(table, width - 1, columns)[0]
    chosen = metered if meters else table
    growth = [_growth_cell(item) for item in items]
    if any(growth):
        extended = [[*row[:5], rate, *row[5:]] for row, rate in zip(chosen, growth)]
        extended_columns = (*columns[:5], _LEAD_GROWTH, *columns[5:])
        if table_columns(extended, width - 1, extended_columns)[0] == len(extended_columns):
            chosen, columns = extended, extended_columns

    def painter(index: int, col: int, text: str) -> str:
        if col != 3 or not text.startswith("ctx "):
            return text
        pct = pcts[index]
        if pct is None:  # no value: the meter is structure
            meter, _, value = text[4:].partition(" ")
            return f"ctx {paint_role(meter, 'dim')} {value}"
        return f"ctx {paint_role(text[4:], 'bad')}" if pct >= LEAD_CONTEXT_MARK_PCT else text

    rows = fit_table(chosen, width - 1, unicode, columns,
                  paint=painter if meters and paint else None)
    return [heading_rule(header, width, unicode, paint) if rich else header, *(" " + line for line in rows)], len(leads)


def expanded_leads(data: dict[str, Any], now: float | None, width: int, unicode: bool, keep: str | None, *,
                   rich: bool, paint: bool) -> list[str]:
    sep = view_separator(unicode, rich)
    leads = dict_items(data.get("leads"))
    rows: list[str] = []
    for lead in leads:
        entry = _lead_rows(lead, now, max(1, width - 3) if rich else width, unicode, keep,
                           sep=sep, meter=rich, paint=paint)
        rows.extend(rich_entry("", entry) if rich else entry)
    rows.extend(_activity_notes(data, max(1, width - 1) if rich else width, sep))
    head = _leads_header(data, leads)
    return rich_section(head, rows, width, unicode, paint) if rich else [head, *rows]


def rich_leads(data: dict[str, Any], now: float | None, width: int, unicode: bool, paint: bool,
               keep: str | None) -> list[str]:
    return expanded_leads(data, now, width, unicode, keep, rich=True, paint=paint)


def plain_leads(data: dict[str, Any], now: float | None, width: int, unicode: bool, keep: str | None) -> list[str]:
    return expanded_leads(data, now, width, unicode, keep, rich=False, paint=False)
