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
_SHA_VALUE = r"[0-9a-f]{7,40}"
_SHA = re.compile(rf"(?i)(?:reviewed(?:[-_ ](?:commit|sha))?|commit[-_ ]sha|sha)\s*[:=]\s*({_SHA_VALUE})\b")
_REVIEWED_SHA_LINE = re.compile(rf"(?i)Reviewed-SHA:[ \t]*({_SHA_VALUE})")


def _reviewed_sha(text: str) -> str | None:
    match = _SHA.search(text)
    return match.group(1).lower() if match else None


def _parse_findings(report: str) -> tuple[list[int], str | None] | None:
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
    return (counts, line) if next(lines, None) is None else None


def _summary(path: str | Path, *, require_sha: bool) -> tuple[str, int, int, int, int, str, str | None] | None:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    receipt = parse_review_receipt(text)
    if receipt is None:
        return None
    verdict, score, report, _ = receipt
    findings = _parse_findings(report)
    if findings is None:
        return None
    counts, trailer = findings
    if trailer is not None and not _SHA.fullmatch(trailer):
        if not (require_sha and trailer.lower().startswith("reviewed-sha:")):
            return None
    safety, pre, edge = counts
    match = _REVIEWED_SHA_LINE.fullmatch(trailer or "")
    sha = match.group(1).lower() if match else None
    if sha is None and not require_sha:
        sha = _reviewed_sha(text)
        if sha is None:
            try:
                metadata = json.loads(Path(f"{path}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError):
                metadata = None
            if isinstance(metadata, dict):
                sha = _reviewed_sha(json.dumps(metadata))
    return str(path), score, safety, pre, edge, verdict, sha


def run_review_summary(
    paths: Sequence[str | Path], *, json_output: bool = False, expect_sha: str | None = None,
) -> int:
    """Print ordered summaries once every file has been validated."""
    if expect_sha is not None:
        expect_sha = expect_sha.lower()
        if not re.fullmatch(r"(?i)[0-9a-f]{40}", expect_sha):
            print("[invalid_arguments] --expect-sha requires exactly 40 hexadecimal digits", file=sys.stderr)
            return 2

    summaries: list[tuple[str, int, int, int, int, str, str | None]] = []
    for path in paths:
        summary = _summary(path, require_sha=expect_sha is not None)
        if summary is None:
            break
        reviewed_sha = summary[-1]
        if expect_sha is not None and reviewed_sha != expect_sha:
            reason = f"found {reviewed_sha}" if reviewed_sha else "missing or invalid Reviewed-SHA line"
            print(f"[review_sha_unverified] {path}: expected Reviewed-SHA {expect_sha}, {reason}", file=sys.stderr)
            return 2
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
