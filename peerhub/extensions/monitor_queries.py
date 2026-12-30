"""Bounded SQLite queries for monitor projections, executed on the caller's read snapshot."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from contextlib import closing
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from typing import Any, cast

from peerhub._reply_completeness import (BRIDGE_RESPONSE_KEY_PREFIX, linked_reply_proof_sql,
                                          record_reply_proof_sql, reply_proof_sql, safe_unknown_event_types)
from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.extensions.delivery_reads import invocation_marker_join, invocation_process_fields
from peerhub.extensions.observation_model import QUOTA_MAX_AGE_SECONDS, QUOTA_PROJECTION_SAMPLE_COUNT_SQL
from peerhub.extensions.quota_refill import quota_refill_sql
from peerhub.extensions.quota_restarts import early_restart_params, early_restart_sql


PEER_CAP = 8  # the six built-in peers (ag, ca, cc, cx, ga, oa) and two more; more is reported as "showing N of M peers"


_ROW_COLUMNS = ("o.capture_seq,o.observation_id,o.subject_ref,o.resource_pool_ref,o.kind,o.source,o.state,"
                "o.payload_json,o.observed_at,o.captured_at,o.effective_at_us,p.provider,p.kind AS pool_kind ")
_ROW_JOINS = ("FROM observation_rollups r JOIN observations o ON o.capture_seq=r.latest_capture_seq "
              "LEFT JOIN resource_pools p ON p.resource_pool_id=o.resource_pool_ref ")


def read_ask_prompt(db_path: str, short_id: str) -> tuple[bool, str | None]:
    """Return record existence and its prompt body, accepting the generated ID without its prefix."""
    record_id = f"rec-{short_id}" if re.fullmatch(r"[0-9a-f]{12}", short_id) else short_id
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        schema = conn.execute("PRAGMA user_version").fetchone()[0]
        if schema > SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(schema, SUPPORTED_SCHEMA_VERSION))
        row = conn.execute("SELECT kind,body_json FROM records WHERE record_id=?", (record_id,)).fetchone()
    return row is not None, row[1] if row is not None and row[0] == "prompt" else None


def read_ask_unknown_event_types(db_path: str, short_id: str) -> list[str]:
    """Unknown provider event types that withheld this ask's reply (#1154); empty when none were recorded."""
    record_id = f"rec-{short_id}" if re.fullmatch(r"[0-9a-f]{12}", short_id) else short_id
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] > SUPPORTED_SCHEMA_VERSION:
            return []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bridge_deliveries'").fetchone() is None:
            return []  # a Core-only store has prompts but no deliveries
        rows = conn.execute("SELECT result_json FROM bridge_deliveries WHERE record_id=? AND certainty='TERMINAL' "
                            "AND json_valid(result_json) ORDER BY rowid DESC LIMIT 1", (record_id,)).fetchall()
    document: Any = json.loads(rows[0][0]) if rows else None
    stored = cast("dict[str, Any]", document).get("unknown_event_types") if isinstance(document, dict) else None
    return safe_unknown_event_types(stored)


def _guarded(json_column: str, path: str, value: str) -> str:
    """`value` (an expression over json_extract/json_type of `json_column`) only when the column is valid JSON; nested CASE so
    SQLite never evaluates a JSON function on malformed text (which would abort the whole statement)."""
    return f"CASE WHEN json_valid({json_column}) THEN {value.format(c=json_column, p=path)} END"


# The capacity statement includes sample counts and recent restarts without another SELECT.
_SAMPLES_COLUMN = ",CASE WHEN o.kind='quota' THEN " + QUOTA_PROJECTION_SAMPLE_COUNT_SQL + " END AS projection_samples "
_RESTARTS_COLUMN = (",CASE WHEN :include_restarts AND o.kind='quota' AND o.resource_pool_ref IS NOT NULL "
                    "AND o.effective_at_us > :restart_after_us THEN (" + early_restart_sql("o.subject_ref", "o.resource_pool_ref")
                    + ") END AS early_restarts ")
# Quota rows keep their 100-row cap; account rows ride in the same statement with a cap of their own, so neither starves the other.
_CAPACITY_SQL = ("SELECT * FROM (SELECT " + _ROW_COLUMNS + _SAMPLES_COLUMN + _RESTARTS_COLUMN +
                 f", {quota_refill_sql('o')} AS pace_since " + _ROW_JOINS +
                 "WHERE r.kind IN ('quota','rate_limit','reset_credit') "
                 "ORDER BY o.subject_ref,r.pool_key LIMIT 101) UNION ALL SELECT * FROM (SELECT " + _ROW_COLUMNS +
                 ",NULL AS projection_samples, NULL AS early_restarts, NULL AS pace_since " + _ROW_JOINS +
                 "WHERE r.kind='account' ORDER BY o.subject_ref LIMIT 51)")  # 51 = one past ACCOUNT_ROW_CAP, to detect truncation
ACCOUNT_ROW_CAP = 50


def _filters(peer_id: str | None, stream_id: str | None, alias: str = "s") -> tuple[str, list[Any]]:
    clauses: list[str] = []
    args: list[Any] = []
    if peer_id is not None:
        clauses.append(f"{alias}.peer_id=?")
        args.append(peer_id)
    if stream_id is not None:
        clauses.append(f"{alias}.stream_id=?")
        args.append(stream_id)
    return (" AND ".join(clauses) if clauses else "1=1"), args


def usage_coverage(conn: sqlite3.Connection, *, peer_id: str | None = None,
                   stream_id: str | None = None, through_day: str | None = None) -> dict[str, int | bool]:
    """Read 30 UTC days of coverage from the canonical scope/day projections."""
    end = date.fromisoformat(through_day) if through_day else datetime.now(timezone.utc).date()
    start = (end - timedelta(days=29)).isoformat()
    where, scope_args = _filters(peer_id, stream_id)
    row = conn.execute(
        "WITH selected AS (SELECT * FROM bridge_monitor_delivery_scope s WHERE " + where + "), "
        "daily AS (SELECT COALESCE(SUM(d.terminal_count),0) eligible,COALESCE(SUM(d.measured_count),0) measured,"
        "COALESCE(SUM(d.absent_count),0) absent,COALESCE(SUM(d.unsupported_count),0) unsupported,"
        "COALESCE(SUM(d.unknown_count),0) unknown,COALESCE(SUM(d.missing_count),0) missing "
        "FROM bridge_monitor_delivery_day d JOIN selected s ON s.stream_id=d.stream_id AND s.peer_id=d.peer_id "
        "WHERE d.terminal_day_utc>=? AND d.terminal_day_utc<=?) "
        "SELECT daily.*,COALESCE((SELECT MIN(telemetry_coverage_start_seq) FROM selected),0),"
        "(SELECT COUNT(*) FROM selected),(SELECT COUNT(*) FROM selected WHERE delivery_complete=1 AND telemetry_complete=1) "
        "FROM daily", [*scope_args, start, end.isoformat()],
    ).fetchone()
    return {
        "eligible": int(row[0] or 0), "measured": int(row[1] or 0), "absent": int(row[2] or 0),
        "unsupported": int(row[3] or 0), "unknown": int(row[4] or 0), "missing": int(row[5] or 0),
        "coverage_start_delivery_seq": int(row[6] or 0),
        "complete": bool(row[7] and row[7] == row[8]),
    }


def session_latency(conn: sqlite3.Connection, *, peer_id: str | None = None,
                    stream_id: str | None = None, through_day: str) -> dict[str, int]:
    """Read the 30-day UTC timing rollup; never recount deliveries or evidence."""
    end = date.fromisoformat(through_day)
    start = (end - timedelta(days=29)).isoformat()
    where, scope_args = _filters(peer_id, stream_id)
    row = conn.execute(
        "SELECT COALESCE(SUM(d.latency_sum_ns),0),COALESCE(SUM(d.latency_count),0),"
        "COALESCE(SUM(d.latency_missing_start_count),0),COALESCE(SUM(d.latency_domain_mismatch_count),0),"
        "COALESCE(SUM(d.latency_invalid_count),0),COALESCE(SUM(d.latency_terminal_before_start_count),0) "
        "FROM bridge_monitor_delivery_day d JOIN bridge_monitor_delivery_scope s "
        "ON s.stream_id=d.stream_id AND s.peer_id=d.peer_id "
        f"WHERE {where} AND d.terminal_day_utc>=? AND d.terminal_day_utc<=?",
        [*scope_args, start, end.isoformat()],
    ).fetchone()
    return dict(zip(("latency_sum_ns", "latency_count", "missing_start_count", "domain_mismatch_count",
                     "invalid_ticks_count", "terminal_before_start_count"), (int(value or 0) for value in row)))


# ---- activity (#374): running and recent asks from one claims-first statement --------------------------------------------
from peerhub.core.monitor_rules import ALERT_WINDOW_S  # noqa: E402  ONE window (a1, a2 overdue, ended-row order, text selection, a8)
ACTIVITY_SPAN_S = 86_400  # scopes whose claim expired (or was released) in the last 24 hours
ACTIVITY_SCOPE_CAP = 1000
SUPERSEDED_CAP = 50
TEXT_MAX_CHARS = 262_144  # a longer text is never fetched: "(long text)", so nothing is cut before redaction
TEXT_NEWEST_ROWS = 20


# Evidence kinds (bridge.py) -> state, for a delivery without a stored result. The newest kind that is not bookkeeping decides.
START_KINDS = ("about_to_invoke", "launch_reserved", "started", "session_call", "output")  # the provider may be running
PRESTART_KINDS = ("attempt_created",)  # nothing invoked yet


_BOOKKEEPING_KINDS = ("caller", "offset_acked", "response_appended", "session_telemetry", "execution_metadata", "duplicate_terminal",
                      "conflicting_terminal", "reconcile_registered", "control_applied", "workspace_head",
                      "workspace_progress_v1", "workspace_comparison_v1",
                      "workspace_probe_started", "workspace_probe_finished")


def _sql_list(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)  # constants of this module only


_R = "tx.result_json"


_RESULT_PROOF = (f"CASE WHEN ({reply_proof_sql(_R)})='complete' THEN "
                 f"{linked_reply_proof_sql('tx', 'rr')} ELSE {reply_proof_sql(_R)} END")
_RECORD_PROOF = reply_proof_sql("r.metadata_json")
_INPUT_PROOF = ("CASE WHEN r.kind='response' AND (" + _guarded("r.metadata_json", "$.delivery_id", "json_type({c},'{p}')")
                + " IS NOT NULL OR " + _guarded("r.metadata_json", "$.reply_complete", "json_type({c},'{p}')")
                + " IS NOT NULL OR " + _guarded("r.metadata_json", "$.reply_completeness_version", "json_type({c},'{p}')")
                + f" IS NOT NULL OR r.idempotency_key GLOB '{BRIDGE_RESPONSE_KEY_PREFIX}*') "
                  f"THEN CASE WHEN ({_RECORD_PROOF})='complete' THEN {record_reply_proof_sql('r')} "
                  f"ELSE {_RECORD_PROOF} END ELSE 'complete' END")
_LATEST_INDEX = "idx_bd_scope_seq"
_SUPERSEDED_INDEX = "idx_bd_scope_unresolved"
_ACTIVITY_SQL = (
    "WITH s AS (SELECT c.stream_id,c.peer_id,c.generation AS c_generation,c.expires_at,c.lease_sec,c.workspace_generation AS c_wsgen,"
    "ROW_NUMBER() OVER (ORDER BY c.expires_at DESC,c.stream_id,c.peer_id) AS scope_rank,COUNT(*) OVER () AS scope_total "
    "FROM bridge_claims c WHERE c.expires_at>=:since), "
    # One seek per scope, plus a range of unresolved deliveries. Legacy stores
    # can execute the same statement before the Bridge installs the indexes.
    f"latest AS (SELECT s.*,s.scope_rank<=:scope_cap AS is_detail,(SELECT d.delivery_id FROM bridge_deliveries d INDEXED BY {_LATEST_INDEX} "
    "WHERE d.stream_id=s.stream_id AND d.peer_id=s.peer_id ORDER BY d.seq DESC LIMIT 1) AS latest_id "
    "FROM s), "
    # Beyond the detail cap, only the latest deliveries without a result can count as running.
    "pick AS (SELECT l.*,d.delivery_id,d.seq,d.certainty,0 AS sup FROM latest l "
    "CROSS JOIN bridge_deliveries d ON d.delivery_id=l.latest_id WHERE l.is_detail OR d.result_json IS NULL UNION ALL "
    f"SELECT l.*,d.delivery_id,d.seq,d.certainty,1 AS sup FROM latest l CROSS JOIN bridge_deliveries d INDEXED BY {_SUPERSEDED_INDEX} "
    "ON d.stream_id=l.stream_id AND d.peer_id=l.peer_id "
    "WHERE l.is_detail AND d.certainty IN ('STARTED','MAY_HAVE_STARTED') AND d.result_json IS NULL AND d.delivery_id<>l.latest_id), "
    "ranked AS (SELECT pick.*,ROW_NUMBER() OVER (PARTITION BY pick.sup ORDER BY pick.seq DESC) AS sup_rank,"
    "SUM(pick.sup) OVER () AS sup_total FROM pick), "
    # Keep the ranked rows on the outside so SQLite seeks each kept delivery by ID.
    "kept AS (SELECT k.*,d.claim_generation,d.record_id,d.result_json,d.terminal_at,d.response_record_id,d.execution_id FROM ranked k "
    "CROSS JOIN bridge_deliveries d ON d.delivery_id=k.delivery_id WHERE k.sup=0 OR k.sup_rank<=:sup_cap), "
    "ev AS (SELECT kept.*,"
    "COALESCE(json_extract(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.claim_generation'),"
    "kept.claim_generation) AS invocation_generation,"
    "(SELECT e.kind FROM bridge_evidence e WHERE e.delivery_id=kept.delivery_id AND e.kind NOT IN (" + _sql_list(_BOOKKEEPING_KINDS) + ") "
    "ORDER BY e.seq DESC LIMIT 1) AS last_kind,"
    "CASE WHEN kept.is_detail THEN (SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id=kept.delivery_id "
    "AND e.kind='session_call' AND e.certainty='STARTED' ORDER BY e.seq DESC LIMIT 1) END AS start_detail,"
    + invocation_process_fields("kept.delivery_id") + ","
    "(SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id=kept.delivery_id AND e.kind='processes_dead' "
    "ORDER BY e.seq DESC LIMIT 1) AS abandonment,"
    "COALESCE(CAST(strftime('%s',kept.terminal_at) AS REAL),kept.expires_at) AS end_bound,"
    "CASE WHEN kept.result_json IS NULL THEN NULL WHEN json_valid(kept.result_json) THEN 1 ELSE 0 END AS result_ok FROM kept "
    + invocation_marker_join("kept.delivery_id") + "), "
    # Open = may be `run` or `overdue`; its text is always read. Ended rows are ranked by their (bounded) end time.
    "op AS (SELECT ev.*,CASE WHEN ev.sup=0 AND ev.result_json IS NULL AND ev.certainty IN ('NOT_STARTED','STARTED') "
    "AND ev.expires_at>=:window_start "  # an overdue row is open only for ALERT_WINDOW_S after its lease expired
    "AND (ev.last_kind IS NULL OR ev.last_kind IN (" + _sql_list(START_KINDS + PRESTART_KINDS) + ")) THEN 1 ELSE 0 END AS is_open FROM ev), "
    # Superseded rows rank apart, so they never take the "20 newest ended" text ranks of real ended rows.
    "rk AS (SELECT op.*,ROW_NUMBER() OVER (PARTITION BY op.is_detail,op.is_open,op.sup ORDER BY op.end_bound DESC,op.seq DESC) AS end_rank FROM op), "
    "tx AS (SELECT rk.*,CASE WHEN rk.is_detail AND :text_on=1 AND "
    "(rk.is_open=1 OR (rk.sup=0 AND rk.end_bound>=:window_start) OR rk.end_rank<=:newest) "
    "THEN 1 ELSE 0 END AS want_text,"
    # RECENT's rows (the newest ended rows, as for the text) are joined to the newest session of their stream (#412).
    "CASE WHEN rk.is_detail AND rk.is_open=0 AND rk.sup=0 AND rk.end_rank<=:newest THEN 1 ELSE 0 END AS want_join FROM rk), "
    "se AS (SELECT h.stream_id,h.peer_id,h.session_handle,h.session_generation,h.runtime_kind,h.state,h.tombstoned_at,"
    "h.vendor_session_id,h.binding,"
    "ROW_NUMBER() OVER (PARTITION BY h.stream_id,h.peer_id ORDER BY h.session_generation DESC) AS srn "
    "FROM bridge_session_history h WHERE EXISTS (SELECT 1 FROM tx WHERE tx.want_join=1 AND tx.stream_id=h.stream_id "
    "AND tx.peer_id=h.peer_id)) "
    "SELECT tx.stream_id,tx.peer_id,tx.c_generation,tx.expires_at,tx.lease_sec,"
    "CASE WHEN :wsgen IS NULL THEN 1 WHEN tx.c_wsgen=:wsgen THEN 1 ELSE 0 END AS wsgen_match,"
    "scope.scope_total,tx.sup_total,tx.is_detail,tx.seq,tx.delivery_id,tx.certainty,tx.invocation_generation AS claim_generation,"
    "tx.terminal_at,tx.sup,tx.last_kind,tx.start_detail,"
    "tx.caller_detail,tx.provider_detail,tx.abandonment,tx.result_ok,tx.want_text,r.record_id,"
    + _RESULT_PROOF + " AS reply_verification," + _INPUT_PROOF + " AS ask_verification,"
    "CASE WHEN tx.result_ok=1 THEN json_type(" + _R + ",'$.response') END AS response_type,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.response')='text' "
    "THEN length(json_extract(" + _R + ",'$.response')) END END AS reply_len,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.response')='text' "
    # Byte length of the trimmed reply: length() of text stops at a NUL, so a reply starting with NUL would look empty.
    "THEN length(CAST(trim(json_extract(" + _R + ",'$.response'),char(32,9,10,11,12,13)) AS BLOB)) END END AS reply_nonblank,"
    "CASE WHEN tx.result_ok=1 THEN json_type(" + _R + ",'$.empty_response') END AS empty_type,"
    "CASE WHEN tx.result_ok=1 THEN json_type(" + _R + ",'$.error') END AS error_type,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.error.code')='text' "
    "THEN substr(json_extract(" + _R + ",'$.error.code'),1,200) END END AS error_code,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.denied_actions')='array' THEN CASE WHEN "
    "length(json_extract(" + _R + ",'$.denied_actions'))<=8192 THEN json_extract(" + _R + ",'$.denied_actions') END END END AS denied_json,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.usage.input_tokens')='integer' "
    "THEN json_extract(" + _R + ",'$.usage.input_tokens') END END AS usage_in,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.usage.output_tokens')='integer' "
    "THEN json_extract(" + _R + ",'$.usage.output_tokens') END END AS usage_out,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.usage.cached_input_tokens')='integer' "
    "THEN json_extract(" + _R + ",'$.usage.cached_input_tokens') END END AS usage_cache_read,"
    "CASE WHEN tx.result_ok=1 THEN CASE WHEN json_type(" + _R + ",'$.usage.cache_write_tokens')='integer' "
    "THEN json_extract(" + _R + ",'$.usage.cache_write_tokens') END END AS usage_cache_write,"
    "se.session_generation AS ses_generation,se.runtime_kind AS ses_provider,se.session_handle AS ses_handle,"
    "se.state AS ses_state,se.tombstoned_at AS ses_tombstoned_at,ms.reuse_count AS ses_reuse,ms.fresh_count AS ses_fresh,"
    "te.detail AS ses_detail,CASE WHEN te.certainty='TERMINAL' THEN te.delivery_id END AS ses_receipt_delivery,"
    "se.vendor_session_id AS ses_vendor_session,"
    "COALESCE(ms.binding_json,se.binding) AS ses_binding,"
    "r.record_id IS NOT NULL AS has_record,"
    + _guarded("r.metadata_json", "$.binding",
               "CASE WHEN json_type({c},'{p}')='text' THEN substr(json_extract({c},'{p}'),1,512) END") + " AS binding,"
    + _guarded("r.body_json", "$", "CASE WHEN json_type({c})='text' THEN length(json_extract({c},'{p}')) END") + " AS ask_len,"
    "CASE WHEN tx.want_text=1 AND (" + _INPUT_PROOF + ")='complete' THEN " + _guarded(
        "r.body_json", "$", "CASE WHEN json_type({c})='text' THEN CASE WHEN length(json_extract({c},'{p}'))<=:max_text "
        "THEN json_extract({c},'{p}') END END") + " END AS ask_text,"
    "CASE WHEN tx.want_text=1 AND tx.result_ok=1 AND (" + _RESULT_PROOF + ")='complete' THEN CASE WHEN json_type(" + _R + ",'$.response')='text' THEN CASE WHEN "
    "length(json_extract(" + _R + ",'$.response'))<=:max_text THEN json_extract(" + _R + ",'$.response') END END END AS reply_text "
    # Carry scope coverage even when no sampled claim has a delivery.
    "FROM (SELECT scope_total FROM s LIMIT 1) scope LEFT JOIN tx ON 1 "
    "LEFT JOIN records r ON tx.is_detail AND r.record_id=tx.record_id "
    "LEFT JOIN records rr ON tx.is_detail AND rr.record_id=tx.response_record_id "
    "LEFT JOIN se ON tx.want_join=1 AND se.stream_id=tx.stream_id AND se.peer_id=tx.peer_id AND se.srn=1 "
    "LEFT JOIN bridge_session_monitor_stats ms ON ms.session_handle=se.session_handle "
    "LEFT JOIN bridge_evidence te ON te.seq=ms.latest_telemetry_seq AND te.kind='session_telemetry' "
    "AND te.stream_id=se.stream_id AND te.peer_id=se.peer_id "
    "ORDER BY tx.sup,tx.seq DESC"
)
# The same statement for a store without the session tables: no join, every session column NULL.
_ACTIVITY_SQL_NO_SESSIONS = (
    _ACTIVITY_SQL.replace(_ACTIVITY_SQL[_ACTIVITY_SQL.index("se AS (SELECT h.stream_id"):_ACTIVITY_SQL.index("SELECT tx.stream_id")],
                          "se AS (SELECT NULL AS stream_id,NULL AS peer_id,NULL AS session_handle,NULL AS session_generation,"
                          "NULL AS runtime_kind,NULL AS state,NULL AS tombstoned_at,NULL AS vendor_session_id,"
                          "NULL AS binding,NULL AS srn WHERE 0) ")
    .replace("LEFT JOIN bridge_session_monitor_stats ms ON ms.session_handle=se.session_handle ",
             "LEFT JOIN (SELECT NULL AS session_handle,NULL AS reuse_count,NULL AS fresh_count,NULL AS latest_telemetry_seq,"
             "NULL AS binding_json "
             "WHERE 0) ms ON ms.session_handle=se.session_handle ")
)


def _activity_params(now: float, workspace_generation: str | None, text_on: bool) -> dict[str, Any]:
    return {"since": now - ACTIVITY_SPAN_S, "scope_cap": ACTIVITY_SCOPE_CAP,
            "sup_cap": SUPERSEDED_CAP, "window_start": now - ALERT_WINDOW_S, "newest": TEXT_NEWEST_ROWS,
            "text_on": 1 if text_on else 0, "wsgen": workspace_generation, "max_text": TEXT_MAX_CHARS}


_OBSERVATION_TABLES = ("observations", "observation_rollups", "resource_pools")
_BRIDGE_MONITOR_TABLES = (
    "bridge_claims", "bridge_deliveries", "bridge_evidence", "bridge_sessions", "bridge_session_history",
    "bridge_session_monitor_stats", "bridge_session_monitor_scope", "bridge_monitor_delivery_scope",
    "bridge_monitor_delivery_day",
)


def no_observation_tables(conn: sqlite3.Connection, exc: sqlite3.Error) -> bool:
    """True only when the capacity read failed because NONE of the observation tables exists (a store that never had a quota
    refresh). A missing table among existing ones, an unreadable table, a malformed row or a locked or corrupt store is False.
    PRAGMA table_info reads the schema without a SELECT, so the pinned statement caps are unchanged."""
    return _no_tables(conn, exc, _OBSERVATION_TABLES)


def no_bridge_monitor_tables(conn: sqlite3.Connection, exc: sqlite3.Error) -> bool:
    """A core or quota-only store has no bridge activity or session schema yet."""
    return _no_tables(conn, exc, _BRIDGE_MONITOR_TABLES)


def _no_tables(conn: sqlite3.Connection, exc: sqlite3.Error, tables: tuple[str, ...]) -> bool:
    message, _, missing = str(exc).partition(": ")
    if not isinstance(exc, sqlite3.OperationalError) or message != "no such table" or missing not in tables:
        return False
    try:
        return all(conn.execute(f"PRAGMA main.table_info({name})").fetchone() is None for name in tables)
    except sqlite3.Error:
        return False


SCOPED_SCAN_ROWS = 256  # newest candidate rows of a peer searched for one under the reader's account scope


def latest_scoped_row(conn: sqlite3.Connection, peer_id: str, kind: str, scope: str | None, *,
                      measured: bool = False) -> sqlite3.Row | None:
    """The newest `kind` row of `peer_id` recorded under `scope` or unscoped (#822); a None scope takes any row. Only the
    peer's newest SCOPED_SCAN_ROWS candidates are searched, so another account's history is never a full scan."""
    state = " AND o.state='MEASURED'" if measured else ""
    scoped = _guarded("o.payload_json", "$.account_scope", "json_extract({c},'{p}')")
    return conn.execute(
        "SELECT * FROM (SELECT " + _ROW_COLUMNS + "FROM observations o LEFT JOIN resource_pools p "
        f"ON p.resource_pool_id=o.resource_pool_ref WHERE o.subject_ref=? AND o.kind=?{state} "
        "ORDER BY o.effective_at_us DESC,o.capture_seq DESC LIMIT ?) o "
        f"WHERE (? IS NULL OR COALESCE({scoped},'') IN ('',?)) ORDER BY o.effective_at_us DESC,o.capture_seq DESC LIMIT 1",
        (peer_id, kind, SCOPED_SCAN_ROWS, scope, scope)).fetchone()


def quota_age_rows(conn: sqlite3.Connection, read_us: int) -> sqlite3.Cursor:
    return conn.execute("SELECT " + _ROW_COLUMNS + _ROW_JOINS +
                        "WHERE r.kind IN ('quota','account') AND o.effective_at_us<=?", (read_us,))


def peer_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT peer_id,display_name,adapter_ref,(SELECT COUNT(*) FROM peers) FROM peers "
                        "ORDER BY peer_id LIMIT ?", (PEER_CAP + 1,)).fetchall()


SESSION_PAGE_SIZE = 100
EMPTY_SESSION_CURSOR = ("", "", "", 0)


@dataclass(frozen=True)
class RetainedSelection:
    generation: str | None
    stream_id: str | None
    peer_id: str | None
    read_at: float
    idle_after: float
    active_handles: tuple[str, ...]
    lost_handles: tuple[str, ...]


def _retained_source(selection: RetainedSelection, *, has_lineage: bool) -> tuple[str, tuple[object, ...]]:
    filters = [
        "h.created_at<=?",
        "(h.state IN ('TOMBSTONED', 'LOST') OR h.last_seen NOT BETWEEN ? AND ? "
        "OR h.session_handle IN (SELECT value FROM lost_handles))",
        "h.session_handle NOT IN (SELECT value FROM json_each(?))",
    ]
    values: list[object] = [json.dumps(selection.lost_handles), selection.read_at,
                            selection.idle_after, selection.read_at, json.dumps(selection.active_handles)]
    if selection.generation is not None:
        filters.append("h.workspace_generation=?" if has_lineage else "0")
        if has_lineage:
            values.append(selection.generation)
    for column, match in (("stream_id", selection.stream_id), ("peer_id", selection.peer_id)):
        if match is not None:
            filters.append(f"h.{column}=?")
            values.append(match)
    return (
        "WITH lost_handles AS (SELECT value FROM json_each(?)), "
        "eligible AS (SELECT h.rowid AS retained_rowid,h.*, "
        "(h.state='LOST' OR (h.state<>'TOMBSTONED' AND h.tombstoned_at IS NULL "
        "AND h.session_handle IN (SELECT value FROM lost_handles))) AS is_lost "
        "FROM bridge_session_history h WHERE " + " AND ".join(filters) + "), "
        "totals AS (SELECT COUNT(*) AS total, COALESCE(SUM(is_lost),0) AS lost FROM eligible) ",
        tuple(values),
    )


# The delivery a live claim is working on: the newest one of its stream and peer, under the claim's generation.
_RUNNING_ASK_SQL = (
    "d.certainty<>'TERMINAL' AND d.result_json IS NULL AND d.acked=0 AND EXISTS (SELECT 1 FROM bridge_claims c "
    "WHERE c.stream_id=d.stream_id AND c.peer_id=d.peer_id AND c.generation=d.claim_generation AND c.expires_at>{now!r}) "
    "AND d.delivery_id=(SELECT n.delivery_id FROM bridge_deliveries n WHERE n.stream_id=d.stream_id "
    "AND n.peer_id=d.peer_id ORDER BY n.seq DESC LIMIT 1)"
)


def _ask_details_column(kinds: tuple[str, ...], limit: int, running_at: float | None) -> str:
    """The newest `limit` session receipts of a listed session of these kinds, as one JSON array column.

    One seek of idx_bd_scope_generation per session and one receipt seek per delivery. rowid order, not seq:
    ORDER BY seq would make SQLite walk every delivery of the stream and peer through idx_bd_scope_seq.
    An ask still running at `running_at` has no receipt yet and is left out; None on a store without claims.
    """
    listed = ",".join(f"'{kind}'" for kind in kinds)
    finished = "" if running_at is None else f"AND NOT ({_RUNNING_ASK_SQL.format(now=float(running_at))}) "
    return (
        f"CASE WHEN h.runtime_kind IN ({listed}) THEN (SELECT json_group_array(a.detail) FROM ("
        "SELECT t.detail FROM bridge_deliveries d "
        "LEFT JOIN bridge_evidence t ON t.delivery_id=d.delivery_id AND t.kind='session_telemetry' "
        "WHERE d.stream_id=h.stream_id AND d.peer_id=h.peer_id AND d.session_generation=h.session_generation "
        f"AND d.session_handle=h.session_handle AND d.certainty<>'NOT_STARTED' {finished}ORDER BY d.rowid DESC LIMIT {limit:d}"
        ") a) END AS ask_details,"
    )


def session_rows(conn: sqlite3.Connection, *, active: list[str] | None = None,
                 after: tuple[str, str, str, int] | None = None, before: int | None = None,
                 include_lineage: bool = False, retained: RetainedSelection | None = None,
                 asks: tuple[tuple[str, ...], int, float] | None = None) -> list[sqlite3.Row]:
    # Older delivery tables can still provide scoped receipts. Ask attribution needs a delivery linked to the handle.
    has_handle = any(row[1] == "session_handle" for row in conn.execute("PRAGMA main.table_info(bridge_deliveries)"))
    has_claims = asks is not None and conn.execute("PRAGMA main.table_info(bridge_claims)").fetchone() is not None
    has_lineage = (include_lineage or retained is not None) and any(
        row[1] == "workspace_generation" for row in conn.execute("PRAGMA main.table_info(bridge_session_history)"))
    delivery_proof = (
        "AND EXISTS (SELECT 1 FROM bridge_deliveries d WHERE d.delivery_id=e.delivery_id "
        "AND d.session_handle=h.session_handle AND d.session_generation=h.session_generation "
        "AND d.stream_id=h.stream_id AND d.peer_id=h.peer_id AND d.certainty=e.certainty AND d.certainty='TERMINAL') "
    ) if has_handle else ""
    # Newest first. History rows are never deleted or replaced, so a later session takes a higher rowid and a
    # continuation below `before` neither repeats nor skips an older one. `after` pages the retained selection only.
    page_filter = "WHERE rowid < ? " if before is not None else ""
    source = f"SELECT rowid,* FROM bridge_session_history {page_filter}ORDER BY rowid DESC LIMIT {SESSION_PAGE_SIZE + 1}"
    order = "h.rowid DESC"
    params: tuple[object, ...] = () if before is None else (before,)
    prefix = ""
    total = "(SELECT COUNT(*) FROM bridge_session_history) AS total_sessions"
    if retained is not None:
        prefix, params = _retained_source(retained, has_lineage=has_lineage)
        stream, peer, _, generation = after or EMPTY_SESSION_CURSOR
        source = (
            "SELECT retained_rowid AS rowid,* FROM eligible WHERE (stream_id,peer_id,session_generation)>(?,?,?) "
            f"ORDER BY stream_id,peer_id,session_generation LIMIT {SESSION_PAGE_SIZE + 1}"
        )
        params += (stream, peer, generation)
        order = "h.stream_id,h.peer_id,h.session_generation"
        total = "(SELECT total FROM totals) AS total_sessions,(SELECT lost FROM totals) AS total_lost"
    if active is not None:
        if not active or not has_handle:
            return []
        source = (
            "SELECT DISTINCT h.rowid,h.* FROM json_each(?) a JOIN bridge_deliveries d ON d.delivery_id=a.value "
            "JOIN bridge_session_history h ON h.session_handle=d.session_handle AND h.session_generation=d.session_generation "
            "AND h.peer_id=d.peer_id AND h.stream_id=d.stream_id"
        )
        params = (json.dumps(active),)
    return conn.execute(
        prefix
        + "SELECT h.rowid AS page_key,h.session_handle,h.stream_id,h.peer_id,h.session_generation,h.runtime_kind,h.state,h.resumable,"
        "h.last_seen,h.created_at,h.tombstoned_at,COALESCE(s.binding_json, h.binding) AS binding_json,"
        "s.latest_telemetry_seq,s.reuse_count,s.fresh_count,e.detail,h.vendor_session_id,"
        + ("e.delivery_id," if has_handle else "NULL AS delivery_id,") +
        ("h.workspace_generation," if has_lineage else "NULL AS workspace_generation,") +
        (_ask_details_column(asks[0], asks[1], asks[2] if has_claims else None)
         if asks is not None and has_handle else "NULL AS ask_details,") +
        total + " "
        f"FROM ({source}) h "
        "LEFT JOIN bridge_session_monitor_stats s ON s.session_handle=h.session_handle "
        "LEFT JOIN bridge_evidence e ON e.seq=s.latest_telemetry_seq AND e.kind='session_telemetry' "
        "AND e.stream_id=h.stream_id AND e.peer_id=h.peer_id "
        + delivery_proof + f"ORDER BY {order}", params
    ).fetchall()


def session_claim_states(conn: sqlite3.Connection, claims: dict[str, str]) -> dict[str, str]:
    """Resolve activity only through the delivery's exact session identity."""
    if not claims or not any(row[1] == "session_handle" for row in conn.execute("PRAGMA main.table_info(bridge_deliveries)")):
        return {}
    rows = conn.execute(
        "SELECT d.session_handle, MAX(a.value='active') FROM json_each(?) a "
        "JOIN bridge_deliveries d ON d.delivery_id=a.key "
        "JOIN bridge_session_history h ON h.session_handle=d.session_handle AND h.session_generation=d.session_generation "
        "AND h.stream_id=d.stream_id AND h.peer_id=d.peer_id GROUP BY d.session_handle",
        (json.dumps(claims),),
    ).fetchall()
    return {str(row[0]): "active" if row[1] else "lost" for row in rows}


def session_lead_keys(conn: sqlite3.Connection, leads: dict[str, tuple[int, str]]) -> dict[str, str]:
    """Map each session handle to the lead key of its latest in-scope ask, through the exact session identity."""
    if not leads or not any(row[1] == "session_handle" for row in conn.execute("PRAGMA main.table_info(bridge_deliveries)")):
        return {}
    rows = conn.execute(
        "SELECT a.key, d.session_handle FROM json_each(?) a "
        "JOIN bridge_deliveries d ON d.delivery_id=a.key "
        "JOIN bridge_session_history h ON h.session_handle=d.session_handle AND h.session_generation=d.session_generation "
        "AND h.stream_id=d.stream_id AND h.peer_id=d.peer_id",
        (json.dumps({delivery: seq for delivery, (seq, _) in leads.items()}),),
    ).fetchall()
    return {str(handle): leads[str(delivery)][1] for delivery, handle in sorted(rows, key=lambda row: leads[str(row[0])][0])}


def delivery_scope_rows(conn: sqlite3.Connection, start_day: str, end_day: str) -> list[sqlite3.Row]:
    peer_rows = conn.execute(
        "WITH RECURSIVE peer_keys(peer_id,peer_rank) AS ("
        "SELECT MIN(peer_id),1 FROM bridge_monitor_delivery_scope "
        "UNION ALL SELECT (SELECT MIN(peer_id) FROM bridge_monitor_delivery_scope WHERE peer_id>p.peer_id),"
        "p.peer_rank+1 FROM peer_keys p WHERE p.peer_id IS NOT NULL AND p.peer_rank<4) "
        "SELECT peer_id,peer_rank FROM peer_keys WHERE peer_id IS NOT NULL ORDER BY peer_rank"
    ).fetchall()
    branches: list[str] = []
    scope_args: list[Any] = []
    for peer_row in peer_rows:
        branches.append(
            "SELECT * FROM (SELECT ? AS peer_rank,s.* FROM bridge_monitor_delivery_scope s "
            "WHERE s.peer_id=? ORDER BY s.stream_id LIMIT 21)"
        )
        scope_args.extend((int(peer_row[1]), str(peer_row[0])))
    selected = " UNION ALL ".join(branches)
    return conn.execute(
        "WITH selected AS (" + selected + "), ranked AS ("
        "SELECT s.*,r.retained_session_count,r.retained_complete,"
        "ROW_NUMBER() OVER (PARTITION BY s.peer_id ORDER BY s.stream_id) scope_rank "
        "FROM selected s LEFT JOIN bridge_session_monitor_scope r "
        "ON r.stream_id=s.stream_id AND r.peer_id=s.peer_id) "
        "SELECT s.stream_id,s.peer_id,s.not_started_count,s.may_have_started_count,s.started_count,s.terminal_count,"
        "s.measured_count,s.absent_count,s.unsupported_count,s.unknown_count,s.missing_count,s.delivery_complete,"
        "s.telemetry_complete,s.delivery_coverage_start_seq,s.telemetry_coverage_start_seq,"
        "COALESCE(SUM(d.latency_sum_ns),0),COALESCE(SUM(d.latency_count),0),"
        "COALESCE(SUM(d.latency_missing_start_count),0),COALESCE(SUM(d.latency_domain_mismatch_count),0),"
        "COALESCE(SUM(d.latency_invalid_count),0),COALESCE(SUM(d.latency_terminal_before_start_count),0),"
        "s.scope_rank,s.peer_rank,s.retained_session_count,s.retained_complete "
        "FROM ranked s LEFT JOIN bridge_monitor_delivery_day d "
        "ON d.stream_id=s.stream_id AND d.peer_id=s.peer_id AND d.terminal_day_utc>=? AND d.terminal_day_utc<=? "
        "GROUP BY s.stream_id,s.peer_id ORDER BY s.peer_rank,s.scope_rank",
        (*scope_args, start_day, end_day),
    ).fetchall() if branches else []


def recent_quota_payloads(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT payload_json FROM observations "
        "WHERE kind='quota' "
        "ORDER BY capture_seq DESC LIMIT 20"
    ).fetchall()


def activity_rows(conn: sqlite3.Connection, now: float, generation: str | None, text_on: bool) -> list[sqlite3.Row]:
    params = _activity_params(now, generation, text_on)

    def read(sql: str) -> list[sqlite3.Row]:
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if str(exc) not in (f"no such index: {_LATEST_INDEX}", f"no such index: {_SUPERSEDED_INDEX}"):
                raise
            legacy_sql = sql.replace(f" INDEXED BY {_LATEST_INDEX}", "").replace(f" INDEXED BY {_SUPERSEDED_INDEX}", "")
            return conn.execute(legacy_sql, params).fetchall()

    try:
        try:
            return read(_ACTIVITY_SQL)
        except sqlite3.OperationalError as exc:
            if not str(exc).startswith("no such table: bridge_session"):
                raise  # a store without the session tables (#412) reads the asks without the join
            return read(_ACTIVITY_SQL_NO_SESSIONS)
    except sqlite3.OperationalError as exc:
        if "no such table: bridge_claims" not in str(exc):
            raise
        return []  # no Bridge activity was ever recorded in this store


# A committed capture shares its completeness flag and ID across rows. The last row orders the report.
_QUOTA_OMISSION_JOIN = f"""
LEFT JOIN observations report ON o.kind='quota' AND o.resource_pool_ref IS NOT NULL
AND CASE WHEN json_valid(o.payload_json) THEN json_extract(o.payload_json,'$.account_scope') END
    LIKE '{QUOTA_ACCOUNT_SCOPE_PREFIX}%'
AND report.capture_seq=(
    SELECT s.capture_seq FROM observations s
    WHERE s.subject_ref=o.subject_ref AND s.kind='quota' AND s.source=o.source
      AND s.resource_pool_ref IS NOT NULL AND s.state IN ('MEASURED','ABSENT') AND s.effective_at_us<=?
      AND (s.effective_at_us,s.capture_seq)>(COALESCE(m.effective_at_us,o.effective_at_us),COALESCE(m.capture_seq,o.capture_seq))
      AND json_valid(s.payload_json) AND json_type(s.payload_json,'$.capture_complete')='true'
      AND json_type(s.payload_json,'$.quota_capture_id')='text'
      AND json_extract(s.payload_json,'$.quota_capture_id')<>''
      AND json_extract(s.payload_json,'$.account_scope')=
          CASE WHEN json_valid(o.payload_json) THEN json_extract(o.payload_json,'$.account_scope') END
    ORDER BY s.effective_at_us DESC,s.capture_seq DESC LIMIT 1
)
AND NOT EXISTS (
    SELECT 1 FROM observations member
    WHERE member.subject_ref=o.subject_ref AND member.kind='quota' AND member.source=o.source
      AND member.resource_pool_ref=o.resource_pool_ref
      AND json_valid(member.payload_json)
      AND json_extract(member.payload_json,'$.account_scope')=json_extract(report.payload_json,'$.account_scope')
      AND json_extract(member.payload_json,'$.quota_capture_id')=json_extract(report.payload_json,'$.quota_capture_id')
)
"""


def quota_evidence_rows(conn: sqlite3.Connection, ids: list[str], now: float, *,
                        scoped_history: bool = False) -> list[sqlite3.Row]:
    history = ("AND json_extract(s.payload_json, '$.account_scope')="
               "CASE WHEN json_valid(o.payload_json) THEN json_extract(o.payload_json, '$.account_scope') END "
               if scoped_history else "AND s.effective_at_us>? ")
    params = [round((now if scoped_history else now - QUOTA_MAX_AGE_SECONDS) * 1_000_000), *ids]
    omission_cols = (", report.effective_at_us AS omitted_at_us, report.capture_seq AS omitted_capture_seq "
                     if scoped_history else " ")
    return conn.execute(
        "SELECT o.observation_id, o.capture_seq, o.payload_json, m.payload_json AS prior_payload, m.state AS prior_state, "
        "m.effective_at_us AS prior_at_us, m.observed_at AS prior_observed_at, m.captured_at AS prior_captured_at, "
        "m.capture_seq AS prior_capture_seq, " + QUOTA_PROJECTION_SAMPLE_COUNT_SQL + " AS samples, "
        f"{quota_refill_sql('o')} AS pace_since, {quota_refill_sql('m')} AS prior_pace_since" + omission_cols +
        "FROM observations o LEFT JOIN observations m ON m.capture_seq=(SELECT s.capture_seq FROM observations s "
        "WHERE o.state IN ('ERROR','UNKNOWN') AND o.kind='quota' AND o.resource_pool_ref IS NOT NULL "
        "AND s.subject_ref=o.subject_ref AND s.resource_pool_ref=o.resource_pool_ref AND s.kind='quota' "
        "AND s.state IN ('MEASURED','ABSENT') AND json_valid(s.payload_json) "
        + history +
        "AND (s.effective_at_us,s.capture_seq)<(o.effective_at_us,o.capture_seq) "
        "ORDER BY s.effective_at_us DESC,s.capture_seq DESC LIMIT 1) " +
        (_QUOTA_OMISSION_JOIN if scoped_history else "") +
        "WHERE o.observation_id IN (" + ",".join("?" for _ in ids) + ")",
        params,
    ).fetchall()


def capacity_rows(conn: sqlite3.Connection, now: float, *, include_restarts: bool) -> list[sqlite3.Row]:
    return conn.execute(_CAPACITY_SQL, {**early_restart_params(round(now * 1_000_000)),
                                        "include_restarts": include_restarts}).fetchall()
