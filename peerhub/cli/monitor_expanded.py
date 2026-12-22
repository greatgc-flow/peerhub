"""Prepare detail sections and fit them to the monitor viewport."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from peerhub.core.text import clean_text
from peerhub.cli.monitor_alert_view import group_error
from peerhub.cli.monitor_compact import FrameFacts
from peerhub.cli.monitor_layout import (
    as_dict,
    dict_items,
    group_data,
    fit_fields,
    fit_text,
    rich_section_entries,
    section_rule,
)
from peerhub.cli.monitor_format import pool_key
from peerhub.cli.monitor_legend import FRAME_DETAIL_ORDER
from peerhub.cli.monitor_leads_view import PARTIAL_LOOKUP_REASONS
from peerhub.cli.monitor_links import link_profiles
from peerhub.cli.monitor_quota_view import display_peer_quotas
from peerhub.cli.monitor_running_view import ask_split, running_total
from peerhub.cli.monitor_sections import group_label, group_lines


_FAILED_OR_CUT = {"error", "failed", "unavailable", "partial", "truncated", "capped"}
_FAILED_REASONS = PARTIAL_LOOKUP_REASONS | {"profile_config_unavailable"}  # failed reads whose state says "unknown"
_NOTHING_READ_YET = {"utility_unavailable", "refreshing"}
_READ_REPORTS = ("errors", "alert_sources", "_decision_read_errors")  # the payload's own record of its reads


def _read_failed_or_cut(value: object, key: str = "") -> bool:
    """Whether any state in `value` says a read failed or was cut. An UNKNOWN or STALE value was read: its own row
    marks it. The state of an ask is the outcome of its run, so `asks` holds no read state. Without the utility that
    reads a value (no NVIDIA GPU, for example) there was nothing to read, and a first probe still running has not
    failed. Private keys hold figures derived from what was read."""
    if key == "asks" or (key.startswith("_") and key != "_decision_read_errors"):
        return False
    if key in {"errors", "_decision_read_errors"} or key.endswith(("truncated", "probe_error")):
        return bool(value)
    if isinstance(value, Mapping):
        fields = cast(Mapping[str, object], value)
        return any(_read_failed_or_cut(child, "state" if key == "alert_sources" else str(name))
                   for name, child in fields.items()
                   if fields.get(str(name).removesuffix("_status") + "_reason") not in _NOTHING_READ_YET)
    if isinstance(value, Sequence) and not isinstance(value, str):
        return any(_read_failed_or_cut(child) for child in cast(Sequence[object], value))
    if key == "reason":
        return str(value) in _FAILED_REASONS
    is_state = key in {"status", "state", "read", "coverage"} or key.endswith(("_status", "_state", "_read"))
    return is_state and str(value).lower() in _FAILED_OR_CUT


@dataclass(frozen=True)
class DetailSections:
    selected: list[str]
    groups: dict[str, Any]
    footer: str


def detail_sections(payload: dict[str, Any], facts: FrameFacts) -> DetailSections:
    groups = facts.groups
    selected_raw = payload.get("selected_groups")
    selected = ([str(g) for g in cast(Sequence[Any], selected_raw)]
                if isinstance(selected_raw, Sequence) and not isinstance(selected_raw, str) else list(groups))
    selected = [g for g in selected if g not in {"overview", "coverage", "system"}]
    context_sessions = dict_items(group_data(groups, "context").get("sessions"))
    if not any(item.get("_efficiency_ref") or as_dict(item.get("context")).get("state") in {"MEASURED", "ESTIMATED"}
               for item in context_sessions):
        selected = [g for g in selected if g != "context"]
    coverage_partial = _read_failed_or_cut({"groups": groups, **{key: payload.get(key) for key in _READ_REPORTS}})
    coverage_data = group_data(groups, "coverage")
    scope_note = "No scope evidence" if "scopes" in coverage_data and not coverage_data["scopes"] else ""
    footer = "Coverage: " + (scope_note or ("partial" if coverage_partial else "complete"))
    pool_rows = {pool_key(row): row for row in facts.pools}
    display_groups = dict(groups)
    activity = as_dict(groups.get("activity"))
    execution = as_dict(groups.get("execution"))
    if isinstance(activity.get("data"), Mapping) and isinstance(execution.get("data"), Mapping):
        # #394: the leases decide what runs; the sampled certainty counts of EXECUTION do not
        activity_data = as_dict(activity.get("data"))
        running_asks = running_total(activity_data, ask_split(activity_data)[0])
        display_groups["execution"] = {**execution, "data": {**as_dict(execution.get("data")), "_running_asks": running_asks}}
    peers_group = as_dict(groups.get("peers"))
    if isinstance(peers_group.get("data"), Mapping):
        peers_data = as_dict(peers_group.get("data"))
        display_groups["peers"] = {**peers_group, "data": {**peers_data,
            "peers": display_peer_quotas(payload, dict_items(peers_data.get("peers")), facts.observations, pool_rows)}}
    report = as_dict(group_data(groups, "peers").get("facts_report"))
    # Every facts_report reason is a drift reason ("ag: unknown_pool", "cc: version_drift").
    drift_peers = sorted({str(reason).split(":")[0] for reason in cast(list[object], report.get("reasons") or [])})
    if drift_peers and "capacity" not in selected:
        footer += "; DRIFT:" + ",".join(drift_peers)
    return DetailSections(selected, display_groups, footer)


_PROFILE_DETAIL_GROUPS = {"peers", "execution", "sessions", "usage", "runtime"}


def detail_blocks(payload: dict[str, Any], facts: FrameFacts, details: DetailSections, *,
                  rich: bool, paint: bool, unicode: bool, target: int, height: int | None,
                  keep: str | None, expand: bool, adaptive: bool = False
                  ) -> Iterator[tuple[str, bool, list[str], list[list[str]]]]:
    selected = details.selected
    detail_groups = [gid for gid in dict.fromkeys((*FRAME_DETAIL_ORDER, *selected)) if gid in selected]
    profile_urls = as_dict(payload.get("_profile_urls"))
    for group_id in detail_groups:
        if group_id in {"activity", "alerts", "capacity", "store"} or (adaptive and group_id in {"context", "sessions"}
                and "actors" in group_data(details.groups, "context")):
            continue
        group = as_dict(details.groups.get(group_id))
        status = clean_text(group.get("status") or "UNKNOWN").upper()
        group_width = max(1, target - 1) if rich else target
        rows, _ = group_lines(group_id, group, width=group_width, unicode=unicode,
                                elapsed_seconds=facts.elapsed, read_at=facts.read_at, expand=expand, color=paint, keep=keep, rich=rich,
                                bounded=height is not None and not rich, guide_url=payload.get("_state_doc_url"),
                                profile_urls=profile_urls, adaptive=adaptive)
        failed = status in {"ERROR", "FAILED"}
        if failed:
            rows.insert(0, group_error(payload, group_id))
        label = group_label(group_id, group, status)
        if rich:
            head, entries = rich_section_entries(label, rows, target, unicode, paint)
        else:
            # The append-only frame cuts a long row; a viewport drops whole trailing fields and says so.
            fit_row = fit_text if height is None else fit_fields
            head = [section_rule(label, target, unicode)]
            entries = [[fit_row(row, target, unicode)] for row in rows]
        if profile_urls and group_id in _PROFILE_DETAIL_GROUPS:
            head = [link_profiles(line, profile_urls) for line in head]
            entries = [[link_profiles(line, profile_urls) for line in entry] for entry in entries]
        yield group_id, failed, head, entries


def render_expanded_frame(payload: dict[str, Any], *, view: str = "rich", color: bool = False,
                          unicode: bool = True, width: int = 100, height: int | None = None,
                          expand: bool = False, keep: str | None = None) -> str:
    """Render a prepared payload directly, as used by the detail-section tests."""
    from peerhub.cli.monitor_view import render_frame

    lines = render_frame(payload, view=view, color=color, unicode=unicode, width=width,
                         height=height, expand=True, keep=keep, section_details=expand)
    return "\n".join(lines) + "\n" if lines else ""
