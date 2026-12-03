"""Validate and render the portable lead settings catalog."""
from __future__ import annotations

from datetime import date
from importlib.resources import files
import re
import tomllib
from typing import Any, cast


# Identity rules describe the catalog's permitted rows, not runtime adapter selection.
_ROW_RULES = {
    ("cc", "bashOutputMaxChars", "settings"): ({"verified", "unverified"}, None),
    ("cc", "bashEditDiffEnabled", "settings"): ({"advisory", "unverified"}, "CLAUDE_CODE_BASH_EDIT_DIFF"),
    ("cc", "autoCompactWindow", "settings"): ({"unverified"}, None),
    ("cx", "tool_output_token_limit", "settings"): ({"unverified"}, None),
    ("ag", "AGY_CLI_AUTO_COMPACT_OVERRIDE", "env"): ({"unverified"}, None),
}
UNAVAILABLE = "Settings data unavailable. Check your CLI schema."


def _single_line(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.splitlines() == [value]


def load_orchestrator_settings(source: str | None = None) -> list[dict[str, Any]]:
    if source is None:
        source = files("peerhub.config_data").joinpath("orchestrator-settings.toml").read_text(encoding="utf-8")
    invalid = "Invalid orchestrator settings data"
    try:
        data = tomllib.loads(source)
    except ValueError as exc:
        raise ValueError(invalid) from exc
    if (set(data) != {"schema_version", "settings"} or type(data["schema_version"]) is not int
            or data["schema_version"] != 1 or not isinstance(data["settings"], list)):
        raise ValueError(invalid)
    seen: set[tuple[str, str, str]] = set()
    rows = cast(list[object], data["settings"])
    validated: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            raise ValueError(invalid)
        row = cast(dict[str, Any], item)
        cli, key, source_kind, status = (row.get(field) for field in ("cli", "key", "source", "status"))
        if not (isinstance(cli, str) and isinstance(key, str) and isinstance(source_kind, str)
                and isinstance(status, str)):
            raise ValueError(invalid)
        identity = (cli, key, source_kind)
        rules = _ROW_RULES.get(identity)
        if identity in seen or rules is None or status not in rules[0]:
            raise ValueError(invalid)
        seen.add(identity)
        allowed = {"cli", "key", "source", "status", "checked", "effect", "cli_version", "settles"}
        if type(row.get("checked")) is not date or not _single_line(row.get("effect")):
            raise ValueError(invalid)
        if ("settles" in row or status != "verified") and not _single_line(row.get("settles")):
            raise ValueError(invalid)
        if "cli_version" in row:
            version = row["cli_version"]
            if not isinstance(version, str) or re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is None:
                raise ValueError(invalid)
        if status == "verified":
            allowed.update(("default", "min", "max", "unit"))
            low, default, high = (row.get(field) for field in ("min", "default", "max"))
            if (type(low) is not int or type(default) is not int or type(high) is not int
                    or not 1 <= low <= default <= high <= 128000 or row.get("unit") != "characters"):
                raise ValueError(invalid)
        if status == "advisory" and rules[1] is not None and row.get("env_override") == rules[1]:
            allowed.add("env_override")
        if row.keys() - allowed:
            raise ValueError(invalid)
        validated.append(row)
    return validated


def render_orchestrator_settings(rows: list[dict[str, Any]] | None = None) -> str:
    if rows is None:
        try:
            rows = load_orchestrator_settings()
        except (OSError, ValueError):
            return UNAVAILABLE
    lines: list[str] = []
    for row in rows:
        prefix = f"{row['cli'].upper()} {row['key']}: "
        if row["status"] == "verified":
            version = row.get("cli_version")
            confirmation = f"CLI version {version}." if version else "Confirm this key in your CLI version."
            lines.append(prefix + f"default {row['default']} {row['unit']} (range {row['min']}–{row['max']}; "
                         f"checked {row['checked']}). {row['effect']} {confirmation}")
        else:
            status = "advisory" if row["status"] == "advisory" else "unverified, do not set"
            lines.append(prefix + f"{status}. {row['effect']} Check: {row['settles']}")
    return "\n  ".join(lines) if lines else UNAVAILABLE
