"""Build activity sections at the frame's requested detail level."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from peerhub.cli.monitor_alert_view import group_error
from peerhub.cli.monitor_layout import as_dict, heading_rule, rich_section
from peerhub.cli.monitor_leads_view import compact_leads, plain_leads, rich_leads
from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.cli.monitor_recent_view import compact_recent, expanded_recent
from peerhub.cli.monitor_running_view import compact_running, plain_running, rich_running
from peerhub.core.text import clean_text


@dataclass
class ActivitySections:
    running: list[str] | None = None
    running_total: int = 0
    leads: list[str] | None = None
    leads_total: int = 0
    recent: list[str] | None = None
    recent_short: list[str] | None = None


def activity_sections(payload: dict[str, Any], groups: dict[str, Any], *, now: float | None,
                      width: int, unicode: bool, keep: str | None, rich: bool, paint: bool,
                      expand: bool, bounded: bool, selected: bool, detail_selected: bool,
                      elapsed: float) -> ActivitySections:
    activity = ActivitySections()
    if not (selected or detail_selected):
        return activity
    group = as_dict(groups.get("activity"))
    readable = isinstance(group.get("data"), Mapping)
    data = as_dict(group.get("data"))
    links = bool(payload.get("_file_links"))
    if not expand:
        if readable:
            activity.running, activity.running_total = compact_running(
                data, width, unicode, keep, rich=rich, paint=paint, links=links)
            activity.recent = compact_recent(data, groups, width, unicode, keep, rich=rich, paint=paint, links=links)
        activity.leads, activity.leads_total = compact_leads(
            groups, elapsed if now is None else now, width, unicode, keep, rich=rich, paint=paint)
    elif selected and readable:
        activity.recent, activity.recent_short = expanded_recent(
            data, groups, width, unicode, keep, bounded=bounded, rich=rich, paint=paint, links=links)

    if (expand and not detail_selected) or (not expand and readable):
        return activity
    if not readable:
        failed = clean_text(group.get("status") or "").upper() in {"ERROR", "FAILED"}
        head = f"{FRAME_SECTIONS['running']} ? | activity {'read failed' if failed else 'not read'}"
        if expand:
            why = group_error(payload, "activity") if failed else "data unavailable"
            activity.running = rich_section(head, [why], width, unicode, paint) if rich else [head, why]
        else:
            activity.running = [heading_rule(head, width, unicode, paint) if rich else head]
    elif rich:
        activity.running = rich_running(data, width, unicode, paint, keep, links=links)
        activity.leads = rich_leads(data, now, width, unicode, paint, keep)
    else:
        activity.running = plain_running(data, width, unicode, keep)
        activity.leads = plain_leads(data, now, width, unicode, keep)
    return activity
