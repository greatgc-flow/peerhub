"""Assemble the monitor's shared header and priority sections and fit the compact frame."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from peerhub.core.shell import format_shell_command
from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.compact_units import format_compact
from peerhub.cli.monitor_activity_view import activity_sections
from peerhub.cli.monitor_alert_view import alert_section, frame_alerts, group_error, unread_sources
from peerhub.cli.monitor_format import (
    display_min_quota, is_reset_pending, limit_pool_families, na_reason, ordered_pools, pool_family_ranges, pool_gap,
    pool_heading,
)
from peerhub.cli.monitor_layout import (
    as_dict,
    ascii_text,
    cell_width,
    compact_age,
    dict_items,
    format_count,
    group_data,
    live_quota_status,
    heading_rule,
    paint_role,
    pack_fields,
    utc_text,
    wrap_text,
    view_separator,
)
from peerhub.cli.monitor_leads_view import SessionBlock, session_block
from peerhub.cli.monitor_legend import QUOTA_NA
from peerhub.cli.monitor_links import GUIDE_TEXT, location_lines, osc_link
from peerhub.cli.monitor_quota_view import (
    POOLS_CAP,
    frame_consumers,
    frame_pools,
    pool_detail_lines,
    pool_section,
    quota_detail_notes,
    with_quota_verdict,
    selected_quota_readings,
)
from peerhub.cli.profile_stats import usable_line, usable_lines
from peerhub.cli.quota_format import early_restart_lines, format_left_percent, format_reset_credits
from peerhub.extensions.profile_stats import RELIABILITY_WINDOW_HOURS
from peerhub.cli.monitor_running_view import ask_split, running_total
from peerhub.cli.monitor_sections import billing_summary
from peerhub.cli.monitor_system_view import system_lines
from peerhub.cli.monitor_tokens_view import monitor_token_lines
from peerhub.extensions.diag_quota import quota_stale_line
from peerhub.extensions.monitor_view_model import monitor_read_state
from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY, QUOTA_PROBE_LOAD_LABEL, oldest_measured_quota_age


COMPACT_WIDTH = 100
COMPACT_MAX_LINES = 24
COMPACT_MAX_BYTES = 8192
# Design 08 D1: the frame's blocks in one order for every view; height is given back from the tail.
BLOCK_ORDER = ("system", "pools", "running", "actors", "recent", "leads", "tokens")
NO_READING_NOTE = quota_stale_line(None).partition(" -> ")[0]  # `quota: no reading`


def _safe_refresh_warning_labels(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    warnings = cast(Sequence[Any], value)
    labels: list[str] = []
    safe_reasons = {"probe_warning", "probe_timeout", "claude_usage_timeout", "gemini_usage_timeout",
                    "codex_usage_timeout", "provider_probe_error", "provider_probe_unavailable",
                    "auth_error", "quota_exhausted", "invalid_model", "usage_limit", "timeout",
                    "unavailable", "error", QUOTA_PROBE_LOAD_DELAY}
    for item in warnings[:3]:
        if not isinstance(item, str):
            labels.append("probe_warning")
            continue
        parts = [clean_text(part).strip() for part in item.split(":")]
        peer = parts[0].lower() if parts and parts[0].lower() in {"cc", "cx", "ag"} else ""
        reason = parts[1] if peer and len(parts) > 1 else (parts[0] if parts else "")
        code = reason.lower() if reason.lower() in safe_reasons else "probe_warning"
        label = f"probe {QUOTA_PROBE_LOAD_LABEL}" if code == QUOTA_PROBE_LOAD_DELAY else code
        labels.append(f"{peer} {label}".strip())
    if len(warnings) > 3:
        labels.append(f"+{len(warnings) - 3} warnings")
    return labels


@dataclass
class CompactFrame:
    """The compact frame before the budget: each section as built, with the totals its overflow line discloses."""
    verdict: str
    header: list[str] = field(default_factory=list[str])  # line 2 only
    db_source: str = "unknown"
    db_details: list[str] = field(default_factory=list[str])
    alerts: list[str] | None = None
    stopped: bool = False
    system: list[str] = field(default_factory=list[str])
    tokens: list[str] = field(default_factory=list[str])
    alert_details: list[str] = field(default_factory=list[str])
    running: list[str] | None = None  # [RUNNING header, *rows]; None when `activity` is not selected
    running_total: int = 0
    running_sizes: list[int] = field(default_factory=list[int])  # --expand: the lines of each ask in `running`
    leads: list[str] | None = None  # [LEADS header, *rows]; None when there is no lead to show and the read was complete
    leads_total: int = 0
    recent: list[str] | None = None  # [RECENT header, *rows]; None when there is no ended ask
    recent_short: list[str] | None = None  # --expand: the rows of `recent` (entries of two lines) as one line each
    usable: list[str] = field(default_factory=list[str])
    pools_cap: int = 0
    running_hint: str = ""
    pool_facts: list[str] = field(default_factory=list[str])
    pool_details: dict[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    pool_gap: list[str] = field(default_factory=list[str])
    pools: list[str] | None = None  # Heading lines when pool_entries are supplied, otherwise heading and plain notes.
    pools_total: int = 0
    pool_entries: list[list[str]] = field(default_factory=list[list[str]])
    pool_family_sizes: tuple[int, ...] = ()
    pool_ids: list[list[str]] = field(default_factory=list[list[str]])  # the row id of each line of pool_entries
    sessions: SessionBlock | None = None
    recent_notes: int = 0  # the USABLE lines right under the RECENT heading


def frame_bytes(lines: Sequence[str]) -> int:
    return sum(len(line.encode("utf-8")) + 1 for line in lines)


@dataclass(frozen=True)
class FrameFacts:
    groups: dict[str, Any]
    read_at: float | None
    elapsed: float
    consumers: dict[str, list[str]]
    observations: list[dict[str, Any]]
    quota: list[dict[str, Any]]
    pools: list[dict[str, Any]]

    @classmethod
    def read(cls, payload: dict[str, Any]) -> FrameFacts:
        consumers = frame_consumers(payload)
        read_at = finite_number(payload.get("read_at"))
        elapsed = finite_number(payload.get("display_elapsed_seconds")) or 0
        observations, quota, pools = frame_pools(payload, consumers)
        return cls(as_dict(payload.get("groups")), read_at, elapsed, consumers, observations, quota, pools)


def build_frame(payload: dict[str, Any], facts: FrameFacts, *, rich: bool, paint: bool, unicode: bool, width: int,
                height: int | None, keep: str | None, expand: bool, pool_width: int,
                adaptive: bool = False) -> CompactFrame:
    """Build the priority sections before the document applies its height fit."""
    sep = view_separator(unicode, rich)
    groups = facts.groups
    selected = payload.get("selected_groups")
    selected_ids = set(cast(list[str], selected)) if isinstance(selected, list) else set(groups)
    read_at = facts.read_at
    now = read_at if read_at is not None else 0
    elapsed = facts.elapsed
    consumers, observations, quota, rows = facts.consumers, facts.observations, facts.quota, facts.pools
    payload = with_quota_verdict(payload, rows)
    store = as_dict(payload.get("store_selection"))
    source = clean_text(store.get("source") or "unknown")
    stamp = utc_text(now, "%Y-%m-%d %H:%MZ") if read_at is not None else None
    live_refresh = as_dict(payload.get("_live_refresh"))
    age_readings = dict_items(payload.get("_quota_age_readings", quota))
    if "selected_pools" in live_refresh:
        age_readings = selected_quota_readings(age_readings, live_refresh["selected_pools"])
    oldest = oldest_measured_quota_age(age_readings)
    age = oldest + elapsed if oldest is not None else None
    refresh_state = clean_text(payload.get("refresh_state") or "")
    next_refresh = finite_number(payload.get("next_refresh_in"))
    decision = as_dict(payload.get("decision"))
    outcomes = as_dict(as_dict(decision.get("quota_refresh")).get("live"))
    refresh_reasons: list[str] = []
    for peer, outcome in outcomes.items():
        item = as_dict(outcome)
        if (reason := item.get("reason")) and item.get("state") != "lock_deferred":
            state = clean_text(item.get("state") or "unknown").replace("_", " ")
            label = {QUOTA_PROBE_LOAD_DELAY: QUOTA_PROBE_LOAD_LABEL,
                     "worker_exception": "failed (worker error)",
                     "missing_windows": "incomplete (missing windows)",
                     "stale_commit": "incomplete (stale reading)"}.get(reason, state)
            outcome_age = finite_number(item.get("age_s"))
            when = f" {compact_age(outcome_age)} ago" if outcome_age is not None else ""
            refresh_reasons.append(f"refresh {clean_text(peer)} {label}{when}")
    progress = (live_quota_status({"age": age, **live_refresh}, refresh_state, unicode).partition(" ")[2].split(" | ")
                if live_refresh else [refresh_state, f"refresh in {max(0, int(next_refresh))}s" if next_refresh is not None else ""])
    if refresh_reasons:
        progress = [*refresh_reasons, *(field for field in progress if not field.startswith("refresh failed "))]

    db_read = as_dict(decision.get("db_read")) or monitor_read_state(payload)[0]
    affected = ", ".join(clean_text(key) for key in cast(list[str], db_read.get("affected", [])))
    db_state = clean_text(db_read.get("state") or "unknown") + (f" ({affected})" if affected else "")
    sampled = bool(db_read.get("history_sampled"))
    db_label = f"DB {source}"
    db_url = payload.get("_db_url")
    quota_age = progress.pop() if live_refresh.get("failed_ago") is not None else ""
    db_line, *overflow_status = pack_fields(
        [f"{db_label} {db_state}", *([quota_age] if quota_age else []), *(["history sampled"] if sampled else []),
         *(field for field in progress if field)], width, sep)

    if db_url and db_line.startswith(db_label):
        db_line = osc_link(db_url, db_label) + db_line[len(db_label):]

    store_data = group_data(groups, "store") or as_dict(payload.get("store"))
    path = clean_text(store.get("path") or "?")
    db_details = [*location_lines(f"path    {path}", width, db_url),
                  f"schema  {format_count(store_data.get('schema_version'))}",
                  f"size    {format_compact(store_data.get('database_size_bytes'), unit='B')}",
                  f"read    {stamp or '?'}{sep}{db_state}"]
    if payload.get("_store_note"):
        db_details.extend(wrap_text(clean_text(payload["_store_note"]), width))

    sessions = session_block(group_data(groups, "context"), now + elapsed, width, unicode, keep)
    busy_leads = sessions.leads if sessions else None
    counts = as_dict(group_data(groups, "activity").get("counts"))
    count = format_count(counts.get("running"))
    lead_tally = as_dict(decision.get("leads"))
    coverage = lead_tally.get("coverage")
    leads = "?/?"
    if coverage in ("complete", "partial"):
        leads = f"{format_count(lead_tally.get('verified_busy'))}/{format_count(lead_tally.get('verified_live'))}"
        if coverage == "partial":
            unregistered = lead_tally.get("unregistered")
            leads += f"+{unregistered}?" if isinstance(unregistered, int) and unregistered > 0 else "+?"
    elif not lead_tally and busy_leads is not None and (busy_leads[1] or count in {"?", "0"}):
        leads = f"{busy_leads[0]}/{busy_leads[1]}" + ("+?" if sessions and sessions.partial else "")
    system = group_data(groups, "system")
    version = clean_text(system.get("version") or payload.get("_peerhub_version") or "")
    clock = utc_text(now + elapsed, "%H:%MZ") if read_at is not None else None
    brand = f"PeerHub {version}" if version else "PeerHub"
    alerts = frame_alerts(payload)
    unread = unread_sources(payload)
    alert_count = f"{len(alerts)} {'alert' if len(alerts) == 1 else 'alerts'}" + ("?" if unread else "")
    health = f"ATTN {len(alerts)}{'?' if unread else ''}" if alerts else alert_count
    alert_hint = "(--expand)" if alerts and not (expand or adaptive) else ""
    if paint:
        health = paint_role(health, "warn" if alerts else "ok")
        brand = paint_role(brand, "title")
    running = f"{count} running"
    title = sep.join(field for field in (brand, clock, running, f"leads {leads}", health) if field)
    if cell_width(title) > width:
        marker = "…" if unicode else "..."
        for fields in ((brand, clock, running, health), (brand, running, health),
                       ("PeerHub", running, health), (running, health), (health,)):
            title = sep.join(field for field in fields if field) + f" {marker}"
            if cell_width(title) <= width:
                break
    alert_note = ""
    if alert_hint:
        if cell_width(title) + len(alert_hint) + 1 <= width:
            title += f" {alert_hint}"
        else:
            alert_note = alert_hint
    if guide_url := payload.get("_guide_url"):
        gap = width - cell_width(title) - cell_width(GUIDE_TEXT)
        if gap >= 2:
            title += " " * gap + osc_link(guide_url, GUIDE_TEXT)

    pool_notices = [alert_note] if alert_note else []
    if policy := payload.get("_dispatch_policy"):
        pool_notices.append(clean_text(policy))
    if cost_error := payload.get("_profile_cost_error"):
        pool_notices.append(f"Profile costs unavailable ({clean_text(cost_error)})")
    if "peers" in selected_ids:
        peers = dict_items(group_data(groups, "peers").get("peers"))
        pool_notices.extend(f"{clean_text(peer['peer_id'])} {summary}"
                            for peer in peers if (summary := billing_summary(peer)))
    quota_selected = bool(selected_ids & {"capacity", "peers"})
    stale_notice = (quota_stale_line(age, age_readings, elapsed=elapsed)
                    if quota_selected or "_quota_age_readings" in payload else "")
    if stale_notice:
        pool_notices.append(stale_notice.partition(" -> ")[0])
    if quota_selected or not expand:
        pool_notices.extend(cast(list[str], payload.get("_quota_probe_notes", [])))
    pool_notices.extend(overflow_status)
    if not live_refresh and "capacity" in selected_ids and age is not None:
        pool_notices.append(f"oldest quota age {compact_age(age)}")
    if "capacity" in selected_ids and (minimum := display_min_quota(rows)):
        value = format_left_percent(minimum["left_pct"] / 100)
        aged = " aged" if minimum["aged"] else ""
        pool_notices.append(f"min quota {minimum['pool']} {value}{aged}")
    warnings = [f"Warning: {warning}" for warning in _safe_refresh_warning_labels(payload.get("refresh_warnings"))]
    refresh_peers: set[str] = set()
    if quota_selected:  # #328: a peer's newest quota probe failed before it named a pool
        refresh_peers.update(cast(list[str], payload.get("_quota_probe_refresh_peers", [])))
        by_peer: dict[str, list[dict[str, Any]]] = {}
        for item in observations:
            if item.get("kind", "quota") == "quota":
                by_peer.setdefault(str(item.get("peer_id") or "?"), []).append(item)
        for peer, probes in sorted(by_peer.items()):
            latest = max(probes, key=lambda item: finite_number(item.get("effective_at_us")) or
                         (now - (finite_number(item.get("age_seconds")) or 0)) * 1_000_000)
            if not latest.get("pool_ref") and any(latest.get(key) in {"ERROR", "UNAVAILABLE", "UNKNOWN"}
                                                   for key in ("state", "stored_state")):
                age = finite_number(latest.get("age_seconds"))
                failure = QUOTA_PROBE_LOAD_LABEL if latest.get("reason") == QUOTA_PROBE_LOAD_DELAY else "error"
                pool_notices.append(f"{clean_text(peer)} probe {failure} ({compact_age(age + elapsed if age is not None else None)})")
                refresh_peers.add(clean_text(peer))
    evidenced = {f"{row['peer']}:{row['pool']}" for row in rows}
    if quota_selected and (expand or rows or "capacity" not in selected_ids):
        refresh_peers.update(str(row["peer"]) for row in rows if row["needs_refresh"] or is_reset_pending(row))
        refresh_peers.update(target.partition(":")[0] for target in set(consumers) - evidenced)
    refresh_peers.difference_update({"", "?"})
    if refresh_peers:
        affected = sorted({f"{r['peer']}:{r['pool']}" for r in rows
                           if r["aged"] and r["needs_refresh"] and r["remaining"] is not None})
        pool_notices.append("next: peerhub observation refresh --peers " + " ".join(sorted(refresh_peers))
                            + (sep + "last observed: " + ", ".join(affected) if affected else ""))
    elif stale_notice:
        pool_notices.append("next: peerhub observation refresh")
    frame = CompactFrame(verdict=title, header=[db_line], db_source=source, db_details=db_details,
                         stopped="STOPPED" in refresh_state)
    activity_data = group_data(groups, "activity")
    if system:
        frame.system = system_lines(system, activity_data)
    frame.alerts = alert_section(payload, width, unicode, keep, rich=rich, paint=paint, expand=expand, notices=warnings)
    frame.alert_details = alert_section(payload, width, unicode, keep, rich=False, paint=False,
                                        expand=True, notices=warnings, disclose_unread=True) or ["No alerts"]
    running_asks, ended_asks, _ = ask_split(activity_data)
    if any(row.get("_ask_id") for row in running_asks):
        frame.running_hint = "peerhub monitor open ID"
        if store.get("source") == "explicit":
            path = str(store.get("path") or "")
            command = format_shell_command(["peerhub", "--db", path, "monitor", "open", "ID"])
            unchanged = clean_text(path) == path and (unicode or (path.isascii() and ascii_text(command, keep) == command))
            frame.running_hint = (command if path and unchanged and cell_width(command) <= width
                                  else "peerhub --db PATH monitor open ID")
    activity = activity_sections(payload, groups, now=None if read_at is None else now + elapsed,
                                 width=width, unicode=unicode, keep=keep, rich=rich, paint=paint,
                                 expand=expand, bounded=height is not None, selected="activity" in selected_ids,
                                 elapsed=elapsed, adaptive=adaptive)
    frame.sessions = sessions
    frame.running, frame.running_total = activity.running, activity.running_total
    frame.running_sizes = activity.running_sizes
    frame.leads, frame.leads_total = activity.leads, activity.leads_total
    if sessions and not expand:
        frame.leads, frame.leads_total = None, 0
    frame.recent, frame.recent_short = activity.recent, activity.recent_short
    if frame.running and sessions and activity_data:
        counts = as_dict(activity_data.get("counts"))
        work = f"RUNNING {running_total(activity_data, running_asks)}"  # design 08: the block is RUNNING everywhere
        if ended_asks:
            work += f"  {len(ended_asks)} recent"
        if (unread := counts.get("unread")) is not None:
            work += f"  [Inbox {unread}]"
        frame.running[0] = heading_rule(work, width, unicode, paint) if rich else work
    usable = payload.get("_usable_rows")
    if "usage" in selected_ids:
        frame.tokens = monitor_token_lines(dict_items(usable), width, unicode)
    if (frame.recent or adaptive) and isinstance(usable, list) and usable:
        usable_rows = cast(list[dict[str, Any]], usable)
        if expand and height is None:  # room for every profile, wrapped at profile boundaries
            found = usable_lines(usable_rows, width=max(1, width - 1), unicode=unicode, hours=RELIABILITY_WINDOW_HOURS)
        else:
            line = usable_line(usable_rows, width=max(1, width - 1), unicode=unicode, hours=RELIABILITY_WINDOW_HOURS)
            found = [line] if line else []
        painted = [paint_role(line, "dim") if paint else line for line in found]
        # right under the heading: when the frame trims RECENT, older rows go first
        if adaptive:
            frame.usable = painted
        elif frame.recent:
            frame.recent = [frame.recent[0], *painted, *frame.recent[1:]]
            frame.recent_notes = len(painted)
        if frame.recent_short:
            frame.recent_short = [*painted, *frame.recent_short]
    if "capacity" not in selected_ids:
        frame.pool_facts = pool_notices
        return frame
    capacity = group_data(groups, "capacity")
    frame.pool_facts = [*pool_notices, *early_restart_lines(dict_items(capacity.get("early_restarts")), now + elapsed)]
    if as_dict(groups.get("capacity")).get("status") in {"FAILED", "ERROR"}:
        frame.pool_facts.insert(0, group_error(payload, "capacity"))
    if not rows:  # one missing-quota line: `quota: no reading` says the same (#877 e317)
        frame.pool_facts = ["no quota evidence", *(fact for fact in frame.pool_facts if fact != NO_READING_NOTE)]
    omitted_notes = dict.fromkeys(f"{row['peer']} {row['pool']} {na_reason(row, row['reason'])}"
                                  for row in rows if row["state"] == QUOTA_NA and row["reason"] and not row["retired"])
    frame.pool_details["head:pools"] = (
        *dict.fromkeys(frame.pool_facts),
        *quota_detail_notes(payload, capacity, width=width, read_at=read_at, elapsed=elapsed, sep=sep),
        *omitted_notes,
    )
    if expand:
        frame.pool_facts = list(frame.pool_details["head:pools"])
    else:
        frame.pool_facts.extend(
            format_reset_credits(credit.get("peer_id"), credit.get("available_count"),
                                 credit.get("nearest_expires_at"), credit.get("state"))
            for credit in dict_items(capacity.get("reset_credits"))
        )
    profile_urls = as_dict(payload.get("_profile_urls"))
    ordered = ordered_pools(rows, pending=True)
    if ordered:
        capped = limit_pool_families(ordered, POOLS_CAP)
        frame.pools_cap = len(pool_family_ranges(capped))
        shown = ordered  # POOLS is open in every layout (owner 2026-12-12); the cap only counts pools_cap
        families = pool_family_ranges(shown)
        frame.pools, pool_rows, notes = pool_section(
            shown, ordered, pool_width, unicode, keep, rich=rich, paint=paint,
            guide_url=payload.get("_state_doc_url"), profile_urls=profile_urls)
        for (row, _), entry in zip(shown, pool_rows):
            row_id = f"pool:{row['peer']}:{row['pool_ref']}"
            detail = pool_detail_lines(row, now=now + elapsed, unicode=unicode)
            frame.pool_details[row_id] = tuple(detail)
            if expand:
                entry.extend("  " + part for line in detail[1:] for part in wrap_text(line, max(1, pool_width - 2)))
        frame.pool_entries = [[line for entry in pool_rows[start:stop] for line in entry] for start, stop in families]
        frame.pool_ids = [[f"pool:{row['peer']}:{row['pool_ref']}" + (f"#{index}" if index else "")
                           for (row, _), entry in zip(shown[start:stop], pool_rows[start:stop]) for index in range(len(entry))]
                          for start, stop in families]
        frame.pool_family_sizes = tuple(stop - start for start, stop in pool_family_ranges(ordered))
        frame.pools_total = len(ordered)
        if notes:
            frame.pool_gap = pool_gap(rows, width, unicode)
    else:
        head = pool_heading(0) + " [?]"
        frame.pools = [heading_rule(head, width, unicode, paint) if rich else head]
    return frame
