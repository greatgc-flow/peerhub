"""The monitor viewport (design 08 D3): a window onto the document, with focus by row id, folds and panes.

`ViewState(rows, height, *, load_more=None, build=None, details=None)` holds the cached document. Keys repaint from
the cached rows. `load_more(group)` is called once when moving forward past the last loaded retained row, or when
opening an empty retained block with more rows in the store. `build(folds)` returns the document for the
user's fold state; without it a fold key records the state only. `details` maps `db` and `tokens` to the lines of the
detail pane. Every action is read-only.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from peerhub._console import TraceView
from peerhub.cli.monitor_document import Row

REVERSE, RESET = "\x1b[7m", "\x1b[0m"
KEY_HELP = ("Keys",
            "  Up, Down        previous or next row of the document, across groups",
            "  PgUp, PgDn      move by the body height; Home, End first or last row",
            "  Tab, Shift-Tab  next or previous group heading, wrapping",
            "  Right, Enter    open the focused fold, detail or action; Left collapses the block",
            "  e               expand or collapse all folds",
            "  ?               this help; Esc closes it and returns to the same row",
            "  q, Ctrl-C       exit and restore the terminal")
LEGEND_HELP = ("Pool legend",
               "  PACE(pp)=EVN-LEFT, 0=even burn (|), <=-10 spend, >+20 rest!",
               "  EXH/RESET: forecast time until exhaustion and until reset; ! = exhaustion is earlier than reset",
               "  MARGIN=EXH-RESET, - = early; ? = too little data; EVN=even-burn left",
               "States: active (a process works now), idle (live, quiet up to 300 s), retained (stored, no live process)",
               "leads busy/total: leads with a running ask over all leads of the workspace;",
               "  +N? = N callers without a registered session, +? = lead discovery read only in part")
DIAGNOSTIC_HELP = ("Diagnostic guidance",
                   "Verify original DB and stream.",
                   "Verify original peer.",
                   "Same caller and generation.",
                   "Match the original session.",
                   "Labels may lose spaces.",
                   "If unsure, stop.",
                   "See docs/monitor.md.")
HELP_LINES = (*KEY_HELP, "", *LEGEND_HELP, "", *DIAGNOSTIC_HELP)
_FOCUSABLE = {"heading", "row", "fold", "action"}


def _section(group: str) -> str:
    return group.removeprefix("detail:")


class ViewState:
    def __init__(self, rows: Sequence[Row], height: int, *, load_more: Callable[[str], Any] | None = None,
                 build: Callable[[Mapping[str, bool]], Sequence[Row]] | None = None,
                 details: Mapping[str, Callable[[], Sequence[str]]] | None = None) -> None:
        self.rows: list[Row] = list(rows)
        self.height = height
        self.load_more, self.build = load_more, build
        self.details = dict(details or {})
        self.top = 0
        self.folds: dict[str, bool] = {}
        self.pane: list[str] | None = None
        self.pane_top = 0
        self._asked: set[str] = set()
        self.focus_id = next((row.id for row in self.rows if row.kind in _FOCUSABLE), "")

    # -- geometry ---------------------------------------------------------------------------------------------
    @property
    def body(self) -> int:
        return max(1, self.height - 1)

    def _ids(self) -> list[str]:
        return [row.id for row in self.rows if row.kind in _FOCUSABLE]

    def _index(self) -> int:
        return next((n for n, row in enumerate(self.rows) if row.id == self.focus_id), 0)

    def _reveal(self) -> None:
        index = self._index()
        if index < self.top:
            self.top = index
        elif index >= self.top + self.body:
            self.top = index - self.body + 1
        self.top = max(0, min(self.top, max(0, len(self.rows) - self.body)))

    def window(self) -> list[Row]:
        """Exactly the rows painted."""
        return self.rows[self.top:self.top + self.body]

    # -- keys -------------------------------------------------------------------------------------------------
    def handle(self, key: str) -> bool:
        """Apply one key; True when a repaint is needed."""
        if key in ("q", "ctrl-c"):
            raise KeyboardInterrupt
        if self.pane is not None:
            return self._pane_key(key)
        if key.startswith("click:"):
            _, row, _column = key.split(":")
            index = self.top + int(row) - 1
            if 0 <= index < len(self.rows) and self.rows[index].kind in _FOCUSABLE:
                self.focus_id = self.rows[index].id
                self._activate()
            return True
        steps = {"down": 1, "up": -1, "pgdn": self.body, "pgup": -self.body}
        if key in steps:
            self._move(steps[key])
        elif key in ("home", "end"):
            ids = self._ids()
            self._focus(ids[0 if key == "home" else -1] if ids else "")
        elif key in ("tab", "shift-tab"):
            self._cycle(1 if key == "tab" else -1)
        elif key in ("enter", "space", "right"):
            self._activate()
        elif key == "left":
            self._collapse()
        elif key == "e":
            self._toggle_all()
        elif key == "?":
            self._open_pane(list(HELP_LINES))
        else:
            return False
        return True

    def _focus(self, row_id: str) -> None:
        if row_id:
            self.focus_id = row_id
            self._reveal()

    def _move(self, step: int) -> None:
        ids = self._ids()
        at = ids.index(self.focus_id) if self.focus_id in ids else 0
        boundary = self._page_boundary() if step > 0 and self.load_more is not None else ""
        if boundary and at <= ids.index(boundary) < at + step:
            self._load_page(boundary)
            ids = self._ids()
            at = ids.index(self.focus_id) if self.focus_id in ids else 0
        if ids:
            self._focus(ids[max(0, min(len(ids) - 1, at + step))])

    def _cycle(self, step: int) -> None:
        heads = [row.id for row in self.rows if row.kind == "heading"]
        if not heads:
            return
        ids = self._ids()
        at = ids.index(self.focus_id) if self.focus_id in ids else 0
        ordered = ids[at + 1:] + ids[:at + 1] if step > 0 else ids[:at][::-1] + ids[at:][::-1]
        self._focus(next((row_id for row_id in ordered if row_id in heads), self.focus_id))

    def _page_boundary(self) -> str:
        head = next((row for row in self.rows if row.id == "head:retained" and row.page_pending), None)
        if head is None:
            return ""
        return next((row.id for row in reversed(self.rows) if row.group == "retained" and row.kind == "row"), head.id)

    def _load_page(self, boundary: str) -> None:
        if self.load_more is not None and boundary not in self._asked:
            self._asked.add(boundary)
            self.load_more("retained")

    def reset_pages(self) -> None:
        """Allow paging from the same boundary in a newly selected store scope."""
        self._asked.clear()

    def _activate(self) -> None:
        row = self.rows[self._index()] if self.rows else None
        if row is None:
            return
        if row.kind == "fold" or (row.kind == "heading" and row.fold == "closed"):
            self._set_fold(row.group, True)
        elif row.details:
            self._open_pane(list(row.details))
        elif row.id == "head:status":
            self._open_pane(list(self._detail("db", row)))
        elif row.kind == "heading" and "[Tokens]" in row.text:
            self._open_pane(list(self._detail("tokens", row)))
        elif row.kind == "heading" and "[?]" in row.text:
            self._open_pane(list(HELP_LINES))
        else:
            self._open_pane([row.text.strip()])

    def _detail(self, name: str, row: Row) -> Sequence[str]:
        make = self.details.get(name)
        return make() if make else [row.text.strip()]

    def _collapse(self) -> None:
        row = self.rows[self._index()] if self.rows else None
        if row is None:
            return
        head = f"head:{row.group}"
        if self.folds.get(row.group) is True or any(other.id == head and other.fold == "open" for other in self.rows):
            self._set_fold(row.group, False)
        elif row.id != head and any(other.id == head for other in self.rows):
            self._focus(head)

    def _toggle_all(self) -> None:
        group = self.rows[self._index()].group if self.rows else ""
        opened = {row.group for row in self.rows if row.kind == "heading" and row.fold == "open"}
        closed = {row.group for row in self.rows if row.fold == "closed"} - opened
        if closed:
            self.folds.update(dict.fromkeys(closed, True))
        else:
            self.folds.update(dict.fromkeys(opened, False))
        self._rebuild(prefer=(f"fold:{group}", f"head:{group}"))

    def _set_fold(self, group: str, value: bool) -> None:
        self.folds[group] = value
        self._rebuild(prefer=(f"fold:{group}", f"head:{group}"))
        if group == "retained" and value and self._page_boundary() == "head:retained":
            self._load_page("head:retained")

    def _rebuild(self, prefer: tuple[str, ...] = ()) -> None:
        if self.build is None:
            return
        old = self.rows
        self._adopt(list(self.build(self.folds)), old, prefer)

    def _adopt(self, rows: list[Row], old: list[Row], prefer: tuple[str, ...] = ()) -> None:
        """Take a new document and keep focus by id; when gone, the next surviving id in the previous order."""
        ids = {row.id for row in rows}
        self.rows = rows
        if self.focus_id not in ids:
            self.focus_id = self._survivor(old, ids, prefer)
        self._reveal()

    def _survivor(self, old: list[Row], ids: set[str], prefer: tuple[str, ...]) -> str:
        kept = [row for row in self.rows if row.id in ids and row.kind in _FOCUSABLE]
        found = next((row_id for row_id in prefer if row_id in ids), None)
        if found:
            return found
        at = next((n for n, row in enumerate(old) if row.id == self.focus_id), None)
        if at is not None:
            for row in old[at + 1:] + old[:at][::-1]:
                if row.id in ids and row.kind in _FOCUSABLE:
                    return row.id
            head = f"head:{old[at].group}"
            if head in ids:
                return head
        return kept[0].id if kept else ""

    # -- panes ------------------------------------------------------------------------------------------------
    def _open_pane(self, lines: list[str]) -> None:
        self.pane, self.pane_top = lines, 0

    def _pane_key(self, key: str) -> bool:
        assert self.pane is not None
        if key == "esc":
            self.pane = None
            return True
        room = max(0, len(self.pane) - self.body)
        steps = {"down": 1, "up": -1, "pgdn": self.body, "pgup": -self.body}
        if key in steps:
            self.pane_top = max(0, min(room, self.pane_top + steps[key]))
        elif key in ("home", "end"):
            self.pane_top = 0 if key == "home" else room
        else:
            return False
        return True

    # -- tick and resize --------------------------------------------------------------------------------------
    def update(self, rows: Sequence[Row], *, height: int | None = None) -> None:
        """A tick or resize: new rows, focus stays on its id."""
        if height is not None:
            self.height = height
            if self.pane is not None:
                self.pane_top = min(self.pane_top, max(0, len(self.pane) - self.body))
        self._adopt(list(rows), self.rows)

    def trace_view(self) -> TraceView:
        """Focus and scroll for the key trace: the row id, its kind, `top` and the body height."""
        row = next((row for row in self.rows if row.id == self.focus_id), None)
        top = self.pane_top if self.pane is not None else self.top
        return TraceView(row.id if row else None, row.kind if row else None, top, self.body)

    # -- painting ---------------------------------------------------------------------------------------------
    def footer(self) -> str:
        # A `detail:<group>` block counts as its section: the footer names USAGE, never the raw DETAIL:USAGE key.
        groups = list(dict.fromkeys(_section(row.group) for row in self.rows if row.kind == "heading"))
        focus = self.rows[self._index()] if self.rows else None
        section = _section(focus.group) if focus else ""
        at = groups.index(section) + 1 if section in groups else 0
        label = section.upper()
        first, last = self.top + 1, min(len(self.rows), self.top + self.body)
        return (f"{label} {at}/{len(groups)} · rows {first}–{last}/{len(self.rows)} · "
                "Tab focus · Enter open · ↑↓ scroll · ? help")

    def paint(self) -> str:
        if self.pane is not None:
            lines = self.pane[self.pane_top:self.pane_top + self.body]
            footer = f"pane {self.pane_top + 1}–{self.pane_top + len(lines)}/{len(self.pane)} · Esc closes · q quit"
        else:
            lines: list[str] = []
            for row in self.window():
                focused = row.id == self.focus_id and row.kind in _FOCUSABLE
                text = row.text.replace(RESET, RESET + REVERSE) if focused else row.text
                lines.append(f"{REVERSE}>{text}{RESET}" if focused else f" {text}")
            footer = self.footer()
        lines += [""] * (self.body - len(lines))
        return "\n".join([*lines, footer]) + "\n"
