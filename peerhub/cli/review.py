"""Summarize framed scoring reviews for the lead."""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from peerhub.extensions.batch import ReviewFormatError, parse_review_lines

_CATEGORIES = ("SAFETY", "PRE-EXISTING", "EDGE")
_ITEM = re.compile(r"(?:- |[0-9]+\. )[ \t]*\S")
_SHA_VALUE = r"[0-9a-f]{7,40}"
_SHA = re.compile(rf"(?i)(?:reviewed(?:[-_ ](?:commit|sha))?|commit[-_ ]sha|sha)\s*[:=]\s*({_SHA_VALUE})\b")
_REVIEWED_SHA_LINE = re.compile(rf"(?i)Reviewed-SHA:[ \t]*({_SHA_VALUE})")


def _reviewed_sha(text: str) -> str | None:
    match = _SHA.search(text)
    return match.group(1).lower() if match else None


def _parse_findings(report: str, *, require_sha: bool) -> tuple[list[int], str | None]:
    lines = report.split("\n")
    index = 0
    counts: list[int] = []
    for category in _CATEGORIES:
        line = lines[index] if index < len(lines) else None
        if line == f"{category}: none":
            counts.append(0)
            index += 1
            continue
        if line != f"{category}:":
            raise ReviewFormatError(3 + index, f"{category}: none or {category}: followed by findings")

        index += 1
        if index < len(lines) and lines[index].strip(" \t") == "none":
            counts.append(0)
            index += 1
            continue
        count = 0
        while index < len(lines):
            line = lines[index]
            if _ITEM.match(line):
                count += 1
            elif not (count and line.startswith((" ", "\t"))):
                break
            index += 1
        if count == 0:
            raise ReviewFormatError(3 + index, "none, - <finding>, or 1. <finding>")
        counts.append(count)
    trailer = lines[index] if index < len(lines) else None
    if trailer is not None:
        if not _SHA.fullmatch(trailer) and not (require_sha and trailer.lower().startswith("reviewed-sha:")):
            raise ReviewFormatError(3 + index, "Reviewed-SHA: <commit SHA> or END REPORT")
        if index + 1 < len(lines):
            raise ReviewFormatError(4 + index, "END REPORT")
    return counts, trailer


def _nested_frame(frame: list[str]) -> tuple[int, int, str] | None:
    """Locate one inner frame inside an identical outer frame; return (start, end, outer SHA) or None."""
    if (len(frame) < 8 or frame[2] != "REPORT" or frame[-1] != "END REPORT"
            or frame[3] not in ("VERDICT: AGREE", "VERDICT: OBJECT")):
        return None
    end = next((i for i in range(4, len(frame)) if frame[i] == "END REPORT"), len(frame) - 1)
    if end == len(frame) - 1:
        return None
    if frame[3] != frame[0]:
        raise ReviewFormatError(3, f"the nested review to repeat the outer {frame[0]}")
    if frame[4] != frame[1]:
        raise ReviewFormatError(4, f"the nested review to repeat the outer {frame[1]}")
    tail = frame[end + 1:-1]
    match = _REVIEWED_SHA_LINE.fullmatch(tail[0]) if len(tail) == 1 else None
    if match is None:
        raise ReviewFormatError(end + 1, "one outer Reviewed-SHA line, then END REPORT")
    return 3, end + 1, match.group(1).lower()


def _summary(path: str | Path, *, require_sha: bool) -> tuple[str, int, int, int, int, str, str | None]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: cannot read review; next: provide a readable UTF-8 review file") from exc
    lines = text.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n").split("\n")
    offset = 0
    frame = lines
    try:
        if re.fullmatch(r"```[\w-]*", lines[0]):
            if "```" not in lines[1:]:
                raise ReviewFormatError(len(lines), "a closing ``` on its own line")
            closing = lines.index("```", 1)
            if closing != len(lines) - 1:
                raise ReviewFormatError(closing + 1, "end of file after the closing ```")
            offset = 1
            frame = lines[1:-1]
        outer_sha: str | None = None
        outer = _nested_frame(frame)
        if outer is not None:
            start, end, outer_sha = outer
            offset += start
            frame = frame[start:end]
        verdict, score, report, _ = parse_review_lines(frame)
        counts, trailer = _parse_findings(report, require_sha=require_sha)
        if outer is not None:
            inner = _REVIEWED_SHA_LINE.fullmatch(trailer or "")
            if inner is None or inner.group(1).lower() != outer_sha:
                raise ReviewFormatError(len(frame) - 1, "the nested review to carry the outer Reviewed-SHA")
    except ReviewFormatError as exc:
        index = exc.index + offset
        found = repr(lines[index]) if index < len(lines) else "<end of file>"
        raise ValueError(f"{path}:{index + 1}: {found}; next: expected {exc}") from exc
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
        try:
            summary = _summary(path, require_sha=expect_sha is not None)
        except ValueError as exc:
            print(f"[review_format_invalid] {exc}", file=sys.stderr)
            return 2
        reviewed_sha = summary[-1]
        if expect_sha is not None and reviewed_sha != expect_sha:
            reason = f"found {reviewed_sha}" if reviewed_sha else "missing or invalid Reviewed-SHA line"
            print(f"[review_sha_unverified] {path}: expected Reviewed-SHA {expect_sha}, {reason}", file=sys.stderr)
            return 2
        summaries.append(summary)
    if not summaries:
        print("[invalid_arguments] next: provide at least one review path", file=sys.stderr)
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
