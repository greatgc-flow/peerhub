"""Assemble the monitor's shared header and priority sections and fit the compact frame."""
from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, cast

from peerhub.core.shell import format_shell_command
from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_activity_view import compact_activity
from peerhub.cli.monitor_alert_view import alert_section, decorate_verdict, verdict_line
from peerhub.cli.monitor_format import ordered_pools, pool_gap, pool_heading
from peerhub.cli.monitor_layout import (
    FILE_HYPERLINK,
    FRAME_TRAILING_ROWS,
    RICH_GLYPHS,
    RICH_SGR,
    as_dict,
    ascii_text,
    cell_width,
    compact_age,
    dict_items,
    fit_bytes,
    fit_fields,
    fit_live_quota_title,
    fit_live_title,
    fit_text,
    heading_rule,
    overflow,
    paint_text,
    wrap_text,
)
from peerhub.cli.monitor_leads_view import compact_leads
from peerhub.cli.monitor_legend import FRAME_SECTION_ORDER, POOL_LEGEND
from peerhub.cli.monitor_links import GUIDE_TEXT, location_lines, osc_link
from peerhub.cli.monitor_quota_view import (
    frame_consumers,
    frame_pools,
    pool_section,
    with_quota_verdict,
    selected_quota_readings,
)
from peerhub.cli.monitor_recent_view import expanded_recent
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
    running_short: list[str] | None = None  # one row per ask when expanded entries cannot fit
    leads: list[str] | None = None  # [LEADS header, *rows]; None when there is no lead to show and the read was complete
    leads_total: int = 0
    recent: list[str] | None = None  # [RECENT header, *rows]; None when there is no ended ask
    recent_short: list[str] | None = None  # --expand: the rows of `recent` (entries of two lines) as one line each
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
    """Fit the shared section order to the width, line and byte budgets."""
    limit = max_lines if height is None else min(max_lines, height - FRAME_TRAILING_ROWS)
    if limit <= 0 or width <= 0:
        return ""

    verdict = frame.verdict
    for lines in frame_line_ladder(frame, width, unicode, keep, pool_width=pool_width):
        verdict = lines[0]
        if len(lines) <= limit:
            if sum(len(line.encode("utf-8")) + 1 for line in lines) <= max_bytes:
                return "\n".join(lines) + "\n"
            lines = [FILE_HYPERLINK.sub(r"\1", line) for line in lines]
            if sum(len(line.encode("utf-8")) + 1 for line in lines) <= max_bytes:
                return "\n".join(lines) + "\n"
    return fit_bytes(verdict, max_bytes - 1, unicode) + "\n"


def frame_line_ladder(frame: CompactFrame, width: int, unicode: bool, keep: str | None,
                       *, pool_width: int | None = None) -> Iterator[list[str]]:
    """Yield the fitted frame, then shrink and drop each section from the bottom up."""

    def fit(line: str, columns: int = width) -> str:
        return fit_text(line if unicode else ascii_text(line.replace(" · ", " | ").replace("·", "|"), keep), columns, unicode,
                    painted=True, indent=True)

    def fitted(lines: list[str] | None, columns: int) -> list[str] | None:
        return None if lines is None else [fit(line, columns) for line in lines]

    verdict = fit(frame.verdict)
    header = [fit(line) for line in frame.header]
    parts = {key: fitted(getattr(frame, key), (pool_width or width) if key == "pools" else width)
             for key in FRAME_SECTION_ORDER}
    pool_gap = [fit(line) for line in frame.pool_gap]
    pool_facts = [[fit(part) for part in wrap_text(line, width)] for line in frame.pool_facts]
    pool_legend = [fit(line) for line in frame.pool_legend]
    totals = {"running": 0 if frame.running_short else frame.running_total,
              "leads": frame.leads_total, "pools": frame.pools_total}
    nouns = {"running": "more", "leads": "leads", "pools": "pools"}
    header_lines = {"pools": frame.pools_header_lines}
    pool_row_sizes = frame.pool_row_sizes.copy()

    def row_count(key: str, lines: list[str]) -> int:
        if key == "pools" and frame.pool_row_sizes:
            return len(pool_row_sizes)
        return len(lines) - header_lines.get(key, 1)

    def section(key: str) -> list[str]:
        lines = parts[key]
        if lines is None:
            return []
        rows = row_count(key, lines)
        hidden = totals.get(key, 0) - rows
        extra: list[str] = []
        if hidden > 0 and rows > 0:
            extra.append(fit(f"+{hidden} running asks hidden") if key == "running" and frame.running_short
                         else overflow(hidden, nouns[key], width, unicode))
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
        if lines is None or (rows := row_count(key, lines)) <= floor:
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
        if rows and key == "running" and frame.running_short:
            rows[:] = [fit(line) for line in frame.running_short]
            totals[key] = frame.running_total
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
            parts[key] = None
            yield assemble()
    if header:
        header.pop()
        yield assemble()


def render_compact_frame(payload: dict[str, Any], *, view: str, color: bool, unicode: bool,
                          width: int, height: int | None, keep: str | None = None) -> str:
    pool_width = max(1, width - 1)  # leave the terminal's autowrap column unused
    width = min(COMPACT_WIDTH - 1, pool_width)
    frame = build_compact_frame(payload, view=view, color=color, unicode=unicode, width=width, height=height, keep=keep,
                           pool_width=pool_width)
    return fit_compact_frame(frame, width=width, height=height, unicode=unicode, keep=keep, pool_width=pool_width)


def build_compact_frame(payload: dict[str, Any], *, view: str, color: bool, unicode: bool, width: int,
                   height: int | None, keep: str | None = None, expand: bool = False,
                   pool_width: int | None = None, quota_refresh_peers: list[str] | None = None) -> CompactFrame:
    """Build the sections shared by both layouts before height fitting."""
    rich = view == "rich"  # P21: the rich look; `unicode` picks its glyphs and `paint` adds the colour
    paint = color and rich and "NO_COLOR" not in os.environ
    focused = rich and not expand
    sep = f" {RICH_GLYPHS[unicode]['sep']} " if rich else " | "
    groups = as_dict(payload.get("groups"))
    selected = payload.get("selected_groups")
    selected_ids = set(cast(list[str], selected)) if isinstance(selected, list) else set(groups)
    read_at = finite_number(payload.get("read_at"))
    now = read_at if read_at is not None else 0
    elapsed = finite_number(payload.get("display_elapsed_seconds")) or 0
    consumers = frame_consumers(payload)
    observations, quota, rows = frame_pools(payload, consumers)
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
    header = ([paint_text(before, RICH_SGR["dim"] if before else None)
               + paint_text(name, RICH_SGR["title"] if name else None)
               + paint_text(after, RICH_SGR["dim"] if after else None)] if paint else [title])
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
    if (selected_ids & {"capacity", "peers"} or "_quota_age_readings" in payload) and (notice := quota_stale_line(age, age_readings, elapsed=elapsed)):
        header.extend(wrap_text(notice, width))
    quota_selected = bool(selected_ids & {"capacity", "peers"})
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
    header.extend(fit_text(f"Warning: {warning}", width, unicode)
                  for warning in _safe_refresh_warning_labels(payload.get("refresh_warnings")))
    refresh_peers = set(quota_refresh_peers or [])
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
    frame = CompactFrame(verdict=verdict, header=header)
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
    links = bool(payload.get("_file_links"))
    if "activity" in selected_ids and not expand:
        frame.running, frame.running_total, frame.recent = compact_activity(groups, width, unicode, keep,
                                                                               rich=rich, paint=paint, links=links)
        frame.leads, frame.leads_total = compact_leads(groups, now + elapsed, width, unicode, keep, rich=rich, paint=paint)
    elif "activity" in selected_ids and isinstance(as_dict(groups.get("activity")).get("data"), Mapping):
        data = as_dict(as_dict(groups.get("activity")).get("data"))
        frame.recent, frame.recent_short = expanded_recent(data, groups, width, unicode, keep, bounded=height is not None,
                                                           rich=rich, paint=paint, links=links)
    usable = payload.get("_usable_rows")
    if frame.recent and isinstance(usable, list) and usable:
        facts = cast(list[dict[str, Any]], usable)
        if expand and height is None:  # room for every profile, wrapped at profile boundaries
            found = usable_lines(facts, width=max(1, width - 1), unicode=unicode, hours=RELIABILITY_WINDOW_HOURS)
        else:
            line = usable_line(facts, width=max(1, width - 1), unicode=unicode, hours=RELIABILITY_WINDOW_HOURS)
            found = [line] if line else []
        painted = [paint_text(line, RICH_SGR["dim"]) if paint else line for line in found]
        # right under the heading: when the frame trims RECENT, older rows go first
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
        if ordered_pools(rows, pending=True):
            frame.pool_gap = pool_gap(rows, width, unicode)
            frame.legend_yields_to_activity = focused and (frame.running_total > 0 or bool(frame.alerts))
            if frame.legend_yields_to_activity:
                guide = COMPACT_QUOTA_GUIDE if cell_width(COMPACT_QUOTA_GUIDE) <= width else "--expand details"
                if unicode:
                    guide = guide.replace(" | ", sep)
                frame.pool_legend = [paint_text(guide, RICH_SGR["dim"]) if paint else guide]
            else:
                frame.pool_legend = wrap_text(POOL_LEGEND, width)
            frame.pools, frame.pools_total, frame.pools_header_lines, frame.pool_row_sizes, notes, frame.pool_row_steps = pool_section(
                rows, pool_width or width, unicode, keep, rich=rich, paint=paint, expand=expand,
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
