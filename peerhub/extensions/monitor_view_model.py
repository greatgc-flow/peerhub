"""Decision facts shared by the monitor frame and diagnostic plan."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from peerhub.core.monitor_groups import GROUP_IDS
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text
from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX
from peerhub.extensions.observation_model import ABSENT_FACT_REASONS, QUOTA_PROBE_LOAD_DELAY
from peerhub.extensions.pool_health import parent_strictness
from peerhub.extensions.quota_read_model import PoolReading, PoolRow, monitor_reading, project_pool_rows
from peerhub.extensions.quota_windows import EXPIRED_WINDOW_REASON, WEEK_SECONDS, parse_window, pool_family

DECISION_POOL_CAP = 12


def _mapping(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def lead_tally(activity: Mapping[str, Any], running: Mapping[str, bool | None], now: float) -> dict[str, Any]:
    """Count merged local identities while their full caller keys are still available."""
    verified_busy = verified_live = unregistered = unknown = 0
    for lead in activity["leads"]:
        session = cast(Mapping[str, Any] | None, lead["session"])
        evidence = _mapping(session.get("_context_evidence") if session is not None else None)
        reason = evidence.get("reason")
        if session is None or reason in {
            "missing_registration", "ambiguous_registration", "thread_index_unavailable",
            "thread_index_schema", "thread_mismatch",
        }:
            unregistered += 1
            continue
        key = lead["_key"]
        alive = session.get("alive")
        caller_alive = running.get(key)
        seen = finite_number(session.get("active_at"), overflow_is_missing=True)
        if (alive is True or (alive is None and caller_alive is True)) and (seen is None or seen <= now):
            verified_live += 1
            verified_busy += key in running and caller_alive is not False
        elif alive is not False and caller_alive is not False:
            unknown += 1
    read = activity.get("leads_read")
    missing_caller = activity["_run_health"]["caller_unknown"]
    complete = (read is not None and read["state"] == "read" and not (read["unreadable"] or read["not_read"])
                and not activity.get("truncated") and not activity.get("reason")
                and not (unknown or unregistered or missing_caller))
    return {"verified_busy": verified_busy, "verified_live": verified_live,
            "coverage": "complete" if complete else "partial" if read or verified_live or unregistered else "unknown",
            "discovery": None if read is None else {key: read[key] for key in ("state", "unreadable", "not_read", "folders")
                                                    if key in read},
            "unregistered": unregistered, "unknown": unknown, "unknown_callers": missing_caller}


def _group_data(groups: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    return _mapping(_mapping(groups.get(name)).get("data"))


def monitor_read_state(snapshot: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Classify read faults and evidence coverage independently of the frame clock."""
    groups = _mapping(snapshot.get("groups"))
    errors = _mapping(snapshot.get("errors"))
    decision_errors = _mapping(snapshot.get("_decision_read_errors"))
    faults = sorted({key for key, value in errors.items() if value != "truncated" or key != "scope_cap"}
                    | {key for key, section in groups.items() if _mapping(section).get("status") == "ERROR"}
                    | decision_errors.keys())
    selected = snapshot.get("selected_groups", groups)
    status = snapshot.get("status")
    coverage: dict[str, str] = {}
    for key in GROUP_IDS:
        group = _mapping(groups.get(key))
        sample = _mapping(group.get("coverage"))
        coverage[key] = ("not_selected" if key not in selected else "query_error" if key in faults
                         or group.get("status") == "ERROR" else "sample_cap" if sample.get("truncated")
                         else "unknown" if not group else "complete")
    sampled = "scope_cap" in errors or any(coverage[key] == "sample_cap"
                                         for key in ("activity", "execution", "sessions", "context"))
    state = ("failed" if status in {"FAILED", "ERROR"} else "partial" if faults else
             "unknown" if status is None else "ok")
    return {"state": state, "affected": faults, "history_sampled": sampled,
            **({"errors": decision_errors} if decision_errors else {})}, coverage


def refresh_outcome(state: object, reason: object) -> tuple[str, str | None]:
    """Classify probe evidence without relaying provider diagnostics."""
    if reason == QUOTA_PROBE_LOAD_DELAY:
        return "delayed_by_load", QUOTA_PROBE_LOAD_DELAY
    if state == "ERROR":
        return "failed", "probe_failed"
    if state in ("MEASURED", "ABSENT"):
        return "measured", None
    if state == "UNKNOWN":
        return "incomplete", "probe_incomplete"
    return "unavailable", None


def persisted_refresh(observations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
    severity = {"delayed_by_load": 4, "failed": 3, "incomplete": 2, "measured": 1, "unavailable": 0}
    for item in observations:
        if item.get("kind", "quota") != "quota" or item.get("reason") in {"scope_mismatch", "legacy_scope"}:
            continue
        peer = clean_text(item.get("peer_id") or "?")
        state, reason = refresh_outcome(item.get("stored_state", item.get("state")), item.get("reason"))
        rank = item.get("effective_at_us", 0), severity[state]
        if peer not in latest or rank > latest[peer][0]:
            latest[peer] = rank, {"state": state, "reason": reason, "age_s": item.get("age_seconds")}
    return {peer: row for peer, (_, row) in latest.items()}


def _pool_rows(observations: list[dict[str, Any]], profiles: Mapping[str, list[str]],
               source_at: float, read_at: float, *, scoped_statusline: bool = False) -> list[PoolRow]:
    readings: list[PoolReading] = []
    elapsed = max(0.0, read_at - source_at)
    for item in observations:
        if item.get("kind", "quota") != "quota" or not item.get("pool_ref"):
            continue
        peer = clean_text(item.get("peer_id") or "?")
        ref = clean_text(item["pool_ref"])
        pool = ref.split(":")[-1]
        reading = monitor_reading(item, source_at, elapsed)
        if item.get("_retained_quota") and item.get("state") == "STALE":
            reading = {**reading, "ttl_seconds": None}
        readings.append(PoolReading(peer=peer, pool=pool, pool_ref=ref, reading=reading,
                                    profiles=tuple(sorted(set(profiles.get(f"{peer}:{pool}", [])))),
                                    retired=bool(item.get("display_retired"))))
    # Account-scoped aliases can establish a dependency even when one reporter supplies the stricter reading.
    selected: dict[str, tuple[tuple[Any, ...], PoolRow]] = {}
    consumers: dict[str, set[str]] = {}
    if scoped_statusline:
        readings = _newest_scoped_readings(readings)
    for row in project_pool_rows(readings, read_at, exclude_unavailable=True, scoped_statusline=scoped_statusline):
        reading = row.source["reading"]
        ref = row.source["pool_ref"]
        consumers.setdefault(ref, set()).update(row.source["profiles"])
        captured_at = cast(int | None, reading.get("effective_at_us"))
        capture_seq = cast(int | None, reading.get("_capture_seq"))
        rank = (reading.get("reason") == "scope_mismatch", parent_strictness(row.own_health),
                -(captured_at or 0), -(capture_seq or 0))
        if ref not in selected or rank < selected[ref][0]:
            selected[ref] = rank, row
    return [replace(row, source={**row.source, "profiles": tuple(sorted(consumers[ref]))})
            for ref, (_, row) in selected.items()]


def _newest_scoped_readings(readings: list[PoolReading]) -> list[PoolReading]:
    selected: dict[tuple[str, str], tuple[tuple[bool, float, float], PoolReading]] = {}
    merged: dict[tuple[str, str], set[str]] = {}
    unscoped: list[PoolReading] = []
    for row in readings:
        reading = row["reading"]
        raw = _mapping(reading.get("payload"))
        scope = raw.get("account_scope") or reading.get("account_scope")
        if not isinstance(scope, str) or not scope.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX):
            unscoped.append(row)
            continue
        key = row["pool_ref"], scope
        merged.setdefault(key, set()).update(row["profiles"])
        reserve = finite_number(raw.get("remaining_fraction"))
        conclusive = (reading.get("state") in ("MEASURED", "STALE") and reserve is not None and 0 <= reserve <= 1
                      or reading.get("stored_state", reading.get("state")) == "ABSENT" and
                      (row["retired"] or str(reading.get("reason", "")).startswith(ABSENT_FACT_REASONS)))
        rank = conclusive, finite_number(reading.get("effective_at_us")) or 0, finite_number(reading.get("_capture_seq")) or 0
        if key not in selected or rank > selected[key][0]:
            selected[key] = rank, row
    return [*unscoped, *({**row, "profiles": tuple(sorted(merged[key]))} for key, (_, row) in selected.items())]


def _pool_decision(row: PoolRow, now: float) -> dict[str, Any]:
    health = row.health
    state = "reset" if _reset_pending(row) else health["state"]
    reset = health["reset_in_seconds"]
    reading = row.source["reading"]
    reason = reading.get("reason")
    action = ("refresh" if health["stale"] or state in {"?", "reset"} else "wait" if state in {"out", "blocked"}
              else "rest" if health["pace_band"] == "rest" else "use" if health["pace_band"] == "spend" else "ok")
    return {"ref": row.source["pool_ref"], "parent": row.parent["pool_ref"] if row.parent else None,
            "state": state, "left_pct": health["left_pct"], "pace_pp": health["pace_pt"],
            "own_left_pct": row.own_health["left_pct"], "own_pace_pp": row.own_health["pace_pt"],
            "resets_at": None if reset is None else now + reset, "resets_in_s": reset, "age_s": reading.get("age_seconds"),
            "action": action, "reason": reason if reason in ("scope_mismatch", "legacy_scope") else
            "reading_aged" if health["stale"] else "reset_elapsed" if state == "reset" else
            "no_usable_reading" if state == "?" else "parent_limit" if health["limited_by"] else None}


def _reset_pending(row: PoolRow) -> bool:
    reading = row.source["reading"]
    pool = row.source["pool"]
    return (row.health["state"] == "n/a" and reading.get("reason") == EXPIRED_WINDOW_REASON
            and reading.get("_reset_passed") is True and pool_family(pool) != "?" and parse_window(pool)[0] < WEEK_SECONDS)


@dataclass(frozen=True)
class MonitorViewModel:
    pools: list[PoolRow]
    decision: dict[str, Any]


def build_monitor_view_model(snapshot: Mapping[str, Any], *, read_at: float,
                             profile_inputs: Mapping[str, list[str]], store_selection: Mapping[str, Any],
                             refresh: Mapping[str, Any] | None = None, scoped_statusline: bool = False) -> MonitorViewModel:
    """Project sanitized monitor evidence at a single clock. The caller supplies scoped quota observations."""
    db_read, coverage = monitor_read_state(snapshot)
    groups = _mapping(snapshot.get("groups"))
    activity = _group_data(groups, "activity")
    context = _group_data(groups, "context")
    counts = _mapping(activity.get("counts"))
    health = _mapping(activity.get("_run_health"))
    runs = {"open": counts.get("running"),
            **{key: health.get(key) for key in ("run", "overdue", "orphan", "stalled", "stall_unknown")},
            "coverage": coverage["activity"],
            "read_at": snapshot.get("_activity_read_at", snapshot.get("read_at")) if coverage["activity"] != "not_selected" else None}
    capacity = _group_data(groups, "capacity")
    observations = snapshot.get("_human_observations", capacity.get("observations", []))
    source_at = finite_number(snapshot.get("read_at"))
    source_at = read_at if source_at is None else source_at
    pools = _pool_rows(observations, profile_inputs, source_at, read_at, scoped_statusline=scoped_statusline)
    weeks = {row.source["pool_ref"] for row in pools if row.health["state"] != "n/a"}
    visible = [row for row in pools if row.health["state"] != "n/a" or (_reset_pending(row) and
               row.source["pool_ref"].rsplit(":", 1)[0] + f":{pool_family(row.source['pool'])}-7D" in weeks)]
    stored = cast(dict[str, dict[str, Any]], snapshot.get("_persisted_refresh", {}))
    refresh_rows = dict(sorted(stored.items())[:DECISION_POOL_CAP])
    for peer, item in refresh_rows.items():
        if (age := finite_number(item.get("age_s"))) is not None:
            refresh_rows[peer] = {**item, "age_s": age + max(0.0, read_at - source_at)}
    selection = {"source": store_selection.get("source", "unknown"), **_mapping(snapshot.get("store"))}
    observation_path = _mapping(snapshot.get("observation_store")).get("path")
    separate = observation_path not in {None, store_selection.get("path")}
    return MonitorViewModel(pools, {"read_at": read_at, "store": selection, "db_read": db_read,
                                  "coverage": coverage, "separate_observation_store": separate,
                                  "runs": runs, "leads": activity.get("_lead_tally", context.get("_lead_tally")),
                                  "quota_refresh": {"stored": refresh_rows, "live": refresh,
                                                    "stored_omitted": max(0, len(stored) - len(refresh_rows))},
                                  "pools": [_pool_decision(row, read_at) for row in visible[:DECISION_POOL_CAP]],
                                  "pools_omitted": max(0, len(visible) - DECISION_POOL_CAP),
                                  "plan_absent": sum(row.health["state"] == "n/a" and not row.source["retired"]
                                                     for row in pools)})
