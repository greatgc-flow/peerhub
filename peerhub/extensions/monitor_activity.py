"""Project monitor ask activity, caller liveness, and lead summaries."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
import time
from collections import Counter
from typing import Any, Callable, Mapping, cast

from peerhub.core.monitor_groups import LEAD_CONTEXT_MARK_PCT
from peerhub.core.peer_kinds import config_root_key, quota_config_root
from peerhub.core.scalars import finite_number
from peerhub.extensions.adapters import SPECS
from peerhub.extensions.caller import MINE, caller_facts, caller_relation
from peerhub.extensions.diag_running import read_stall
from peerhub.extensions.liveness import ORPHAN_RUNNING, PROCESSES_DEAD, ask_alive, ask_process_state
from peerhub.extensions.monitor_queries import (
    ACTIVITY_SCOPE_CAP,
    ALERT_WINDOW_S,
    PRESTART_KINDS,
    START_KINDS,
    SUPERSEDED_CAP,
    TEXT_MAX_CHARS,
    activity_rows,
)
from peerhub.extensions.monitor_sessions import public_telemetry, rollout_context, workspace_generation as _workspace_generation
from peerhub.extensions.monitor_values import (
    activity_lines,
    display_text,
    fit_line,
    iso_seconds,
    public_binding_value,
)


LONG_TEXT = "(long text)"

_ERROR_KINDS = ("prespawn_failure", "request_rejected", "refusal_detected", "control_halt", "session_unavailable")  # certainly not run
_UNSURE_KINDS = ("no_terminal", "start_uncertain", "session_tainted", "invocation_unresolved_recovered", "fenced_before_invoke",
                 "fenced_mid_delivery", "stale_terminal_callback", "terminal")  # plus every runtime_* kind: the provider may have run
BAD_ASK_STATES = ("empty", "error", "unsure")


def _this_host() -> str | None:
    """The `host` value of a caller row written on this machine (frozen caller schema v1); the writer's helper when present."""
    try:
        from peerhub.extensions.caller import host_id
        return host_id()
    except ImportError:
        return f"{platform.node()}|{sys.platform}"[:255]


def _this_ns() -> str | None:
    try:
        from peerhub.extensions.caller import pid_namespace
        return pid_namespace()
    except ImportError:
        pass
    if not sys.platform.startswith("linux"):
        return "-"
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


def _process_created(pid: int) -> float | str | None:
    """Creation time of `pid` on this host, None when no such process exists, "denied" when it cannot be read."""
    try:
        import psutil  # pyright: ignore[reportMissingModuleSource]
    except ImportError:
        return "denied"
    try:
        return float(psutil.Process(pid).create_time())
    except psutil.NoSuchProcess:
        return None
    except (psutil.Error, OSError, ValueError, OverflowError):
        return "denied"


def _caller(raw: object) -> tuple[dict[str, Any] | None, bool]:
    """A valid caller detail (frozen schema v1) or None; the flag says a row was present but unreadable."""
    if raw is None:
        return None, False
    try:
        parsed: object = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):  # RecursionError: a deeply nested detail
        return None, True
    if not isinstance(parsed, dict):
        return None, True
    item = cast(dict[str, Any], parsed)
    optional_text = ("session", "ns", "batch", "task")
    pid, created = item.get("ask_pid"), item.get("ask_created")
    valid = (item.get("v") == 1 and item.get("tool") in ("cc", "cx", "?") and isinstance(item.get("label"), str) and item["label"]
             and isinstance(item.get("host"), str) and item["host"]
             and all(item.get(key) is None or isinstance(item.get(key), str) for key in optional_text)
             and isinstance(pid, int) and not isinstance(pid, bool) and pid > 0
             and (created is None or (isinstance(created, (int, float)) and not isinstance(created, bool))))
    if not valid:
        return None, True
    item["ask_created"] = finite_number(created, overflow_is_missing=True)  # a non-finite or overflowing creation time is unknown (None)
    return item, False


def _lead(caller: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    """A caller's lead; `key` (the full digest) groups and merges leads and is removed before output (#376 C8)."""
    session = caller.get("session")
    basis = session if session else f"{caller['host']}:{caller['ask_pid']}:{caller.get('ask_created')}"
    native = "codex_root_key" in caller
    if native:
        basis = repr(("cx", caller["host"], caller.get("ns"), caller.get("codex_root_key"), session or basis))
    key = hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest()  # a lone surrogate never raises
    lead = {"label": display_text(caller["label"], 40, secrets) or "?", "tool": caller["tool"], "id": key[:8], "key": key}
    if native:
        lead["_codex_registration"] = (session, caller.get("codex_root_key")) if _local_process_domain(caller) else None
    return lead


def _local_process_domain(caller: dict[str, Any]) -> bool:
    namespace = caller.get("ns")
    return caller["host"] == _this_host() and namespace is not None and namespace == _this_ns()


def _binding_fields(binding: object) -> tuple[str | None, str | None, str | None]:
    from peerhub.extensions.diag_running import _profile  # pyright: ignore[reportPrivateUsage]
    if not isinstance(binding, str) or not binding:
        return None, None, None
    parts = binding.split("#", 1)[0].split("/")
    model, effort = (parts[1], parts[2]) if len(parts) == 3 else (parts[0], parts[1]) if len(parts) == 2 else (None, None)
    return public_binding_value(_profile(binding)), public_binding_value(model), public_binding_value(effort)


def _liveness_of(caller: dict[str, Any], liveness: Callable[..., object] | None,
                 probe: Callable[[int], object]) -> tuple[bool | None, str | None]:
    alive: object = None
    pid = caller.get("caller_pid", caller["ask_pid"])
    created = caller.get("caller_created", caller.get("ask_created"))
    if liveness is not None:
        try:
            if liveness is ask_alive:
                stable = caller.get("caller_identity", caller.get("ask_identity"))
                alive = ask_alive(caller["host"], caller.get("ns"), pid, created, stable=stable)
            else:
                alive = liveness(caller["host"], caller.get("ns"), pid, created)
        except Exception:  # noqa: BLE001 - liveness is a best-effort source: any failure is "unknown", never a group error
            alive = None
    if isinstance(alive, bool):
        return alive, None
    if caller["host"] != _this_host():
        return None, "other host"
    here = _this_ns()
    if caller.get("ns") is None or here is None or caller.get("ns") != here:
        return None, "other namespace"
    if liveness is None or created is None:
        return None, "not accessible"
    try:
        found = probe(int(pid))
    except Exception:  # noqa: BLE001 - see above
        found = "denied"
    return None, "pid reused or clock stepped" if finite_number(found, overflow_is_missing=True) is not None else "not accessible"


def _ask_row(conn: sqlite3.Connection, r: sqlite3.Row, now: float, *, cx_root: str | None,
             generation: str | None, gen_reason: str | None, tick: float, human: bool, text_on: bool, secrets: list[str],
             liveness: Callable[..., object] | None, probe: Callable[[int], object]) -> dict[str, Any] | None:
    from peerhub.extensions.diag_running import _started_at  # pyright: ignore[reportPrivateUsage]
    reasons: list[str] = []
    superseded = bool(r["sup"])
    expires_at = float(r["expires_at"])
    live = expires_at > now
    gen_match = r["claim_generation"] == r["c_generation"]
    last = r["last_kind"] if isinstance(r["last_kind"], str) else None
    note: str | None = None
    caller, caller_bad = _caller(r["caller_detail"])
    if caller_bad:
        reasons.append("caller unreadable")
    if superseded:
        state, note = "unsure", "superseded"
    elif r["abandonment"] is not None and r["result_ok"] is None:
        state, note = PROCESSES_DEAD, "result may be lost"
    elif r["certainty"] == "MAY_HAVE_STARTED":
        state = "unsure"
        note = last if last is not None and (last in _UNSURE_KINDS or last.startswith("runtime_")) else "may have started"
    elif r["result_ok"] == 0:
        state = "unsure"
        reasons.append("result unreadable")
    elif r["result_ok"] == 1:
        if r["error_type"] not in (None, "null"):
            state, note = "error", display_text(r["error_code"], 40, secrets) or "error"
        elif r["reply_verification"] == "incomplete" or (
                r["reply_verification"] == "unverified"
                and (r["reply_nonblank"] or r["response_type"] not in (None, "null", "text"))):
            state, note = "error", f"{r['reply_verification']} reply"
        elif (r["empty_type"] == "true" or r["response_type"] in (None, "null")
              or (r["response_type"] == "text" and not r["reply_nonblank"])):
            state = "empty"
            denied: list[str] = []
            if isinstance(r["denied_json"], str):
                try:
                    raw_denied: object = json.loads(r["denied_json"])
                except (ValueError, RecursionError):
                    raw_denied = None
                if isinstance(raw_denied, list):
                    denied = [shown for shown in (display_text(item, 40, secrets) for item in cast(list[object], raw_denied)) if shown]
            note = fit_line("denied: " + ", ".join(denied), 120) if denied else None
        else:
            state = "ok"
    elif last in _ERROR_KINDS:
        state, note = "error", last
    elif last is not None and (last in _UNSURE_KINDS or last.startswith("runtime_")):
        state, note = "unsure", display_text(last, 40, secrets)
    elif last is None or last in START_KINDS or last in PRESTART_KINDS:
        if not r["wsgen_match"]:  # a claim of another workspace generation (a restored store), live or expired: never a2
            state, note = "unsure", "other generation"
        elif live:
            state, note = (("unsure", "generation unknown") if gen_reason else
                           ("unsure", "claim taken") if not gen_match else ("run", None))
        elif last in START_KINDS:
            state = "overdue"
        elif last is None:
            state, note = "unsure", "no evidence"
        else:
            state, note = "error", "not started"
    else:
        state, note = "unsure", display_text(last, 40, secrets)
    lease_based = state in ("run", "overdue")
    may_have_orphan = (r["result_ok"] is None and r["abandonment"] is None and r["provider_detail"] is not None
                       and (r["certainty"] in ("STARTED", "MAY_HAVE_STARTED") or last in START_KINDS))
    process_state = None
    if (((lease_based and gen_match) or may_have_orphan) and r["wsgen_match"] and gen_reason is None
            and (liveness is None or (caller is not None and "caller_pid" in caller))):
        process_state = ask_process_state(r["caller_detail"], r["provider_detail"])
        if process_state == PROCESSES_DEAD and lease_based:
            state, note = PROCESSES_DEAD, "result may be lost"
        elif process_state == ORPHAN_RUNNING:
            state, note = ORPHAN_RUNNING, "provider process still alive"
    # An overdue row is in the running set only for ALERT_WINDOW_S after its lease expired; then it is an ended (bad) row.
    open_row = state in ("run", ORPHAN_RUNNING) or (state == "overdue" and expires_at >= now - ALERT_WINDOW_S)
    peer = display_text(r["peer_id"], 64, secrets) or "?"
    lead = _lead(caller, secrets) if caller is not None and r["wsgen_match"] else None
    local_lead = caller is not None and _local_process_domain(caller)
    if not r["is_detail"]:
        return {"state": state, "peer": peer, "lead": lead,
                "alive": _liveness_of(caller, liveness or ask_alive, probe)[0] if caller is not None and local_lead and state == "run" else None,
                "_local_lead": local_lead, "_delivery": r["delivery_id"] if r["wsgen_match"] else None} if open_row else None

    try:
        started_at = _started_at(r["start_detail"])
    except (OverflowError, RecursionError):  # an integer of 2**1024 or more; a deeply nested detail
        started_at = None
    if r["start_detail"] is not None and started_at is None:
        reasons.append("start time unreadable")
    terminal_at = iso_seconds(r["terminal_at"])
    ended_at: float | None = None
    ended_exact: bool | None = None
    if not open_row:
        if state == PROCESSES_DEAD:
            ended_at, ended_exact = now, False  # observed dead by this time; exact exit time is unknown
            if isinstance(r["abandonment"], str):
                try:
                    end_detail: object = json.loads(r["abandonment"])
                    if isinstance(end_detail, dict):
                        observed = finite_number(cast(dict[str, object], end_detail).get("observed_at_s"), overflow_is_missing=True)
                        if observed is not None:
                            ended_at = observed
                except (ValueError, RecursionError):
                    pass
        elif terminal_at is not None:
            ended_at, ended_exact = terminal_at, True
        elif not live:  # the release time of the claim: exact for the claim that ran it, else the latest possible end
            ended_at, ended_exact = expires_at, gen_match
    age_s = max(0.0, now - ended_at) if ended_at is not None and ended_exact else None
    if open_row:
        elapsed_s = None if started_at is None else max(0.0, now - started_at)
    else:
        elapsed_s = (max(0.0, ended_at - started_at)
                     if started_at is not None and ended_at is not None and ended_exact else None)
    alive: bool | None = None
    alive_reason: str | None = None
    if state == ORPHAN_RUNNING:
        alive, alive_reason = False, "caller and wrapper gone"
    elif open_row:
        alive, alive_reason = (None, "no caller row") if caller is None else _liveness_of(caller, liveness or ask_alive, probe)
    profile, model, effort = _binding_fields(r["binding"])
    stream = display_text(r["stream_id"], 120, secrets) or "?"
    batch, task = (caller.get("batch"), caller.get("task")) if caller is not None else (None, None)
    name = (f"{display_text(batch, 40, secrets)}/{display_text(task, 40, secrets)}" if isinstance(batch, str) and batch
            and isinstance(task, str) and task else stream)
    lines: dict[str, str | None] = {"ask_line": None, "ask_line_long": None, "reply_line": None, "reply_line_long": None}
    if text_on and r["want_text"]:
        if r["ask_verification"] != "complete":
            lines["ask_line"] = lines["ask_line_long"] = f"[{r['ask_verification'].capitalize()} reply omitted]"
        elif r["ask_len"] is None:
            reasons.append("request text unreadable" if r["has_record"] else "no request record")
        elif int(r["ask_len"]) > TEXT_MAX_CHARS:
            lines["ask_line"] = lines["ask_line_long"] = LONG_TEXT
        elif isinstance(r["ask_text"], str) and len(r["ask_text"]) > TEXT_MAX_CHARS:  # SQLite length() stops at a NUL
            lines["ask_line"] = lines["ask_line_long"] = LONG_TEXT
        elif isinstance(r["ask_text"], str):
            lines["ask_line"], lines["ask_line_long"] = activity_lines(r["ask_text"], last=False, secrets=secrets)
        if r["result_ok"] == 1 and r["reply_verification"] != "complete" and r["reply_nonblank"]:
            lines["reply_line"] = lines["reply_line_long"] = f"[{r['reply_verification'].capitalize()} reply omitted]"
        elif (r["reply_len"] is not None and int(r["reply_len"]) > TEXT_MAX_CHARS) or (
                isinstance(r["reply_text"], str) and len(r["reply_text"]) > TEXT_MAX_CHARS):
            lines["reply_line"] = lines["reply_line_long"] = LONG_TEXT
        elif isinstance(r["reply_text"], str):
            lines["reply_line"], lines["reply_line_long"] = activity_lines(r["reply_text"], last=True, secrets=secrets)
    session, last_call = _ask_session(conn, r, cx_root, started_at)
    tokens = ({"input": r["usage_in"], "output": r["usage_out"], "cache_read": r["usage_cache_read"],
               "cache_write": r["usage_cache_write"]}
              if r["usage_in"] is not None or r["usage_out"] is not None or last_call is not None else None)
    spec = SPECS.get(r["ses_provider"])
    if tokens is not None and spec is not None and spec.has_rollout_context:
        tokens.update(turn_input=tokens["input"], input=last_call)
    row: dict[str, Any] = {
        "state": state, "superseded": superseded, "alive": alive, "alive_reason": alive_reason,
        "peer": peer, "profile": profile, "model": model, "effort": effort,
        "stream": stream, "name": name, "lead": lead,
        "started_at": started_at, "elapsed_s": elapsed_s, "ended_at": ended_at, "ended_exact": ended_exact, "age_s": age_s,
        "lease_left_s": expires_at - now if open_row else None, "tokens": tokens,
        "ask_line": lines["ask_line"], "reply_line": lines["reply_line"],
        "ask_line_long": lines["ask_line_long"], "reply_line_long": lines["reply_line_long"],
        "note": note, "reasons": reasons, "session": session,
        "_local_lead": local_lead,
        "_delivery": r["delivery_id"] if r["wsgen_match"] else None,
    }
    if state == PROCESSES_DEAD:
        row.update(certainty="UNKNOWN")
    if r["certainty"] == "STARTED" and state in ("run", "overdue", ORPHAN_RUNNING):
        row["stall"] = None
        # Only detail rows reach this point, so ACTIVITY_SCOPE_CAP bounds these reads.
        if state == "run" and process_state == "alive" and generation:
            row["stall"] = read_stall(conn, r["delivery_id"], generation, now=now, tick=tick,
                                      process_state=process_state, provider_detail=r["provider_detail"])
    ask_id = r["record_id"]
    if isinstance(ask_id, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", ask_id):
        row["ask"] = ask_id  # #544: the ID `monitor open` reads, so an alert can name its ask
    if human:
        if text_on and r["want_text"] and caller is not None and isinstance(caller.get("query_file"), str):
            row["_caller_file"] = {key: caller.get(key) for key in ("query_file", "workspace", "host")}
        if open_row:
            lease = finite_number(r["lease_sec"], overflow_is_missing=True)
            row["_lease_age_s"] = (max(0.0, now - (expires_at - lease))
                                   if state == "run" and lease is not None and lease > 0 else None)
        if "ask" in row:
            row["_ask_id"] = row["ask"]
    return row


def _ask_session(conn: sqlite3.Connection, r: sqlite3.Row, cx_root: str | None,
                 started_at: float | None) -> tuple[dict[str, Any] | None, int | None]:
    """Return the newest retained session for this stream and peer, and input attributable to the ask.

    The activity join covers the newest finished asks (#412).
    """
    if r["ses_generation"] is None:
        return None, None
    if r["ses_tombstoned_at"] is not None or r["ses_state"] == "TOMBSTONED":
        return None, None
    generation, provider = int(r["ses_generation"]), str(r["ses_provider"])
    telemetry = public_telemetry(r["ses_detail"], handle=str(r["ses_handle"]), generation=generation, provider=provider)
    context = telemetry["context"]
    context_keys = ("state", "percent", "occupancy_tokens", "window_tokens", "observed_at")
    last_call = None
    spec = SPECS.get(provider)
    if spec is not None and spec.has_rollout_context:
        context = rollout_context(conn, str(r["peer_id"]), r["ses_binding"],
                                  r["ses_vendor_session"] if r["wsgen_match"] else None, cx_root, context["reason"])
        context_keys += ("last_input_tokens", "window_source", "reason")
        sample_at = context["observed_at"]
        receipt_at = telemetry["observed_at"]
        # A retained session can advance separately from the delivery shown on this row.
        if (r["ses_receipt_delivery"] == r["delivery_id"] and r["certainty"] == "TERMINAL"
                and started_at is not None and sample_at is not None and receipt_at is not None
                and started_at <= sample_at <= receipt_at):
            last_call = context["last_input_tokens"]
    reuse, fresh = r["ses_reuse"], r["ses_fresh"]
    return {"generation": generation, "provider": provider,
            "execution_mode": "reused" if reuse and reuse > 0 else "fresh" if fresh and fresh > 0 else None,
            "uses": None if reuse is None or fresh is None else int(reuse) + int(fresh),
            "context": {key: context.get(key) for key in context_keys}}, last_call


def _activity_data(conn: sqlite3.Connection, rows: list[sqlite3.Row], now: float, *,
                   generation: str | None, gen_reason: str | None, human: bool, text_on: bool,
                   liveness: Callable[..., object] | None, probe: Callable[[int], object],
                   reader: Mapping[str, object] | None) -> dict[str, Any]:
    """Rows of the activity group. Lead `asks_24h` counts the streams (scopes) of that lead with an ask in the last 24 hours,
    one per stream and peer, not every ask: older asks of a stream are replaced by its newest one (superseded rows excluded)."""
    from peerhub.extensions.adapters.sanitize import env_secrets
    secrets = env_secrets()
    cx_root = quota_config_root("cx", os.environ)
    running: list[dict[str, Any]] = []
    ended: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []
    additional_running: list[dict[str, Any]] = []
    mine = 0 if reader is not None and gen_reason is None else None
    session_claims: dict[str, str] = {}
    session_leads: dict[str, tuple[int, str]] = {}  # delivery -> (seq, lead key); the latest ask of a session wins
    running_leads: dict[str, bool | None] = {}
    local_callers: set[str] = set()
    tick = time.monotonic()
    for r in rows:
        if r["seq"] is None:  # scope coverage without a delivery
            continue
        ask = _ask_row(conn, r, now, cx_root=cx_root, generation=generation, gen_reason=gen_reason, tick=tick,
                       human=human, text_on=text_on, secrets=secrets,
                       liveness=liveness, probe=probe)
        if ask is not None:
            local_lead = ask.pop("_local_lead")
            if not r["is_detail"]:
                bucket = additional_running
            elif ask["superseded"]:
                bucket = superseded
            elif ask["ended_at"] is None and ask["state"] in ("run", "overdue", ORPHAN_RUNNING):
                bucket = running
            else:
                bucket = ended
            bucket.append(ask)
            if reader is not None and mine is not None and (bucket is running or bucket is additional_running):
                relation, _ = caller_relation(reader, caller_facts(r["caller_detail"]) or {})
                mine += relation == MINE
            if gen_reason is None and r["wsgen_match"] and not r["sup"] and r["claim_generation"] == r["c_generation"]:
                if local_lead and ask["lead"] is not None:
                    local_callers.add(ask["lead"]["key"])
                if ask["lead"] is not None:
                    session_leads[str(r["delivery_id"])] = (int(r["seq"]), ask["lead"]["key"])
                if ask["state"] == "run":
                    session_claims[str(r["delivery_id"])] = "active"
                    if local_lead and ask["lead"] is not None:
                        key = ask["lead"]["key"]
                        alive = ask.get("alive")
                        if alive is True or (alive is False and running_leads.get(key) is None):
                            running_leads[key] = alive
                        else:
                            running_leads.setdefault(key, None)
                elif ask["state"] in (PROCESSES_DEAD, ORPHAN_RUNNING):
                    session_claims[str(r["delivery_id"])] = "lost"
    running.sort(key=lambda a: (0 if a["state"] == "overdue" or a["alive"] is False else 1,
                                -(a["elapsed_s"] if a["elapsed_s"] is not None else -1.0)))
    window_start = now - ALERT_WINDOW_S
    ended.sort(key=lambda a: (0 if a["state"] in BAD_ASK_STATES and a["note"] != "other generation"  # A4: a restored lineage is not news
                              and a["ended_at"] is not None and a["ended_at"] >= window_start else 1,
                              -(a["ended_at"] if a["ended_at"] is not None else now)))
    asks = running + ended + superseded
    leads: dict[str, dict[str, Any]] = {}
    for a in asks + additional_running:
        lead = a["lead"]
        if lead is None or a["superseded"]:
            continue
        entry = leads.setdefault(lead["key"], {**lead, "running": 0, "asks_24h": 0, "last_ask_at": None})
        entry["asks_24h"] += 1
        if a in running or a in additional_running:
            entry["running"] += 1
        stamp = a["started_at"] if a["started_at"] is not None else a["ended_at"]
        if stamp is not None and (entry["last_ask_at"] is None or stamp > entry["last_ask_at"]):
            entry["last_ask_at"] = stamp
    scope_total = int(rows[0]["scope_total"]) if rows else 0
    sup_total = int(rows[0]["sup_total"] or 0) if rows else 0
    omitted = max(0, sup_total - SUPERSEDED_CAP)
    all_running = running + additional_running
    active_deliveries = [a.pop("_delivery") for a in all_running]
    return {
        "asks": asks,
        "_active_deliveries": [did for did in active_deliveries if did is not None],
        "_session_claims": session_claims,
        "_session_leads": session_leads,
        "_running_leads": running_leads,
        "_local_callers": local_callers,
        "_run_health": {"run": sum(a["state"] == "run" for a in all_running),
                        "overdue": sum(a["state"] == "overdue" for a in all_running),
                        "orphan": sum(a["state"] == ORPHAN_RUNNING for a in all_running),
                        "stalled": sum(a.get("stall") is True for a in all_running),
                        "stall_unknown": sum(a["state"] == "run" and a.get("stall") is None for a in all_running),
                        "caller_unknown": sum(a["lead"] is None for a in all_running)},
        "leads": list(leads.values()),  # still keyed: `_merge_leads` merges, orders and removes the digest
        "counts": {"running": len(all_running), **({"mine": mine} if reader is not None else {}),
                   "overdue": sum(1 for a in all_running if a["state"] == "overdue"),
                   "by_peer": dict(sorted(Counter(a["peer"] for a in all_running).items())),
                   "leads": len({a["lead"]["key"] for a in all_running if a["lead"] is not None})},
        "sample_size": len(asks), "truncated": scope_total > ACTIVITY_SCOPE_CAP or omitted > 0,
        "scopes_total": scope_total, "superseded_omitted": omitted, "reason": gen_reason,
    }


LeadReader = Callable[..., tuple[list[dict[str, Any]], dict[str, Any]]]
_LEAD_READ_ERROR = {"state": "error", "unreadable": 0, "not_read": 0}


def _lead_sessions(lead_reader: LeadReader | None, **facts: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """(sessions, read) of the injected reader (#376 3.3); none and no read object without a reader. A reader that raises
    or returns anything but a list of sessions with a `key` and a valid read object gives no sessions and `error`."""
    if lead_reader is None:
        return [], None
    try:
        result: object = lead_reader(**facts)
        sessions, read = cast(tuple[object, object], result)
    except Exception:  # noqa: BLE001 - the lead reader is a best-effort source: any failure is `error`, never a frame failure
        return [], dict(_LEAD_READ_ERROR)
    if _valid_lead_read(read) and isinstance(sessions, list) and all(
            isinstance(item, dict) and isinstance(cast(dict[str, Any], item).get("key"), str) for item in cast(list[object], sessions)):
        return cast(list[dict[str, Any]], sessions), cast(dict[str, Any], read)
    return [], dict(_LEAD_READ_ERROR)


def _valid_lead_read(read: object) -> bool:
    """A read object: `state` read, partial or error, and `unreadable` and `not_read` ints (not bool) of 0 or more."""
    item = cast(dict[str, Any], read) if isinstance(read, dict) else {}
    return item.get("state") in ("read", "partial", "error") and all(
        isinstance(item.get(key), int) and not isinstance(item.get(key), bool) and item[key] >= 0
        for key in ("unreadable", "not_read"))


def _merge_leads(data: dict[str, Any], sessions: list[dict[str, Any]], read: dict[str, Any] | None) -> None:
    """Merge lead sessions on the full digest and order the leads (#376 3.3).

    A lead gets `session` (or None); a session without caller rows is a lead of its own, labelled by its name, else its
    folder, else `?`. Order: a session at LEAD_CONTEXT_MARK_PCT or more that is alive; leads with a session; more running
    asks; the newer of the last activity and the last ask; the id."""
    local_callers = data.pop("_local_callers", set())
    by_key = {item["key"]: {k: v for k, v in item.items() if k not in {"key", "_requires_caller"}}
              if not item.get("_requires_caller") or item["key"] in local_callers else None for item in sessions}
    leads: list[dict[str, Any]] = data["leads"]
    for lead in leads:
        lead["_key"] = lead.pop("key")
        lead["session"] = by_key.pop(lead["_key"], None)
        if "_codex_registration" in lead and lead["session"] is None:
            lead["registration_reason"] = "no_registered_session"
        lead.pop("_codex_registration", None)
    leads += [{"label": (item or {}).get("name") or (item or {}).get("folder") or "?", "tool": "cc", "id": key[:8], "_key": key, "running": 0,
               "asks_24h": 0, "last_ask_at": None, "session": item} for key, item in by_key.items()]

    def rank(lead: dict[str, Any]) -> tuple[int, int, int, float, str]:
        item: dict[str, Any] = lead["session"] or {}
        pct = finite_number(item.get("context_pct"), overflow_is_missing=True)
        marked = pct is not None and pct >= LEAD_CONTEXT_MARK_PCT and item.get("alive") is True
        newest = max(finite_number(item.get("active_at"), overflow_is_missing=True) or 0.0, finite_number(lead["last_ask_at"], overflow_is_missing=True) or 0.0)
        return 0 if marked else 1, 0 if lead["session"] else 1, -int(lead["running"]), -newest, str(lead["id"])

    leads.sort(key=rank)
    for ask in data["asks"]:
        if ask["lead"] is not None:
            ask["lead"].pop("key", None)
            ask["lead"].pop("_codex_registration", None)
        ask.pop("_delivery", None)
    data["leads_read"] = read


def read_activity_group(conn: sqlite3.Connection, db_path: str, now: float, *, human: bool, text_on: bool,
                        liveness: Callable[..., object] | None, process_probe: Callable[[int], object] | None,
                        output: dict[str, Any], errors: dict[str, str],
                        reader: Mapping[str, object] | None = None) -> dict[str, Any] | None:
    activity_data: dict[str, Any] | None = None
    generation, generation_reason = _workspace_generation(db_path)
    try:
        rows = activity_rows(conn, now, generation, text_on)
        activity_data = _activity_data(conn, rows, now, generation=generation, gen_reason=generation_reason,
                                       human=human, text_on=text_on,
                                       liveness=liveness, probe=process_probe or _process_created, reader=reader)
        output["activity"] = {"status": "OK", "data": activity_data}
    except sqlite3.Error as exc:
        errors["activity"] = type(exc).__name__
        output["activity"] = {"status": "ERROR", "data": None}
    return activity_data


def merge_activity_leads(data: dict[str, Any], lead_reader: LeadReader | None, *, now: float, text_on: bool,
                         process_probe: Callable[[int], object] | None,
                         context_evidence: bool = False,
                         inspect: Callable[[list[dict[str, Any]]], None] | None = None) -> None:
    from peerhub.extensions.adapters.sanitize import env_secrets
    sessions, leads_read = _lead_sessions(lead_reader, now=now, text_on=text_on, secrets=env_secrets(),
                                          created=process_probe or _process_created,
                                          **({"context_evidence": True} if context_evidence or inspect is not None else {}))
    from peerhub.extensions.lead_sessions import codex_context
    root = quota_config_root("cx", os.environ)
    root_key = config_root_key(root) if root is not None else None
    for lead in data["leads"]:
        registration = lead.get("_codex_registration")
        if root is not None and registration is not None and registration[1] == root_key:
            context = codex_context(root, registration[0])
            sessions.append({"key": lead["key"], "tool": "cx", "_context_evidence": context,
                             "context_tokens": context["tokens"], "context_window": context["window"],
                             "context_pct": context["percent"], "context_at": context["at"]})
    if inspect is not None:
        inspect(sessions)
    _merge_leads(data, sessions, leads_read)
