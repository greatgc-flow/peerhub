"""Keyboard and mouse focus over the rendered live monitor frame. Every action is read-only."""
from __future__ import annotations

import os
import re
import textwrap
from dataclasses import dataclass
from pathlib import Path

from peerhub._console import ANSI_ESCAPE, TraceView, visible_len
from peerhub.cli.monitor_links import GUIDE_TEXT, guide_text_url

_RUN_ID = re.compile(r"\b\d{12}\b")
_GROUP = re.compile(r"[A-Z]{4,}\b")
_HEADER_ROWS = 3
GUIDE_DOC = Path(__file__).resolve().parents[2] / "docs" / "monitor.md"
FOOTER = "Esc closes | Tab/Shift-Tab, arrows and Page Up/Down move | q or Ctrl-C exits"


@dataclass(frozen=True)
class Target:
    kind: str  # attn, db, guide, pools-help, tokens, group, row or result
    row: int  # zero-based frame row
    start: int  # first display column
    end: int  # one past the last display column
    key: str  # identity that survives a refresh of ages and counts
    text: str  # plain row text


def classify(index: int, text: str) -> str:
    if index == 0 and text.startswith("ATTN"):
        return "attn"
    if index < _HEADER_ROWS and ("DB:" in text or text.startswith("PeerHub Monitor")):
        return "db"
    if text.startswith("POOLS"):
        return "pools-help"
    if text.startswith("TOKENS"):
        return "tokens"
    if text.startswith("Guide"):
        return "guide"
    if text.startswith("peerhub") and "monitor open" in text:
        return "result"
    return "group" if _GROUP.match(text) or text.startswith("-- ") else "row"


def find_targets(lines: list[str]) -> list[Target]:
    """Targets in reading order: one per non-blank row, plus the header Guide link as its own target."""
    targets: list[Target] = []
    seen: dict[str, int] = {}
    for index, line in enumerate(lines):
        text = ANSI_ESCAPE.sub("", line).rstrip()
        if not text.strip():
            continue
        kind = classify(index, text)
        run = _RUN_ID.search(text)
        key = run[0] if run else re.sub(r"\d+", "", text)[:30]
        seen[f"{kind}:{key}"] = seen.get(f"{kind}:{key}", 0) + 1
        if seen[f"{kind}:{key}"] > 1:  # look-alike rows (digits only differ) keep distinct identities (K2)
            key = f"{key}#{seen[f'{kind}:{key}']}"
        targets.append(Target(kind, index, 0, visible_len(text), f"{kind}:{key}", text))
        for span, label, found in (("guide", GUIDE_TEXT, text.rfind(GUIDE_TEXT)), ("tokens", "[Tokens]", text.find("[Tokens]"))):
            if kind != span and found > 0 and (span == "tokens" or index < _HEADER_ROWS):
                start = visible_len(text[:found])
                targets.append(Target(span, index, start, start + len(label), f"{span}:link", text))
    return targets


class FocusState:
    """Focus, the open detail and the last result locator. The frame is repainted from the cached lines."""

    def __init__(self, *, rows: int = 24, columns: int = 80) -> None:
        self.rows, self.columns = rows, columns
        self.lines: list[str] = []
        self.targets: list[Target] = []
        self.index = 0
        self.key = ""
        self.detail: Target | None = None
        self.run_id = ""

    def update(self, text: str, *, rows: int, columns: int) -> None:
        """Take a new frame; focus stays on the same identity, or the same position when that row is gone."""
        self.rows, self.columns = rows, columns
        self.lines = text.splitlines()
        self.targets = find_targets(self.lines)
        found = next((n for n, target in enumerate(self.targets) if target.key == self.key), None)
        self.index = found if found is not None else min(self.index, max(0, len(self.targets) - 1))
        self._remember()

    def _remember(self) -> None:
        self.key = self.targets[self.index].key if self.targets else ""

    def move(self, step: int) -> None:
        if self.targets:
            self.index = max(0, min(len(self.targets) - 1, self.index + step))
            self._remember()

    def cycle(self, step: int) -> None:
        if self.targets:
            self.index = (self.index + step) % len(self.targets)
            self._remember()

    def open(self) -> None:
        if self.targets:
            target = self.targets[self.index]
            run = _RUN_ID.search(target.text)
            self.run_id = run[0] if run else self.run_id
            self.detail = target

    def click(self, row: int, column: int) -> None:
        """Select the target under a 1-based cell and open it, like Enter. Regions come from the painted frame."""
        hits = [n for n, target in enumerate(self.targets) if target.row == row - 1 and target.start < column <= target.end]
        if hits:
            self.index = hits[-1]  # a narrower span (Guide) sits after its row
            self._remember()
            self.open()

    def handle(self, key: str) -> bool:
        """Apply one key; True when the screen must be repainted."""
        if key in ("q", "ctrl-c"):
            raise KeyboardInterrupt
        if key.startswith("click:"):
            _, row, column = key.split(":")
            self.click(int(row), int(column))
            return True
        if self.detail is not None:
            if key == "esc":
                self.detail = None
                return True
            return False  # Tab and arrows move focus only after the detail is closed
        step = max(1, self.rows - 3)
        actions = {"tab": lambda: self.cycle(1), "shift-tab": lambda: self.cycle(-1), "down": lambda: self.move(1),
                   "up": lambda: self.move(-1), "pgdn": lambda: self.move(step), "pgup": lambda: self.move(-step),
                   "enter": self.open, "space": self.open}
        if key not in actions:
            return False
        actions[key]()
        return True

    def trace_view(self) -> TraceView:
        """Describe focus in the rendered frame. This view has no scroll offset."""
        body_height = max(0, self.rows - _HEADER_ROWS)
        if not self.targets:
            return TraceView(None, None, 0, body_height)
        target = self.targets[self.index]
        occurrence = sum(earlier.key == target.key for earlier in self.targets[:self.index])
        kind = "heading" if target.kind in {"attn", "db", "group", "pools-help"} else (
            "action" if target.kind in {"guide", "result", "tokens"} else "row"
        )
        return TraceView(f"{target.key}:{occurrence}", kind, 0, body_height)

    def paint(self) -> str:
        """The cached frame with the focused row reversed, or the open detail."""
        if self.detail is not None:
            return "\n".join(self._detail_lines(self.detail)) + "\n"
        lines = list(self.lines)
        if self.targets:
            row = self.targets[self.index].row
            lines[row] = "\x1b[7m" + lines[row].replace("\x1b[0m", "\x1b[0m\x1b[7m") + "\x1b[27m"
        return "\n".join(lines) + "\n"

    def _detail_lines(self, target: Target) -> list[str]:
        width = max(20, self.columns - 1)
        body = [f"DETAIL {target.kind} (row {target.row + 1})", ""]
        if target.kind == "guide":
            body += [f"{GUIDE_TEXT}: {guide_text_url(os.environ)}", "", *_guide_head()]
        elif target.kind == "result":
            body += ["Result locator (read-only):", re.sub(r"\bID\b", self.run_id or "ID", target.text)]
            body += [] if self.run_id else ["Focus a row with a run ID first to fill the ID."]
        else:
            body.append(target.text.strip())
        wrapped = [piece for line in body for piece in (textwrap.wrap(line, width) or [""])]
        return [*wrapped[:max(1, self.rows - 3)], "", FOOTER[:width]]


def _guide_head() -> list[str]:
    try:
        return GUIDE_DOC.read_text(encoding="utf-8").splitlines()[:12]
    except OSError:
        return []
