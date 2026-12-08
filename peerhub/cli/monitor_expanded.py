"""Prepare detail sections and fit them to the monitor viewport."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from peerhub.core.text import clean_text
from peerhub.cli.monitor_alert_view import group_error
from peerhub.cli.monitor_compact import CompactFrame, FrameFacts, frame_line_ladder
from peerhub.cli.monitor_layout import (
    FRAME_TRAILING_ROWS,
    as_dict,
    fit_frame_line,
    dict_items,
    group_data,
    fit_fields,
    fit_text,
    hidden_lines,
    is_section_rule,
    rich_section_entries,
    section_rule,
    wrap_text,
    view_separator,
)
from peerhub.cli.monitor_format import omitted_pool_label, pool_key
from peerhub.cli.monitor_legend import FRAME_DETAIL_ORDER
from peerhub.cli.monitor_links import link_profiles
from peerhub.cli.monitor_quota_view import account_failed, account_rows, display_peer_quotas, quota_refresh_facts
from peerhub.cli.monitor_running_view import ask_split, running_total
from peerhub.cli.monitor_sections import group_label, group_lines


def _group_has_uncertain_measurement(value: object, *, depth: int) -> bool:
    if depth >= 4:
        return False
    if isinstance(value, Mapping):
        for key, child in list(cast(Mapping[str, Any], value).items())[:100]:
            if str(key).lower() in {"status", "state"} and isinstance(child, str):
                if child.upper() in {"ERROR", "FAILED", "UNAVAILABLE", "STALE", "PARTIAL", "UNKNOWN"}:
                    return True
            if _group_has_uncertain_measurement(child, depth=depth + 1):
                return True
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_group_has_uncertain_measurement(item, depth=depth + 1)
                   for item in cast(Sequence[Any], value)[:100])
    return False


@dataclass(frozen=True)
class DetailSections:
    selected: list[str]
    groups: dict[str, Any]
    footer: str
    quota_refresh_peers: list[str]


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
    coverage_partial = any(as_dict(group).get("status") not in {"OK", None}
                           or _group_has_uncertain_measurement(as_dict(group).get("data"), depth=0)
                           or as_dict(as_dict(group).get("data")).get("truncated")
                           or as_dict(as_dict(group).get("coverage")).get("read") == "partial"
                           for group in groups.values())
    coverage_data = group_data(groups, "coverage")
    scope_note = "No scope evidence" if "scopes" in coverage_data and not coverage_data["scopes"] else ""
    footer = "Coverage: " + (scope_note or ("partial" if coverage_partial else "complete"))
    cap = as_dict(groups.get("capacity"))
    data = as_dict(cap.get("data"))
    pool_rows = {pool_key(row): row for row in facts.pools}
    quota_facts = quota_refresh_facts(dict_items(data.get("observations")) if "capacity" in selected else [],
                                      pool_rows, elapsed_seconds=facts.elapsed, read_at=facts.read_at)
    display_groups = dict(groups)
    if cap.get("data") is not None:
        display_groups["capacity"] = {**cap, "data": {**data, "_pool_rows": pool_rows, "_quota_refresh_facts": quota_facts}}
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
    if drift_peers:
        footer += "; DRIFT:" + ",".join(drift_peers)
    return DetailSections(selected, display_groups, footer, quota_facts.peers)


_PROFILE_DETAIL_GROUPS = {"peers", "execution", "sessions", "usage", "runtime"}


def detail_blocks(payload: dict[str, Any], facts: FrameFacts, details: DetailSections, *,
                  rich: bool, paint: bool, unicode: bool, target: int, height: int | None,
                  keep: str | None, expand: bool, adaptive: bool = False
                  ) -> Iterator[tuple[str, bool, list[str], list[list[str]]]]:
    selected = details.selected
    detail_groups = [gid for gid in dict.fromkeys((*FRAME_DETAIL_ORDER, *selected)) if gid in selected]
    profile_urls = as_dict(payload.get("_profile_urls"))
    for group_id in detail_groups:
        if group_id in {"activity", "store"} or (adaptive and (group_id == "capacity" or (group_id in {"context", "sessions"}
                and "actors" in group_data(details.groups, "context")))):
            continue
        group = as_dict(details.groups.get(group_id))
        status = clean_text(group.get("status") or "UNKNOWN").upper()
        group_width = max(1, target - 1) if rich and group_id != "capacity" else target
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
            entries = [[fit_row(row, target, unicode, indent=group_id == "capacity")] for row in rows]
        if profile_urls and group_id in _PROFILE_DETAIL_GROUPS:
            head = [link_profiles(line, profile_urls) for line in head]
            entries = [[link_profiles(line, profile_urls) for line in entry] for entry in entries]
        yield group_id, failed, head, entries


def fit_with_details(frame: CompactFrame, payload: dict[str, Any], facts: FrameFacts, details: DetailSections, *,
                     rich: bool, paint: bool, unicode: bool, target: int, height: int | None,
                     keep: str | None, expand: bool, adaptive: bool) -> list[str]:
    blocks = detail_blocks(payload, facts, details, rich=rich, paint=paint, unicode=unicode,
                           target=target, height=height, keep=keep, expand=expand or adaptive, adaptive=adaptive)
    sep = view_separator(unicode, rich)

    def fit(line: str) -> str:
        return fit_frame_line(line, target, unicode, keep)

    if adaptive:
        return fit_adaptive(frame, facts, details, blocks, sep=sep, fit=fit, target=target, height=height, unicode=unicode)

    frame.pools_total = 0  # the hidden-row hint counts the trim
    ladder = frame_line_ladder(frame, target, unicode, keep)
    top = next(ladder)
    rest = [fit(line) for _, _, head, entries in blocks for entry in (head, *entries) for line in entry]  # the top was fitted by its owner
    footer = fit(details.footer)
    if height is None:
        return [*top, *rest, footer]
    limit = height - FRAME_TRAILING_ROWS

    every = [*top, *rest]
    total = len(every)
    if total + 1 <= limit:
        return [*every, footer]

    def hint(kept: int, *, single_line: bool = False) -> list[str]:
        return [fit(line) for line in hidden_lines(total - kept, target, unicode, single_line=single_line)]

    for tail in ([footer], []):  # coverage gives way before the top does
        for kept in range(min(total, limit - len(tail) - 1), len(top) - 1, -1):
            if kept > len(top) and is_section_rule(every[kept - 1]):
                continue  # never keep a detail heading without a row
            hidden = hint(kept)
            if kept + len(hidden) + len(tail) <= limit:
                return [*every[:kept], *hidden, *tail]

    # Details have given way. Keep the verdict, title and final pool row with its gap ahead of the hint.
    protected = 2 + (len(frame.section("pools")[0]) + 1 + len(frame.pool_gap) if frame.pools else 0)
    if len(top) <= limit <= protected:
        return top
    for head in ladder:
        kept = len(head)
        if kept == limit and limit <= protected:
            return head
        if kept < limit:
            hidden = hint(kept, single_line=limit - kept == 1)
            tail = [footer] if kept + len(hidden) < limit else []
            return [*head, *hidden, *tail]
    return top[:2] if limit >= 2 else []


def fit_adaptive(frame: CompactFrame, facts: FrameFacts, details: DetailSections,
                 blocks: Iterator[tuple[str, bool, list[str], list[list[str]]]], *, sep: str,
                 fit: Callable[[str], str], target: int, height: int | None, unicode: bool) -> list[str]:
    """Admit whole entries by priority and render the admitted rows in section order."""
    heads: list[list[str]] = []
    entries: list[tuple[int, int, str, list[str]]] = []
    active, running_floor, critical, quota, routing, problems, actions, detail = range(8)

    def add(name: str, head: list[str], rows: list[list[str]], tier: int, *,
            first: int = 0, rest: int | None = None, rest_name: str | None = None) -> None:
        index = len(heads)
        heads.append(head if rows else [])
        entries.extend((tier, index, name, row) if rest is None or i < first
                       else (rest, index, rest_name or name, row)
                       for i, row in enumerate(rows or [head]) if row)

    def singles(lines: list[str]) -> list[list[str]]:
        return [[line] for line in lines]

    add("alerts", *frame.section("alerts"), problems)
    add("DB", [], singles(frame.db_details), problems)
    head, pools = frame.section("pools")
    if head:
        first = max(1, frame.priority_pools) if frame.pool_entries else len(pools)
        add("pools", head, pools, critical, first=first, rest=quota)
    add("quota notes", [], [wrap_text(line, target) for line in frame.pool_facts] + [frame.pool_gap], actions)
    head, running = frame.section("running")  # design 08 D1: POOLS, RUNNING, SESSIONS, SYSTEM, RECENT
    if head:
        hint = [wrap_text(frame.running_hint, target)] if frame.running_hint else []
        # Keep an identifiable running ask visible even when POOLS fills its budget.
        add("running", head, running, running_floor, first=1, rest=critical)
        if hint:
            add("open hint", [], hint, detail)
    add("sessions", *frame.section("actors"), active, first=1, rest=detail)
    add("session folds", [], singles(frame.session_folds), detail)
    system_index = len(heads)
    if frame.system:
        add("system", *frame.section("system"), detail)
    add("usable", [], singles(frame.usable), routing)
    add("recent", *frame.section("recent"), routing)
    add("leads", *frame.section("leads"), detail)
    capacity = group_data(facts.groups, "capacity")
    if "capacity" in details.selected and (accounts := dict_items(capacity.get("accounts"))):
        def problem(account: dict[str, Any]) -> bool:
            return (account_failed(account) or account.get("logged_in") is False
                    or bool(account.get("probe_error") or account.get("plan_changed")))

        accounts.sort(key=lambda account: (not problem(account), str(account.get("peer_id") or "")))
        add("accounts", [section_rule("ACCOUNTS", target, unicode)], account_rows(accounts, facts.elapsed, sep, target),
            problems, first=sum(problem(account) for account in accounts), rest=detail)
    add("tokens", *frame.section("tokens"), detail)
    for _, failed, head, rows in blocks:
        add("details", head, rows, problems, first=int(failed), rest=detail)
    add("coverage", [details.footer], [], detail)

    base = [frame.verdict, *frame.header[:1]]
    full_height = len(base) + sum(map(len, heads)) + sum(len(row) for _, _, _, row in entries)
    limit = height - FRAME_TRAILING_ROWS if height is not None else full_height + 1
    if limit < len(base):
        return []
    unlisted = max(0, frame.running_total - len(running))
    unlisted_pools, _ = frame.hidden_pools(len(frame.pool_entries))
    reserve = int(limit > len(base) and (full_height > limit or unlisted > 0 or unlisted_pools > 0))
    room = limit - reserve - len(base)
    shown: dict[int, list[str]] = {}
    hidden: Counter[str] = Counter({"running": unlisted}) if unlisted > 0 else Counter()
    visible_pool_families = 0
    blocked: set[int] = set()
    for _, index, name, row in sorted(entries, key=lambda entry: entry[0]):
        head = heads[index]
        cost = len(row) + (0 if index in shown else len(head))
        if index in blocked or cost > room:
            if name != "pools":
                hidden[name] += 1
            blocked.add(index)
        else:
            shown.setdefault(index, head.copy()).extend(row)
            room -= cost
            if name == "pools":
                visible_pool_families += 1
    hidden_pool_rows, hidden_pool_families = frame.hidden_pools(visible_pool_families)
    if hidden_pool_rows:
        if hidden_pool_families:
            noun = omitted_pool_label(hidden_pool_rows, hidden_pool_families)
            hidden = Counter({noun: hidden_pool_rows, **hidden})
        else:
            hidden["pools"] = hidden_pool_rows
    if frame.system and system_index not in shown:
        base[0] = frame.verdict_without_system
    lines = base + [line for index in sorted(shown) for line in shown[index]]
    if hidden and len(lines) < limit:
        prefix = f"+{sum(hidden.values())} hidden"
        summary = ", ".join(f"{count} {name.removesuffix('s') if count == 1 else name}"
                            for name, count in hidden.items())
        suffix = " (--expand)"
        room = target - len(suffix)
        if room >= len(prefix):
            summary = fit_text(f"{prefix}: {summary}", room, unicode) if room > len(prefix) + 2 else prefix
            prefix = summary + suffix
        lines.append(prefix)
    return [fit(line) for line in lines]


def render_expanded_frame(payload: dict[str, Any], *, view: str = "rich", color: bool = False,
                          unicode: bool = True, width: int = 100, height: int | None = None,
                          expand: bool = False, keep: str | None = None) -> str:
    """Render a prepared payload directly, as used by the detail-section tests."""
    from peerhub.cli.monitor_view import render_frame

    lines = render_frame(payload, view=view, color=color, unicode=unicode, width=width,
                         height=height, expand=True, keep=keep, section_details=expand)
    return "\n".join(lines) + "\n" if lines else ""
