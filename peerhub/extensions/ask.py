"""One-peer ask over the durable Session Bridge, independent of v0 dispatch."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Generator, Iterable, Mapping, Sequence, TypeGuard, cast

from peerhub._model_config import (ASK_USAGE_PHASES, STORAGE_ADMISSION_SECONDS, UNSET, AskTimeouts, SilenceInput, TotalInput, ask_lease_seconds,
                                   positive_seconds, read_timeout_policy, resolve_ask_timeouts, timeout_policy_payload)
if TYPE_CHECKING:
    from peerhub.extensions.accounts import AccountBinding, AccountRef

from peerhub.extensions import adapters, workspace_changes
from peerhub.extensions.adapters import CliRuntimeTarget, exclusive_root, read_dirs as input_dirs, registry
from peerhub.extensions.adapters.read_dirs import path_within as _path_within
from peerhub.extensions.adapters.api import API_TARGETS, ApiRuntimeTarget, RequestRejected
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.adapters.sanitize import Sanitizer, env_secrets
from peerhub.extensions.ask_budgets import read_phase_usage
from peerhub.core.git_program import git_program, hold_excluded_roots, run_trusted_git
from peerhub.core.peer_kinds import BUILTIN_PEER_CHOICES, TASK_CLASSES, ProviderTraits, peer_kind
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_control import MAY_HAVE_STARTED, NOT_STARTED, STARTED
from peerhub.extensions.bridge_errors import InvocationMarkerError
from peerhub.extensions.bridge_ledger import ASK_KEY_PREFIX as _ASK_KEY_PREFIX
from peerhub.extensions.bridge_ledger import (BridgeLedger, CycleResult, InvocationReservation, Turn, delivery_turn, latest_turn,
                                              reap_dead_asks, record_turn_lineage, turn_lineage)
from peerhub.extensions.bridge_sessions import normalize_session_selector
from peerhub._reply_completeness import (
    linked_reply_proof_sql, reply_link_sql, safe_unknown_event_types, stored_reply_diagnosis,
    unresolved_lifecycle_evidence_sql, unresolved_reply_lifecycle,
)
from peerhub.extensions.runtime_contract import (INCOMPLETE_CODES, REPLY_EVIDENCE_KEYS, REPLY_OMISSION, InvalidWebGrant, PrespawnError,
                                                 ReadOnlyWorkspaceStoreError, RuntimeTarget, RuntimeTargetError, reply_verification)
from peerhub.extensions.caller import detect_caller
from peerhub.extensions.bridge_claims import (ClaimHeldError, ClaimScopeError, ClaimStore, ClaimToken, LaunchBusyError, StaleClaimError,
                                            read_snapshot)
from peerhub.extensions.bridge_claims import open_ask_snapshot as open_ask_snapshot
from peerhub.core.models import Peer, Stream, json_digest, utc_now_iso
from peerhub.core.connection import (
    SQLITE_BUSY_TIMEOUT_SECONDS, finish_storage_admission, storage_timeout, storage_wait, storage_wait_budget,
)
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.shell import format_shell_command
from peerhub.core.text import clean_text, one_line_cause
from peerhub.core.store import AlreadyExistsError, CoreStore, IdempotencyConflictError, StorageCorruptError, storage_errors
from peerhub.core.workspace import Workspace, quota_refresh_lock_path
from peerhub.extensions.stream_health import (downstream_candidate, downstream_lineage, last_turn_cost, next_downstream_name, stream_metadata,
                                              stream_option, valid_downstream_name)


_DEFAULT_AUTHOR = "user"
_MAX_PROBE_MERGE_PATHS = 2000


class LegacySelectorUnsupported(ValueError):
    """Historical ask identity has no final selector intent; no replay shim."""
    code = "legacy_selector_unsupported"


class PeerNotFoundError(ValueError):
    """The target peer is neither registered with an adapter nor a builtin name: a user error (#401)."""
    code = "peer_not_found"

    def __init__(self, message: str, *, peer_id: str | None = None) -> None:
        super().__init__(message)
        self.peer_id = peer_id


class StreamPeerMismatchError(ValueError):
    """An established ask stream cannot be retargeted to a different peer (#125)."""
    code = "stream_peer_mismatch"


def _refuse_second_ask(conn: sqlite3.Connection, target: RuntimeTarget, stream_id: str, author: str, key: str) -> None:
    """A stateless peer (ca, oa, ga; #378) has no session to continue: its ask needs a stream of its own. Any record on the
    stream refuses this ask before anything is stored or sent: another ask (delivered, failed, uncertain or still
    running), or a record put there some other way, which would be delivered first as one more API call. Only the same
    ask (the same author AND the same request id; a request id is unique per stream and author) may come again."""
    if getattr(target, "stateless", False) and conn.execute(
            "SELECT 1 FROM records WHERE stream_id=? AND NOT EXISTS "
            "(SELECT 1 FROM records WHERE stream_id=? AND author_peer_id=? AND idempotency_key=?) LIMIT 1",
            (stream_id, stream_id, author, key)).fetchone():
        raise RequestRejected(f"{target.runtime_kind} is stateless; use a new stream")


def _request_record(conn: sqlite3.Connection, stream: str, author: str, key: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM records WHERE stream_id=? AND author_peer_id=? AND idempotency_key=?",
                        (stream, author, key)).fetchone()


def _cancel_evidence(conn: sqlite3.Connection, delivery: sqlite3.Row) -> dict[str, Any] | None:
    if (not delivery["acked"] or delivery["certainty"] != NOT_STARTED
            or delivery["result_json"] is not None or delivery["result_digest"] is not None):
        return None
    rows = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND stream_id=? AND peer_id=? "
                        "AND kind='cancelled_before_invoke' ORDER BY seq DESC",
                        (delivery["delivery_id"], delivery["stream_id"], delivery["peer_id"]))
    with closing(rows):
        for (detail,) in rows:
            evidence = _evidence_detail(detail)
            cancel_id = evidence.get("cancel_record_id")
            if evidence.get("record_id") == delivery["record_id"] and isinstance(cancel_id, str) and cancel_id:
                return evidence
    return None


def _cancel_record_id(conn: sqlite3.Connection, delivery: sqlite3.Row) -> str | None:
    evidence = _cancel_evidence(conn, delivery)
    return evidence["cancel_record_id"] if evidence is not None else None


def _settled_delivery(conn: sqlite3.Connection, stream: str, peer: str, record: str) -> sqlite3.Row | None:
    rows = conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND record_id=? "
                        "AND acked=1 AND (result_json IS NOT NULL OR certainty=?) ORDER BY attempt DESC",
                        (stream, peer, record, NOT_STARTED))
    with closing(rows):
        return next((delivery for delivery in rows
                     if delivery["result_json"] is not None or _cancel_record_id(conn, delivery) is not None), None)


def read_replay_counts(db: Path, requests: Iterable[tuple[str, str, str]]) -> dict[str, int] | None:
    """Sample stored ask state for (stream, peer, request) tuples without preparing a replay."""
    settled = uncertain = 0
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"records", "bridge_deliveries"} <= tables:
                return None
            has_invocations = {"bridge_invocations", "bridge_invocation_resolutions"} <= tables
            for stream, peer, request in requests:
                previous = _request_record(conn, stream, _DEFAULT_AUTHOR, f"{_ASK_KEY_PREFIX}{request}")
                if previous is None or previous["kind"] != "prompt":
                    continue
                record = previous["record_id"]
                if _settled_delivery(conn, stream, peer, record) is not None:
                    settled += 1
                    continue
                latest = conn.execute("SELECT delivery_id, certainty, acked FROM bridge_deliveries "
                                      "WHERE stream_id=? AND peer_id=? AND record_id=? ORDER BY attempt DESC LIMIT 1",
                                      (stream, peer, record)).fetchone()
                if latest is not None and not latest["acked"] and (
                    latest["certainty"] in (STARTED, MAY_HAVE_STARTED)
                    or (latest["certainty"] == NOT_STARTED and has_invocations
                        and Bridge.open_invocation(conn, latest["delivery_id"]) is not None)
                ):
                    uncertain += 1
    except (OSError, sqlite3.Error):
        return None  # Replay evidence is optional when a selected store cannot be read.
    return {"settled": settled, "uncertain": uncertain} if settled or uncertain else None


def _mark_reply_verification(result: dict[str, Any]) -> None:
    if reason := unresolved_reply_lifecycle(result):
        if result.get("certainty") == "TERMINAL":
            result.update(status="uncertain", reason=reason, response=None, response_record_id=None, reply_complete=False)
            result.pop("response_position", None)
    if result.get("certainty") != "TERMINAL":
        return
    state = reply_verification(result)
    if state != "complete":
        result["reply_verification"] = state
    if state == "incomplete":
        result["response"] = None
        result["reply_omission"] = REPLY_OMISSION[state]


def _read_delivery_result(conn: sqlite3.Connection, delivery: sqlite3.Row, peer_id: str | None = None,
                          kind: str | None = None) -> dict[str, Any]:
    if delivery["result_json"] is None and (cancel_ev := _cancel_evidence(conn, delivery)) is not None:
        cancel_id = cancel_ev["cancel_record_id"]
        result = asdict(CycleResult("cancelled", delivery["record_id"], delivery["delivery_id"], NOT_STARTED,
                                    session_generation=delivery["session_generation"], detail={"cancel_record_id": cancel_id}))
        result.update(reason="cancelled_before_invoke", response=None)
        if isinstance(ws_changes := cancel_ev.get("workspace_changes"), dict):
            result["workspace_changes"] = ws_changes
        result.update(_read_delivery_timeouts(conn, delivery["delivery_id"]))
        if phase_usage := read_phase_usage(conn, delivery["delivery_id"]):
            result["phase_usage"] = phase_usage
        _set_ask_error(result)
        return result
    stored = json.loads(delivery["result_json"])
    incomplete_diagnosis = stored_reply_diagnosis(stored) if stored.get("reply_complete") is False else None
    refused = stored.get("task_outcome") == "NOT_EXECUTED"
    incomplete = delivery["certainty"] == "STARTED" and stored.get("reason") in INCOMPLETE_CODES
    status = ("failed_not_started" if delivery["certainty"] == "NOT_STARTED" else "not_executed" if refused
              else ("truncated" if stored["reason"] == "truncated" else "incomplete") if incomplete else "recovered_terminal")
    reason = stored.get("reason")
    if (delivery["certainty"] == "TERMINAL" and "workspace_changes" in stored
            and isinstance(reason, str) and reason in _READ_ONLY_WORKSPACE_ERRORS):
        status = reason
    elif delivery["certainty"] != "TERMINAL" and stored.get("reason") == "operator_closed":
        status = stored["disposition"]
    result = asdict(CycleResult(status, delivery["record_id"], delivery["delivery_id"],
                               delivery["certainty"], delivery["response_record_id"], delivery["session_generation"],
                               session=stored.get("session")))
    # The private terminal payload may contain vendor/runner identity. Only the
    # final public envelope and allowlisted delivery fields cross the API boundary.
    result.update({key: stored[key] for key in ("response", "session", "error", "disposition", "cause", "task_outcome", "reason", "refusal_reason",
                  "reset_time", "resets_at", "message", "provider_limit", "output_truncated", "display_truncated", *REPLY_EVIDENCE_KEYS,
                  "empty_response", "task_effects", "denied_actions", "ag_command_denial", "ag_sandbox_bypass", "ag_bypass_check",
                  "env_scrubbed", "partial_response", "usage",
                  "worker_exit", "execpolicy_rules", "workspace_changes", "answering_model",
                  "denied_outside_roots", "test_scratch") if key in stored})
    if names := safe_unknown_event_types(stored.get("unknown_event_types")):
        result["unknown_event_types"] = names
    if status == "failed_not_started":
        _restore_prespawn_refusal(conn, delivery["delivery_id"], result)
    started = False
    for evidence_kind, detail in conn.execute("SELECT kind,detail FROM bridge_evidence WHERE delivery_id=? AND kind IN ('started','terminal','refusal_detected','execution_metadata') ORDER BY seq", (delivery["delivery_id"],)):
        data = json.loads(detail)
        if evidence_kind == "started":
            if "read_only_check" in data:
                if not started:
                    result.pop("read_only_check", None)  # Replace the provisional execution metadata.
                if (notice := data["read_only_check"]) is not None:
                    result.setdefault("read_only_check", notice)
            started = True
            continue
        if (evidence_kind == "execution_metadata" and not started and delivery["certainty"] != NOT_STARTED
                and "read_only_check" in data):
            result["read_only_check"] = data["read_only_check"]
        for key in ("effective_mode", "fallback_reason", "injected_record_ids", "output_truncated", "display_truncated", "reason", "refusal_reason", "reset_time", "resets_at", "message", "empty_response", "task_effects", "denied_actions", "env_scrubbed",
                    "ag_transport", "ag_transport_source", "ag_cli_version", "ag_stream_validation", "launch_options",
                    "denied_outside_roots", "test_scratch"):
            if key in data:
                result[key] = data[key]
    row = (conn.execute(f"SELECT r.metadata_json,r.position,{linked_reply_proof_sql('d', 'r')} FROM records r "
                        f"JOIN bridge_deliveries d ON {reply_link_sql('d', 'r')} WHERE d.delivery_id=? AND r.record_id=?",
                        (delivery["delivery_id"], delivery["response_record_id"])).fetchone()
           if delivery["response_record_id"] is not None else None)
    if row is not None:
        metadata = _evidence_detail(row[0])
        if row[2] == "incomplete":
            result["reply_complete"] = False
        result["response_position"] = row[1]
        # Provider usage stays distinct from session context occupancy; metadata carries its scope.
        result.pop("usage", None)
        for key in ("usage", "usage_scope", "usage_attribution", "display_truncated", "output_truncated", "empty_response", "task_effects", "denied_actions",
                    "denied_outside_roots", "test_scratch"):
            if key in metadata:
                result[key] = metadata[key]
    elif delivery["certainty"] == "TERMINAL":
        result.update(response=None, response_record_id=None, reply_complete=False)
    if delivery["certainty"] == "STARTED" and "workspace_changes" in stored:
        result = _check_read_only_terminal(result, stored["workspace_changes"])
        if result.get("reason") in _READ_ONLY_WORKSPACE_ERRORS:
            result["status"] = result["reason"]
    if delivery["certainty"] == "TERMINAL" and isinstance(result.get("response"), str) and not result["response"].strip():
        result["empty_response"] = True
        result["task_effects"] = "unverified"
    _mark_empty_denial(result, peer_id, kind)
    result.update(_read_delivery_timeouts(conn, delivery["delivery_id"]))
    if phase_usage := read_phase_usage(conn, delivery["delivery_id"]):
        result["phase_usage"] = phase_usage
    if (delivery["certainty"] == "TERMINAL" and not unresolved_reply_lifecycle(result)
            and conn.execute(f"SELECT {unresolved_lifecycle_evidence_sql('?')}", (delivery["delivery_id"],)).fetchone()[0]):
        result["reason"] = "uncertain"
    _mark_reply_verification(result)
    if result["status"] == "recovered_terminal" and result.get("reply_verification") == "incomplete" and result.get("error") is None:
        result["reply_issue"], result["response_output_error"] = incomplete_diagnosis or stored_reply_diagnosis({})
    return result


def read_batch_terminal(db: Path, peer: str, stream: str, request: str, prompt: str,
                        task_class: str | None, binding: str, fingerprint: str, *, writable: bool | None = None,
                        web: bool = False, session_selector: str = "latest", chain_attempt: str | None = None) -> dict[str, Any] | None:
    """Recover a committed batch disposition after the worker died before sending its receipt."""
    with closing(open_ask_snapshot(db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        row = _request_record(conn, stream, _DEFAULT_AUTHOR, f"{_ASK_KEY_PREFIX}{request}")
        normalized_prompt = prompt.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        if (row is None or row["kind"] != "prompt" or json.loads(row["targets_json"]) != [peer]
                or json.loads(row["body_json"]) != normalized_prompt):
            return None
        metadata = json.loads(row["metadata_json"])
        if (metadata.get("task_class"), metadata.get("binding"), metadata.get("adapter_fingerprint")) != (task_class, binding, fingerprint):
            return None
        generation = db.parent / "workspace.generation"
        if not generation.is_file() or metadata.get("workspace_generation") != generation.read_text(encoding="utf-8"):
            return None
        if metadata.get("web", False) != web:
            return None
        if chain_attempt is not None and metadata.get("chain_attempt") != chain_attempt:
            return None
        if writable is not None and (metadata.get("session_selector") != session_selector or any(
                metadata.get(key) for key in ("downstream_of", "add_dirs", "expect_paths", "allow_heavy"))):
            return None
        settled = _settled_delivery(conn, stream, peer, row["record_id"])
        if settled is None or settled["certainty"] not in ("TERMINAL", "STARTED", "NOT_STARTED"):
            return None
        registered = conn.execute("SELECT adapter_ref FROM peers WHERE peer_id=?", (peer,)).fetchone()
        resolved_kind = peer_kind(registered[0] if registered else None, peer)
        result = _read_delivery_result(conn, settled, peer, resolved_kind)
        if (writable is False
                and (result["status"], result.get("reason")) == ("cancelled", "cancelled_before_invoke")
                and "workspace_changes" not in result
                and getattr(provider_traits(resolved_kind), "workspace_access", None) != "none"
                and resolved_kind not in API_TARGETS):
            result["workspace_changes"] = {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN}
        if (settled["certainty"] != "TERMINAL"
                and result["status"] not in ("truncated", "incomplete", "not_executed", "failed_not_started")
                and (result["status"], result.get("reason")) != ("cancelled", "cancelled_before_invoke")):
            return None
        return {**result, "requested_record_id": row["record_id"], "stream_id": stream, "request_id": request, "peer_id": peer, "web": web}


def _mark_empty_denial(result: dict[str, Any], peer_id: str | None, kind: str | None) -> None:
    """An empty terminal reply with denied tool actions is not a usable answer (#300).

    Certainty stays TERMINAL: the turn ended. Only the public status changes, so callers cannot mistake it
    for a delivered answer. Idempotent.
    """
    denied = result.get("denied_actions")
    spec = SPECS.get(kind) if kind is not None else None
    if isinstance(denied, list) and spec is not None:
        denied = result["denied_actions"] = spec.normalize_denied_actions(cast(list[object], denied))
    if (result.get("status") in ("delivered", "recovered_terminal") and result.get("certainty") == "TERMINAL"
            and isinstance(response := result.get("response"), str) and not response.strip()
            and isinstance(denied, list) and denied):
        names = ", ".join(str(n) for n in cast(list[Any], denied))
        if isinstance(detail := result.get("ag_command_denial"), str):
            names += f" [{detail}]"
        if spec is not None and spec.continues_after_empty_denial:
            result["status"] = "denied_partial"
        else:
            result["status"] = "denied_empty"
        if not isinstance(result.get("error"), dict):
            result["error"] = dict(code=result["status"], message=f"{peer_id or result.get('peer_id') or 'provider'} denied tool action(s): {names}; response empty (headless cannot prompt).")
    if result.get("status") == "denied_partial":
        result.setdefault("workspace_changes", {"status": "unavailable"})


def _missing_cc_rules(workspace: str | Path) -> tuple[Path, Path] | None:
    """Return the copy paths only when Git identifies distinct checkouts and the worker file is missing."""
    def git(*args: str) -> str:
        done = run_trusted_git(("-C", os.path.abspath(workspace)), *args, timeout=2, program=program)  # #1236
        if done.returncode != 0:
            raise subprocess.CalledProcessError(done.returncode, args[0])
        return done.stdout.decode("utf-8")

    try:
        program = git_program((workspace,))  # #1233: by absolute path, never a git inside the workspace
        worker = Path(git("rev-parse", "--show-toplevel").rstrip("\r\n"))
        # Git lists the primary worktree first. NUL framing preserves paths with spaces and Unicode.
        primary = git("worktree", "list", "--porcelain", "-z").split("\0\0", 1)[0].split("\0")
        if not primary[0].startswith("worktree ") or "bare" in primary:
            return None
        main = Path(primary[0].removeprefix("worktree "))
        if not main.is_absolute() or not worker.is_absolute():
            return None
        main, worker = main.resolve(strict=True), worker.resolve(strict=True)
        # A separate Git directory can appear as the primary entry in the listing.
        if main == worker or not (main / ".git").exists() or not worker.is_dir():
            return None
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError):
        return None

    relative = Path(".claude/settings.local.json")
    target = worker / relative
    try:
        target.lstat()
    except FileNotFoundError:
        return main / relative, target
    except OSError:
        pass
    return None


def default_stream(peer_id: str, request_id: str | None, *, stateless: bool) -> str | None:
    """The stream of an ask without --stream: the one rule, for `ask` and for the CLI's guidance.

    A stateless peer (ca, oa, ga; #378) takes one ask per stream, so its stream is the request's own, not a shared chat;
    None when its request id is not known (`ask` generates one, a caller that has none cannot name the stream)."""
    if not stateless:
        return f"peer:{peer_id}:chat"
    return f"peer:{peer_id}:{request_id}" if request_id else None


def _packaged_cx_binding_change(saved: object, current: str, workspace: str | Path,
                                model: str | None, effort: str | None) -> bool:
    """The saved binding contains effective values. Use the current layers to identify packaged drift."""
    if not isinstance(saved, str):
        return False
    old_binding, _, old_scope = saved.partition("#")
    new_binding, _, new_scope = current.partition("#")
    old_parts, new_parts = old_binding.split("/"), new_binding.split("/")
    if not new_scope or old_scope != new_scope or len(old_parts) != 3 or len(new_parts) != 3:
        return False
    profile, new_model, new_effort = new_parts
    old_profile, old_model, old_effort = old_parts
    if profile != old_profile:
        return False
    from peerhub.extensions.adapters.profiles import inspect_profile

    fields = inspect_profile(profile, workspace, include_meta=True)["fields"]
    if fields["alias_of"]["source"] not in ("packaged", "default"):
        return False
    return all(old == new or (explicit is None and fields[key]["source"] == "packaged"
                              and new == (fields[key]["value"] or "default"))
               for key, old, new, explicit in (("model", old_model, new_model, model), ("effort", old_effort, new_effort, effort)))


def _check_stream_peer(conn: sqlite3.Connection, sid: str, peer_id: str) -> None:
    for row_targets_json, row_meta_json, _position in BridgeLedger.stream_peer_conflicts(conn, sid, peer_id):
        try:
            row_meta: Any = json.loads(row_meta_json or "{}")
            row_targets: Any = json.loads(row_targets_json or "[]")
        except (ValueError, TypeError):
            continue
        if not isinstance(row_meta, dict) or "runtime_kind" not in row_meta or "binding" not in row_meta:
            continue
        if not isinstance(row_targets, list) or not row_targets:
            continue
        targets_list = cast(list[Any], row_targets)
        if len(targets_list) != 1:
            raise StreamPeerMismatchError(
                f"stream {sid!r} has mixed historical prompt targets {targets_list!r}; "
                f"cannot dispatch to '{peer_id}' on the same ask stream (use dedicated single-peer streams)"
            )
        if targets_list[0] != peer_id:
            bound_peer = str(targets_list[0])
            raise StreamPeerMismatchError(
                f"stream {sid!r} is already bound to ask target peer {bound_peer!r}; "
                f"cannot dispatch to '{peer_id}' on the same ask stream (use a distinct --stream)"
            )


class _StreamBlocked(Exception):
    """The stream's earlier turn is uncertain: the new prompt is refused inside the append guard, so nothing is stored."""

    def __init__(self, result: CycleResult) -> None:
        super().__init__(result.status)
        self.result = result


class DownstreamReservationError(ValueError):
    """A pending downstream reservation or occupied name prevented launch."""

    code = "ask_downstream_unavailable"

    def __init__(self, message: str, downstream: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.downstream = downstream


def validate_downstream_options(old: str | None, child: str | None, request: str | None, *,
                                fresh: bool, session: str | None) -> None:
    if old is None:
        return
    if session is not None:
        raise ValueError("--session cannot be combined with --downstream-of")
    if not old or not child or not valid_downstream_name(old, child) or not fresh or not request:
        raise ValueError("--downstream-of needs --stream OLD~N (N >= 2), --fresh and --request-id")


def _check_downstream_reservation(conn: sqlite3.Connection, db: Path, sid: str, old: str | None,
                                  digest: str, *, request_stored: bool = False,
                                  generation: str | None = None, now: float | None = None) -> bool:
    """Check eligibility and return whether an initial reservation is needed."""
    metadata = stream_metadata(conn, sid)
    empty = metadata is not None and conn.execute("SELECT 1 FROM records WHERE stream_id=? LIMIT 1", (sid,)).fetchone() is None
    if old is None:
        if empty and metadata and "downstream_request_digest" in metadata:
            raise DownstreamReservationError(f"stream {sid!r} is reserved for its original downstream request")
        return False
    reserved = (metadata is not None and metadata.get("from_stream") == old
                and metadata.get("downstream_request_digest") == digest)
    if request_stored and not reserved:
        return False
    candidate = downstream_candidate(conn, db, old, generation=generation, now=now)
    if candidate is None or candidate.get("suggested_stream") is None:
        raise DownstreamReservationError(f"stream {old!r} must be blocked or tainted with its invocation stopped", candidate)
    if metadata is None:
        return True
    if reserved and (empty or request_stored):
        return True
    suggestion = next_downstream_name(conn, old)
    raise DownstreamReservationError(f"stream {sid!r} is occupied; use {suggestion!r}",
                                     {**candidate, "suggested_stream": suggestion, "reason": "collision"})


CLAIM_REFUSED_BUSY_SECONDS = 0.25  # lock wait for the best-effort record; never meaningfully delays the refusal
CLAIM_REFUSED_DEDUP_SECONDS = 60.0  # one row per (peer, stream, holder, claim generation, branch) within this window


def record_claim_refused(db_path: str | Path, claims: ClaimStore, peer_id: str, sid: str, rid: str | None,
                         exc: ClaimHeldError, *, branch: str = "claim_held", source: str = "session_bridge.ask") -> None:
    """Persist one best-effort `claim_refused` observation in its own short-busy connection, outside any claim tx.

    Read-only against claims: it never takes over, renews or releases a claim. A repeat of the same refusal (peer, stream,
    holder owner, claim generation, branch) within CLAIM_REFUSED_DEDUP_SECONDS is skipped, because observations are
    immutable and cannot carry a counter. Never raises."""
    try:
        from peerhub.extensions.observation import ObservationStore
        from peerhub.extensions.observation_model import EvidenceState, Observation, epoch_to_iso
        payload: dict[str, Any] = {"stream_id": sid, "request_id": rid, "owner_id": exc.owner_id, "branch": branch,
                                   "claim_generation": None, "lease_expires_at": None}
        with storage_wait_budget(CLAIM_REFUSED_BUSY_SECONDS):
            try:
                with claims.snapshot() as conn:
                    row = conn.execute("SELECT owner_id,generation,expires_at FROM bridge_claims WHERE stream_id=? AND peer_id=?",
                                       (sid, peer_id)).fetchone()
                if row is not None and row[0] == exc.owner_id:
                    payload.update(claim_generation=row[1], lease_expires_at=row[2])
            except Exception:
                pass  # the snapshot is optional detail
        now = time.time()
        stamp = epoch_to_iso(now)
        store = ObservationStore(db_path, busy_timeout=CLAIM_REFUSED_BUSY_SECONDS)
        with store.write_tx() as conn:
            since_us = round((now - CLAIM_REFUSED_DEDUP_SECONDS) * 1_000_000)
            for (raw,) in conn.execute("SELECT payload_json FROM observations WHERE subject_ref=? AND kind='claim_refused' "
                                       "AND effective_at_us>?", (peer_id, since_us)):
                seen = json.loads(raw)
                if all(seen.get(key) == payload[key] for key in ("stream_id", "owner_id", "claim_generation", "branch")):
                    return  # coalesced into the earlier row
            ObservationStore.append(conn, Observation(
                observation_id=uuid.uuid4().hex, subject_ref=peer_id, kind="claim_refused", source=source,
                observed_at=stamp, captured_at=stamp, state=EvidenceState.MEASURED, payload=payload))
    except Exception:
        pass  # the refusal itself stays authoritative


def _set_ask_error(result: dict[str, Any]) -> None:
    if "error" not in result:
        result["error"] = (result.get("detail", {}).get("error") if isinstance(result.get("detail"), dict) else None)
        if (isinstance(result["error"], str) and result["error"].strip()
                and result["status"] not in ("delivered", "recovered_terminal")):  # #544: a bridge failure stores its cause as text
            result["error"] = dict(code="delivery_failed", message=result["error"])
        if not isinstance(result["error"], dict):
            result["error"] = None if result["status"] in ("delivered", "recovered_terminal") else dict(code="delivery_failed", message=f"Execution ended as {result['status']}.")


def _mark_progress(result: dict[str, Any], requested_record_id: str | None) -> None:
    """Report earlier work without claiming this prompt completed."""
    if requested_record_id is None or result.get("record_id") != requested_record_id:
        result["processed_status"] = result["status"]
        result["status"] = "pending_earlier_record"


def _evidence_detail(detail: str | None) -> dict[str, Any]:
    try:
        value: object = json.loads(detail or "{}")
    except (ValueError, RecursionError):
        return {}
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _restore_prespawn_refusal(conn: sqlite3.Connection, delivery_id: str, result: dict[str, Any]) -> None:
    row = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='prespawn_failure' "
                       "ORDER BY seq DESC LIMIT 1", (delivery_id,)).fetchone()
    if row is not None:
        evidence = _evidence_detail(row[0])
        if isinstance(reason := evidence.get("reason"), str) and isinstance(message := evidence.get("error"), str):
            result["reason"] = reason
            if isinstance(error := result.get("error"), dict):
                result["error"] = {**cast("dict[str, Any]", error), "message": message}


def _runtime_timeout(detail: str | None) -> dict[str, object]:
    row = _evidence_detail(detail)
    payload: list[object] = row["payload"] if isinstance(row.get("payload"), list) else []
    raw_limit = row["limit_seconds"] if "limit_seconds" in row else (payload[0] if payload else None)
    try:
        limit = positive_seconds(raw_limit, "limit_seconds")
    except ValueError:
        limit = None
    confirmation = row["termination_confirmed"] if "termination_confirmed" in row else (payload[1] if len(payload) > 1 else None)
    kind = row.get("timeout_kind")
    event: dict[str, object] = {"kind": kind if kind in ("total", "silence") else None, "limit_seconds": limit,
                                "termination_confirmed": confirmation if isinstance(confirmation, bool) else None}
    if row.get("signal_attribution") in ("confirmed", "unknown"):
        event["signal_attribution"] = row["signal_attribution"]
    return event


def _read_delivery_timeouts(conn: sqlite3.Connection, delivery: str) -> dict[str, Any]:
    result: dict[str, Any] = {"timeout_policy": read_timeout_policy(None), "timeout_event": None}
    for kind in ("about_to_invoke", "runtime_timeout"):
        row = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind=? ORDER BY seq DESC LIMIT 1",
                           (delivery, kind)).fetchone()
        if row is None:
            continue
        if kind == "about_to_invoke":
            result["timeout_policy"] = read_timeout_policy(_evidence_detail(row[0]).get("timeout_policy"))
        else:
            result["timeout_event"] = _runtime_timeout(row[0])
            background = _evidence_detail(row[0]).get("background_cause")
            if isinstance(background, str):
                result["background_cause"] = background
    return result


def _stored_cause_text(stored: Mapping[str, Any]) -> str | None:
    """The cause text one evidence row stores: its `error`, else (a timeout stored before the cause had its own field)
    the last text of its `payload` list. The displayed text is one bounded line."""
    error = stored.get("error")
    if isinstance(error, dict):
        error = cast(dict[str, Any], error).get("message")
    if not (isinstance(error, str) and error.strip()) and stored.get("task_outcome") == "NOT_EXECUTED":
        error = stored.get("message")
    if isinstance(error, str) and error.strip():
        return one_line_cause(error) or None
    payload = stored.get("payload")
    texts = [item for item in cast(list[Any], payload) if isinstance(item, str) and item.strip()] if isinstance(payload, list) else []
    return (one_line_cause(texts[-1]) or None) if texts else None


def read_delivery_failure(
    conn: sqlite3.Connection, delivery_id: str, invocation_marker: int | None,
) -> tuple[str | None, str | None, bool]:
    """Read the reason and error of a scoped delivery from its failure evidence or committed result."""
    delivery = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
    if delivery is not None and _cancel_evidence(conn, delivery) is not None:
        return "cancelled_before_invoke", None, False
    rows = conn.execute(
        "SELECT kind, detail, seq, CASE WHEN kind='request_superseded' THEN 3 "
        "WHEN kind IN ('processes_dead','no_terminal') THEN 0 ELSE 2 END AS priority "
        "FROM bridge_evidence WHERE delivery_id=? AND seq>? AND kind IN "
        "('prespawn_failure','refusal_detected','request_superseded','start_uncertain',"
        "'runtime_error','runtime_timeout','runtime_disconnect','no_terminal','processes_dead') "
        "UNION ALL SELECT '', result_json, 0, 1 FROM bridge_deliveries WHERE delivery_id=? ORDER BY priority DESC, seq DESC",
        (delivery_id, invocation_marker or 0, delivery_id),
    )
    for kind, raw, _, _ in rows:
        if kind == "request_superseded":
            return kind, None, False
        detail = _evidence_detail(raw)
        reason = detail.get("reason")
        code = (one_line_cause(reason) or None) if isinstance(reason, str) else None
        error = _stored_cause_text(detail)
        if code or error:
            return code, error, bool(detail.get("provider_limit"))
    return None, None, False


def _reading(db: Path, conn: sqlite3.Connection | None) -> AbstractContextManager[sqlite3.Connection]:
    """The dry run's connection (#1325), so that one answer reads one state; else a snapshot of the store."""
    return nullcontext(conn) if conn is not None else closing(open_ask_snapshot(db))


def _queued_way_on(db: Path, sid: str, peer: str, blocked: CycleResult,
                   conn: sqlite3.Connection | None = None) -> str:
    """#1308: the way past an earlier turn for a prompt that is stored and queued behind it."""
    fresh = "put new independent work on a new, unique --stream (with a valid model if the cause names one)"
    try:
        with _reading(db, conn) as conn:
            key = str(conn.execute("SELECT idempotency_key FROM records WHERE record_id=?",
                                   (blocked.record_id,)).fetchone()[0])
            # The dry run states the effective certainty: an open marker is not yet promoted in the store it reads.
            newest = blocked.detail.get("newest_certainty") or conn.execute(
                "SELECT certainty FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND record_id=? "
                "ORDER BY attempt DESC LIMIT 1", (sid, peer, blocked.record_id)).fetchone()[0]
            authorized = conn.execute("SELECT 1 FROM bridge_reconciliations WHERE delivery_id=? AND consumed_attempt IS NULL",
                                      (blocked.delivery_id,)).fetchone() is not None
    except (OSError, sqlite3.Error, TypeError):
        return f"This prompt is queued behind it; {fresh}."
    # A record without an ask key has no request ID.
    target = (f"request ID {key.removeprefix(_ASK_KEY_PREFIX)}" if key.startswith(_ASK_KEY_PREFIX)
              else f"record {blocked.record_id}")
    if blocked.detail.get("blocked_by_cancel"):  # a cancel never releases a turn that may have run
        return f"This prompt is queued behind it. A control.cancel now blocks a retry of {target}; {fresh}."
    if newest == NOT_STARTED:  # a retry that failed before start
        return f"This prompt is queued behind it. Retry {target} to run that record, or {fresh}."
    if authorized:
        return (f"This prompt is queued behind it. Only {target}, with the same prompt, binding and "
                f"selector, can run that record; otherwise {fresh}.")
    return f"This prompt is queued behind it; {fresh}."


def _may_have_run(db: Path, sid: str, record: str, conn: sqlite3.Connection | None = None) -> bool:
    """True unless every delivery of the stored prompt is proven never started; an unreadable store proves nothing."""
    try:
        with _reading(db, conn) as conn:
            deliveries = conn.execute("SELECT delivery_id, certainty FROM bridge_deliveries WHERE stream_id=? AND record_id=?",
                                      (sid, record)).fetchall()
            return any(certainty != NOT_STARTED or Bridge.open_invocation(conn, delivery) is not None
                       for delivery, certainty in deliveries)
    except (OSError, sqlite3.Error):
        return True


def _own_prompt_facts(db: Path, sid: str, own_record: str | None, conn: sqlite3.Connection | None = None) -> str:
    """What this refused request left behind: whether its prompt is stored, and whether it may already have run."""
    if own_record is None:
        return "Nothing was stored or launched for this prompt."
    ran = (" An earlier attempt may have run: inspect the workspace before submitting it again."
           if _may_have_run(db, sid, own_record, conn) else "")
    return f"This prompt is stored as record {own_record}; this call launched nothing.{ran}"


def _blocked_receipt(db: Path, sid: str, blocked: CycleResult, *, orphan_receipts: bool = False,
                     queued_peer: str | None = None, own_record: str | None = None,
                     conn: sqlite3.Connection | None = None, would_store: bool = False) -> dict[str, Any]:
    """#536: the receipt of an ask refused by an uncertain earlier turn names that turn, its stored cause and the way on.

    `own_record` is this request's stored prompt, or None when nothing is stored for it. `conn` and `would_store` are
    the dry run's (#1325): its connection, and a prompt the ask would store before it answers this."""
    rows: list[Any] = []
    candidate = None
    preview = conn
    try:
        with _reading(db, preview) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT kind, detail FROM bridge_evidence WHERE delivery_id=? AND kind IN "
                                "('runtime_error','runtime_timeout','no_terminal','processes_dead') ORDER BY seq DESC",
                                (blocked.delivery_id,)).fetchall()
            scope = None
            if orphan_receipts:
                scope = conn.execute("SELECT peer_id FROM bridge_deliveries WHERE delivery_id=? AND stream_id=? "
                                     "AND EXISTS (SELECT 1 FROM sqlite_master WHERE name='bridge_invocation_resolutions')",
                                     (blocked.delivery_id, sid)).fetchone()
            marker = db.parent / "workspace.generation"
            if scope is not None and marker.is_file():
                generation = marker.read_text(encoding="utf-8")
                fence = BridgeLedger.claim_activity(conn, generation, time.time(), include_expired=True,
                                                    scope=(sid, scope["peer_id"])).fetchone()
                if fence is not None and fence["delivery_id"] == blocked.delivery_id:
                    launch = BridgeLedger.reserved_job(fence)
                    if launch is not None:
                        reason = launch.hold_reason(fence["caller_detail"])
                        if reason == "job_unobservable" and fence["last_kind"] == "processes_dead":
                            reason = "tree_exit_unverified"
                        invocation = fence["invocation_no"]
                        message = (f"Stream {sid} is held by delivery {fence['delivery_id']} ({reason}). "
                                   "Inspect the original workspace before submitting a fresh independent brief.")
                        receipt: dict[str, Any] = dict(reason=reason, termination_confirmed=None, downstream=None, invocation_no=invocation,
                                                       next="fresh_stream_for_independent_work", outcome="UNCERTAIN",
                                                       blocked_by=dict(record_id=blocked.record_id, delivery_id=blocked.delivery_id,
                                                                       certainty=blocked.certainty, cause=reason, timeout_event=None),
                                                       error=dict(code="delivery_failed", message=message))
                        if reason in ("job_unobservable", "tree_exit_unverified"):
                            receipt["recovery_command"] = format_shell_command(["peerhub", "monitor", "orphan-override", "--delivery",
                                                                                fence["delivery_id"], "--invocation", str(invocation)])
                        return receipt
            candidate = downstream_candidate(conn, db, sid)
    except (OSError, sqlite3.Error):
        rows = []
    timeout_detail = next((row[1] for row in rows if row[0] == "runtime_timeout"), None)
    fallback = "runtime_timeout" if _evidence_detail(timeout_detail) else str(rows[0][0]) if rows else "no cause recorded"
    # Prefer the recorded cause and use the timeout kind of evidence when an older writer omitted its message.
    cause = ("processes_dead" if rows and rows[0][0] == "processes_dead" else
             next((text for row in rows if (text := _stored_cause_text(_evidence_detail(row[1])))),
                  "") or fallback)
    selector = stream_option("--stream", sid)
    health = format_shell_command(["peerhub", "--db", os.path.abspath(db), "diag", "health", *selector])
    event = _runtime_timeout(timeout_detail) if timeout_detail is not None else None
    blocker = dict(record_id=blocked.record_id, delivery_id=blocked.delivery_id, certainty=blocked.certainty,
                   cause=cause if rows else None, timeout_event=event)
    if queued_peer is None:
        way_on = (f"{_own_prompt_facts(db, sid, own_record, preview)} Inspect it with `{health}` and the "
                  "workspace; put new independent work on a new, unique --stream (with a valid model if the cause names one).")
    else:
        queued = _queued_way_on(db, sid, queued_peer, blocked, preview)
        if would_store:
            queued = queued.replace("This prompt is queued behind it",
                                    "The ask would store this prompt and queue it behind it", 1)
        way_on = f"{queued} Inspect it with `{health}` and the workspace."
    error = dict(code="delivery_failed", message=(
        f"stream {sid} is blocked by earlier record {blocked.record_id} ({blocked.certainty}): {cause}. {way_on}"))
    result: dict[str, Any] = dict(error=error, blocked_by=blocker)
    if candidate is not None:
        result["downstream"] = candidate
    if isinstance(background := _evidence_detail(timeout_detail).get("background_cause"), str):
        result["background_cause"] = background
    return result


def _stores_nothing_behind(blocked: CycleResult | None) -> TypeGuard[CycleResult]:
    """The append guard's rule, shared with the dry run: a new prompt is not stored behind a stored STARTED turn. A
    NOT_STARTED one with an open invocation does not count: the cycle promotes it."""
    return blocked is not None and blocked.status == "blocked_uncertain" and blocked.certainty == STARTED


_SEND_FOR_REAL = (" Send without --dry-run: that ask stores or keeps this prompt and handles {record}, not this one. "
                  "When {record} has finished, send the same request ID again, before any other ask on this stream. "
                  "If the answer says {record} is uncertain, follow the exits it names.")


def _preview_stored_status(conn: sqlite3.Connection, delivery_id: str, peer_id: str, kind: str | None) -> str:
    """The `processed_status` of the ask that settles this stored, unacknowledged result (#1325)."""
    delivery = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
    if delivery["result_json"] is None:  # a refusal whose evidence is stored and whose result is not yet
        return "not_executed" if delivery["certainty"] == STARTED else "recovered_terminal"
    result = _read_delivery_result(conn, delivery, peer_id, kind)
    if delivery["certainty"] == "TERMINAL" and delivery["response_record_id"] is None:
        result["response"] = json.loads(delivery["result_json"]).get("response")  # no response record yet
        _mark_empty_denial(result, peer_id, kind)
        _mark_reply_verification(result)
    return result["status"]


def _preview_refusal(conn: sqlite3.Connection, db: Path, sid: str, peer_id: str, kind: str | None, blocked: CycleResult,
                     own_record: str | None, *, would_store: bool, orphan_receipts: bool) -> dict[str, Any]:
    """#1325: the dry run's answer for what the ask would answer instead of running this prompt."""
    failure = asdict(blocked)
    failure["detail"] = {key: value for key, value in blocked.detail.items()
                         if key not in ("stored", "may_have_run", "newest_certainty")}
    failure["response"] = None
    if blocked.status == "pending_earlier_record":
        target = str(blocked.record_id)
        if blocked.detail.get("stored"):
            processed = _preview_stored_status(conn, str(blocked.delivery_id), peer_id, kind)
            first = f"The ask would settle record {target} first; this prompt would not run."
        else:
            processed = "would_run_earlier"
            first = f"The ask would settle or run record {target} first; this prompt would not run."
        message = first + _SEND_FOR_REAL.format(record=target)
        if blocked.detail.get("may_have_run"):
            message += f" {target} may already have run; the ask would run its authorized retry."
        failure.update(processed_status=processed, error=dict(code="delivery_failed", message=message))
        return failure
    _mark_progress(failure, own_record)
    if blocked.status == "blocked_uncertain":
        # as the ask: queued behind another record; an unstored prompt is named as queued only if the ask would store it
        queued = blocked.record_id != own_record and (own_record is not None or would_store)
        failure.update(_blocked_receipt(db, sid, blocked, orphan_receipts=orphan_receipts, own_record=own_record,
                                        queued_peer=peer_id if queued else None, conn=conn,
                                        would_store=own_record is None))
    else:
        _set_ask_error(failure)
    return failure


def _held_answer(conn: sqlite3.Connection, db: Path, sid: str, held: sqlite3.Row | None, requested: str | None,
                 *, orphan_receipts: bool) -> dict[str, Any] | None:
    """The answer of an ask whose claim is refused over a provider job with no verified exit, for the ask and the dry
    run (#1325); None: the ask reports `ask_claim_held` instead. Reads only. `requested` is this request's stored prompt."""
    if held is None or (not orphan_receipts and requested != held["record_id"]):
        return None
    blocked = CycleResult("blocked_uncertain", held["record_id"], held["delivery_id"], held["certainty"])
    failure = asdict(blocked)
    failure.update(response=None, prompt_stored=requested is not None, requested_record_id=requested)
    if requested == held["record_id"]:
        failure.update(_read_delivery_timeouts(conn, held["delivery_id"]))
        failure.update({key: value for key, value in Bridge._read_delivery_details(conn, held["delivery_id"]).items()  # pyright: ignore[reportPrivateUsage]
                        if key not in REPLY_EVIDENCE_KEYS})
    failure.update(_blocked_receipt(db, sid, blocked, orphan_receipts=orphan_receipts, own_record=requested, conn=conn))
    return failure


def _overridden_request(conn: sqlite3.Connection, stream: str, peer: str, record: str) -> sqlite3.Row | None:
    return conn.execute("SELECT d.delivery_id,d.certainty FROM bridge_deliveries d JOIN bridge_evidence e USING(delivery_id) "
                        "WHERE d.stream_id=? AND d.peer_id=? AND d.record_id=? AND d.acked=0 "
                        "AND d.result_json IS NULL AND e.kind='orphan_hold_overridden' ORDER BY e.seq DESC LIMIT 1",
                        (stream, peer, record)).fetchone()


def _overridden_receipt(record_id: str, row: sqlite3.Row, *, orphan_receipts: bool) -> dict[str, Any]:
    receipt = dict(asdict(CycleResult("uncertain", record_id, row["delivery_id"], row["certainty"])),
                   response=None, requested_record_id=record_id)
    if orphan_receipts:
        receipt.update(reason="orphan_hold_overridden", outcome="UNCERTAIN", termination_confirmed=None)
    return receipt


def _account_failure(rid: str, sid: str, peer_id: str, exc: Exception) -> dict[str, Any]:
    failure = asdict(CycleResult("failed_not_started", certainty="NOT_STARTED"))
    failure.update(request_id=rid, stream_id=sid, peer_id=peer_id, response=None,
                   env_scrubbed=[], error=dict(code="account_invalid", message=str(exc)))
    return failure


def _host_check_lock_failure(rid: str, sid: str, peer_id: str, exc: Exception) -> dict[str, Any]:
    """#1213 T6: a writable cx ask that could not register with the host-wide lock, or waited too long for a running
    host check, is not started (no prompt was sent)."""
    failure = asdict(CycleResult("failed_not_started", certainty="NOT_STARTED"))
    failure.update(request_id=rid, stream_id=sid, peer_id=peer_id, response=None, env_scrubbed=[],
                   error=dict(code="host_check", reason=getattr(exc, "reason", "lock_unavailable"), message=str(exc)))
    return failure


def _record_workspace_head(db: Path, sid: str, peer_id: str, delivery_id: object, workspace: str | Path) -> None:
    """#522: the workspace HEAD after the turn, as evidence of its delivery; diag health compares it with the HEAD now.
    Taken after the turn, so a lane that commits is not drifted by its own commit. Advisory: a failure is ignored."""
    from peerhub.extensions.stream_health import workspace_head
    head = workspace_head(workspace) if isinstance(delivery_id, str) else None
    if head is None:
        return
    try:
        with storage_wait(), closing(sqlite3.connect(db, timeout=storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS))) as conn, conn:
            BridgeLedger._evidence(conn, sid, peer_id, "workspace_head", cast(str, delivery_id), head=head["head"])  # pyright: ignore[reportPrivateUsage]
    except sqlite3.Error:
        pass


def _add_stream_budget(result: dict[str, Any], db: Path, target: RuntimeTarget, workspace: str | Path) -> None:
    """`stream_budget` when the session this ask used is now at or above its resumed-turn budget: the next resume of
    it is refused (sync P1), so the caller learns it one turn ahead."""
    from peerhub.extensions.adapters.profiles import DEFAULT_STREAM_BUDGET, stream_budget
    from peerhub.extensions.stream_health import reuse_count
    session: object = result.get("session")
    handle: object = cast(dict[str, Any], session).get("handle") if isinstance(session, dict) else None
    if not isinstance(handle, str) or getattr(target, "stateless", False):
        return
    try:
        budget = stream_budget(workspace)
    except (OSError, ValueError):
        budget = DEFAULT_STREAM_BUDGET
    with read_snapshot(db) as conn:
        turns = reuse_count(conn, handle)
        if result.get("certainty") == "TERMINAL" and result.get("record_id") == result.get("requested_record_id"):
            cost = last_turn_cost(conn, result.get("delivery_id"), workspace)
            if cost["review_resume_advised"] or cost["resume_costly"]:
                result["peer_resume_budget"] = cost
    if turns is not None and turns >= budget:
        result["stream_budget"] = {"resumed_turns": turns, "turn_budget": budget}


_PER_ATTEMPT_METADATA = ("ask_workspace", "ask_workspace_head", "allow_heavy")  # facts outside request identity


def _refuse_heavy_resume(read_store: Callable[[], Any], target: RuntimeTarget, peer_id: str, sid: str,
                         generation: str | None, selector: str, workspace: str | Path) -> None:
    """Sync P1: refuse before any provider call a resume of the session dispatch would select when it is at or above
    the resumed-turn budget. Recovery and selector errors keep their own precedence, so they skip this check."""
    from peerhub.extensions.adapters.profiles import DEFAULT_STREAM_BUDGET, stream_budget
    from peerhub.extensions.bridge_errors import SessionBridgeError
    from peerhub.extensions.stream_health import StreamHeavyError, heavy_turns
    try:
        budget = stream_budget(workspace)
    except (OSError, ValueError):
        budget = DEFAULT_STREAM_BUDGET
    with storage_errors(), read_store() as conn:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"bridge_session_history", "bridge_deliveries"} <= tables or Bridge.has_unsettled_delivery(conn, peer_id, sid):
            return
        try:
            handle = Bridge.preview_session(conn, tables, target, peer_id, sid, generation, selector, None)
        except SessionBridgeError:
            return
        turns = heavy_turns(conn, handle, budget)
    if turns is not None:
        raise StreamHeavyError(
            f"session on stream {sid!r} has {turns}/{budget} resumed turns; start fresh with a handoff "
            f"(--fresh --stream NEW --query-file HANDOFF.md) or pass --allow-heavy to resume anyway")


def _settle_turn(conn: sqlite3.Connection, sid: str, peer_id: str, delivery_id: str, predecessor: Turn | None,
                 generation: str, binding: object, on_settled: Callable[[sqlite3.Connection, Turn, str | None], None] | None) -> None:
    """Record a clean turn's expected predecessor once, then run the settlement hook in the same transaction.

    Lineage is written only from verified proof and only while no other turn followed the predecessor read at claim
    time; a replay after later turns keeps whatever lineage was recorded (or none)."""
    turn = delivery_turn(conn, delivery_id)
    if turn is None or not turn.clean:
        return
    if turn_lineage(conn, sid, peer_id, turn.record_id) is None:
        current = latest_turn(conn, sid, peer_id, exclude_record=turn.record_id)
        same = (current is None) if predecessor is None else (current is not None and current.delivery_id == predecessor.delivery_id)
        if not same or (predecessor is not None and predecessor.seq >= turn.seq):
            return
        record_turn_lineage(conn, sid, peer_id, turn, predecessor.record_id if predecessor is not None else None,
                            workspace_generation=generation, binding=binding if isinstance(binding, str) else None)
    lineage = turn_lineage(conn, sid, peer_id, turn.record_id)
    if on_settled is not None and lineage is not None:
        on_settled(conn, turn, lineage.get("predecessor"))


def provider_traits(kind: str | None) -> ProviderTraits | None:
    """The workspace facts of a built-in peer kind (a CLI spec or an API target class), or None for an unknown kind.
    Shared code asks these instead of naming a provider (R-adapter-boundary)."""
    return None if kind is None else SPECS.get(kind) or API_TARGETS.get(kind)


def build_ask_target(kind: str, workspace: str | Path, *, account: AccountRef | None = None,
                     task_class: str | None = None, file_only: bool = False, web: bool = False,
                     on_timeout_checkpoint: Callable[[float], None] | None = None,
                     **options: Any) -> CliRuntimeTarget | ApiRuntimeTarget:
    """Resolve the local runtime settings shared by asks and batch previews."""
    InvalidWebGrant.check_mode(web=web, writable=options.get("writable", False))
    if kind in API_TARGETS:
        if web:
            raise InvalidWebGrant(f"{kind} does not support --web. Remove --web or use a web-capable CLI peer.")
        return API_TARGETS[kind](workspace, **options)
    if account is not None:
        options["account"] = account
    return CliRuntimeTarget(kind, workspace, task_class=task_class, file_only=file_only,
                            on_timeout_checkpoint=on_timeout_checkpoint, web=web, **options)


def _run_host_check(plan: Any, result: dict[str, Any], target: RuntimeTarget, record_id: str, lease: str | None,
                    deadline: float, *, fresh_run: bool) -> dict[str, Any]:
    """#1213: run the planned host check after this ask's own delivered turn; never fails the peer's reply."""
    from peerhub.extensions.adapters import host_check as host_checks
    if not fresh_run:
        return {"id": plan.entry.id, "status": "skipped", "reason": "replay"}
    delivered = result.get("status") == "delivered" and result.get("record_id") == record_id
    try:
        return host_checks.run(plan, peer_delivered=delivered, own_lease=lease, deadline=deadline,
                               peer_tree_exited=getattr(target, "workspace_tree_exited", None))
    except Exception as exc:  # evidence only: the committed reply stays authoritative
        return {"id": plan.entry.id, "status": "uncertain", "reason": "internal_error", "error": type(exc).__name__,
                "inspect": True}


def _add_scope_breach(result: dict[str, Any], expect_paths: Sequence[str]) -> None:
    """`--expect-paths`: the observed changes that match no expected glob (or `unavailable` when nothing was observed)."""
    if expect_paths and "workspace_changes" in result:
        result["scope_breach"] = workspace_changes.scope_breach(result["workspace_changes"], expect_paths)


_READ_ONLY_WORKSPACE_ERRORS = {
    "workspace_changed": "The workspace changed during a read-only ask.",
    "workspace_check_unavailable": "PeerHub could not verify the workspace after a read-only ask.",
    # #1147: agy ran a granted command outside its sandbox; its effects outside the workspace are unverified.
    "ag_sandbox_bypass": "agy ran a command outside its sandbox (BypassSandbox) during a read-only ask.",
    # #1206: a subagent's commands are recorded in its own conversation, which the bypass check does not read.
    "ag_subagent_unverified": ("agy ran a subagent in this read-only ask's conversation under --sandbox (in this ask "
                               "or an earlier one), or PeerHub has no record of an earlier ask's subagents "
                               "(earlier_turns_unknown). A subagent's commands are not in the conversation record "
                               "PeerHub checks, so a sandbox bypass cannot be ruled out. Continue on a new stream."),
}


def _subagents(terminal: dict[str, Any]) -> list[str]:
    check = terminal.get("ag_bypass_check")
    names = cast(dict[str, object], check).get("subagents") if isinstance(check, dict) else None
    return [clean_text(str(name)) for name in cast(list[object], names)] if isinstance(names, list) else []


def _check_read_only_terminal(terminal: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    result = dict(terminal, workspace_changes=evidence)
    bypassed = terminal.get("ag_sandbox_bypass")
    subagents = _subagents(terminal)
    if evidence.get("count", 0) > 0 or evidence.get("head_changed"):
        reason = "workspace_changed"
    elif isinstance(bypassed, list) and bypassed:
        reason = "ag_sandbox_bypass"
    elif subagents:
        reason = "ag_subagent_unverified"
    elif evidence["status"] == "observed" and not evidence.get("partial"):
        return result
    else:
        reason = "workspace_check_unavailable"
    message = _READ_ONLY_WORKSPACE_ERRORS[reason]
    if reason == "workspace_changed":
        paths = [clean_text(file["path"]) for file in evidence.get("files", ())]
        if evidence.get("head_changed"):
            paths.append("HEAD")
        if paths:
            message += " Changed paths include " + ", ".join(paths) + "."
    elif reason == "ag_sandbox_bypass":
        message += " Commands: " + "; ".join(clean_text(str(command)) for command in cast(list[object], bypassed)) + "."
    elif reason == "ag_subagent_unverified":
        message += " Subagent signals: " + ", ".join(subagents) + "."
    result.pop("partial_response", None)
    return dict(result, reason=reason, error={"code": reason, "message": message}, response=None, reply_complete=False)


class _WorkspaceEvidence:
    """One native invocation's observation window, owned by the ask wrapper."""

    @classmethod
    def attach(cls, bridge: Bridge, token: ClaimToken, target: RuntimeTarget, *, writable: bool) -> _WorkspaceEvidence | None:
        if not isinstance(target, adapters.CliRuntimeTarget):
            return None
        collector = cls(bridge, token, target, writable=writable)
        bridge.before_workspace_invocation = collector.begin
        if not writable:
            bridge.before_workspace_metadata = collector.bind_delivery
            bridge.check_workspace_terminal = collector.check_terminal
            target.workspace_probe_scope = collector.probe_scope
        return collector

    def __init__(self, bridge: Bridge, token: ClaimToken, target: CliRuntimeTarget, *, writable: bool) -> None:
        self.bridge, self.token, self.target = bridge, token, target
        self.writable = writable
        self.redact = Sanitizer(env_secrets(target.env)).clean
        self.writer = uuid.uuid4().hex
        self.worktrees: list[workspace_changes.Worktree] = []
        self.primary: workspace_changes.Worktree | None = None
        self.before: workspace_changes.Snapshot | None = None
        self.before_at_s = 0.0
        self.delivery: str | None = None
        self.scope: dict[str, Any] = {}
        self.read_only_trees: list[workspace_changes.ReadOnlyWorkspace] = []
        self.bridge_store_entries: set[str] = set()
        self.read_only_edits: dict[str, tuple[str, str]] = {}
        self.read_only_edit_seqs: dict[str, tuple[int, int]] = {}
        self._read_only_max_seq = 0
        self._read_only_local_tick = 0
        self.read_only_min_count = 0
        self.read_only_partial = False
        self.local_probe_ids: set[str] = set()
        self.receipt: dict[str, Any] | None = None

    def _note(self, kind: str, **detail: Any) -> None:
        self.bridge._note(self.token, self.delivery, kind, **self.scope, **detail)  # pyright: ignore[reportPrivateUsage]

    def _path_identity(self, path: str) -> str:
        scope = self.delivery or ""
        return hashlib.sha256(f"{scope}\0{path}".encode("utf-8", "surrogatepass")).hexdigest()

    def _display_path(self, path: str) -> str:
        return clean_text(self.redact(path))[:workspace_changes.EVIDENCE_PATH_CHARS]

    def _reset_read_only_delivery(self, delivery: str) -> None:
        # Probe edits seen before any delivery was bound (AG metadata probe) belong to the first delivery; keep them.
        carry = self.delivery is None
        self.delivery = delivery
        self.before = None
        self.receipt = None
        if not carry:
            self.read_only_edits.clear()
            self.read_only_edit_seqs.clear()
            self._read_only_max_seq = 0
            self._read_only_local_tick = 0
            self.read_only_min_count = 0
            self.read_only_partial = False
            self.local_probe_ids.clear()

    def _load_persisted_probes(self, delivery: str) -> None:
        if cast(object, self.token) is None:
            return
        exclude = frozenset(self.local_probe_ids)
        read_evidence = getattr(self.bridge, "read_probe_evidence", None)
        if callable(read_evidence):
            agg = read_evidence(self.token, delivery, exclude_probe_ids=exclude)
            if not isinstance(agg, dict):
                return
            agg_dict = cast(dict[str, Any], agg)
            ws = agg_dict.get("workspace_changes")
            if isinstance(ws, dict):
                ws_dict = cast(dict[str, Any], ws)
                if ws_dict.get("partial") or ws_dict.get("status") != "observed":
                    self.read_only_partial = True
            elif agg_dict.get("partial"):
                self.read_only_partial = True
            raw_edits = agg_dict.get("edits")
            raw_edit_seqs = agg_dict.get("edit_seqs")
            edit_seqs = cast(dict[object, object], raw_edit_seqs) if isinstance(raw_edit_seqs, dict) else {}
            if isinstance(raw_edits, dict):
                for key, value in cast(dict[object, object], raw_edits).items():
                    if isinstance(key, str) and isinstance(value, tuple):
                        pair = cast(tuple[object, ...], value)
                        if len(pair) == 2 and isinstance(pair[0], str) and isinstance(pair[1], str):
                            seq_val = edit_seqs.get(key)
                            seq = seq_val if isinstance(seq_val, int) and not isinstance(seq_val, bool) else 0
                            if seq > self._read_only_max_seq:
                                self._read_only_max_seq = seq
                            order = (seq, 0)
                            existing = self.read_only_edit_seqs.get(key) if key in self.read_only_edits else None
                            if existing is None or order > existing:
                                self.read_only_edits[key] = (pair[0], pair[1])
                                self.read_only_edit_seqs[key] = order
            min_count = agg_dict.get("min_count")
            if isinstance(min_count, int) and not isinstance(min_count, bool) and min_count > 0:
                self.read_only_min_count = max(self.read_only_min_count, min_count)
            return
        read_probes = getattr(self.bridge, "read_probe_changes", None)
        if not callable(read_probes):
            return
        persisted = read_probes(self.token, delivery)
        if not isinstance(persisted, dict):
            return
        ws = cast(dict[str, Any], persisted)
        if ws.get("partial") or ws.get("status") != "observed":
            self.read_only_partial = True
        files = ws.get("files")
        if isinstance(files, list):
            display_seen: dict[str, int] = {}
            for item in cast(list[object], files):
                if isinstance(item, dict):
                    entry = cast(dict[str, Any], item)
                    path, change = entry.get("path"), entry.get("change")
                    if isinstance(path, str) and isinstance(change, str):
                        occ = display_seen.get(path, 0)
                        display_seen[path] = occ + 1
                        key = f"display:{occ}:{path}"
                        existing = self.read_only_edit_seqs.get(key) if key in self.read_only_edits else None
                        if existing is None:
                            self.read_only_edits[key] = (path, change)
                            self.read_only_edit_seqs[key] = (0, 0)
        recorded_count = ws.get("count")
        if isinstance(recorded_count, int) and not isinstance(recorded_count, bool) and recorded_count > 0:
            self.read_only_min_count = max(self.read_only_min_count, recorded_count)

    def bind_delivery(self, delivery: str) -> None:
        if self.delivery != delivery:
            self._reset_read_only_delivery(delivery)
        self.receipt = None
        self._load_persisted_probes(delivery)

    def _discover_read_only_trees(self) -> list[workspace_changes.ReadOnlyWorkspace]:
        if sys.platform != "win32":
            raise PrespawnError("Read-only workspace asks require enforceable process containment on this host.")
        trees: list[workspace_changes.ReadOnlyWorkspace] = []
        for root in (self.target.workspace, *self.target.add_dirs):
            try:
                tree = workspace_changes.ReadOnlyWorkspace.discover(root)
            except (OSError, RuntimeError):
                tree = None
            if tree is None:
                raise PrespawnError("Read-only workspace asks require a verifiable directory for every workspace root.")
            trees.append(tree)
        return trees

    @contextmanager
    def probe_scope(self) -> Generator[None]:
        # AG can probe while collecting execution metadata, before the delivery baseline.
        # #1065: persist a delivery-scoped start marker before the probe and its comparison outcome once it finishes.
        trees = self._discover_read_only_trees()
        probe_id = uuid.uuid4().hex
        note = getattr(self.bridge, "_note", None)
        persist = self.delivery is not None and cast(object, self.token) is not None and callable(note)
        if persist and note is not None:
            note(self.token, self.delivery, "workspace_probe_started", probe_id=probe_id)
        before = self._try_read_only_snapshot(trees, baseline=True)
        completed = False
        try:
            yield
            completed = True
        finally:
            edits, partial = self._record_read_only_changes(before, self._try_read_only_snapshot(trees))
            if not completed:
                partial = True
                self.read_only_partial = True
            self.local_probe_ids.add(probe_id)
            if persist and note is not None:
                outcome, path_ids = self._format_read_only_receipt_with_ids(
                    edits, partial=partial or len(edits) > _MAX_PROBE_MERGE_PATHS,
                )
                # Retain identities beyond the displayed files so later probes can supersede them.
                ordered = sorted(edits.items(), key=lambda item: (item[1][0], item[1][1], item[0]))
                path_merge = [[key.removeprefix("id:"), path, change]
                              for key, (path, change) in ordered[:_MAX_PROBE_MERGE_PATHS]]
                detail: dict[str, Any] = {"probe_id": probe_id, "workspace_changes": outcome, "path_merge": path_merge}
                if path_ids:
                    detail["path_ids"] = path_ids
                note(self.token, self.delivery, "workspace_probe_finished", **detail)
                read_seq = getattr(self.bridge, "read_probe_seq", None)
                finished_seq = (read_seq(self.token, self.delivery, probe_id)
                                if callable(read_seq) and self.delivery is not None else None)
                if isinstance(finished_seq, int) and not isinstance(finished_seq, bool):
                    if finished_seq > self._read_only_max_seq:
                        self._read_only_max_seq = finished_seq
                    order = (finished_seq, self._read_only_local_tick)
                    for key in edits:
                        self.read_only_edit_seqs[key] = order

    def begin(self, delivery: str, invocation: int) -> None:
        workspace = self.target.workspace
        self.target.workspace_contain_tree = False
        self.target.read_only_workspace_paths = ()
        self.target.workspace_tree_exited = None
        self.target.workspace_root_exited = True
        self.target.workspace_activity = None
        if not self.writable:
            if self.before is None or self.delivery != delivery:
                if self.delivery != delivery:
                    self._reset_read_only_delivery(delivery)
                self._load_persisted_probes(delivery)
                self.read_only_trees = self._discover_read_only_trees()
                self.before = self._read_only_snapshot(self.read_only_trees, baseline=True)
                store = Path(self.bridge.claims.db_path).resolve()
                owned_paths = (store, store.with_name(store.name + "-wal"), store.with_name(store.name + "-shm"))
                self.bridge_store_entries = {
                    prefix + label + owned.relative_to(root).as_posix()
                    for prefix, tree in self._read_only_roots(self.read_only_trees)
                    for label, root in tree.paths
                    for owned in owned_paths
                    if owned.is_relative_to(root)
                }
                if self.bridge_store_entries:
                    # Bridge writes launch and start receipts before release, then settles after the exit snapshot.
                    self.target.workspace_before_release = self.before_release
            if self.before["partial"]:
                causes = sorted(set(self.before.get("partial_causes", ())))
                at = workspace_changes.baseline_refusal_path(causes, self.before.get("partial_cause_paths", {}))
                raise PrespawnError(
                    workspace_changes.baseline_refusal(causes, at=at),
                    evidence_detail={"reason": "read_only_baseline_partial", "partial_causes": causes,
                                     **({"at": at} if at is not None else {})})
            self.receipt = None
            self.target.read_only_workspace_paths = tuple(path for tree in self.read_only_trees for _, path in tree.paths)
            self.target.workspace_contain_tree = True
            self.target.workspace_after_exit = self.after_exit
            return
        # Register every granted Git worktree, including additional writable roots.
        unavailable = False
        alone = False
        for index, root in enumerate((workspace, *self.target.add_dirs)):
            try:
                tree = workspace_changes.Worktree.discover(root)
                if index == 0:
                    self.primary = tree
                if tree is None or tree in self.worktrees:
                    continue
                exclusive = tree.enter(self.writer)
                self.worktrees.append(tree)
                if index == 0:
                    alone = exclusive
            except Exception:
                # Keep registering other roots so their collectors observe an overlap.
                unavailable = True
        if unavailable or self.primary is None:
            return
        self.target.workspace_activity = self.activity
        try:
            if alone and self.primary.alone(self.writer, workspace):
                # Comparison bounds use the claim clock. Progress uses monotonic provider I/O ticks.
                self.before_at_s = self.bridge.claims.now()
                self.before = workspace_changes.snapshot(workspace)
        except (OSError, RuntimeError, sqlite3.Error):
            pass
        self.delivery = delivery
        self.scope = dict(invocation_no=invocation, claim_generation=self.token.generation,
                          workspace_generation=self.token.workspace_generation,
                          workspace_id=self.primary.identity, collector_id=self.writer)
        try:
            self._note("workspace_progress_v1", progress="invoked", observed_monotonic_s=time.monotonic())
        except (OSError, sqlite3.Error, InvocationMarkerError):
            self.before = None

    def activity(self, tick: float) -> None:
        if self.delivery is None:
            return
        try:
            with storage_wait_budget(0.05):
                self._note("workspace_progress_v1", progress="output", observed_monotonic_s=tick)
        except (OSError, sqlite3.Error, StaleClaimError, InvocationMarkerError):
            pass  # Dropping a progress sample under contention keeps execution and silence timing independent.

    @staticmethod
    def _read_only_roots(
        trees: Sequence[workspace_changes.ReadOnlyWorkspace],
    ) -> Iterable[tuple[str, workspace_changes.ReadOnlyWorkspace]]:
        for index, tree in enumerate(trees):
            yield (f"../add-dir-{index}/" if index else ""), tree

    def _read_only_snapshot(self, trees: Sequence[workspace_changes.ReadOnlyWorkspace], *,
                            baseline: bool = False) -> workspace_changes.Snapshot:
        entries: dict[str, workspace_changes.Entry] = {}
        partial = False
        causes: set[str] = set()
        cause_paths: dict[str, str] = {}
        incomplete_prefixes: list[str] = []
        for prefix, tree in self._read_only_roots(trees):
            current = tree.baseline_snapshot() if baseline else tree.snapshot()
            entries.update({prefix + path: entry for path, entry in current["entries"].items()})
            partial = partial or current["partial"]
            causes.update(current.get("partial_causes", ()))
            for cause, path in current.get("partial_cause_paths", {}).items():
                cause_paths.setdefault(cause, path)
            if not current.get("paths_complete", not current["partial"]):
                incomplete_prefixes.append(prefix)
        return {
            "head": None,
            "entries": entries,
            "partial": partial,
            "partial_causes": sorted(causes),
            "partial_cause_paths": cause_paths,
            "paths_complete": not incomplete_prefixes,
            "incomplete_prefixes": tuple(incomplete_prefixes),
        }

    def _try_read_only_snapshot(self, trees: Sequence[workspace_changes.ReadOnlyWorkspace], *,
                                baseline: bool = False) -> workspace_changes.Snapshot | None:
        try:
            return self._read_only_snapshot(trees, baseline=baseline)
        except (OSError, RuntimeError):
            return None

    def finish(self, delivery: object) -> dict[str, Any]:
        unknown = {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN}
        if not self.writable:
            if self.delivery is None or self.delivery != delivery:
                return unknown
            if self.receipt is not None and self.target.workspace_tree_exited is True:
                return self.receipt
            if self.before is None or self.target.workspace_before_release is not None:
                return self._read_only_receipt(unavailable=True)
            return self._compare_read_only()
        if (self.delivery is None or self.delivery != delivery or self.primary is None or self.before is None
                or self.target.workspace_tree_exited is not True):
            return unknown
        try:
            self.bridge.claims.assert_current(self.token)
            workspace = self.target.workspace
            if not self.primary.alone(self.writer, workspace):
                return unknown
            after = workspace_changes.snapshot(workspace)
            if after is None:
                return unknown
            comparison = workspace_changes.comparison(workspace, self.before, after, self.redact)
            after_at_s = self.bridge.claims.now()
            if after_at_s < self.before_at_s or not self.primary.alone(self.writer, workspace):
                return unknown
            self._note("workspace_comparison_v1", before_at_s=self.before_at_s, after_at_s=after_at_s, **comparison)
            evidence = workspace_changes.changes(self.before, after)
            evidence["comparison_complete"] = comparison["comparison_complete"]
            display_paths = {item["path"]: self._display_path(item["path"]) for item in evidence["files"]}
            return workspace_changes.DisplayChangeEvidence(evidence, display_paths)
        except (OSError, RuntimeError, sqlite3.Error, InvocationMarkerError):
            return unknown

    def before_release(self) -> None:
        try:
            trees = self._discover_read_only_trees()
        except PrespawnError as exc:
            self.read_only_partial = True
            raise RuntimeTargetError("The read-only workspace baseline could not be verified before provider release.") from exc
        release = self._try_read_only_snapshot(trees, baseline=True)
        if (self.before is None or release is None or release["partial"]
                or [tree.paths for tree in trees] != [tree.paths for tree in self.read_only_trees]):
            self.read_only_partial = True
            raise RuntimeTargetError("The read-only workspace baseline could not be verified before provider release.")

        def without_bridge_store(snapshot: workspace_changes.Snapshot) -> workspace_changes.Snapshot:
            return {**snapshot, "entries": {path: entry for path, entry in snapshot["entries"].items()
                                            if path not in self.bridge_store_entries}}

        # Bridge records launch and start in SQLite here. Probe writes were checked separately.
        self._record_read_only_changes(without_bridge_store(self.before), without_bridge_store(release))
        self.receipt = None
        self.read_only_trees = trees
        self.before = release

    def after_exit(self) -> bool:
        self.receipt = self._compare_read_only()
        return self.receipt["status"] == "observed" and self.receipt["count"] == 0 and not self.receipt["partial"]

    def _compare_read_only(self) -> dict[str, Any]:
        if self.before is None or self.target.workspace_tree_exited is not True:
            return self._read_only_receipt(unavailable=True)
        self._record_read_only_changes(self.before, self._try_read_only_snapshot(self.read_only_trees))
        return self._read_only_receipt()

    @staticmethod
    def _diff_read_only(before: workspace_changes.Snapshot | None,
                        after: workspace_changes.Snapshot | None) -> tuple[dict[str, str], bool]:
        if before is None or after is None:
            return {}, True
        return workspace_changes.changed_paths(before, after), bool(before["partial"] or after["partial"])

    def _record_read_only_changes(
        self,
        before: workspace_changes.Snapshot | None,
        after: workspace_changes.Snapshot | None,
    ) -> tuple[dict[str, tuple[str, str]], bool]:
        raw_edits, partial = self._diff_read_only(before, after)
        if partial:
            self.read_only_partial = True
        edits = {
            f"id:{self._path_identity(path)}": (self._display_path(path), change)
            for path, change in raw_edits.items()
        }
        if edits:
            self._read_only_local_tick += 1
            order = (self._read_only_max_seq, self._read_only_local_tick)
            for key, value in edits.items():
                self.read_only_edits[key] = value
                self.read_only_edit_seqs[key] = order
        return edits, partial

    def _format_read_only_receipt_with_ids(
        self,
        edits: Mapping[str, tuple[str, str]],
        *,
        unavailable: bool = False,
        partial: bool = False,
        min_count: int = 0,
    ) -> tuple[dict[str, Any], list[str]]:
        count = max(len(edits), min_count)
        if not count and (unavailable or partial):
            unknown: dict[str, Any] = {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN}
            return (dict(unknown, partial=True) if partial else unknown), []
        ordered = sorted(edits.items(), key=lambda item: (item[1][0], item[1][1], item[0]))
        shown = ordered[:workspace_changes.SHOWN_FILES]
        files = [{"path": display_path, "change": change} for _, (display_path, change) in shown]
        path_ids = [key.removeprefix("id:") for key, _ in shown]
        receipt: dict[str, Any] = {
            "status": "observed",
            "count": count,
            "files": files,
            "head_changed": False,
            "partial": unavailable or partial or count > workspace_changes.SHOWN_FILES,
        }
        receipt["summary"] = workspace_changes.summary(receipt)
        return receipt, path_ids

    def _format_read_only_receipt(
        self,
        edits: Mapping[str, tuple[str, str]],
        *,
        unavailable: bool = False,
        partial: bool = False,
        min_count: int = 0,
    ) -> dict[str, Any]:
        receipt, _ = self._format_read_only_receipt_with_ids(
            edits, unavailable=unavailable, partial=partial, min_count=min_count
        )
        return receipt

    def _read_only_receipt(self, *, unavailable: bool = False) -> dict[str, Any]:
        return self._format_read_only_receipt(
            self.read_only_edits,
            unavailable=unavailable,
            partial=self.read_only_partial,
            min_count=self.read_only_min_count,
        )

    def check_terminal(self, delivery: str, terminal: dict[str, Any]) -> dict[str, Any]:
        self.receipt = self.finish(delivery)
        return _check_read_only_terminal(terminal, self.receipt)

    def close(self) -> None:
        self.target.workspace_activity = None
        self.target.workspace_before_release = None
        self.target.workspace_after_exit = None
        self.target.workspace_probe_scope = None
        self.target.workspace_contain_tree = False
        self.target.read_only_workspace_paths = ()
        if not self.target.workspace_root_exited:
            return  # A later writer can reap the registration once its wrapper exits.
        # Root exit ends registration. The comparison itself requires separate process-tree proof.
        for tree in self.worktrees:
            try:
                tree.leave(self.writer)
            except Exception:
                pass  # A retained registration conservatively suppresses later comparisons.


def _refuse_store_in_read_only_workspace(db: Path, target: CliRuntimeTarget, *, dry_run: bool = False) -> None:
    """#1052: the store changes during the ask, so a read-only comparison that covers it can never pass."""
    lock = quota_refresh_lock_path(db)
    scratch = lock.parent
    owned = (db, scratch.parent, scratch)

    def check(root: Path) -> None:
        if any(_path_within(path, root) for path in owned):
            reason = f"The active store {db} is inside the read-only workspace root {root}."
        elif _path_within(lock, root):
            reason = f"The quota refresh lock for the active store {db} resolves inside the read-only workspace root {root}."
        elif _path_within(root, scratch):
            reason = f"The read-only workspace root {root} is inside scratch for the active store {db}."
        else:
            return
        raise ReadOnlyWorkspaceStoreError(
            f"{reason} Point -w and --add-dir outside that root, "
            "or select a store outside it with --db / PEERHUB_DB."
        )

    for given in (target.workspace, *getattr(target, "add_dirs", ())):
        start = Path(given).resolve()
        check(start)
        candidates: list[Path] = []
        for ancestor in (start, *start.parents):
            dotgit = ancestor / ".git"
            try:
                dotgit.lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                pass  # An inaccessible entry cannot rule out a repository.
            candidates.extend((ancestor, dotgit))
        if not candidates:
            continue
        # Dry runs spawn nothing, so they use the same path checks as unavailable Git.
        roots: Sequence[Path] | None = None
        if not dry_run:
            try:
                roots = workspace_changes.read_only_git_roots(start)
            except (OSError, RuntimeError, ValueError):
                pass  # Git did not return resolvable directories.
        for root in roots or candidates:
            check(root)


@storage_wait_budget(STORAGE_ADMISSION_SECONDS)
def ask(db_path: str | Path, peer_id: str, prompt: str, *, stream_id: str | None = None,
        request_id: str | None = None, author: str = _DEFAULT_AUTHOR, workspace: str | Path | None = None,
        model: str | None = None, effort: str | None = None, timeout_s: TotalInput = UNSET,
        profile: str | None = None, silence_timeout_s: SilenceInput = UNSET, writable: bool = False,
        add_dirs: Sequence[str | Path] = (), web: bool = False, exclusive_writable_root: str | Path | None = None,
        read_dirs: Sequence[str | Path] = (),
        task_class: str | None = None, usage_phase: str | None = None,
        expect_paths: Sequence[str] = (), allow_heavy: bool = False,
        host_check: str | None = None, host_check_args: Sequence[str] = (), _host_check_base: str | None = None,
        max_bytes: int = 1_000_000, runtime: RuntimeTarget | None = None,
        fresh: bool = False, session: str | None = None, downstream_of: str | None = None,
        on_output: Callable[[str], None] | None = None,
        on_timeout_checkpoint: Callable[[float], None] | None = None,
        on_stream_budget: Callable[[], None] | None = None,
        before_claim: Callable[[Path], None] | None = None,
        launch_gate: Callable[[Callable[[bool], ClaimToken | None]], ClaimToken] | None = None,
        before_dispatch: Callable[[Path, str], None] | None = None,
        query_file: str | Path | None = None, notice_alias: bool = False,
        dry_run: bool = False, probe_quota: bool = False, _batch_timeouts: AskTimeouts | None = None,
        _chain_binding: str | None = None, orphan_receipts: bool = False, claim_owner: str | None = None,
        on_invocation: InvocationReservation | None = None,
        on_settled: Callable[[sqlite3.Connection, Turn, str | None], None] | None = None,
        before_append: Callable[[sqlite3.Connection], None] | None = None,
        on_closed: Callable[[list[dict[str, str]]], None] | None = None) -> dict[str, Any]:
    """Ask one peer over the Session Bridge.

    Integration seams (no default caller): ``claim_owner`` renews a stream claim the caller already holds under that
    owner ID; ``on_invocation`` reserves the bridge invocation inside its marker transaction before any provider start
    (see ``InvocationReservation``); ``on_settled(conn, turn, predecessor)`` runs in the fenced settlement transaction
    of this ask's own verified clean terminal turn, after its expected predecessor was recorded as turn lineage;
    ``before_append(conn)`` runs in the prompt-append transaction under the claim and may raise to store nothing.
    ``on_closed(rows)`` hears, as soon as the close commits, of the never-started earlier prompts this ask closed
    (#1308); the result lists them as ``closed_unstarted``.
    ``host_check`` (#1213) names an owner-approved entry of the user's host-checks.toml, planned before the claim and
    run after the peer's turn; ``_host_check_base`` keeps a retry's trusted base at the first attempt's launch HEAD.
    ``exclusive_writable_root`` (#1301) is the one folder the turn may write; it becomes the workspace, and what
    cannot be promised raises ``ExclusiveRootRefusal`` before any store write.
    ``read_dirs`` (#997) are input folders a writable turn may read and may not edit with its file tools; one that
    cannot be taken raises ``ReadDirRefusal`` before the prompt is stored.
    """
    if exclusive_writable_root is not None and runtime is not None:
        raise ValueError("--exclusive-writable-root requires a built-in CLI runtime. Remove the injected runtime.")
    validate_downstream_options(downstream_of, stream_id, request_id, fresh=fresh, session=session)
    selector = normalize_session_selector(fresh=fresh, session=session)
    InvalidWebGrant.check_mode(web=web, writable=writable)
    if web and runtime is not None:
        raise InvalidWebGrant("--web requires a built-in CLI runtime. Remove the injected runtime or omit --web.")
    if not prompt.strip():
        raise ValueError("prompt must not be empty")
    if max_bytes <= 0:
        raise ValueError("output limit must be positive")
    native_runtime = isinstance(runtime, adapters.CliRuntimeTarget)
    if native_runtime and runtime.workspace_writable != writable:
        raise PrespawnError("The injected CLI runtime's write grant must match the ask's writable option.")
    if runtime is not None and (profile is not None or silence_timeout_s is not UNSET or (writable and not native_runtime) or add_dirs or read_dirs):
        raise ValueError("profile/silence timeout/writable must be configured on an explicitly supplied runtime")
    if author == peer_id:
        raise ValueError("ask author and target peer must differ")
    if task_class is not None and task_class not in TASK_CLASSES:
        raise ValueError(f"unknown task class {task_class!r}; use one of {', '.join(TASK_CLASSES)}")
    if usage_phase is not None and usage_phase not in ASK_USAGE_PHASES:
        raise ValueError("usage phase must be readiness or work")
    if expect_paths and not writable:
        raise ValueError("--expect-paths needs --writable")
    # Resolve adapter configuration before any bootstrap/migration or prompt append.
    adapter_ref = None
    account_binding: AccountBinding | None = None
    db = Path(db_path).resolve()
    db_exists = db.is_file()
    has_store_data = db_exists and db.stat().st_size > 0
    with ExitStack() as reads:
        preview_conn = None
        if dry_run and has_store_data:
            with storage_errors():
                preview_conn = reads.enter_context(closing(open_ask_snapshot(db)))
                preview_conn.execute("PRAGMA temp_store=MEMORY")
                preview_conn.execute("BEGIN")

        def read_store() -> AbstractContextManager[sqlite3.Connection]:
            if preview_conn is not None:
                return nullcontext(preview_conn)
            return closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True))

        tables: set[str] = set()
        if has_store_data:
            with storage_errors(), read_store() as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version > SUPPORTED_SCHEMA_VERSION:
                    raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                if "peers" in tables:
                    row = conn.execute("SELECT adapter_ref,metadata_json FROM peers WHERE peer_id=?", (peer_id,)).fetchone()
                    adapter_ref = row[0] if row else None
                    marker = json.loads(row[1]).get("account_bound") is True if row else False
                    if marker or "account_bindings" in tables:
                        from peerhub.extensions import accounts
                        try:
                            account_binding = accounts.get_binding(db, peer_id, conn=conn) if dry_run else accounts.get_binding(db, peer_id)
                        except accounts.AccountError as exc:
                            raise PrespawnError("invalid account binding") from exc
                        if marker != (account_binding is not None):
                            raise PrespawnError("account marker and binding disagree; bind a new peer identity")
                        if account_binding is not None and adapter_ref != account_binding.provider:
                            raise PrespawnError("account adapter and binding disagree")
                elif tables:
                    raise StorageCorruptError("database does not contain the communication Core schema; v0 support is archived on branch legacy/v0-main-final")
        from peerhub.extensions.adapters.profiles import dispatch_exclusions
        from peerhub.extensions.dispatch_policy import WorkspacePact, check_dispatch

        kind = peer_kind(adapter_ref, peer_id)
        if exclusive_writable_root is not None:
            exclusive_root.check_options(provider_traits(kind), exclusive_writable_root, workspace=workspace,
                                         writable=writable, add_dirs=add_dirs, expect_paths=expect_paths,
                                         host_check=host_check)
            workspace = exclusive_writable_root  # one spelling from here on, whatever -w said
        if read_dirs:
            input_dirs.check_options(provider_traits(kind), writable=writable,
                                     unsupported=registry.READ_DIR_UNSUPPORTED)
        exclusions = dispatch_exclusions(workspace)
        check_dispatch(peer_id, kind, exclusions)
        policy = _batch_timeouts or resolve_ask_timeouts(task_class, kind, workspace or Path.cwd(),
                                                        total=timeout_s, silence=silence_timeout_s,
                                                        writable=writable, profile=profile)
        target: RuntimeTarget
        execution_workspace: str | Path | None = None
        account: AccountRef | None = None
        if account_binding is not None:
            from peerhub.extensions.accounts import AccountRef
            if runtime is not None:
                raise PrespawnError("runtime injection is forbidden for an account-bound peer")
            account = AccountRef(account_binding.slot_id)
        if runtime is None:
            if kind is None:
                raise PeerNotFoundError(
                    f"unknown peer {peer_id!r}: register it with --adapter {BUILTIN_PEER_CHOICES}",
                    peer_id=peer_id,
                )
            execution_workspace = workspace or Path.cwd()
            # The documented inline-packet brief marks reviews that do not need shell commands.
            file_only = task_class == "review" and any(
                line.strip().casefold() == "read-only. no tools; answer in chat." for line in prompt.splitlines()
            )
            target = build_ask_target(kind, execution_workspace, account=account, model=model, effort=effort, profile=profile,
                                      silence_timeout_s=policy.silence_seconds, writable=writable, timeout_s=policy.total_seconds,
                                      task_class=task_class, file_only=file_only, web=web,
                                      on_timeout_checkpoint=on_timeout_checkpoint if writable else None,
                                      **({"add_dirs": add_dirs} if add_dirs else {}),
                                      **({"exclusive_root_store": db} if exclusive_writable_root is not None else {}),
                                      **({"read_dirs": read_dirs, "read_dir_store": db} if read_dirs else {}),
                                      max_bytes=max_bytes, on_output=on_output, notice_alias=notice_alias)
        else:
            target = runtime
            # An injected runtime names its provider kind even when the peer id is unregistered (fail closed).
            check_dispatch(peer_id, getattr(target, "runtime_kind", None), exclusions)
        chain_attempt: str | None = None
        if _chain_binding is not None:
            try:
                expected, digest, attempt = json.loads(_chain_binding)
                if not isinstance(attempt, str) or uuid.UUID(hex=attempt).hex != attempt:
                    raise ValueError("invalid chain attempt")
            except (ValueError, TypeError, AttributeError) as exc:
                raise PrespawnError("invalid chain binding payload") from exc
            if not isinstance(target, CliRuntimeTarget) or not fresh or runtime is not None or allow_heavy:
                raise PrespawnError("chain binding changed since preflight")
            binding = target.read_only_chain_binding()
            if expected != list(binding) or digest != hashlib.sha256(prompt.encode("utf-8")).hexdigest():
                raise PrespawnError("chain binding changed since preflight")
            target.require_chain_workspace(binding[1])
            chain_attempt = attempt
        host_plan = None
        if host_check is not None:
            from peerhub.extensions.adapters import host_check as host_checks
            if _chain_binding is not None or _batch_timeouts is not None or runtime is not None:
                raise host_checks.HostCheckRefusal("single_ask_only", "chains, batches and injected runtimes refuse --host-check")
            host_plan = host_checks.plan(host_check, host_check_args, workspace=execution_workspace or Path.cwd(),
                                         writable=writable, kind=kind, expect_paths=expect_paths,
                                         add_dirs=cast("tuple[str, ...]", getattr(target, "add_dirs", ())))
            if _host_check_base is not None:
                host_plan = replace(host_plan, base=_host_check_base)
        elif host_check_args or _host_check_base is not None:
            raise ValueError("--host-check-arg needs --host-check")
        if isinstance(target, adapters.CliRuntimeTarget) and not target.workspace_writable:
            _refuse_store_in_read_only_workspace(db, target, dry_run=dry_run)  # before replays and callbacks
        applied_policy = timeout_policy_payload(policy, getattr(target, "silence_mode", None), runtime=runtime)
        rid = request_id or uuid.uuid4().hex
        sid = stream_id or cast(str, default_stream(peer_id, rid, stateless=getattr(target, "stateless", False)))  # rid is known here
        key = f"{_ASK_KEY_PREFIX}{rid}"
        prompt_metadata: dict[str, Any] = {"runtime_kind": target.runtime_kind, "binding": target.binding(),
                                           "session_selector": selector, "web": web}
        if chain_attempt is not None:
            prompt_metadata["chain_attempt"] = chain_attempt
        if downstream_of is not None:
            prompt_metadata["downstream_of"] = downstream_of
        added: list[str] = list(cast("tuple[str, ...]", getattr(target, "add_dirs", ())))
        if added:
            prompt_metadata["add_dirs"] = added  # #517: additional requested workspace roots
        if read_dirs:  # #997: the flag decides, not an injected runtime's attributes
            prompt_metadata["read_dirs"] = list(cast(CliRuntimeTarget, target).read_dirs)
        if task_class is not None:
            prompt_metadata["task_class"] = task_class  # profile stats compare asks of one class
        if usage_phase is not None:
            prompt_metadata["usage_phase"] = usage_phase
        if expect_paths:
            prompt_metadata["expect_paths"] = list(expect_paths)
        if allow_heavy:
            prompt_metadata["allow_heavy"] = True  # the HEAVY guard was overridden (sync P1)
        generation_path = db.parent / "workspace.generation"
        identity_metadata = {"adapter_fingerprint": target.fingerprint(),
                             "workspace_generation": generation_path.read_text(encoding="utf-8") if generation_path.is_file() else None}
        def reservation_digest(generation: str | None) -> str:
            return json_digest(dict(lineage=generation, stream=sid, predecessor=downstream_of, author=author,
                                    key=key, target=peer_id, body=prompt, fingerprint=identity_metadata["adapter_fingerprint"],
                                    options={name: value for name, value in prompt_metadata.items()
                                             if name not in (*_PER_ATTEMPT_METADATA, *identity_metadata)
                                             and (name != "web" or value)}))

        lineage_receipt: dict[str, Any] = {}
        if downstream_of is not None:
            lineage_receipt = {"from_stream": downstream_of,
                               "downstream": dict(from_stream=downstream_of, suggested_stream=None, reason="recorded_lineage")}

        provider = kind if runtime is None else target.runtime_kind
        traits = provider_traits(provider)
        access = getattr(target, "workspace_access", getattr(traits, "workspace_access", None))
        if access is None and provider in API_TARGETS:
            access = "none"  # API constructors can be wrapped by factories without provider traits.
        native = isinstance(target, adapters.CliRuntimeTarget)
        workspace_writable = target.workspace_writable if native else writable
        observe = access != "none" and (not workspace_writable or runtime is None or native)

        def replay_receipt(conn: sqlite3.Connection, delivery: sqlite3.Row, record_id: str) -> dict[str, Any]:
            replay = _read_delivery_result(conn, delivery, peer_id, kind)
            replay.update(lineage_receipt)
            replay.update(request_id=rid, stream_id=sid, peer_id=peer_id, requested_record_id=record_id, web=web)
            if workspace_writable:  # #515: a replay observes nothing
                replay["workspace_changes"] = {"status": "unavailable", "reason": "replay"}
            elif (observe and not workspace_writable
                    and (replay.get("status"), replay.get("reason")) == ("cancelled", "cancelled_before_invoke")
                    and "workspace_changes" not in replay):
                replay["workspace_changes"] = {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN}
            _add_scope_breach(replay, expect_paths)
            if host_check is not None:
                replay["host_check"] = {"id": host_check, "status": "skipped", "reason": "replay"}
            return replay

        settled: sqlite3.Row | None = None
        previous: sqlite3.Row | None = None
        # Validate immutable scoped request identity before inspecting cached execution,
        # and return the original durable result without constructing Bridge or a claim.
        if has_store_data:
            with storage_errors(), read_store() as conn:
                conn.row_factory = sqlite3.Row
                previous = _request_record(conn, sid, author, key)
                if chain_attempt is not None and previous is not None:
                    raise PrespawnError("chain request already exists; inspect saved evidence")
                if lineage_facts := downstream_lineage(conn, sid):
                    lineage_receipt = dict(from_stream=lineage_facts["from_stream"], downstream=lineage_facts)
                if previous is None:
                    _check_downstream_reservation(conn, db, sid, downstream_of, reservation_digest(identity_metadata["workspace_generation"]))
                _refuse_second_ask(conn, target, sid, author, key)
                if previous is not None:
                    previous_metadata = json.loads(previous["metadata_json"])
                    base_metadata = {k: v for k, v in previous_metadata.items()
                                     if k not in ("session_selector", *_PER_ATTEMPT_METADATA, *identity_metadata)}
                    stored_binding = base_metadata.pop("binding", None)
                    base_metadata.setdefault("web", False)
                    # the same request repeats its options (add_dirs, task_class, expect_paths); other options conflict
                    expected_base = {k: v for k, v in prompt_metadata.items()
                                     if k not in ("binding", "session_selector", *_PER_ATTEMPT_METADATA)}
                    if previous["kind"] != "prompt" or json.loads(previous["body_json"]) != prompt or json.loads(previous["targets_json"]) != [peer_id] or base_metadata != expected_base:
                        raise IdempotencyConflictError(f"request {rid!r} conflicts with its stored identity")
                    stored_selector = previous_metadata.get("session_selector")
                    if stored_selector is None:
                        raise LegacySelectorUnsupported(f"Request {rid!r} lacks supported session selector metadata.")
                    if stored_selector != selector:
                        raise IdempotencyConflictError(f"request {rid!r} conflicts with its stored session selector")
                    if any(name not in previous_metadata for name in identity_metadata):
                        raise LegacySelectorUnsupported(f"Request {rid!r} lacks complete session selector identity metadata.")
                    if any(previous_metadata[name] != value for name, value in identity_metadata.items()):
                        raise IdempotencyConflictError(f"request {rid!r} conflicts with its stored fingerprint or workspace lineage")
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='bridge_deliveries'").fetchone():
                        settled = _settled_delivery(conn, sid, peer_id, previous["record_id"])
                    else:
                        settled = None
                    current_binding = prompt_metadata["binding"]
                    if stored_binding != current_binding and not (
                        settled is not None and runtime is None and kind == "cx" and execution_workspace is not None
                        and _packaged_cx_binding_change(stored_binding, current_binding, execution_workspace, model, effort)
                    ):
                        raise IdempotencyConflictError(f"request {rid!r} conflicts with its stored identity")
                    if settled is not None and not dry_run:
                        return replay_receipt(conn, settled, previous["record_id"])
                    if {"bridge_deliveries", "bridge_evidence"} <= tables:
                        overridden = _overridden_request(conn, sid, peer_id, previous["record_id"])
                        if overridden is not None:
                            return dict(_overridden_receipt(previous["record_id"], overridden, orphan_receipts=orphan_receipts),
                                        request_id=rid, stream_id=sid, peer_id=peer_id, web=web)
        elif downstream_of is not None:
            raise DownstreamReservationError(f"stream {downstream_of!r} has no blocked or tainted evidence")
        if exclusive_writable_root is not None and settled is None:  # a stored receipt needs no check of today's folder
            assert kind is not None  # an unknown peer was refused above, and no runtime is injected
            peer_env = ({**os.environ, "CODEX_HOME": account_binding.config_root} if account_binding is not None
                        else cast(CliRuntimeTarget, target).env)
            exclusive_root.check(str(exclusive_writable_root), spec=SPECS[kind], env=peer_env, db=db,
                                 program=registry.resolve_binary(SPECS[kind]) or ())
        if read_dirs and settled is None:  # #997: a stored receipt needs no folder
            launch_target = cast(CliRuntimeTarget, target)
            launch_env = launch_target.env if account_binding is None else dict(os.environ)
            if account_binding is not None:  # the recorded root now, the validated one once the claim is held
                from peerhub.extensions.accounts import ROOT_VARS

                launch_env = {**launch_env, ROOT_VARS[account_binding.provider]: account_binding.config_root}
            launch_target.checked_read_dirs(launch_env)
        validate_policy: Callable[[], object] | None = getattr(target, "validate_execution_policy", None)
        if settled is None and callable(validate_policy):
            validate_policy()
        if previous is None and not dry_run and not getattr(target, "stateless", False):
            from peerhub.extensions.stream_health import workspace_head
            prompt_metadata["ask_workspace"] = str(Path(workspace or Path.cwd()).resolve())
            head = workspace_head(prompt_metadata["ask_workspace"])
            if head is not None:
                prompt_metadata["ask_workspace_head"] = head["head"]
        if (settled is None and previous is None and selector != "fresh" and not allow_heavy and has_store_data
                and not getattr(target, "stateless", False)):
            _refuse_heavy_resume(read_store, target, peer_id, sid, identity_metadata["workspace_generation"], selector,
                                 workspace or Path.cwd())
        quota_refs: Callable[[], list[str] | None] | None = getattr(target, "quota_pools", None)
        quota_pools = [ref.rsplit(":", 1)[-1] for ref in (quota_refs() or [])] if (
            settled is None and runtime is None and kind in SPECS and callable(quota_refs)) else []
        if not dry_run and not probe_quota:
            from peerhub.extensions.quota_refusal import refuse_blocked_pool, resolve_ask_quota_scope

            gate_pools = quota_pools
            # Injected runtimes can use the gate without recording pool-wide refusals.
            if (settled is None and runtime is not None and kind in SPECS
                    and target.runtime_kind == kind and callable(quota_refs)):
                gate_pools = [ref.rsplit(":", 1)[-1] for ref in (quota_refs() or [])]
            account_scope = None
            # The local constructor can be replaced independently of the adapter type.
            if gate_pools and kind is not None and isinstance(target, adapters.CliRuntimeTarget):
                try:
                    launch_env, launch_workspace = target.env, target.workspace
                except (AttributeError, PrespawnError):
                    pass
                else:
                    account_scope = resolve_ask_quota_scope(kind, env=launch_env, workspace=launch_workspace)
            if account_scope is None:
                refuse_blocked_pool(db, kind or peer_id, gate_pools)
            else:
                refuse_blocked_pool(db, kind or peer_id, gate_pools, account_scope=account_scope)
        if dry_run:
            session_handle = None
            stream_exists = False
            resume_cost: dict[str, Any] = {}
            replayed: str | None = settled["delivery_id"] if settled is not None else None
            if has_store_data:
                with storage_errors(), read_store() as conn:
                    stream = conn.execute("SELECT stream_id, state FROM streams WHERE stream_id=?", (sid,)).fetchone()
                    stream_exists = stream is not None
                    if settled is None:
                        try:
                            Bridge.check_preview_claim(conn, tables, peer_id, sid, identity_metadata["workspace_generation"])
                        except ClaimHeldError as exc:  # a dry run records no refusal observation
                            conn.row_factory = sqlite3.Row
                            answer = _held_answer(conn, db, sid, exc.invocation,
                                                  previous["record_id"] if previous is not None else None,
                                                  orphan_receipts=orphan_receipts)
                            if answer is None:
                                raise
                            return {"timeout_policy": applied_policy, "timeout_event": None, **answer,
                                    "request_id": rid, "stream_id": sid, "peer_id": peer_id, "web": web}
                        if account_binding is not None:
                            from peerhub.extensions import accounts
                            try:
                                accounts.validate_launch(db, account_binding, workspace or Path.cwd(), conn=conn)
                            except (accounts.AccountError, PrespawnError) as exc:
                                return {**_account_failure(rid, sid, peer_id, exc), "timeout_policy": applied_policy,
                                        "timeout_event": None, "web": web}
                        generation = identity_metadata["workspace_generation"]
                        preflight_exact = session is not None and previous is None and (
                            "bridge_deliveries" not in tables or not Bridge.has_unsettled_delivery(conn, peer_id, sid))
                        if preflight_exact:
                            session_handle = Bridge.preview_session(conn, tables, target, peer_id, sid, generation, selector, previous)
                        _check_stream_peer(conn, sid, peer_id)
                        if stream is not None and previous is None:
                            CoreStore.check_append_stream(stream)
                        conn.row_factory = sqlite3.Row
                        own_record = previous["record_id"] if previous is not None else None
                        blocked = Bridge.preview_gate(conn, tables, peer_id, sid) if previous is None else None
                        would_store = previous is None and not _stores_nothing_behind(blocked)
                        if previous is not None or would_store:
                            blocked = Bridge.preview_turn(conn, tables, peer_id, sid, own_record) if stream is not None else None
                        if blocked is not None and blocked.detail.get("stored") and blocked.record_id == own_record:
                            replayed = blocked.delivery_id  # its own stored result: the ask returns it and runs nothing
                        elif blocked is not None:
                            failure = _preview_refusal(conn, db, sid, peer_id, kind, blocked, own_record,
                                                       would_store=would_store, orphan_receipts=orphan_receipts)
                            failure.update(request_id=rid, stream_id=sid, peer_id=peer_id, web=web,
                                           timeout_policy=applied_policy, timeout_event=None)
                            if blocked.delivery_id is not None and (
                                    blocked.status != "blocked_uncertain" or blocked.record_id == own_record):
                                failure.update(_read_delivery_timeouts(conn, blocked.delivery_id))
                            for name, value in lineage_receipt.items():
                                failure.setdefault(name, value)
                            return failure
                        if not preflight_exact and replayed is None:
                            session_handle = Bridge.preview_session(conn, tables, target, peer_id, sid, generation, selector, previous)
                        if session_handle is not None and {"bridge_deliveries", "bridge_evidence"} <= tables:
                            last = conn.execute("SELECT delivery_id FROM bridge_deliveries WHERE session_handle=? "
                                                "ORDER BY seq DESC LIMIT 1", (session_handle,)).fetchone()
                            if last is not None:
                                resume_cost["peer_resume_budget"] = last_turn_cost(conn, last[0], workspace)
            elif selector.startswith("sess:"):
                Bridge.check_exact_session(None, target, peer_id, sid, None, time.time())
            session_binding: Callable[[], dict[str, Any]] | None = getattr(target, "session_binding", None)
            settings: dict[str, Any] = session_binding() if callable(session_binding) else {}
            timeout_receipt = dict(timeout_policy=applied_policy, timeout_event=None)
            if replayed is not None:
                assert preview_conn is not None
                timeout_receipt = _read_delivery_timeouts(preview_conn, replayed)
            return dict(peer_id=peer_id, web=web, **settings, timeout_seconds=policy.total_seconds,
                        silence_timeout_seconds=policy.silence_seconds, workspace=str(Path(workspace or Path.cwd()).resolve()),
                        store_exists=db_exists, stream_id=sid, stream_exists=stream_exists,
                        session_mode=None if replayed is not None else ("resumed" if session_handle is not None else "fresh"),
                        session_handle=None if replayed is not None else session_handle,
                        request_id=rid, replay=replayed is not None, **timeout_receipt, **lineage_receipt, **resume_cost)
    if before_claim is not None:
        before_claim(db)
    limits = None
    if on_stream_budget is not None and not fresh and not getattr(target, "stateless", False):
        from peerhub.extensions.adapters.profiles import DEFAULT_STREAM_BUDGET, stream_budget
        try:
            limits = stream_budget(workspace or Path.cwd())
        except (OSError, ValueError):
            limits = DEFAULT_STREAM_BUDGET  # advisory settings cannot prevent an otherwise valid ask
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    lineage = Workspace(Path(db_path).resolve().parent)
    store = CoreStore(db_path, light_preflight=True)
    peer = store.get_peer(peer_id)
    if peer is None:
        store.register_peer(Peer(peer_id=peer_id, adapter_ref=kind or target.runtime_kind))
    if store.get_peer(author) is None:
        store.register_peer(Peer(peer_id=author))
    if downstream_of is None and store.get_stream(sid) is None:
        try:
            store.create_stream(Stream(stream_id=sid, members=[author, peer_id]))
        except AlreadyExistsError:  # another caller created the same conversation
            pass
    prompt_metadata.update(adapter_fingerprint=target.fingerprint(), workspace_generation=lineage.generation())
    claims = ClaimStore(db_path, generation=lineage.generation)
    # Runtime events may be silent until completion; keep the claim alive for the bounded run.
    lease_sec = ask_lease_seconds(policy.total_seconds, getattr(target, "timeout_s", None))
    caller = detect_caller(query_file=query_file, workspace=execution_workspace, include_parent=True)
    bridge = Bridge(store, claims, owner_id=claim_owner or f"ask-{uuid.uuid4().hex}", lease_sec=lease_sec, caller=caller,
                    stream_budget=limits, on_stream_budget=on_stream_budget, timeout_policy=applied_policy)
    bridge.invocation_reservation = on_invocation
    follows: dict[str, Turn | None] = {}  # the turn this ask follows, read under its stream claim

    def prepare_claim(conn: sqlite3.Connection, generation: str, now: float) -> None:
        claims.check_no_downstream_initial(conn, sid, generation, now)
        own = _request_record(conn, sid, author, key)
        stored = own is not None
        follows["predecessor"] = latest_turn(conn, sid, peer_id, exclude_record=own["record_id"] if own is not None else None)
        digest = reservation_digest(generation)
        initial = _check_downstream_reservation(conn, db, sid, downstream_of, digest,
                                               request_stored=stored, generation=generation, now=now)
        if initial:
            assert downstream_of is not None
            if stream_metadata(conn, sid) is None:
                CoreStore.insert_stream(conn, Stream(stream_id=sid, members=[author, peer_id],
                                                     metadata={"from_stream": downstream_of, "downstream_request_digest": digest}))
            caller["downstream_initial_from"] = downstream_of

    def acquire(under_pressure: bool) -> ClaimToken | None:
        with storage_errors():
            reap_dead_asks(db)
            busy = BridgeLedger.launch_check(claims) if under_pressure else None
        try:
            return claims.acquire(peer_id, sid, bridge.owner_id, lease_sec, caller=caller, busy=busy, prepare=prepare_claim)
        except LaunchBusyError:
            return None

    try:
        acquired = launch_gate(acquire) if launch_gate is not None else acquire(False)
    except ClaimHeldError as exc:
        held = exc.invocation
        requested = previous["record_id"] if previous is not None else None
        answer = None
        if held is not None:  # a plain "another ask is running" reads no store before it is recorded and raised
            with claims.snapshot() as conn:
                answer = _held_answer(conn, db, sid, held, requested, orphan_receipts=orphan_receipts)
        if answer is None:
            # prepare_claim's raise names no holder: a downstream initial ask claims this predecessor (not a holder refusal)
            branch = ("held_invocation" if held is not None
                      else "downstream_initial" if exc.owner_id is None else "claim_held")
            record_claim_refused(db_path, claims, peer_id, sid, rid, exc, branch=branch)
            raise
        record_claim_refused(db_path, claims, peer_id, sid, rid, exc, branch="blocked_uncertain")
        # the receipt's own timeout facts, when it has them, stand over these defaults
        return {"timeout_policy": applied_policy, "timeout_event": None, **answer,
                "request_id": rid, "stream_id": sid, "peer_id": peer_id, "web": web}
    assert acquired is not None  # the unconditional acquisition either returns a token or raises
    token: ClaimToken = acquired
    started_at = time.monotonic()
    recovery_result: dict[str, Any] | None = None
    release_git_roots: Callable[[], None] = lambda: None
    leases = ExitStack()
    cx_lease: str | None = None
    try:
        # #1233: while the ask runs, every Git read in this process skips a git inside any of its roots, not only the
        # one it reads. Inside the try, so a failed hold still releases the claim.
        release_git_roots = hold_excluded_roots(
            str(root) for root in (getattr(target, "workspace", None), workspace, *getattr(target, "add_dirs", ()))
            if root is not None)
        host_spec = adapters.SPECS.get(kind) if kind is not None else None
        if writable and host_spec is not None and host_spec.supports_host_check and isinstance(target, adapters.CliRuntimeTarget):
            from peerhub.extensions.adapters import host_check as host_checks
            # T6 (#1213): every writable cx ask is visible to a host check, and waits while one runs.
            try:
                cx_lease = leases.enter_context(host_checks.writable_cx_lease(wait_until=started_at + policy.total_seconds))
            except host_checks.HostCheckRefusal as exc:
                return {**_host_check_lock_failure(rid, sid, peer_id, exc), "timeout_policy": applied_policy,
                        "timeout_event": None, "web": web}
        if account_binding is not None:
            from peerhub.extensions import accounts
            try:
                snapshot = accounts.validate_launch(db, account_binding, workspace or Path.cwd())
                cast(CliRuntimeTarget, target).bind_account_env(snapshot)
            except (accounts.AccountError, PrespawnError) as exc:
                return {**_account_failure(rid, sid, peer_id, exc), "timeout_policy": applied_policy,
                        "timeout_event": None, "web": web}
            if read_dirs:
                cast(CliRuntimeTarget, target).checked_read_dirs(cast(CliRuntimeTarget, target).env)
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            previous = _request_record(conn, sid, author, key)
            if previous is not None:  # a racing writer may have appended the prompt since our read-only preflight
                overridden = _overridden_request(conn, sid, peer_id, previous["record_id"])
                if overridden is not None:
                    return dict(_overridden_receipt(previous["record_id"], overridden, orphan_receipts=orphan_receipts),
                                request_id=rid, stream_id=sid, peer_id=peer_id, web=web)
                recorded = json.loads(previous["metadata_json"])
                if "web" not in recorded and not web:
                    prompt_metadata.pop("web", None)  # keep the stored idempotency identity for legacy asks
                for name in _PER_ATTEMPT_METADATA:
                    if name in recorded:
                        prompt_metadata[name] = recorded[name]
                    else:
                        prompt_metadata.pop(name, None)
        def prompt_guard(conn: sqlite3.Connection, **scope: Any) -> None:
            if scope["stream_id"] != token.stream_id:
                raise ClaimScopeError("prompt and delivery claim must share a Stream")
            claims.check(conn, token)
            if chain_attempt is not None and _request_record(conn, sid, author, key) is not None:
                raise PrespawnError("chain request already exists; inspect saved evidence")
            _check_downstream_reservation(conn, db, sid, downstream_of, reservation_digest(token.workspace_generation),
                                          request_stored=previous is not None, generation=token.workspace_generation)
            _refuse_second_ask(conn, target, sid, author, key)  # again under the claim: the stream is reserved before anything is sent
            _check_stream_peer(conn, sid, peer_id)
            if before_append is not None:
                before_append(conn)
            if previous is None:  # R-ask-blocked-no-append: a new prompt would only queue behind an uncertain turn
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                factory, conn.row_factory = conn.row_factory, sqlite3.Row
                try:
                    blocked = Bridge.preview_gate(conn, tables, peer_id, sid)
                finally:
                    conn.row_factory = factory
                if _stores_nothing_behind(blocked):
                    raise _StreamBlocked(blocked)
        if previous is None:
            bridge.validate_selector_before_append(token, target, selector)
        try:
            rec = store.append_record(stream_id=sid, author_peer_id=author, kind="prompt", body=prompt,
                                      targets=[peer_id], idempotency_key=key,
                                      metadata=prompt_metadata,
                                      created_at=previous["created_at"] if previous else utc_now_iso(), guard=prompt_guard)
        except _StreamBlocked as exc:
            failure = asdict(exc.result)
            failure.update(request_id=rid, stream_id=sid, peer_id=peer_id, response=None, prompt_stored=False,
                           requested_record_id=None, web=web)
            _mark_progress(failure, None)  # the same answer as `--dry-run`: pending_earlier_record / blocked_uncertain
            failure.update(_blocked_receipt(db, sid, exc.result, orphan_receipts=orphan_receipts),
                           timeout_policy=applied_policy, timeout_event=None)
            failure.update({name: value for name, value in lineage_receipt.items() if name not in failure})
            recovery_result = failure
            return failure
        finish_storage_admission()
        ev = bridge.execution_evidence(rec.record_id, peer_id)
        latest = ev["deliveries"][-1] if ev["deliveries"] else None
        # Cancellation or closure (by an operator, or by a later ask: #1308) can commit between the read-only replay
        # check and acquiring this claim. A settled own record runs nothing.
        operator_closed = any(BridgeLedger.operator_closed(d) for d in ev["deliveries"])
        if operator_closed or any(d["acked"] and d["certainty"] == NOT_STARTED for d in ev["deliveries"]):
            with read_snapshot(db) as conn:
                closed = _settled_delivery(conn, sid, peer_id, rec.record_id)
                if (latest is not None and latest["acked"] and latest["certainty"] == NOT_STARTED
                        and latest["result_json"] is None
                        and (closed is None or closed["delivery_id"] != latest["delivery_id"])):
                    raise StorageCorruptError(f"Acknowledged delivery {latest['delivery_id']!r} has no result or matching cancellation evidence.")
                assert closed is not None or not operator_closed
                if closed is not None:
                    return replay_receipt(conn, closed, rec.record_id)
        terminal = next((d for d in reversed(ev["deliveries"]) if d["certainty"] == "TERMINAL" and d["acked"]), None)
        refused = next((d for d in reversed(ev["deliveries"]) if d["certainty"] == "STARTED" and d["acked"]
                        and bridge.delivery_details(d["delivery_id"]).get("task_outcome") == "NOT_EXECUTED"), None)
        check_cc_rules = False
        cc_rules_paths = None
        if terminal:
            result = asdict(CycleResult("recovered_terminal", rec.record_id, terminal["delivery_id"], "TERMINAL",
                                       terminal["response_record_id"], terminal["session_generation"]))
            if workspace_writable:
                result["workspace_changes"] = {"status": "unavailable", "reason": "replay"}
        elif refused:
            result = asdict(CycleResult("not_executed", rec.record_id, refused["delivery_id"], "STARTED",
                                       session_generation=refused["session_generation"],
                                       detail=bridge.delivery_details(refused["delivery_id"])))
            if workspace_writable:
                result["workspace_changes"] = {"status": "unavailable", "reason": "replay"}
        else:
            def refresh_before_dispatch() -> None:
                if (before_dispatch is not None and runtime is None and account_binding is None
                        and kind in SPECS and peer_kind(None, peer_id) == kind):
                    try:
                        before_dispatch(db, kind)
                    except Exception:
                        pass  # Advisory collection must not strand the persisted prompt.

            collector = _WorkspaceEvidence.attach(bridge, token, target, writable=workspace_writable) if observe else None
            if observe and collector is None and not workspace_writable:
                raise PrespawnError("Read-only workspace asks require an observable, contained runtime.")
            spec = SPECS.get(kind) if kind is not None else None
            check_cc_rules = writable and task_class == "implement" and spec is not None and spec.needs_rules_preflight
            if check_cc_rules:
                cc_rules_paths = _missing_cc_rules(execution_workspace or workspace or Path.cwd())
            closed_unstarted: list[dict[str, str]] = []

            def record_closed(found: list[dict[str, str]]) -> None:
                closed_unstarted.extend(found)
                with read_snapshot(db) as conn:  # a closed prompt was never a turn: read the predecessor again
                    follows["predecessor"] = latest_turn(conn, sid, peer_id, exclude_record=rec.record_id)
                if on_closed is not None:
                    on_closed(found)

            try:
                result = asdict(bridge.run_cycle(token, target, pact=WorkspacePact.configured(),
                                                before_dispatch=refresh_before_dispatch,
                                                own_record=rec.record_id, on_closed=record_closed))
                if closed_unstarted:
                    result["closed_unstarted"] = closed_unstarted
                if observe:
                    result["workspace_changes"] = (collector.finish(result.get("delivery_id")) if collector is not None
                                                   else {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN})
                    if (not workspace_writable and collector is not None and collector.delivery is not None
                            and result["status"] == "uncertain"):
                        result = _check_read_only_terminal(result, result["workspace_changes"])
            finally:
                if collector is not None:
                    collector.close()
            if quota_pools and result.get("record_id") == rec.record_id:  # not an earlier queued ask's turn
                from peerhub.extensions.quota_refusal import record_refusal
                try:
                    ref = record_refusal(db, kind or peer_id, quota_pools,
                                         {**result, **bridge.delivery_details(result.get("delivery_id")),
                                          "requested_record_id": rec.record_id})
                    if ref is not None:
                        result["quota_pool"] = ref
                except Exception:
                    pass  # advisory: the committed turn stays authoritative
            if not getattr(target, "stateless", False) and (workspace_writable or not observe or (
                    result["workspace_changes"].get("status") == "observed"
                    and not any(result["workspace_changes"].get(key) for key in ("count", "head_changed", "partial")))):
                _record_workspace_head(db, sid, peer_id, result.get("delivery_id"), workspace or Path.cwd())
        cycle_status = result.get("status")
        if result.get("delivery_id") is not None:
            with read_snapshot(db) as conn:
                delivered = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (result["delivery_id"],)).fetchone()
                if delivered is not None and delivered["acked"] and delivered["result_json"] and delivered["certainty"] in ("NOT_STARTED", "STARTED", "TERMINAL"):
                    restored = _read_delivery_result(conn, delivered, peer_id, kind)
                    if "workspace_changes" in result:
                        restored.pop("workspace_changes", None)
                    result.update(restored)
                    if cycle_status == "delivered" and result.get("status") == "recovered_terminal" and delivered["certainty"] == "TERMINAL":
                        result["status"] = "delivered"
                elif result["status"] != "blocked_uncertain" or result["record_id"] == rec.record_id:
                    if cycle_status == "failed_not_started":
                        _restore_prespawn_refusal(conn, result["delivery_id"], result)
                    result.update(_read_delivery_timeouts(conn, result["delivery_id"]))
                    if phase_usage := read_phase_usage(conn, result["delivery_id"]):
                        result["phase_usage"] = phase_usage
                if (delivered is not None and delivered["result_json"] is None
                        and (cancel_ev := _cancel_evidence(conn, delivered)) is not None
                        and isinstance(stored_changes := cancel_ev.get("workspace_changes"), dict)):
                    result["workspace_changes"] = stored_changes  # #1037: a resumed cancel keeps the probe's edits
        result.setdefault("timeout_policy", applied_policy)
        result.setdefault("timeout_event", None)
        if result["status"] == "blocked_uncertain":
            result.update(_blocked_receipt(db, sid, CycleResult("blocked_uncertain", result.get("record_id"),
                                                                result.get("delivery_id"), result.get("certainty"),
                                                                detail=result.get("detail") or {}),
                                           orphan_receipts=orphan_receipts, own_record=rec.record_id,
                                           queued_peer=None if result.get("record_id") == rec.record_id else peer_id))
        for name, value in lineage_receipt.items():
            result.setdefault(name, value)
        if result["status"] in ("blocked_uncertain", "uncertain"):
            recovery_result = result
        _add_scope_breach(result, expect_paths)
        if host_plan is not None:
            result["host_check"] = _run_host_check(host_plan, result, target, rec.record_id, cx_lease,
                                                   started_at + policy.total_seconds, fresh_run=not terminal and not refused)
        result.update({key: value for key, value in bridge.delivery_details(result.get("delivery_id")).items()
                       if key not in REPLY_EVIDENCE_KEYS})
        if isinstance(result.get("detail"), dict):
            for k in ("task_outcome", "reason", "refusal_reason", "reset_time", "resets_at", "message", "worker_exit",
                      "provider_limit"):
                if k in result["detail"] and k not in result:
                    result[k] = result["detail"][k]
        result.update(request_id=rid, stream_id=sid, peer_id=peer_id, requested_record_id=rec.record_id, web=web)
        result.setdefault("response", None)
        if result.get("certainty") == "TERMINAL" and isinstance(result.get("response"), str) and not result["response"].strip():
            result["empty_response"] = True
            result["task_effects"] = "unverified"
        _mark_empty_denial(result, peer_id, kind)
        _mark_reply_verification(result)
        _mark_progress(result, rec.record_id)
        if check_cc_rules:
            # Only the worktree's optional local settings file; the per-ask grant is always sent (#676).
            result["cc_local_settings"] = "unchecked" if cc_rules_paths is None else "absent"
        _add_stream_budget(result, db, target, workspace or Path.cwd())
        if result.get("delivery_id") is not None and result.get("record_id") == rec.record_id:
            try:
                with read_snapshot(db) as conn:  # an ordinary replay or failed turn takes no writer lock
                    turn = delivery_turn(conn, result["delivery_id"])
                    settle = turn is not None and turn.clean and (
                        on_settled is not None or turn_lineage(conn, sid, peer_id, turn.record_id) is None)
                if settle:
                    with claims.fenced(token) as conn:
                        _settle_turn(conn, sid, peer_id, result["delivery_id"], follows.get("predecessor"),
                                     token.workspace_generation, prompt_metadata.get("binding"), on_settled)
            except Exception as exc:  # the committed turn stays authoritative; a missing lineage only holds queues
                result["lineage_error"] = type(exc).__name__
        if not terminal and not refused:
            # Operation timing is activity evidence, never manufactured provider usage/quota.
            from peerhub.extensions.observation import ObservationStore
            from peerhub.extensions.observation_model import EvidenceState, Observation
            now = utc_now_iso()
            try:
                obs_payload: dict[str, Any] = {
                    "operation_elapsed_seconds": time.monotonic() - started_at,
                    "status": result["status"], "certainty": result.get("certainty"), "record_id": rec.record_id
                }
                if "reason" in result:
                    obs_payload["reason"] = result["reason"]
                if "reset_time" in result:
                    obs_payload["reset_time"] = result["reset_time"]
                ObservationStore(db_path).persist(Observation(
                    observation_id=uuid.uuid4().hex, subject_ref=peer_id, kind="activity", source="session_bridge.ask",
                    observed_at=now, captured_at=now, state=EvidenceState.MEASURED,
                    payload=obs_payload))
            except Exception as exc:
                result["observation_error"] = type(exc).__name__  # committed response truth remains authoritative
        _set_ask_error(result)
        if account_binding is not None:
            result.setdefault("env_scrubbed", list(cast(CliRuntimeTarget, target).env_scrubbed))
        return result
    finally:
        release_git_roots()
        finish_storage_admission()
        leases.close()
        try:
            claims.release(token)
        except StaleClaimError:
            pass  # expiry/takeover cannot release a new owner's claim
        if recovery_result is not None:
            try:
                with closing(open_ask_snapshot(db)) as conn:
                    conn.row_factory = sqlite3.Row
                    if candidate := downstream_candidate(conn, db, sid, peer=peer_id):
                        recovery_result["downstream"] = candidate
            except sqlite3.Error:
                pass  # a failed advisory read cannot change the committed outcome
