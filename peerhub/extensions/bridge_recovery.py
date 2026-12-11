"""Operator inspection and fenced closure of a stranded STARTED prompt."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from peerhub.core.models import json_digest
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.extensions import bridge_registry, session_receipts, workspace_changes
from peerhub.extensions.bridge_claims import JOB_EXIT_EVIDENCE_SQL, ClaimStore, ClaimToken, StaleClaimError, read_snapshot
from peerhub.extensions.bridge_ledger import BridgeLedger, DeadlineLaunch, DeadlineWitnesses, PersistedRecord, reservation_fence
from peerhub.extensions.delivery_reads import invocation_marker_join, invocation_process_fields
from peerhub.extensions.liveness import PROCESSES_DEAD, ask_process_state, claim_wrapper_alive, recorded_job_name


class WorkspaceGenerationError(ValueError):
    """Closure requires a readable workspace generation marker."""


def read_abandon_generation(db: Path) -> str:
    try:
        generation = (db.parent / "workspace.generation").read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise WorkspaceGenerationError("Cannot abandon an ask without workspace.generation beside the store") from exc
    except (OSError, UnicodeError) as exc:
        raise WorkspaceGenerationError("Cannot read workspace.generation beside the store") from exc
    if not generation.strip():
        raise WorkspaceGenerationError("Cannot abandon an ask with an empty workspace.generation")
    return generation


def _open_delivery(conn: sqlite3.Connection, stream: str, peer: str) -> sqlite3.Row | None:
    """Only the latest attempt is in flight. Recorded refusals have their own recovery."""
    return conn.execute(
        "SELECT d.*,r.metadata_json FROM (SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? "
        "ORDER BY seq DESC LIMIT 1) d JOIN records r USING(record_id) WHERE r.kind='prompt' "
        "AND d.certainty='STARTED' AND d.acked=0 AND d.result_json IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM bridge_evidence WHERE delivery_id=d.delivery_id AND kind='refusal_detected' "
        "AND json_extract(detail,'$.task_outcome')='NOT_EXECUTED')", (stream, peer)).fetchone()


def invocation_stopped(conn: sqlite3.Connection, delivery_id: str) -> bool:
    """Use the delivery's own evidence even after its lease expires or changes hands."""
    evidence = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id "
        "AND (m.seq IS NULL OR e.seq>m.seq) AND (e.kind='processes_dead' OR "
        "(e.kind IN ('no_terminal','runtime_error','runtime_timeout') AND "
        "CASE WHEN json_valid(e.detail) THEN json_type(e.detail,'$.termination_confirmed')='true' "
        "OR json_type(e.detail,'$.local_invocation_finished')='true' ELSE 0 END))) AS stopped,"
        "EXISTS (SELECT 1 FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id AND e.seq>m.seq "
        f"AND {JOB_EXIT_EVIDENCE_SQL}) AS job_exit,"
        "(SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id AND e.kind='launch_reserved' "
        "AND (m.seq IS NULL OR (e.seq>m.seq AND ("
        "json_type(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.invocation_no') IS NULL OR "
        "json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.invocation_no')="
        "json_extract(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.invocation_no')))) "
        "ORDER BY e.seq DESC LIMIT 1) AS launch_detail,"
        "json_type(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.timeout_policy.socket_timeout_seconds') "
        "IN ('integer','real') AS in_process_transport,"
        + invocation_process_fields("d.delivery_id")
        + "FROM bridge_deliveries d " + invocation_marker_join("d.delivery_id") + "WHERE d.delivery_id=?",
        (delivery_id,)).fetchone()
    if evidence is None:
        return False
    launch = DeadlineLaunch.read(evidence["provider_detail"])
    if recorded_job_name(evidence["launch_detail"]) is not None or recorded_job_name(evidence["provider_detail"]) is not None:
        # A scoped sweep keeps the witness through the commit. This reader can use its durable proof.
        return bool(evidence["job_exit"])
    if evidence["stopped"]:
        return True
    if evidence["in_process_transport"]:
        return claim_wrapper_alive(evidence["caller_detail"]) is False
    if launch is not None:
        return launch.wrapper_alive(evidence["caller_detail"]) is False and launch.observe() == "empty"
    return ask_process_state(evidence["caller_detail"], evidence["provider_detail"], require_parent_exit=False) == PROCESSES_DEAD


def job_unobservable_holds(db: Path, stream: str | None, peer: str | None) -> int | None:
    try:
        generation = read_abandon_generation(db)
        with read_snapshot(db) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"bridge_claims", "bridge_deliveries", "bridge_invocations", "bridge_invocation_resolutions", "bridge_evidence"} <= tables:
                return 0
            rows = BridgeLedger.claim_activity(conn, generation, time.time(), include_expired=True)
            holds = sum(launch.observe() == "unknown" for row, launch in BridgeLedger.orphan_deadlines(rows)
                        if launch.job is not None and (stream is None or row["stream_id"] == stream)
                        and (peer is None or row["peer_id"] == peer))
            return holds if generation == read_abandon_generation(db) else None
    except (OSError, sqlite3.Error, ValueError):
        return None


def orphan_override(db: Path, delivery: str, invocation: int, *, apply: bool = False,
                    expect_fence: str | None = None, reason: str | None = None) -> dict[str, Any]:
    def refused(cause: str) -> dict[str, Any]:
        return {"status": "refused", "reason": cause}

    reason = (reason or "").strip()
    if apply and not expect_fence:
        return refused("expected_fence_required")
    if apply and reason in ("", "REASON"):
        return refused("override_reason_required")
    with (ClaimStore.existing_transaction(db) if apply else read_snapshot(db)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
        generation, now = read_abandon_generation(db), time.time()
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"bridge_claims", "bridge_deliveries", "bridge_invocations", "bridge_invocation_resolutions", "bridge_evidence"} <= tables:
            return refused("override_fence_changed")
        result = dict(delivery_id=delivery, invocation_no=invocation, outcome="UNCERTAIN", termination_confirmed=None)
        if apply:
            for audit in conn.execute("SELECT seq,detail FROM bridge_evidence WHERE delivery_id=? "
                                      "AND kind='orphan_hold_overridden' ORDER BY seq DESC", (delivery,)):
                detail = json.loads(audit["detail"])
                if (detail.get("invocation_no"), detail.get("workspace_generation"), detail.get("fence"), detail.get("reason")) == (
                        invocation, generation, expect_fence, reason):
                    return dict(status="applied", audit_id=audit["seq"], **result)
        scope = conn.execute("SELECT stream_id,peer_id FROM bridge_deliveries WHERE delivery_id=?", (delivery,)).fetchone()
        if scope is None:
            return refused("override_fence_changed")
        row = BridgeLedger.claim_activity(conn, generation, now, include_expired=True, scope=(scope[0], scope[1])).fetchone()
        if (row is None or (row["delivery_id"], row["invocation_no"]) != (delivery, invocation)
                or (launch := BridgeLedger.reserved_job(row)) is None):
            return refused("override_fence_changed")
        digest = json_digest(reservation_fence(row), strict=False)
        if apply and digest != expect_fence:
            return refused("override_fence_changed")
        verdict = launch.hold_reason(row["caller_detail"])
        if verdict != "job_unobservable":
            return refused(verdict)
        if generation != read_abandon_generation(db):
            return refused("override_fence_changed")
        if not apply:
            argv = ["peerhub", "--db", str(db), "monitor", "orphan-override", "--delivery", delivery, "--invocation", str(invocation),
                    "--apply", "--expect-fence", digest, "--reason", "REASON"]
            return dict(status="preview", fence=digest, reason=verdict, apply_argv=argv,
                        residual_risk="The original invocation or external effects may still be active. Inspect the workspace before applying.",
                        stream_id=row["stream_id"], peer_id=row["peer_id"], **result)
        certainty = row["certainty"]
        if certainty == "NOT_STARTED":
            BridgeLedger._promote_invocation(conn, delivery, invocation, row["generation"], now)  # pyright: ignore[reportPrivateUsage]
            certainty = "MAY_HAVE_STARTED"
        detail = dict(fence=digest, workspace_generation=generation, claim_generation=row["generation"], invocation_no=invocation,
                      prior_observation=verdict, process_account={"wrapper": "dead", "tree": "unknown"}, reason=reason,
                      outcome="UNCERTAIN", termination_confirmed=None, observed_at_s=now)
        audit = conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                             "VALUES (?,?,?,'orphan_hold_overridden',?,?)",
                             (delivery, row["stream_id"], row["peer_id"], certainty, session_receipts.dumps(detail)))
        BridgeLedger.expire_dead_claim(conn, row, generation, now)
        return dict(status="applied", audit_id=audit.lastrowid, **result)


def _exit_without_provider(row: sqlite3.Row) -> bool:
    """A confirmed exit can stand alone when this invocation recorded no provider process."""
    if not row["job_exit"] or row["launch_detail"] is not None:
        return False
    if row["provider_detail"] is None:
        return True
    try:
        started: object = json.loads(row["provider_detail"])
    except ValueError:
        return False
    if not isinstance(started, dict):
        return False
    keys = {str(key) for key in cast("dict[object, object]", started)}
    return {
        "provider_pid", "provider_created", "provider_identity", "provider_job", "deadline_monotonic",
    }.isdisjoint(keys)


def _dead_owner(row: sqlite3.Row, now: float, *, explain_hold: bool = False) -> bool:
    generation = row["invocation_generation"] or row["delivery_generation"]
    if generation != row["generation"]:
        if explain_hold:
            raise ValueError("The replacement owner has no matching invocation. Retry after its lease expires.")
        return False
    if row["claim_detail"] is not None:
        if claim_wrapper_alive(row["claim_detail"], reused_is_gone=True) is not False:
            return False
        if row["job_exit"]:
            if recorded_job_name(row["launch_detail"]) is not None or recorded_job_name(row["provider_detail"]) is not None:
                return True
            if _exit_without_provider(row):
                return True
            return ask_process_state(row["caller_detail"], row["provider_detail"], require_parent_exit=False) == PROCESSES_DEAD
    return bool(BridgeLedger.dead_ask_candidates([row], now))


def _claim_fence(conn: sqlite3.Connection, stream: str, peer: str) -> str | None:
    row = ClaimStore.read_claim(conn, peer, stream)
    return json_digest([row["workspace_generation"], row["owner_id"], row["generation"]]) if row is not None else None


def stranded(conn: sqlite3.Connection, stream: str, peer: str, generation: str, *, explain_hold: bool = False) -> sqlite3.Row | None:
    row = _open_delivery(conn, stream, peer)
    if row is None:
        return None
    claim = ClaimStore.read_claim(conn, peer, stream)
    now = time.time()
    if claim is not None and claim["workspace_generation"] == generation:
        has_invocations = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                                       "AND name IN ('bridge_invocations','bridge_invocation_resolutions')").fetchone()[0] == 2
        activity = (BridgeLedger.claim_activity(conn, generation, now, include_expired=True, scope=(stream, peer)).fetchall()
                    if has_invocations else [])
        for fence in activity:
            if fence["delivery_id"] == row["delivery_id"] and (launch := BridgeLedger.reserved_job(fence)) is not None:
                if (claim["expires_at"] > now and fence["claim_detail"] is not None
                        and launch.wrapper_alive(fence["claim_detail"]) is not False):
                    return None
                return row if launch.hold_reason(fence["caller_detail"]) == "tree_exit_observed" else None
        if claim["expires_at"] > now and not any(_dead_owner(fence, now, explain_hold=explain_hold) for fence in activity):
            return None
    return row if invocation_stopped(conn, row["delivery_id"]) else None


def _queue(conn: sqlite3.Connection, delivery: sqlite3.Row) -> list[PersistedRecord]:
    return [PersistedRecord(r[0], r[1]) for r in conn.execute(
        "SELECT r.record_id,r.position FROM records r WHERE r.stream_id=? AND r.position>? AND r.kind='prompt' "
        "AND r.author_peer_id!=? AND (json_array_length(r.targets_json)=0 OR EXISTS "
        "(SELECT 1 FROM json_each(r.targets_json) WHERE value=?)) AND NOT EXISTS "
        "(SELECT 1 FROM bridge_deliveries d WHERE d.record_id=r.record_id AND d.peer_id=?) ORDER BY r.position",
        (delivery["stream_id"], delivery["record_position"], delivery["peer_id"], delivery["peer_id"], delivery["peer_id"]))]


def preview(conn: sqlite3.Connection, stream: str, record: str, generation: str) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND record_id=? ORDER BY seq DESC",
                        (stream, record)).fetchall()
    if not rows or len({r["peer_id"] for r in rows}) != 1:
        raise ValueError("Expected one bridged ask with this record ID on the named stream")
    delivery = rows[0]
    saved = json.loads(delivery["result_json"] or "{}")
    if delivery["acked"] and saved.get("disposition") == "abandoned":
        return {"status": "abandoned", **saved["closure"]}
    row = stranded(conn, stream, delivery["peer_id"], generation, explain_hold=True)
    if row is None or row["delivery_id"] != delivery["delivery_id"]:
        raise ValueError("This ask has no stranded STARTED delivery available to close with confirmed process cleanup")
    metadata = json.loads(row["metadata_json"])
    workspace = metadata.get("ask_workspace")
    head = conn.execute(
        "SELECT e.detail,d.record_id FROM bridge_evidence e JOIN bridge_deliveries d USING(delivery_id) "
        "JOIN records r ON r.record_id=d.record_id WHERE e.stream_id=? AND e.peer_id=? AND e.kind='workspace_head' "
        "AND d.seq<=? AND json_extract(r.metadata_json,'$.ask_workspace')=? ORDER BY d.seq DESC,e.seq DESC LIMIT 1",
        (stream, row["peer_id"], row["seq"], workspace)).fetchone()
    before = metadata.get("ask_workspace_head")
    recorded_head = before or (json.loads(head[0]).get("head") if head else None)
    return {"status": "preview", "stream_id": stream, "peer_id": row["peer_id"], "record_id": record,
            "delivery_id": row["delivery_id"], "workspace_generation": generation, "workspace": workspace,
            "claim_fence": _claim_fence(conn, stream, row["peer_id"]),
            "recorded_head": recorded_head, "recorded_head_ask": record if before else head[1] if head else None,
            "recorded_head_source": "at_request" if before else "after_turn" if head else None,
            **workspace_changes.inspect_paths(workspace, recorded_head),
            "queued_records": [r.record_id for r in _queue(conn, row)]}


def _settle(conn: sqlite3.Connection, token: ClaimToken, did: str, certainty: str,
            disposition: str, closure: dict[str, Any]) -> None:
    cause = closure["cause"]
    row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
    result = {"disposition": disposition, "reason": "operator_closed", "cause": cause, "response": None, "closure": closure,
              "session": session_receipts.snapshot(row), "error": {"code": disposition, "message": cause}}
    updated = conn.execute("UPDATE bridge_deliveries SET result_json=?,result_digest=?,acked=1 WHERE delivery_id=? "
                           "AND stream_id=? AND peer_id=? AND certainty=? AND acked=0 "
                           "AND result_json IS NULL AND result_digest IS NULL",
                           (session_receipts.dumps(result), json_digest(result, strict=False), did,
                            token.stream_id, token.peer_id, certainty)).rowcount
    if updated != 1:
        raise ValueError("Delivery already has a settled disposition")
    conn.execute("INSERT INTO bridge_evidence(stream_id,peer_id,delivery_id,certainty,kind,detail) "
                 "VALUES (?,?,?,?,'operator_closed',?)", (token.stream_id, token.peer_id, did, certainty,
                                                          session_receipts.dumps({"disposition": disposition, **closure})))


def _release_stopped_owner(conn: sqlite3.Connection, generation: str, now: float, fence: sqlite3.Row) -> bool:
    if not _exit_without_provider(fence):
        return bool(BridgeLedger.release_dead_asks(conn, generation, now, [fence]))
    # Preserve the recorded termination evidence without adding an unobserved processes_dead event.
    current = BridgeLedger.claim_activity(conn, generation, now, include_expired=True,
                                          scope=(fence["stream_id"], fence["peer_id"])).fetchone()
    if current is None or tuple(current) != tuple(fence) or current["expires_at"] <= now:
        return False
    BridgeLedger.expire_dead_claim(conn, current, generation, now)
    return True


def apply_abandon(db: Path, inspection: dict[str, Any], cause: str, queue: str) -> dict[str, Any]:
    if not cause.strip() or queue not in ("keep", "cancel"):
        raise ValueError("Applying requires a cause and a keep/cancel queue choice")
    if inspection["status"] == "abandoned":
        if (cause, queue) != (inspection["cause"], inspection["queue"]):
            raise ValueError("This ask already has a different recorded closure")
        return inspection
    stream, peer = inspection["stream_id"], inspection["peer_id"]
    generation = read_abandon_generation(db)
    if generation != inspection["workspace_generation"]:
        raise ValueError("Store generation changed since inspection")
    claims = ClaimStore(db, generation=lambda: read_abandon_generation(db))
    now = claims.now()
    with claims.snapshot() as conn:
        row = stranded(conn, stream, peer, generation, explain_hold=True)
        if row is None or row["delivery_id"] != inspection["delivery_id"]:
            raise ValueError("The inspected delivery is no longer stranded with confirmed process cleanup")
        fence = BridgeLedger.claim_activity(conn, generation, now, include_expired=True, scope=(stream, peer)).fetchone()
    launch = BridgeLedger.reserved_job(fence) if fence is not None else None
    dead = fence is not None and fence["expires_at"] > now and launch is None and _dead_owner(fence, now)

    def prepare(conn: sqlite3.Connection, current_generation: str, now: float) -> None:
        if current_generation != generation or _claim_fence(conn, stream, peer) != inspection["claim_fence"]:
            raise ValueError("Claim changed since inspection")
        if fence is not None:
            if launch is not None:
                # Keep the empty-job witness through the acquisition commit.
                released, _ = BridgeLedger.sweep_deadlines(conn, generation, now, [(fence, launch)], witnesses, observe_only=True)
                if not released:
                    raise ValueError("Process cleanup could not be confirmed for the inspected delivery")
            elif dead and not _release_stopped_owner(conn, generation, now, fence):
                claim = ClaimStore.read_claim(conn, peer, stream)
                if claim is not None and claim["expires_at"] <= now:
                    raise ValueError("The claim lease expired since inspection. Retry to re-inspect the delivery.")
                raise ValueError("Claim or invocation changed since inspection")
        if not invocation_stopped(conn, inspection["delivery_id"]):
            raise ValueError("Process cleanup could not be confirmed for the inspected delivery")

    with DeadlineWitnesses() as witnesses:
        token = claims.acquire(peer, stream, f"abandon-{uuid4().hex}", 60, prepare=prepare)
    try:
        with claims.fenced(token) as conn:
            return _close_in(conn, token, inspection, cause, queue, claims.now())
    finally:
        with suppress(StaleClaimError, WorkspaceGenerationError):  # the claim or generation may already have changed
            claims.release(token)


def _close_in(conn: sqlite3.Connection, token: ClaimToken, inspection: dict[str, Any], cause: str,
              queue: str, now: float) -> dict[str, Any]:
    """Recheck the inspected delivery and settle the whole queue decision inside one fenced transaction."""
    stream, peer = token.stream_id, token.peer_id
    row = _open_delivery(conn, stream, peer)
    if (token.workspace_generation != inspection["workspace_generation"] or row is None or row["delivery_id"] != inspection["delivery_id"]
            or row["record_id"] != inspection["record_id"]):
        raise ValueError("Delivery changed since inspection")
    if not invocation_stopped(conn, row["delivery_id"]):
        raise ValueError("Process cleanup could not be confirmed for the inspected delivery")
    queued = _queue(conn, row)
    if [r.record_id for r in queued] != inspection["queued_records"]:
        raise ValueError("Queued prompts changed since inspection")
    workspace = json.loads(row["metadata_json"]).get("ask_workspace")
    diff_stat = workspace_changes.working_tree_diff_stat(workspace if isinstance(workspace, str) else None)
    closure = {**inspection, "status": "abandoned", "cause": cause, "queue": queue, "closed_at": now,
               "claim_generation": token.generation, "working_tree_diff_stat_at_close": diff_stat}
    mapping = bridge_registry.generation(conn, stream, peer, row["session_generation"])
    if mapping is not None and mapping["state"] not in ("LOST", "TOMBSTONED"):
        conn.execute("UPDATE bridge_session_history SET state='LOST',vendor_session_id=NULL WHERE session_handle=?",
                     (mapping["session_handle"],))
        bridge_registry.repair(conn, stream, peer, now)
        conn.execute("INSERT INTO bridge_session_events(stream_id,peer_id,event,from_state,to_state,generation,detail) "
                     "VALUES (?,?,'session_lost',?,'LOST',?,?)", (stream, peer, mapping["state"],
                     row["session_generation"], session_receipts.dumps({"reason": "abandoned"})))
    _settle(conn, token, row["delivery_id"], "STARTED", "abandoned", closure)
    if queue == "cancel":
        for record in queued:
            did = BridgeLedger.insert_attempt(conn, token, record, 1)
            _settle(conn, token, did, "NOT_STARTED", "cancelled",
                    {"cause": cause, "abandoned_delivery_id": row["delivery_id"]})
    return closure
