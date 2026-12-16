"""Render monitor verdicts, alert rows, and read failures."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_layout import (
    as_dict,
    cell_text,
    compact_age,
    dict_items,
    heading_rule,
    view_separator,
    rich_section,
    section_rule,
)
from peerhub.cli.monitor_legend import FRAME_SECTIONS


_ALERT_SOURCES = {"activity": "asks", "capacity": "quota", "accounts": "accounts", "facts": "facts", "spikes": "spikes"}
_SOURCE_PHRASES = {
    "not_selected": ("not read", "not selected"),
    "error": ("read failed", "read failed"),
    "truncated": ("partial", "partial (sample cut)"),
    "stale": ("stale", "stale"),
    "unknown": ("unknown", "unknown (no 7-day pool has a number)"),
}
_SOURCE_DEFAULT = ("not read", "not read")


def frame_alerts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The read model's alerts plus the agy token-use stop, which only the live monitor knows (before the low ones)."""
    alerts = dict_items(payload.get("alerts"))
    if "STOPPED" in str(payload.get("refresh_state") or ""):
        stop: dict[str, Any] = {"id": "a7:agy stop", "code": "a7", "kind": "agy stop", "subject": "next: --allow-agy-token-use to continue",
                                "age_s": None, "severity": "high"}
        at = next((i for i, item in enumerate(alerts) if item.get("severity") != "high"), len(alerts))
        alerts = [*alerts[:at], stop, *alerts[at:]]
    return alerts


def unread_sources(payload: dict[str, Any]) -> list[str]:
    """Expanded disclosure of every alert source that was not read completely."""
    if not isinstance(raw := payload.get("alert_sources"), Mapping):
        return ["source alerts: not read"]
    sources = as_dict(cast(object, raw))
    given = as_dict(sources.get("reasons"))
    rows: list[str] = []
    for key in _ALERT_SOURCES:
        if key == "spikes" and key not in sources:
            continue  # a payload from before the spike source existed
        status = sources.get(key)
        if status != "read":
            text = given.get(key)
            reason = clean_text(text) if isinstance(text, str) and text.strip() else _SOURCE_PHRASES.get(str(status), _SOURCE_DEFAULT)[1]
            rows.append(f"source {key}: {reason}")
    return rows


def _alert_row(alert: dict[str, Any], unicode: bool = True, keep: str | None = None, sep: str = " | ") -> str:
    age = finite_number(alert.get("age_s"))
    return sep.join((f"{cell_text(alert.get('kind'), unicode, '?', keep)}: {cell_text(alert.get('subject'), unicode, '?', keep)}",
                     f"age {'-' if age is None else compact_age(age)}", cell_text(alert.get("severity"), unicode, "?", keep),
                     cell_text(alert.get("code"), unicode, "?", keep)))


def _safe_error_reason(value: object) -> str:
    """Expose a bounded exception class only; never print raw exception text."""
    raw = clean_text(value)
    code = raw.split(":", 1)[0].strip().split(".")[-1]
    allowed = {"OperationalError", "DatabaseError", "DataError", "IntegrityError", "ProgrammingError",
               "InterfaceError", "SchemaVersionError", "PermissionError", "FileNotFoundError", "OSError"}
    return f"{code}: database read failed" if code in allowed else "database read failed"


_ERROR_SOURCES = {  # the reads a group is made of: a group without an error of its own names the first that failed
    "overview": ("sessions", "execution"), "peers": ("sessions", "capacity"), "sessions": ("sessions", "execution"),
    "usage": ("sessions", "execution"), "context": ("sessions", "execution"), "runtime": ("sessions", "execution"),
    "execution": ("execution",), "coverage": ("execution",), "capacity": ("capacity",), "store": ("store",),
}


def group_error(payload: dict[str, Any], group_id: str) -> str:
    """The row a failed group starts with: the class of its error only (`_safe_error_reason`)."""
    errors = as_dict(payload.get("errors"))
    error = errors.get(group_id)
    if error is None:
        error = next((errors[key] for key in _ERROR_SOURCES.get(group_id, (group_id,)) if key in errors), None)
    return _safe_error_reason(error)


def alert_section(payload: dict[str, Any], width: int, unicode: bool, keep: str | None, *,
                   rich: bool, paint: bool, expand: bool, notices: list[str] | None = None,
                  disclose_unread: bool = False) -> list[str] | None:
    alerts = frame_alerts(payload)
    unread = unread_sources(payload) if disclose_unread else []
    # #1154: a per-family fact (version drift, reply spike) names its versions and counts in the compact view too.
    shown = [alert for alert in alerts if alert.get("code") == "a7" or alert.get("fact")]
    if not (notices or shown or (expand and (alerts or unread))):
        return None
    data = {"alerts": alerts, "unread": unread}
    sep = view_separator(unicode, rich)
    noun = "alert" if len(alerts) == 1 else "alerts"
    head = sep.join(("ATTN details", f"{len(alerts)} {noun}"))
    visible = data if expand else {"alerts": shown}
    rows = [*alert_rows(visible, unicode, keep, sep), *(notices or [])]
    if rich and expand:
        return rich_section(head, rows, width, unicode, paint)
    if rich:
        return [heading_rule(head, width, unicode, paint, accent="warn"), *(" " + row for row in rows)]
    return [section_rule(head, width, unicode), *rows]


def alert_label(data: dict[str, Any]) -> str:
    return f"{FRAME_SECTIONS['alerts']} {len(dict_items(data.get('alerts')))}"


def alert_rows(data: dict[str, Any], unicode: bool, keep: str | None, sep: str) -> list[str]:
    rows = [_alert_row(alert, unicode, keep, sep) for alert in dict_items(data.get("alerts"))]
    rows.extend(cell_text(row, unicode, "-", keep) for row in cast(list[object], data.get("unread") or []))  # A7
    return rows
