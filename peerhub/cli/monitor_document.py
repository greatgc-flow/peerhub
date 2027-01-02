"""The monitor document (design 08 D3): every row of every selected group, with a stable id, after folding.

The screen is a window onto the document. Height fitting only chooses the default folds; a data row it hides is
counted by a fold line or by its block's heading.

API (package D's viewport builds on it):

- `Row(id, group, kind, text, fold=None)`. `kind` is `heading`, `row`, `fold`, `action` (reserved: `[?]`, `[DB]`
  and `[Tokens]` are opened from the heading line that carries them) or `note` (a hint, legend or notice line that
  is not a focus target and gives way first). `fold` is `"closed"` on a fold line and on the heading of a block
  folded down to its heading, `"open"` on an expanded block's heading. `page_pending` marks a retained heading with
  more rows to read, even when the heading text is clipped.
- Ids are scoped and never parsed from text: `head:attn` and `head:status` (the two header lines), `head:<group>`,
  `pool:<peer>:<pool_ref>`, `ask:<ask id>`, `actor:<public id>`, `fold:<group>`. A further line of the same entry
  appends `#<n>` (`pool:cc:quota:cc:C-7D#1`). Lines without a source id read `line:<group>:<n>`, which is stable
  only while the block keeps its rows; the multi-line asks of `--expand` use these.
- Groups, in display order: `header`, `system`, `pools`, `running`, `sessions`, `retained`, `unregistered`,
  `recent`, `leads`, `tokens`; `--expand` adds `detail:<group id>` blocks and `coverage`. The adaptive layout adds
  `usable` (without a RECENT block), `accounts` (above TOKENS), `detail:<group id>` blocks and `coverage`.
- `build_document(payload, facts, *, layout, width, height=None, folds=None, ...) -> list[Row]`. `layout` is
  `compact`, `adaptive` or `expand`. `width` is the terminal width. With `height` (the terminal height in rows) the
  adaptive layout closes blocks in `SHRINK_ORDER` until the document fits `height - FRAME_TRAILING_ROWS
  - FOOTER_ROWS` rows or every block is at its floor; with `None` only the caps apply. The compact layout is the
  printed frame of pipes and snapshots: it has no footer, always fits `COMPACT_MAX_LINES` rows and
  `COMPACT_MAX_BYTES` bytes (file links give way first), and past the floors closes blocks to their headings, then
  drops them, in `COMPACT_SHRINK_ORDER`. Its fold lines keep the released `+2 more (--expand)` text.
  `--expand` opens every fold and never fits a height, except with `bounded=True`: a frame printed at `height`
  without a viewport keeps the height's caps and is the top of the document, cut at whole entries (`_cut`). A bounded
  adaptive frame has no footer and leaves out its closed tail blocks with one hint line (`_print_adaptive`).
  `folds` maps a group to True (open) or False (closed) and wins over the caps and the height fit. `notes` in
  `SHRINK_ORDER` stands for the `note` rows of every block.
- `document_lines(rows)` is the static text; the renderer prints it for the compact pipe and for piped and snapshot
  `--expand`. The live viewport (package D) paints a window of the adaptive or expand document.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from peerhub.cli.monitor_compact import (
    BLOCK_ORDER, COMPACT_MAX_BYTES, COMPACT_MAX_LINES, COMPACT_WIDTH, CompactFrame, FrameFacts,
    build_frame, frame_bytes,
)
from peerhub.cli.monitor_expanded import detail_blocks, detail_sections
from peerhub.cli.diag_plan_view import decision_cells, decision_context
from peerhub.cli.monitor_format import omitted_pool_label
from peerhub.cli.monitor_layout import (
    FILE_HYPERLINK, FRAME_TRAILING_ROWS, fit_bytes, fit_frame_line, group_data, hidden_lines, overflow,
    wrap_text,
)
from peerhub.cli.monitor_leads_view import LEADS_CAP, SESSIONS_CAP, SessionBlock
from peerhub.cli.monitor_recent_view import RECENT_CAP, recent_asks
from peerhub.cli.monitor_running_view import RUNNING_CAP, ask_split, expanded_running, running_order
from peerhub.cli.profile_cost_view import RATE_NOTE, cost_details
from peerhub.core.text import clean_text

LAYOUTS = ("compact", "adaptive", "expand")
FOOTER_ROWS = 1  # the viewport's one-line footer
# Height is given back in this order: hints first, then retained and RECENT, RUNNING last. POOLS is not in it: it is
# open by default in every layout and only the user's fold closes it (owner 2026-12-12, R-monitor-pools-open).
SHRINK_ORDER = ("notes", "retained", "unregistered", "recent", "system", "sessions", "running")
# The adaptive layout first closes its tail: the detail groups from the bottom up (`details` stands for every
# `detail:<group id>` block), ACCOUNTS, TOKENS and LEADS. A failed group keeps its first entry, ACCOUNTS its problem
# accounts. A frame printed without a viewport leaves out a closed tail block and counts its rows in one hint line.
ADAPTIVE_TAIL = ("details", "tokens", "leads")
ADAPTIVE_SHRINK_ORDER = ("decision_details", *ADAPTIVE_TAIL, *SHRINK_ORDER, "decide")
# The compact frame (pipes and snapshots) gives back the alerts, then the tail blocks (rows, then the block),
# and keeps its hints until SYSTEM is down to its heading, as the released frame did.
COMPACT_TAIL = ("tokens", "leads")
COMPACT_SHRINK_ORDER = ("decision_details", "alerts", *COMPACT_TAIL, "retained", "unregistered", "recent", "system", "notes", "empty",
                        "sessions", "running")
# The compact caps (D1 table), in entries. POOLS has none: it opens whole (owner 2026-12-12).
CAPS: dict[str, int] = {"running": RUNNING_CAP, "sessions": SESSIONS_CAP, "recent": RECENT_CAP,
                        "retained": 0, "unregistered": 0, "leads": LEADS_CAP}
# The entries a block keeps under the height fit: one row and its fold line, or the heading with its count.
FLOORS: dict[str, int] = {"running": 1, "sessions": 1}
_GROUP_OF = {"actors": "sessions"}


@dataclass(frozen=True)
class Row:
    id: str
    group: str
    kind: str  # heading | row | fold | action | note
    text: str
    fold: str | None = None
    page_pending: bool = False
    details: tuple[str, ...] = ()


@dataclass
class _Block:
    group: str
    head: list[Row]
    units: list[list[Row]]  # an entry (a pool family, an ask) is shown or folded whole
    notes: list[Row] = field(default_factory=list[Row])  # hints after the entries
    tail: list[Row] = field(default_factory=list[Row])  # compact POOLS: the gap line, shown and dropped with the rows
    top: list[Row] = field(default_factory=list[Row])  # hints right under the heading (the USABLE line of RECENT)
    hidden: int = 0  # rows counted by the block that the read did not load
    noun: str = ""
    fold_text: Callable[[list[list[Row]], int], str] | None = None
    shown: int = 0
    zero_fold: bool = False  # keep the fold line when no entry is shown (retained, unregistered)
    open_head: Row | None = None  # the heading an opened retained or unregistered block gains
    cap: int | None = None  # the entries the compact caps admit, when the block computes them itself
    user: bool | None = None  # the user's fold state: True open, False closed
    counted: bool = True  # False: the compact frame cuts the block without a fold line (RECENT, TOKENS)
    floor: int | None = None  # the entries the height fit keeps, when the block sets them itself (FLOORS otherwise)

    compact_units: list[list[Row]] | None = None

    def fold(self) -> Row | None:
        rest = self.units[self.shown:]
        count = sum("#" not in row.id for unit in rest for row in unit) + self.hidden
        if not count or not self.counted or (not self.shown and not self.zero_fold and self.head):
            return None
        text = self.fold_text(rest, count) if self.fold_text else f"+{count} {self.noun}"
        return Row(f"fold:{self.group}", self.group, "fold", text, "closed")

    def rows(self) -> list[Row]:
        head = self.head
        if head and self.user is True:
            head = [replace(head[0], fold="open"), *head[1:]]
        elif head and not self.shown and self.units:
            head = [replace(head[0], fold="closed"), *head[1:]]
        fold = self.fold()
        return [*head, *self.top, *(row for unit in self.units[:self.shown] for row in unit),
                *([fold] if fold else []), *self.notes, *(self.tail if self.shown else [])]


def frame_columns(width: int, compact: bool) -> int:
    """The frame's line width: the terminal's autowrap column stays free; only the compact frame has a width cap."""
    return max(1, min(COMPACT_WIDTH, width) - 1) if compact else max(0, width - 1)


def build_document(payload: dict[str, Any], facts: FrameFacts, *, layout: str, width: int, height: int | None = None,
                   folds: Mapping[str, bool] | None = None, rich: bool = False, paint: bool = False,
                   unicode: bool = True, keep: str | None = None, section_details: bool = True,
                   bounded: bool = False) -> list[Row]:
    """Build the monitor document for `layout` (see the module docstring). `bounded`: an `--expand` or adaptive frame
    printed at `height` without a viewport (a live frame without a key reader, a terminal snapshot); it is cut to
    fit."""
    if layout not in LAYOUTS:
        raise ValueError(f"unknown monitor layout: {layout}")
    expand, adaptive, compact = layout == "expand", layout == "adaptive", layout == "compact"
    if expand and not bounded:
        height = None  # --expand is complete at any height; the viewport scrolls it
    folds = dict(folds or {})
    # POOLS opens by default in every layout; only the user's fold closes it (owner 2026-12-12, R-monitor-pools-open). As an open
    # block it carries `fold="open"`, so Left and `e` (collapse all) close it like any block the user opened.
    folds.setdefault("pools", True)
    target = frame_columns(width, compact)
    pool_width = max(int(compact), width - 1)
    details = detail_sections(payload, facts) if expand or adaptive else None
    frame = build_frame(payload, facts, rich=rich, paint=paint, unicode=unicode, width=target, height=height,
                        keep=keep, expand=expand, pool_width=pool_width,
                        adaptive=adaptive)

    def fit(line: str, columns: int = target) -> str:
        return fit_frame_line(line, columns, unicode, keep)

    header = [Row("head:attn", "header", "heading", fit(frame.verdict),
                  details=tuple(fit(line) for line in frame.alert_details)),
              Row("head:status", "header", "heading", fit(frame.header[0]),
                  details=("DB detail", fit(f"source  {frame.db_source}"), *(fit(line) for line in frame.db_details))),
              *(_lines("header", [fit(line) for line in frame.db_details], "note", "db") if expand else []),
              # a stopped refresh keeps its alerts ahead of the blocks in the compact frame
              *_lines("header", [fit(line) for line in frame.alerts or []],
                      "heading" if compact and frame.stopped else "note", "alerts")]
    if frame.pools is None:
        header.extend(_lines("header", [fit(part) for line in frame.pool_facts for part in wrap_text(line, target)],
                             "note", "facts"))
    blocks = _blocks(frame, facts, fit, target=target, pool_width=pool_width, expand=expand,
                     compact=compact, unicode=unicode, keep=keep)
    board: dict[str, Any] | None = payload.get("_decision_board")
    if board is not None and (board["families"] or board.get("unavailable")):
        system_end = next((index + 1 for index, block in enumerate(blocks) if block.group == "system"), 0)
        blocks.insert(system_end, _decision_block(board, fit, target, expand=expand))
    if adaptive and details:
        _adaptive_blocks(blocks, payload, facts, details, frame, fit, rich=rich, paint=paint, unicode=unicode,
                         target=target, height=height, keep=keep)
    dense = not expand and frame.pools is not None and frame.running is not None
    for block in blocks:
        if dense and block.group in {"recent", "tokens", "leads"}:
            block.cap = 0
        if dense and block.group.startswith("detail:"):
            block.cap = block.floor or 0
        block.user = folds.get(block.group)
        block.shown = _initial(block, expand=expand)
    if compact:
        limit = COMPACT_MAX_LINES if height is None else min(COMPACT_MAX_LINES, height - FRAME_TRAILING_ROWS)
        return _fit_compact(blocks, header, limit, unicode=unicode)
    tail = [Row("line:coverage", "coverage", "note", fit(details.footer))] if details and (expand or not dense) else []
    if height is not None and adaptive:  # a frame printed without a viewport has no footer
        limit = height - FRAME_TRAILING_ROWS - (0 if bounded else FOOTER_ROWS + len(tail))

        def fits() -> bool:
            gone = sum(len(block.rows()) for block in blocks if bounded and _gone(block))
            return _size(blocks, header) - gone + int(gone > 0) <= limit

        _fit_height(blocks, header, fits, ADAPTIVE_SHRINK_ORDER)
        if bounded:
            return _print_adaptive(header, blocks, tail, height - FRAME_TRAILING_ROWS, fit=fit, width=target,
                                   unicode=unicode)
    extra = (_detail_rows(payload, facts, details, rich=rich, paint=paint, unicode=unicode, target=target,
                          height=height, keep=keep, section_details=section_details, fit=fit)
             if details and expand else [])
    if bounded and height is not None and expand:
        limit = height - FRAME_TRAILING_ROWS
        # Cost rows can fold to leave room for the existing detail sections and a plain Guide trailer.
        cost_room = limit - len(extra) - len(tail) - int(not payload.get("_guide_url"))
        _fit_height(blocks, header, lambda: _size(blocks, header) <= cost_room, ("decision_details",))
        priority = [block for block in blocks if block.group in {"system", "pools", "decide"}]

        def priority_fits() -> bool:
            # The cut can drop header and pool evidence without losing their rows.
            return len(header[:2]) + sum(row.kind != "note" or block.group == "decide"
                                         for block in priority for row in block.rows()) <= limit

        _fit_height(blocks, header, priority_fits, ("decide",))
        _fold_retained(blocks, header, limit)
        if _size(blocks, header) > limit:
            for block in blocks:
                if block.group == "system" and block.user is None:
                    block.shown = 0
        return _cut(header, blocks, extra, tail, limit, fit=fit, width=target, unicode=unicode,
                    shorten=_shorten_recent(blocks, frame, facts, fit) if expand else None)
    return [*header, *(row for block in blocks for row in block.rows()), *extra, *tail]


def document_lines(rows: Sequence[Row]) -> list[str]:
    """The static text of a document: every row, as pipes and snapshots print it."""
    return [row.text for row in rows]


def _lines(group: str, lines: Sequence[str], kind: str = "row", name: str = "") -> list[Row]:
    prefix = f"line:{group}:{name}" if name else f"line:{group}:"
    return [Row(f"{prefix}{index}", group, kind, line) for index, line in enumerate(lines)]


def _heading(group: str, line: str) -> Row:
    return Row(f"head:{group}", group, "heading", line)


def _blocks(frame: CompactFrame, facts: FrameFacts, fit: Callable[..., str], *, target: int, pool_width: int,
            expand: bool, compact: bool, unicode: bool, keep: str | None) -> list[_Block]:
    blocks: list[_Block] = []
    activity = group_data(facts.groups, "activity")

    def counted(noun: str) -> Callable[[list[list[Row]], int], str] | None:
        """The compact frame's fold line, as the released pipe printed it: `+2 more (--expand)`."""
        return (lambda _rest, count: overflow(count, noun, target, unicode)) if compact else None

    for key in BLOCK_ORDER:
        group = _GROUP_OF.get(key, key)
        if key == "pools":
            blocks.extend(_pool_block(frame, fit, target=target, pool_width=pool_width, compact=compact,
                                      unicode=unicode))
        elif key == "actors":
            blocks.extend(_session_blocks(frame.sessions, fit, counted("sessions")))
        elif key in {"running", "recent"} and (lines := getattr(frame, key)):
            notes = frame.recent_notes if key == "recent" else 0
            head = [_heading(group, fit(lines[0]))]
            body = [fit(line) for line in lines[1 + notes:]]
            asks = (running_order(ask_split(activity)[0]) if key == "running" else recent_asks(activity, facts.groups))
            ids = [f"ask:{row['_ask_id']}" for row in asks if row.get("_ask_id")]
            units = ([[Row(ask_id, group, "row", line)] for ask_id, line in zip(ids, body)]
                     if not expand and len(ids) == len(asks) == len(body) else [[row] for row in _lines(group, body)])
            if key == "running" and expand and frame.running_sizes:
                parts = _lines(group, body)
                start = len(parts) - sum(frame.running_sizes)  # the lines of a wrapped heading
                head, units = [*head, *parts[:start]], list[list[Row]]()
                for size in frame.running_sizes:
                    units.append(parts[start:start + size])
                    start += size
            block = _Block(group, head, units, noun=key, fold_text=counted("more" if key == "running" else key))
            block.top = _lines(group, [fit(line) for line in lines[1:1 + notes]], "note", "usable")
            block.counted = not (compact and key == "recent")
            if key == "running":
                for ask, unit in zip(asks, units if not expand else []):
                    lines = expanded_running({"asks": [ask]}, target, unicode, keep,
                                             rich=False, paint=False, links=False)
                    unit[0] = replace(unit[0], details=tuple(fit(line) for line in lines))
                if not units and frame.running_total > 0:
                    block.head[0] = replace(block.head[0], text=fit(head[0].text.rstrip(" ─-") + " [Enter for details]"),
                                            details=(f"{frame.running_total} running",
                                                     "Individual runs are unavailable in this read."))
                block.hidden = 0 if expand else max(0, frame.running_total - len(units))
                if frame.running_hint and units:
                    block.notes.extend(_lines(group, [fit(frame.running_hint)], "note", "hint"))
            elif frame.usable:
                block.top = _lines(group, [fit(line) for line in frame.usable], "note", "usable")
            blocks.append(block)
        elif key == "system" and frame.system:
            lines = [fit(line) for line in frame.system]
            blocks.append(_Block(group, [_heading(group, lines[0])], [[row] for row in _lines(group, lines[1:])],
                                 cap=0))
        elif key in {"leads", "tokens"} and (lines := getattr(frame, key)):
            block = _Block(group, [_heading(group, fit(lines[0]))],
                           [[row] for row in _lines(group, [fit(line) for line in lines[1:]])], noun=key,
                           fold_text=counted(key), counted=not (compact and key == "tokens"))
            if key == "leads" and not expand:
                block.hidden = max(0, frame.leads_total - len(block.units))
            blocks.append(block)
    return blocks


def _pool_block(frame: CompactFrame, fit: Callable[..., str], *, target: int,
                pool_width: int, compact: bool = False, unicode: bool = True) -> list[_Block]:
    if frame.pools is None:
        return []
    head_lines = frame.pools if frame.pool_entries else frame.pools[:1]
    head = [replace(_heading("pools", fit(head_lines[0], pool_width)),
                    details=tuple(fit(part) for line in frame.pool_details.get("head:pools", ())
                                  for part in wrap_text(line, target))),
            *_lines("pools", [fit(line, pool_width) for line in head_lines[1:]], "note", "head")]
    units = [[Row(row_id, "pools", "note" if "#" in row_id else "row", fit(line, pool_width),
                  details=tuple(fit(part) for detail in frame.pool_details.get(row_id, ())
                                for part in wrap_text(detail, target)))
              for row_id, line in zip(ids, entry)]
             for ids, entry in zip(frame.pool_ids, frame.pool_entries)]
    block = _Block("pools", head, units, zero_fold=True, fold_text=lambda rest, count: f"+{count} {omitted_pool_label(count, len(rest))}")
    if compact and frame.pool_family_sizes:  # the compact frame lists the capped families; the fold counts the rest
        block.hidden = max(0, frame.pools_total - sum("#" not in row.id for unit in units for row in unit))
        families = len(frame.pool_family_sizes)
        block.fold_text = lambda rest, count: overflow(
            count, omitted_pool_label(count, families - block.shown), target, unicode)
    notes = [] if frame.pool_entries else frame.pools[1:]
    gap = [fit(line) for line in frame.pool_gap]
    block.notes = _lines("pools", [*(fit(line) for line in notes),
                                   *(fit(part) for line in frame.pool_facts for part in wrap_text(line, target))],
                         "note", "note")
    if compact:
        block.tail = _lines("pools", gap, "note", "gap")
    else:  # its own id: a bounded cut keeps the gap with the pool rows
        block.notes.extend(_lines("pools", gap, "note", "gap"))
    return [block]


def _decision_block(board: Mapping[str, Any], fit: Callable[..., str], width: int, *, expand: bool) -> _Block:
    group = "decide"
    narrow = width < 78
    head = "DECIDE profile@effort   score cost/task  time  pool   left      pace  now"
    compact: list[list[Row]] = []
    detailed: list[list[Row]] = []
    for family in board["families"]:
        peer = clean_text(family["peer"])
        for index, candidate in enumerate(family["candidates"] if expand else family["candidates"][:1]):
            label, score, cost, elapsed, pool, left, pace, reason = decision_cells(candidate)
            mark = "*" if candidate["state"] == "winner" else " "
            prefix = f" {peer} {mark}" if index == 0 else " " * (len(peer) + 3)
            line = f"{prefix} {label:<14} {score:>5} {cost:>8} {elapsed:>5} {pool:>5} {left:>6} {pace:>8}  {reason}"
            if narrow or len(line) > width:
                line = f"{prefix} {label} {reason} | {score} {cost} {elapsed} {pool} {left} {pace}"
            evidence = [part for detail in cost_details(candidate, unknown="?")
                        for part in wrap_text(detail, max(1, width - 2))]
            row = Row(f"line:decide:{candidate['profile']}", group, "row", fit(line),
                      details=tuple(fit(item) for item in evidence))
            if index == 0:
                compact.append([row])
            if expand:
                detailed.append([row, *_lines(group, [fit("  " + item) for item in evidence],
                                               "note", f"evidence:{candidate['profile']}")])
    host = board["host"]
    cpu, ram = host["cpu_pct"], host["ram_free_gib"]
    cpu_text = "?" if cpu is None else f"{cpu:g}%"
    ram_text = "?" if ram is None else f"{ram:.1f} GiB"
    host_text = f" HOST   CPU {cpu_text}, RAM {ram_text}"
    if host["hold_new_lanes"]:
        host_text += " | hold new lanes"
    lead = board["lead"]
    lead_text = " " + lead["cache_line"] if lead.get("cache_line") else f" LEAD   {decision_context(lead)} context"
    notes = [host_text, lead_text,
             f" NEXT   {clean_text(board['next'] or '?')}"]
    if expand:
        notes.append(" " + RATE_NOTE)
    return _Block(group, [_heading(group, fit("DECIDE" if narrow else head))], detailed or compact,
                  notes=_lines(group, [fit(line) for line in notes], "note"), counted=False,
                  compact_units=compact if expand else None)


def _session_blocks(sessions: SessionBlock | None, fit: Callable[..., str],
                    fold_text: Callable[[list[list[Row]], int], str] | None = None) -> list[_Block]:
    if sessions is None:
        return []
    live = _Block("sessions", [_heading("sessions", fit(sessions.heading))],
                  [[Row(row_id, "sessions", "row", fit(text))] for row_id, text in sessions.shown], noun="sessions",
                  fold_text=fold_text)
    if sessions.note:
        live.notes = _lines("sessions", [fit(sessions.note)], "note", "note")
    blocks = [live]
    for group, rows, fold, heading in (("retained", sessions.retained, sessions.retained_fold(), sessions.retained_heading()),
                                       ("unregistered", sessions.unregistered, sessions.unregistered_fold(),
                                        sessions.unregistered_heading())):
        if not fold:
            continue
        units = [[Row(row_id, group, "row", fit(text))] for row_id, text in rows]
        pending = group == "retained" and (
            sessions.retained_more or len(rows) < (sessions.retained_total or 0))
        block = _Block(group, [], units, zero_fold=True, fold_text=lambda _rest, _count, text=fold: fit(text),
                       open_head=Row(f"head:{group}", group, "heading", fit(heading), page_pending=pending))
        # `+? ...`: a partial lookup, or a live sample that holds no retained row but stopped before the store's end
        block.hidden = int(not units and (sessions.partial if group == "unregistered" else sessions.retained_more))
        blocks.append(block)
    return blocks


def _counted(noun: str) -> Callable[[list[list[Row]], int], str]:
    return lambda _rest, count: f"+{count} {noun}{'s' if count != 1 else ''}"


def _gone(block: _Block) -> bool:
    """A closed block of the adaptive tail, which a frame printed without a viewport leaves out."""
    tail = block.group in ADAPTIVE_TAIL or block.group.startswith("detail:")
    return tail and block.user is None and not block.shown and not block.floor


def _print_adaptive(header: list[Row], blocks: list[_Block], tail: list[Row], limit: int, *, fit: Callable[..., str],
                    width: int, unicode: bool) -> list[Row]:
    """The adaptive frame printed without a viewport: the fitted document without its closed tail blocks, and one
    hint line that counts their rows; the coverage line only when it fits. Past the floors it is the top of the
    document, cut at whole entries, and the hint counts every row below."""
    if limit < 2:
        return []
    gone = [block for block in blocks if _gone(block)]
    pieces: list[list[Row]] = [[row] for row in header]
    pieces.extend(piece for block in blocks if block not in gone for piece in _entries(block))
    body = [row for piece in pieces for row in piece]
    hidden = sum(len(block.rows()) + sum(map(len, block.units)) for block in gone)
    if len(body) + int(hidden > 0) > limit:
        has_system = any(row.group == "system" for row in body)
        fitted = _yield_system_to_pools(pieces, limit)
        hidden += len(body)
        body: list[Row] = []
        for piece in fitted:
            # An omission hint gives way when a pool entry uses the last available row.
            reserve = int(not (has_system and piece[0].group == "pools"))
            if len(body) + len(piece) > limit - reserve:
                break
            body.extend(piece)
        hidden -= len(body)
    rows = [*body, *(Row(f"line:hidden:{index}", "hidden", "note", fit(line))
                     for index, line in enumerate(hidden_lines(hidden, width, unicode, single_line=True))
                     if hidden and len(body) < limit)]
    return [*rows, *tail] if len(rows) + len(tail) <= limit else rows


def _yield_system_to_pools(pieces: list[list[Row]], room: int) -> list[list[Row]]:
    """Budget SYSTEM against the pool families and their gap, before optional hints."""
    pools = [row for piece in pieces for row in piece if row.group == "pools"]
    required = sum(row.kind != "note" or row.id.startswith("line:pools:gap") for row in pools)
    overhead = sum(len(piece) for piece in pieces if piece and piece[0].group in {"header", "system"})
    if pools and required + overhead > room:
        return [piece for piece in pieces if not piece or piece[0].group != "system"]
    return pieces


def _adaptive_blocks(blocks: list[_Block], payload: dict[str, Any], facts: FrameFacts, details: Any,
                     frame: CompactFrame, fit: Callable[..., str], *, rich: bool, paint: bool, unicode: bool,
                     target: int, height: int | None, keep: str | None) -> None:
    """Add the USABLE line and the detail groups to the viewport document."""
    groups = [block.group for block in blocks]
    if frame.usable and "recent" not in groups:
        usable = _Block("usable", [], [], top=_lines("usable", [fit(line) for line in frame.usable], "note"))
        at = next((index for index, group in enumerate(groups) if group in {"leads", "tokens"}), len(blocks))
        blocks.insert(at, usable)
    for group_id, failed, head, entries in detail_blocks(payload, facts, details, rich=rich, paint=paint,
                                                         unicode=unicode, target=target, height=height, keep=keep,
                                                         expand=True, adaptive=True):
        group = f"detail:{group_id}"
        lines = [fit(line) for line in head]
        rows = ([Row(f"head:{group}", group, "heading", lines[0]), *_lines(group, lines[1:], "note", "head")]
                if lines else [])
        units = [[Row(f"line:{group}:{index}" + (f"#{line}" if line else ""), group, "row", fit(text))
                  for line, text in enumerate(entry)] for index, entry in enumerate(entries) if entry]
        blocks.append(_Block(group, rows, units, fold_text=_counted("row"), floor=int(failed)))


def _initial(block: _Block, *, expand: bool) -> int:
    """The entries shown before the height fit: all when open, none when closed, else the compact cap."""
    if block.user is False:
        return 0
    if expand or block.user is True:
        if block.open_head:
            block.head = [block.open_head]
        if expand and block.head and (block.units or block.head[0].page_pending):
            block.head[0] = replace(block.head[0], fold="open")
        return len(block.units)
    cap = block.cap if block.cap is not None else CAPS.get(block.group)
    return len(block.units) if cap is None else min(cap, len(block.units))


def _size(blocks: list[_Block], header: list[Row]) -> int:
    return len(header) + sum(len(block.rows()) for block in blocks)


def _fit_height(blocks: list[_Block], header: list[Row], fits: Callable[[], bool],
                order: Sequence[str] = SHRINK_ORDER) -> bool:
    """Close entries in `order`, one at a time, until `fits()`; False when every block is at its floor. `alerts` drops
    the alert notes of the header, `empty` the blocks without data but POOLS (`RUNNING 0`); a COMPACT_TAIL block keeps
    one row, then goes whole."""
    by_group = {block.group: block for block in blocks}
    for group in order:
        if fits():
            return True
        if group == "details":
            for block in reversed([block for block in blocks if block.group.startswith("detail:")]):
                floor = block.floor or 0
                while not fits() and block.user is None and block.shown > floor:
                    block.shown -= 1
            continue
        if group == "alerts":
            header[:] = [row for row in header if not (row.kind == "note" and row.id.startswith("line:header:alerts"))]
        if group == "decision_details" and (board := by_group.get("decide")) is not None:
            del board.notes[:2]  # HOST and LEAD yield before NEXT and the family rows.
            if not fits() and board.compact_units is not None and board.user is not False:
                board.units = board.compact_units
                board.shown = len(board.units)
            continue
        if group == "decide" and (board := by_group.get(group)) is not None and board in blocks:
            blocks.remove(board)
            continue
        if group == "empty":
            blocks[:] = [block for block in blocks
                         if block.units or block.hidden or block.user is not None or block.group in {"pools", "running"}]
        if group == "notes":
            for notes in (*(block.notes for block in reversed(blocks)), *(block.top for block in reversed(blocks))):
                while notes and not fits():  # the hints under a heading (USABLE) stay longest
                    notes.pop()
            while not fits() and any(row.kind == "note" for row in header):
                header.pop(max(index for index, row in enumerate(header) if row.kind == "note"))
            continue
        block = by_group.get(group)
        if block is None or block.user is not None or block not in blocks:
            continue
        floor = block.floor if block.floor is not None else FLOORS.get(group, 0)
        # only the compact frame drops a tail block whole; a viewport keeps its heading to reopen it
        droppable = group in COMPACT_TAIL and order == COMPACT_SHRINK_ORDER
        while not fits() and block.shown > (1 if droppable else floor):
            block.shown -= 1
        if droppable and not fits():
            blocks.remove(block)
        if fits():
            return True
    return fits()


def _fit_compact(blocks: list[_Block], header: list[Row], limit: int, *, unicode: bool) -> list[Row]:
    """The compact frame: at most `limit` rows and COMPACT_MAX_BYTES bytes. Past the floors of COMPACT_SHRINK_ORDER,
    every block closes to its heading, then the blocks go; POOLS goes last, and the verdict and status line after it."""
    if limit < 2:
        return []
    by_group = {block.group: block for block in blocks}
    def rows() -> list[Row]:
        return [*header, *(row for block in blocks for row in block.rows())]

    def fits() -> bool:
        lines = [row.text for row in rows()]
        return len(lines) <= limit and min(frame_bytes(lines), frame_bytes(_unlinked(lines))) <= COMPACT_MAX_BYTES

    if not _fit_height(blocks, header, fits, COMPACT_SHRINK_ORDER):
        # Past the floors: every block closes to its heading with its count, then the blocks go; POOLS goes last.
        groups: list[str] = [*SHRINK_ORDER[1:], "decide", "pools"]
        for group, close in [*((group, True) for group in groups), *((group, False) for group in groups)]:
            block = by_group.get(group)
            if fits():
                break
            if group == "pools":  # the alerts of a stopped refresh give way before POOLS does
                header[:] = [row for row in header if not row.id.startswith("line:header:alerts")]
                if not fits() and (system := by_group.get("system")) is not None and system in blocks:
                    blocks.remove(system)
                if fits():
                    break
            if block not in blocks:
                continue
            if close and group == "pools":  # open POOLS gives back whole families from the bottom before it closes
                while not fits() and block.shown > 1:
                    block.shown -= 1
                if not fits():
                    block.shown = 0
            elif group == "decide":
                blocks.remove(block)
            elif close:
                block.shown = 0 if block.head else block.shown
            else:
                blocks.remove(block)
    found = rows()
    if not fits():
        budget = max(0, COMPACT_MAX_BYTES // 2 - 1)
        found = [replace(row, text=fit_bytes(row.text, budget, unicode)) for row in found[:2]]
    if frame_bytes([row.text for row in found]) > COMPACT_MAX_BYTES:
        found = [replace(row, text=FILE_HYPERLINK.sub(r"\1", row.text)) for row in found]
    return found


def _shorten_recent(blocks: list[_Block], frame: CompactFrame, facts: FrameFacts,
                    fit: Callable[..., str]) -> Callable[[], None] | None:
    """Swap the bounded --expand RECENT block to one line per ask (`frame.recent_short`)."""
    block = next((block for block in blocks if block.group == "recent"), None)
    if block is None or not frame.recent_short:
        return None
    short = frame.recent_short

    def shorten() -> None:
        notes = len(block.top)
        body = [fit(line) for line in short[notes:]]
        asks = recent_asks(group_data(facts.groups, "activity"), facts.groups)
        ids = [f"ask:{row['_ask_id']}" for row in asks if row.get("_ask_id")][:len(body)]
        block.units = ([[Row(ask_id, "recent", "row", line)] for ask_id, line in zip(ids, body)]
                       if len(ids) == len(body) else [[row] for row in _lines("recent", body, name="short")])
        block.shown = 0 if block.user is False else len(block.units)

    return shorten


def _pieces(block: _Block) -> list[list[Row]]:
    """A block's rows in the pieces a bounded cut keeps whole: the heading with the first entry, each further entry,
    and the fold line and hints with the last entry. POOLS keeps its section-wide notes in a separate piece.
    RUNNING keeps its heading, further asks and each trailing line apart, and its first ask may be cut after its state
    mark."""
    rows = block.rows()
    sizes = [len(unit) for unit in block.units[:block.shown]]
    if not sizes:
        return [rows] if rows else []
    start = len(block.head) + len(block.top)
    pieces: list[list[Row]] = []
    at = start
    for size in sizes:
        pieces.append(rows[at:at + size])
        at += size
    if block.group == "running":
        first, mark = pieces[0], _state_mark(pieces[0])
        return [rows[:start], first[:mark], *([row] for row in first[mark:]), *pieces[1:],
                *([row] for row in rows[at:])]
    pieces[0] = [*rows[:start], *pieces[0]]
    if block.group == "pools" and at < len(rows):
        pieces.append(rows[at:])
    else:
        pieces[-1].extend(rows[at:])
    return pieces


def _state_mark(ask: list[Row]) -> int:
    """The lines of an `--expand` ask up to and including the one that names its state mark."""
    return next((index + 1 for index, row in enumerate(ask) if "flag " in row.text), 1)


def _running_lengths(blocks: list[_Block], pieces: list[list[Row]]) -> tuple[int, int, int] | None:
    """How many of `pieces` reach the end of the RUNNING heading, of its first ask's state mark, and of that ask."""
    block = next((block for block in blocks if block.group == "running" and block.shown), None)
    if block is None:
        return None
    ask = block.units[0]
    ends = {row.id: index + 1 for index, piece in enumerate(pieces) for row in piece}
    return ends[block.head[-1].id], ends[ask[_state_mark(ask) - 1].id], ends[ask[-1].id]


def _entries(block: _Block) -> list[list[Row]]:
    """A block's rows in the pieces a cut keeps whole: the heading with the first entry, each further entry, then
    each fold, hint and gap line."""
    rows = block.rows()
    start = len(block.head) + len(block.top)
    sizes = [len(unit) for unit in block.units[:block.shown]]
    pieces = [rows[:start + (sizes[0] if sizes else 0)]]
    at = len(pieces[0])
    for size in sizes[1:]:
        pieces.append(rows[at:at + size])
        at += size
    return [piece for piece in (*pieces, *([row] for row in rows[at:])) if piece]


def _detail_pieces(rows: list[Row]) -> list[list[Row]]:
    """Detail rows in pieces: a section heading and its heading notes stay with the section's first row."""
    pieces: list[list[Row]] = []
    for row in rows:
        glued = pieces and all(other.kind != "row" for other in pieces[-1])
        if glued and pieces[-1][0].group == row.group:
            pieces[-1].append(row)
        else:
            pieces.append([row])
    return pieces


def _fold_retained(blocks: list[_Block], header: list[Row], limit: int) -> None:
    """#779: a bounded --expand frame cannot scroll, so when its blocks overflow, the retained and unregistered
    sessions the user did not open give way to their one-line folds (they shrink first, SHRINK_ORDER) before the cut
    reaches RECENT and the blocks below."""
    if _size(blocks, header) <= limit:
        return
    for block in blocks:
        if block.group in ("retained", "unregistered") and block.user is not True:
            block.head, block.shown = [], 0


def _cut(header: list[Row], blocks: list[_Block], details: list[Row], tail: list[Row], limit: int, *,
         fit: Callable[..., str], width: int, unicode: bool, shorten: Callable[[], None] | None = None) -> list[Row]:
    """A frame printed at a height without a viewport (no key reader): the top of the document, cut from the bottom
    at entry boundaries with a hint that counts every row left out. The coverage line gives way first, then the detail
    rows; then the alerts, and the blocks from the bottom down to the first RUNNING row (RECENT one line per ask,
    `shorten`); then the DB lines and inline pool details. The two header rows stay, and the final pool row with its gap
    stays ahead of the hint when nothing below them fits."""
    if limit < 2:
        return []
    pinned, notes = header[:2], header[2:]
    quiet = [row for row in notes if not row.id.startswith("line:header:alerts")]
    stages: list[tuple[list[Row], bool]] = [(notes, False), (quiet, True), ([], True)]

    def hint(hidden: int, single_line: bool) -> list[Row]:
        return [Row(f"line:hidden:{index}", "hidden", "note", fit(line))
                for index, line in enumerate(hidden_lines(hidden, width, unicode, single_line=single_line))]

    for number, (kept_notes, short) in enumerate(stages):
        if short and shorten is not None:
            shorten()
            shorten = None
        blocks_pieces = [piece for block in blocks for piece in _pieces(block)]
        detail_pieces = _detail_pieces(details)
        total = len(header) + sum(map(len, blocks_pieces)) + sum(map(len, detail_pieces))
        prioritize_pools = False
        if number == len(stages) - 1:
            blocks_pieces = [[row for row in piece if not (row.group == "pools" and row.kind == "note"
                                                           and row.id.startswith("pool:"))] for piece in blocks_pieces]
            prioritize_pools = any(piece and piece[0].group == "system" for piece in blocks_pieces)
            blocks_pieces = _yield_system_to_pools(blocks_pieces, limit - len(pinned))
        pieces = [*blocks_pieces, *detail_pieces]
        blocks_end = len(blocks_pieces)
        pool_indexes = [index for index, piece in enumerate(pieces) if piece and piece[0].group == "pools"]
        pool_start, pool_end = (pool_indexes[0], pool_indexes[-1] + 1) if pool_indexes else (0, 0)
        gap = [row for row in pieces[pool_end - 1] if row.id.startswith("line:pools:gap")] if pool_end else []

        def prefix(notes_kept: list[Row], count: int) -> list[Row]:
            rows = [*pinned, *notes_kept, *(row for piece in pieces[:count] for row in piece)]
            if pool_start < count < pool_end and (not prioritize_pools or len(rows) + len(gap) <= limit):
                rows.extend(gap)
            return rows

        running = _running_lengths(blocks, blocks_pieces)
        if number == 0:
            least = blocks_end
        elif number == 1:  # the first ask is still whole
            least = running[2] if running else next(
                (index + 1 for index, piece in enumerate(blocks_pieces) if piece[0].group == "running"), pool_end)
        else:
            first_pool = pool_start + 1
            least = first_pool if pool_end and len(prefix([], first_pool)) == limit else 0
            if prioritize_pools:
                # Keep every family that fits, even when no room remains for the hint.
                least = next((count for count in range(pool_end, pool_start, -1)
                              if any(row.kind == "row" for row in pieces[count - 1])
                              and len(prefix([], count)) <= limit), least)
            if running:  # the RUNNING heading, then its first ask up to the state mark, come before the hint
                least = max([least, *(count for count in running[:2] if len(prefix([], count)) <= limit)])
        # The coverage line gives way before the detail rows do, and is gone once the blocks give way.
        order = [(footer, count) for count in range(len(pieces), least - 1, -1) for footer in (tail, [])
                 if not footer or count >= blocks_end]
        for footer, count in order:
            kept = prefix(kept_notes, count)
            room = limit - len(footer) - len(kept)
            if len(kept) == total and room >= 0:
                return [*kept, *footer]
            single_line = room == 1 and count < blocks_end  # a one-line hint only when blocks give way
            if room > 0 and len(lines := hint(total - len(kept), single_line)) <= room:
                return [*kept, *lines, *footer]
        if number == len(stages) - 1:  # no room for the hint: the first entries fill the frame
            for count in range(len(pieces), 0, -1):
                if len(kept := prefix([], count)) <= limit:
                    return kept
    return pinned


def _unlinked(lines: list[str]) -> list[str]:
    return [FILE_HYPERLINK.sub(r"\1", line) for line in lines]


def _detail_rows(payload: dict[str, Any], facts: FrameFacts, details: Any, *, rich: bool, paint: bool,
                 unicode: bool, target: int, height: int | None, keep: str | None, section_details: bool,
                 fit: Callable[..., str]) -> list[Row]:
    rows: list[Row] = []
    for group_id, _, head, entries in detail_blocks(payload, facts, details, rich=rich, paint=paint, unicode=unicode,
                                                    target=target, height=height, keep=keep, expand=section_details):
        group = f"detail:{group_id}"
        lines = [fit(line) for line in head]
        if lines:
            rows.append(Row(f"head:{group}", group, "heading", lines[0]))
            rows.extend(_lines(group, lines[1:], "note", "head"))
        rows.extend(_lines(group, [fit(line) for entry in entries for line in entry]))
    return rows

