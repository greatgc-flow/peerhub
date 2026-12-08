"""Assemble the monitor's shared header and priority sections and fit the compact frame."""
from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, cast

from peerhub.core.shell import format_shell_command
from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_activity_view import activity_sections
from peerhub.cli.monitor_alert_view import alert_section, frame_verdict
from peerhub.cli.monitor_format import (
    limit_pool_families, omitted_pool_label, ordered_pools, pool_family_ranges, pool_gap, pool_heading, pool_key,
)
from peerhub.cli.monitor_layout import (
    FILE_HYPERLINK,
    FRAME_TRAILING_ROWS,
    as_dict,
    ascii_text,
    cell_width,
    compact_age,
    dict_items,
    group_data,
    fit_bytes,
    fit_frame_line,
    live_quota_status,
    heading_rule,
    overflow,
    paint_role,
    wrap_text,
    view_separator,
)
from peerhub.cli.monitor_leads_view import SESSIONS_CAP, SessionBlock, session_block
from peerhub.cli.monitor_links import GUIDE_TEXT, location_lines, osc_link
from peerhub.cli.monitor_quota_view import (
    POOLS_CAP,
    frame_consumers,
    frame_pools,
    pool_section,
    with_quota_verdict,
    selected_quota_readings,
)
from peerhub.cli.profile_stats import usable_line, usable_lines
from peerhub.cli.quota_format import early_restart_lines, format_reset_credits
from peerhub.extensions.profile_stats import RELIABILITY_WINDOW_HOURS
from peerhub.cli.monitor_running_view import ask_split, running_total
from peerhub.cli.monitor_sections import billing_summary
from peerhub.cli.monitor_system_view import ram_state, system_lines
from peerhub.cli.monitor_tokens_view import monitor_token_lines
from peerhub.extensions.diag_quota import quota_stale_line
from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY, QUOTA_PROBE_LOAD_LABEL, oldest_measured_quota_age


COMPACT_WIDTH = 100
COMPACT_MAX_LINES = 24
COMPACT_MAX_BYTES = 8192
# Design 08 D1: the frame's blocks in one order for every view; height is given back from the tail.
BLOCK_ORDER = ("pools", "running", "actors", "system", "recent", "leads", "tokens")
SCOPED_BLOCK_ORDER = tuple(key for key in BLOCK_ORDER if key != "system")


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
    db_details: list[str] = field(default_factory=list[str])
    alerts: list[str] | None = None
    stopped: bool = False
    system: list[str] = field(default_factory=list[str])
    actors: list[str] = field(default_factory=list[str])
    tokens: list[str] = field(default_factory=list[str])
    verdict_without_system: str = ""
    running: list[str] | None = None  # [RUNNING header, *rows]; None when `activity` is not selected
    running_total: int = 0
    leads: list[str] | None = None  # [LEADS header, *rows]; None when there is no lead to show and the read was complete
    leads_total: int = 0
    recent: list[str] | None = None  # [RECENT header, *rows]; None when there is no ended ask
    recent_short: list[str] | None = None  # --expand: the rows of `recent` (entries of two lines) as one line each
    usable: list[str] = field(default_factory=list[str])
    priority_pools: int = 0
    running_hint: str = ""
    pool_facts: list[str] = field(default_factory=list[str])
    pool_gap: list[str] = field(default_factory=list[str])
    pools: list[str] | None = None  # Heading lines when pool_entries are supplied, otherwise heading and plain notes.
    pools_total: int = 0
    pool_entries: list[list[str]] = field(default_factory=list[list[str]])
    pool_family_sizes: tuple[int, ...] = ()
    pool_ids: list[list[str]] = field(default_factory=list[list[str]])  # the row id of each line of pool_entries
    sessions: SessionBlock | None = None  # SESSIONS by liveness; `actors` holds the lines the frame lists
    actors_total: int = 0  # the live SESSIONS rows before the cap
    session_folds: list[str] = field(default_factory=list[str])  # `+108 retained (3 LOST)`, `+8 unregistered leads`
    recent_notes: int = 0  # the USABLE lines right under the RECENT heading

    def hidden_pools(self, visible_families: int) -> tuple[int, int]:
        if self.pool_family_sizes and self.pools_total:
            hidden = self.pool_family_sizes[visible_families:]
            return sum(hidden), len(hidden)
        return max(0, self.pools_total - visible_families), 0

    def section(self, key: str) -> tuple[list[str], list[list[str]]]:
        lines = cast(list[str] | None, getattr(self, key)) or []
        if key == "pools" and self.pool_entries:
            return lines.copy(), [entry.copy() for entry in self.pool_entries]
        return lines[:1], [[line] for line in lines[1:]]


def fit_compact_frame(frame: CompactFrame, *, width: int, height: int | None, unicode: bool,
                      max_lines: int = COMPACT_MAX_LINES, max_bytes: int = COMPACT_MAX_BYTES,
                      keep: str | None = None, pool_width: int | None = None) -> str:
    """Fit a built frame to the compact budgets."""
    ladder = frame_line_ladder(frame, width, unicode, keep, pool_width=pool_width)
    lines = fit_compact(ladder, frame.verdict, width=width, height=height, unicode=unicode,
                        max_lines=max_lines, max_bytes=max_bytes)
    return "\n".join(lines) + "\n" if lines else ""


def fit_compact(ladder: Iterator[list[str]], verdict: str, *, width: int, height: int | None, unicode: bool,
                max_lines: int = COMPACT_MAX_LINES, max_bytes: int = COMPACT_MAX_BYTES) -> list[str]:
    limit = max_lines if height is None else min(max_lines, height - FRAME_TRAILING_ROWS)
    if limit < 2 or width <= 0:
        return []
    fallback = [verdict]
    for lines in ladder:
        fallback = lines[:2]
        if len(lines) <= limit:
            if frame_bytes(lines) <= max_bytes:
                return lines
            unlinked = [FILE_HYPERLINK.sub(r"\1", line) for line in lines]
            if frame_bytes(unlinked) <= max_bytes:
                return unlinked
    return [fit_bytes(line, max(0, max_bytes // 2 - 1), unicode) for line in fallback]


def frame_bytes(lines: Sequence[str]) -> int:
    return sum(len(line.encode("utf-8")) + 1 for line in lines)


def frame_line_ladder(frame: CompactFrame, width: int, unicode: bool, keep: str | None,
                       *, pool_width: int | None = None) -> Iterator[list[str]]:
    """Yield the fitted frame, then shrink and drop each section from the bottom up."""

    def fit(line: str, columns: int = width) -> str:
        return fit_frame_line(line, columns, unicode, keep)

    verdict = fit(frame.verdict)
    header = [fit(line) for line in frame.header]
    order = BLOCK_ORDER if frame.system else SCOPED_BLOCK_ORDER
    parts = {key: frame.section(key) for key in order}
    for key, (head, rows) in parts.items():
        columns = (pool_width or width) if key == "pools" else width
        for entry in (head, *rows):
            entry[:] = [fit(line, columns) for line in entry]
    pool_gap = [fit(line) for line in frame.pool_gap]
    pool_facts = [[fit(part) for part in wrap_text(line, width)] for line in frame.pool_facts]
    attn = [fit(line) for line in frame.alerts or []]
    db = [fit(line) for line in frame.db_details]
    counted = {"running": (frame.running_total, "more"), "leads": (frame.leads_total, "leads"),
               "pools": (frame.pools_total, "pools"), "actors": (frame.actors_total or max(0, len(frame.actors) - 1), "sessions"),
               "system": (max(0, len(frame.system) - 1), "system rows")}

    def assemble() -> list[str]:
        line = verdict
        if frame.verdict_without_system and not parts.get("system", ([], []))[0]:
            line = fit(frame.verdict_without_system)
        lines = [line, *header, *attn, *db]
        if frame.pools is None:
            lines.extend(line for fact in pool_facts for line in fact)
        for key, (head, rows) in parts.items():
            if not head:
                continue
            lines.extend(head)
            lines.extend(line for row in rows for line in row)
            total, noun = counted.get(key, (0, ""))
            if key == "pools" and frame.pool_family_sizes:
                hidden_rows, hidden_families = frame.hidden_pools(len(rows))
                if hidden_rows:
                    noun = omitted_pool_label(hidden_rows, hidden_families)
                    lines.append(overflow(hidden_rows, noun, width, unicode))
            elif 0 < len(rows) < total:
                lines.append(overflow(total - len(rows), noun, width, unicode))
            if key == "running" and rows and frame.running_hint:
                lines.append(fit(frame.running_hint))
            if key == "actors":
                lines.extend(fit(line) for line in frame.session_folds)
            if key == "pools":
                lines.extend(line for fact in pool_facts for line in fact)
                lines.extend(pool_gap)
        return lines

    yield assemble()
    if attn and not frame.stopped:
        attn.clear()
        yield assemble()
    if frame.actors:
        if db:
            db.clear()
            yield assemble()
        pools = parts["pools"][1]
        if pool_facts or pool_gap:
            pool_facts.clear()
            pool_gap.clear()
            yield assemble()
        while len(pools) > 1:
            pools.pop()
            yield assemble()
    trim_order = list(reversed(parts))
    if frame.actors:
        # Preserve the session label and pair when optional rows compete with it.
        trim_order.remove("actors")
        trim_order.append("actors")
    for key in trim_order:
        head, rows = parts[key]
        if key == "pools" and attn:
            attn.clear()
            yield assemble()
        if head and key == "recent" and frame.recent_short:
            rows[:] = [[fit(line)] for line in frame.recent_short]
            yield assemble()
        total = counted.get(key, (0, ""))[0]
        while len(rows) > 1:
            # The first one-line cut can cost a new overflow line. Cut two rows if the detail floor allows it.
            cut = 2 if len(rows[-1]) == 1 and 0 < total <= len(rows) else 1
            if len(rows) <= cut:
                break
            del rows[-cut:]
            yield assemble()
        if key == "pools" and pool_facts:
            pool_facts.clear()
            yield assemble()
        if key in {"running", "pools"} and db:
            db.clear()
            yield assemble()
        if key == "pools" and frame.pool_family_sizes and frame.pools_total and rows:
            rows.clear()
            pool_gap.clear()
            yield assemble()
        if head:
            head.clear()
            yield assemble()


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
                quota_refresh_peers: Sequence[str],
                pool_priority: dict[tuple[str, str], int] | None = None, uncapped: bool = False) -> CompactFrame:
    """Build the priority sections before height fitting. `uncapped` (the document model) lists every pool family,
    running ask and recent ask; the caller applies the caps."""
    adaptive = pool_priority is not None
    focused = rich and not expand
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
    try:
        stamp = datetime.fromtimestamp(now + elapsed, timezone.utc).strftime("%Y-%m-%d %H:%MZ") if read_at is not None else "time unknown"
    except (ValueError, OverflowError, OSError):
        stamp = "time unknown"
    live_refresh = as_dict(payload.get("_live_refresh"))
    age_readings = dict_items(payload.get("_quota_age_readings", quota))
    if "selected_pools" in live_refresh:
        age_readings = selected_quota_readings(age_readings, live_refresh["selected_pools"])
    oldest = oldest_measured_quota_age(age_readings)
    age = oldest + elapsed if oldest is not None else None
    guide_url = payload.get("_guide_url")
    refresh_state = clean_text(payload.get("refresh_state") or "")
    next_refresh = finite_number(payload.get("next_refresh_in"))
    clock = stamp[-6:] if stamp.endswith("Z") else ""
    sessions = session_block(group_data(groups, "context"), now + elapsed, width, unicode, keep)
    busy_leads = sessions.leads if sessions else None
    wide = width >= 79
    brand = "PeerHub Monitor" if wide else "PeerHub"
    db_label = f"[DB:{source}]"
    title = sep.join((brand, db_label))
    if cell_width(title) > width:
        title = db_label
    time_field = clock if not wide and clock else "time unknown" if not clock else ""
    if time_field:
        if cell_width(title + sep + time_field) <= width:
            title += sep + time_field
        elif clock and cell_width(db_label + sep + time_field) <= width:
            title = db_label + sep + time_field
    quota_fields = [f"quota age {compact_age(age)}"]
    if busy_leads is not None:  # design 08 D2: registered live leads, busy/total
        quota_fields.insert(0, f"leads {busy_leads[0]}/{busy_leads[1]}")
    if live_refresh:
        heartbeat, _, progress = live_quota_status({"age": age, **live_refresh}, refresh_state, unicode).partition(" ")
        quota_fields = [*quota_fields[:-1], *progress.split(" | ")]
        if cell_width(heartbeat + " " + title) <= width:
            title = heartbeat + " " + title
    else:
        if next_refresh is not None:
            quota_fields.insert(0, f"refresh in {max(0, int(next_refresh))}s")
        if refresh_state:
            quota_fields.insert(0, refresh_state)
    guide_width = cell_width(GUIDE_TEXT) + 2
    title_width = width - guide_width if guide_url and cell_width(title) + guide_width <= width else width
    overflow_status: list[str] = []
    for item in quota_fields:
        if cell_width(title + sep + item) <= title_width:
            title += sep + item
        else:
            overflow_status.append(item)
    if (db_url := payload.get("_db_url")) and cell_width(title) <= width:
        title = title.replace(db_label, osc_link(db_url, db_label), 1)
    if paint:
        before, name, after = title.partition(brand)
        if name:
            title = paint_role(before, "dim" if before else None) + paint_role(name, "title") + paint_role(after, "dim")
    if guide_url:
        gap = width - cell_width(title) - cell_width(GUIDE_TEXT)
        if gap >= 2:
            title += " " * gap + osc_link(guide_url, GUIDE_TEXT)

    db_details: list[str] = []
    errors = as_dict(payload.get("errors"))
    nearest = payload.get("_nearest_store_path")
    same_store = bool(nearest and store.get("path") and os.path.normcase(os.path.abspath(str(nearest))) == os.path.normcase(os.path.abspath(str(store["path"]))))
    read_errors = any(value != "truncated" for value in errors.values())
    if expand or (store.get("path") and (not same_store or read_errors or payload.get("status") in {"FAILED", "ERROR"})):
        path = clean_text(store.get("path") or "path unknown")
        db_details.extend(location_lines(f"DB:{source} ({path})", width, payload.get("_db_url")))
    if expand:
        store_data = group_data(groups, "store") or as_dict(payload.get("store"))
        schema = store_data.get("schema_version")
        size = store_data.get("database_size_bytes")
        status = clean_text(payload.get("status") or "unknown")
        db_details.extend(wrap_text(f"DB read {status}; schema {schema if schema is not None else '?'}; "
                                    f"size {size if size is not None else '?'} bytes; read {stamp}", width))
    if payload.get("_store_note"):
        db_details.extend(wrap_text(clean_text(payload["_store_note"]), width))

    pool_notices: list[str] = []
    if policy := payload.get("_dispatch_policy"):
        pool_notices.append(clean_text(policy))
    if "peers" in selected_ids:
        peers = dict_items(group_data(groups, "peers").get("peers"))
        pool_notices.extend(f"{clean_text(peer['peer_id'])} {summary}"
                            for peer in peers if (summary := billing_summary(peer)))
    quota_selected = bool(selected_ids & {"capacity", "peers"})
    if (quota_selected or "_quota_age_readings" in payload) and (notice := quota_stale_line(age, age_readings, elapsed=elapsed)):
        pool_notices.append(notice)
    if quota_selected or not expand:
        pool_notices.extend(cast(list[str], payload.get("_quota_probe_notes", [])))
    if refresh_state or live_refresh:
        pool_notices.extend(overflow_status)
    warnings = [f"Warning: {warning}" for warning in _safe_refresh_warning_labels(payload.get("refresh_warnings"))]
    refresh_peers = set(quota_refresh_peers)
    if quota_selected:  # #328: a peer's newest quota probe failed before it named a pool
        if expand:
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
                if expand:
                    refresh_peers.add(clean_text(peer))
    evidenced = {f"{row['peer']}:{row['pool']}" for row in rows}
    if quota_selected and (expand or rows or "capacity" not in selected_ids):
        refresh_peers.update(str(row["peer"]) for row in rows if row["needs_refresh"])
        refresh_peers.update(target.partition(":")[0] for target in set(consumers) - evidenced)
    if expand:
        refresh_peers.difference_update({"", "?"})
    if refresh_peers:
        affected = sorted({f"{r['peer']}:{r['pool']}" for r in rows
                           if r["aged"] and r["needs_refresh"] and r["remaining"] is not None})
        pool_notices.append("next: peerhub observation refresh --peers " + " ".join(sorted(refresh_peers))
                            + (sep + "last observed: " + ", ".join(affected) if affected else ""))
    system = group_data(groups, "system")
    version = str(system.get("version") or payload.get("_peerhub_version") or "")

    verdict_payload = payload
    if busy_leads is not None:  # line 2 carries `leads busy/total`; line 1 drops its count of leads
        activity_group = as_dict(groups.get("activity"))
        counts = {key: value for key, value in as_dict(group_data(groups, "activity").get("counts")).items() if key != "leads"}
        verdict_payload = {**payload, "groups": {**groups, "activity": {
            **activity_group, "data": {**group_data(groups, "activity"), "counts": counts}}}}

    def verdict(ram: str = "") -> str:
        return frame_verdict(verdict_payload, width, unicode, keep, sep, rich=rich, paint=paint, clock=clock if wide else "",
                             version=version, prefer_running=focused, ram=ram)

    frame = CompactFrame(verdict=verdict(), header=[title], db_details=db_details, stopped="STOPPED" in refresh_state)
    if system:
        frame.system = system_lines(system, width)
        frame.verdict_without_system = verdict(f"RAM {ram_state(system)}")
    frame.alerts = alert_section(payload, width, unicode, keep, rich=rich, paint=paint, expand=expand,
                                 notices=warnings)
    activity_data = group_data(groups, "activity")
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
                                 elapsed=elapsed, adaptive=adaptive or uncapped)
    frame.sessions = sessions
    if sessions and expand:
        frame.actors = sessions.lines()
    elif sessions:
        frame.actors = [sessions.heading, *(text for _, text in sessions.shown[:SESSIONS_CAP]),
                        *([sessions.note] if sessions.note else [])]
        frame.actors_total = len(sessions.shown)
        frame.session_folds = [fold for fold in (sessions.retained_fold(), sessions.unregistered_fold()) if fold]
    frame.running, frame.running_total = activity.running, activity.running_total
    frame.leads, frame.leads_total = activity.leads, activity.leads_total
    if frame.actors and not expand:
        frame.leads, frame.leads_total = None, 0
    frame.recent, frame.recent_short = activity.recent, activity.recent_short
    if frame.running and frame.actors and activity_data:
        counts = as_dict(activity_data.get("counts"))
        work = f"RUNNING {running_total(activity_data, running_asks)}"  # design 08: the block is RUNNING everywhere
        if ended_asks:
            work += f"  {len(ended_asks)} recent"
        if (unread := counts.get("unread")) is not None:
            work += f"  [Inbox {unread}]"
        frame.running[0] = heading_rule(work, width, unicode, paint) if rich else work
    usable = payload.get("_usable_rows")
    if "usage" in selected_ids and (expand or not frame.actors):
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
    if not expand:
        frame.pool_facts.extend(
            format_reset_credits(credit.get("peer_id"), credit.get("available_count"),
                                 credit.get("nearest_expires_at"), credit.get("state"))
            for credit in dict_items(capacity.get("reset_credits"))
        )
    profile_urls = as_dict(payload.get("_profile_urls"))
    ordered = ordered_pools(rows, pending=True)
    if ordered:
        shown = ordered if expand or uncapped else limit_pool_families(ordered, POOLS_CAP)
        families = pool_family_ranges(shown)
        if pool_priority is not None:
            frame.priority_pools = max(
                (index for index, (start, stop) in enumerate(families, 1)
                 if any(pool_priority.get(pool_key(row), 3) < 3 for row, _ in shown[start:stop])), default=0,
            )
        frame.pools, pool_rows, notes = pool_section(
            shown, rows, pool_width, unicode, keep, total=len(ordered), rich=rich, paint=paint,
            guide_url=payload.get("_state_doc_url"), profile_urls=profile_urls)
        frame.pool_entries = [[line for entry in pool_rows[start:stop] for line in entry] for start, stop in families]
        frame.pool_ids = [[f"pool:{row['peer']}:{row['pool_ref']}" + (f"#{index}" if index else "")
                           for (row, _), entry in zip(shown[start:stop], pool_rows[start:stop]) for index in range(len(entry))]
                          for start, stop in families]
        frame.pool_family_sizes = tuple(stop - start for start, stop in pool_family_ranges(ordered))
        frame.pools_total = len(ordered)
        if notes:
            frame.pool_gap = pool_gap(rows, width, unicode)
    else:
        notes = []
        if not rows:
            if refresh_peers:
                notes = ["no quota evidence"]
            elif height is not None:
                notes = ["no quota evidence", "next: peerhub observation refresh"]
            else:
                notes = wrap_text("no quota evidence; next: peerhub observation refresh", width)
        head = pool_heading(0) + " [?]"
        frame.pools = [heading_rule(head, width, unicode, paint) if rich else head, *notes]
    return frame
