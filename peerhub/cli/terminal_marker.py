"""Emit the producer's human log marker after durable settlement."""
from __future__ import annotations

import sys
from typing import TextIO

from peerhub.core.text import one_line_cause


def emit_terminal_marker(*, completed: bool, reason: str | None = None, log: TextIO | None = None) -> None:
    marker = "DONE" if completed else f"STOP: {one_line_cause(reason or '') or 'blocked'}"
    print(marker, file=sys.stderr if log is None else log, flush=True)
