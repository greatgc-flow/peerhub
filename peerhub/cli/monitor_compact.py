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
from peerhub.cli.monitor_alert_view import alert_section, decorate_verdict, verdict_line
from peerhub.cli.monitor_format import ordered_pools, pool_gap, pool_heading, pool_key
from peerhub.cli.monitor_layout import (
    FILE_HYPERLINK,
    FRAME_TRAILING_ROWS,
    RICH_GLYPHS,
    as_dict,
    ascii_text,
    cell_width,
    compact_age,
    dict_items,
    fit_bytes,
    fit_fields,
    fit_frame_line,
    fit_live_quota_title,
    fit_live_title,
    fit_text,
    heading_rule,
    overflow,
    paint_role,
    wrap_text,
)
from peerhub.cli.monitor_legend import FRAME_SECTION_ORDER, POOL_LEGEND
from peerhub.cli.monitor_links import GUIDE_TEXT, location_lines, osc_link
from peerhub.cli.monitor_quota_view import (
    frame_consumers,
    frame_pools,
    pool_section,
    with_quota_verdict,
    selected_quota_readings,
)
from peerhub.cli.profile_stats import usable_line, usable_lines
from peerhub.cli.quota_format import early_restart_lines, format_reset_credits, left_step_legend
from peerhub.extensions.profile_stats import RELIABILITY_WINDOW_HOURS
from peerhub.cli.monitor_running_view import ask_split
from peerhub.cli.monitor_sections import billing_summary
from peerhub.extensions.diag_quota import quota_stale_line
from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY, QUOTA_PROBE_LOAD_LABEL, oldest_measured_quota_age


COMPACT_WIDTH = 100
COMPACT_MAX_LINES = 24
COMPACT_MAX_BYTES = 8192
SECTION_WITH_DETAIL = 2  # one heading and one detail line
COMPACT_QUOTA_GUIDE = "PACE - spare / + faster | ! early | --expand details"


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
    header: list[str] = field(default_factory=lambda: list[str]())  # line 2, then the lines that belong to it
    alerts: list[str] | None = None
    running: list[str] | None = None  # [RUNNING header, *rows]; None when `activity` is not selected
    running_total: int = 0
    leads: list[str] | None = None  # [LEADS header, *rows]; None when there is no lead to show and the read was complete
    leads_total: int = 0
    recent: list[str] | None = None  # [RECENT header, *rows]; None when there is no ended ask
    recent_short: list[str] | None = None  # --expand: the rows of `recent` (entries of two lines) as one line each
    usable: list[str] = field(default_factory=list[str])
    problem_start: int = 0
    priority_pools: int = 0
    running_hint: str = ""
    pool_facts: list[str] = field(default_factory=lambda: list[str]())
    pool_gap: list[str] = field(default_factory=lambda: list[str]())
    pool_legend: list[str] = field(default_factory=lambda: list[str]())
    legend_yields_to_activity: bool = False
    pools: list[str] | None = None  # [POOLS header, *rows]; None when `capacity` is not selected
    pools_total: int = 0
    pools_header_lines: int = 1
    pool_row_sizes: list[int] = field(default_factory=lambda: list[int]())
    pool_row_steps: dict[int, tuple[str, str, float | None, str]] = field(
        default_factory=lambda: dict[int, tuple[str, str, float | None, str]]())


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
    if limit <= 0 or width <= 0:
        return []
    for lines in ladder:
        verdict = lines[0]
        if len(lines) <= limit:
            if sum(len(line.encode("utf-8")) + 1 for line in lines) <= max_bytes:
                return lines
            lines = [FILE_HYPERLINK.sub(r"\1", line) for line in lines]
            if sum(len(line.encode("utf-8")) + 1 for line in lines) <= max_bytes:
                return lines
    return [fit_bytes(verdict, max_bytes - 1, unicode)]


def frame_line_ladder(frame: CompactFrame, width: int, unicode: bool, keep: str | None,
                       *, pool_width: int | None = None) -> Iterator[list[str]]:
    """Yield the fitted frame, then shrink and drop each section from the bottom up."""

    def fit(line: str, columns: int = width) -> str:
        return fit_frame_line(line, columns, unicode, keep)

    verdict = fit(frame.verdict)
    header = [fit(line) for line in frame.header]
    parts = {key: [fit(line, (pool_width or width) if key == "pools" else width)
                   for line in cast(list[str] | None, getattr(frame, key)) or []]
             for key in FRAME_SECTION_ORDER}
    pool_gap = [fit(line) for line in frame.pool_gap]
    pool_facts = [[fit(part) for part in wrap_text(line, width)] for line in frame.pool_facts]
    pool_legend = [fit(line) for line in frame.pool_legend]
    totals = {"running": frame.running_total, "leads": frame.leads_total, "pools": frame.pools_total}
    nouns = {"running": "more", "leads": "leads", "pools": "pools"}
    header_lines = {"pools": frame.pools_header_lines}
    pool_row_sizes = frame.pool_row_sizes.copy()

    def row_count(key: str, lines: list[str]) -> int:
        if key == "pools" and frame.pool_row_sizes:
            return len(pool_row_sizes)
        return len(lines) - header_lines.get(key, 1)

    def section(key: str) -> list[str]:
        lines = parts[key]
        if not lines:
            return []
        rows = row_count(key, lines)
        hidden = totals.get(key, 0) - rows
        extra = [overflow(hidden, nouns[key], width, unicode)] if hidden > 0 and rows > 0 else []
        if key == "running" and rows and frame.running_hint:
            extra.append(fit(frame.running_hint))
        if key == "pools":
            steps = left_step_legend(row for index, row in frame.pool_row_steps.items() if index < rows) if pool_legend else []
            step_lines = [fit(part) for line in steps for part in wrap_text(line, width)]
            return [*lines, *extra, *(line for fact in pool_facts for line in fact), *pool_gap, *pool_legend, *step_lines]
        return [*lines, *extra]

    def assemble() -> list[str]:
        return [verdict, *header, *(line for key in FRAME_SECTION_ORDER for line in section(key))]

    def pop_rows(key: str, floor: int) -> bool:
        lines = parts[key]
        if not lines or (rows := row_count(key, lines)) <= floor:
            return False
        total = totals.get(key, 0)
        created = total - rows <= 0 < total  # this removal makes the overflow line
        pool_sizes = pool_row_sizes if key == "pools" else []
        line_count = pool_sizes[-1] if pool_sizes else 1
        if created and line_count == 1 and rows <= floor + 1:
            return False  # removing one line for an overflow line saves nothing
        del lines[-line_count:]
        if pool_sizes:
            pool_sizes.pop()
        if created and line_count == 1:
            del lines[-(pool_sizes.pop() if pool_sizes else 1):]
        return True

    yield assemble()
    if frame.legend_yields_to_activity and pool_legend:
        pool_legend.clear()
        yield assemble()
    for key in reversed(FRAME_SECTION_ORDER):
        rows = parts[key]
        if rows and key == "recent" and frame.recent_short:
            rows[1:] = [fit(line) for line in frame.recent_short]
            yield assemble()
        if key in totals:
            while pop_rows(key, 1):
                yield assemble()
        elif rows:
            while len(rows) > SECTION_WITH_DETAIL:
                rows.pop()
                yield assemble()
        if key == "pools":
            if pool_legend:
                pool_legend.clear()
                yield assemble()
            while pool_facts:
                pool_facts.pop()
                yield assemble()
            while len(header) > 1:  # title details give way before the final pool row
                header.pop()
                yield assemble()
        if rows:
            rows.clear()
            yield assemble()
    if header:
        header.pop()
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
        observations, quota, pools = frame_pools(payload, consumers)
        return cls(as_dict(payload.get("groups")), finite_number(payload.get("read_at")),
                   finite_number(payload.get("display_elapsed_seconds")) or 0.0,
                   consumers, observations, quota, pools)


def build_frame(payload: dict[str, Any], facts: FrameFacts, *, view: str, color: bool, unicode: bool, width: int,
                height: int | None, keep: str | None, expand: bool, pool_width: int,
                quota_refresh_peers: Sequence[str],
                pool_priority: dict[tuple[str, str], int] | None = None) -> CompactFrame:
    """Build the priority sections before height fitting."""
    rich = view == "rich"  # P21: the rich look; `unicode` picks its glyphs and `paint` adds the colour
    paint = color and rich and "NO_COLOR" not in os.environ
    adaptive = pool_priority is not None
    focused = rich and not expand
    sep = f" {RICH_GLYPHS[unicode]['sep']} " if rich else " | "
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
    age_label = compact_age(age)
    guide_url = payload.get("_guide_url")
    guide_room = cell_width(GUIDE_TEXT) + 1
    title_width = width - guide_room if guide_url and width > guide_room else width
    refresh_state = clean_text(payload.get("refresh_state") or "")
    next_refresh = finite_number(payload.get("next_refresh_in"))

    def fit_title(room: int) -> tuple[str, bool]:
        if live_refresh:
            return fit_live_quota_title({"age": age, **live_refresh}, refresh_state, stamp, source, room, unicode)
        details = [f"DB:{source}", f"quota age {age_label}"]
        if refresh_state or next_refresh is not None:
            return fit_live_title(refresh_state, next_refresh, stamp, details, room, unicode, inline_note=False)
        title = " | ".join([f"PeerHub Monitor {stamp}", *details])
        return fit_fields(title, room, unicode, inline_note=False), cell_width(title) > room

    title, cut = fit_title(title_width)
    title = title.replace(" | ", sep)  # the rich view's separator; line 2 is structure, so its colour is dim
    if guide_url and title_width < width:
        if not unicode:
            title = ascii_text(title.replace(" · ", " | ").replace("·", "|"), keep)
        title += " " * (width - cell_width(title) - cell_width(GUIDE_TEXT)) + osc_link(guide_url, GUIDE_TEXT)
        if cut and not expand:
            # Reserving the Guide may shorten the title, but it must not consume another row in the viewport.
            _, cut = fit_title(width)
    # Fields dropped from line 2 are disclosed on a line of their own, so a narrow terminal keeps the timestamp.
    brand = "PeerHub Monitor"
    before, name, after = title.partition(brand)
    header = ([paint_role(before, "dim" if before else None)
               + paint_role(name, "title" if name else None)
               + paint_role(after, "dim" if after else None)] if paint else [title])
    if expand and store.get("path"):
        header.extend(location_lines(f"DB:{source} ({clean_text(store['path'])})", width, payload.get("_db_url")))
    if policy := payload.get("_dispatch_policy"):
        header.extend(wrap_text(clean_text(policy), width))
    if "peers" in selected_ids:
        peers = dict_items(as_dict(as_dict(groups.get("peers")).get("data")).get("peers"))
        billing = [f"{clean_text(peer['peer_id'])} {summary}" for peer in peers if (summary := billing_summary(peer))]
        if billing:
            header.append(fit_text(sep.join(billing), width, unicode))
    if expand and payload.get("_store_note"):
        header.extend(wrap_text(str(payload["_store_note"]), width))
    quota_selected = bool(selected_ids & {"capacity", "peers"})
    if (quota_selected or "_quota_age_readings" in payload) and (notice := quota_stale_line(age, age_readings, elapsed=elapsed)):
        header.extend(wrap_text(notice, width))
    if quota_selected or not expand:
        header.extend(part for note in cast(list[str], payload.get("_quota_probe_notes", []))
                      for part in wrap_text(note, width))
    if cut and not expand:
        header.append(f"Fields hidden{sep}--expand")
    errors = as_dict(payload.get("errors"))
    nearest = payload.get("_nearest_store_path")
    same_store = bool(nearest and store.get("path") and os.path.normcase(os.path.abspath(str(nearest))) == os.path.normcase(os.path.abspath(str(store["path"]))))
    read_errors = any(value != "truncated" for value in errors.values())
    if ((not same_store or payload.get("status") in {"FAILED", "ERROR"} or read_errors) and store.get("path")
            and not expand):  # expanded frames include the full path in their header
        header.extend(location_lines(f"DB: {clean_text(store['path'])}", width, payload.get("_db_url")))
    if payload.get("_store_note") and not expand:  # #338: --db overrides a PEERHUB_DB that points elsewhere
        header.extend(wrap_text(str(payload["_store_note"]), width))
    problem_start = len(header)
    header.extend(fit_text(f"Warning: {warning}", width, unicode)
                  for warning in _safe_refresh_warning_labels(payload.get("refresh_warnings")))
    refresh_peers = set(quota_refresh_peers)
    if quota_selected:  # #328: a peer's newest quota probe failed before it named a pool
        if expand:
            refresh_peers.update(cast(list[str], payload.get("_quota_probe_refresh_peers", [])))
        for peer in sorted({str(item.get("peer_id") or "?") for item in observations if item.get("kind", "quota") == "quota"}):
            probes = [item for item in observations if str(item.get("peer_id") or "?") == peer and item.get("kind", "quota") == "quota"]
            latest = max(probes, key=lambda item: finite_number(item.get("effective_at_us")) or
                         (now - (finite_number(item.get("age_seconds")) or 0)) * 1_000_000)
            if not latest.get("pool_ref") and (latest.get("state") in {"ERROR", "UNAVAILABLE", "UNKNOWN"}
                                               or latest.get("stored_state") in {"ERROR", "UNAVAILABLE", "UNKNOWN"}):
                age = finite_number(latest.get("age_seconds"))
                failure = QUOTA_PROBE_LOAD_LABEL if latest.get("reason") == QUOTA_PROBE_LOAD_DELAY else "error"
                header.append(f"{clean_text(peer)} probe {failure} ({compact_age(age + elapsed if age is not None else None)})")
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
        header.extend(wrap_text("next: peerhub observation refresh --peers " + " ".join(sorted(refresh_peers))
                                + (sep + "last observed: " + ", ".join(affected) if affected else ""), width))
    if rich:  # the pill's padding takes two cells; the time is that of line 2
        verdict = decorate_verdict(verdict_line(payload, max(1, width - 2), unicode, keep, sep,
                                                    prefer_running=focused), sep,
                                    stamp[-6:] if read_at is not None and stamp.endswith("Z") else "", width, paint)
    else:
        verdict = verdict_line(payload, width, unicode, keep)
    frame = CompactFrame(verdict=verdict, header=header, problem_start=problem_start)
    frame.alerts = alert_section(payload, width, unicode, keep, rich=rich, paint=paint, expand=expand)
    activity = as_dict(as_dict(groups.get("activity")).get("data"))
    if any(row.get("_ask_id") for row in ask_split(activity)[0]):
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
    frame.running, frame.running_total = activity.running, activity.running_total
    frame.leads, frame.leads_total = activity.leads, activity.leads_total
    frame.recent, frame.recent_short = activity.recent, activity.recent_short
    usable = payload.get("_usable_rows")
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
        if frame.recent_short:
            frame.recent_short = [*painted, *frame.recent_short]
    if "capacity" in selected_ids:
        capacity = as_dict(as_dict(groups.get("capacity")).get("data"))
        frame.pool_facts = early_restart_lines(dict_items(capacity.get("early_restarts")), now + elapsed)
        if not expand:
            frame.pool_facts.extend(
                format_reset_credits(credit.get("peer_id"), credit.get("available_count"),
                                     credit.get("nearest_expires_at"), credit.get("state"))
                for credit in dict_items(capacity.get("reset_credits"))
            )
        profile_urls = as_dict(payload.get("_profile_urls"))
        ordered = ordered_pools(rows, pending=True, priority=pool_priority)
        if ordered:
            if pool_priority is not None:
                # Admit a critical child together with the rows that precede it in its tree.
                frame.priority_pools = max((i for i, (row, _) in enumerate(ordered, 1)
                                            if pool_priority.get(pool_key(row), 3) < 3), default=0)
            frame.pool_gap = pool_gap(rows, width, unicode)
            frame.legend_yields_to_activity = not adaptive and focused and (frame.running_total > 0 or bool(frame.alerts))
            if frame.legend_yields_to_activity:
                guide = COMPACT_QUOTA_GUIDE if cell_width(COMPACT_QUOTA_GUIDE) <= width else "--expand details"
                if unicode:
                    guide = guide.replace(" | ", sep)
                frame.pool_legend = [paint_role(guide, "dim") if paint else guide]
            else:
                frame.pool_legend = wrap_text(POOL_LEGEND, width)
            frame.pools, frame.pools_total, frame.pools_header_lines, frame.pool_row_sizes, notes, frame.pool_row_steps = pool_section(
                ordered, rows, pool_width, unicode, keep, rich=rich, paint=paint, expand=expand or adaptive,
                guide_url=payload.get("_state_doc_url"), profile_urls=profile_urls)
            if not notes:  # fixed text yields its place with the static columns (POOL_WIDTH_PRIORITY)
                frame.pool_gap, frame.pool_legend = [], []
        else:
            notes = []
            if not rows:
                if refresh_peers:
                    notes = ["no quota evidence"]
                elif height is not None:
                    notes = ["no quota evidence", "next: peerhub observation refresh"]
                else:
                    notes = wrap_text("no quota evidence; next: peerhub observation refresh", width)
            head = pool_heading(0)
            frame.pools = [heading_rule(head, width, unicode, paint) if rich else head, *notes]
    return frame
