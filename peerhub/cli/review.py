"""Summarize framed scoring reviews for the lead."""
from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path

from peerhub.extensions.batch import parse_review_receipt

_CATEGORIES = ("SAFETY", "PRE-EXISTING", "EDGE")
_ITEM = re.compile(r"(?:- |[0-9]+\. )[ \t]*\S")


def _finding_counts(report: str) -> list[int] | None:
    lines = iter(report.split("\n"))
    line = next(lines, None)
    counts: list[int] = []
    for category in _CATEGORIES:
        if line == f"{category}: none":
            counts.append(0)
            line = next(lines, None)
            continue
        if line != f"{category}:":
            return None

        count = 0
        line = next(lines, None)
        while line is not None:
            if _ITEM.match(line):
                count += 1
            elif not (count and line.startswith((" ", "\t"))):
                break
            line = next(lines, None)
        if count == 0:
            return None
        counts.append(count)
    return counts if line is None else None


def _summary(path: str | Path) -> str | None:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    receipt = parse_review_receipt(text)
    if receipt is None:
        return None
    _, score, report, _ = receipt
    counts = _finding_counts(report)
    if counts is None:
        return None
    safety, pre, edge = counts
    return f"{path} SCORE {score} SAFETY {safety} PRE {pre} EDGE {edge}"


def run_review_summary(paths: Sequence[str | Path]) -> int:
    """Print one line per input in order once every file has been validated."""
    summaries: list[str] = []
    for path in paths:
        summary = _summary(path)
        if summary is None:
            break
        summaries.append(summary)
    if not summaries or len(summaries) != len(paths):
        print("review_format_invalid", file=sys.stderr)
        return 2
    print("\n".join(summaries))
    return 0
