"""Build activity sections at the frame's requested detail level."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from peerhub.cli.monitor_alert_view import group_error
from peerhub.cli.monitor_layout import as_dict, heading_rule, rich_section
from peerhub.cli.monitor_leads_view import compact_leads, expanded_leads
from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.cli.monitor_recent_view import compact_recent, expanded_recent
from peerhub.cli.monitor_running_view import compact_running, expanded_running
from peerhub.core.text import clean_text


@dataclass
class ActivitySections:
    running: list[str] | None = None
    running_total: int = 0
    running_sizes: list[int] = field(default_factory=list[int])  # --expand: the lines of each ask
    leads: list[str] | None = None
    leads_total: int = 0
    recent: list[str] | None = None
    recent_short: list[str] | None = None


def activity_sections(payload: dict[str, Any], groups: dict[str, Any], *, now: float | None,
                      width: int, unicode: bool, keep: str | None, rich: bool, paint: bool,
                      expand: bool, bounded: bool, selected: bool,
                      elapsed: float, adaptive: bool = False) -> ActivitySections:
    activity = ActivitySections()
    if not selected:
        return activity
    group = as_dict(groups.get("activity"))
    readable = isinstance(group.get("data"), Mapping)
    data = as_dict(group.get("data"))
    links = bool(payload.get("_file_links"))
    if not expand:
        if readable:
            activity.running, activity.running_total = compact_running(
                data, width, unicode, keep, rich=rich, paint=paint, links=links, adaptive=adaptive)
            activity.recent = compact_recent(data, groups, width, unicode, keep, rich=rich, paint=paint, links=links, adaptive=adaptive)
        activity.leads, activity.leads_total = compact_leads(
            groups, elapsed if now is None else now, width, unicode, keep, rich=rich, paint=paint, adaptive=adaptive)
        if readable:
            return activity
    if not readable:
        failed = clean_text(group.get("status") or "").upper() in {"ERROR", "FAILED"}
        head = f"{FRAME_SECTIONS['running']} ? | activity {'read failed' if failed else 'not read'}"
        if expand:
            why = group_error(payload, "activity") if failed else "data unavailable"
            activity.running = rich_section(head, [why], width, unicode, paint) if rich else [head, why]
        else:
            activity.running = [heading_rule(head, width, unicode, paint) if rich else head]
    else:
        activity.recent, activity.recent_short = expanded_recent(
            data, groups, width, unicode, keep, bounded=bounded, rich=rich, paint=paint, links=links)
        activity.running = expanded_running(data, width, unicode, keep, rich=rich, paint=paint, links=links,
                                            sizes=activity.running_sizes)
        activity.leads = expanded_leads(data, now, width, unicode, keep, rich=rich, paint=paint)
    return activity
