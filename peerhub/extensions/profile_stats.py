"""Read stored ask telemetry and benchmark measurements for profile inspection."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
from typing import Any, Iterable, Mapping, cast

from peerhub.core.connection import create_connection
from peerhub.core.models import utc_now_iso
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.store import storage_errors
from peerhub.core.text import strip_terminal_controls
from peerhub.extensions.adapters.common import (
    cached_cli_version, executable_fingerprint, launch_environment, limit_reason, read_cached_cli_version, run_version_probe,
)
from peerhub.extensions.adapters.profiles import (
    known_model_pools, local_profile_verifications, packaged_defaults_meta, profile_binding_digest,
)
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.ask_budgets import ASK_PROMPT, ASK_RECORD, ask_delivery_tokens, install_ask_metrics
from peerhub.extensions.quota_probes import real_command, resolve_sys_dir, run_text_probe
from peerhub.extensions.runtime_contract import has_complete_reply, reply_verification
from peerhub._reply_completeness import linked_reply_proof_sql
from peerhub.extensions.schema_guard import refuse_future_schema
from peerhub.extensions.session_receipts import json_object, valid_tick


OUTCOMES = ("accepted", "rejected", "retried")
RELIABILITY_WINDOW_HOURS = 24  # the window of the usable-reply line in the monitor and diag --plan
TOKEN_METRICS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "prompt_tokens")
METRICS = ("wall_seconds", *TOKEN_METRICS, "cache_read_pct", "pool_delta_pp", "model", "effort", "mode")


class AskNotFoundError(ValueError):
    code = "ask_not_found"


def mark_outcome(db: str, ask_id: str, outcome: str) -> None:
    path = Path(db)
    if not path.is_file():
        raise AskNotFoundError(f"ask {ask_id!r} was not found in the selected store")
    refuse_future_schema(path)
    with storage_errors(), closing(create_connection(path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if (not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone()
                or not conn.execute(f"SELECT 1 FROM records r WHERE r.record_id=? AND {ASK_RECORD}", (ask_id,)).fetchone()):
            raise AskNotFoundError(f"ask {ask_id!r} was not found in the selected store")
        install_ask_metrics(conn)
        conn.execute("INSERT INTO bridge_ask_outcomes(record_id,outcome,marked_at) VALUES (?,?,?)",
                     (ask_id, outcome, utc_now_iso()))


def _binding(raw: object) -> tuple[str | None, str | None, str | None] | None:
    parts = raw.split("#", 1)[0].split("/") if isinstance(raw, str) else []
    if len(parts) not in (2, 3) or not all(part.strip() for part in parts):
        return None
    profile, model, effort = parts if len(parts) == 3 else [None, *parts]
    return profile, model if model != "default" else None, effort if effort != "default" else None


def _ask_rows(conn: sqlite3.Connection, ask_id: str | None, since: str | None = None, *,
              task_class: str | None = None, include_launch_options: bool = False) -> Iterable[sqlite3.Row]:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "records" not in tables:
        return
    columns = {r[1] for r in conn.execute("PRAGMA table_info(bridge_deliveries)")}
    joins: list[str] = []
    peer = ("CASE WHEN typeof(r.targets_json)='text' AND json_valid(r.targets_json) THEN "
            "CASE WHEN json_array_length(r.targets_json)=1 AND json_type(r.targets_json,'$[0]')='text' "
            "THEN json_extract(r.targets_json,'$[0]') END END")
    fields = ["r.record_id", "r.created_at", "r.peer", "r.metadata_json AS metadata"]
    if columns:
        joins.append("LEFT JOIN bridge_deliveries d ON d.delivery_id=(SELECT delivery_id FROM bridge_deliveries "
                     "WHERE record_id=r.record_id AND peer_id=r.peer ORDER BY attempt DESC LIMIT 1)")
    fields.append("d.delivery_id AS delivery_id" if "session_handle" in columns else "NULL AS delivery_id")
    fields.append("d.session_snapshot_json AS session" if "session_snapshot_json" in columns else "NULL AS session")
    fields.append("d.terminal_at AS terminal_at" if columns else "NULL AS terminal_at")
    fields.append("d.result_json AS result" if "result_json" in columns else "NULL AS result")
    record_columns = {r[1] for r in conn.execute("PRAGMA table_info(records)")}
    if ({"result_json", "response_record_id", "execution_id", "stream_id", "certainty"} <= columns
            and {"body_json", "reply_to", "author_peer_id", "kind", "stream_id"} <= record_columns
            and "bridge_evidence" in tables):
        joins.append("LEFT JOIN records rr ON rr.record_id=d.response_record_id")
        fields.append(f"{linked_reply_proof_sql('d', 'rr')} AS materialized_reply")
        fields.extend(("rr.metadata_json AS linked_metadata", "rr.body_json AS linked_body"))
    else:
        fields.extend(("'incomplete' AS materialized_reply", "NULL AS linked_metadata", "NULL AS linked_body"))
    # a delivery without a terminal result is still running only while its claim lease is live (epoch seconds)
    claim_columns = {r[1] for r in conn.execute("PRAGMA table_info(bridge_claims)")}
    fields.append("EXISTS(SELECT 1 FROM bridge_claims c WHERE c.stream_id=d.stream_id AND c.peer_id=d.peer_id "
                  "AND c.generation=d.claim_generation AND c.expires_at > (julianday('now') - 2440587.5) * 86400.0) AS live"
                  if {"stream_id", "peer_id", "generation", "expires_at"} <= claim_columns
                  and {"claim_generation", "stream_id", "peer_id"} <= columns else "0 AS live")
    # a prompt not yet claimed into a delivery is still open while a live claim holds its stream for the peer
    fields.append("EXISTS(SELECT 1 FROM bridge_claims c WHERE c.stream_id=r.stream_id "
                  "AND c.peer_id=r.peer "
                  "AND c.expires_at > (julianday('now') - 2440587.5) * 86400.0) AS stream_live"
                  if {"stream_id", "peer_id", "expires_at"} <= claim_columns else "0 AS stream_live")
    has_evidence = bool(columns) and "bridge_evidence" in tables
    if has_evidence:
        joins.append("LEFT JOIN bridge_evidence u ON u.seq=(SELECT seq FROM bridge_evidence WHERE delivery_id=d.delivery_id "
                     "AND kind='session_telemetry' ORDER BY seq DESC LIMIT 1)")
        joins.append("LEFT JOIN bridge_evidence t ON t.seq=(SELECT seq FROM bridge_evidence WHERE delivery_id=d.delivery_id "
                     "AND kind='terminal' AND certainty='TERMINAL' ORDER BY seq LIMIT 1)")
        fields.extend(("u.detail AS telemetry", "t.detail AS terminal"))
        # the evidence a not-usable reply's cause is read from (reply_cause); NULL for a usable or open reply's cost
        fields.extend(f"(SELECT detail FROM bridge_evidence WHERE delivery_id=d.delivery_id AND kind='{kind}' "
                      f"ORDER BY seq DESC LIMIT 1) AS ev_{kind}" for kind in _CAUSE_EVIDENCE)
    else:
        fields.extend(("NULL AS telemetry", "NULL AS terminal", *(f"NULL AS ev_{kind}" for kind in _CAUSE_EVIDENCE)))
    if include_launch_options:
        options = ("(SELECT detail FROM bridge_evidence WHERE delivery_id=d.delivery_id "
                   "AND kind='execution_metadata' ORDER BY seq DESC LIMIT 1)" if has_evidence else "NULL")
        fields.append(f"{options} AS execution_metadata")
    fields.append("d.certainty AS certainty" if "certainty" in columns else "NULL AS certainty")
    if "bridge_ask_pool_deltas" in tables and columns:
        joins.append("LEFT JOIN bridge_ask_pool_deltas p ON p.delivery_id=d.delivery_id")
        fields.extend(("p.delta_pp AS pool_delta_pp", "p.pool_id AS pool_id"))
    else:
        fields.extend(("NULL AS pool_delta_pp", "NULL AS pool_id"))
    outcome = ("(SELECT outcome FROM bridge_ask_outcomes WHERE record_id=r.record_id ORDER BY seq DESC LIMIT 1)"
               if "bridge_ask_outcomes" in tables else "NULL")
    fields.append(f"COALESCE({outcome},'unknown') AS outcome")
    where, params = ASK_PROMPT, []
    if ask_id is not None:
        where, params = f"{where} AND r.record_id=?", [ask_id]
    if since is not None:  # ISO-8601 UTC, the format records.created_at uses
        where, params = f"{where} AND r.created_at >= ?", [*params, since]
    if task_class is not None:  # in SQL, so the evidence of other classes is never read
        metadata = "CASE WHEN json_valid(r.metadata_json) THEN r.metadata_json END"
        where, params = f"{where} AND json_extract({metadata},'$.task_class')=?", [*params, task_class]
    yield from conn.execute(
        "WITH asks AS MATERIALIZED ("
        f"SELECT r.record_id,r.created_at,r.stream_id,r.metadata_json,{peer} AS peer FROM records r WHERE {where}) "
        f"SELECT {', '.join(fields)} FROM asks r {' '.join(joins)}", params)


def _timestamp(value: object) -> datetime | None:
    try:
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value)
            return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
        if type(value) in (float, int):
            return datetime.fromtimestamp(cast(float, value), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


_CAUSE_EVIDENCE = ("refusal_detected", "prespawn_failure", "request_superseded", "runtime_error", "runtime_timeout",
                   "processes_dead")
REFUSED_CAUSES = ("no_delivery", "prespawn", "quota", "limit", "cancelled")  # no reply was spent
FAILED_CAUSES = ("denied", "empty", "error", "incomplete", "unverified", "quota", "config", "provider", "timeout", "process_lost", "no_result")
_LIMIT_CAUSES = {"quota_exhausted": "quota", "usage_limit": "quota", "invalid_model": "config", "auth_failure": "config"}


def reply_cause(row: sqlite3.Row | Mapping[str, Any], *,
                objects: Mapping[str, dict[str, Any]] | None = None) -> tuple[str, str | None]:
    """(state, cause) of one ask from stored evidence, derived when read so old rows classify too (R-reply-cause).

    state is `usable`, `open`, `refused` (no peer spend: no delivery, a prespawn failure, a provider refusal before
    work) or `failed`; cause is None for usable and open, else one of REFUSED_CAUSES or FAILED_CAUSES, first match wins.
    A runtime error outranks `processes_dead`, which the reaper adds later to the same delivery."""
    def read(field: str) -> dict[str, Any]:
        return objects[field] if objects is not None else json_object(row[field])

    stored = read("result") if objects is not None or isinstance(row["result"], str) else {}
    if stored.get("reason") in ("truncated", "incomplete") and stored.get("error") is not None:
        # #1226: an ag turn a provider limit ended after tool steps
        return "failed", "quota" if _LIMIT_CAUSES.get(str(stored.get("refusal_reason"))) == "quota" else "incomplete"
    state = _reply_state(row["terminal_at"], stored, row["live"])
    if state == "usable":
        proof = dict(row).get("materialized_reply")
        if proof != "complete":
            return "failed", "unverified" if proof == "unverified" else "incomplete"
    if state != "failed":
        return state, None
    if row["delivery_id"] is None:
        return ("open", None) if row["stream_live"] else ("refused", "no_delivery")
    if row["certainty"] == "NOT_STARTED" and read("result").get("disposition") == "cancelled":
        return "refused", "cancelled"
    if row["ev_refusal_detected"] is not None:
        reason = read("ev_refusal_detected").get("reason")
        return "refused", "quota" if _LIMIT_CAUSES.get(str(reason)) == "quota" else "limit"
    if row["certainty"] == "NOT_STARTED" and (row["ev_prespawn_failure"] is not None
                                              or row["ev_request_superseded"] is not None):  # #1308: closed, never started
        return "refused", "prespawn"
    if row["terminal_at"] is not None:
        reply = stored.get("response")
        verification = reply_verification(stored)
        if not (isinstance(reply, str) and reply.strip()):
            denied = read("terminal").get("denied_actions") or stored.get("denied_actions")
            return "failed", ("denied" if denied else "error" if stored.get("error") is not None
                              else "incomplete" if verification == "incomplete" else "empty")
        if stored.get("error") is None and verification != "complete":
            return "failed", verification
        return "failed", "error"
    if row["ev_runtime_error"] is not None:
        detail = read("ev_runtime_error")
        if detail.get("provider_limit"):
            return "failed", "quota"
        reason = limit_reason(str(detail.get("error") or ""))
        if "provider_limit" in detail and reason in ("quota_exhausted", "usage_limit"):
            reason = None
        return "failed", _LIMIT_CAUSES.get(reason or "", "provider")
    if row["ev_runtime_timeout"] is not None:
        return "failed", "timeout"
    if row["ev_processes_dead"] is not None:
        return "failed", "process_lost"
    return "failed", "no_result"  # started, no result and no claim: the caller or its process ended unrecorded


def reply_state(terminal_at: object, result: object, live: object = False) -> str:
    """`usable` for a terminal non-empty reply without an error; `open` while a delivery without a result still holds a
    live claim; otherwise `failed` (an error, an empty reply, or an ask that ended without a result: timeout, refusal)."""
    stored = json_object(result) if terminal_at is not None and isinstance(result, str) else {}
    return _reply_state(terminal_at, stored, live)


def _reply_state(terminal_at: object, stored: Mapping[str, Any], live: object) -> str:
    if terminal_at is None:
        return "open" if live else "failed"
    reply = stored.get("response")
    return "usable" if isinstance(reply, str) and reply.strip() and stored.get("error") is None and has_complete_reply(stored) else "failed"


def cache_share(read: int | None, prompt: int | None) -> float | None:
    return 100 * read / prompt if read is not None and prompt and 0 <= read <= prompt else None


def _read_ask_measurement(conn: sqlite3.Connection, row: sqlite3.Row, *,
                          include_launch_options: bool) -> dict[str, Any]:
    partial = False

    def read_json[T](raw: object, shape: type[T]) -> T | None:
        nonlocal partial
        if isinstance(raw, str):
            try:
                value: object = json.loads(raw)
            except (ValueError, RecursionError):
                pass
            else:
                if isinstance(value, shape):
                    return value
        partial |= raw is not None
        return None

    def read_object(raw: object) -> dict[str, Any]:
        return cast(dict[str, Any] | None, read_json(raw, dict)) or {}

    metadata = read_object(row["metadata"])
    binding = _binding(metadata.get("binding"))
    profile, model, effort = binding if binding is not None else (None, None, None)
    runtime_kind: object = metadata.get("runtime_kind")
    peer: str | None = row["peer"]
    omitted = binding is None or not (isinstance(runtime_kind, str) and runtime_kind.strip() and peer and peer.strip())
    if omitted:
        profile = None

    # Absent evidence is normal. A stored value of the wrong shape makes the ask partial.
    evidence_fields = ["session", "telemetry", "terminal", "result", *(f"ev_{kind}" for kind in _CAUSE_EVIDENCE)]
    if include_launch_options:
        evidence_fields.append("execution_metadata")
    objects = {field: read_object(row[field]) for field in evidence_fields}
    read_object(row["linked_metadata"])
    read_json(row["linked_body"], str)
    terminal = objects["terminal"]
    timing: object = terminal.get("peerhub_timing", {})
    elapsed = cast(dict[str, object], timing).get("elapsed_ns") if isinstance(timing, dict) else None
    wall_seconds = elapsed / 1e9 if valid_tick(elapsed) else None
    partial |= not isinstance(timing, dict) or (elapsed is not None and wall_seconds is None)

    session = objects["session"]
    raw_mode: object = session.get("mode")
    mode = raw_mode if isinstance(raw_mode, str) else None
    raw_class: object = metadata.get("task_class")
    task_class = raw_class if isinstance(raw_class, str) else None
    delta = row["pool_delta_pp"]
    valid_delta = type(delta) in (int, float) and 0 <= delta <= 100
    partial |= ((raw_mode is not None and mode is None)
                or (raw_class is not None and task_class is None)
                or (delta is not None and not valid_delta))

    evidence: dict[str, tuple[str, ...] | None] = {}
    if include_launch_options:
        execution = objects["execution_metadata"]
        raw_names: object = execution.get("launch_options")
        names = cast(list[object], raw_names) if isinstance(raw_names, list) else None
        options = (tuple(cast(list[str], names))
                   if names is not None and all(isinstance(name, str) for name in names) else None)
        evidence["launch_options"] = options
        partial |= "launch_options" in execution and options is None

    telemetry = objects["telemetry"]
    tokens = ask_delivery_tokens(conn, row["delivery_id"], telemetry, read_object=read_object)
    stamp = _timestamp(row["terminal_at"]) or _timestamp(telemetry.get("observed_at")) or _timestamp(row["created_at"])
    reply, cause = reply_cause(row, objects=objects)
    return dict(ask_id=row["record_id"], peer=peer, profile=profile, model=model, effort=effort,
                mode=mode, wall_seconds=wall_seconds,
                **tokens, cache_read_pct=cache_share(tokens["cache_read_tokens"], tokens["prompt_tokens"]),
                pool_delta_pp=delta if valid_delta else None, pool_id=row["pool_id"], outcome=row["outcome"],
                measured_at=stamp, task_class=task_class,
                reply=reply, cause=cause, omitted=omitted, partial=partial, **evidence)


def ask_measurements(db: str, ask_id: str | None = None, *, since: str | None = None, task_class: str | None = None,
                     include_launch_options: bool = False) -> Iterable[dict[str, Any]]:
    path = Path(db)
    if not path.is_file() or not path.stat().st_size:
        return
    refuse_future_schema(path)
    with storage_errors(), closing(create_connection(path, readonly=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")  # schema discovery and evidence reads share one snapshot
        for row in _ask_rows(conn, ask_id, since, task_class=task_class, include_launch_options=include_launch_options):
            yield _read_ask_measurement(conn, row, include_launch_options=include_launch_options)


def aggregate_profile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    observed = {metric: [r[metric] for r in rows if r.get(metric) is not None] for metric in METRICS}
    outcome_counts = Counter(row["outcome"] for row in rows)
    accepted = outcome_counts["accepted"]
    cache_rows = [r for r in rows if r.get("cache_read_pct") is not None]
    deltas = observed["pool_delta_pp"]
    tokens_measured = sum(row.get("input_tokens") is not None and row.get("output_tokens") is not None for row in rows)
    # the signal needs no mark: a usable reply counts unless the lead marked it rejected or retried
    usable = [r for r in rows if r.get("reply") == "usable" and r.get("outcome") not in ("rejected", "retried")]
    open_count = sum(r.get("reply") == "open" for r in rows)
    refused = [r for r in rows if r.get("reply") == "refused"]
    unverified = sum(r.get("reply") == "failed" and r.get("cause") == "unverified" for r in rows)
    finished = len(rows) - open_count - len(refused)  # includes unverified; refused spent no reply (R-reply-cause)
    kept = {id(r) for r in usable}
    failed_causes = Counter(r.get("cause") or "marked" for r in rows if r.get("reply") in ("usable", "failed")
                            and r.get("cause") != "unverified"
                            and id(r) not in kept)  # `marked`: a usable reply the lead marked rejected or retried
    usable_deltas = [r["pool_delta_pp"] for r in rows if r.get("reply") in ("usable", "failed")
                     and r.get("pool_delta_pp") is not None]
    return {
        "n": len(rows),
        "coverage_pct": {metric: 100 * len(values) / len(rows) if rows else None for metric, values in observed.items()},
        "token_coverage_pct": 100 * tokens_measured / len(rows) if rows else None,
        "p50_wall_seconds": median(observed["wall_seconds"]) if observed["wall_seconds"] else None,
        "cache_read_pct": cache_share(sum(r["cache_read_tokens"] for r in cache_rows), sum(r["prompt_tokens"] for r in cache_rows)),
        "tokens_per_ask": {m: sum(observed[m]) / len(observed[m]) if observed[m] else None for m in TOKEN_METRICS},
        "pool_pct_per_accepted_answer": sum(deltas) / accepted if accepted and deltas else None,
        "outcomes": {outcome: outcome_counts[outcome] for outcome in ("unknown", *OUTCOMES)},
        "replies": {"usable": len(usable), "failed": finished - len(usable) - unverified,
                    "open": open_count, "refused": len(refused), "unverified": unverified},
        "failed_causes": dict(failed_causes.most_common()),
        "refused_causes": dict(Counter(str(r.get("cause")) for r in refused).most_common()),
        "usable_pct": 100 * len(usable) / finished if finished else None,
        "pool_pct_per_usable_answer": sum(usable_deltas) / len(usable) if usable and usable_deltas else None,
    }


def _token_window(rows: list[dict[str, Any]], cache_read_pct: float | None) -> dict[str, Any]:
    totals = {}
    for key in ("input_tokens", "output_tokens", "cache_write_tokens"):
        values = [value for row in rows if (value := row.get(key)) is not None]
        totals[key] = sum(values) if values else None
    model_rows = [row for row in rows if row.get("model")]
    earliest = datetime.min.replace(tzinfo=timezone.utc)
    latest = max(model_rows, key=lambda row: (row.get("measured_at") or earliest, row["model"]), default=None)
    cache_reads = [value for row in rows if (value := row.get("cache_read_tokens")) is not None]
    fresh = [row for row in rows if row.get("mode") == "fresh"]
    fresh_inputs = [value for row in fresh if (value := row.get("prompt_tokens")) is not None]
    return {**totals, "model": latest["model"] if latest is not None else None, "cache_read_pct": cache_read_pct,
            "cache_hits": sum(value > 0 for value in cache_reads) if cache_reads else None,
            "asks": len(rows), "uses": round(len(rows) / len(fresh)) if fresh else None,
            "fresh_in": median(fresh_inputs) if fresh_inputs else None}


def usable_by_profile(db: str, *, now: datetime | None = None,
                      hours: float = RELIABILITY_WINDOW_HOURS) -> list[dict[str, Any]]:
    """Per profile with asks in the window: usable and failed replies (profile stats definitions) and input per usable
    reply, plus the token strip's window facts. Reads only the window's asks."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cohorts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ask_measurements(db, since=since):
        if row["profile"] is not None:
            cohorts[row["profile"]].append(row)
    result: list[dict[str, Any]] = []
    for profile, rows in cohorts.items():
        summary = aggregate_profile(rows)
        replies = summary["replies"]
        finished = replies["usable"] + replies["failed"] + replies["unverified"]
        measured = [r["input_tokens"] for r in rows if (r.get("reply") in ("usable", "failed")
                    or r.get("cause") == "unverified") and r.get("input_tokens") is not None]
        # the input of every finished ask (failures cost too) per usable reply; an ask without telemetry counts at the
        # measured mean instead of zero, so missing telemetry cannot understate the cost
        cost = sum(measured) / len(measured) * finished / replies["usable"] if replies["usable"] and measured else None
        result.append(dict(profile=profile, n=finished, **replies, usable_pct=summary["usable_pct"],
                           input_per_usable=cost, failed_causes=summary["failed_causes"],
                           tokens=_token_window(rows, summary["cache_read_pct"])))
    return sorted(result, key=lambda item: (-item["n"], item["profile"]))


def _benchmarks(workspace: Path) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    suite = workspace / "docs" / "benchmarks" / "suite-v1"
    for path in sorted(suite.glob("results*.jsonl")):
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    row = json_object(line)
                except ValueError:
                    continue  # a runner may still be appending the final line
                profile, stamp = row.get("profile"), _timestamp(row.get("finished_at"))
                if isinstance(profile, str) and stamp is not None and (profile not in latest or stamp >= latest[profile]["measured_at"]):
                    latest[profile] = dict(row, measured_at=stamp)
    return latest


def _configured_binding(profile: Mapping[str, Any]) -> tuple[str | None, str | None]:
    fields = profile["fields"]
    return fields["model"]["value"], fields["effort"]["value"]


def _is_measured(row: Mapping[str, Any]) -> bool:
    return row["measured_at"] is not None and any(row[key] is not None for key in ("wall_seconds", "pool_delta_pp", *TOKEN_METRICS))


def _stamp(stamp: datetime) -> str:
    return stamp.isoformat().replace("+00:00", "Z")


@dataclass
class ProfileStatsReadIssues:
    omitted_asks: int = 0
    partial_asks: int = 0


def read_profile_stats(db: str, workspace: Path, profiles: list[dict[str, Any]],
                       task_class: str | None = None, *, since: str | None = None,
                       include_launch_options: bool = False,
                       read_issues: ProfileStatsReadIssues | None = None) -> list[dict[str, Any]]:
    """Aggregate asks by profile, with optional recorded-time and task-class filters."""
    cohorts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    profile_names = {profile["profile"] for profile in profiles}
    for row in ask_measurements(db, since=since, task_class=task_class,
                                include_launch_options=include_launch_options or read_issues is not None):
        if row.get("omitted"):
            if read_issues is not None:
                read_issues.omitted_asks += 1
            continue
        if row["profile"] not in profile_names:
            continue
        cohorts[row["profile"]].append(row)
        if read_issues is not None and row.get("partial"):
            read_issues.partial_asks += 1
    benchmarks = _benchmarks(workspace)
    result: list[dict[str, Any]] = []
    for profile in profiles:
        name = profile["profile"]
        rows = cohorts[name]
        benchmark = benchmarks.get(name)
        measurements = [r for r in rows if _is_measured(r)]
        if benchmark is not None and "model" in benchmark and "effort" in benchmark:
            measurements.append(benchmark)
        latest = max(measurements, key=lambda r: (r["measured_at"], r.get("ask_id", "")), default=None)
        model, effort = _configured_binding(profile)
        stale = latest is not None and (latest.get("model"), latest.get("effort")) != (model, effort)
        measurement = profile["fields"]["measurement"]["value"]
        if measurement == "unmeasured" and any((r.get("model"), r.get("effort")) == (model, effort) for r in measurements):
            measurement = "measured"
        summary = dict(profile=name, model=model, effort=effort, **aggregate_profile(rows),
                       last_benchmark_run=_stamp(benchmark["measured_at"]) if benchmark else None,
                       last_measured_at=_stamp(latest["measured_at"]) if latest else None,
                       stale=stale, measurement=measurement)
        if include_launch_options:
            groups: dict[tuple[str, ...] | None, list[dict[str, Any]]] = defaultdict(list)
            for row in rows:
                groups[row.get("launch_options")].append(row)
            summary["launch_option_cohorts"] = [
                dict(launch_options=options, **aggregate_profile(groups[options]))
                for options in sorted(groups, key=lambda names: (names is None, names or ()))
            ]
        result.append(summary)
    return result


CATALOG_TIMEOUT_SECONDS = 30
VERSION_TIMEOUT_SECONDS = 5
catalog_failures: dict[str, str] = {}  # compatibility for direct installed_models callers


def _installed_catalog(provider: str, workspace: Path) -> tuple[dict[str, frozenset[str] | None], str | None]:
    spec = SPECS[provider]
    if not spec.catalog_args:
        return {}, "no catalog command"
    try:
        command = real_command(provider, resolve_sys_dir())
        if command is None:
            return {}, "CLI not found"
        # #1201: a Windows job ends the catalog's tree too, so agy's background updater dies with `agy models`.
        result = run_text_probe([*command, *spec.launch_prefix(workspace), *spec.catalog_args], cwd=workspace,
                                stdin=subprocess.DEVNULL, timeout=CATALOG_TIMEOUT_SECONDS, encoding="utf-8",
                                errors="replace", env=launch_environment(spec, os.environ), cancellation=None)
        stdout, stderr = strip_terminal_controls(result.stdout or ""), strip_terminal_controls(result.stderr or "")
        models = spec.parse_model_catalog(stdout, stderr)
        if result.returncode:
            return {}, f"exit {result.returncode}" + ("" if models else ", no model rows")
        return (models, None) if models else ({}, "no model rows")
    except subprocess.TimeoutExpired:
        return {}, f"no answer in {CATALOG_TIMEOUT_SECONDS}s"
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        return {}, type(exc).__name__


def installed_models(provider: str, workspace: Path) -> set[str] | None:
    """The selectable model ids, or None when the installed CLI cannot list them."""
    catalog_failures.pop(provider, None)
    models, failure = _installed_catalog(provider, workspace)
    if failure is not None:
        catalog_failures[provider] = failure
    return set(models) or None


def _installed_version(provider: str, workspace: Path) -> tuple[str | None, str | None]:
    try:
        command = real_command(provider, resolve_sys_dir())
        if command is None:
            return None, "CLI not found"
        spec = SPECS[provider]
        env = launch_environment(spec, os.environ)
        result = read_cached_cli_version(command, env) or cached_cli_version(
            command, env, lambda: run_version_probe([*command, *spec.launch_prefix(workspace)], env=env, cwd=str(workspace),
                                                     timeout_s=VERSION_TIMEOUT_SECONDS, max_bytes=4096),
            wait_s=VERSION_TIMEOUT_SECONDS)
        if result.failure is not None:
            return None, result.failure
        return result.version, None if result.version is not None else "no version reported"
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        return None, type(exc).__name__


def fallback_findings(profiles: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, str]]:
    """Check a named fallback against effective profiles on the same peer and different pools."""
    pools: dict[str, set[str]] = {p["profile"]: set(p["fields"]["pools"]["value"] or ()) for p in profiles}
    invalid: dict[str, str] = {}
    warnings: dict[str, str] = {}
    for profile in profiles:
        name = profile["profile"]
        peer = name.partition(".")[0]
        spec = SPECS.get(peer)
        if spec is None or not pools[name] & spec.optional_profile_pools:
            continue
        candidates = [candidate for candidate, other_pools in pools.items()
                      if candidate.partition(".")[0] == peer and other_pools
                      and not other_pools & (pools[name] | spec.optional_profile_pools)]
        card: dict[str, Any] = profile["card"] or {}
        fallback = card["fallback"]["value"] if "fallback" in card else None
        if not candidates:
            warnings[name] = "no same-peer seat on a different pool"
        if fallback is not None and fallback not in candidates:
            invalid[name] = f"{fallback} is not a same-peer seat on a different pool"
        elif fallback is None and candidates:
            invalid[name] = "name a fallback: " + ", ".join(candidates)
    return invalid, warnings


def _local_verification_status(profiles: list[dict[str, Any]], workspace: Path,
                               installed: dict[str, tuple[str | None, str | None]]) -> dict[str, dict[str, str]]:
    candidates = local_profile_verifications(workspace)
    if not candidates:
        return {}
    registry = known_model_pools(workspace)
    identities: dict[str, str | None] = {}
    status: dict[str, dict[str, str]] = {}
    for profile in profiles:
        name: str = profile["profile"]
        peer = name.partition(".")[0]
        if name not in candidates or peer not in installed:
            continue
        version = installed[peer][0]
        if version is not None and peer not in identities:
            try:
                command = real_command(peer, resolve_sys_dir())
                identities[peer] = executable_fingerprint(command, os.environ) if command else None
            except (OSError, ValueError, RuntimeError):
                identities[peer] = None
        binding = profile_binding_digest(profile, registry)
        receipt = next((record for record in candidates[name] if record["binding"] == binding), None)
        if receipt is None:
            status[name] = {**candidates[name][0], "status": "binding-changed"}
        elif version is None or not identities[peer]:
            status[name] = {**receipt, "status": "unknown"}
        elif version != receipt["version"] or identities[peer] != receipt["identity"]:
            status[name] = {**receipt, "status": "executable-changed"}
        else:
            status[name] = {**receipt, "status": "verified"}
    return status


def check_profiles(profiles: list[dict[str, Any]], stats: list[dict[str, Any]], workspace: Path, *,
                   offline: bool = False, peers: set[str] | None = None, check_local: bool = True) -> dict[str, Any]:
    catalogs: dict[str, tuple[dict[str, frozenset[str] | None], str | None]] = {
        peer: ({}, "offline") if offline else _installed_catalog(peer, workspace)
        for peer, spec in SPECS.items() if spec.catalog_args and (peers is None or peer in peers)
    }
    packaged = packaged_defaults_meta()
    versions: dict[str, str] = {peer: version for peer, version in packaged["observed_versions"].items()
                                if peers is None or peer in peers}
    installed = {peer: (None, "offline") if offline else _installed_version(peer, workspace) for peer in versions}
    drift = {peer: {"expected": versions[peer], "installed": version}
             for peer, (version, _) in installed.items() if version is not None and version != versions[peer]}
    local = _local_verification_status(profiles, workspace, installed) if check_local else {}
    unverified = {name for row in profiles if (name := str(row["profile"])).partition(".")[0] in drift
                  and local.get(name, {}).get("status") != "verified"}
    missing: dict[str, str] = {}
    unsupported: dict[str, str] = {}
    unknown_efforts: list[str] = []
    for profile in profiles:
        name = profile["profile"]
        peer = name.partition(".")[0]
        model, effort = _configured_binding(profile)
        spec = SPECS.get(peer)
        if model is None or spec is None:
            continue
        models = catalogs[peer][0] if peer in catalogs else {}
        if models and model not in models:
            missing[name] = model
            continue
        effort = spec.profile_effort(model, effort)
        if effort is None:
            continue
        allowed = models.get(model) if models else spec.supported_profile_efforts(model)
        if allowed is None:
            unknown_efforts.append(name)
        elif effort not in allowed:
            unsupported[name] = f"{model} at {effort} (supported: {', '.join(sorted(allowed)) or 'none'})"
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    overdue: list[str] = []
    for row in stats:
        measured = _timestamp(row["last_measured_at"])
        if row["stale"] or measured is None or measured < cutoff:
            overdue.append(row["profile"])
    invalid_fallbacks, warnings = fallback_findings(profiles)
    catalog_errors = {peer: failure for peer, (_, failure) in catalogs.items() if failure is not None}
    version_errors = {peer: failure for peer, (_, failure) in installed.items() if failure is not None}
    # #1147: whether the installed CLI's after-ask sandbox-bypass check reads a measured schema (a fact, not a finding).
    bypass_checks = {peer: state for peer, (version, _) in installed.items()
                     if peer in SPECS and (state := SPECS[peer].sandbox_bypass_check_state(version)) is not None}
    stale_local = {name for name, receipt in local.items() if receipt["status"] not in ("verified", "unknown")}
    failed = missing or unsupported or invalid_fallbacks
    partial = catalog_errors or version_errors or unknown_efforts or warnings or overdue or drift or stale_local
    return {"schema_version": "1.0", "status": "FAIL" if failed else "PARTIAL" if partial else "OK",
            "missing_models": missing, "measurement_overdue": overdue,
            "catalog_status": {peer: "MEASURED" if models else "UNKNOWN" for peer, (models, _) in catalogs.items()},
            "catalog_failures": catalog_errors, "observed_versions": versions,
            "installed_versions": {peer: version for peer, (version, _) in installed.items()},
            "version_failures": version_errors, "version_drift": drift, "unsupported_efforts": unsupported,
            "packaged_revision": packaged["defaults_revision"], "local_verifications": local,
            "unverified_version_drift": sorted(unverified), "sandbox_bypass_checks": bypass_checks,
            "unknown_efforts": unknown_efforts, "invalid_fallbacks": invalid_fallbacks, "fallback_warnings": warnings}


def read_receipt_measurements(db: str, ask_id: str) -> dict[str, Any]:
    """Read optional telemetry without changing a completed ask's exit status."""
    empty: dict[str, Any] = {}
    try:
        return next(iter(ask_measurements(db, ask_id)), empty)
    except (OSError, sqlite3.Error, SchemaVersionError):
        return empty
