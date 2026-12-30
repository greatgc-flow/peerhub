"""Read and summarize quota, account, and capacity evidence for the monitor."""
from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from peerhub.extensions.monitor_queries import (
    ACCOUNT_ROW_CAP,
    capacity_rows,
    latest_scoped_row,
    no_observation_tables,
    quota_age_rows,
    quota_evidence_rows,
)
from peerhub.core.scalars import finite_number
from peerhub.extensions.observation_model import (
    ABSENT_FACT_REASONS,
    CONCLUSIVE_QUOTA_WHERE,
    DISABLED_REASON,
    INCONCLUSIVE_QUOTA_STATES,
    MEASUREMENT_KEYS,
    NOT_REPORTED_REASON,
    QUOTA_PROJECTION_SAMPLE_COUNT_SQL,
    FreshnessPolicy,
    ObservationCorruptError,
    account_text as _account_text,
    changed_account_plan,
    evaluate as evaluate_observation,
    instant_us,
    row_to_observation,
    valid_epoch_seconds,
)
from peerhub.extensions.quota_projection import project_quota_payload, quota_used_fraction
from peerhub.extensions.quota_refill import quota_refill_payload
from peerhub.extensions.quota_restarts import early_restarts_from_sql, latest_early_restarts
from peerhub.extensions.quota_read_model import LastKnown, pool_states as pool_states
from peerhub.extensions.quota_windows import quota_reset_at


def mapped_quota(configured_pools: list[str], peer_observations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Peer quota over its profile's configured pools: the freshest row per pool, the most constrained wins.

    A pool the provider explicitly did not report (ABSENT "not reported by provider") is skipped, never
    limiting; if every configured pool is not reported the peer is UNKNOWN, never 100% free. Anything else
    that is not a fresh valid measurement makes the peer INCOMPLETE (fail closed)."""
    mapped_measured: list[tuple[float, dict[str, Any]]] = []
    not_reported_pools = 0
    for p_req in configured_pools:
        matching_obs = [
            o for o in peer_observations
            if (str(o.get("pool_ref") or o.get("pool_kind") or "").split(":")[-1]) == p_req
        ]
        if not matching_obs:
            return _incomplete_quota()
        best_matching = max(matching_obs, key=lambda o: int(o.get("effective_at_us") or 0))  # freshest, not first
        if (best_matching.get("state") == "ABSENT"
                and str(best_matching.get("reason") or "").startswith(ABSENT_FACT_REASONS)):
            not_reported_pools += 1  # the provider says this window does not exist or is disabled: never limiting
            continue
        raw_m_val = best_matching.get("measurements")
        q_m_dict = cast(dict[str, Any], raw_m_val) if isinstance(raw_m_val, dict) else {}
        rem_val = q_m_dict.get("remaining_fraction")
        is_valid = (
            isinstance(rem_val, (int, float)) and not isinstance(rem_val, bool)
            and math.isfinite(float(rem_val)) and 0.0 <= float(rem_val) <= 1.0
        )
        if best_matching.get("state") != "MEASURED" or not is_valid:
            return _incomplete_quota()
        mapped_measured.append((float(cast(float, rem_val)), best_matching))
    if mapped_measured:
        lowest_rem, best_obs = min(mapped_measured, key=lambda x: (x[0], str(x[1].get("pool_ref") or "")))
        return {
            "pool_ref": best_obs.get("pool_ref") or best_obs.get("pool_kind"),
            "remaining_fraction": lowest_rem,
            "percent": lowest_rem * 100,
            "state": "MEASURED",
            "source": best_obs.get("source"),
            "age_seconds": best_obs.get("age_seconds"),
            "scope": "mapped",
        }
    if not_reported_pools:
        return {
            "pool_ref": "not_reported",
            "remaining_fraction": None,
            "percent": None,
            "state": "UNKNOWN",
            "source": "derived",
            "age_seconds": None,
            "scope": "mapped",
        }
    return None


def peer_quota(peer_observations: list[dict[str, Any]], configured_pools: list[str] | None,
               *, has_session: bool) -> dict[str, Any] | None:
    """Summarize measured quota for a peer, using a proven profile mapping when available."""
    if configured_pools is not None:
        return mapped_quota(configured_pools, peer_observations)
    unmapped_scope = "unmapped" if has_session else None
    q_data: dict[str, Any] | None = None
    measured_candidates: list[tuple[float, dict[str, Any]]] = []
    stale_candidates: list[dict[str, Any]] = []
    for item in peer_observations:
        raw_m: object = item.get("measurements")
        measurements = cast(dict[str, Any], raw_m) if isinstance(raw_m, dict) else {}
        remaining = finite_number(measurements.get("remaining_fraction"), overflow_is_missing=True)
        state = item.get("state")
        if state == "MEASURED" and remaining is not None and 0 <= remaining <= 1:
            measured_candidates.append((remaining, item))
        elif state == "STALE":
            stale_candidates.append(item)

    if measured_candidates:
        lowest_rem, best_obs = min(measured_candidates, key=lambda x: (x[0], str(x[1].get("pool_ref") or "")))
        q_data = {
            "pool_ref": best_obs.get("pool_ref") or best_obs.get("pool_kind"),
            "remaining_fraction": lowest_rem,
            "percent": lowest_rem * 100,
            "state": "MEASURED",
            "source": best_obs.get("source"),
            "age_seconds": best_obs.get("age_seconds"),
        }
        if unmapped_scope is not None:
            q_data["scope"] = unmapped_scope
    elif stale_candidates:
        stale_obs = stale_candidates[0]
        q_data = {
            "pool_ref": stale_obs.get("pool_ref") or stale_obs.get("pool_kind"),
            "remaining_fraction": None,
            "percent": None,
            "state": "STALE",
            "source": stale_obs.get("source"),
            "age_seconds": stale_obs.get("age_seconds"),
        }
        if unmapped_scope is not None:
            q_data["scope"] = unmapped_scope
    elif peer_observations:
        first_obs = peer_observations[0]
        q_data = {
            "pool_ref": first_obs.get("pool_ref") or first_obs.get("pool_kind"),
            "remaining_fraction": None,
            "percent": None,
            "state": first_obs.get("state") or "UNKNOWN",
            "source": first_obs.get("source"),
            "age_seconds": first_obs.get("age_seconds"),
        }
        if unmapped_scope is not None:
            q_data["scope"] = unmapped_scope
    return q_data


# One poller is one probe source even when its rows carry different refs: ag falls back from /usage to the statusline log inside
# a run, and a poller that raised is stored by refresh_quota as source `quota_probe:<kind>` without an evidence_ref.
# Deliberately NOT mapped (they stay visible after a later success): agy_usage_cwd_refused, agy_usage_consumed_tokens,
# agy_usage_unverifiable_tokens, agy_usage_not_a_command and probe:ag:conflict. They are safety signals about that run (a refusal,
# possible token spend, a vocabulary conflict), not transient probe failures.
_PROBE_SOURCE_FAMILY = {"probe:ag:statusline": "probe:ag:usage", "quota_probe:cx": "probe:cx:app-server",
                        "quota_probe:cc": "probe:cc:usage", "quota_probe:ag": "probe:ag:usage"}


def _probe_source(payload: dict[str, Any], source: str) -> str:
    ref = str(payload.get("evidence_ref") or "") or source
    return _PROBE_SOURCE_FAMILY.get(ref, ref)


def _superseded(item: dict[str, Any], newest_success_us: int) -> bool:
    """A newer success from the same probe supersedes a pool-less failure without replacing its stored row."""
    return (item["kind"] == "quota" and item["pool_ref"] is None
            and item.get("stored_state", item.get("state")) != "MEASURED"
            and newest_success_us > int(item["effective_at_us"]))


def _without_superseded_failures(
    staged: list[tuple[tuple[str, str, str], dict[str, Any]]],
) -> list[dict[str, Any]]:
    newest_success: dict[tuple[str, str, str], int] = {}
    for probe, item in staged:
        if (item["kind"] == "quota" and item["pool_ref"] is not None
                and item.get("stored_state", item.get("state")) == "MEASURED"):
            newest_success[probe] = max(newest_success.get(probe, 0), int(item["effective_at_us"]))
    return [item for probe, item in staged if not _superseded(item, newest_success.get(probe, 0))]


_ACCOUNT_ORDER = {"cc": 0, "cx": 1, "ag": 2}  # builtin peers first in the documented order, then the rest by id


def _account_item(observation: Any, freshness: Any, last_good: tuple[Any, Any] | None = None) -> dict[str, Any]:
    """One account observation -> the monitor's account fields. Only normalized stored fields are read (no identity exists to leak).

    A failed probe carries no account facts. When an earlier MEASURED reading exists (`last_good`: observation, freshness) it stays
    shown, forced to aged (STALE), with the failure as `probe_error`; otherwise every fact is UNKNOWN."""
    failed = freshness.stored_state.value != "MEASURED"
    probe_error = (_account_text(observation.payload.get("reason"), 40) or "unknown") if failed else None
    state_override = None
    if failed and last_good is not None:
        observation, freshness = last_good
        failed, state_override = False, "STALE"
    payload: dict[str, Any] = observation.payload
    ok = not failed
    login = payload.get("logged_in")
    expires = payload.get("login_token_expires_at")
    plan_status, expiry_status = payload.get("plan_status"), payload.get("login_expiry_status")
    plan = _account_text(payload.get("plan")) if ok and plan_status == "reported" else None
    expires_ok = ok and expiry_status == "reported" and valid_epoch_seconds(expires)  # re-validated: stored values may come from anywhere
    return {
        "peer_id": observation.subject_ref,
        "state": state_override or freshness.state.value,
        "stored_state": freshness.stored_state.value,
        "age_seconds": freshness.age_seconds,
        "ttl_seconds": freshness.ttl_seconds,
        "logged_in": login if ok and isinstance(login, bool) else "UNKNOWN",
        "plan": plan,
        "plan_status": "reported" if plan else (plan_status if ok and plan_status in {"n/a", "UNKNOWN"} else "UNKNOWN"),
        "login_token_expires_at": expires if expires_ok else None,
        "login_expiry_status": "reported" if expires_ok else ("n/a" if ok and expiry_status == "n/a" else "UNKNOWN"),
        "auth_method": _account_text(payload.get("auth_method")) if ok else None,
        "endpoint_access": "ok" if ok and payload.get("endpoint_access") == "ok" else None,
        "probe_error": probe_error,
    }


def _read_accounts(conn: sqlite3.Connection, latest_rows: list[sqlite3.Row], now: float,
                   quota_scope: Callable[[str], str | None] | None = None) -> list[dict[str, Any]]:
    """Account items, builtin peers first. For a peer whose latest probe failed, one extra query fetches its last MEASURED reading."""
    def parsed(row: sqlite3.Row) -> tuple[Any, Any]:
        try:
            observation, capture_seq = row_to_observation(row)
        except ObservationCorruptError as exc:
            raise sqlite3.DataError(f"invalid {row['kind']} observation at capture_seq={row['capture_seq']}") from exc
        return observation, evaluate_observation(observation, capture_seq, round(now * 1_000_000), FreshnessPolicy())

    from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope

    latest: list[tuple[Any, Any]] = []
    scopes: dict[str, str | None] = {}
    for obs, view in map(parsed, latest_rows):
        scope = scopes[obs.subject_ref] = (quota_scope or probe_quota_scope)(obs.subject_ref)
        if quota_scope is not None and scope is None and obs.payload.get("account_scope"):
            continue
        if foreign_scope(obs.payload, scope):  # another account's newest row: show this account's own, if any (#822)
            own = latest_scoped_row(conn, obs.subject_ref, "account", scope)
            if own is None:
                continue
            obs, view = parsed(own)
        latest.append((obs, view))
    good: dict[str, tuple[Any, Any]] = {}
    for obs, view in latest:
        scope = scopes[obs.subject_ref]
        if view.stored_state.value != "MEASURED" and (
                row := latest_scoped_row(conn, obs.subject_ref, "account", scope, measured=True)) is not None:
            good[obs.subject_ref] = parsed(row)
    items: list[dict[str, Any]] = []
    for obs, view in latest:
        item = _account_item(obs, view, good.get(obs.subject_ref))
        # Query the actual latest quota row, independently of the display's quota row cap.
        row = latest_scoped_row(conn, obs.subject_ref, "quota", scopes[obs.subject_ref])
        plan = changed_account_plan(obs, parsed(row)[0] if row is not None else None)
        if plan:
            item.update(plan=plan, plan_source="quota", plan_changed=True, state="STALE")
        items.append(item)
    return sorted(items, key=lambda a: (_ACCOUNT_ORDER.get(str(a["peer_id"]), len(_ACCOUNT_ORDER)), str(a["peer_id"])))


def _fill_unknown_plans(observations: list[dict[str, Any]], accounts: list[dict[str, Any]]) -> None:
    """A "not reported ... plan=unknown" pool note gets `display_plan` (+ `plan_source: "account"`) from a FRESH account observation of
    the same peer; the stored `reason` is never rewritten, a plan the quota probe itself reported is never replaced, and without a fresh
    account plan the note stays "unknown". The renderers read these fields, so every view agrees."""
    plans = {str(a["peer_id"]): str(a["plan"]) for a in accounts if a["state"] == "MEASURED" and a["plan_status"] == "reported" and a["plan"]}
    for item in observations:
        reason = item.get("reason")
        plan = plans.get(str(item["peer_id"]))
        if plan and item["pool_ref"] is not None and isinstance(reason, str) and reason.startswith(NOT_REPORTED_REASON) \
                and reason.endswith("plan=unknown"):
            item["display_plan"], item["plan_source"] = plan, "account"  # `reason` stays exactly as stored


def _read_quota_age(conn: sqlite3.Connection, now: float) -> dict[str, list[dict[str, Any]]]:
    """Read the fields the human title needs when neither quota group was selected."""
    read_us = round(now * 1_000_000)
    policy = FreshnessPolicy()
    observations: list[dict[str, Any]] = []
    account_rows: list[sqlite3.Row] = []
    for row in quota_age_rows(conn, read_us):
        if row["kind"] == "account":
            account_rows.append(row)
            continue
        try:
            observation, capture_seq = row_to_observation(row)
        except ObservationCorruptError:
            continue
        freshness = evaluate_observation(observation, capture_seq, read_us, policy)
        observations.append({
            "kind": observation.kind, "peer_id": observation.subject_ref, "subject_ref": observation.subject_ref,
            "pool_ref": observation.resource_pool_ref, "source": observation.source,
            "state": freshness.state.value, "stored_state": freshness.stored_state.value,
            "age_seconds": freshness.age_seconds, "ttl_seconds": freshness.ttl_seconds,
            "observed_at": observation.observed_at, "effective_at_us": row["effective_at_us"],
            "reason": observation.payload.get("reason"),
            "payload": {key: observation.payload[key] for key in ("remaining_fraction", "resets_at", "reset_in_seconds")
                        if key in observation.payload},
        })
    accounts = (_read_accounts(conn, account_rows[:ACCOUNT_ROW_CAP], now)
                if any(item["state"] == "STALE" for item in observations) else [])
    return {"_quota_age_readings": observations, "_human_quota_accounts": accounts}


def _incomplete_quota() -> dict[str, Any]:
    return {
        "pool_ref": "incomplete",
        "remaining_fraction": None,
        "percent": None,
        "state": "INCOMPLETE",
        "source": "derived",
        "age_seconds": None,
        "scope": "mapped",
    }


def capacity_source(pools: list[dict[str, Any]]) -> str:
    """The 7-day rows, without the windows a provider says it does not have (`na`): `read` when there is none or one is fresh
    (MEASURED with a valid fraction); else `stale` when at least one is STALE; else `unknown` (every one is unknown or in
    error, so no 7-day pool has a number)."""
    weekly = [p for p in pools if p.get("window") == "7D" and not p.get("na")]
    if not weekly or any(p.get("fresh") for p in weekly):
        return "read"
    return "stale" if any(p.get("evidence") == "STALE" for p in weekly) else "unknown"


def min_quota(pools: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The lowest 7-day pool with a known percent left: its shown state (as in the POOLS table) and whether it is stale."""
    weekly = [p for p in pools if p["window"] == "7D" and p["left_pct"] is not None]
    if not weekly:
        return None
    low = min(weekly, key=lambda p: (p["left_pct"], p["pool"]))
    return {"pool": low["pool"], "left_pct": low["left_pct"], "state": low.get("shown", low["state"]),
            "aged": low.get("evidence") == "STALE"}


@dataclass
class QuotaSnapshot:
    observations: list[dict[str, Any]]
    accounts: list[dict[str, Any]]
    facts_report: dict[str, Any] | None
    truncated: bool
    accounts_truncated: bool
    never_refreshed: bool
    last_known: LastKnown
    sample_counts: dict[str, int]


def read_quota_groups(conn: sqlite3.Connection, groups: list[str], output: dict[str, Any],
                      errors: dict[str, str], now: float, *,
                      quota_scope: Callable[[str], str | None] | None = None) -> QuotaSnapshot:
    """Read quota and account evidence needed by the capacity and peers groups."""
    observations: list[dict[str, Any]] = []
    staged: list[tuple[tuple[str, str, str], dict[str, Any]]] = []
    reset_credits: list[dict[str, Any]] = []
    accounts: list[dict[str, Any]] = []
    latest_facts_report: dict[str, Any] | None = None
    latest_facts_seq = -1  # capture_seq is store-wide: the newest report wins, not the first in query order (#366 M1b)
    capacity_truncated = accounts_truncated = False
    last_known: LastKnown = {}
    capacity_never_refreshed = False  # the observation tables do not exist yet: no quota evidence, not a store failure
    sample_counts: dict[str, int] = {}  # observation_id -> distinct MEASURED samples of its window (0..2)
    if bool(set(groups) & {"capacity", "peers"}):
        try:
            all_rows = capacity_rows(conn, now, include_restarts="capacity" in groups)
            rows = [row for row in all_rows if row["kind"] != "account"]
            account_rows = [row for row in all_rows if row["kind"] == "account"]
            for row in rows[:100]:
                try:
                    observation, capture_seq = row_to_observation(row)
                except ObservationCorruptError as exc:
                    raise sqlite3.DataError(f"invalid quota observation at capture_seq={row['capture_seq']}") from exc
                if capture_seq > latest_facts_seq and "facts_report" in observation.payload:
                    raw_f: object = observation.payload.get("facts_report")
                    if isinstance(raw_f, dict):
                        latest_facts_report, latest_facts_seq = cast(dict[str, Any], raw_f), capture_seq
                freshness = evaluate_observation(observation, capture_seq, round(now * 1_000_000), FreshnessPolicy())
                if observation.kind == "reset_credit":
                    shown = freshness.state.value in {"MEASURED", "STALE"}
                    reset_credits.append({
                        "peer_id": observation.subject_ref,
                        "state": freshness.state.value,
                        "age_seconds": freshness.age_seconds,
                        "available_count": observation.payload.get("available_count") if shown else None,
                        "nearest_expires_at": observation.payload.get("nearest_expires_at") if shown else None,
                    })
                    continue
                observed_at = observation.observed_at
                try:
                    measured_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00")).timestamp()
                except (ValueError, OverflowError):
                    measured_at = None
                checked_remaining = finite_number(observation.payload.get("remaining_fraction"))
                if checked_remaining is not None and not 0 <= checked_remaining <= 1:
                    checked_remaining = None
                resets_at = quota_reset_at({"observed_at": observed_at}, observation.payload, now)
                payload = quota_refill_payload(observation.payload, row["pace_since"])
                projection = project_quota_payload(
                    payload, quota_used_fraction(checked_remaining), measured_at, now,
                    evidence_state=freshness.state.value,
                )
                measurements = None
                reset_in_seconds = None
                if freshness.state.value == "STALE" and checked_remaining is not None:  # alerts only: public value stays None
                    last_known[observation.observation_id] = (checked_remaining, resets_at)
                if row["projection_samples"] is not None:  # from the capacity statement itself, on every path
                    sample_counts[observation.observation_id] = int(row["projection_samples"])
                if freshness.state.value == "MEASURED":
                    if resets_at is not None:
                        reset_in_seconds = max(0.0, resets_at - now)
                    measured: dict[str, Any] = {}
                    for key in MEASUREMENT_KEYS.intersection(observation.payload):
                        value = observation.payload[key]
                        if (isinstance(value, (int, float)) and not isinstance(value, bool) and
                                math.isfinite(float(value)) and value >= 0 and
                                (key != "remaining_fraction" or value <= 1)):
                            measured[key] = value
                    if "pace_since" in payload:
                        measured["pace_since"] = payload["pace_since"]
                    measurements = measured
                pool_ref = observation.resource_pool_ref
                probe = (str(observation.subject_ref), _probe_source(observation.payload, observation.source), "")
                staged.append((probe, {
                    "observation_id": observation.observation_id,
                    "peer_id": observation.subject_ref,
                    "provider": row["provider"],
                    "kind": observation.kind,
                    "pool_ref": pool_ref,
                    "pool_kind": row["pool_kind"],
                    "attribution_scope": "peer_account_pool" if pool_ref is not None else "peer",
                    "source": observation.source,
                    "projection": projection,
                    "state": freshness.state.value,
                    "stored_state": freshness.stored_state.value,
                    "observed_at": observation.observed_at,
                    "captured_at": observation.captured_at,
                    "effective_at_us": int(row["effective_at_us"]),
                    "age_seconds": freshness.age_seconds,
                    "ttl_seconds": freshness.ttl_seconds,
                    "freshness_basis": freshness.basis,
                    "skew_seconds": freshness.skew_seconds,
                    "measurements": measurements,
                    "reset_in_seconds": reset_in_seconds,
                    "reason": observation.payload.get("reason") or observation.payload.get("condition"),
                }))
            visible = _without_superseded_failures(staged)
            # The scoped reader recovers account-specific rollups before suppressing any failure.
            observations = [item for _, item in staged] if quota_scope is not None else visible
            capacity_truncated, accounts_truncated = len(rows) > 100, len(account_rows) > ACCOUNT_ROW_CAP
            accounts = _read_accounts(conn, account_rows[:ACCOUNT_ROW_CAP], now, quota_scope)
            _fill_unknown_plans(observations, accounts)
            if "capacity" in groups:
                early_restarts = latest_early_restarts(
                    event for row in rows[:100] if row["early_restarts"]
                    for event in early_restarts_from_sql(row["subject_ref"], row["resource_pool_ref"], row["early_restarts"])
                )
                output["capacity"] = {"status": "OK", "data": {"observations": visible,
                    "reset_credits": reset_credits, "early_restarts": early_restarts,
                    **({"accounts": accounts} if accounts else {}),
                    **({"accounts_truncated": True} if len(account_rows) > ACCOUNT_ROW_CAP else {}),
                    "sample_size": min(len(rows), 100), "truncated": len(rows) > 100}}
        except sqlite3.Error as exc:
            capacity_never_refreshed = no_observation_tables(conn, exc)
            if not capacity_never_refreshed:
                errors["capacity"] = type(exc).__name__
            if "capacity" in groups:
                # No observation table at all is a capacity group read with nothing in it (as when the tables are
                # empty), not an error: the human frame and the JSON agree, and `alert_sources` says `no_evidence`.
                output["capacity"] = ({"status": "OK", "data": {"observations": [], "reset_credits": [],
                                                                "early_restarts": [], "sample_size": 0, "truncated": False}}
                                      if capacity_never_refreshed else {"status": "ERROR", "data": None})
    return QuotaSnapshot(observations, accounts, latest_facts_report, capacity_truncated,
                         accounts_truncated, capacity_never_refreshed, last_known, sample_counts)


def _after_confirmed_absence(conn: sqlite3.Connection, display: dict[str, Any], now: float, *,
                             scoped_history: bool = False, history_row: sqlite3.Row | None = None) -> dict[str, Any]:
    """#504: a probe that could not tell does not undo a provider-confirmed absence on screen; the snapshot keeps it.
    A plan omission holds until a report measures the window; a disabled bucket holds for its freshness TTL."""
    if scoped_history:
        if history_row is None or history_row["prior_state"] != "ABSENT":
            return display
        raw, effective = history_row["prior_payload"], history_row["prior_at_us"]
        observed_at, captured_at = history_row["prior_observed_at"], history_row["prior_captured_at"]
    else:
        row = conn.execute("SELECT o.state, o.payload_json, o.effective_at_us, o.observed_at, o.captured_at "
                           "FROM observations o WHERE " + CONCLUSIVE_QUOTA_WHERE,
                           (display["peer_id"], display["pool_ref"])).fetchone()
        if row is None or row["state"] != "ABSENT":
            return display
        raw, effective = row["payload_json"], row["effective_at_us"]
        observed_at, captured_at = row["observed_at"], row["captured_at"]
    try:
        payload: object = json.loads(raw)
    except ValueError:
        return display
    facts = cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
    capture = cast(dict[str, Any], display.get("last_measurements") or {})
    if capture.get("account_scope") != facts.get("account_scope"):
        return display
    reason = facts.get("reason")
    age = max(0.0, now - int(effective) / 1_000_000)
    aged_disabled = (isinstance(reason, str) and reason.startswith(DISABLED_REASON)
                     and age >= FreshnessPolicy().ttl_for("quota"))
    if not isinstance(reason, str) or not reason.startswith((NOT_REPORTED_REASON, DISABLED_REASON)):
        return display
    if aged_disabled and not scoped_history:
        return display
    skew_seconds: float | None = None
    if captured_at is not None:
        try:
            skew_seconds = (instant_us(observed_at) - instant_us(captured_at)) / 1_000_000
        except (OverflowError, ValueError):
            # An imported observed clock can fall outside the UTC range while its capture clock still sets the age.
            pass
    # The absence's own age, so a redraw ages a disabled bucket past its TTL exactly as a fresh read would.
    absence: dict[str, object] = {
        **display, "state": "STALE" if aged_disabled else "ABSENT", "stored_state": "ABSENT",
        "reason": reason, "measurements": None, "age_seconds": age, "last_measurements": None,
        "observed_at": observed_at, "captured_at": captured_at, "effective_at_us": effective,
        "freshness_basis": "captured_at" if captured_at is not None else "observed_at",
        "skew_seconds": skew_seconds,
        "resets_at": None, "reset_in_seconds": None, "projection": {},
    }
    if scoped_history and history_row is not None:
        absence.update(last_measurements=facts, _capture_seq=history_row["prior_capture_seq"])
    return absence


def _local_rollups(conn: sqlite3.Connection, originals: list[dict[str, Any]], evidence: dict[str, sqlite3.Row],
                   now: float, quota_scope: Callable[[str], str | None] | None = None) -> dict[str, sqlite3.Row]:
    """Recover the reader's last quota reading when the newest rollup came from a different account."""
    from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope

    scopes: dict[str, str | None] = {}
    requests: list[tuple[str, str, str | None, str]] = []
    for item in originals:
        row = evidence.get(item["observation_id"])
        pool = item.get("pool_ref")
        if row is None or item.get("kind") != "quota" or (not pool and quota_scope is None):
            continue
        payload: object = json.loads(row["payload_json"])
        facts = cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
        if not facts.get("account_scope") and pool is not None:
            continue
        peer = item["peer_id"]
        if peer not in scopes:
            scopes[peer] = (quota_scope or probe_quota_scope)(peer)
        if (scope := scopes[peer]) and (foreign_scope(facts, scope) or (pool is None and not facts.get("account_scope"))):
            requests.append((item["observation_id"], peer, pool, scope))
    if not requests:
        return {}
    return {row["replaced"]: row for row in conn.execute(
        "SELECT json_extract(request.value,'$[0]') AS replaced,o.*,"
        + QUOTA_PROJECTION_SAMPLE_COUNT_SQL + " AS samples "
        "FROM json_each(?) request JOIN observations o ON o.capture_seq=(SELECT s.capture_seq "
        "FROM observations s WHERE s.kind='quota' AND s.subject_ref=json_extract(request.value,'$[1]') "
        "AND s.resource_pool_ref IS json_extract(request.value,'$[2]') AND s.effective_at_us<=? "
        "AND (CASE WHEN json_valid(s.payload_json) THEN COALESCE(json_extract(s.payload_json,'$.account_scope'),'') END) "
        "IN (CASE WHEN s.resource_pool_ref IS NOT NULL THEN '' END,json_extract(request.value,'$[3]')) "
        "ORDER BY s.effective_at_us DESC,s.capture_seq DESC LIMIT 1)",
        (json.dumps(requests), round(now * 1_000_000)),
    )}


def read_human_quota(conn: sqlite3.Connection, groups: list[str], observations: list[dict[str, Any]], now: float, *,
                     quota_scope: Callable[[str], str | None] | None = None,
                     ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Read the display-only quota evidence in the same transaction as the public snapshot."""
    human_observations: list[dict[str, Any]] = []
    scoped_items: list[tuple[tuple[str, str, str], dict[str, Any]]] = []
    quota_age: dict[str, list[dict[str, Any]]] = {}
    if not set(groups) & {"capacity", "peers"}:
        try:
            quota_age = _read_quota_age(conn, now)
        except sqlite3.Error as exc:
            if no_observation_tables(conn, exc):
                quota_age["_quota_age_readings"] = []
    if observations:
        # One batch within this read snapshot; redraws reuse these immutable facts.
        ids = [item["observation_id"] for item in observations]
        history = {"scoped_history": True} if quota_scope is not None else {}
        evidence = quota_evidence_rows(conn, ids, now, **history)
        by_id = {row["observation_id"]: row for row in evidence}
        scoped = _local_rollups(conn, observations, by_id, now, quota_scope)
        local_evidence = ({row["observation_id"]: row for row in quota_evidence_rows(
            conn, [row["observation_id"] for row in scoped.values()], now, **history)} if scoped else {})
        for original in observations:
            item: dict[str, Any] = original
            row = by_id.get(item["observation_id"])
            if (local := scoped.get(item["observation_id"])) is not None:
                try:
                    observation, seq = row_to_observation(local)
                except ObservationCorruptError as exc:
                    raise sqlite3.DataError("invalid scoped quota observation") from exc
                freshness = evaluate_observation(observation, seq, round(now * 1_000_000), FreshnessPolicy())
                item = {**item, "observation_id": observation.observation_id, "source": observation.source,
                        "state": freshness.state.value, "stored_state": freshness.stored_state.value,
                        "observed_at": observation.observed_at, "captured_at": observation.captured_at,
                        "effective_at_us": local["effective_at_us"], "age_seconds": freshness.age_seconds,
                        "ttl_seconds": freshness.ttl_seconds, "freshness_basis": freshness.basis,
                        "skew_seconds": freshness.skew_seconds,
                        "reason": observation.payload.get("reason") or observation.payload.get("condition"),
                        "measurements": None, "projection": {}, "reset_in_seconds": None}
                row = local_evidence.get(observation.observation_id)
            raw: dict[str, Any] = json.loads(row["payload_json"]) if row is not None else {}
            raw = quota_refill_payload(raw, row["pace_since"] if row is not None else None)
            display = {**item, "last_measurements": raw, "resets_at": raw.get("resets_at"),
                       "projection_samples": row["samples"] if row else 0}
            if row is not None:
                display["_capture_seq"] = row["capture_seq"]
                if quota_scope is not None and row["omitted_at_us"] is not None:
                    display["_omitting_capture"] = (row["omitted_at_us"], row["omitted_capture_seq"])
            if item["state"] in INCONCLUSIVE_QUOTA_STATES and item.get("pool_ref"):
                display = _after_confirmed_absence(
                    conn, display, now, scoped_history=quota_scope is not None, history_row=row)
            if row is not None:
                if row["prior_at_us"] is not None and row["prior_state"] == "MEASURED":  # not behind a newer absence
                    prior: object = json.loads(row["prior_payload"])
                    if isinstance(prior, dict):
                        display["_prior_measurement"] = quota_refill_payload(cast(dict[str, Any], prior), row["prior_pace_since"])
                        display["_prior_age"] = now - row["prior_at_us"] / 1_000_000
                        display["_prior_observed_at"] = row["prior_observed_at"]
                        if quota_scope is not None:
                            display["_prior_captured_at"] = row["prior_captured_at"]
                            display["_prior_capture_seq"] = row["prior_capture_seq"]
            human_observations.append(display)
            if quota_scope is not None:
                probe = (str(item["peer_id"]), _probe_source(raw, str(item.get("source") or "")),
                         str(raw.get("account_scope") or ""))
                scoped_items.append((probe, display))
    if quota_scope is not None:
        human_observations = _without_superseded_failures(scoped_items)
    return human_observations, quota_age
