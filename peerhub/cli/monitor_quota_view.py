"""Prepare monitor quota facts and render pools and accounts."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_format import (
    PoolEntry,
    display_min_quota,
    is_reset_pending,
    na_reason,
    ordered_pools,
    pool_heading,
    pool_order,
    pool_key,
    pool_table,
    pool_tree_prefix,
    quota_layout,
)
from peerhub.cli.monitor_layout import (
    RULE_MIN_TAIL_WIDTH,
    RULE_PREFIX_WIDTH,
    as_dict,
    cell_text,
    cell_width,
    compact_age,
    dict_items,
    heading_rule,
    group_data,
    omitted_rows,
    pack_fields,
    paint_role,
    peer_label,
    utc_text,
    wrap_text,
)
from peerhub.cli.monitor_links import osc_link
from peerhub.cli.monitor_legend import FRAME_SECTIONS, QUOTA_NA, RESET_PENDING_NOTE
from peerhub.cli.quota_format import account_qualifiers, format_duration, format_left_percent, quota_fact_stamp
from peerhub.core.peer_kinds import ALIASES
from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope, quota_scope_reason
from peerhub.extensions.monitor_alerts import pool_out_alerts
from peerhub.extensions.monitor_quota import peer_quota
from peerhub.extensions.observation_model import (
    ABSENT_FACT_REASONS,
    QUOTA_MAX_AGE_SECONDS,
    QUOTA_PROBE_LOAD_DELAY,
    QUOTA_PROBE_LOAD_LABEL,
    quota_probe_timed_out,
)
from peerhub.extensions.pool_health import PoolHealth
from peerhub.extensions.quota_read_model import PoolReading, PoolRow, monitor_reading, project_pool_rows
from peerhub.extensions.quota_restarts import available_credit_count
from peerhub.extensions.quota_windows import EXPIRED_WINDOW_REASON, FAMILIES, omitted_plan_windows, pool_family, quota_window_timing


POOLS_CAP = 8
POOLS_USE_FIRST_HINT = "use first"


def account_failed(item: dict[str, Any]) -> bool:
    return item.get("stored_state") in {"ERROR", "UNAVAILABLE", "UNKNOWN"}


def _account_plan(item: dict[str, Any]) -> str:
    """The plan label (display only), or n/a (provider does not expose it) / ? (could not be determined)."""
    status = item.get("plan_status")
    return clean_text(item.get("plan")) if status == "reported" and item.get("plan") else "n/a" if status == "n/a" else "?"


def account_rows(accounts: list[dict[str, Any]], elapsed: float, sep: str = " | ", wrap: int | None = None) -> list[list[str]]:
    """Expanded ACCOUNTS rows (--expand only since #374): the stored fields of JSON capacity.accounts, labels spelled out.
    `sep` joins the fields of a row; with `wrap` (the rich --expand frame) a row wider than that carries whole fields
    to the next line."""
    rows: list[list[str]] = []

    def add(fields: list[str]) -> None:
        rows.append([sep.join(fields)] if wrap is None else pack_fields(fields, wrap, sep))

    for item in accounts:
        peer = clean_text(item.get("peer_id") or "?")
        age = finite_number(item.get("age_seconds"))
        tail = f"age {compact_age(age + elapsed if age is not None else None)} [{clean_text(item.get('state') or 'UNKNOWN')}]"
        if account_failed(item):
            add([f"{peer} account ?", f"probe error: {clean_text(item.get('probe_error') or 'unknown')}", tail])
            continue
        login = item.get("logged_in")
        login_label = "ok" if login is True else "out" if login is False else "?"
        parts = [f"{peer} login {login_label}", f"plan {_account_plan(item)}"]
        if item.get("plan_changed"):
            parts.append("plan changed")
        expires = finite_number(item.get("login_token_expires_at"))
        status = item.get("login_expiry_status")
        shown = utc_text(expires, "%Y-%m-%d") if status == "reported" and expires is not None else None
        parts.append("login token expiry " + (shown or ("n/a" if status == "n/a" else "?")))
        if item.get("endpoint_access") is not None:
            parts.append(f"credits endpoint {clean_text(item.get('endpoint_access'))}")
        if item.get("auth_method"):
            parts.append(f"auth {clean_text(item.get('auth_method'))}")
        if item.get("probe_error"):  # the last probe failed; the reading above is the last good one
            parts.append(f"probe error: {clean_text(item.get('probe_error'))}")
        add([*parts, tail])
    return rows


def _pools_heading(title: str, head: str, width: int, unicode: bool, rich: bool, paint: bool, *,
                   hint: bool, guide_url: str | None) -> str:
    """Use heading padding for the help link and keep the pool columns aligned."""
    suffix = f"  {POOLS_USE_FIRST_HINT}" if hint else ""
    if rich and head.startswith(title + " " * RULE_PREFIX_WIDTH):
        head = title + head[len(title) + RULE_PREFIX_WIDTH:]
    room = width - (RULE_PREFIX_WIDTH + RULE_MIN_TAIL_WIDTH if rich else 0)
    if cell_width(head + suffix) <= room:
        head += suffix
    marker = "[?]"
    rest = head[len(title):]
    if rest.startswith(" " * 5):
        head = title + " " + marker + rest[4:]
    elif cell_width(head) + 4 <= room:
        head += " " + marker
    heading = heading_rule(head, width, unicode, paint, accent="spend") if rich else head
    return heading.replace(marker, osc_link(f"{guide_url.partition('#')[0]}#pools", marker), 1) if guide_url else heading


def pool_section(shown: list[tuple[dict[str, Any], int]], rows: list[dict[str, Any]],
                 width: int, unicode: bool, keep: str | None = None, *,
                 total: int, rich: bool = False, paint: bool = False, guide_url: str | None = None,
                 profile_urls: Mapping[str, Any] | None = None
                 ) -> tuple[list[str], list[list[str]], bool]:
    """Render reported pools and reset placeholders."""
    head = pool_heading(total)
    entries: list[PoolEntry] = []
    qualifiers = account_qualifiers((str(row["peer"]), str(row["pool"]), str(row.get("pool_ref") or "")) for row, _ in shown)
    for index, (row, depth) in enumerate(shown):
        peer = cell_text(row["peer"], unicode, "-", keep)
        pool = cell_text(qualifiers[index] or row["pool"], unicode, "-", keep)  # two accounts of one peer and pool show their qualifier
        prefix = pool_tree_prefix(shown, index, unicode)
        name = f"{' ' * cell_width(peer)} {prefix}{pool}" if depth else f"{peer} {pool}"
        if is_reset_pending(row):
            note = RESET_PENDING_NOTE if unicode else RESET_PENDING_NOTE.replace(" · ", " | ")
            entries.append((" " + name, {}, depth > 0, note))
        else:
            entries.append((" " + name, row, depth > 0, ""))
    table = pool_table(entries, rows, width - 1, unicode, keep, rich=rich, paint=paint, head=head,
                       guide_url=guide_url, profile_urls=profile_urls, highlight_left=True)
    headings = [_pools_heading(head, table.headers[0], width, unicode, rich, paint, hint=table.family, guide_url=guide_url),
                *table.headers[1:]]
    return headings, table.rows, table.notes


def frame_consumers(payload: dict[str, Any]) -> dict[str, list[str]]:
    consumers: dict[str, list[str]] = {}
    for profile in dict_items(payload.get("configured_profiles")):
        name = clean_text(profile.get("profile") or "?")
        peer = name.partition(".")[0]
        for raw_pool in cast(list[object], as_dict(as_dict(profile.get("fields")).get("pools")).get("value") or []):
            consumers.setdefault(f"{peer}:{clean_text(raw_pool)}", []).append(name)
    return consumers


def _pool_source(item: dict[str, Any], now: float, elapsed: float, consumers: dict[str, list[str]]) -> PoolReading:
    peer = peer_label(item)
    ref = clean_text(item.get("pool_ref") or item.get("pool_kind") or "?")
    pool = ref.split(":")[-1]
    reading = monitor_reading(item, now, elapsed)
    if item.get("_retained_quota") and item.get("state") == "STALE":
        # A failed capture makes the retained display stale independently of its original age and TTL.
        reading = {**reading, "ttl_seconds": None}
    return PoolReading(peer=peer, pool=pool, pool_ref=ref, reading=reading,
                       profiles=tuple(sorted(set(consumers.get(f"{peer}:{pool}", [])))),
                       retired=bool(item.get("display_retired")))


def _compact_pool(row: PoolRow) -> dict[str, Any]:
    source, facts = row.source, row.health
    reading = source["reading"]
    age = reading["age_seconds"]
    state, left, stale = facts["state"], facts["left_pct"], facts["stale"]
    family = pool_family(source["pool"])
    return {"peer": source["peer"], "pool": source["pool"], "pool_ref": source["pool_ref"],
            "reading": reading, "health": facts, "family": family, "meaning": FAMILIES.get(family, "?"),
            "remaining": None if left is None else left / 100,
            "remaining_step": facts["remaining_step"],
            "pace_pt": facts["pace_pt"], "reset_seconds": facts["reset_in_seconds"],
            "state": state, "age_seconds": age, "aged": stale,
            "needs_refresh": state != QUOTA_NA and (stale or age is None or state in {"?", "reset"}),
            "reason": clean_text(reading.get("reason") or ""), "display_plan": reading.get("display_plan"),
            "retired": source["retired"], "profiles": source["profiles"],
            **({"depends_on": row.parent["pool"]} if row.parent is not None else {})}


def frame_pools(payload: dict[str, Any], consumers: dict[str, list[str]]
                 ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(the frame's observations, its quota pools, their rows): each pool as it is at the time of this redraw (the read
    time plus the display's elapsed time). The human observations are used when the payload has them."""
    data = group_data(as_dict(payload.get("groups")), "capacity")
    observations = dict_items(payload.get("_human_observations", data.get("observations")))
    quota = [item for item in observations if item.get("kind", "quota") == "quota" and item.get("pool_ref")]
    now = finite_number(payload.get("read_at")) or 0
    elapsed = finite_number(payload.get("display_elapsed_seconds")) or 0
    readings = [_pool_source(item, now, elapsed, consumers) for item in quota]
    rows = [_compact_pool(row) for row in project_pool_rows(readings, now + elapsed, exclude_unavailable=True)]
    rows.sort(key=lambda row: pool_order(str(row["peer"]), str(row["pool"])))
    return observations, quota, rows


def with_quota_verdict(payload: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Use the current POOLS facts for the human minimum and fresh exhaustion alerts."""
    if "_human_observations" not in payload:
        return payload
    alerts = [alert for alert in dict_items(payload.get("alerts")) if alert.get("kind") != "pool_out"]
    out = pool_out_alerts(f"{row['peer']} {row['pool']}" for row in rows if row["state"] == "out")
    at = next((i for i, alert in enumerate(alerts) if alert.get("severity") != "high"), len(alerts))
    return {**payload, "min_quota": display_min_quota(rows), "alerts": [*alerts[:at], *out, *alerts[at:]]}


def selected_quota_readings(readings: list[dict[str, Any]],
                            selected: Mapping[str, set[str]]) -> list[dict[str, Any]]:
    """Scope the live title to the peers and pools selected for watch."""
    by_peer: dict[str, list[dict[str, Any]]] = {}
    for item in readings:
        by_peer.setdefault(str(item.get("peer_id")), []).append(item)
    return [item for peer, pools in selected.items()
            for item in by_peer.get(peer, by_peer.get(ALIASES.get(peer, peer), []))
            if not pools or item.get("pool_ref") in pools]


def display_peer_quotas(payload: dict[str, Any], peers: list[dict[str, Any]],
                        observations: list[dict[str, Any]],
                        pool_rows: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize each peer from the quota windows still usable at this redraw."""
    if "_human_observations" not in payload:
        return peers
    by_peer: dict[str, list[dict[str, Any]]] = {}
    for item in observations:
        if item.get("kind", "quota") != "quota":
            continue
        peer = str(item.get("peer_id"))
        row = pool_rows.get((peer_label(item), clean_text(item.get("pool_ref") or "")))
        if item.get("reason") == EXPIRED_WINDOW_REASON or (row and row["state"] == "reset"):
            continue
        if row and row["aged"] and item.get("state") == "MEASURED":
            item = {**item, "state": "STALE"}
        by_peer.setdefault(peer, []).append(item)
    mapped_pools = as_dict(payload.get("_human_peer_pools"))
    return [{**peer, "quota": peer_quota(by_peer.get(str(peer["peer_id"]), []), mapped_pools.get(str(peer["peer_id"])),
                                        has_session=peer.get("session") is not None)} for peer in peers]


def display_retired_windows(payload: dict[str, Any]) -> dict[str, Any]:
    """Mark omitted or expired quota windows on a copy of the monitor payload."""
    groups = as_dict(payload.get("groups"))
    cap = as_dict(groups.get("capacity"))
    data = as_dict(cap.get("data"))
    age_only = "_quota_age_readings" in payload
    observations = dict_items(payload.get("_quota_age_readings") if age_only else
                              payload.get("_human_observations", data.get("observations")))
    if "_human_observations" in payload and not age_only:
        original = observations
        observations = _scoped_display_observations(original)
        if "capacity" in groups:
            original_ids = {id(item) for item in original}
            masked = {item["observation_id"]: item for item in observations if id(item) not in original_ids and item.get("observation_id")}
            omitted = {item.get("observation_id") for item in original} - {item.get("observation_id") for item in observations}
            data = {**data, "observations": [masked.get(item.get("observation_id"), item)
                     for item in dict_items(data.get("observations")) if not item.get("observation_id") or item["observation_id"] not in omitted]}
            cap = {**cap, "data": data}
            groups = {**groups, "capacity": cap}
        payload = {**payload, "groups": groups, "_human_observations": observations}
    accounts = dict_items(payload.get("_human_quota_accounts", data.get("accounts")))
    plans = {str(item.get("peer_id")): clean_text(item["plan"]) for item in accounts
             if item.get("stored_state", item.get("state")) == "MEASURED" and item.get("state") in {"MEASURED", "STALE"}
             and item.get("plan")
             and not item.get("probe_error") and not item.get("plan_changed")}
    elapsed = finite_number(payload.get("display_elapsed_seconds")) or 0
    replacements = omitted_plan_windows(observations, plans)
    read_at = finite_number(payload.get("read_at"))
    if read_at is not None:
        for item in observations:
            remaining, reset_at = quota_window_timing(item, read_at)
            if remaining is not None and remaining <= elapsed:
                key = (str(item.get("peer_id")), str(item["pool_ref"]))
                replacements.setdefault(key, {**item, "state": "ABSENT", "stored_state": "ABSENT",
                    "reason": EXPIRED_WINDOW_REASON, "display_retired": True, "age_seconds": None, "ttl_seconds": None,
                    "_reset_passed": reset_at is not None and reset_at <= read_at + elapsed,
                    "measurements": None, "last_measurements": None, "projection": {}, "resets_at": None, "reset_in_seconds": None})
    if not replacements:
        return payload

    def replace(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [replacements.get((str(item.get("peer_id")), str(item.get("pool_ref"))), item) for item in rows]

    if age_only:
        return {**payload, "_quota_age_readings": replace(observations)}
    display = dict(payload)
    if "capacity" in groups:
        display["groups"] = {**groups, "capacity": {**cap, "data": {
            **data, "observations": replace(dict_items(data.get("observations")))}}}
    if "_human_observations" in payload:
        display["_human_observations"] = replace(observations)
    return display


def _scoped_display_observations(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    scopes: dict[str, str | None] = {}
    rows: list[dict[str, Any]] = []
    for item in observations:
        capture = as_dict(item.get("last_measurements"))
        scope = capture.get("account_scope")
        if item.get("kind", "quota") != "quota" or not isinstance(scope, str) or not scope:
            rows.append(item)
            continue
        peer = str(item.get("peer_id") or "")
        if peer not in scopes:
            scopes[peer] = probe_quota_scope(peer)
        if not foreign_scope(capture, scopes[peer]):
            rows.append(item)
        elif item.get("pool_ref"):
            rows.append({**item, "state": "UNKNOWN", "stored_state": "UNKNOWN", "reason": "scope_mismatch",
                         "measurements": None, "last_measurements": None, "resets_at": None, "reset_in_seconds": None,
                         "projection": {}, "_prior_measurement": None})
    return rows


def with_retained_quota(payload: dict[str, Any]) -> dict[str, Any]:
    """Show one recent successful reading after a newer error; keep the public snapshot intact."""
    groups = as_dict(payload.get("groups"))
    capacity = as_dict(groups.get("capacity"))
    data = as_dict(capacity.get("data"))
    observations = dict_items(payload.get("_human_observations", data.get("observations")))
    elapsed = finite_number(payload.get("display_elapsed_seconds")) or 0
    now = finite_number(payload.get("read_at")) or 0
    by_peer: dict[str, list[dict[str, Any]]] = {}
    for item in observations:
        if (item.get("kind", "quota") == "quota" and item.get("reason") != "scope_mismatch"
                and finite_number(item.get("age_seconds")) is not None):
            by_peer.setdefault(str(item.get("peer_id") or "?"), []).append(item)

    notes: list[str] = []
    refresh_peers: list[str] = []
    replacements: dict[int, dict[str, Any] | None] = {}
    for peer, items in sorted(by_peer.items()):
        latest = min(items, key=lambda item: (float(item["age_seconds"]), -float(item.get("_capture_seq", 0))))
        failing = latest if latest.get("state") in ("ERROR", "UNKNOWN") else None
        candidates = [] if failing is None else [
            (item, item) for item in items if item.get("pool_ref") and not item.get("display_retired")
            and item.get("stored_state", item.get("state")) == "MEASURED"]
        # #504: every pool whose newest probe could not tell keeps its own recent measurement, whatever its siblings did.
        for item in items:
            prior_age = finite_number(item.get("_prior_age"))
            if (item.get("state") in ("ERROR", "UNKNOWN") and item.get("pool_ref") and prior_age is not None
                    and (prior := as_dict(item.get("_prior_measurement")))):
                candidates.append((item, {**item, "age_seconds": prior_age, "last_measurements": prior,
                                          "resets_at": prior.get("resets_at"), "projection_samples": 0,
                                          "observed_at": item.get("_prior_observed_at"), "reason": None}))
                failing = failing or item
        if failing is None:
            continue
        ages: list[float] = []
        for original, item in candidates:
            age = finite_number(item.get("age_seconds"))
            raw = as_dict(item.get("last_measurements")) or as_dict(item.get("measurements"))
            failure = original if original.get("state") in ("ERROR", "UNKNOWN") else failing
            scope = as_dict(failure.get("last_measurements")).get("account_scope")
            prior_scope = raw.get("account_scope")
            if (scope or prior_scope) and (not isinstance(scope, str) or quota_scope_reason(prior_scope, scope)):
                continue
            if scope and failure is not original and failure.get("pool_ref"):
                continue
            fraction = finite_number(raw.get("remaining_fraction"))
            retained = {**item, "state": "MEASURED", "stored_state": "MEASURED",
                        "measurements": raw, "_retained_quota": True}
            remaining, _ = quota_window_timing(retained, now)
            if (age is not None and 0 <= age + elapsed < QUOTA_MAX_AGE_SECONDS and fraction is not None and 0 <= fraction <= 1
                    and (remaining is None or remaining > elapsed)):
                ages.append(age + elapsed)
                if scope:
                    retained.update(state="STALE", measurements=None)
                replacements[id(original)] = retained
        if ages:
            if failing is latest and not latest.get("pool_ref"):
                replacements[id(latest)] = None
            reason = failing.get("reason")
            failure = (QUOTA_PROBE_LOAD_LABEL if reason == QUOTA_PROBE_LOAD_DELAY
                       else "timeout" if quota_probe_timed_out(reason)
                       else "incomplete" if failing.get("state") == "UNKNOWN" else "error")
            notes.append(f"{clean_text(peer)} probe {failure} (last observed {int(min(ages) // 60)}m ago)")
            refresh_peers.append(clean_text(peer))

    if not notes:
        return payload
    shown = [item for original in observations if (item := replacements.get(id(original), original)) is not None]
    by_id = {item["observation_id"]: replacements[id(item)] for item in observations
             if id(item) in replacements and "observation_id" in item}
    details = ([item for original in dict_items(data.get("observations"))
                if (item := by_id.get(original.get("observation_id"), original)) is not None]
               if "_human_observations" in payload else shown)
    return {**payload, "_quota_probe_notes": notes, "_quota_probe_refresh_peers": refresh_peers,
            **({"_human_observations": shown} if "_human_observations" in payload else {}),
            "groups": {**groups, "capacity": {**capacity, "data": {**data, "observations": details}}}}


def quota_label(status: str, group: dict[str, Any]) -> str:
    label = f"{FRAME_SECTIONS['capacity']} [{status}] | measured remaining"
    candidates: list[tuple[float, str]] = []
    pool_rows = list(as_dict(as_dict(group.get("data")).get("_pool_rows")).values())
    qualifiers = account_qualifiers((str(row["peer"]), str(row["pool"]), str(row.get("pool_ref") or "")) for row in pool_rows)
    for row, qualifier in zip(pool_rows, qualifiers):
        facts: PoolHealth = row["health"]
        left, exhaust = facts["left_pct"], facts["exhaust_in_seconds"]
        if facts["stale"] or left is None:
            continue
        if facts["reserve"] == "out":
            when = "exhausted"
        elif exhaust is not None and facts["exhaust_before_reset"]:
            when = "past forecast" if exhaust <= 0 else f"in {format_duration(exhaust)}"
        else:
            continue
        candidates.append((exhaust or 0, f"{row['peer']} {qualifier or row['pool']} {format_left_percent(left / 100)} {when}"))
    return f"{label} | soonest exhaust: {min(candidates)[1]}" if candidates else label


@dataclass
class QuotaRefreshFacts:
    rows: list[dict[str, Any]]
    notes: list[str]
    peers: list[str]


def quota_refresh_facts(observations: list[dict[str, Any]], pool_rows: dict[tuple[str, str], dict[str, Any]],
                        *, elapsed_seconds: float, read_at: float | None) -> QuotaRefreshFacts:
    """Collect the detailed QUOTA rows, refresh reasons and named targets before fitting either view."""
    probe_notes: dict[str, set[str]] = {}
    stale_pools: dict[str, set[str]] = {}
    evidence_notes: list[str] = []
    aged_absence_notes: list[str] = []
    targets: set[str] = set()
    available: list[dict[str, Any]] = []
    for item in sorted(observations, key=lambda item: pool_order(
            peer_label(item), str(item.get("pool_ref") or item.get("pool_kind") or "").rsplit(":", 1)[-1])):
        peer = peer_label(item)
        target = clean_text(item.get("peer_id") or "")
        pool_ref = str(item.get("pool_ref") or "")
        state = clean_text(item.get("state") or "UNKNOWN")
        age = finite_number(item.get("age_seconds"))
        if not pool_ref or pool_ref == "quota" and state != "MEASURED":
            code = (f"probe {QUOTA_PROBE_LOAD_LABEL}" if item.get("reason") == QUOTA_PROBE_LOAD_DELAY
                    else f"PROBE:{compact_age(age + elapsed_seconds) if age is not None else 'unknown'}")
            probe_notes.setdefault(peer, set()).add(code)
            targets.add(target)
            continue
        row = pool_rows.get((peer, clean_text(pool_ref)))
        if row is None:
            now = read_at or 0
            source = _pool_source(item, now, elapsed_seconds, {})
            row = _compact_pool(project_pool_rows([source], now + elapsed_seconds)[0])
        if row["retired"] or row["state"] == QUOTA_NA:
            continue
        available.append(row)
        pool, reason = row["pool"], row["reason"]
        if reason.startswith(ABSENT_FACT_REASONS) and state in {"ABSENT", "STALE"}:
            if not row["aged"]:
                continue
            aged_absence_notes.append(f"{peer} {pool} ? {na_reason(row, reason)}, aged")
        elif row["aged"]:
            stale_pools.setdefault(peer, set()).add(pool)
        elif state != "MEASURED":
            explanation = "scope mismatch" if reason == "scope_mismatch" else state
            evidence_notes.append(f"{peer} {pool} evidence {explanation}")
        else:
            continue
        targets.add(target)
    for peer, pools in stale_pools.items():
        probe_notes.setdefault(peer, set()).add(f"last observed {', '.join(sorted(pools))}; STALE:window")
    notes = [*aged_absence_notes, *evidence_notes,
             *(f"{peer} {' '.join(sorted(codes))}" for peer, codes in probe_notes.items())]
    return QuotaRefreshFacts(available, notes, sorted(targets - {"", "?"}))


def quota_rows(data: dict[str, Any], *, width: int, unicode: bool, elapsed_seconds: float, read_at: float | None,
               color: bool, keep: str | None, rich: bool, bar: str, guide_url: str | None,
               profile_urls: Mapping[str, Any] | None) -> tuple[list[str], int]:
    """Return QUOTA rows and the length of their table prefix."""
    rows: list[str] = []
    observations = dict_items(data.get("observations"))
    if observations:
        pool_rows = cast(dict[tuple[str, str], dict[str, Any]], data.get("_pool_rows") or {})
        facts = data.get("_quota_refresh_facts")
        if not isinstance(facts, QuotaRefreshFacts):
            facts = quota_refresh_facts(observations, pool_rows, elapsed_seconds=elapsed_seconds, read_at=read_at)
        available = facts.rows
        position = {pool_key(row): index
                    for index, (row, _) in enumerate(ordered_pools(available))}
        layout = quota_layout(available, unicode, order=position)
        entries = [
            (f"{row['display_peer'] or ' ' * cell_width(row['peer'])} {row['display_pool']}",
             row, row["display_child"], "")
            for row in layout
        ]
        table_rows = list(pool_rows.values()) or available
        omitted: list[str] = []
        if entries:
            table = pool_table(entries, table_rows, width - 1, unicode, keep, rich=rich, paint=color, details=True,
                               guide_url=guide_url, profile_urls=profile_urls)
            omitted = table.omitted
            rows.extend(table.headers)
            previous_peer = ""
            for row, rendered_entry in zip(layout, table.rows):
                if previous_peer and previous_peer != row["peer"] and not rich:
                    rows.append("")
                previous_peer = row["peer"]
                rows.extend(rendered_entry)

        table_size = len(rows)
        dim = "dim" if color else None
        rows.extend(paint_role(part, dim) for note in facts.notes for part in wrap_text(note, max(1, width - 1)))
        rows.extend(omitted_rows(omitted, width - 1))
    else:
        rows = ["Quota capacity: no observations"]
        table_size = 1
    for credit in dict_items(data.get("reset_credits")):
        count = available_credit_count(credit.get("available_count"))
        expires = finite_number(credit.get("nearest_expires_at")) if count else None
        stamp = quota_fact_stamp(expires, full_date=True)
        left = None if stamp is None or expires is None or read_at is None else expires - read_at - elapsed_seconds
        expiry = f"in {format_duration(left)}" if left and left > 0 else stamp or "-"
        state = clean_text(credit.get("state") or "UNKNOWN")
        date = f"{bar}{stamp}" if left and left > 0 else ""
        shown = str(count) if count is not None else "?"
        rows.extend(wrap_text(f"{peer_label(credit)} reset credits: {shown}{bar}soonest {expiry} [{state}]{date}", max(1, width - 1)))
    account_items = dict_items(data.get("accounts"))
    if account_items:
        label = "ACCOUNTS (plan is display data; the expiry is the login token's, not billing)"
        rows.extend(wrap_text(label, max(1, width)) if rich else [label])
        rows.extend(line for entry in account_rows(account_items, elapsed_seconds, bar, max(1, width) if rich else None)
                    for line in entry)
    return rows, table_size
