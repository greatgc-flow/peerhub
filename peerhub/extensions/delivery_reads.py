"""Read-only queries for delivery invocations and their process evidence."""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from itertools import islice
from pathlib import Path
from statistics import median
from typing import Any, Callable, cast

from peerhub.core.peer_kinds import TASK_CLASSES

_MAX_CLASS_SAMPLES = 100


# These reads are correlated to the selected delivery. Each invocation commits
# its marker and caller snapshot together. Older stores have separate caller
# evidence and unnumbered starts, which are bounded by the marker's sequence.
LATEST_INVOCATION = (
    "LEFT JOIN bridge_invocations i ON i.delivery_id=d.delivery_id AND i.invocation_no=("
    "SELECT MAX(n.invocation_no) FROM bridge_invocations n WHERE n.delivery_id=d.delivery_id) "
)


def invocation_marker_join(delivery: str) -> str:
    return (
        "LEFT JOIN bridge_evidence m ON m.seq=(SELECT e.seq FROM bridge_evidence e "
        f"WHERE e.delivery_id={delivery} AND e.kind='about_to_invoke' ORDER BY e.seq DESC LIMIT 1) "
    )


def invocation_caller_field(delivery: str) -> str:
    return (
        "CASE WHEN json_type(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.caller') IS NOT NULL "
        "THEN json_extract(m.detail,'$.caller') ELSE "
        f"(SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id={delivery} AND e.kind='caller' "
        "AND (m.seq IS NULL OR e.seq<m.seq) ORDER BY e.seq DESC LIMIT 1) END AS caller_detail"
    )


def invocation_process_fields(delivery: str) -> str:
    return invocation_caller_field(delivery) + (
        f",(SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id={delivery} AND e.kind IN ('started','launch_reserved') "
        "AND (m.seq IS NULL OR e.seq>m.seq) AND ("
        "json_type(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.invocation_no') IS NULL OR "
        "json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.invocation_no')="
        "json_extract(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.invocation_no')) "
        "ORDER BY (json_type(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.deadline_monotonic') IN ('integer','real')) DESC,"
        "(json_type(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.provider_pid')='integer') DESC,"
        "e.seq DESC LIMIT 1) AS provider_detail "
    )


def running_workspace_generation(db: str | Path) -> str | None:
    """Claims from another generation are stale. Legacy stores have no generation file."""
    generation_file = Path(db).parent / "workspace.generation"
    try:
        return generation_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _running_deliveries_sql(*, invoked: bool, indexed: bool, started_only: bool) -> str:
    # Drive from live claims and skip settled history inside a live scope.
    # Older stores can read without the invocation table or partial index.
    generation = "COALESCE(i.claim_generation,d.claim_generation)" if invoked else "d.claim_generation"
    index_hint = " INDEXED BY idx_bd_running_scope" if indexed else ""
    started = "AND d.certainty='STARTED' " if started_only else ""
    return (
        "SELECT d.delivery_id,d.peer_id,d.stream_id,d.certainty,c.expires_at,r.idempotency_key,r.metadata_json,"
        "(SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id AND e.kind='session_call' "
        "AND e.certainty='STARTED' ORDER BY e.seq DESC LIMIT 1) AS start_detail,"
        + invocation_process_fields("d.delivery_id")
        + f"FROM bridge_claims c CROSS JOIN bridge_deliveries d{index_hint} ON d.stream_id=c.stream_id AND d.peer_id=c.peer_id "
        + (LATEST_INVOCATION if invoked else "")
        + invocation_marker_join("d.delivery_id")
        + "LEFT JOIN records r ON r.record_id=d.record_id "
        f"WHERE {generation}=c.generation AND c.expires_at>? AND (? IS NULL OR c.workspace_generation=?) AND d.acked=0 "
        "AND (? IS NULL OR c.peer_id=?) AND (? IS NULL OR c.stream_id=?) AND d.certainty IN ('NOT_STARTED','STARTED') "
        f"{started}ORDER BY d.seq,d.delivery_id LIMIT ?"
    )


def running_delivery_rows(conn: sqlite3.Connection, *, read_at: float, limit: int | None,
                          workspace_generation: str | None, peer: str | None, stream: str | None = None,
                          started_only: bool = False,
                          accept: Callable[[sqlite3.Row], bool] | None = None) -> list[sqlite3.Row]:
    """Read lease-active rows in the caller's snapshot, with one extra match to detect truncation."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"bridge_claims", "bridge_deliveries", "bridge_evidence"} <= tables:
        return []
    indexed = conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_bd_running_scope' AND type='index'").fetchone() is not None
    cap = None if limit is None else limit + 1
    rows = conn.execute(
        _running_deliveries_sql(invoked="bridge_invocations" in tables, indexed=indexed, started_only=started_only),
        (read_at, workspace_generation, workspace_generation, peer, peer, stream, stream,
         -1 if accept is not None or cap is None else cap),
    )
    if accept is None:
        return rows.fetchall()
    with closing(rows):
        return list(islice(filter(accept, rows), cap))


def running_progress_evidence(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    """Copy delivery-specific output evidence and sample recent measured terminal times per task class."""
    class_samples: dict[str, tuple[int, float | None]] = {}
    for row in rows:
        if row["certainty"] != "STARTED":
            continue
        try:
            raw: object = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            raw = None
        meta = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
        task_class = meta.get("task_class")
        if not isinstance(task_class, str) or task_class not in TASK_CLASSES:
            task_class = None
        if task_class is not None and task_class not in class_samples:
            sample = [ns / 1e9 for (ns,) in conn.execute(
                "WITH timings AS (SELECT e.seq, json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,"
                "'$.peerhub_timing.elapsed_ns') AS elapsed_ns "
                "FROM bridge_evidence e JOIN bridge_deliveries d USING(delivery_id) JOIN records r USING(record_id) "
                "WHERE e.kind='terminal' AND e.certainty='TERMINAL' "
                "AND d.certainty='TERMINAL' AND d.acked=1 "
                "AND json_extract(CASE WHEN json_valid(r.metadata_json) THEN r.metadata_json END,'$.task_class')=?) "
                "SELECT elapsed_ns FROM timings WHERE typeof(elapsed_ns)='integer' AND elapsed_ns>=0 "
                "ORDER BY seq DESC LIMIT ?", (task_class, _MAX_CLASS_SAMPLES)
            )]
            class_samples[task_class] = (len(sample), median(sample) if sample else None)
        count, middle = class_samples.get(task_class, (None, None)) if task_class is not None else (None, None)
        activity = conn.execute(
            "SELECT json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.observed_at_s') "
            "FROM bridge_evidence WHERE delivery_id=? AND kind='output' AND certainty='STARTED' "
            "AND json_type(CASE WHEN json_valid(detail) THEN detail END,'$.observed_at_s') IN ('integer','real') "
            "AND seq>COALESCE((SELECT MAX(seq) FROM bridge_evidence WHERE delivery_id=? AND kind='about_to_invoke'),0) "
            "ORDER BY seq DESC LIMIT 1", (row["delivery_id"], row["delivery_id"])
        ).fetchone()
        observed_at: int | float | None = activity[0] if activity else None
        row["progress"] = {
            "task_class": task_class, "sample_count": count, "median_elapsed_s": middle,
            "last_provider_activity_at": float(observed_at) if observed_at is not None and math.isfinite(observed_at) else None,
        }
        row["progress_workspace"] = meta.get("ask_workspace")
        row["progress_head"] = meta.get("ask_workspace_head")
