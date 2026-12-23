"""Width-aware diagnostic dashboard and quota-plan rendering."""
from __future__ import annotations

import textwrap
from collections.abc import Mapping
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING, Any, cast

from peerhub._console import ellipsize, pad_cell, visible_len
from peerhub.cli.monitor_legend import NO_VALUE_STATES
from peerhub.cli.quota_format import (
    early_restart_lines,
    forecast_duration as _forecast_duration,
    format_exhaust_reset,
    format_left_percent,
    format_pool_left,
    format_pool_pace,
    format_reset_credits,
    fraction_bar as bar,
    human_duration as human_duration,
    account_qualifiers,
    left_step_legend,
    quota_fact_stamp,
)
from peerhub.core.quota_policy import format_pace
from peerhub.core.text import strip_controls
from peerhub.extensions.diag import REFRESH_OMITTED_KEY
from peerhub.extensions.diag_quota import RESET_CREDIT_WARN_SECONDS
from peerhub.extensions.diag_read_model import (
    Obj,
    QuotaRow,
    as_object,
    dashboard_quota_rows,
    diagnostic_early_restarts,
    object_items,
    plan_budget,
    plan_pools,
    plan_reset_credits,
    report_number,
    section_data,
    threat_summary,
)
from peerhub.extensions.quota_restarts import available_credit_count

if TYPE_CHECKING:
    from peerhub.extensions.diag import DiagnosticReport
    from peerhub.extensions.pool_health import PoolHealth

def _local(at: float, tz: tzinfo | None) -> datetime:
    return datetime.fromtimestamp(at, tz) if tz is not None else datetime.fromtimestamp(at).astimezone()


def _eta(at: float, now: float, tz: tzinfo | None) -> str:
    dt = _local(at, tz)
    dated = dt.date() != _local(now, tz).date()
    return dt.strftime("%a %H:%M" if dated else "%H:%M")


def _forecast_timing(at: float, now: float, *, short: bool = False) -> str:
    if at < now:
        return "past est."
    return ("" if short else "in ") + _forecast_duration(at - now)


def _forecast(row: QuotaRow, now: float, tz: tzinfo | None, short: bool) -> str:
    if row.na:
        return "- n/a"
    state = row.forecast
    glyph = {"threat": "!", "on_pace": "=", "insufficient": ":", "exhausted": "x",
             "unknown": "?", "stale": "~", "expired": "/"}[state]
    if state == "threat":
        at = row.exhaustion_at
        assert at is not None
        verb = "exh" if short else "exhausts"
        text = f"{glyph} {verb} {_eta(at, now, tz)} ({_forecast_timing(at, now, short=short)})"
    else:
        text = glyph + " " + {"unknown": "unknown", "stale": "stale", "expired": "expired", "exhausted": "exhausted",
                              "insufficient": "not enough data", "on_pace": "on pace"}[state]
    if row.limited_by:
        text += f" (cap {row.limited_by})"
    return text


def _badge(row: QuotaRow) -> str:
    if row.age is None:
        return "?"
    dot = "~" if row.state == "STALE" else "*"
    return dot + human_duration(row.age)


def _quota_table(rows: list[QuotaRow], width: int, *,
                 now: float, tz: tzinfo | None = None) -> list[str]:
    cells = 10 if width >= 100 else 8
    peer_w = max(4, max((visible_len(r.peer) for r in rows), default=4))
    pool_w = max(5, max((visible_len(r.pool) for r in rows), default=5))
    reset_w = max(5, max((visible_len("-" if r.na else human_duration(r.left)) for r in rows), default=5))
    fresh_w = max(5, max((visible_len(_badge(r)) for r in rows), default=5))
    left_w = max(4, max((len(format_left_percent(r.left_fraction))
                         for r in rows if r.left_fraction is not None and not r.na), default=0))
    def prefix(peer: str, pool: str, left_bar: str, left: str, pace: str, reset: str) -> str:
        return (pad_cell(peer, peer_w) + " " + pad_cell(pool, pool_w) + " " +
                f"{left_bar:<{cells + 2}} {left:>{left_w}} {pace:>8} " + pad_cell(reset, reset_w) + " ")
    head_lead = prefix("PEER", "POOL", "LEFT-bar", "LEFT", "PACE(pp)", "RESET")
    forecast_w = max(0, width - visible_len(head_lead) - fresh_w - 1)
    head = head_lead + pad_cell(ellipsize("FORECAST", forecast_w, False), forecast_w) + " FRESH"
    out = [head]
    for row in rows:
        body = "-" * cells if row.na else bar(row.left_fraction, cells, False)
        left = "-" if row.na else ("?" if row.left_fraction is None else format_left_percent(row.left_fraction))
        pace = "-" if row.na else ("?" if row.diff is None else format_pace(row.diff))
        reset = "-" if row.na else human_duration(row.left)
        lead = prefix(row.peer, row.pool, f"[{body}]", left, pace, reset)
        forecast = ellipsize(_forecast(row, now, tz, width < 100), forecast_w, False)
        fresh = _badge(row)
        out.append(lead + pad_cell(forecast, forecast_w) + " " + fresh)
        if row.limited_by and f"(cap {row.limited_by})" not in forecast:
            out.extend(_wrap(f"{row.peer} {row.pool} limited by {row.limited_by}", width))
    return out


PLAN_BUDGET_COLUMN = "target to reset (%/h)"
PLAN_EARLY_TAG = "!early"


def _plan_pool_line(label: str, row: Obj, health: PoolHealth, unicode: bool) -> str:
    left = format_pool_left(health, report_number(row["age_seconds"]), unicode=unicode)
    pace = format_pool_pace(cast(float | None, row["routing_pace_pt"]), unicode=unicode)
    exh, reset = health["exhaust_in_seconds"], health["reset_in_seconds"]
    exh_text, _, reset_text = format_exhaust_reset(health, unicode=unicode).partition("/")
    budget = plan_budget(health["left_pct"], reset)
    target = f"{budget:.2f}" if budget is not None else "?"
    line = (f"{label}  {row['action']}  {left}  {pace}  {target}"
            + ("  EXH unknown" if exh is None else f"  EXH {exh_text}" if exh < 0 else f"  EXH in {exh_text}")
            + (" | RESET unknown" if reset is None else f" | RESET in {reset_text}"))
    if health["exhaust_before_reset"]:
        line += f" {PLAN_EARLY_TAG}"
    if row["limited_by"]:
        line += f" | limited by {strip_controls(row['limited_by']).rsplit(':', 1)[-1]}"
    return line


def render_plan(report: DiagnosticReport, *, width: int = 100, tz: tzinfo | None = None, store_path: str = "",
                store_source: str = "", store_note: str = "", load: Mapping[str, Any] | None = None,
                profiles_by_pool: Mapping[str, list[str]] | None = None, peers: frozenset[str] = frozenset(),
                profile_kinds: frozenset[str] | None = None,
                separate_observation_store: bool = False, unicode: bool = True,
                profile_facts: Mapping[str, dict[str, Any]] | None = None,
                excluded: frozenset[str] = frozenset(), task_class: str | None = None) -> str:
    from peerhub.core.load_limits import PLAN_NA_POOLS_LABEL, PLAN_NA_POOLS_LIMIT, format_load
    from peerhub.extensions.diag_read_model import EXCLUDED_LABEL, PLAN_ORDER, plan_group, plan_pool_kind, plan_profile_kinds

    facts = profile_facts or {}
    kinds = plan_profile_kinds(peers, profile_kinds)
    when = _local(report.read_at, tz).strftime("%Y-%m-%d %H:%M%z")
    lines = [f"PeerHub plan {report.status} | order: {PLAN_ORDER}" + (f" | class {task_class}" if task_class else ""),
             " ".join(part for part in (when, strip_controls(store_path), f"({store_source})" if store_source else "") if part)]
    if store_note:
        lines.append(strip_controls(store_note))
    all_pools = plan_pools(report, profiles_by_pool=profiles_by_pool)
    groups: dict[tuple[str, ...], list[str]] = {}
    collapsed: dict[str, list[str]] = {}
    refresh: dict[str, set[str]] = {}
    bans = sorted(excluded if not peers else excluded.intersection(kinds))
    if bans:
        collapsed[EXCLUDED_LABEL] = bans
    observed: set[tuple[str, str]] = set()
    caveats: dict[str, list[str]] = {}
    displayed_steps: list[tuple[str, str, float | None, str]] = []
    shown_rows = [row for subject, row, _ in all_pools if not (peers and subject not in peers) and plan_group(row, excluded) != EXCLUDED_LABEL]
    qualifiers = dict(zip(map(id, shown_rows), account_qualifiers((str(row["peer"]), str(row["pool"]), str(row.get("resource_pool_ref") or ""))
                                                                  for row in shown_rows)))  # two accounts of one peer and pool
    for subject, row, health in all_pools:
        if peers and subject not in peers:
            continue
        peer, pool = str(row["peer"]), str(row["pool"])
        qualifier = qualifiers.get(id(row), "")
        names = tuple(sorted(cast(list[str], row.get("profiles") or [])))
        observed.update((name, pool) for name in names)
        group = plan_group(row, excluded)
        label = f"{peer} {qualifier or pool}"
        effective_left = health["left_pct"]
        step = health["remaining_step"]
        shows_step = step is not None and effective_left is not None and health["state"] not in NO_VALUE_STATES and (
            group in {"eligible", "rest"} or (group == "blocked" and effective_left == 0))
        if group != EXCLUDED_LABEL:
            displayed_steps.append((peer, pool, step if shows_step else None, qualifier))
        if group == EXCLUDED_LABEL:
            kind = plan_pool_kind(row)
            if kind not in collapsed.setdefault(group, []):
                collapsed[group].append(kind)
            continue
        if group != "eligible":
            if group in ("unknown", "stale", "blocked", "rest"):
                for name in names:
                    caveats.setdefault(name, []).append(f"{pool} {group}")
            if group in ("unknown", "stale") and row.get(REFRESH_OMITTED_KEY) is not None:
                label += " (not reported by the last refresh)"  # #1201: another refresh would omit it again
            elif group in ("unknown", "stale"):
                refresh.setdefault(group, set()).add(plan_pool_kind(row))
            parent = strip_controls(row["limited_by"]).rsplit(":", 1)[-1] if row["limited_by"] else None
            if group == "blocked":
                zero = format_left_percent(0)
                if parent and row["binding"] == parent and health["left_pct"] == 0:
                    label += f" LEFT {zero}"
                else:
                    label += f" ({strip_controls(row['reason'])}" + (f", LEFT {zero})" if health["left_pct"] == 0 else ")")
            if group == "rest":
                label += " " + (format_left_percent(effective_left / 100) if effective_left is not None else "LEFT unknown")
                if row["binding"] not in (pool, parent):
                    label += f" (gate: {row['binding']})"
                if row["fast"]:
                    label += " (fast)"
            if group == "n/a":
                reason = strip_controls(row["reason"]).removeprefix("n/a (").removesuffix(")")
                label += f" ({reason})"
            if parent:
                label += f" limited by {parent}"
            collapsed.setdefault(group, []).append(label)
            continue
        line = _plan_pool_line(label, row, health, unicode)
        groups.setdefault(names, []).append(line)
    if report.status == "OK":
        for name, fact in facts.items():
            kind = name.partition(".")[0]
            if kind in excluded or (peers and kind not in kinds):
                continue
            pools = cast(list[str], fact["pools"])
            if not pools:
                if f"{kind} (no mapped pool)" not in collapsed.setdefault("n/a", []):
                    collapsed["n/a"].append(f"{kind} (no mapped pool)")
            for pool in pools:
                if (name, pool) not in observed:
                    caveats.setdefault(name, []).append(f"{pool} unknown")
                    label = f"{kind} {pool}"
                    if label not in collapsed.setdefault("unknown", []):
                        collapsed["unknown"].append(label)
                    refresh.setdefault("unknown", set()).add(kind)
    for group in (EXCLUDED_LABEL, "rest", "blocked", "stale", "unknown", "n/a"):
        if labels := collapsed.get(group):
            hint = " (refresh: peerhub observation refresh --peers " + " ".join(sorted(refresh[group])) + ")" if group in refresh else ""
            lines.extend(_wrap(f"{group}{hint}: " + ", ".join(sorted(labels)), width))
    if groups:
        head = f"PEER POOL  ACTION  LEFT  PACE(pp)  {PLAN_BUDGET_COLUMN}  EXH / RESET"
        if any(facts.get(name, {}).get("mapping") == "unverified" for names in groups for name in names):
            head += "  (* pool mapping unverified)"
        lines.append(head)
    seen: set[str] = set()
    for names, pool_lines in sorted(groups.items(), key=lambda item: min(item[1])):
        lines.extend(sorted(pool_lines))
        repeated = [name for name in names if name in seen]
        if repeated:
            lines.append("  also used by " + ", ".join(repeated))
        for name in names:
            if name.partition(".")[0] in excluded or name in seen:
                continue
            seen.add(name)
            fact = facts.get(name, {})
            card = fact.get("card")
            text = ("fit unknown" if card is None else
                    f"{card.get('use_for') or 'use not specified'} / avoid: {card.get('avoid_for') or 'not specified'}")
            if name in caveats:
                text += " | also uses " + ", ".join(sorted(caveats[name]))
            if fact.get("mapping") == "unverified":
                text += " *"
            if task_class and "usable_pct" in fact:
                text += f" | usable {fact['usable_pct']:.0f}% ({fact['finished']})"
            lines.append(f"  {name} {text}")
    if not all_pools:
        lines.append(f"quota evidence unavailable: {report.error}" if report.error else "no quota evidence")
    credits, rules = plan_reset_credits(report, peers, profile_facts, profile_kinds)
    for credit in credits:
        payload = as_object(credit["payload"])
        lines.extend(_wrap(format_reset_credits(credit["subject_ref"], payload.get("available_count"),
                                                payload.get("nearest_expires_at"), credit["state"]), width))
    lines.extend(early_restart_lines(diagnostic_early_restarts(report, peers), report.read_at, tz))
    lines.extend(line for rule in rules for line in _wrap(rule, width))
    lines.extend(line for legend in left_step_legend(displayed_steps) for line in _wrap(legend, width))
    if load is not None:
        load_line = format_load(load, for_plan=True)
        if not separate_observation_store:
            applicable = {str(row["pool"]) for _, row, _ in all_pools if row["action"] != "n/a"}
            hidden = sorted(as_object(load.get("by_pool")).keys() - applicable)
            if hidden:
                suffix = f" +{len(hidden) - PLAN_NA_POOLS_LIMIT}" if len(hidden) > PLAN_NA_POOLS_LIMIT else ""
                load_line += f" | {PLAN_NA_POOLS_LABEL} {', '.join(hidden[:PLAN_NA_POOLS_LIMIT])}{suffix}"
        lines.append(load_line)
    return "\n".join(strip_controls(line) for line in lines)


def _wrap(line: str, width: int) -> list[str]:
    """Wrap evidence instead of dropping pools, asks or alerts; count display cells."""
    if visible_len(line) <= width:
        return [line]
    out: list[str] = []
    current = ""
    for word in textwrap.wrap(line, width=width, break_long_words=True, break_on_hyphens=False):
        for char in word:
            if visible_len(current + char) > width:
                out.append(current)
                current = ""
            current += char
        out.append(current)
        current = ""
    return out


def _credit_lines(items: list[Obj], read_at: float, alerts: list[str], tz: tzinfo | None = None) -> list[str]:
    out: list[str] = []
    for item in items:
        if item.get("kind") != "reset_credit":
            continue
        p, state = as_object(item.get("payload")), str(item.get("state") or "UNKNOWN")
        peer = strip_controls(item.get("subject_ref") or "?")
        count = available_credit_count(p.get("available_count")) if state in ("MEASURED", "STALE") else None
        exp = report_number(p.get("nearest_expires_at")) if count else None
        expiry = quota_fact_stamp(exp, tz, full_date=True)
        line = f"Reset credits {peer}:" + (f"{count} available" if count is not None else "unknown")
        if exp is not None and expiry is not None:
            line += f"; expiry {expiry} (in {human_duration(max(0, exp - read_at))})"
        if state != "MEASURED":
            word = "stale" if state == "STALE" else "unknown"
            glyph = "~" if word == "stale" else "?"
            line += f"; {glyph} {word} {_badge(QuotaRow(item))}"
        out.append(line)
        if exp is not None and expiry is not None and 0 <= exp - read_at < RESET_CREDIT_WARN_SECONDS:
            alerts.append(f"{peer} {expiry} in {human_duration(exp - read_at)}")
    return out


def _activity_lines(items: list[Obj]) -> list[str]:
    latest: dict[str, Obj] = {}
    for item in items:
        if item.get("kind") != "activity":
            continue
        peer = strip_controls(item.get("subject_ref") or "?")
        old = latest.get(peer)
        if old is None or (report_number(item.get("capture_seq")) or 0, str(item.get("observed_at") or "")) >= (report_number(old.get("capture_seq")) or 0, str(old.get("observed_at") or "")):
            latest[peer] = item
    return [f"Asks {peer} {strip_controls(as_object(item.get('payload')).get('status') or 'unknown')} "
            f"{human_duration(report_number(item.get('age_seconds')))} ago, took "
            f"{human_duration(report_number(as_object(item.get('payload')).get('operation_elapsed_seconds')))}"
            for peer, item in sorted(latest.items())]


def _ask_lines(report: DiagnosticReport, items: list[Obj]) -> list[str]:
    sec = section_data(report, "activity")
    out: list[str] = []
    for p in object_items(sec.get("peers")):
        if not (report_number(p.get("asks")) or report_number(p.get("running")) or p.get("last_status")):
            continue
        out.append(f"Asks {strip_controls(p.get('peer'))} {strip_controls(p.get('last_status') or 'unknown')} "
                   f"{human_duration(report_number(p.get('last_age_seconds')))} ago, took {human_duration(report_number(p.get('last_seconds')))}")
    return out if out else _activity_lines(items)


def _probe_line(items: list[Obj]) -> str:
    from peerhub.extensions.observation_model import ABSENT_FACT_REASONS, QUOTA_PROBE_LOAD_DELAY, QUOTA_PROBE_LOAD_LABEL

    peers: dict[str, str] = {}
    latest: dict[str, tuple[float, str, int]] = {}
    for item in items:
        if item.get("kind") not in ("quota", "rate_limit", "probe", "collector"):
            continue
        peer = strip_controls(item.get("subject_ref") or "?")
        state, p = item.get("state"), as_object(item.get("payload"))
        reason_raw = str(p.get("reason") or "")
        is_na = state == "ABSENT" and reason_raw.startswith(ABSENT_FACT_REASONS)
        key = (report_number(item.get("capture_seq")) or 0,
               str(item.get("captured_at") or item.get("observed_at") or ""),
               0 if item.get("resource_pool_ref") else 1)
        # Last committed successful measurement is an OK probe outcome, even
        # after its quota freshness expires. A newer failure takes precedence.
        outcome = "OK" if (state in ("MEASURED", "STALE") or is_na) else "?"
        if not item.get("resource_pool_ref"):
            reason = strip_controls(p.get("reason") or state or "unknown")
            if reason == QUOTA_PROBE_LOAD_DELAY:
                outcome = QUOTA_PROBE_LOAD_LABEL
            elif state == "TIMEOUT":
                outcome = "TIMEOUT"
            elif state in ("ERROR", "UNAVAILABLE"):
                outcome = f"ERR({reason})"
            if not item.get("captured_at") and not item.get("observed_at"):
                key = (float("inf"), "", 1)
        if peer not in latest or key >= latest[peer]:
            if outcome == "?" and peer in latest and key[1] and key[1] == latest[peer][1] and peers.get(peer) == "OK":
                latest[peer] = key
                continue
            latest[peer], peers[peer] = key, outcome
    return "Probes " + (" ".join(f"{peer}:{status}" for peer, status in sorted(peers.items())) or "outcomes unavailable")


def render_view(report: DiagnosticReport, *, width: int = 100, tz: tzinfo | None = None,
                store_path: str = "", store_source: str = "", store_note: str = "",
                profiles_by_pool: Mapping[str, list[str]] | None = None) -> str:
    """Render a plain-text diagnostic snapshot."""
    width = max(1, width)
    items = object_items(section_data(report, "observations").get("items"))
    rows = dashboard_quota_rows(report, profiles_by_pool=profiles_by_pool)
    when = _local(report.read_at, tz).strftime("%Y-%m-%d %H:%M:%S%z" if width >= 100 else "%Y-%m-%d %H:%M%z")
    tail = f" ({strip_controls(store_source)})" if store_source else ""
    # #338: the full resolved store path; a narrow terminal wraps it instead of truncating it.
    header = f"PeerHub {strip_controls(report.status)} {when} " + strip_controls(store_path or "workspace") + tail
    threats = [r for r in rows if r.forecast == "threat"]
    first = min(threats, key=lambda r: r.exhaustion_at or float("inf")) if threats else None
    earliest_at = first.exhaustion_at if first is not None else None
    exhausted = ", ".join(f"{r.peer}/{r.pool}" for r in rows if r.forecast == "exhausted")
    credit_alerts: list[str] = []
    credits = _credit_lines(items, report.read_at, credit_alerts, tz)
    summary = threat_summary(rows)
    if summary["state"] == "unknown":
        oldest = summary["oldest_stale_seconds"]
        age = f" (oldest {human_duration(cast(float, oldest))})" if oldest is not None else ""
        alert = f"Threats: unknown - {summary['reason']}{age}; refresh"
    elif exhausted:
        alert = "Threats: observed exhaustion"
    else:
        alert = "Threats: No threats"
    if first is not None and earliest_at is not None:
        alert = (f"Threats: {len(threats)} threat{'s' if len(threats) != 1 else ''} - earliest {first.peer}/{first.pool} {_eta(earliest_at, report.read_at, tz)} "
                 f"({_forecast_timing(earliest_at, report.read_at)})")
        others = ", ".join(f"{r.peer}/{r.pool}" for r in threats if r is not first)
        if others:
            alert += "; " + others
    if summary["fresh_pools"] and summary["stale_pools"]:
        n_stale = cast(int, summary["stale_pools"])
        alert += f"; {n_stale} pool{'' if n_stale == 1 else 's'} stale"
    if summary["fresh_pools"] and summary["unknown_pools"]:
        n_unk = cast(int, summary["unknown_pools"])
        alert += f"; {n_unk} pool{'' if n_unk == 1 else 's'} unknown"
    if exhausted:
        alert += f"; exhausted {exhausted}"
    if credit_alerts:
        alert += f"; credit expiry<{RESET_CREDIT_WARN_SECONDS // 3600}h " + ", ".join(credit_alerts)
    lines = _wrap(header, width)
    if store_note:
        lines.extend(_wrap(strip_controls(store_note), width))
    lines.extend(_wrap(alert, width))
    lines.extend(_quota_table(rows, width, now=report.read_at, tz=tz))
    stale_by_peer: dict[str, list[str]] = {}
    retry_peers: set[str] = set()
    for row in rows:
        if row.state == "STALE" and not row.na:
            # #1201: a pool the newest, still fresh refresh left out gets no refresh hint; another would omit it again.
            omitted = row.item.get(REFRESH_OMITTED_KEY) is not None
            stale_by_peer.setdefault(row.peer, []).append(f"{row.pool} last observed {human_duration(row.age)} ago"
                                                          + (" (not reported by the last refresh)" if omitted else ""))
            if not omitted:
                retry_peers.add(row.peer)
    for peer, stale_pools in stale_by_peer.items():
        hint = f"; refresh: peerhub observation refresh --peers {peer}" if peer in retry_peers else ""
        lines.extend(_wrap(f"{peer} {', '.join(stale_pools)}{hint}", width))
    for line in [*credits, *_ask_lines(report, items)]:
        lines.extend(_wrap(line, width))
    lines.extend(part for event in early_restart_lines(diagnostic_early_restarts(report), report.read_at, tz)
                 for part in _wrap(event, width))
    probe = _probe_line(items)
    if report.error:
        probe += f"; diagnostic ERR({strip_controls(report.error)})"
    lines.extend(_wrap(probe, width))
    legend = "PACE + = faster than even | forecasts are conditional window-average"
    lines.append(ellipsize(legend, width, False))
    return "\n".join(lines)
