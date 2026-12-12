"""Native structured output for vote and review verdicts (#979).

A CLI that validates its final reply against `VERDICT_SCHEMA` returns a JSON object. `verdict_frame` turns that
object into the text frame the receipt parser already reads; anything else returns None and the reply text is
kept, so text parsing stays the fallback.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import cast

STRUCTURED_OPTION = "structured_output"
STRUCTURED_CLASSES = frozenset({"vote", "review"})
SCHEMA_FILE = "verdict.schema.json"
_KEYS = ("verdict", "score", "report")

# Strict-mode compatible: every property required, no extras (codex `--output-schema` requires both).
VERDICT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["AGREE", "OBJECT"]},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "report": {"type": "string"},
    },
    "required": list(_KEYS),
    "additionalProperties": False,
}
VERDICT_SCHEMA_JSON = json.dumps(VERDICT_SCHEMA, separators=(",", ":"))


def write_schema(directory: Path) -> Path:
    """Write the verdict schema into a per-ask directory and return its path."""
    path = directory / SCHEMA_FILE
    path.write_text(VERDICT_SCHEMA_JSON + "\n", encoding="utf-8", newline="\n")
    return path


def verdict_frame(value: object) -> str | None:
    """The `VERDICT/SCORE/REPORT` frame of a schema-shaped verdict object, or None for anything else."""
    if not isinstance(value, dict):
        return None
    row = cast(dict[str, object], value)
    verdict, score, report = (row.get(key) for key in _KEYS)
    if (set(row) != set(_KEYS) or verdict not in ("AGREE", "OBJECT") or type(score) is not int
            or not 0 <= score <= 100 or not isinstance(report, str)):
        return None
    body = report.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not body.strip():
        return None
    return f"VERDICT: {verdict}\nSCORE: {score}/100\nREPORT\n{body}\nEND REPORT"


def json_object(text: str) -> object | None:
    """A reply whose whole text is one JSON value, else None."""
    try:
        return cast(object, json.loads(text))
    except ValueError:
        return None
