"""The monitor document (design 08 D3): every row of every selected group, with a stable id, after folding.

The screen is a window onto the document. Height fitting only chooses the default folds; a data row it hides is
counted by a fold line or by its block's heading.

API (package D's viewport builds on it):

- `Row(id, group, kind, text, fold=None)`. `kind` is `heading`, `row`, `fold`, `action` (reserved: `[?]`, `[DB]`
  and `[Tokens]` are opened from the heading line that carries them) or `note` (a hint, legend or notice line that
  is not a focus target and gives way first). `fold` is `"closed"` on a fold line and on the heading of a block
  folded down to its heading, `"open"` on the heading of a block the user opened.
- Ids are scoped and never parsed from text: `head:attn` and `head:status` (the two header lines), `head:<group>`,
  `pool:<peer>:<pool_ref>`, `ask:<ask id>`, `actor:<public id>`, `fold:<group>`. A further line of the same entry
  appends `#<n>` (`pool:cc:quota:cc:C-7D#1`). Lines without a source id read `line:<group>:<n>`, which is stable
  only while the block keeps its rows; the multi-line asks of `--expand` use these.
- Groups, in the D1 order: `header`, `pools`, `running`, `sessions`, `retained`, `unregistered`, `system`,
  `recent`, `leads`, `tokens`; `--expand` adds `detail:<group id>` blocks and `coverage`.
- `build_document(payload, facts, *, layout, width, height=None, folds=None, ...) -> list[Row]`. `layout` is
  `compact`, `adaptive` or `expand`. `width` is the terminal width. With `height` (the terminal height in rows) the
  adaptive layout closes blocks in `SHRINK_ORDER` until the document fits `height - FRAME_TRAILING_ROWS
  - FOOTER_ROWS` rows or every block is at its floor; with `None` only the caps apply. The compact layout is the
  printed frame of pipes and snapshots: it has no footer, always fits `COMPACT_MAX_LINES` rows and
  `COMPACT_MAX_BYTES` bytes (file links give way first), and past the floors closes blocks to their headings, then
  drops them, in `COMPACT_SHRINK_ORDER`. Its fold lines keep the released `+2 more (--expand)` text.
  `--expand` opens every fold and never fits a height. `folds` maps a group to True (open) or False (closed) and
  wins over the caps and the height fit. `notes` in `SHRINK_ORDER` stands for the `note` rows of every block.
- `document_lines(rows)` is the static text; the renderer prints it for the compact pipe and for piped and snapshot
  `--expand`. The live viewport (package D) paints a window of the adaptive or expand document.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from peerhub.cli.monitor_compact import (
    BLOCK_ORDER, COMPACT_MAX_BYTES, COMPACT_MAX_LINES, COMPACT_WIDTH, SCOPED_BLOCK_ORDER, CompactFrame, FrameFacts,
    build_frame, frame_bytes,
)
from peerhub.cli.monitor_expanded import detail_blocks, detail_sections
from peerhub.cli.monitor_format import limit_pool_families, omitted_pool_label, ordered_pools, pool_family_ranges
from peerhub.cli.monitor_layout import (
    FILE_HYPERLINK, FRAME_TRAILING_ROWS, fit_bytes, fit_frame_line, group_data, overflow, wrap_text,
)
from peerhub.cli.monitor_leads_view import LEADS_CAP, SESSIONS_CAP, SessionBlock
from peerhub.cli.monitor_quota_view import POOLS_CAP
from peerhub.cli.monitor_recent_view import RECENT_CAP, recent_asks
from peerhub.cli.monitor_running_view import RUNNING_CAP, ask_split, running_order

LAYOUTS = ("compact", "adaptive", "expand")
FOOTER_ROWS = 1  # the viewport's one-line footer
# Height is given back in this order: hints first, then retained and RECENT, POOLS families last (D1).
SHRINK_ORDER = ("notes", "retained", "unregistered", "recent", "system", "sessions", "running", "pools")
# The compact frame (pipes and snapshots) gives back the alerts, then the blocks below RECENT (rows, then the block),
# and keeps its hints until SYSTEM is down to its heading, as the released frame did.
COMPACT_TAIL = ("tokens", "leads")
COMPACT_SHRINK_ORDER = ("alerts", *COMPACT_TAIL, "retained", "unregistered", "recent", "system", "notes", "empty",
                        "sessions", "running", "pools")
# The compact caps (D1 table); POOLS counts rows and admits whole families, the others count entries.
CAPS: dict[str, int] = {"pools": POOLS_CAP, "running": RUNNING_CAP, "sessions": SESSIONS_CAP, "recent": RECENT_CAP,
                        "retained": 0, "unregistered": 0, "leads": LEADS_CAP}
# The entries a block keeps under the height fit: one row and its fold line, or the heading with its count.
FLOORS: dict[str, int] = {"pools": 1, "running": 1, "sessions": 1}
_GROUP_OF = {"actors": "sessions"}


@dataclass(frozen=True)
class Row:
    id: str
    group: str
    kind: str  # heading | row | fold | action | note
    text: str
    fold: str | None = None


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
            head = [Row(head[0].id, head[0].group, head[0].kind, head[0].text, "open"), *head[1:]]
        elif head and not self.shown and self.units:
            head = [Row(head[0].id, head[0].group, head[0].kind, head[0].text, "closed"), *head[1:]]
        fold = self.fold()
        return [*head, *self.top, *(row for unit in self.units[:self.shown] for row in unit),
                *([fold] if fold else []), *self.notes, *(self.tail if self.shown else [])]


def frame_columns(width: int, compact: bool) -> int:
    """The frame's line width: the terminal's autowrap column stays free; only the compact frame has a width cap."""
    return max(1, min(COMPACT_WIDTH, width) - 1) if compact else max(0, width - 1)


def build_document(payload: dict[str, Any], facts: FrameFacts, *, layout: str, width: int, height: int | None = None,
                   folds: Mapping[str, bool] | None = None, rich: bool = False, paint: bool = False,
                   unicode: bool = True, keep: str | None = None, section_details: bool = True) -> list[Row]:
    """Build the monitor document for `layout` (see the module docstring)."""
    if layout not in LAYOUTS:
        raise ValueError(f"unknown monitor layout: {layout}")
    expand, adaptive, compact = layout == "expand", layout == "adaptive", layout == "compact"
    if expand:
        height = None  # --expand is complete at any height; the viewport scrolls it
    folds = dict(folds or {})
    target = frame_columns(width, compact)
    pool_width = max(int(compact), width - 1)
    details = detail_sections(payload, facts) if expand or adaptive else None
    frame = build_frame(payload, facts, rich=rich, paint=paint, unicode=unicode, width=target, height=height,
                        keep=keep, expand=expand, pool_width=pool_width,
                        quota_refresh_peers=details.quota_refresh_peers if details else (),
                        pool_priority={} if adaptive else None, uncapped=adaptive)

    def fit(line: str, columns: int = target) -> str:
        return fit_frame_line(line, columns, unicode, keep)

    header = [Row("head:attn", "header", "heading", fit(frame.verdict)),
              *(Row("head:status", "header", "heading", fit(line)) for line in frame.header[:1]),
              # a stopped refresh keeps its alerts ahead of the blocks in the compact frame
              *_lines("header", [fit(line) for line in frame.alerts or []],
                      "heading" if compact and frame.stopped else "note", "alerts"),
              *_lines("header", [fit(line) for line in frame.db_details], "note", "db")]
    if frame.pools is None:
        header.extend(_lines("header", [fit(part) for line in frame.pool_facts for part in wrap_text(line, target)],
                             "note", "facts"))
    blocks = _blocks(frame, facts, fit, target=target, pool_width=target if expand else pool_width, expand=expand,
                     compact=compact, unicode=unicode)
    for block in blocks:
        block.user = folds.get(block.group)
        block.shown = _initial(block, expand=expand)
    if compact:
        limit = COMPACT_MAX_LINES if height is None else min(COMPACT_MAX_LINES, height - FRAME_TRAILING_ROWS)
        return _fit_compact(blocks, header, limit, frame=frame, fit=fit, unicode=unicode)
    tail = [Row("line:coverage", "coverage", "note", fit(details.footer))] if details else []
    if height is not None and not expand:
        limit = height - FRAME_TRAILING_ROWS - FOOTER_ROWS - len(tail)
        _fit_height(blocks, header, lambda: _size(blocks, header) <= limit)
    rows = [*header, *(row for block in blocks for row in block.rows())]
    if details and expand:
        rows.extend(_detail_rows(payload, facts, details, rich=rich, paint=paint, unicode=unicode, target=target,
                                 height=height, keep=keep, section_details=section_details, fit=fit))
    return [*rows, *tail]


def document_lines(rows: Sequence[Row]) -> list[str]:
    """The static text of a document: every row, as pipes and snapshots print it."""
    return [row.text for row in rows]


def _lines(group: str, lines: Sequence[str], kind: str = "row", name: str = "") -> list[Row]:
    prefix = f"line:{group}:{name}" if name else f"line:{group}:"
    return [Row(f"{prefix}{index}", group, kind, line) for index, line in enumerate(lines)]


def _heading(group: str, line: str) -> Row:
    return Row(f"head:{group}", group, "heading", line)


def _blocks(frame: CompactFrame, facts: FrameFacts, fit: Callable[..., str], *, target: int, pool_width: int,
            expand: bool, compact: bool = False, unicode: bool = True) -> list[_Block]:
    order = BLOCK_ORDER if frame.system else SCOPED_BLOCK_ORDER
    blocks: list[_Block] = []
    activity = group_data(facts.groups, "activity")

    def counted(noun: str) -> Callable[[list[list[Row]], int], str] | None:
        """The compact frame's fold line, as the released pipe printed it: `+2 more (--expand)`."""
        return (lambda _rest, count: overflow(count, noun, target, unicode)) if compact else None

    for key in order:
        group = _GROUP_OF.get(key, key)
        if key == "pools":
            blocks.extend(_pool_block(frame, facts, fit, target=target, pool_width=pool_width, compact=compact,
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
            block = _Block(group, head, units, noun=key, fold_text=counted("more" if key == "running" else key))
            block.top = _lines(group, [fit(line) for line in lines[1:1 + notes]], "note", "usable")
            block.counted = not (compact and key == "recent")
            if key == "running":
                block.hidden = 0 if expand else max(0, frame.running_total - len(units))
                if frame.running_hint and units:
                    block.notes.extend(_lines(group, [fit(frame.running_hint)], "note", "hint"))
            elif frame.usable:
                block.top = _lines(group, [fit(line) for line in frame.usable], "note", "usable")
            blocks.append(block)
        elif key == "system" and frame.system:
            lines = [fit(line) for line in frame.system]
            blocks.append(_Block(group, [_heading(group, lines[0])], [[row] for row in _lines(group, lines[1:])],
                                 noun="system rows", fold_text=counted("system rows")))
        elif key in {"leads", "tokens"} and (lines := getattr(frame, key)):
            block = _Block(group, [_heading(group, fit(lines[0]))],
                           [[row] for row in _lines(group, [fit(line) for line in lines[1:]])], noun=key,
                           fold_text=counted(key), counted=not (compact and key == "tokens"))
            if key == "leads" and not expand:
                block.hidden = max(0, frame.leads_total - len(block.units))
            blocks.append(block)
    return blocks


def _pool_block(frame: CompactFrame, facts: FrameFacts, fit: Callable[..., str], *, target: int,
                pool_width: int, compact: bool = False, unicode: bool = True) -> list[_Block]:
    if frame.pools is None:
        return []
    head_lines = frame.pools if frame.pool_entries else frame.pools[:1]
    head = [_heading("pools", fit(head_lines[0], pool_width)),
            *_lines("pools", [fit(line, pool_width) for line in head_lines[1:]], "note", "head")]
    units = [[Row(row_id, "pools", "row", fit(line, pool_width)) for row_id, line in zip(ids, entry)]
             for ids, entry in zip(frame.pool_ids, frame.pool_entries)]
    block = _Block("pools", head, units, fold_text=lambda rest, count: f"+{count} {omitted_pool_label(count, len(rest))}")
    if compact and frame.pool_family_sizes:  # the compact frame lists the capped families; the fold counts the rest
        block.zero_fold = True
        block.hidden = max(0, frame.pools_total - sum("#" not in row.id for unit in units for row in unit))
        families = len(frame.pool_family_sizes)
        block.fold_text = lambda rest, count: overflow(
            count, omitted_pool_label(count, families - block.shown), target, unicode)
    # POOLS_CAP counts rows and admits whole families (D1), the same rule as the fitted frame's
    block.cap = len(pool_family_ranges(limit_pool_families(ordered_pools(facts.pools, pending=True), POOLS_CAP)))
    notes = [] if frame.pool_entries else frame.pools[1:]
    gap = [fit(line) for line in frame.pool_gap]
    block.notes = _lines("pools", [*(fit(line) for line in notes),
                                   *(fit(part) for line in frame.pool_facts for part in wrap_text(line, target)),
                                   *([] if compact else gap)], "note", "note")
    if compact:
        block.tail = _lines("pools", gap, "note", "gap")
    return [block]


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
        block = _Block(group, [], units, zero_fold=True, fold_text=lambda _rest, _count, text=fold: fit(text),
                       open_head=Row(f"head:{group}", group, "heading", fit(heading)))
        # `+? ...`: a partial lookup, or a live sample that holds no retained row but stopped before the store's end
        block.hidden = int(not units and (sessions.partial if group == "unregistered" else sessions.retained_more))
        blocks.append(block)
    return blocks


def _initial(block: _Block, *, expand: bool) -> int:
    """The entries shown before the height fit: all when open, none when closed, else the compact cap."""
    if expand or block.user is True:
        if block.open_head:
            block.head = [block.open_head]
        return len(block.units)
    if block.user is False:
        return 0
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
        if group == "alerts":
            header[:] = [row for row in header if not (row.kind == "note" and row.id.startswith("line:header:alerts"))]
        if group == "empty":
            blocks[:] = [block for block in blocks
                         if block.units or block.hidden or block.user is not None or block.group == "pools"]
        if group == "notes":
            for block in reversed(blocks):
                for notes in (block.notes, block.top):
                    while notes and not fits():
                        notes.pop()
            while not fits() and any(row.kind == "note" for row in header):
                header.pop(max(index for index, row in enumerate(header) if row.kind == "note"))
            continue
        block = by_group.get(group)
        if block is None or block.user is not None or block not in blocks:
            continue
        while not fits() and block.shown > (1 if group in COMPACT_TAIL else FLOORS.get(group, 0)):
            block.shown -= 1
        if group in COMPACT_TAIL and not fits():
            blocks.remove(block)
        if fits():
            return True
    return fits()


def _fit_compact(blocks: list[_Block], header: list[Row], limit: int, *, frame: CompactFrame,
                 fit: Callable[..., str], unicode: bool) -> list[Row]:
    """The compact frame: at most `limit` rows and COMPACT_MAX_BYTES bytes. Past the floors of COMPACT_SHRINK_ORDER,
    every block closes to its heading, then the blocks go; POOLS goes last, and the verdict and status line after it."""
    if limit < 2:
        return []
    by_group = {block.group: block for block in blocks}
    system = by_group.get("system")
    verdict = Row(header[0].id, "header", "heading", fit(frame.verdict_without_system or frame.verdict))

    def rows() -> list[Row]:
        top = header if system is None or system in blocks else [verdict, *header[1:]]  # line 1 takes the RAM state
        return [*top, *(row for block in blocks for row in block.rows())]

    def fits() -> bool:
        lines = [row.text for row in rows()]
        return len(lines) <= limit and min(frame_bytes(lines), frame_bytes(_unlinked(lines))) <= COMPACT_MAX_BYTES

    if not _fit_height(blocks, header, fits, COMPACT_SHRINK_ORDER):
        # Past the floors: every block closes to its heading with its count, then the blocks go; POOLS goes last.
        groups = [*(group for group in SHRINK_ORDER[1:] if group != "pools"), "pools"]
        for group, close in [*((group, True) for group in groups), *((group, False) for group in groups)]:
            block = by_group.get(group)
            if fits():
                break
            if group == "pools":  # the alerts of a stopped refresh give way before POOLS does
                header[:] = [row for row in header if not row.id.startswith("line:header:alerts")]
            if block not in blocks:
                continue
            if close:
                block.shown = 0 if block.head else block.shown
            else:
                blocks.remove(block)
    found = rows()
    if not fits():
        budget = max(0, COMPACT_MAX_BYTES // 2 - 1)
        found = [Row(row.id, row.group, row.kind, fit_bytes(row.text, budget, unicode)) for row in found[:2]]
    if frame_bytes([row.text for row in found]) > COMPACT_MAX_BYTES:
        found = [Row(row.id, row.group, row.kind, FILE_HYPERLINK.sub(r"\1", row.text), row.fold) for row in found]
    return found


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

