"""Project retained sessions, telemetry, and runtime binding provenance."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, cast

from peerhub.core.scalars import finite_number
from peerhub.core.peer_kinds import config_root_key, quota_config_root
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.extensions.adapters import SPECS
from peerhub.extensions.lead_sessions import agy_windows, codex_context
from peerhub.extensions.monitor_queries import (
    SESSION_PAGE_SIZE, RetainedSelection, no_bridge_monitor_tables, session_rows,
)
from peerhub.extensions.monitor_values import SAFE_MODEL, public_binding_value
from peerhub.extensions.usage_normalization import PROVIDER_USAGE_CONTRACT, usage_scope


SESSION_IDLE_SECONDS = 300
SESSION_ASK_CAP = 200  # newest asks summed per session; a longer session's sum is a lower bound
# The peers whose usage counts one ask, by the same rule that reads a stored scope label.
PER_ASK_KINDS = tuple(kind for kind in PROVIDER_USAGE_CONTRACT if usage_scope(kind, "session_cumulative") == "delivery")
SessionCursor = tuple[str, str, str, int]


class SessionPageError(ValueError):
    """A continuation cursor is invalid for the selected store."""


def evidence_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def decode_monitor_text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def workspace_generation(db_path: str) -> tuple[str | None, str | None]:
    """Return the selected store's generation and any read error."""
    path = Path(db_path).parent / "workspace.generation"
    try:
        return path.read_text(encoding="utf-8"), None
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeError):
        return None, "workspace.generation unreadable"


def session_scope_key(db_path: Path, workspace: str | Path | None) -> str:
    info = db_path.stat()
    generation, reason = workspace_generation(str(db_path))
    return evidence_digest((os.path.normcase(str(db_path)), info.st_dev, info.st_ino,
                            os.path.normcase(str(monitor_workspace(str(db_path), workspace).resolve())),
                            generation, reason))


def decode_session_cursor(cursor: str, scope_key: str) -> SessionCursor | None:
    if len(cursor) > 4096:
        return None
    try:
        data: object = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
    except (ValueError, binascii.Error, RecursionError):
        return None
    if isinstance(data, list):
        fields = cast(list[object], data)
        if len(fields) == 5:
            scope, stream, peer, handle, generation = fields
            if (scope == scope_key and isinstance(stream, str) and isinstance(peer, str) and isinstance(handle, str)
                    and type(generation) is int and 0 <= generation < 2**63):
                return stream, peer, handle, generation
    return None


def encode_session_cursor(scope_key: str, last: SessionCursor) -> str:
    return base64.urlsafe_b64encode(json.dumps([scope_key, *last], separators=(",", ":")).encode()).decode()


def decode_page_cursor(cursor: str, scope_key: str) -> int | None:
    """The history rowid a sample page cursor of this scope continues below, or None."""
    if len(cursor) > 4096:
        return None
    try:
        data: object = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
    except (ValueError, binascii.Error, RecursionError):
        return None
    if isinstance(data, list):
        fields = cast(list[object], data)
        if len(fields) == 2:
            scope, rowid = fields
            if scope == scope_key and type(rowid) is int and 0 < rowid < 2**63:
                return rowid
    return None


def encode_page_cursor(scope_key: str, rowid: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([scope_key, rowid], separators=(",", ":")).encode()).decode()


def _safe_object(raw: object) -> dict[str, Any]:
    if not isinstance(raw, str):
        return {}
    try:
        parsed: object = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return {}
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}


def current_profile(profile: object, workspace: Path) -> dict[str, Any]:
    if not isinstance(profile, str) or public_binding_value(profile) is None:
        return {"basis": "current_config", "profile": None, "fields": None, "reason": "profile_unavailable"}
    from peerhub.extensions.adapters.profiles import inspect_profile
    try:
        current = inspect_profile(profile, workspace)
    except (OSError, ValueError):
        return {"basis": "current_config", "profile": profile, "fields": None, "reason": "profile_config_unavailable"}
    return {"basis": "current_config", **current}


def monitor_workspace(db_path: str, workspace: str | Path | None) -> Path:
    if workspace is not None:
        return Path(workspace)
    database = Path(db_path).resolve()
    if database.parent.name == ".peerhub":
        return database.parent.parent
    if (database.parent / "workspace.generation").is_file():
        return database.parent
    return Path.cwd()


def context_estimate_age(observed_at: float | None, now: float | None) -> float | None:
    """Seconds since the context sample, clamped at zero for clock skew."""
    return None if observed_at is None or now is None else max(0.0, now - observed_at)


def public_telemetry(raw: object, *, handle: str, generation: int, provider: str,
                     binding: Mapping[str, object] | None = None,
                     catalog: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Validate and redact one session receipt for monitor and session inspection."""
    detail = _safe_object(raw)
    if (type(detail.get("schema_version")) is not int or detail["schema_version"] != 3
            or detail.get("handle") != handle or type(detail.get("generation")) is not int
            or detail["generation"] != generation or detail.get("provider_kind") != provider):
        return {"configured_model": None, "resolved_model": None, "observed_at": None,
                "adapter_version": None, "provider_cli_version": None, "usage": None,
                "context": {"occupancy_tokens": None, "window_tokens": None, "percent": None,
                            "source": None, "observed_at": None, "window_reported_at": None,
                            "state": "UNKNOWN", "reason": "invalid_or_missing_receipt"}}
    def model(value: object) -> str | None:
        return value if isinstance(value, str) and SAFE_MODEL.fullmatch(value) else None
    from peerhub.extensions.session_receipts import AG_CONTEXT_SOURCE, CONTEXT_SOURCE, CONTEXT_TOKENS_MAX, context_estimate
    from peerhub.extensions.usage_normalization import read_receipt
    stored_binding = detail.get("configured_binding")
    binding_matches = binding is None or (
        isinstance(stored_binding, dict) and all(cast(dict[str, Any], stored_binding).get(key) == binding.get(key)
                                                for key in ("profile", "model", "effort")))
    usage_raw: object = detail.get("usage")
    public_usage: dict[str, Any] | None = None
    if binding_matches and isinstance(usage_raw, dict):
        usage = read_receipt(cast(dict[str, Any], usage_raw), provider)
        if usage is not None:
            public_usage = {key: usage.get(key) for key in ("schema_version", "scope", "attribution", "reported", "normalized", "coverage")}
            if "factors" in usage:
                public_usage["factors"] = usage["factors"]
    occupancy, window, pct = detail.get("last_input_tokens"), detail.get("context_window"), detail.get("context_pct")
    sample_at, window_at = detail.get("observed_at"), detail.get("window_reported_at")
    estimate = context_estimate(occupancy, window) if provider == "cc" and detail.get("source") == CONTEXT_SOURCE else None
    sample_time = finite_number(sample_at, overflow_is_missing=True)
    window_time = finite_number(window_at, overflow_is_missing=True)
    eligible = binding_matches and sample_time is not None and sample_time >= 0
    estimated = (eligible and estimate is not None and finite_number(pct, overflow_is_missing=True) == estimate[2]
                 and window_time is not None and window_time >= 0)
    spec = SPECS.get(provider)
    last_call = (eligible and binding is not None and spec is not None and spec.reports_last_call_context
                 and detail.get("source") == AG_CONTEXT_SOURCE
                 and type(occupancy) is int and 0 <= occupancy <= CONTEXT_TOKENS_MAX)
    reported = (context_estimate(occupancy, window) if last_call and window_time == sample_time else None)
    last_call = last_call and (
        (window is None and pct is None and window_at is None)
        or (reported is not None and finite_number(pct, overflow_is_missing=True) == reported[2])
    )
    valid_context = estimated or last_call
    has_context = any(detail.get(key) is not None for key in
                      ("last_input_tokens", "context_window", "context_pct", "context_sample"))
    tokens, size, _ = estimate if estimate is not None and estimated else (None, None, None)
    # Validate the stored v3 receipt against its legacy integer percentage, but expose the full ratio.
    percent = tokens * 100 / size if tokens is not None and size is not None else None
    context = {"occupancy_tokens": tokens, "window_tokens": size, "percent": percent,
               "source": model(detail.get("source")),
               "observed_at": sample_at if valid_context else None,
               "window_reported_at": window_at if valid_context else None,
               "state": "ESTIMATED" if estimated else "MEASURED" if last_call else "UNKNOWN",
               "reason": (None if valid_context else "binding_mismatch" if not binding_matches else
                          "unvalidated_context_source" if has_context else "no_context_measurement")}
    if last_call:
        context["last_input_tokens"] = occupancy
        bound_model = model(binding.get("model")) if binding is not None else None
        fallback = context_estimate(occupancy, catalog.get(bound_model)) if catalog is not None and bound_model else None
        if limit := reported or fallback:
            context.update(window_tokens=limit[1], percent=limit[0] * 100 / limit[1],
                           window_source="reported" if reported else "catalog")
    return {"configured_model": model(detail.get("configured_model")), "resolved_model": model(detail.get("resolved_model")),
            "adapter_version": public_binding_value(detail.get("adapter_version")),
            "provider_cli_version": public_binding_value(detail.get("provider_cli_version")),
            "observed_at": sample_time if sample_time is not None and sample_time >= 0 else None,
            "usage": public_usage, "context": context}


def read_session_groups(conn: sqlite3.Connection, groups: list[str], output: dict[str, Any],
                        errors: dict[str, str], db_path: str, workspace: str | Path | None,
                        *, now: float | None = None, receipt_deliveries: dict[str, str] | None = None,
                        active: list[str] | None = None,
                        page: dict[str, Any] | None = None,
                        session_before: int | None = None,
                        ) -> tuple[list[dict[str, Any]], bool]:
    """Read one bounded sample for the session, usage, context and runtime groups."""
    sessions: list[dict[str, Any]] = []
    truncated = False
    sessions_total = 0
    next_before: int | None = None
    try:
        needs_sessions = bool(set(groups) & {"overview", "sessions", "usage", "context", "runtime", "peers"})
        asks: tuple[tuple[str, ...], int, float] | None = (
            (PER_ASK_KINDS, SESSION_ASK_CAP + 1, time.time() if now is None else now)
            if set(groups) & {"sessions", "usage"} else None)
        active_rows = (session_rows(conn, active=active, include_lineage=page is not None, asks=asks)
                       if needs_sessions and active else [])
        rows = (session_rows(conn, before=session_before, include_lineage=page is not None, asks=asks)
                if needs_sessions else [])
        truncated = len(rows) > SESSION_PAGE_SIZE
        if rows or active_rows:
            sessions_total = int((rows or active_rows)[0]["total_sessions"])
        elif needs_sessions and session_before is not None:
            sessions_total = int(conn.execute("SELECT COUNT(*) FROM bridge_session_history").fetchone()[0])
        ordinary = rows[:SESSION_PAGE_SIZE]
        if truncated:
            next_before = int(ordinary[-1]["page_key"])
        active_handles = {row["session_handle"] for row in active_rows}
        if page is not None:
            page.update(total=sessions_total, active=active_handles)
        read_rows = active_rows + [row for row in ordinary if row["session_handle"] not in active_handles]
        if page is not None:
            page["generations"] = {row["session_handle"]: row["workspace_generation"] for row in read_rows}
        sessions = _project_sessions(conn, read_rows, receipt_deliveries)
        if asks is not None:
            _add_session_totals(read_rows, sessions)
    except sqlite3.Error as exc:
        if not no_bridge_monitor_tables(conn, exc):
            errors["sessions"] = type(exc).__name__
    # One session sample feeds sessions, usage and context (#394): they carry the same size, truncation and total.
    sample = {"sample_size": len(sessions), "truncated": truncated, **({"sample_total": sessions_total} if truncated else {})}
    if "sessions" in groups:
        output["sessions"] = {"status": "ERROR" if "sessions" in errors else "OK",
                              "data": {"items": sessions, **sample}}
    if "usage" in groups:
        output["usage"] = {"status": "ERROR" if "sessions" in errors else "OK", "data": {"sessions": [{"handle": item["handle"], "peer_id": item["peer_id"],
                                                                        "provider": item.get("provider"),
                                                                        "generation": item["generation"], "telemetry": item["telemetry"]["usage"],
                                                                        **({"session_total": item["session_total"]} if "session_total" in item else {})}
                                                               for item in sessions], **sample}}
    if "context" in groups:
        output["context"] = {"status": "ERROR" if "sessions" in errors else "OK", "data": {"sessions": [{"handle": item["handle"], "peer_id": item["peer_id"],
                                                                          "generation": item["generation"], "context": item["telemetry"]["context"]}
                                                                 for item in sessions], **sample, "session_page": {
                                                                     "returned": len(sessions),
                                                                     "total": None if "sessions" in errors else sessions_total,
                                                                     "next_before": next_before}}}
    if "runtime" in groups:
        config_workspace = monitor_workspace(db_path, workspace)
        current_profiles: dict[str, dict[str, Any]] = {}
        runtime_sessions: list[dict[str, Any]] = []
        for item in sessions:
            binding = item["configured_binding"]
            profile = binding.get("profile")
            if isinstance(profile, str):
                if profile not in current_profiles:
                    current_profiles[profile] = current_profile(profile, config_workspace)
                profile_facts = current_profiles[profile]
            else:
                profile_facts = current_profile(profile, config_workspace)
            runtime_sessions.append({
                "handle": item["handle"], "peer_id": item["peer_id"], "provider": item["provider"],
                "configured_binding": binding, "resolved_model": item["telemetry"]["resolved_model"],
                "adapter_version": item["telemetry"]["adapter_version"],
                "provider_cli_version": item["telemetry"]["provider_cli_version"],
                "configured_binding_provenance": {
                    "basis": "session_snapshot",
                    "field_sources": {"profile": None, "model": None, "effort": None}},
                "current_profile": profile_facts,
            })
        output["runtime"] = {"status": "ERROR" if "sessions" in errors else "OK",
                              "data": {"sessions": runtime_sessions}}
    return sessions, truncated


def _project_sessions(conn: sqlite3.Connection, rows: list[sqlite3.Row],
                      receipt_deliveries: dict[str, str] | None = None) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    cx_root = quota_config_root("cx", os.environ)
    ag_root = quota_config_root("ag", os.environ)
    catalog = None
    for row in rows:
        binding = _safe_object(row["binding_json"])
        provider = str(row["runtime_kind"])
        spec = SPECS.get(provider)
        if spec is not None and spec.reports_last_call_context and catalog is None and ag_root is not None:
            catalog = agy_windows(ag_root)
        if receipt_deliveries is not None and isinstance(row["delivery_id"], str):
            receipt_deliveries[str(row["session_handle"])] = row["delivery_id"]
        telemetry = public_telemetry(row["detail"], handle=str(row["session_handle"]),
                                     generation=int(row["session_generation"]), provider=provider,
                                     binding=binding, catalog=catalog)
        if spec is not None and spec.has_rollout_context:
            telemetry["context"] = rollout_context(conn, str(row["peer_id"]), row["binding_json"],
                                                   row["vendor_session_id"], cx_root, telemetry["context"]["reason"])
        rc, fc = row["reuse_count"], row["fresh_count"]
        exec_mode = ("reused" if rc and rc > 0 else "fresh" if fc and fc > 0 else None)
        sessions.append({"handle": str(row["session_handle"]), "stream_id": str(row["stream_id"]),
                         "peer_id": str(row["peer_id"]), "generation": int(row["session_generation"]),
                         "provider": str(row["runtime_kind"]), "state": str(row["state"]),
                         "resumable": bool(row["resumable"]), "execution_mode": exec_mode,
                         "uses": None if rc is None or fc is None else int(rc) + int(fc),
                         "last_seen": float(row["last_seen"]),
                         "created_at": float(row["created_at"]), "tombstoned_at": row["tombstoned_at"],
                         "configured_binding": {key: public_binding_value(binding.get(key)) for key in ("profile", "model", "effort")},
                         "telemetry": telemetry})
    return sessions


def _add_session_totals(rows: list[sqlite3.Row], sessions: list[dict[str, Any]]) -> None:
    """Sum the asks of each session whose usage counts one ask; a session-counting receipt already is the total."""
    for row, session in zip(rows, sessions, strict=True):
        provider = session["provider"]
        if provider not in PER_ASK_KINDS:
            continue
        raw: object = row["ask_details"]
        if not isinstance(raw, str):
            continue  # this store's deliveries name no session: the latest receipt stands
        asks = cast(list[object], json.loads(raw))
        session["session_total"] = _sum_asks([public_telemetry(
            ask, handle=session["handle"], generation=session["generation"], provider=provider,
            binding=_safe_object(row["binding_json"]))["usage"] for ask in asks[:SESSION_ASK_CAP]],
            complete=len(asks) <= SESSION_ASK_CAP)


def _sum_asks(receipts: list[dict[str, Any] | None], *, complete: bool) -> dict[str, Any]:
    """Token, input and cached sums; `complete` is false when an ask adds no token count or nothing was summed."""
    tokens: list[int] = []
    cache_pairs: list[tuple[int, int]] = []
    for receipt in receipts:
        usage = receipt or {}
        # read_receipt validated the counters: each present one is a non-negative integer.
        counts: dict[str, int] = {**usage.get("reported", {}), **usage.get("normalized", {})}
        inputs = counts.get("provider_input_tokens", counts.get("input_tokens"))
        outputs = counts.get("output_tokens")
        total = counts.get("provider_total_tokens", counts.get("total_tokens"))
        if total is None and inputs is not None and outputs is not None:
            total = inputs + outputs
        if total is None:
            complete = False
        else:
            tokens.append(total)
        cached = counts.get("cached_input_tokens", counts.get("cache_read_input_tokens"))
        if inputs and cached is not None and cached <= inputs:
            cache_pairs.append((inputs, cached))
    return {"tokens": sum(tokens) if tokens else None,
            "input_tokens": sum(pair[0] for pair in cache_pairs) if cache_pairs else None,
            "cached_input_tokens": sum(pair[1] for pair in cache_pairs) if cache_pairs else None,
            "complete": complete and bool(tokens)}


def actor_context(context: dict[str, Any], now: float) -> dict[str, Any]:
    observed = context["observed_at"]
    reason = context["reason"]
    if observed is not None and observed > now:
        reason = "clock_skew"
    elif context["state"] == "MEASURED" and context["window_tokens"] is None:
        reason = "window_unknown"
    return {"tokens": context.get("last_input_tokens", context["occupancy_tokens"]),
            "window": context["window_tokens"], "percent": context["percent"], "at": observed,
            "source": context["source"], "window_source": context.get("window_source"),
            "basis": "occupancy_estimate" if context["state"] == "ESTIMATED" else "last_call_input",
            "reason": reason, "age_s": max(0.0, now - observed) if observed is not None else None}


def _peer_liveness(session: dict[str, Any], now: float, claim: str | None, in_scope: bool) -> tuple[str, str]:
    last_seen = finite_number(session["last_seen"], overflow_is_missing=True)
    if not in_scope:
        return "unknown", "none"
    if session["state"] == "LOST":
        return "lost", "stored_lost"
    if session["state"] == "TOMBSTONED" or session["tombstoned_at"] is not None:
        return "retained", "none"
    if claim == "lost":
        return "lost", "running_ask"
    if last_seen is None or last_seen > now:
        return "unknown", "none"
    if claim == "active":
        return "active", "running_ask"
    if now - last_seen <= SESSION_IDLE_SECONDS:
        return "idle", "last_seen"
    return "retained", "none"


def peer_session_actor(session: dict[str, Any], scope: str, now: float, *, running: bool = False,
                       claim: str | None = None, in_scope: bool = True) -> dict[str, Any]:
    ctx = actor_context(session["telemetry"]["context"], now)
    stream, handle, generation = session["stream_id"], session["handle"], session["generation"]
    limit, used = ctx["window"], ctx["tokens"]
    liveness, liveness_basis = _peer_liveness(session, now, claim, in_scope)
    return {
        "role": "peer", "id": evidence_digest((scope, "peer", stream, session["peer_id"], handle, generation)),
        "label": f"{session['peer_id']} {stream}", "stream_id": stream, "handle": handle, "generation": generation,
        "binding": {"provider": session["provider"], **session["configured_binding"]}, "state": session["state"],
        "used_tokens": used, "limit_tokens": limit, "percent": ctx.get("percent"),
        "basis": ctx["basis"] if used is not None else None,
        "limit_source": (ctx["window_source"] or "reported") if limit is not None else None,
        "observed_at": ctx["at"], "reason": ctx["reason"],
        "activity": {"last_seen": session["last_seen"], "running": running},
        "resume": {key: session[key] for key in ("resumable", "uses", "execution_mode")},
        "liveness": liveness, "liveness_basis": liveness_basis,
    }


@dataclass(frozen=True)
class RetainedSessionScope:
    """The selected store view and the evidence captured at its last refresh."""

    db_path: str | Path
    read_at: float
    source: str
    workspace: str | Path | None = None
    stream_id: str | None = None
    peer_id: str | None = None
    active_handles: tuple[str, ...] = ()
    lost_handles: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetainedSessionPage:
    actors: list[dict[str, Any]]
    total: int
    lost: int
    next_cursor: str | None


def read_retained_page(scope: RetainedSessionScope, cursor: str | None = None, *,
                       shown_handles: frozenset[str] = frozenset()) -> RetainedSessionPage:
    """Read a retained page scoped to this store and view.

    The frame's sample (newest first) and the retained cursor (stream order) use different orderings. If the entire next page is already
    shown, include its continuation in the same scoped read so one key can reach a new row.
    """
    db_path = Path(scope.db_path).resolve()
    generation, error = workspace_generation(str(db_path))
    if error is not None or finite_number(scope.read_at, overflow_is_missing=True) is None:
        raise SessionPageError("selected session scope is unavailable")
    actor_scope = session_scope_key(db_path, scope.workspace)
    if actor_scope != scope.source:
        raise SessionPageError("selected session scope changed since the monitor frame")
    cursor_scope = evidence_digest(("retained", actor_scope, scope.stream_id, scope.peer_id, scope.read_at,
                                    sorted(scope.active_handles), sorted(scope.lost_handles)))
    after = decode_session_cursor(cursor, cursor_scope) if cursor is not None else None
    if cursor is not None and after is None:
        raise SessionPageError("session page cursor does not match the selected session scope")
    selection = RetainedSelection(generation, scope.stream_id, scope.peer_id, scope.read_at,
                                  scope.read_at - SESSION_IDLE_SECONDS, scope.active_handles, scope.lost_handles)
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5.0, isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        conn.text_factory = decode_monitor_text
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        schema = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if schema > SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(schema, SUPPORTED_SCHEMA_VERSION))
        try:
            rows = session_rows(conn, after=after, retained=selection)
            sampled = rows[:SESSION_PAGE_SIZE]
            has_more = len(rows) > SESSION_PAGE_SIZE
            if has_more and all(row["session_handle"] in shown_handles for row in sampled):
                last = sampled[-1]
                continuation = session_rows(
                    conn, after=(last["stream_id"], last["peer_id"], last["session_handle"], last["session_generation"]),
                    retained=selection,
                )
                sampled.extend(continuation[:SESSION_PAGE_SIZE])
                has_more = len(continuation) > SESSION_PAGE_SIZE
        except sqlite3.OperationalError as exc:
            if not no_bridge_monitor_tables(conn, exc):
                raise
            rows = []
            sampled = []
            has_more = False
        sessions = _project_sessions(conn, sampled)
    if (workspace_generation(str(db_path)) != (generation, None)
            or session_scope_key(db_path, scope.workspace) != actor_scope):
        raise SessionPageError("selected session scope changed during the read")
    if not rows:
        return RetainedSessionPage([], 0, 0, None)
    lost = set(scope.lost_handles)
    actors = [peer_session_actor(row, actor_scope, scope.read_at, claim="lost" if row["handle"] in lost else None)
              for row in sessions]
    last = sessions[-1]
    next_cursor = (encode_session_cursor(cursor_scope, (last["stream_id"], last["peer_id"],
                                                        last["handle"], last["generation"]))
                   if has_more else None)
    return RetainedSessionPage(actors, int(rows[0]["total_sessions"]), int(rows[0]["total_lost"]), next_cursor)


def rollout_context(conn: sqlite3.Connection, peer: str, raw_binding: object, thread: object,
                    default_root: str | None, receipt_reason: object) -> dict[str, Any]:
    """Project context from the rollout bound to this retained session."""
    binding = _safe_object(raw_binding)
    root = _bound_codex_root(conn, peer, binding.get("codex_root_key"), default_root)
    evidence = codex_context(root, thread, binding.get("model")) if root is not None else {}
    return {
        "last_input_tokens": evidence.get("tokens"), "occupancy_tokens": None,
        "window_tokens": evidence.get("window"), "percent": evidence.get("percent"),
        "source": evidence.get("source"), "observed_at": evidence.get("at"),
        "window_reported_at": evidence.get("at") if evidence.get("window") is not None else None,
        "window_source": evidence.get("window_source"),
        "state": "MEASURED" if evidence.get("tokens") is not None else "UNKNOWN",
        "reason": evidence.get("reason", "unvalidated_context_source"
                               if receipt_reason == "unvalidated_context_source" else "missing_registration"),
    }


def _bound_codex_root(conn: sqlite3.Connection, peer: str, key: object, default: str | None) -> str | None:
    if not isinstance(key, str):
        return None
    if default is not None and config_root_key(default) == key:
        return default
    # Use only the selected peer's account binding, and verify it against the original session snapshot.
    try:
        row = conn.execute("SELECT config_root FROM account_bindings WHERE peer_id=? AND provider='cx'", (peer,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table: account_bindings" not in str(exc):
            raise
        return None
    root: object = row[0] if row else None
    return root if isinstance(root, str) and Path(root).is_absolute() and config_root_key(root) == key else None
