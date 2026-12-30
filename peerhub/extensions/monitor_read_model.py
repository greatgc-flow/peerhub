"""Assemble a grouped monitor frame from one read-only SQLite snapshot."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Collection, Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, cast

from peerhub import __version__
from peerhub.core.scalars import finite_number
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.peer_kinds import API_PEER_KINDS, peer_kind
from peerhub.extensions import monitor_activity, monitor_alerts, monitor_quota
from peerhub.extensions.adapters.common import read_cached_cli_version
from peerhub.extensions.adapters.profiles import packaged_defaults_meta
from peerhub.extensions.ask_budgets import ask_delivery_tokens
from peerhub.extensions.billing_port import billing_consumer
from peerhub.extensions.monitor_queries import (
    PEER_CAP,delivery_scope_rows, no_bridge_monitor_tables, peer_rows, recent_quota_payloads,
    session_claim_states,
    session_lead_keys,
)
from peerhub.extensions.monitor_sessions import (
    SessionPageError as SessionPageError,
    actor_context, current_profile, decode_monitor_text, decode_page_cursor, encode_page_cursor, evidence_digest,
    monitor_workspace, peer_session_actor, read_session_groups, session_scope_key, workspace_generation,
)
from peerhub.extensions.monitor_spike import read_reply_spikes
from peerhub.extensions.monitor_system import system_group
from peerhub.extensions.quota_probes.common import launch_env, real_command, resolve_sys_dir
from peerhub.extensions.quota_read_model import pool_states


EFFICIENCY_REF = re.compile(r"(lead|peer_session)-([0-9a-f]{12})-([0-9a-f]{12})-([0-9a-f]{8,64})", re.ASCII | re.IGNORECASE)


def efficiency_index(kind: str, scope_key: str, entries: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """Build a digest-prefix index for one bounded publishing sample."""
    scope = evidence_digest(scope_key)[:12]
    identities = sorted(digest for digest, _ in entries)
    sample = evidence_digest(identities)[:12]
    neighbors = {
        digest: (identities[i - 1] if i else "", identities[i + 1] if i + 1 < len(identities) else "")
        for i, digest in enumerate(identities)
    }
    actors: list[dict[str, Any]] = []
    for digest, facts in entries:
        size = next((size for size in range(8, len(digest) + 1)
                     if not any(other.startswith(digest[:size]) for other in neighbors[digest])), len(digest))
        actors.append({**facts, "kind": kind, "ref": f"{kind}-{scope}-{sample}-{digest[:size]}"})
    return {"scope": scope, "sample": sample, "actors": actors, "digests": [digest for digest, _ in entries]}


def resolve_efficiency_ref(ref: str, index: dict[str, Any]) -> dict[str, Any]:
    match = EFFICIENCY_REF.fullmatch(ref.lower())
    reason = "invalid_ref"
    if match is not None:
        kind, scope, sample, prefix = match.groups()
        if scope != index.get("scope"):
            reason = "scope_mismatch"
        elif sample != index.get("sample"):
            reason = "expired"
        else:
            matches = [actor for actor, digest in zip(index["actors"], index["digests"], strict=True)
                       if actor["kind"] == kind and digest.startswith(prefix)]
            if len(matches) == 1:
                return {"version": 1, "status": "OK", "actor": matches[0]}
            reason = "ambiguous" if matches else "expired"
    return {"version": 1, "status": "UNAVAILABLE", "reason": reason}


def _session_evidence(activity: dict[str, Any], sessions: list[dict[str, Any]], page: dict[str, Any],
                      cursor: str | None, now: float) -> dict[str, Any]:
    leads = activity["leads"]
    lead_rows: list[dict[str, Any]] = []
    for lead in leads:
        session = lead["session"]
        context: dict[str, Any] = session.get("_context_evidence", {}) if session else {}
        reason = ("no_registered_session" if session is None else "no_context_measurement")
        at = context.get("at")
        if at is not None:
            context = {**context, "age_s": max(0.0, now - at)}
            if at > now:
                context["reason"] = "clock_skew"
        lead_rows.append({"kind": "lead", "id": lead["id"], "provider": lead["tool"],
                          "active": bool(lead["running"] or (session and session.get("alive"))),
                          "context": {"tokens": None, "window": None, "percent": None, "at": None, "reason": reason} | context})
    peer_rows = [
        {"kind": "peer", "stream": row["stream_id"], "peer": row["peer_id"], "handle": row["handle"],
         "generation": row["generation"], "provider": row["provider"], "active": row["handle"] in page.get("active", ()),
         "context": actor_context(row["telemetry"]["context"], now)}
        for row in sessions
    ]
    rows = sorted(lead_rows + peer_rows, key=lambda row: not row["active"])
    read: dict[str, Any] = activity.get("leads_read") or {}
    total = len(leads) + page.get("total", 0)
    return {"items": rows, "total": total, "returned": len(rows),
            "partial": sum(row["context"].get("tokens") is None or row["context"].get("window") is None for row in rows),
            "lead_read": read, "next": cursor}


def _session_efficiency(sessions: list[dict[str, Any]], scope: str, now: float) -> dict[str, Any]:
    entries: list[tuple[str, dict[str, Any]]] = []
    for row in sessions:
        context = row["telemetry"]["context"]
        identity = evidence_digest((row["provider"], row["configured_binding"], row["handle"], row["generation"]))
        entries.append((identity, {"as_of": now, "provider": row["provider"], "generation": row["generation"],
                                   "binding": row["configured_binding"], "last_seen": row["last_seen"],
                                   "resolved_model": row["telemetry"]["resolved_model"], "turns": row["uses"],
                                   "context": actor_context(context, now)}))
    return efficiency_index("peer_session", scope, entries)


def _inspect_last_ask(conn: sqlite3.Connection, ref: str, index: dict[str, Any], sessions: list[dict[str, Any]],
                      receipt_deliveries: dict[str, str]) -> None:
    result = resolve_efficiency_ref(ref, index)
    if result["status"] != "OK":
        return
    actor = result["actor"]
    actor["last_ask"] = {"input_tokens": None, "output_tokens": None, "reason": "no_attributable_usage"}
    for row, candidate in zip(sessions, index["actors"], strict=True):
        if candidate is not actor:
            continue
        delivery = receipt_deliveries.get(row["handle"])
        usage = row["telemetry"]["usage"]
        if delivery is not None and usage is not None:
            try:
                counts = ask_delivery_tokens(conn, delivery, {"usage": usage, "provider_kind": row["provider"]})
            except sqlite3.Error:
                actor["last_ask"]["reason"] = "usage_read_error"
                return
            inputs, outputs = counts["input_tokens"], counts["output_tokens"]
            actor["last_ask"] = {"input_tokens": inputs, "output_tokens": outputs,
                                 "reason": None if inputs is not None and outputs is not None else "incomplete_ask_usage"}
        return


def _read_peer_group(conn: sqlite3.Connection, groups: list[str], output: dict[str, Any],
                     errors: dict[str, str]) -> tuple[list[dict[str, Any]], bool, int]:
    peers: list[dict[str, Any]] = []
    peer_sample_truncated = False
    peers_total = 0
    try:
        rows = peer_rows(conn) if bool(set(groups) & {"overview", "peers"}) else []
        peer_sample_truncated = len(rows) > PEER_CAP
        peers = [{"peer_id": str(row[0]), "display_name": row[1], "adapter_ref": row[2]} for row in rows[:PEER_CAP]]
        if peer_sample_truncated:  # what "showing N of M peers" needs
            peers_total = int(rows[0][3])
        if "overview" in groups:
            output["overview"] = {"status": "OK", "data": {"peers": peers, "sample_size": len(peers),
                                                                 "truncated": peer_sample_truncated,
                                                                 **({"peers_total": peers_total}
                                                                    if peer_sample_truncated else {})}}
    except sqlite3.Error as exc:
        errors["overview"] = type(exc).__name__
        if "overview" in groups:
            output["overview"] = {"status": "ERROR", "data": None}
    return peers, peer_sample_truncated, peers_total


def _read_scope_groups(conn: sqlite3.Connection, groups: list[str], output: dict[str, Any], errors: dict[str, str],
                       start_day: str, end_day: date) -> None:
    scopes: list[dict[str, Any]] = []
    scope_rows: list[sqlite3.Row] = []
    scope_truncated_peers: set[str] = set()
    try:
        needs_scopes = bool(set(groups) & {"execution", "coverage", "usage", "sessions"})
        if needs_scopes:
            scope_rows = delivery_scope_rows(conn, start_day, end_day.isoformat())
        else:
            scope_rows = []
        selected_scope_rows = [row for row in scope_rows if int(row[22]) <= 3 and int(row[21]) <= 20]
        scope_truncated_peers = {str(row[1]) for row in scope_rows
                                 if (int(row[22]) == 4 or (int(row[22]) <= 3 and int(row[21]) == 21))}
        scope_truncated = bool(scope_truncated_peers)
        for row in selected_scope_rows:
            scopes.append({"stream_id": str(row[0]), "peer_id": str(row[1]),
                           "certainty": {"not_started": int(row[2]), "may_have_started": int(row[3]),
                                         "started": int(row[4]), "terminal": int(row[5])},
                           "usage_coverage": {"terminal": int(row[5]), "measured": int(row[6]), "absent": int(row[7]),
                                              "unsupported": int(row[8]), "unknown": int(row[9]), "missing": int(row[10]),
                                              "complete": bool(row[12]), "coverage_start_seq": int(row[14])},
                           "delivery_complete": bool(row[11]),
                           "latency_30d": {"sum_ns": int(row[15]), "count": int(row[16]),
                                           "missing_start": int(row[17]), "domain_mismatch": int(row[18]),
                                           "invalid_ticks": int(row[19]), "terminal_before_start": int(row[20])},
                           "retained_session_count": row[23], "retained_complete": bool(row[24])})
        if scope_truncated:
            errors["scope_cap"] = "truncated"
    except sqlite3.Error as exc:
        if not no_bridge_monitor_tables(conn, exc):
            errors["execution"] = f"{type(exc).__name__}: {exc}"
    if "execution" in groups:
        output["execution"] = {"status": "ERROR" if "execution" in errors and errors["execution"] != "truncated" else "OK",
                               "data": {"scopes": scopes, "sample_size": len(scopes), "truncated": "scope_cap" in errors}}
    if "coverage" in groups:
        output["coverage"] = {"status": "ERROR" if "execution" in errors and errors["execution"] != "truncated" else "OK",
                              "data": {"scopes": [{"stream_id": item["stream_id"], "peer_id": item["peer_id"],
                                                    "delivery_complete": item["delivery_complete"],
                                                    "usage_coverage": item["usage_coverage"]} for item in scopes],
                                       "truncated": "scope_cap" in errors}}
    if "execution" in errors and errors["execution"] != "truncated":
        for dependent in ("overview", "sessions", "usage"):
            if dependent in groups and isinstance(output.get(dependent), dict):
                cast(dict[str, Any], output[dependent])["status"] = "ERROR"
    if "usage" in groups and isinstance(output.get("usage"), dict):
        usage_group = cast(dict[str, Any], output["usage"])
        usage_data = cast(dict[str, Any], usage_group["data"])
        usage_data["coverage_by_scope"] = [{"stream_id": item["stream_id"], "peer_id": item["peer_id"],
                                            **item["usage_coverage"]} for item in scopes]
    if "sessions" in groups and isinstance(output.get("sessions"), dict):
        sessions_group = cast(dict[str, Any], output["sessions"])
        sessions_data = cast(dict[str, Any], sessions_group["data"])
        retained: dict[str, dict[str, Any]] = {}
        for item in scopes:
            peer = str(item["peer_id"])
            entry = retained.setdefault(peer, {"value": 0, "complete": True, "reason": None, "scope_count": 0})
            entry["scope_count"] += 1
            if item["retained_session_count"] is None:
                entry.update(value=None, complete=False, reason="projection_missing")
            elif not item["retained_complete"] and entry["complete"]:
                entry.update(value=None, complete=False, reason="legacy_incomplete")
            elif entry["complete"]:
                entry["value"] += int(item["retained_session_count"])
        for peer, entry in retained.items():
            if peer in scope_truncated_peers and entry["complete"]:
                entry.update(value=None, complete=False, reason="scope_cap")
        sessions_data["retained_sessions_by_peer"] = {
            peer: {"value": item["value"], "complete": item["complete"], "reason": item["reason"]}
            for peer, item in retained.items()
        }
        if len(scope_rows) > 0 and max((int(row[22]) for row in scope_rows), default=0) > 3:
            sessions_data["peer_sample_truncated"] = True


def _assemble_peers(conn: sqlite3.Connection, db_path: str, workspace: str | Path | None,
                    peers: list[dict[str, Any]], peer_sample_truncated: bool, peers_total: int,
                    sessions: list[dict[str, Any]], truncated: bool, quota: monitor_quota.QuotaSnapshot,
                    output: dict[str, Any], errors: dict[str, str], read_at: float,
                    quota_conn: sqlite3.Connection) -> dict[str, list[str]]:
    latest_facts_report = quota.facts_report
    config_workspace = monitor_workspace(db_path, workspace)
    peer_records: list[dict[str, Any]] = []
    mapped_pools: dict[str, list[str]] = {}
    for p in peers:
        pid = p["peer_id"]
        peer_sessions = [s for s in sessions if s["peer_id"] == pid]
        s_item = max(
            peer_sessions,
            key=lambda s: (float(s.get("last_seen") or 0.0), int(s.get("generation") or 0)),
            default=None,
        )
        prof_data: dict[str, Any] | None = None
        configured_model: object = None
        configured_pools: list[str] = []
        is_mapped = False
        if s_item is not None:
            raw_binding: object = s_item.get("configured_binding")
            binding: dict[str, Any] = cast(dict[str, Any], raw_binding) if isinstance(raw_binding, dict) else {}
            prof_name = binding.get("profile")
            recorded_model = binding.get("model")
            prof_source = "unknown"
            if isinstance(prof_name, str):
                cp = current_profile(prof_name, config_workspace)
                raw_fields: object = cp.get("fields")
                fields: dict[str, Any] = cast(dict[str, Any], raw_fields) if isinstance(raw_fields, dict) else {}
                raw_model: object = fields.get("model")
                model_field: dict[str, Any] = cast(dict[str, Any], raw_model) if isinstance(raw_model, dict) else {}
                configured_model = model_field.get("value")
                model_source: object = model_field.get("source")
                raw_pools: object = fields.get("pools")
                pools_field: dict[str, Any] = cast(dict[str, Any], raw_pools) if isinstance(raw_pools, dict) else {}
                pools_val: object = pools_field.get("value")
                if isinstance(pools_val, list):
                    configured_pools = [str(x) for x in cast(list[object], pools_val)]
                if model_source and recorded_model is not None and recorded_model == configured_model:
                    prof_source = str(model_source)
                    if configured_pools:
                        is_mapped = True
            prof_data = {
                "profile": prof_name,
                "model": binding.get("model"),
                "source": prof_source,
            }

        peer_observations = [o for o in quota.observations if o["peer_id"] == pid]
        if is_mapped:
            mapped_pools[pid] = configured_pools
        q_data = monitor_quota.peer_quota(peer_observations, mapped_pools.get(pid), has_session=s_item is not None)
        sess_data: dict[str, Any] | None = None
        if s_item is not None:
            sess_data = {
                "generation": s_item.get("generation"),
                "execution_mode": s_item.get("execution_mode"),
                "resumable": s_item.get("resumable"),
            }
        ctx_data: dict[str, Any] | None = None
        if s_item is not None:
            raw_tel: object = s_item.get("telemetry")
            tel: dict[str, Any] = cast(dict[str, Any], raw_tel) if isinstance(raw_tel, dict) else {}
            raw_ctx: object = tel.get("context")
            tel_ctx: dict[str, Any] = cast(dict[str, Any], raw_ctx) if isinstance(raw_ctx, dict) else {}
            if isinstance(raw_ctx, dict):
                ctx_data = {
                    "percent": tel_ctx.get("percent"),
                    "occupancy_tokens": tel_ctx.get("occupancy_tokens"),
                    "window_tokens": tel_ctx.get("window_tokens"),
                    "observed_at": tel_ctx.get("observed_at"),  # the end of the ask the estimate belongs to
                    "state": tel_ctx.get("state"),
                }
        kind = peer_kind(p["adapter_ref"], pid)
        peer_record = {
            "peer_id": pid,
            "provider_kind": kind,
            "quota": q_data,
            "profile": prof_data,
            "session": sess_data,
            "context": ctx_data,
        }
        if kind in API_PEER_KINDS and (billing := billing_consumer()) is not None:
            peer_record["billing"] = billing.peer_billing(conn, pid, kind, read_at)
        peer_records.append(peer_record)
    defaults_meta = packaged_defaults_meta()
    if latest_facts_report is None:
        try:
            f_rows = recent_quota_payloads(quota_conn)
            for (f_str,) in f_rows:
                if not f_str or "facts_report" not in f_str:
                    continue
                try:
                    data_obj: object = json.loads(f_str)
                    if isinstance(data_obj, dict):
                        rep_val: object = cast(dict[str, Any], data_obj).get("facts_report")
                        if isinstance(rep_val, dict):
                            latest_facts_report = cast(dict[str, Any], rep_val)
                            break
                except (ValueError, TypeError):
                    continue
        except (sqlite3.Error, ValueError, TypeError):
            pass
    output["peers"] = {
        "status": "ERROR" if "sessions" in errors else "OK",
        "data": {
            "peers": peer_records,
            "sample_size": len(peer_records),
            "truncated": truncated or peer_sample_truncated,
            "session_sample_truncated": truncated,
            "peer_sample_truncated": peer_sample_truncated,
            **({"peers_total": peers_total} if peer_sample_truncated else {}),
            "defaults_revision": defaults_meta.get("defaults_revision"),
            "observed_at": defaults_meta.get("observed_at"),
        },
    }
    quota.facts_report = latest_facts_report
    return mapped_pools


def _current_version_facts(stored: dict[str, Any], sys_dir: Path | None) -> dict[str, Any]:
    """Keep stored pool checks and compare current CLI evidence with the current defaults."""
    versions = packaged_defaults_meta()["observed_versions"]
    raw_checks, raw_dates, raw_reasons = (stored.get(key) for key in ("checks", "check_dates", "reasons"))
    checks = dict(cast(dict[str, str], raw_checks)) if isinstance(raw_checks, dict) else {}
    dates = dict(cast(dict[str, str], raw_dates)) if isinstance(raw_dates, dict) else {}
    reasons = {reason for reason in cast(list[object], raw_reasons) if isinstance(reason, str)
               and not reason.endswith(": version_drift")} if isinstance(raw_reasons, list) else set[str]()
    installed: dict[str, str | None] = {}
    for peer, expected in versions.items():
        key = f"{peer}_version"
        try:
            command = real_command(peer, resolve_sys_dir(sys_dir))
            version = read_cached_cli_version(command, launch_env(peer)) if command else None
        except (OSError, RuntimeError, ValueError):
            version = None
        dates.pop(key, None)
        current = version.version if version is not None and version.failure is None else None
        installed[peer] = current
        if current is None:
            checks[key] = "unknown"
            continue
        checks[key] = "ok" if current == expected else "drift"
        if version is not None and version.cached_at is not None:
            dates[key] = datetime.fromtimestamp(version.cached_at, timezone.utc).date().isoformat()
        if current != expected:
            reasons.add(f"{peer}: version_drift")
    status = "needs_recheck" if reasons else "ok" if checks and all(value == "ok" for value in checks.values()) else "unverified"
    version_dates = [dates[key] for peer in versions if (key := f"{peer}_version") in dates and checks[key] == "ok"]
    return {**stored, "status": status, "reasons": sorted(reasons), "checks": checks, "check_dates": dates,
            "checked_at": max(version_dates, default=None), "installed_versions": installed, "observed_versions": versions}


def _context_actors(sessions: list[dict[str, Any]], activity: dict[str, Any] | None,
                    scope: str, now: float, active_handles: Collection[str], *,
                    claims: dict[str, str], running_leads: dict[str, bool | None], generations: dict[str, str | None],
                    handle_leads: Mapping[str, str] | None = None,
                    lineage: tuple[str | None, str | None]) -> list[dict[str, Any]]:
    actors: list[dict[str, Any]] = []
    owners: dict[str, dict[str, Any]] = {}
    for lead in (activity or {}).get("leads", []):
        session: dict[str, Any] = lead.get("session") or {}
        evidence: dict[str, Any] = session.get("_context_evidence") or {}
        used = evidence.get("tokens", session.get("context_tokens"))
        limit = evidence.get("window", session.get("context_window"))
        alive = session.get("alive")
        active_at = finite_number(session.get("active_at"), overflow_is_missing=True)
        registered = bool(session) and evidence.get("reason") not in (
            "missing_registration", "ambiguous_registration", "thread_index_unavailable", "thread_index_schema", "thread_mismatch",
        )
        caller_alive = running_leads.get(lead["_key"])
        running = lead["_key"] in running_leads and caller_alive is not False
        observed_alive = alive is True or (alive is None and caller_alive is True)
        if registered and observed_alive and (active_at is None or active_at <= now):
            lead_liveness = "active" if running else "idle"
        else:
            lead_liveness = "retained" if alive is False else "unknown"
        owners[lead["_key"]] = {"id": evidence_digest((scope, "lead", lead["_key"])), "label": lead.get("label")}
        actors.append({
            "role": "lead", "id": owners[lead["_key"]]["id"], "label": lead.get("label"),
            "binding": {"provider": session.get("tool", lead.get("tool")), "model": session.get("model")},
            "state": session.get("state") or ("unknown" if session else "unregistered"),
            "used_tokens": used, "limit_tokens": limit,
            "percent": evidence.get("percent", session.get("context_pct")),
            "basis": evidence.get("basis", "estimate") if used is not None else None,
            "limit_source": evidence.get("window_source", "catalog") if limit is not None else None,
            "observed_at": evidence.get("at", session.get("context_at")),
            "reason": ("clock_skew" if evidence.get("at") is not None and evidence["at"] > now else
                       evidence.get("reason")) or ("no_registered_session" if not session else
                      "no_context_measurement" if used is None else "window_unknown" if limit is None else None),
            "activity": {"last_seen": session.get("active_at"), "running": lead.get("running"),
                         "last_ask_at": lead.get("last_ask_at"), "alive": session.get("alive")},
            "resume": None, "liveness": lead_liveness,
            "liveness_basis": "caller_process" if lead_liveness in ("active", "idle") else "none",
        })
    generation, lineage_error = lineage
    for session in sessions:
        handle = session["handle"]
        in_scope = lineage_error is None and (generation is None or generations.get(handle) == generation)
        actor = peer_session_actor(session, scope, now, running=handle in active_handles,
                                   claim=claims.get(handle), in_scope=in_scope)
        owner = owners.get((handle_leads or {}).get(handle, ""))
        actor["lead"] = dict(owner) if owner is not None else None
        actors.append(actor)
    return sorted(actors, key=lambda actor: not (actor["activity"].get("running") or actor["activity"].get("alive")))


def render_monitor_frame(db_path: str, groups: list[str], *, read_at: float | None = None,
                         trace_callback: Callable[[str], None] | None = None,
                         workspace: str | Path | None = None, human: bool = False, sys_dir: Path | None = None,
                         liveness: Callable[..., object] | None = None,
                         process_probe: Callable[[int], object] | None = None,
                         lead_reader: monitor_activity.LeadReader | None = None,
                         efficiency: bool = False, inspect_ref: str | None = None,
                         session_after: str | None = None,
                         sample_system: bool = True, session_before: str | None = None,
                         observation_db: str | None = None, load: Mapping[str, object] | None = None,
                         decision_evidence: bool = False,
                         activity_reader: Mapping[str, object] | None = None,
                         quota_scope: Callable[[str], str | None] | None = None,
                         ) -> dict[str, Any]:
    """Read grouped monitor facts using query-only SQLite transactions.

    An optional observation store supplies quota and account evidence. A supplied lead reader
    runs after the transactions end and uses the selected work store's caller evidence.
    """
    import time
    now = time.time() if read_at is None else read_at
    end_day = datetime.fromtimestamp(now, timezone.utc).date()
    start_day = (end_day - timedelta(days=29)).isoformat()
    database = Path(db_path).resolve()
    retained_source = _retained_source(database, workspace) if human and "context" in groups else None
    conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    # A stored "\ud800" escape makes json_extract return invalid UTF-8; decode it with U+FFFD instead of failing the fetch.
    conn.text_factory = decode_monitor_text
    quota_conn = conn
    output: dict[str, Any] = {}
    inspection: dict[str, Any] = {}
    errors: dict[str, str] = {}
    select_count = 0
    try:
        conn.execute("PRAGMA query_only=ON")
        if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise sqlite3.OperationalError("read-only monitor connection unavailable")
        conn.execute("BEGIN")
        schema = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if schema > SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(schema, SUPPORTED_SCHEMA_VERSION))
        def trace(statement: str) -> None:
            nonlocal select_count
            if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                select_count += 1
            if trace_callback is not None:
                trace_callback(statement)
        conn.set_trace_callback(trace)
        if observation_db is not None and Path(observation_db).resolve() != Path(db_path).resolve():
            quota_conn = sqlite3.connect(Path(observation_db).resolve().as_uri() + "?mode=ro", uri=True,
                                         timeout=5.0, isolation_level=None)
            quota_conn.row_factory = sqlite3.Row
            quota_conn.text_factory = decode_monitor_text
            quota_conn.execute("PRAGMA query_only=ON")
            quota_conn.execute("BEGIN")
            quota_schema = int(quota_conn.execute("PRAGMA user_version").fetchone()[0])
            if quota_schema > SUPPORTED_SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(quota_schema, SUPPORTED_SCHEMA_VERSION))
            quota_conn.set_trace_callback(trace)
        peers, peer_sample_truncated, peers_total = _read_peer_group(conn, groups, output, errors)
        text_on = inspect_ref is None and os.environ.get("PEERHUB_MONITOR_TEXT", "").strip().lower() != "off"
        activity_data = (monitor_activity.read_activity_group(conn, db_path, now, human=human, text_on=text_on,
                                                              liveness=liveness, process_probe=process_probe,
                                                              output=output, errors=errors, reader=activity_reader)
                         if "activity" in groups else None)
        active: list[str] = activity_data.pop("_active_deliveries", []) if activity_data is not None else []
        # a8 needs the family's drift state, so only a read with the facts source (capacity or peers) takes the one spike read.
        spikes, spike_state = (read_reply_spikes(conn, now)
                               if activity_data is not None and set(groups) & {"capacity", "peers"} else (None, "not_selected"))
        if spike_state == "error":
            errors["spikes"] = "DatabaseError"  # disclosed as an a6 store alert and alert_sources.spikes=error
        session_page: dict[str, Any] | None = {} if "context" in groups else None
        session_scope = session_scope_key(Path(db_path).resolve(), workspace) if "context" in groups else None
        cursor = session_before if session_before is not None else session_after
        before: int | None = None
        if cursor is not None:
            before = decode_page_cursor(cursor, session_scope) if session_scope is not None else None
            if before is None:
                raise SessionPageError("session page cursor does not match the selected store")
        receipt_deliveries: dict[str, str] | None = {} if inspect_ref is not None and "context" in groups else None
        sessions, truncated = read_session_groups(conn, groups, output, errors, db_path, workspace,
                                                  now=now, receipt_deliveries=receipt_deliveries, active=active,
                                                  page=session_page, session_before=before)
        _read_scope_groups(conn, groups, output, errors, start_day, end_day)
        quota_options = {"quota_scope": quota_scope} if quota_scope is not None else {}
        quota = monitor_quota.read_quota_groups(quota_conn, groups, output, errors, now, **quota_options)
        mapped_pools = (_assemble_peers(conn, db_path, workspace, peers, peer_sample_truncated, peers_total,
                                      sessions, truncated, quota, output, errors, now, quota_conn) if "peers" in groups else {})
        context_activity = activity_data
        if "context" in output and "activity" not in groups and lead_reader is not None:
            context_activity = monitor_activity.read_activity_group(
                conn, db_path, now, human=False, text_on=False, liveness=liveness, process_probe=process_probe,
                output={}, errors={})
        claims = (context_activity or {}).pop("_session_claims", {})
        running_leads = (context_activity or {}).pop("_running_leads", {})
        ask_leads = (context_activity or {}).pop("_session_leads", {})
        claim_states: dict[str, str] = {}
        handle_leads: dict[str, str] = {}
        if "context" in output and (claims or ask_leads) and "sessions" not in errors:
            try:
                claim_states = session_claim_states(conn, claims)
                handle_leads = session_lead_keys(conn, ask_leads)
            except sqlite3.Error as exc:
                if not no_bridge_monitor_tables(conn, exc):
                    errors["context"] = type(exc).__name__
                    output["context"]["status"] = "ERROR"
        store_data: dict[str, int | None] = {"schema_version": schema, "database_size_bytes": None}
        try:
            store_data["database_size_bytes"] = Path(db_path).stat().st_size
        except OSError as exc:
            if "store" in groups:
                errors["store"] = type(exc).__name__
        if "store" in groups:
            output["store"] = ({"status": "ERROR", "data": None} if "store" in errors
                               else {"status": "OK", "data": store_data})
        if "overview" in groups and isinstance(output.get("overview"), dict):
            overview = cast(dict[str, Any], output["overview"])
            overview_data = cast(dict[str, Any], overview["data"])
            overview_data["session_sample_size"] = len(sessions)
            overview_data["session_sample_truncated"] = truncated
        if "sessions" in errors or ("execution" in errors and errors["execution"] != "truncated"):
            for dependent in ("overview", "peers", "sessions", "usage", "context", "runtime"):
                if dependent in groups and isinstance(output.get(dependent), dict):
                    cast(dict[str, Any], output[dependent])["status"] = "ERROR"
        for _group_id, raw_group in output.items():
            group = cast(dict[str, Any], raw_group)
            data_obj: object = group.get("data")
            data = cast(dict[str, Any], data_obj) if isinstance(data_obj, dict) else {}
            is_truncated = bool(data.get("truncated", False) or data.get("session_sample_truncated", False)
                                or data.get("peer_sample_truncated", False))
            group_status = str(group.get("status", "ERROR"))
            sample_size = data.get("sample_size")
            if sample_size is None:
                sample_size = next((len(cast(list[Any], value)) for value in data.values() if isinstance(value, list)), None)
            group["coverage"] = {
                "read": "unavailable" if group_status == "ERROR" else "partial" if is_truncated else "complete",
                "sample_size": sample_size, "truncated": is_truncated,
                "reason": "query_error" if group_status == "ERROR" else "sample_cap" if is_truncated else None,
            }
        human_observations, quota_age = [], {}
        decision_errors: dict[str, str] = {}
        if human or decision_evidence and set(groups) & {"capacity", "peers"}:
            try:
                human_observations, quota_age = monitor_quota.read_human_quota(
                    quota_conn, groups, quota.observations, now, **quota_options)
            except sqlite3.Error as exc:
                (errors if human else decision_errors)["capacity"] = type(exc).__name__
        scope = None
        if efficiency and ("activity" in groups or "context" in groups):
            try:
                scope = session_scope_key(Path(db_path).resolve(), workspace)
            except OSError:
                inspection["reason"] = "scope_unavailable"
        if scope is not None and "context" in output and "sessions" not in errors:
            index = _session_efficiency(sessions, scope, now)
            inspection["peer_session"] = index
            if inspect_ref is not None and receipt_deliveries is not None:
                _inspect_last_ask(conn, inspect_ref, index, sessions, receipt_deliveries)
            for item, actor in zip(output["context"]["data"]["sessions"], index["actors"], strict=True):
                item["_efficiency_ref"] = actor["ref"]
        conn.execute("ROLLBACK")
        if quota_conn is not conn:
            quota_conn.execute("ROLLBACK")
        if sample_system and "system" in groups:
            output["system"] = system_group(db_path, load=load) if load is not None else system_group(db_path)
        if quota.facts_report is not None:
            quota.facts_report = _current_version_facts(quota.facts_report, sys_dir)
        if "peers" in groups:
            output["peers"]["data"]["facts_report"] = quota.facts_report

        def inspect_leads(leads: list[dict[str, Any]]) -> None:
            assert scope is not None
            entries: list[tuple[str, dict[str, Any]]] = []
            for lead in leads:
                context = dict(lead.get("_context_evidence", {"tokens": None, "reason": "no_context_measurement"}))
                if context.get("at") is not None and context["at"] > now:
                    context["reason"] = "clock_skew"
                entries.append((lead["key"], {"as_of": now, "context": context,
                                               "growth_per_call": lead.get("context_growth"),
                                               "growth_intervals": lead.get("context_growth_intervals")}))
            index = efficiency_index("lead", scope, entries)
            inspection["lead"] = index
            for lead, actor in zip(leads, index["actors"], strict=True):
                lead["_efficiency_ref"] = actor["ref"]

        if context_activity is not None:  # only when activity was read, after the read transaction
            monitor_activity.merge_activity_leads(context_activity, lead_reader, now=now, text_on=text_on,
                                                  process_probe=process_probe,
                                                  context_evidence=True,
                                                  inspect=inspect_leads if scope is not None and activity_data is not None else None)
            lead_read = context_activity["leads_read"]
            from peerhub.extensions.monitor_view_model import lead_tally

            context_activity["_lead_tally"] = lead_tally(context_activity, running_leads, now)
            if activity_data is not None and scope is not None and lead_read is not None and lead_read["state"] == "error" and not inspection["lead"]["actors"]:
                inspection.pop("lead")
                inspection["reason"] = "lead_read_error"
        if "context" in output:
            actor_scope = session_scope
            if actor_scope is None:
                try:
                    actor_scope = session_scope_key(Path(db_path).resolve(), workspace)
                except OSError:
                    actor_scope = evidence_digest((db_path, str(workspace)))
            context_data = output["context"]["data"]
            active_handles = session_page.get("active", ()) if session_page is not None else ()
            context_data["actors"] = _context_actors(
                sessions, context_activity, actor_scope, now, active_handles, claims=claim_states, running_leads=running_leads,
                handle_leads=handle_leads,
                generations=(session_page or {}).get("generations", {}), lineage=workspace_generation(str(Path(db_path).resolve())),
            )
            context_data["lead_coverage"] = context_activity.get("leads_read") if context_activity else None
            if activity_data is None and context_activity is not None:
                context_data["_lead_tally"] = context_activity["_lead_tally"]
            if session_page is not None and session_scope is not None:
                page_data = context_data["session_page"]
                if page_data["next_before"] is not None:
                    page_data["next_before"] = encode_page_cursor(session_scope, page_data["next_before"])
                if "activity" in groups:
                    context_data["session_evidence"] = _session_evidence(
                        activity_data or {"leads": []}, sessions, session_page, page_data["next_before"], now)
            if retained_source != actor_scope or "context" in errors or "sessions" in errors:
                retained_source = None
        if activity_data is not None:
            for lead in activity_data["leads"]:
                lead.pop("_key", None)
                if not human and lead["session"] is not None:
                    lead["session"].pop("_context_evidence", None)
        capacity_ok = bool(set(groups) & {"capacity", "peers"}) and "capacity" not in errors
        pools = (pool_states(quota.observations, quota.last_known, now, quota.sample_counts)
                 if capacity_ok else None)
        alert_sources = monitor_alerts.alert_source_status(groups, errors, activity_data, quota, pools, spike_state)
        alerts = monitor_alerts.build_alerts(asks=activity_data["asks"] if activity_data else None, pools=pools,
                                             accounts=quota.accounts if capacity_ok else None,
                                             facts_report=quota.facts_report if capacity_ok else None,
                                             failures=[(key, str(value).split(":")[0]) for key, value in errors.items()
                                                       if key != "scope_cap"],
                                             now=now, spikes=spikes)
        if retained_source is not None and retained_source != _retained_source(database, workspace):
            retained_source = None
        # The live loop pages the retained sessions of this read with `read_retained_page` (design 08 D3 load_more).
        retained_scope = None if retained_source is None else {
            "source": retained_source, "read_at": now,
            "active_handles": sorted(str(handle) for handle in (session_page or {}).get("active", ())),
            "lost_handles": sorted(handle for handle, state in claim_states.items() if state == "lost")}
        return {"schema_version": "2.0", "status": "PARTIAL" if errors else "OK", "read_at": now,
                "groups": output, "store": store_data, "errors": errors, "alert_sources": alert_sources, "alerts": alerts,
                "min_quota": monitor_quota.min_quota(pools) if pools is not None else None, "query_families": select_count,
                **({"_efficiency": inspection} if efficiency else {}),
                **({"_retained_session_source": retained_source,
                    "_retained_session_scope": retained_scope} if retained_source is not None else {}),
                **({"_decision_read_errors": decision_errors} if decision_errors else {}),
                **({"_peerhub_version": __version__, "_human_peer_pools": mapped_pools, **quota_age} if human else {}),
                **({"_human_observations": human_observations, "_human_quota_accounts": quota.accounts}
                   if human or decision_evidence else {})}
    finally:
        if quota_conn is not conn:
            quota_conn.close()
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()


def _retained_source(db_path: Path, workspace: str | Path | None) -> str | None:
    if workspace_generation(str(db_path))[1] is None:
        try:
            return session_scope_key(db_path, workspace)
        except OSError:
            pass
    return None
