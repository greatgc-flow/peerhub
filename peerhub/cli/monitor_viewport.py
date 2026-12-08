"""The monitor viewport (design 08 D3): a window onto the document, with focus by row id, folds and panes.

`ViewState(rows, height, *, load_more=None, build=None, details=None)` holds the cached document. Keys repaint from
the cached rows and never read the store; the one exception is `load_more(group)`, called once when focus reaches the
last loaded row of a block whose heading reports more rows in the store. `build(folds)` returns the document for the
user's fold state; without it a fold key records the state only. `details` maps `db` and `tokens` to the lines of the
detail pane. Every action is read-only.
"""
from __future__ import annotations

import re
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
               "leads busy/total: leads with a running ask over all leads of the workspace")
HELP_LINES = (*KEY_HELP, "", *LEGEND_HELP)
_LOADED = re.compile(r"(\d+)/(\d+|\?)\s+loaded")  # `?`: the store total is known after the first page
_FOCUSABLE = {"heading", "row", "fold", "action"}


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
        self._saved: tuple[str, int] = ("", 0)
        self._asked: set[tuple[str, str]] = set()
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
            self._maybe_load()

    def _move(self, step: int) -> None:
        ids = self._ids()
        if ids:
            at = ids.index(self.focus_id) if self.focus_id in ids else 0
            self._focus(ids[max(0, min(len(ids) - 1, at + step))])

    def _cycle(self, step: int) -> None:
        heads = [row.id for row in self.rows if row.kind == "heading"]
        if not heads:
            return
        ids = self._ids()
        at = ids.index(self.focus_id) if self.focus_id in ids else 0
        ordered = ids[at + 1:] + ids[:at + 1] if step > 0 else ids[:at][::-1] + ids[at:][::-1]
        self._focus(next((row_id for row_id in ordered if row_id in heads), self.focus_id))

    def _maybe_load(self) -> None:
        """One scoped page read when focus reaches the last loaded row of a block with more rows in the store, or its
        heading or fold line when none is loaded yet (a live sample without a retained row)."""
        row = self.rows[self._index()] if self.rows else None
        if row is None or self.load_more is None or row.kind not in {"row", "heading", "fold"}:
            return
        block = [other for other in self.rows if other.group == row.group]
        loaded = [other for other in block if other.kind == "row"]
        if (loaded[-1] if loaded else row).id != row.id:
            return
        head = next((other for other in block if other.kind == "heading"), None)
        found = _LOADED.search(head.text) if head else None
        more = found is not None and (found[2] == "?" or int(found[1]) < int(found[2]))
        if found and more and (row.group, found[0]) not in self._asked:  # once per loaded count and total
            self._asked.add((row.group, found[0]))
            self.load_more(row.group)
            self._maybe_load()  # a page that only told the total (`100/?` to `100/130`) reads the next one

    def _activate(self) -> None:
        row = self.rows[self._index()] if self.rows else None
        if row is None:
            return
        if row.kind == "fold" or (row.kind == "heading" and row.fold == "closed"):
            self._set_fold(row.group, True)
        elif row.id == "head:status" and "[DB:" in row.text:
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
        if self.folds.get(row.group) is True or row.fold == "open":
            self._set_fold(row.group, False)
        else:
            head = f"head:{row.group}"
            if row.id != head and any(other.id == head for other in self.rows):
                self._focus(head)

    def _toggle_all(self) -> None:
        closed = {row.group for row in self.rows if row.kind == "fold" or (row.kind == "heading" and row.fold == "closed")}
        opened = {group for group, value in self.folds.items() if value}
        if closed:
            self.folds.update(dict.fromkeys(closed, True))
        else:
            self.folds.update(dict.fromkeys(opened, False))
        self._rebuild()

    def _set_fold(self, group: str, value: bool) -> None:
        self.folds[group] = value
        self._rebuild(prefer=(f"fold:{group}", f"head:{group}"))
        self._maybe_load()  # an opened block with no loaded row pages from its heading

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
        self._saved = (self.focus_id, self.top)
        self.pane, self.pane_top = lines, 0

    def _pane_key(self, key: str) -> bool:
        assert self.pane is not None
        if key == "esc":
            self.pane = None
            self.focus_id, self.top = self._saved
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
        self._adopt(list(rows), self.rows)

    def trace_view(self) -> TraceView:
        """Focus and scroll for the key trace: the row id, its kind, `top` and the body height."""
        row = next((row for row in self.rows if row.id == self.focus_id), None)
        kind = None if row is None else "heading" if row.kind == "heading" else "row" if row.kind == "row" else "action"
        return TraceView(row.id if row else None, kind, self.top, self.body)

    # -- painting ---------------------------------------------------------------------------------------------
    def footer(self) -> str:
        heads = [row.group for row in self.rows if row.kind == "heading" and not row.group.startswith("detail:")]
        groups = list(dict.fromkeys(heads))
        focus = self.rows[self._index()] if self.rows else None
        at = groups.index(focus.group) + 1 if focus and focus.group in groups else 0
        label = (focus.group.upper() if focus else "")
        first, last = self.top + 1, min(len(self.rows), self.top + self.body)
        return (f"{label} {at}/{len(groups)} · rows {first}–{last}/{len(self.rows)} · "
                "↑↓ PgUp PgDn Home End · ? help · q quit")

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
