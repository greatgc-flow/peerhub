"""Summarize framed scoring reviews for the lead."""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from peerhub.extensions.batch import parse_review_receipt

_CATEGORIES = ("SAFETY", "PRE-EXISTING", "EDGE")
_ITEM = re.compile(r"(?:- |[0-9]+\. )[ \t]*\S")
_SHA = re.compile(r"(?i)(?:reviewed(?:[-_ ](?:commit|sha))?|commit[-_ ]sha|sha)\s*[:=]\s*([0-9a-f]{7,40})\b")


def _reviewed_sha(text: str) -> str | None:
    match = _SHA.search(text)
    return match.group(1).lower() if match else None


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
    return counts if line is None or _SHA.fullmatch(line) else None


def _summary(path: str | Path) -> tuple[str, int, int, int, int, str, str | None] | None:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    receipt = parse_review_receipt(text)
    if receipt is None:
        return None
    verdict, score, report, _ = receipt
    counts = _finding_counts(report)
    if counts is None:
        return None
    safety, pre, edge = counts
    sha = _reviewed_sha(text)
    if sha is None:
        try:
            metadata = json.loads(Path(f"{path}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            metadata = None
        if isinstance(metadata, dict):
            sha = _reviewed_sha(json.dumps(metadata))
    return str(path), score, safety, pre, edge, verdict, sha


def run_review_summary(paths: Sequence[str | Path], *, json_output: bool = False) -> int:
    """Print ordered summaries once every file has been validated."""
    summaries: list[tuple[str, int, int, int, int, str, str | None]] = []
    for path in paths:
        summary = _summary(path)
        if summary is None:
            break
        summaries.append(summary)
    if not summaries or len(summaries) != len(paths):
        print("review_format_invalid", file=sys.stderr)
        return 2
    if json_output:
        print(json.dumps([dict(path=path, score=score, safety=safety, pre=pre, edge=edge,
                               verdict=verdict, reviewed_sha=sha)
                          for path, score, safety, pre, edge, verdict, sha in summaries]))
    else:
        print("\n".join(f"{path} VERDICT {verdict} SCORE {score} SAFETY {safety} PRE {pre} EDGE {edge}"
                        + (f" SHA {sha}" if sha else "")
                        for path, score, safety, pre, edge, verdict, sha in summaries))
    return 0
