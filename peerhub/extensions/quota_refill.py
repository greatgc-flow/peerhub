"""Derive the latest refill from the stored readings of a quota window."""

import json
import sqlite3
from typing import Any

from peerhub.extensions.observation_model import instant_us


def quota_refill_sql(alias: str) -> str:
    """A scalar yielding [observed_at, remaining_fraction] or NULL."""
    current = f"{alias}.payload_json"
    return f"""(CASE WHEN {alias}.kind='quota' AND {alias}.state='MEASURED' AND json_valid({current}) THEN
        CASE WHEN json_type({current}, '$.window_started_at') IN ('integer','real')
               AND json_type({current}, '$.resets_at') IN ('integer','real') THEN (
            WITH candidates AS (
                SELECT s.effective_at_us, s.observed_at,
                       CASE WHEN json_valid(s.payload_json) THEN s.payload_json ELSE '{{}}' END AS p
                FROM observations s
                WHERE s.kind='quota' AND s.subject_ref={alias}.subject_ref AND s.resource_pool_ref IS {alias}.resource_pool_ref
                  AND s.source={alias}.source AND s.state='MEASURED'
                  AND s.effective_at_us BETWEEN json_extract({current}, '$.window_started_at') * 1000000 AND {alias}.effective_at_us
            ), ranked AS (
                SELECT effective_at_us, observed_at, json_extract(p, '$.remaining_fraction') AS remaining,
                       row_number() OVER (
                           PARTITION BY effective_at_us ORDER BY json_extract(p, '$.remaining_fraction'), observed_at
                       ) AS rank
                FROM candidates
                WHERE coalesce(json_extract(p, '$.account_scope'), '')=coalesce(json_extract({current}, '$.account_scope'), '')
                  AND json_type(p, '$.resets_at') IN ('integer','real')
                  AND abs(json_extract(p, '$.resets_at') - json_extract({current}, '$.resets_at')) <= 60
                  AND json_type(p, '$.remaining_fraction') IN ('integer','real')
                  AND json_extract(p, '$.remaining_fraction') BETWEEN 0 AND 1
            ), changes AS (
                SELECT *, remaining - lag(remaining) OVER (ORDER BY effective_at_us) AS rise FROM ranked WHERE rank=1
            )
            SELECT json_array(observed_at, remaining) FROM changes
            WHERE round(rise, 9) > 0.03 ORDER BY effective_at_us DESC LIMIT 1
        ) END END)"""


def quota_refill_payload(payload: dict[str, Any], column: str | None) -> dict[str, Any]:
    """Replace any stored baseline with the read-time result."""
    result = dict(payload)
    result.pop("pace_since", None)
    if column is not None:
        observed_at, remaining = json.loads(column)
        result["pace_since"] = {"at": instant_us(observed_at) / 1_000_000, "remaining_fraction": remaining}
    return result


def quota_payload_at_capture(conn: sqlite3.Connection, capture_seq: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Load a stored quota reading's refill on the caller's read connection."""
    row = conn.execute(f"SELECT {quota_refill_sql('o')} FROM observations o WHERE capture_seq=?",
                       (capture_seq,)).fetchone()
    return quota_refill_payload(payload, row[0])
