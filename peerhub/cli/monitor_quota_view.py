"""Prepare monitor quota facts and render pools and accounts."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_format import (
    PoolEntry,
    display_min_quota,
    is_reset_pending,
    na_reason,
    pool_heading,
    pool_order,
    pool_table,
    pool_tree_prefix,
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
    pack_fields,
    peer_label,
    utc_text,
)
from peerhub.cli.monitor_links import osc_link
from peerhub.cli.monitor_legend import QUOTA_NA, RESET_PENDING_NOTE
from peerhub.cli.quota_format import account_qualifiers, format_duration, format_left_percent, format_pool_pace, quota_fact_stamp
from peerhub.core.peer_kinds import ALIASES, QUOTA_ACCOUNT_SCOPE_PREFIX
from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope, quota_scope_reason
from peerhub.extensions.monitor_alerts import pool_out_alerts
from peerhub.extensions.monitor_quota import peer_quota
from peerhub.extensions.observation_model import (
    QUOTA_MAX_AGE_SECONDS,
    QUOTA_PROBE_LOAD_DELAY,
    QUOTA_PROBE_LOAD_LABEL,
    instant_us,
    is_peer_quota_load_delay,
    quota_probe_timed_out,
)
from peerhub.extensions.pool_health import PoolHealth
from peerhub.extensions.quota_read_model import PoolReading, PoolRow, monitor_reading, project_pool_rows
from peerhub.extensions.quota_restarts import available_credit_count
from peerhub.extensions.quota_windows import EXPIRED_WINDOW_REASON, FAMILIES, omitted_plan_windows, pool_family, quota_reset_at, quota_window_timing


def _verified_scope(raw: dict[str, Any]) -> bool:
    scope = raw.get("account_scope")
    return isinstance(scope, str) and scope.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX)


def _retain_scoped_statusline_reading(item: dict[str, Any], now: float) -> dict[str, Any]:
    if item.get("state") not in {"UNKNOWN", "ERROR"} or item.get("reason") == "scope_mismatch":
        return item
    prior = as_dict(item.get("_prior_measurement"))
    scope = as_dict(item.get("last_measurements")).get("account_scope")
    age = finite_number(item.get("_prior_age"))
    reserve = finite_number(prior.get("remaining_fraction"))
    observed, captured = item.get("_prior_observed_at"), item.get("_prior_captured_at")
    if (not _verified_scope(prior) or prior.get("account_scope") != scope or age is None or age < 0
            or reserve is None or not 0 <= reserve <= 1 or not isinstance(observed, str)):
        return item
    try:
        skew = (instant_us(observed) - instant_us(captured)) / 1_000_000 if isinstance(captured, str) else None
    except ValueError:
        return item
    retained = {**item, "state": "STALE", "stored_state": "MEASURED", "_retained_quota": True,
                "last_measurements": prior, "measurements": None, "resets_at": prior.get("resets_at"),
                "age_seconds": age, "effective_at_us": round((now - age) * 1_000_000),
                "_capture_seq": item.get("_prior_capture_seq", 0), "projection_samples": 0,
                "observed_at": observed, "captured_at": captured, "skew_seconds": skew, "reason": None}
    return retained if quota_reset_at(retained, prior, now) is not None else item


def _age_pools_after_peer_failure(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(item: dict[str, Any]) -> tuple[str, str] | None:
        raw = as_dict(item.get("last_measurements"))
        return (str(item.get("peer_id")), str(raw["account_scope"])) if _verified_scope(raw) else None

    def order(item: dict[str, Any]) -> tuple[float, float]:
        return finite_number(item.get("effective_at_us")) or 0, finite_number(item.get("_capture_seq")) or 0

    failures: dict[tuple[str, str], dict[str, Any]] = {}
    for item in observations:
        if (item.get("kind", "quota") == "quota" and not item.get("pool_ref")
                and item.get("state") in {"ERROR", "UNKNOWN"} and finite_number(item.get("age_seconds")) is not None
                and (account := key(item)) is not None):
            if account not in failures or order(item) > order(failures[account]):
                failures[account] = item

    result: list[dict[str, object]] = []
    item: dict[str, object]
    for item in observations:
        if (item.get("pool_ref") and item.get("state") == "MEASURED" and (account := key(item)) is not None
                and (failure := failures.get(account)) is not None and order(failure) > order(item)
                and not is_peer_quota_load_delay(None, failure.get("reason"))):
            item = {**item, "state": "STALE", "measurements": None, "_retained_quota": True}
        result.append(item)
    return result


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

    seen: list[dict[str, Any]] = []
    for item in accounts:
        if item in seen:
            continue
        seen.append(item)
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


def pool_section(shown: list[tuple[dict[str, Any], int]], ordered: list[tuple[dict[str, Any], int]],
                 width: int, unicode: bool, keep: str | None = None, *,
                 rich: bool = False, paint: bool = False, guide_url: str | None = None,
                 profile_urls: Mapping[str, Any] | None = None
                 ) -> tuple[list[str], list[list[str]], bool]:
    """Render reported pools and reset placeholders."""
    head = pool_heading(len(ordered))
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
    table = pool_table(entries, ordered, width - 1, unicode, keep, rich=rich, paint=paint, head=head,
                       guide_url=guide_url, profile_urls=profile_urls)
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


def compact_pool(row: PoolRow) -> dict[str, Any]:
    source, facts = row.source, row.health
    reading = source["reading"]
    age = reading["age_seconds"]
    state, left, stale = facts["state"], facts["left_pct"], facts["stale"]
    family = pool_family(source["pool"])
    return {"peer": source["peer"], "pool": source["pool"], "pool_ref": source["pool_ref"],
            "reading": reading, "health": facts, "own_health": row.own_health, "family": family, "meaning": FAMILIES.get(family, "?"),
            "remaining": None if left is None else left / 100,
            "remaining_step": facts["remaining_step"],
            "pace_pt": facts["pace_pt"], "reset_seconds": facts["reset_in_seconds"],
            "state": state, "age_seconds": age, "aged": stale,
            "needs_refresh": state != QUOTA_NA and (stale or age is None or state in {"?", "reset"}),
            "reason": clean_text(reading.get("reason") or ""), "display_plan": reading.get("display_plan"),
            "retired": source["retired"], "profiles": source["profiles"],
            **({"reserve_reading": row.parent["reading"]}
               if row.parent is not None and facts["limited_by"] and left != row.own_health["left_pct"] else {}),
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
    rows = [compact_pool(row) for row in project_pool_rows(readings, now + elapsed, exclude_unavailable=True)]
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


def display_retired_windows(payload: dict[str, Any], *,
                            quota_scope: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """Mark omitted or expired quota windows on a copy of the monitor payload."""
    groups = as_dict(payload.get("groups"))
    cap = as_dict(groups.get("capacity"))
    data = as_dict(cap.get("data"))
    age_only = "_quota_age_readings" in payload
    observations = dict_items(payload.get("_quota_age_readings") if age_only else
                              payload.get("_human_observations", data.get("observations")))
    if "_human_observations" in payload and not age_only:
        original = observations
        observations = _scoped_display_observations(original, quota_scope)
        if quota_scope is not None and (at := finite_number(payload.get("read_at"))) is not None:
            observations = [_retain_scoped_statusline_reading(item, at) for item in observations]
            observations = _age_pools_after_peer_failure(observations)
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
    replacements = omitted_plan_windows(observations, plans, scoped_only=quota_scope is not None)
    read_at = finite_number(payload.get("read_at"))
    if read_at is not None:
        for item in observations:
            remaining, reset_at = quota_window_timing(item, read_at)
            if quota_scope is not None and reset_at is not None and _verified_scope(as_dict(item.get("last_measurements"))):
                continue  # The status line projects reset from the retained account/window facts.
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


def _scoped_display_observations(observations: list[dict[str, Any]],
                                 quota_scope: Callable[[str], str | None] | None = None) -> list[dict[str, Any]]:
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
            scopes[peer] = (quota_scope or probe_quota_scope)(peer)
        unresolved = quota_scope is not None and scopes[peer] is None
        if not unresolved and not foreign_scope(capture, scopes[peer]):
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
                if is_peer_quota_load_delay(failure.get("pool_ref"), failure.get("reason")):
                    continue  # the existing reading keeps its own freshness and shared pool-health classification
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


def pool_detail_lines(row: dict[str, Any], *, now: float, unicode: bool) -> list[str]:
    """Details for the focused row, from the same evidence as its table cells."""
    peer, pool = row["peer"], row["pool"]
    reading = as_dict(row["reading"])
    own: PoolHealth = row.get("own_health", row["health"])
    health: PoolHealth = row["health"]

    def value(facts: PoolHealth) -> str:
        left = facts["left_pct"]
        return (f"{'?' if left is None else format_left_percent(left / 100)} left, "
                f"pace {format_pool_pace(facts['pace_pt'], unicode=unicode)} pp")

    lines = [f"{peer} {pool} detail", f"{health['state']} · {value(health)}"]
    if parent := row.get("depends_on"):
        lines.append(f"parent {parent} · own {value(own)}")
    age = compact_age(finite_number(row.get("age_seconds")))
    capture = clean_text(reading.get("captured_at") or reading.get("observed_at") or "?")
    ttl = finite_number(reading.get("ttl_seconds"))
    age_number = finite_number(row.get("age_seconds"))
    effective_us = finite_number(reading.get("effective_at_us"))
    expiry = (effective_us / 1_000_000 + ttl if effective_us is not None and ttl is not None
              else now - age_number + ttl if age_number is not None and ttl is not None else None)
    lines.append(f"age {age} · captured {capture} · expires {quota_fact_stamp(expiry, full_date=True) or '?'}")
    own_reset = quota_reset_at(reading, as_dict(reading.get("payload")), now)
    remaining = health["reset_in_seconds"]
    reset = quota_fact_stamp(now + remaining if remaining is not None else None, full_date=True) or "?"
    if health["limited_by"]:
        reset += f" (own {quota_fact_stamp(own_reset, full_date=True) or '?'})"
    lines.append(f"reset {reset}" + (f" · source {clean_text(reading['source'])}" if reading.get("source") else ""))
    stored_state = clean_text(reading.get("stored_state") or reading.get("state") or "?")
    if stored_state == "ABSENT" and row["reason"]:
        lines.append(f"evidence {stored_state} · {na_reason(row, row['reason'])}")
    elif stored_state != "MEASURED" or row["aged"]:
        lines.append(f"evidence {'STALE' if stored_state == 'MEASURED' else stored_state}")
    if row["reason"] and stored_state != "ABSENT":
        lines.append(f"reason {clean_text(row['reason'])}")
    if is_reset_pending(row) or row["needs_refresh"]:
        lines.append("next: see refresh under POOLS")
    return lines


def quota_detail_notes(payload: dict[str, Any], data: dict[str, Any], *, width: int,
                       read_at: float | None, elapsed: float, sep: str) -> list[str]:
    """Shared pool evidence that belongs to the section, including account-wide credits."""
    rows: list[str] = []
    for credit in dict_items(data.get("reset_credits")):
        count = available_credit_count(credit.get("available_count"))
        expires = finite_number(credit.get("nearest_expires_at")) if count else None
        stamp = quota_fact_stamp(expires, full_date=True)
        left = None if stamp is None or expires is None or read_at is None else expires - read_at - elapsed
        expiry = f"in {format_duration(left)}" if left and left > 0 else stamp or "-"
        state = clean_text(credit.get("state") or "UNKNOWN")
        date = f"{sep}{stamp}" if left and left > 0 else ""
        shown = str(count) if count is not None else "?"
        rows.append(f"{peer_label(credit)} reset credits: {shown}{sep}soonest {expiry} [{state}]{date}")
    rows = list(dict.fromkeys(rows))
    if accounts := dict_items(data.get("accounts")):
        rows.append("ACCOUNTS (plan is display data; expiry is for the login token)")
        rows.extend(line for entry in account_rows(accounts, elapsed, sep, width) for line in entry)
    report = as_dict(group_data(as_dict(payload.get("groups")), "peers").get("facts_report"))
    rows.extend(dict.fromkeys(f"DRIFT {clean_text(reason)}" for reason in cast(list[object], report.get("reasons") or [])))
    return rows
