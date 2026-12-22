"""Derive recent quota-window restarts from consecutive stored captures."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from itertools import groupby, pairwise
from typing import Literal, TypedDict, cast

from peerhub.extensions.observation_model import MAX_EPOCH_SECONDS

EARLY_RESTART_VISIBLE_SECONDS = 24 * 60 * 60
EARLY_RESTART_TOLERANCE_SECONDS = 60  # Stored reset anchors can alternate across a whole displayed minute.
RESTART_PROBE_ORDER_TOLERANCE_SECONDS = 30  # Probe timestamps can precede or follow the provider's window and credit readings.
_US_PER_SECOND = 1_000_000


class EarlyRestart(TypedDict):
    peer: str
    pool: str
    resource_pool_ref: str
    previous_resets_at: int | float
    restarted_at: int | float
    next_resets_at: int | float
    cause: Literal["credit_used", "unexplained"]
    credit_count_before: int | None
    credit_count_after: int | None


def available_credit_count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def visible_early_restart(at: int | float, now: float) -> bool:
    return 0 <= now - at < EARLY_RESTART_VISIBLE_SECONDS


def early_restart_params(read_us: int) -> dict[str, int]:
    return {"restart_after_us": read_us - EARLY_RESTART_VISIBLE_SECONDS * _US_PER_SECOND, "restart_read_us": read_us}


def _window_epoch(path: str) -> str:
    # JSON booleans extract as SQL integers, so check the JSON type first.
    return (f"CASE WHEN state='MEASURED' AND json_valid(payload_json) THEN "
            f"CASE WHEN json_type(payload_json, '{path}') IN ('integer','real') THEN json_extract(payload_json, '{path}') END END")


def early_restart_sql(peer: str, pool: str) -> str:
    """Scalar SQL projection. The monitor embeds it in its existing capacity SELECT."""
    scope = f"subject_ref={peer} AND kind='quota' AND resource_pool_ref={pool}"
    tolerance = EARLY_RESTART_TOLERANCE_SECONDS
    probe_us = RESTART_PROBE_ORDER_TOLERANCE_SECONDS * _US_PER_SECOND

    # Select a predecessor per source before looking up the row. Filtering rows
    # with IN would rebuild the source list per row when peer and pool are correlated.
    return f"""
        WITH captures AS (
            SELECT * FROM observations WHERE {scope}
            AND effective_at_us > :restart_after_us AND effective_at_us <= :restart_read_us
            UNION ALL
            SELECT prior.*
            FROM (WITH RECURSIVE walk(source) AS (
                      SELECT min(source) FROM observations WHERE {scope}
                      UNION ALL
                      SELECT (SELECT min(source) FROM observations WHERE {scope} AND source > walk.source)
                      FROM walk WHERE walk.source IS NOT NULL
                  ) SELECT source FROM walk WHERE source IS NOT NULL) AS sources
            CROSS JOIN observations AS prior ON prior.capture_seq = (
                SELECT capture_seq FROM observations WHERE {scope} AND source=sources.source
                AND effective_at_us <= :restart_after_us ORDER BY effective_at_us DESC, capture_seq DESC LIMIT 1
            )
        ), windows AS (
            SELECT source, effective_at_us, capture_seq, payload_json,
                   {_window_epoch("$.window_started_at")} AS started,
                   {_window_epoch("$.resets_at")} AS resets
            FROM captures
        ), pairs AS (
            SELECT *, lag(started) OVER w AS prior_start, lag(resets) OVER w AS prior_reset,
                   lag(effective_at_us) OVER w AS prior_capture, lag(payload_json) OVER w AS prior_payload
            FROM windows WINDOW w AS (PARTITION BY source ORDER BY effective_at_us, capture_seq)
        )
        SELECT json_group_array(json_array(prior_payload, payload_json, prior_capture, effective_at_us, json((
            SELECT json_group_array(json_array(credit_at_us, credit_payload)) FROM (
                SELECT c.effective_at_us AS credit_at_us,
                       CASE WHEN c.state='MEASURED' AND json_valid(c.payload_json) THEN c.payload_json END AS credit_payload
                FROM observations c WHERE c.subject_ref={peer} AND c.kind='reset_credit' AND c.source=pairs.source
                AND c.effective_at_us BETWEEN pairs.prior_capture - {probe_us}
                    AND MIN(pairs.effective_at_us + {probe_us}, :restart_read_us)
                ORDER BY c.effective_at_us, c.capture_seq
            )
        ))))
        FROM pairs
        WHERE prior_start >= 1
          AND started > prior_start + {tolerance} AND prior_reset <= {MAX_EPOCH_SECONDS}
          AND prior_reset > MAX(started, effective_at_us / {_US_PER_SECOND}.0) + {tolerance}
          AND resets > started AND resets <= {MAX_EPOCH_SECONDS}
          AND started > :restart_after_us / {_US_PER_SECOND}.0 AND started <= :restart_read_us / {_US_PER_SECOND}.0
          AND started BETWEEN (prior_capture - {probe_us}) / {_US_PER_SECOND}.0
                          AND (effective_at_us + {probe_us}) / {_US_PER_SECOND}.0
    """


_CreditEntries = dict[str, tuple[object, object]]  # id_ref -> (status, expires_at)
_CreditSample = tuple[int | None, _CreditEntries | None]  # (available_count, stored credits; None when not stored)


def _credit_sample(payload: str | None) -> _CreditSample:
    credit: object = json.loads(payload) if payload is not None else None
    if not isinstance(credit, dict):
        return None, None
    body = cast(dict[str, object], credit)
    items = body.get("credits")
    entries: _CreditEntries | None = None
    if isinstance(items, list):
        entries = {}
        for item in cast(list[object], items):
            if isinstance(item, dict) and isinstance(cast(dict[str, object], item).get("id_ref"), str):
                entry = cast(dict[str, object], item)
                entries[cast(str, entry["id_ref"])] = (entry.get("status"), entry.get("expires_at"))
    return available_credit_count(body.get("available_count")), entries


def _redeemed(previous: _CreditEntries | None, current: _CreditEntries | None, at_seconds: float) -> bool:
    """Redemption evidence: a credit stored as `available` earlier is gone or no longer `available` in the later
    reading while its stored expiry was still ahead. A credit that reached its expiry is not a redemption."""
    if previous is None or current is None:
        return False
    for ref, (status, expires_at) in previous.items():
        if status != "available" or current.get(ref, (None, None))[0] == "available":
            continue
        if isinstance(expires_at, (int, float)) and not isinstance(expires_at, bool) and expires_at > at_seconds:
            return True
    return False


def _credit_evidence(rows: list[tuple[int, str | None]], before: int, after: int) -> tuple[int | None, int | None, bool]:
    stored: list[tuple[int, int | None, _CreditEntries | None]] = []
    for at, captures in groupby(rows, key=lambda row: row[0]):
        # Identical captures can repeat. Conflicting readings at the same instant cannot establish a drop.
        parsed = [_credit_sample(payload) for _, payload in captures]
        distinct = [sample for index, sample in enumerate(parsed) if sample not in parsed[:index]]
        count, entries = distinct[0] if len(distinct) == 1 else (None, None)
        stored.append((at, count, entries))
    for (_, previous, before_entries), (at, current, after_entries) in pairwise(stored):
        if (previous is not None and current is not None and current < previous
                and _redeemed(before_entries, after_entries, at / _US_PER_SECOND)):
            return previous, current, True
    samples = [(at, count) for at, count, _ in stored]
    if not samples:
        return None, None, False
    prior_at, prior = min(samples, key=lambda row: abs(row[0] - before))
    next_at, count = min(samples, key=lambda row: abs(row[0] - after))
    tolerance = RESTART_PROBE_ORDER_TOLERANCE_SECONDS * _US_PER_SECOND
    prior_distance, next_distance = abs(prior_at - before), abs(next_at - after)
    if prior_at == next_at:  # one sample cannot establish the count at both sides
        if prior_distance <= next_distance:
            count = None
        else:
            prior = None
    return prior if prior_distance <= tolerance else None, count if next_distance <= tolerance else None, False


def early_restarts_from_sql(peer: str, pool: str, value: str | None) -> list[EarlyRestart]:
    events: list[EarlyRestart] = []
    rows = cast(list[tuple[str, str, int, int, list[tuple[int, str | None]]]], json.loads(value or "[]"))
    for old, new, prior_capture, capture, credits in rows:
        prior, current = json.loads(old), json.loads(new)
        previous_count, count, credit_used = _credit_evidence(credits, prior_capture, capture)
        started = current["window_started_at"]
        if not credit_used and prior.get("remaining_fraction") == 1:
            # A full window tied to the probe time is provisional. The anchor can move when first used or when idle again.
            prior_skew = abs(prior["window_started_at"] - prior_capture / _US_PER_SECOND)
            next_skew = abs(started - capture / _US_PER_SECOND)
            tolerance = RESTART_PROBE_ORDER_TOLERANCE_SECONDS
            if prior_skew <= tolerance or (current.get("remaining_fraction") == 1 and next_skew <= tolerance):
                continue
        events.append({
            "peer": peer, "pool": pool.rsplit(":", 1)[-1], "resource_pool_ref": pool,
            "previous_resets_at": prior["resets_at"], "restarted_at": started, "next_resets_at": current["resets_at"],
            "cause": "credit_used" if credit_used else "unexplained",
            "credit_count_before": previous_count, "credit_count_after": count,
        })
    return latest_early_restarts(events)


def latest_early_restarts(events: Iterable[EarlyRestart]) -> list[EarlyRestart]:
    """Keep the newest event for each resource pool, including pools reported by several peers."""
    def rank(event: EarlyRestart) -> tuple[float, bool]:
        return event["restarted_at"], event["cause"] == "credit_used"

    latest: dict[str, EarlyRestart] = {}
    for event in events:
        pool = event["resource_pool_ref"]
        previous = latest.get(pool)
        if previous is None or rank(event) > rank(previous):
            latest[pool] = event
    return sorted(latest.values(), key=lambda event: (-event["restarted_at"], event["peer"], event["pool"]))


def read_early_restarts(conn: sqlite3.Connection, pools: Iterable[tuple[str, str]], read_us: int) -> list[EarlyRestart]:
    """Read bounded history plus the one preceding capture for each pool in the snapshot."""
    sql = early_restart_sql(":restart_peer", ":restart_pool")
    params = early_restart_params(read_us)
    events: list[EarlyRestart] = []
    for peer, pool in sorted(set(pools)):
        value = conn.execute(sql, {**params, "restart_peer": peer, "restart_pool": pool}).fetchone()[0]
        events.extend(early_restarts_from_sql(peer, pool, value))
    return events  # per reporter until the plan's subject filter has been applied
