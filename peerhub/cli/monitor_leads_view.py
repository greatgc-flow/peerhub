"""Render compact and expanded monitor views of lead sessions."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, cast

from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text
from peerhub.cli.monitor_layout import (
    Column,
    LEAD_LABEL_COLS,
    RICH_GLYPHS,
    as_dict,
    ascii_text,
    cell_text,
    cell_width,
    compact_age,
    dict_items,
    group_data,
    fit_table,
    fit_text,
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
from peerhub.cli.monitor_legend import FRAME_SECTIONS, LEAD_COUNT_LEGEND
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
        folders = read.get("folders")
        if isinstance(folders, int) and not isinstance(folders, bool) and folders > 0:
            noun = "folder" if folders == 1 else "folders"
            header += f" in {folders} Claude {noun}" if state == "read" else f" in {folders} attempted Claude {noun}"
    return header


def _no_leads_hint(data: dict[str, Any]) -> str | None:
    """After a full read that found no lead, name how many Claude folders were read: sessions of another
    CLAUDE_CONFIG_DIR are invisible until PEERHUB_LEAD_DIRS lists it. None without a folder count (older payloads)."""
    read = as_dict(data.get("leads_read"))
    folders = read.get("folders")
    if read.get("state") != "read" or not isinstance(folders, int) or isinstance(folders, bool) or folders < 1:
        return None
    noun = "folder" if folders == 1 else "folders"
    return f"{FRAME_SECTIONS['leads']} none in {folders} Claude {noun} | others: PEERHUB_LEAD_DIRS"


def format_token_count(value: object) -> str:
    """Format a token count in the leads view's compact thousands form (`999`, `84k`)."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return "?"
    return f"{value:,}" if value < 1000 else f"{value // 1000}k"


def paint_context_cell(text: str, pct: float | None) -> str:
    """Paint a `ctx ...` cell using the monitor's context roles."""
    if not text.startswith("ctx "):
        return text
    if pct is None:  # no value: the meter is structure
        meter, _, value = text[4:].partition(" ")
        return f"ctx {paint_role(meter, 'dim')} {value}"
    return f"ctx {paint_role(text[4:], 'bad')}" if pct >= LEAD_CONTEXT_MARK_PCT else text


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
    """LEADS (header and at most LEADS_CAP rows of the leads with a session or a running ask, the total before the cap);
    with no such lead after a complete read, one line naming the Claude folders read, or None without that count. The rich view (P21) draws the head
    as a rule and the context as a meter, unless the meter would cost a column."""
    data = group_data(groups, "activity")
    leads = [lead for lead in dict_items(data.get("leads")) if lead.get("session") or (finite_number(lead.get("running")) or 0) > 0]
    header = _leads_header(data, leads)
    if not leads and as_dict(data.get("leads_read")).get("state") not in {"partial", "error"}:
        hint = _no_leads_hint(data)
        return None if hint is None else [heading_rule(hint, width, unicode, paint) if rich else hint], 0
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
        if col != 3:
            return text
        return paint_context_cell(text, pcts[index])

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
    if as_dict(data.get("_lead_tally")).get("coverage") == "partial":
        rows.extend(wrap_text(LEAD_COUNT_LEGEND, max(1, width - 1) if rich else width))
    head = _leads_header(data, leads)
    return rich_section(head, rows, width, unicode, paint) if rich else [head, *rows]


def rich_leads(data: dict[str, Any], now: float | None, width: int, unicode: bool, paint: bool,
               keep: str | None) -> list[str]:
    return expanded_leads(data, now, width, unicode, keep, rich=True, paint=paint)


def plain_leads(data: dict[str, Any], now: float | None, width: int, unicode: bool, keep: str | None) -> list[str]:
    return expanded_leads(data, now, width, unicode, keep, rich=False, paint=False)


SESSIONS_CAP = 6  # active and idle SESSIONS rows of the compact and adaptive frames (design 08 D1)
_LIVE = ("active", "idle")
_UNREGISTERED_REASONS = frozenset({"no_registered_session", "missing_registration", "ambiguous_registration"})
PARTIAL_LOOKUP_REASONS = frozenset({"thread_index_unavailable", "thread_index_schema"})


@dataclass
class SessionBlock:
    """SESSIONS by liveness (design 08 D2): the live rows, then the retained and unregistered rows behind their folds.

    Each row is `(id, text)` with the id `actor:<public id>`. An actor without a `liveness` field (an older payload)
    is listed as before, with its stored state."""
    heading: str
    shown: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    retained: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    lost: int = 0
    unregistered: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    partial: bool = False
    leads: tuple[int, int] | None = None  # (busy, total) registered live leads; None for an older payload
    note: str = ""
    # The live viewport's retained paging (design 08 D3): the store's retained total and LOST count once a page was
    # read, and whether the read's session sample stopped before the store's end while no page was read yet.
    retained_total: int | None = None
    retained_lost: int | None = None
    retained_more: bool = False

    def _lost_tail(self) -> str:
        lost = max(self.lost, self.retained_lost or 0)
        return f" ({lost} LOST)" if lost else ""

    def retained_fold(self) -> str:
        """`+108 retained (3 LOST)`; `+? retained` when the live read's sample holds none but stopped before the
        store's end (the viewport pages them in); empty otherwise."""
        count = max(len(self.retained), self.retained_total or 0)
        if count:
            return f"+{count} retained{self._lost_tail()}"
        return f"+? retained{self._lost_tail()}" if self.retained_more else ""

    def retained_heading(self) -> str:
        """`108 retained`, or `retained 100/108 loaded` while the store holds more rows than the view loaded."""
        loaded = len(self.retained)
        if self.retained_total is not None and loaded < self.retained_total:
            return f"retained {loaded}/{self.retained_total} loaded{self._lost_tail()}"
        if self.retained_total is None and self.retained_more:
            return f"retained {loaded}/? loaded{self._lost_tail()}"
        return f"{max(loaded, self.retained_total or 0)} retained{self._lost_tail()}"

    def unregistered_fold(self) -> str:
        """`+8 unregistered leads`, or `+? unregistered leads (lookup partial)`; empty without either."""
        return f"+{self.unregistered_heading()}" if self.partial or self.unregistered else ""

    def unregistered_heading(self) -> str:
        if self.partial:
            return "? unregistered leads (lookup partial)"
        return f"{len(self.unregistered)} unregistered {'lead' if len(self.unregistered) == 1 else 'leads'}"

    def lines(self) -> list[str]:
        """Every row, the retained and unregistered ones under their headings, as static `--expand` lists them."""
        lines = [self.heading, *(text for _, text in self.shown)]
        for heading, rows in ((self.retained_heading(), self.retained), (self.unregistered_heading(), self.unregistered)):
            if rows or (rows is self.unregistered and self.partial):
                lines.extend([heading, *(text for _, text in rows)])
        if self.note:
            lines.append(self.note)
        return lines


def _unique_labels(actors: list[dict[str, Any]]) -> dict[int, str]:
    """`review#3fa2`: a label shared by two shown rows gains the first four characters of the public id,
    lengthened until the labels differ."""
    labels: dict[int, str] = {}
    by_label: dict[str, list[dict[str, Any]]] = {}
    for item in actors:
        by_label.setdefault(clean_text(item.get("label") or "?"), []).append(item)
    for label, items in by_label.items():
        if len(items) < 2:
            continue
        keys = [str(item.get("id") or "") for item in items]
        size = 4
        while size < max(map(len, keys)) and len({key[:size] for key in keys}) < len(keys):
            size += 1
        labels.update((id(item), f"{label}#{key[:size]}") for item, key in zip(items, keys))
    return labels


def session_block(data: dict[str, Any], now: float, width: int, unicode: bool, keep: str | None) -> SessionBlock | None:
    """The SESSIONS block of the context group, or None when the group carries no actor list."""
    if "actors" not in data:
        return None
    actors = dict_items(data["actors"])
    wide = width >= 79
    block = SessionBlock("SESSIONS [Tokens]        CTX used/limit     STATE         AGE       MODEL" if wide
                         else "SESSIONS [Tokens] CTX used/limit")
    graded = any("liveness" in item for item in actors)

    def unregistered(item: dict[str, Any]) -> bool:
        return item.get("role") == "lead" and item.get("liveness") not in _LIVE and (
            item.get("state") == "unregistered" or item.get("reason") in _UNREGISTERED_REASONS | PARTIAL_LOOKUP_REASONS)

    live = [item for item in actors if not graded or item.get("liveness") in _LIVE]
    live.sort(key=lambda item: graded and item.get("liveness") != "active")
    others = [item for item in actors if graded and item.get("liveness") not in _LIVE]
    labels = _unique_labels([*live, *(item for item in others if unregistered(item))])
    positions = {id(item): index for index, item in enumerate(actors)}
    owners = {str(owner.get("id")): owner for item in actors if item.get("role") == "peer"
              for owner in [as_dict(item.get("lead"))] if owner}
    owners.update((str(item.get("id")), item) for item in actors if item.get("role") == "lead" and item.get("id"))
    shared = _unique_labels(list(owners.values()))
    owner_labels = {key: shared.get(id(owner)) or clean_text(owner.get("label") or "?") for key, owner in owners.items()}

    def row(item: dict[str, Any], state: str) -> tuple[str, str]:
        key = str(item.get("id") or positions[id(item)])
        owner = as_dict(item.get("lead")).get("id") if item.get("role") == "peer" else None
        return f"actor:{key}", _actor_line(item, labels.get(id(item)), state, now, width, unicode, keep,
                                           owner_labels.get(str(owner)) if owner is not None else None)

    for item in live:
        state = ("ACTIVE" if item.get("liveness") == "active" else "idle") if graded else clean_text(item.get("state") or "?")
        block.shown.append(row(item, state))
    for item in others:
        if unregistered(item):
            block.unregistered.append(row(item, clean_text(item.get("state") or "?")))
        else:
            lost = item.get("liveness") == "lost"
            block.lost += lost
            block.retained.append(row(item, "LOST" if lost else "-"))
    coverage = data.get("lead_coverage")
    if graded:
        leads = [item for item in live if item.get("role") == "lead"]
        block.leads = (sum(item.get("liveness") == "active" for item in leads), len(leads))
        block.partial = (any(item.get("reason") in PARTIAL_LOOKUP_REASONS for item in others if unregistered(item))
                         or (isinstance(coverage, dict) and (cast(dict[str, Any], coverage).get("state") not in {"read", None}
                                                             or bool(cast(dict[str, Any], coverage).get("unreadable"))
                                                             or bool(cast(dict[str, Any], coverage).get("not_read")))))
    if not actors and coverage is None:
        block.note = " context evidence unavailable"
    elif as_dict(data.get("_lead_tally")).get("coverage") == "partial":
        block.note = LEAD_COUNT_LEGEND
    page = data.get("retained_page")  # set by the live loop only; static output never pages
    if isinstance(page, dict):
        total, lost = cast(dict[str, Any], page).get("total"), cast(dict[str, Any], page).get("lost")
        block.retained_total = total if type(total) is int else None
        block.retained_lost = lost if type(lost) is int else None
        block.retained_more = block.retained_total is None and data.get("truncated") is True
    return block


def _actor_line(actor: dict[str, Any], unique: str | None, state: str, now: float, width: int, unicode: bool,
                keep: str | None, owner: str | None = None) -> str:
    """A peer row ends with ` @lead` (#950): after the model when wide, after the pair when the full label still fits."""
    role = str(actor.get("role") or "?")
    label = f"{role} {unique or clean_text(actor.get('label') or '?')}"
    suffix = f" @{owner}" if owner else ""
    if not unicode:
        label, suffix = ascii_text(label, keep), ascii_text(suffix, keep)

    used, limit = format_token_count(actor.get("used_tokens")), format_token_count(actor.get("limit_tokens"))
    pair = f"{used}/{limit}"
    basis = actor.get("basis")
    if actor.get("limit_source") == "catalog" and role == "peer":
        pair += " catalog"
    elif used != "?" and basis == "last_call_input":
        pair += " input"
    elif used != "?" and (basis in {"estimate", "estimated", "occupancy_estimate"} or role == "lead"):
        pair += " est"
    label_width = 23 if width >= 79 else max(1, width - cell_width(pair) - 3)
    if unique and cell_width(label) > label_width:
        name, mark, short_id = label.rpartition("#")
        label = fit_text(name, label_width - cell_width(short_id) - 1, unicode) + mark + short_id
    if width >= 79:
        label = fit_text(label, label_width, unicode)
        model = clean_text(as_dict(actor.get("binding")).get("model") or "?")
        observed = finite_number(actor.get("observed_at"))
        if observed is None:
            observed = finite_number(as_dict(actor.get("activity")).get("last_seen"))
        age = compact_age(max(0, now - observed) if observed is not None else None)
        return f" {label}{' ' * (24 - cell_width(label))}{pair:<18} {fit_text(state, 13, unicode):<13} {age:<9} {model}{suffix}"
    if cell_width(label) + cell_width(pair) + cell_width(suffix) + 3 > width:
        suffix = ""
    label = fit_text(label, label_width, unicode)
    return f" {label}  {pair}{suffix}"
