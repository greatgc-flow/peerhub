"""Fenced delivery orchestration, including read-only dispatch preview."""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from contextlib import ExitStack
from itertools import takewhile
from typing import TYPE_CHECKING, Any, Callable, Iterable, cast

from peerhub.core.models import Record, json_digest
from peerhub.core.peer_kinds import API_PEER_KINDS
from peerhub.core.store import CoreStore
from peerhub.extensions import ask_budgets, session_receipts
from peerhub.extensions.billing_port import billing_consumer
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore, ClaimToken, StaleClaimError
from peerhub.extensions.bridge_control import MAY_HAVE_STARTED, NOT_STARTED, STARTED, TERMINAL, is_control_kind
from peerhub.extensions.bridge_errors import (
    InvocationMarkerError, NoDeliveryError, OffsetAckConflictError, SessionBridgeError, TerminalConflictError,
)
from peerhub.extensions.bridge_ledger import (
    ASK_KEY_PREFIX, CycleResult, DeadlineLaunch, PersistedRecord, arm_ask_reaper, closed_prompt_advice, is_ask_prompt)
from peerhub.extensions.bridge_sessions import BridgeSessions
from peerhub._reply_completeness import managed_reply, projected_reply_omission, unresolved_reply_lifecycle
from peerhub.extensions.runtime_contract import (CX_SANDBOX_START_FAILED, INCOMPLETE_CODES, ContextLostError,
                                                 PrespawnError, RuntimeEvent, RuntimeTarget, RuntimeTargetError)
from peerhub.extensions.usage_normalization import usage_candidate_from_receipt, validate_provider_usage

if TYPE_CHECKING:
    from peerhub.extensions.dispatch_policy import SlotReservation, WorkspacePact


class BridgeDelivery(BridgeSessions):
    """Orchestrate dispatch and recovery through sessions and the delivery ledger."""

    owner_id: str
    _stream_budget: int | None
    _on_stream_budget: Callable[[], None] | None
    _timeout_policy: dict[str, object] | None
    before_workspace_metadata: Callable[[str], None] | None = None
    before_workspace_invocation: Callable[[str, int], None] | None = None
    check_workspace_terminal: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None

    @staticmethod
    def check_preview_claim(conn: sqlite3.Connection, tables: set[str], peer: str, stream: str,
                            workspace_generation: str | None) -> None:
        """What `prepare_claim` and `acquire` would refuse, in their order; reads only (#1325). Releasing a dead holder
        or a finished job probes processes and writes, so the dry run may refuse where the ask goes on."""
        if "bridge_claims" in tables:
            now = time.time()
            if "bridge_claim_callers" in tables:
                ClaimStore.check_no_downstream_initial(conn, stream, workspace_generation, now)
            row = ClaimStore.read_claim(conn, peer, stream)
            if row is not None:
                ClaimStore.check_available(row, peer, stream, None, workspace_generation, now)
                if (row["workspace_generation"] == workspace_generation
                        and (held := ClaimStore.reserved_job_hold(conn, row)) is not None):
                    raise ClaimHeldError("The reserved invocation has no verified exit", owner_id=row["owner_id"],
                                         invocation=held)

    @staticmethod
    def preview_gate(conn: sqlite3.Connection, tables: set[str], peer: str, stream: str) -> CycleResult | None:
        """Read pre-dispatch pause and invocation state without applying controls or claiming work."""
        row = BridgeDelivery._read_inflight(conn, peer, stream) if "bridge_deliveries" in tables else None
        certainty = row["certainty"] if row is not None else None
        if row is not None and certainty == NOT_STARTED and {"bridge_invocations", "bridge_invocation_resolutions"} <= tables:
            if BridgeDelivery.open_invocation(conn, row["delivery_id"]) is not None:
                certainty = MAY_HAVE_STARTED
        if row is not None and (certainty == TERMINAL or BridgeDelivery._stored_incomplete(row)):
            return None  # dispatch settles an already recorded result before checking pause
        if row is not None and certainty == STARTED and "bridge_evidence" in tables:
            if BridgeDelivery._read_delivery_details(conn, row["delivery_id"]).get("task_outcome") == "NOT_EXECUTED":
                return None
        pause = BridgeDelivery._preview_pause(conn, tables, peer, stream)
        if pause is not None:
            return CycleResult("paused", row["record_id"] if row is not None else None,
                               row["delivery_id"] if row is not None else None, certainty, detail={"pause_record_id": pause})
        if row is not None and certainty in (STARTED, MAY_HAVE_STARTED):
            if "bridge_reconciliations" not in tables or BridgeDelivery._retry_authorization(conn, row["delivery_id"], certainty) is None:
                return CycleResult("blocked_uncertain", row["record_id"], row["delivery_id"], certainty)
        return None

    @classmethod
    def preview_turn(cls, conn: sqlite3.Connection, tables: set[str], peer: str, stream: str,
                     own_record: str | None) -> CycleResult | None:
        """#1325, the dry run: what an ask of ``own_record`` (None: a prompt not stored yet) meets instead of running
        it, in the order of ``_run_cycle``; None is clear. Reads only, so it simulates the promotion of open markers,
        the unapplied controls and the close. ``tests/communication/e2e/test_dry_run_parity.py`` compares both.

        ``pending_earlier_record`` is a stored result to settle first (``detail["stored"]``) or a record without an ask
        key to run first (``detail["may_have_run"]``)."""
        closing_tables = {"bridge_deliveries", "bridge_evidence", "bridge_controls", "bridge_invocations",
                          "bridge_invocation_resolutions"} <= tables
        offset = conn.execute("SELECT read_through_position FROM offsets WHERE stream_id=? AND peer_id=?",
                              (stream, peer)).fetchone()
        unread: list[Record] = []
        while page := CoreStore.projected_records_from(conn, stream, unread[-1].position if unread else
                                                       offset[0] if offset is not None else 0, 100):
            unread += page
        handled = {row[0] for row in conn.execute("SELECT record_id FROM bridge_controls WHERE stream_id=? AND peer_id=?",
                                                  (stream, peer))} if "bridge_controls" in tables else set[str]()
        cancels = [r for r in unread if r.kind == "control.cancel" and r.record_id not in handled
                   and cls._addresses_control(peer, r.author_peer_id, r.kind, r.targets)]

        def certainty_of(row: sqlite3.Row) -> str:
            if (row["certainty"] == NOT_STARTED and not row["acked"] and row["result_json"] is None
                    and {"bridge_invocations", "bridge_invocation_resolutions"} <= tables
                    and cls.open_invocation(conn, row["delivery_id"]) is not None):
                return MAY_HAVE_STARTED
            return row["certainty"]

        def attempts(record_id: str) -> list[sqlite3.Row]:
            if "bridge_deliveries" not in tables:
                return []
            return conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND record_id=? "
                                "ORDER BY attempt DESC", (stream, peer, record_id)).fetchall()

        def position_of(record_id: str | None) -> int:
            row = conn.execute("SELECT position FROM records WHERE record_id=?", (record_id,)).fetchone()
            return row[0] if row is not None else 0

        def unapplied_cancel(after: int) -> str | None:
            return next((r.record_id for r in cancels if r.position > after), None)

        def cancel_after_retry(reconcile_record_id: str | None) -> str | None:  # as `_retry_blocked_by_cancel`
            if not reconcile_record_id:
                return None
            after = position_of(reconcile_record_id)
            applied = None if "bridge_controls" not in tables else conn.execute(
                "SELECT record_id FROM bridge_controls WHERE stream_id=? AND peer_id=? "
                "AND kind='control.cancel' AND position>?", (stream, peer, after)).fetchone()
            return applied[0] if applied is not None else unapplied_cancel(after)

        def blocked(record_id: str, did: str | None, certainty: str | None, cancel: str | None = None) -> CycleResult:
            newest = attempts(record_id)
            detail: dict[str, Any] = {"newest_certainty": certainty_of(newest[0])} if newest else {}
            if cancel is not None:
                detail["blocked_by_cancel"] = cancel
            return CycleResult("blocked_uncertain", record_id, did, certainty, detail=detail)

        pause = cls._preview_pause(conn, tables, peer, stream)
        ahead = list(takewhile(lambda r: r.record_id != own_record, unread))
        if own_record is not None and len(ahead) == len(unread):
            ahead = []  # this prompt is not unread: nothing is ahead of it to close
        settled: list[tuple[Record, str | None]] = []
        if closing_tables:
            settled = [(r, did) for r, did, _, _ in cls._to_settle(conn, peer, stream, ahead, paused=pause is not None)]
        elif "bridge_deliveries" not in tables and pause is None:  # no attempt exists, so every ask prompt closes
            settled = [(r, None) for r in takewhile(lambda r: is_ask_prompt(r.kind, r.idempotency_key),
                                                    [r for r in ahead if not cls._passed_over(r, peer, set())])]
        dids = {did for _, did in settled}
        newest = (conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? ORDER BY seq DESC "
                               "LIMIT 1", (stream, peer)).fetchone() if "bridge_deliveries" in tables else None)
        # Closing a record without an attempt inserts one, which is then the newest and acknowledged.
        infl = None if newest is None or newest["acked"] or None in dids or newest["delivery_id"] in dids else newest
        authorized = False
        if infl is not None:
            record_id, did, certainty = infl["record_id"], infl["delivery_id"], certainty_of(infl)
            if certainty == NOT_STARTED and "bridge_evidence" in tables:
                noted = conn.execute("SELECT json_extract(detail,'$.cancel_record_id') FROM bridge_evidence "
                                     "WHERE delivery_id=? AND kind='cancelled_before_invoke'", (did,)).fetchone()
                if noted is not None:
                    return CycleResult("cancelled", record_id, did, NOT_STARTED, detail={"cancel_record_id": noted[0]})
            refused = (certainty == STARTED and "bridge_evidence" in tables
                       and cls._read_delivery_details(conn, did).get("task_outcome") == "NOT_EXECUTED")
            if certainty == TERMINAL or refused or cls._stored_incomplete(infl):
                return CycleResult("pending_earlier_record", record_id, did, certainty, detail={"stored": True})
            if pause is not None:
                return CycleResult("paused", record_id, did, certainty, detail={"pause_record_id": pause})
            retry_of = infl["reconcile_record_id"]
            if certainty != NOT_STARTED:
                auth = (cls._retry_authorization(conn, did, certainty)
                        if "bridge_reconciliations" in tables else None)
                if auth is None:
                    return blocked(record_id, did, certainty)
                authorized, retry_of = True, auth["reconcile_record_id"]
            if (cancel := cancel_after_retry(retry_of)) is not None:
                return blocked(record_id, did, certainty, cancel)
            rec = CoreStore.projected_records_from(conn, stream, infl["record_position"] - 1, 1)[0]
        else:
            if pause is not None:
                return CycleResult("paused", detail={"pause_record_id": pause})
            passed = cls.operator_closed_records(conn, stream, peer) if "bridge_evidence" in tables else set[str]()
            done = max((r.position for r, _ in settled), default=0)

            def runs_next(r: Record) -> bool:  # as `_next_record`, which writes and so is never called here
                if r.position <= done or cls._passed_over(r, peer, passed):
                    return False
                last = attempts(r.record_id)[:1]
                return not (last and last[0]["acked"] and last[0]["certainty"] == NOT_STARTED
                            and last[0]["result_json"] is None and conn.execute(
                                "SELECT 1 FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
                                (last[0]["delivery_id"],)).fetchone() is not None)

            found = next(filter(runs_next, unread), None)
            if found is None:
                return None
            rec = found
        of_record = attempts(rec.record_id)
        if rec.record_id != own_record:
            unsure = next((d for d in of_record if certainty_of(d) != NOT_STARTED), None)
            if is_ask_prompt(rec.kind, rec.idempotency_key):
                return blocked(rec.record_id, unsure["delivery_id"] if unsure is not None else None,
                               certainty_of(unsure) if unsure is not None else None)
            return CycleResult("pending_earlier_record", rec.record_id, detail={"may_have_run": unsure is not None})
        last = of_record[0] if of_record else None
        if authorized or last is None or certainty_of(last) != NOT_STARTED:
            return None  # the ask creates a new attempt, which an earlier cancel does not apply to
        cancel = (cls._accepted_cancel(conn, peer, stream, rec.position, last["delivery_id"])
                  if closing_tables else None)
        cancel = cancel or unapplied_cancel(max(rec.position, position_of(last["reconcile_record_id"])))
        if cancel is None:
            return None
        if any(certainty_of(d) != NOT_STARTED for d in of_record):
            return blocked(rec.record_id, last["delivery_id"], NOT_STARTED, cancel)
        return CycleResult("cancelled", rec.record_id, last["delivery_id"], NOT_STARTED,
                           detail={"cancel_record_id": cancel})

    @staticmethod
    def _preview_pause(conn: sqlite3.Connection, tables: set[str], peer: str, stream: str) -> str | None:
        last = BridgeDelivery._latest_pause_control(conn, peer, stream) if "bridge_controls" in tables else None
        position = last["position"] if last is not None else 0
        pause = last["record_id"] if last is not None and last["kind"] == "control.pause" else None
        offset = conn.execute("SELECT read_through_position FROM offsets WHERE stream_id=? AND peer_id=?",
                              (stream, peer)).fetchone()
        for row in conn.execute("SELECT kind, record_id, author_peer_id, targets_json FROM records "
                                "WHERE stream_id=? AND position>? AND kind IN ('control.pause','control.resume') ORDER BY position",
                                (stream, max(position, offset[0] if offset is not None else 0))):
            if BridgeDelivery._addresses_control(peer, row["author_peer_id"], row["kind"], json.loads(row["targets_json"])):
                pause = row["record_id"] if row["kind"] == "control.pause" else None
        return pause

    # ------------------------------------------------------------------ delivery cycle

    def delivery_cycle(self, peer_id: str, stream_id: str, runtime: RuntimeTarget) -> CycleResult:
        token = self.claims.acquire(peer_id, stream_id, self.owner_id, self.lease_sec, caller=self.caller)
        self._fire("claim.after_acquire")
        return self.run_cycle(token, runtime)

    def run_cycle(self, token: ClaimToken, runtime: RuntimeTarget, *, pact: WorkspacePact | None = None,
                  before_dispatch: Callable[[], None] | None = None, own_record: str | None = None,
                  on_closed: Callable[[list[dict[str, str]]], None] | None = None) -> CycleResult:
        """``own_record`` is the prompt of the calling ask (#1308): never-started ask prompts ahead of it are
        closed, and no other ask's attempt is run. ``on_closed`` hears of each close once it has committed."""
        try:
            result = self._run_cycle(token, runtime, pact, before_dispatch, own_record, on_closed)
        except OffsetAckConflictError as e:  # never report delivered/acked; terminal truth stays, next cycle re-acks
            infl = self._inflight(token)
            result = CycleResult("ack_failed", infl["record_id"] if infl else None, infl["delivery_id"] if infl else None,
                               infl["certainty"] if infl else None, detail={"error": str(e)})
        except Exception as error:
            try:
                with self.claims.transaction() as conn:
                    self.claims.check(conn, token)
                    row = conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? ORDER BY seq DESC LIMIT 1",
                                       (token.stream_id, token.peer_id)).fetchone()
                    if row is not None and not row["acked"]:
                        setattr(error, "session", session_receipts.snapshot(row))
            except Exception:
                pass  # unavailable/fenced evidence cannot justify an accepted identity
            raise
        if result.delivery_id is not None:
            with self.claims.snapshot() as conn:
                row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,)).fetchone()
                result.session = session_receipts.snapshot(row) if row is not None else None
        return result

    def _run_cycle(self, token: ClaimToken, runtime: RuntimeTarget, pact: WorkspacePact | None,
                   before_dispatch: Callable[[], None] | None, own_record: str | None,
                   on_closed: Callable[[list[dict[str, str]]], None] | None) -> CycleResult:
        """What this selects is previewed by ``preview_turn``: a new condition here needs a state in
        ``tests/communication/e2e/test_dry_run_parity.py`` (#1325)."""
        peer, stream = token.peer_id, token.stream_id
        self._promote_unresolved(token)  # D-OWN-A4: recovery never re-invokes; a dangling invocation marker is MAY_HAVE_STARTED
        self._handle_unread_controls(token, runtime)  # durable intent first: before any session/runtime side effect
        if own_record is not None:
            closed = self._close_unstarted(token, own_record)
            if closed and on_closed is not None:
                on_closed(closed)
        infl = self._inflight(token)
        if infl is not None and infl["certainty"] == NOT_STARTED:
            rec = self._record_by_id(stream, infl["record_position"], infl["record_id"])
            with self.claims.snapshot() as conn:
                cancelled = conn.execute("SELECT json_extract(detail,'$.cancel_record_id') FROM bridge_evidence "
                                         "WHERE delivery_id=? AND kind='cancelled_before_invoke'", (infl["delivery_id"],)).fetchone()
            if cancelled is not None:
                self._cancel_attempt(token, rec, infl["delivery_id"], cancelled[0])
                return CycleResult("cancelled", rec.record_id, infl["delivery_id"], NOT_STARTED, detail={"cancel_record_id": cancelled[0]})
        reconcile_of = None
        if infl is not None:
            rec = self._record_by_id(stream, infl["record_position"], infl["record_id"])
            if infl["certainty"] == TERMINAL:  # BRG-015: recognize persisted terminal truth; never re-run the runtime
                rid = self._materialize(token, infl["delivery_id"])
                return CycleResult("recovered_terminal", rec.record_id, infl["delivery_id"], TERMINAL, rid)
            refusal_detail = self.delivery_details(infl["delivery_id"])
            if infl["certainty"] == STARTED and refusal_detail.get("task_outcome") == "NOT_EXECUTED":
                return self._settle_refusal(token, rec, infl["delivery_id"], infl["session_generation"], refusal_detail)
            stored = self._stored_incomplete(infl)
            if stored:
                # API peers (#378): the incomplete reply is committed; finish its settlement, never invoke the provider again.
                detail: dict[str, Any] = {key: stored[key] for key in
                                          ("reason", "message", "partial_response", "usage", "workspace_changes",
                                           "refusal_reason", "reset_time", "resets_at", "provider_limit",
                                           "worker_exit", "termination_confirmed") if key in stored}
                self._settle_without_response(token, rec, infl["delivery_id"], detail, str(detail["reason"]))
                return self._incomplete_result(rec, infl["delivery_id"], infl["session_generation"], detail)
            if infl["certainty"] in (STARTED, MAY_HAVE_STARTED):
                self._mark_lost(token, "tainted")
            st = self.control_state(peer, stream)
            if st["paused"]:
                return CycleResult("paused", rec.record_id, infl["delivery_id"], infl["certainty"], detail={"pause_record_id": st["pause_record_id"]})
            if infl["certainty"] != NOT_STARTED:
                with self.claims.transaction() as conn:
                    auth = self._retry_authorization(conn, infl["delivery_id"], infl["certainty"])
                if auth is None:
                    return CycleResult("blocked_uncertain", rec.record_id, infl["delivery_id"], infl["certainty"])
                blocker = self._retry_blocked_by_cancel(token, auth["reconcile_record_id"])
                if blocker is not None:  # D-W4-9: an older RETRY never overrides a newer cancel
                    return CycleResult("blocked_uncertain", rec.record_id, infl["delivery_id"], infl["certainty"],
                                       detail={"blocked_by_cancel": blocker})
                reconcile_of = infl["delivery_id"]
            else:
                blocker = self._retry_blocked_by_cancel(token, infl["reconcile_record_id"])
                if blocker is not None:
                    return CycleResult("blocked_uncertain", rec.record_id, infl["delivery_id"], NOT_STARTED, detail={"blocked_by_cancel": blocker})
        else:
            st = self.control_state(peer, stream)
            if st["paused"]:
                return CycleResult("paused", detail={"pause_record_id": st["pause_record_id"]})
            consumed: list[str] = []
            rec = self._next_record(token, runtime, consumed)
            if rec is None:
                return CycleResult("idle", detail={"consumed_controls": consumed} if consumed else {})
        if own_record is not None and rec.record_id != own_record and is_ask_prompt(rec.kind, rec.idempotency_key):
            # #1308: an ask never runs another ask's attempt. Name the turn that keeps it open.
            with self.claims.snapshot() as conn:
                unsure = conn.execute("SELECT delivery_id,certainty FROM bridge_deliveries WHERE stream_id=? AND peer_id=? "
                                      "AND record_id=? AND certainty!=? ORDER BY attempt DESC LIMIT 1",
                                      (stream, peer, rec.record_id, NOT_STARTED)).fetchone()
            return CycleResult("blocked_uncertain", rec.record_id, unsure[0] if unsure else None, unsure[1] if unsure else None)
        did = self.begin_attempt(token, rec, reconcile_of=reconcile_of)
        # A response allocated before this policy may still be queued for execution.
        if managed_reply(rec.kind, rec.metadata, rec.idempotency_key):
            rec = self.store.project_current_reply(rec)
            if omission := projected_reply_omission(rec):
                return self._reject_selector(token, rec, did, {"code": "delivery_failed", "message": omission["body"]})
        with ExitStack() as cleanup:
            slot = None
            if pact is not None:
                decision, slot = pact.reserve(runtime.runtime_kind, token.owner_id)
                if not decision.allowed:
                    return CycleResult("deferred", rec.record_id, did, NOT_STARTED,
                                       detail={"reason": decision.reason, "error": decision.reason})
                if slot is not None:
                    cleanup.callback(slot.release_unlaunched)
            if before_dispatch is not None:
                before_dispatch()
            execution_metadata = getattr(runtime, "execution_metadata", None)
            if callable(execution_metadata):
                if self.before_workspace_metadata is not None:
                    self.before_workspace_metadata(did)
                metadata = cast("dict[str, Any]", execution_metadata(renew=lambda: self.claims.heartbeat(token)))
                if metadata:
                    self._note(token, did, "execution_metadata", NOT_STARTED, **metadata)
            if rec.kind == "prompt":
                selector = rec.metadata.get("session_selector")
                if selector not in ("latest", "fresh") and not (isinstance(selector, str) and re.fullmatch(r"sess:sess_[0-9a-f]{16}", selector)):
                    return self._reject_selector(token, rec, did, dict(code="legacy_selector_unsupported", message="Request lacks supported session selector metadata."))
            self._fire("bridge.before_session_resolve")
            gated = self._gate(token, runtime, rec, did)
            if gated is not None:
                return gated
            try:
                sess = self._resolve_session(token, runtime, rec, did)
            except SessionBridgeError as exc:
                return self._reject_selector(token, rec, did, dict(code=exc.code, message=str(exc)))
            if isinstance(sess, CycleResult):
                return sess
            if sess is None:
                self._note(token, did, "session_unavailable", NOT_STARTED, attempts=self.max_session_attempts)
                return CycleResult("session_unavailable", rec.record_id, did, NOT_STARTED,
                                   detail={"attempts": self.max_session_attempts})
            ext, gen = sess
            self._fire("bridge.after_session_resolved")
            catch_up = self._catch_up_for(token, rec, gen)
            self._fire("bridge.before_marker")
            gated = self._gate(token, runtime, rec, did)
            if gated is not None:
                return gated
            return self._run_runtime(token, runtime, rec, did, ext, gen, catch_up, slot, cleanup)

    def _reject_selector(self, token: ClaimToken, rec: Record, did: str, error: dict[str, str]) -> CycleResult:
        """Atomically consume only definitive unstarted request failures."""
        with self.claims.fenced(token) as conn:
            row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
            if row is None:
                raise NoDeliveryError(did)
            self._check_scope(row, token)
            if row["certainty"] != NOT_STARTED or self.open_invocation(conn, did) is not None:
                raise InvocationMarkerError("selector failure cannot be consumed after possible execution")
            result = dict(response=None, error=error, session=session_receipts.snapshot(row))
            if row["acked"]:
                return CycleResult("failed_not_started", rec.record_id, did, NOT_STARTED, detail=json.loads(row["result_json"] or "{}"))
            if conn.execute("SELECT 1 FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'", (did,)).fetchone():
                raise TerminalConflictError("selector rejection conflicts with the committed cancellation")
            if row["result_json"] is None and row["result_digest"] is None:
                self._check_workspace_outcome(did, result)
                conn.execute("UPDATE bridge_deliveries SET result_json=?,result_digest=? WHERE delivery_id=?",
                             (session_receipts.dumps(result), json_digest(result, strict=False), did))
                self._evidence(conn, token.stream_id, token.peer_id, "request_rejected", did, NOT_STARTED, **result)
            else:
                result = json.loads(row["result_json"])
            off = conn.execute("SELECT revision,read_through_position FROM offsets WHERE stream_id=? AND peer_id=?", (token.stream_id, token.peer_id)).fetchone()
            if off is None:
                conn.execute("INSERT INTO offsets(peer_id,stream_id,read_through_position,revision) VALUES (?,?,?,2)", (token.peer_id, token.stream_id, rec.position))
            elif off["read_through_position"] < rec.position:
                # Core CAS uses its own connection; use the same fenced writer transaction here.
                conn.execute("UPDATE offsets SET read_through_position=?,revision=revision+1 WHERE stream_id=? AND peer_id=? AND revision=?",
                             (rec.position, token.stream_id, token.peer_id, off["revision"]))
            conn.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=?", (did,))
            self._evidence(conn, token.stream_id, token.peer_id, "offset_acked", did, NOT_STARTED, position=rec.position)
        return CycleResult("failed_not_started", rec.record_id, did, NOT_STARTED, detail=result)

    def _close_unstarted(self, token: ClaimToken, own_record: str) -> list[dict[str, str]]:
        """#1308: in one fenced transaction, settle the never-started ask prompts ahead of this ask's own.

        Looks first without writing, so an ask with nothing to settle takes no write transaction, then looks again
        inside the transaction."""
        peer, stream = token.peer_id, token.stream_id
        after = self.store.get_offset(peer, stream).read_through_position
        ahead: list[Record] = []
        found = False
        while not found and (page := self.store.read_records(stream, after, 100, project_replies=True)):
            for r in page:
                if r.record_id == own_record:
                    found = True
                    break
                ahead.append(r)
            after = page[-1].position
        closed: list[dict[str, str]] = []
        if not found or not ahead:
            return closed
        with self.claims.snapshot() as conn:
            if not self._to_settle(conn, peer, stream, ahead):
                return closed
        with self.claims.fenced(token) as conn:
            for r, did, cancel, noted in self._to_settle(conn, peer, stream, ahead):
                if cancel is None:
                    if did is None:
                        did = self.insert_attempt(conn, token, PersistedRecord(r.record_id, r.position), 1)
                    self._supersede(conn, token, r.position, did, own_record)
                    closed.append(dict(record_id=r.record_id,
                                       request_id=str(r.idempotency_key).removeprefix(ASK_KEY_PREFIX)))
                    continue
                assert did is not None  # a cancel applies only to an attempt
                if not noted:
                    self._note_cancel(conn, token, r.record_id, did, cancel)
                conn.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=?", (did,))
                self._advance_in(conn, token, r.position)
        return closed

    @staticmethod
    def _passed_over(r: Record, peer: str, closed: set[str]) -> bool:
        """A record the cycle consumes without running a prompt; ``closed`` are the operator-closed records."""
        return (r.record_id in closed or r.author_peer_id == peer or r.kind == "control.reconcile"
                or is_control_kind(r.kind) or bool(projected_reply_omission(r)))

    @classmethod
    def _to_settle(cls, conn: sqlite3.Connection, peer: str, stream: str, ahead: list[Record],
                   paused: bool | None = None) -> list[tuple[Record, str | None, str | None, bool]]:
        """Read only: the records to settle as (record, newest delivery, cancel to honour, cancel already noted).

        Walks in order and stops at the first record it may neither pass over nor settle. A record is settled only
        when every attempt of it is NOT_STARTED with no open marker, so no cancel releases a turn that may have run.
        ``paused`` is the dry run's (#1325), which also counts unapplied controls; None reads the applied ones."""
        if paused is None:
            pause = cls._latest_pause_control(conn, peer, stream)
            paused = pause is not None and pause["kind"] == "control.pause"
        if paused:
            return []
        passed = cls.operator_closed_records(conn, stream, peer)
        settle: list[tuple[Record, str | None, str | None, bool]] = []
        for r in ahead:
            if cls._passed_over(r, peer, passed):
                continue
            attempts = conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND record_id=? "
                                    "ORDER BY attempt DESC", (stream, peer, r.record_id)).fetchall()
            last = attempts[0] if attempts else None
            noted = None if last is None else conn.execute(
                "SELECT json_extract(detail,'$.cancel_record_id') FROM bridge_evidence WHERE delivery_id=? "
                "AND kind='cancelled_before_invoke'", (last["delivery_id"],)).fetchone()
            if last is not None and noted is not None and last["acked"]:
                continue  # already cancelled; only the offset is behind
            if not is_ask_prompt(r.kind, r.idempotency_key) or not all(
                    d["certainty"] == NOT_STARTED and not d["acked"] and d["result_json"] is None
                    and cls.open_invocation(conn, d["delivery_id"]) is None for d in attempts):
                break
            did = None if last is None else str(last["delivery_id"])
            cancel = None if did is None else noted[0] if noted else cls._accepted_cancel(conn, peer, stream, r.position, did)
            settle.append((r, did, cancel, noted is not None))
        return settle

    def _supersede(self, conn: sqlite3.Connection, token: ClaimToken, position: int, did: str, closing_record: str) -> None:
        """Settle one never-started delivery as failed, so its own request id replays the failure."""
        row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
        failure = conn.execute("SELECT kind,detail FROM bridge_evidence WHERE delivery_id=? AND kind IN "
                               "('prespawn_failure','control_halt','session_unavailable') ORDER BY seq LIMIT 1", (did,)).fetchone()
        cause = "no start was recorded" if failure is None else str(json.loads(failure["detail"]).get("error") or failure["kind"])
        advice = closed_prompt_advice(self.claims.db_path, row["record_id"]) or "Send it again with a new request id."
        result: dict[str, Any] = dict(response=None, session=session_receipts.snapshot(row), error=dict(
            code="delivery_failed", message=f"Not started. A later ask on this stream closed it. {advice} Cause: {cause}"))
        changes = self.persisted_probe_changes(conn, token.stream_id, token.peer_id, did)
        if changes is not None:
            result["workspace_changes"] = changes
        conn.execute("UPDATE bridge_deliveries SET result_json=?,result_digest=?,acked=1 WHERE delivery_id=?",
                     (session_receipts.dumps(result), json_digest(result, strict=False), did))
        self._evidence(conn, token.stream_id, token.peer_id, "request_superseded", did, NOT_STARTED,
                       closing_record_id=closing_record, cause=cause)
        self._advance_in(conn, token, position)
        self._evidence(conn, token.stream_id, token.peer_id, "offset_acked", did, NOT_STARTED, position=position)

    def _next_record(self, token: ClaimToken, runtime: RuntimeTarget, consumed: list[str]):
        """What this selects is previewed by ``preview_turn``: a new condition here needs a state in
        ``tests/communication/e2e/test_dry_run_parity.py`` (#1325)."""
        peer, stream = token.peer_id, token.stream_id
        with self.claims.snapshot() as conn:
            closed = self.operator_closed_records(conn, stream, peer)
        while True:
            off = self.store.get_offset(peer, stream)
            recs = self.store.read_records(stream, off.read_through_position, 50, project_replies=True)
            if not recs:
                return None
            for r in recs:
                if (r.record_id in closed or r.author_peer_id == peer or r.kind == "control.reconcile"
                        or projected_reply_omission(r)):
                    self._advance_to(token, r.position)
                elif is_control_kind(r.kind):  # control intent is never a prompt: apply (idempotent), then consume
                    if not r.targets or peer in r.targets:
                        self._apply_control({"record_id": r.record_id, "stream_id": stream, "position": r.position, "kind": r.kind},
                                            peer, runtime, token)
                        consumed.append(r.record_id)
                    self._advance_to(token, r.position)
                else:
                    # Older cancellations could commit acknowledgement before the offset write.
                    with self.claims.snapshot() as conn:
                        cancelled = conn.execute(
                            "SELECT d.delivery_id,json_extract(e.detail,'$.cancel_record_id') "
                            "FROM bridge_deliveries d JOIN bridge_evidence e USING(delivery_id) "
                            "WHERE d.delivery_id=(SELECT delivery_id FROM bridge_deliveries "
                            "WHERE stream_id=? AND peer_id=? AND record_id=? ORDER BY attempt DESC LIMIT 1) "
                            "AND d.acked=1 AND d.certainty='NOT_STARTED' AND d.result_json IS NULL AND d.result_digest IS NULL "
                            "AND e.kind='cancelled_before_invoke' LIMIT 1",
                            (stream, peer, r.record_id),
                        ).fetchone()
                    if cancelled is None:
                        return r
                    self._cancel_attempt(token, r, cancelled[0], cancelled[1])

    def _run_runtime(self, token: ClaimToken, runtime: RuntimeTarget, rec: Record, did: str, ext: str, gen: int,
                     catch_up: list[Any], slot: SlotReservation | None, cleanup: ExitStack) -> CycleResult:
        started = False
        terminal: Any = None
        have_terminal = False
        have_refusal = False
        workspace_checked = False  # #1226: the incomplete path already ran the read-only check
        refusal_payload: dict[str, Any] | None = None
        incomplete: dict[str, Any] | None = None
        last_termination_confirmed: bool | None = None
        runtime_cause: str | None = None  # an adapter's text for why a timed-out run is uncertain (#545)
        timeout_seen = False
        prepared_events = None
        billing_binding: dict[str, str | None] = {}
        prepare_billing = getattr(runtime, "prepare_billing_delivery", None)
        if (runtime.runtime_kind in API_PEER_KINDS and callable(prepare_billing)
                and (billing := billing_consumer()) is not None):
            sign = (billing.key_signer(self.claims.db_path, runtime.runtime_kind)
                    if getattr(runtime, "billing_signed", True) else None)
            scope, prepared_events = cast("tuple[object, Iterable[RuntimeEvent]]", prepare_billing(rec, catch_up, sign))
            billing_binding = {"billing_provider": runtime.runtime_kind,
                               "billing_account_scope": scope if billing.valid_fingerprint(scope) else None}
        # D-OWN-A4/TD-11: durable invocation marker BEFORE the runtime can possibly act; certainty stays NOT_STARTED while pending,
        # an unresolved marker after a crash is promoted to MAY_HAVE_STARTED by recovery (never re-invoked)
        quota_scope: Callable[[], list[str] | None] | None = getattr(runtime, "quota_pools", None)
        timeout_detail = {"timeout_policy": self._timeout_policy} if self._timeout_policy is not None else {}
        invocation = self._mark_invocation(token, did, external_session_id=ext, session_generation=gen,
                                           quota_pools=quota_scope() if quota_scope is not None else None,
                                           **billing_binding, **timeout_detail)
        self._fire("bridge.before_runtime_invoke")
        gated = self._gate(token, runtime, rec, did, after_marker=True)  # intent committed up to the very invoke still wins
        if gated is not None:
            return gated
        try:
            with self.claims.fenced(token) as conn:  # D-OWN-A4: the claim must still be current/unexpired at invocation
                warn_budget = self._stream_budget is not None and ask_budgets.resumed_ask_budget(conn, did, self._stream_budget)
        except StaleClaimError as e:  # lost: nothing was invoked; the unresolved marker is promoted conservatively by the new owner
            self._late(token, did, "fenced_before_invoke", error=str(e))
            return CycleResult("fenced", rec.record_id, did, NOT_STARTED, session_generation=gen)
        if warn_budget and self._on_stream_budget is not None:
            self._on_stream_budget()

        latest_launch: DeadlineLaunch | None = None

        def publish_launch(process: dict[str, Any]) -> None:
            nonlocal latest_launch
            if slot is not None:
                if not slot.record_process(process):
                    raise PrespawnError("workspace pact could not record launch evidence")
                launch = DeadlineLaunch.read(json.dumps(process))
                latest_launch = launch
                if launch is not None:
                    # Keep the same tree witness open until delivery has cleaned up the provider.
                    tree = cleanup.enter_context(launch.tree())
                    if tree is not None:
                        release = slot.release

                        def release_if_empty() -> None:
                            if latest_launch is launch and launch.verdict(tree) == "empty":
                                release()

                        cleanup.callback(release_if_empty)
            if self.caller is not None and "deadline_monotonic" in process:
                self._note(token, did, "launch_reserved", NOT_STARTED, invocation_no=invocation, **process)
                arm_ask_reaper(self.claims.db_path, token, did, invocation, process, self.caller)
            else:
                self._note(token, did, "launch_reserved", NOT_STARTED, invocation_no=invocation,
                           **{key: value for key, value in process.items() if key not in ("deadline_monotonic", "limit_seconds")})
            self._fire("bridge.after_launch_reserved")

        try:
            self.claims.heartbeat(token)
        except StaleClaimError as e:
            self._late(token, did, "fenced_before_invoke", error=str(e))
            return CycleResult("fenced", rec.record_id, did, NOT_STARTED, session_generation=gen)
        events = None
        unfenced_slot = None
        try:
            # A direct Windows Bridge without an ask caller has no detached deadline to arm.
            supervised = (getattr(runtime, "deliver_supervised", None)
                          if self.caller is not None or sys.platform != "win32" else None)
            # Unsigned CLI billing needs only the binding above. The actual call uses the supervised path.
            events = None if callable(supervised) and not getattr(runtime, "billing_signed", True) else prepared_events
            supervised_launch = events is None and callable(supervised)
            # Supervised runtimes publish before opening the provider's gate. Other process runtimes need an intent fence.
            unfenced_slot = slot if not supervised_launch and not getattr(runtime, "in_process", False) else None
            if self.before_workspace_invocation is not None:
                try:
                    self.before_workspace_invocation(did, invocation)
                    self.claims.assert_current(token)
                except StaleClaimError:
                    return CycleResult("fenced", rec.record_id, did, NOT_STARTED, session_generation=gen)
            if unfenced_slot is not None and not unfenced_slot.record_process({}):
                raise PrespawnError("workspace pact could not record launch intent")
            if events is None:
                events = (cast("Iterable[RuntimeEvent]", supervised(ext, rec, catch_up, publish_launch)) if callable(supervised)
                          else runtime.deliver(ext, rec, catch_up))
            for ev in events:
                try:
                    self.claims.heartbeat(token)
                except StaleClaimError as e:
                    self._late(token, did, "fenced_mid_delivery", error=str(e))
                    return CycleResult("fenced", rec.record_id, did, STARTED if started else NOT_STARTED, session_generation=gen)
                kind = ev[0]
                if kind == "started":
                    process = cast(dict[str, Any], ev[2]) if len(ev) > 2 and isinstance(ev[2], dict) else {}
                    if unfenced_slot is not None and process:
                        unfenced_slot.record_process(process)
                    with self.claims.fenced(token) as conn:
                        self._transition_in(conn, did, STARTED, "started", token=token, execution_id=ev[1],
                                            external_session_id=ext, session_generation=gen, invocation_no=invocation,
                                            **{key: process[key] for key in ("provider_pid", "provider_created", "provider_identity",
                                                                            "read_only_check")
                                               if key in process})
                        conn.execute("UPDATE bridge_deliveries SET execution_id=? WHERE delivery_id=?", (ev[1], did))
                    started = True
                    self._fire("bridge.after_runtime_start")
                elif kind == "output":
                    if not started:
                        break
                    if self.check_workspace_terminal is None:
                        self._note(token, did, "output", STARTED, chunk=ev[1])
                    self._fire("bridge.after_partial_output")
                elif kind == "terminal":
                    if started:
                        payload: Any = ev[1]
                        lifecycle = unresolved_reply_lifecycle(cast(dict[str, Any], payload)) if isinstance(payload, dict) else None
                        if lifecycle:
                            raise RuntimeTargetError(lifecycle)
                        have_terminal, terminal = True, ev[1]
                    break
                elif kind == "refusal":
                    refusal_payload = cast("dict[str, Any]", ev[1]) if len(ev) > 1 and isinstance(ev[1], dict) else {}
                    if (not started or refusal_payload.get("outcome") != "NOT_EXECUTED"
                            or refusal_payload.get("reason") not in ("quota_exhausted", "usage_limit", "invalid_model", "auth_failure",
                                                           "model_capacity", "content_filter")):
                        raise RuntimeTargetError("invalid provider refusal evidence")
                    have_refusal = True
                    break
                elif kind == "incomplete":  # API peers (#378): the reply ended but is not complete; never a response Record
                    incomplete = cast("dict[str, Any]", ev[1]) if len(ev) > 1 and isinstance(ev[1], dict) else {}
                    if not started or incomplete.get("code") not in INCOMPLETE_CODES:
                        raise RuntimeTargetError("invalid incomplete reply evidence")
                    break
                else:  # timeout / disconnect / error: evidence only, certainty by durable start evidence
                    timeout_seen = kind == "timeout"
                    term_conf = ev[2] if len(ev) > 2 and (isinstance(ev[2], bool) or ev[2] is None) else None
                    cause_fields: dict[str, Any] = {}
                    if len(ev) > 3:
                        if isinstance(ev[3], str) and ev[3]:
                            runtime_cause = ev[3]
                        elif kind == "timeout" and isinstance(ev[3], dict):
                            fields = cast(dict[str, Any], ev[3])
                            cause_fields = {key: fields[key] for key in ("error", "background_cause", "local_invocation_finished")
                                            if key in fields}
                            cause_fields["timeout_kind"] = fields.get("kind")
                            runtime_cause = fields.get("error")
                    if timeout_seen:
                        limit = ev[1] if len(ev) > 1 and type(ev[1]) in (int, float) else None
                        if not runtime_cause:
                            runtime_cause = f"Runtime timed out after {limit} seconds" if limit is not None else "Runtime timed out"
                        cause_fields.update(limit_seconds=limit, error=runtime_cause)
                    if term_conf is not None:
                        last_termination_confirmed = term_conf
                        self._note(token, did, f"runtime_{kind}", STARTED if started else None, payload=list(ev[1:]),
                                   termination_confirmed=term_conf, **cause_fields)
                    else:
                        self._note(token, did, f"runtime_{kind}", STARTED if started else None, payload=list(ev[1:]), **cause_fields)
                    break
        except PrespawnError as e:
            term_conf = getattr(e, "termination_confirmed", None)
            if unfenced_slot is not None and not started:
                last_termination_confirmed = True
            detail = {"error": str(e)}
            if e.reason is not None:  # a machine-readable refusal code, e.g. cx_workspace_unreachable
                detail["reason"] = e.reason
            if term_conf is not None:
                detail["termination_confirmed"] = term_conf
            if started:
                self._note(token, did, "runtime_error", STARTED, **detail)
                if isinstance(e, ContextLostError):
                    self._mark_lost(token, "context_lost")
                else:
                    self._mark_lost(token, "tainted")
                return CycleResult("uncertain", rec.record_id, did, STARTED, session_generation=gen, detail=detail)
            usage = (validate_provider_usage(e.provider_telemetry, runtime.runtime_kind)
                     if runtime.runtime_kind in API_PEER_KINDS and e.provider_telemetry is not None else None)
            self._resolve_invocation(token, did, "prespawn_failure", str(e), "prespawn_failure", usage=usage,
                                     extra=e.evidence_detail)
            if isinstance(e, ContextLostError):  # explicit pre-run loss: safe retry on a fresh generation (catch-up, not blind replay)
                self._mark_lost(token, "context_lost")
            return CycleResult("failed_not_started", rec.record_id, did, NOT_STARTED, session_generation=gen, detail=detail)
        except RuntimeTargetError as e:
            term_conf = getattr(e, "termination_confirmed", None)
            last_termination_confirmed = term_conf
            detail: dict[str, Any] = {"error": str(e)}
            if e.evidence_detail is not None and "provider_limit" in e.evidence_detail:
                detail["provider_limit"] = e.evidence_detail["provider_limit"]
            if e.worker_exit is not None:
                detail["worker_exit"] = e.worker_exit
            if e.reason is not None:
                detail["reason"] = e.reason
            if term_conf is not None:
                detail["termination_confirmed"] = term_conf
            if not started:
                self.transition(token, did, MAY_HAVE_STARTED, "start_uncertain", **detail)
                return CycleResult("uncertain", rec.record_id, did, MAY_HAVE_STARTED, session_generation=gen, detail=detail)
            evidence: dict[str, Any] = dict(detail)
            if runtime.runtime_kind in API_PEER_KINDS and e.provider_telemetry is not None:
                evidence["usage"] = validate_provider_usage(e.provider_telemetry, runtime.runtime_kind)
            self._note(token, did, "runtime_error", STARTED, **evidence)
            self._mark_lost(token, "tainted")
            return CycleResult("uncertain", rec.record_id, did, STARTED, session_generation=gen, detail=detail)
        finally:
            if slot is not None and callable(close := getattr(events, "close", None)):
                close()
            if unfenced_slot is not None and last_termination_confirmed is True:
                unfenced_slot.release()
        if have_refusal and refusal_payload is not None:
            reason = refusal_payload["reason"]
            reset_time = refusal_payload.get("reset_time")
            term_conf = refusal_payload.get("termination_confirmed")
            detail = {
                "task_outcome": "NOT_EXECUTED",
                "reason": reason,
                "refusal_reason": reason,
                "message": refusal_payload.get("message", ""),
            }
            if reset_time is not None:
                detail["reset_time"] = reset_time
                detail["resets_at"] = reset_time
            if term_conf is not None:
                detail["termination_confirmed"] = term_conf
            if "worker_exit" in refusal_payload:
                detail["worker_exit"] = refusal_payload["worker_exit"]
            if "provider_limit" in refusal_payload:
                detail["provider_limit"] = refusal_payload["provider_limit"]
            if runtime.runtime_kind in API_PEER_KINDS and "provider_telemetry" in refusal_payload:
                detail["usage"] = validate_provider_usage(refusal_payload["provider_telemetry"], runtime.runtime_kind)
            checked = self._check_workspace_outcome(did, detail)
            if checked is None or checked.get("reason") not in ("workspace_changed", "workspace_check_unavailable"):
                self._note(token, did, "refusal_detected", STARTED, **detail)
                self._fire("bridge.after_refusal_evidence")
                return self._settle_refusal(token, rec, did, gen, detail)
            for field in ("task_outcome", "refusal_reason", "message", "reset_time", "resets_at", "provider_limit"):
                checked.pop(field, None)
            self._mark_lost(token, "tainted")
            have_terminal, terminal = True, checked
        if incomplete is not None:  # settled like a refusal (STARTED, acked, an error and no response); the text stays in the delivery
            detail = {"reason": incomplete["code"], "message": str(incomplete.get("message") or incomplete["code"]),
                      "partial_response": incomplete.get("response")}
            if isinstance(incomplete.get("usage"), dict):
                detail["usage"] = incomplete["usage"]
            # #1226: an ag turn a provider limit ended after tool steps keeps the limit class, its reset and the
            # read-only bypass evidence, which the read-only workspace check reads.
            if incomplete.get("refusal_reason") in ("quota_exhausted", "usage_limit"):
                detail["refusal_reason"] = incomplete["refusal_reason"]
                if incomplete.get("reset_time") is not None:
                    detail["reset_time"] = detail["resets_at"] = incomplete["reset_time"]
            for key in ("termination_confirmed", "worker_exit", "ag_bypass_check", "ag_sandbox_bypass", "provider_limit"):
                if key in incomplete:
                    detail[key] = incomplete[key]
            checked = self._check_workspace_outcome(did, detail)
            if checked is None and detail["reason"] == CX_SANDBOX_START_FAILED:
                reason = "workspace_check_unavailable"
                checked = dict(reason=reason, response=None, reply_complete=False,
                               error=dict(code=reason, message="PeerHub could not verify the workspace after a read-only ask."),
                               workspace_changes=dict(status="unavailable", partial=True))
            if checked is None or checked.get("reason") == detail["reason"]:
                self._settle_without_response(token, rec, did, detail, incomplete["code"], incomplete.get("provider_telemetry"))
                return self._incomplete_result(rec, did, gen, detail)
            # #1226: tools ran, and the read-only check found a change, a sandbox bypass, a subagent or no proof. Like a
            # refusal the check overrules, the check's verdict becomes the terminal error, never a settled `incomplete`.
            checked.pop("provider_limit", None)
            self._mark_lost(token, "tainted")
            have_terminal, terminal, workspace_checked = True, checked, True
        if have_terminal:
            if (not have_refusal and not workspace_checked and self.check_workspace_terminal is not None
                    and isinstance(terminal, dict)):
                terminal = self.check_workspace_terminal(did, cast(dict[str, Any], terminal))
            mode = getattr(catch_up, "boundary", {}).get("mode")
            provenance = dict(effective_mode="resumed" if mode == "resumed" else "fresh",
                              fallback_reason=None if mode == "resumed" else self._fresh_info(token.peer_id, token.stream_id, gen).get("reason"),
                              injected_record_ids=[r.record_id for r in catch_up],
                              bootstrap_truncated=getattr(catch_up, "boundary", {}).get("truncated", False))
            out = self._finalize(token, did, terminal, provenance)
            return CycleResult("delivered", rec.record_id, did, TERMINAL, out.response_record_id, gen)
        if not started:  # delivery was attempted but no start evidence either way
            self.transition(token, did, MAY_HAVE_STARTED, "start_uncertain")
            if timeout_seen:
                self._mark_lost(token, "tainted")
            return CycleResult("uncertain", rec.record_id, did, MAY_HAVE_STARTED, session_generation=gen)
        no_term_detail: dict[str, Any] = {}
        if last_termination_confirmed is not None:
            no_term_detail["termination_confirmed"] = last_termination_confirmed
        if runtime_cause is not None:  # stored with the evidence, so a later reader of the blocked stream sees the cause
            no_term_detail["error"] = runtime_cause
        self._note(token, did, "no_terminal", STARTED, **no_term_detail)
        self._mark_lost(token, "tainted")
        return CycleResult("uncertain", rec.record_id, did, STARTED, session_generation=gen, detail=no_term_detail)

    def _check_workspace_outcome(self, did: str, detail: dict[str, Any]) -> dict[str, Any] | None:
        if self.check_workspace_terminal is not None:
            checked = self.check_workspace_terminal(did, detail)
            detail["workspace_changes"] = checked["workspace_changes"]
            if "partial_response" not in checked:
                detail.pop("partial_response", None)
            return checked
        return None

    def _settle_refusal(self, token: ClaimToken, rec: Record, did: str, gen: int,
                        detail: dict[str, Any]) -> CycleResult:
        candidate = usage_candidate_from_receipt(detail["usage"]) if isinstance(detail.get("usage"), dict) else None
        self._settle_without_response(token, rec, did, detail, "refused", candidate)
        return CycleResult("not_executed", rec.record_id, did, STARTED, session_generation=gen, detail=detail)

    @staticmethod
    def _incomplete_result(rec: Record, did: str, gen: int | None, detail: dict[str, Any]) -> CycleResult:
        """The result of an incomplete reply of an API peer (#378), fresh or recovered; `detail["reason"]` is its status."""
        # Two literal returns, not one computed status: the recovery inventory test (test_cli_recovery.py) collects the
        # statuses of this file from literal `CycleResult("...")` calls, so a computed one would drop out of its coverage.
        if detail["reason"] == "truncated":
            return CycleResult("truncated", rec.record_id, did, STARTED, session_generation=gen, detail=detail)
        return CycleResult("incomplete", rec.record_id, did, STARTED, session_generation=gen, detail=detail)

    def _settle_without_response(self, token: ClaimToken, rec: Record, did: str, detail: dict[str, Any], lost_reason: str,
                                 provider_candidate: object = None) -> None:
        """Settle a started delivery that has an error and no response: a provider refusal, or an incomplete reply of
        an API peer (#378, with its usage)."""
        with self.claims.fenced(token) as conn:
            row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
            self._check_scope(row, token)
            if row["certainty"] != STARTED:
                raise TerminalConflictError("failure settlement cannot change the execution disposition")
            if row["result_json"] is not None:
                saved = json.loads(row["result_json"])
                if (saved.get("reason"), saved.get("task_outcome")) != (detail["reason"], detail.get("task_outcome")):
                    raise TerminalConflictError("failure settlement conflicts with the committed disposition")
            if row["acked"]:
                return
            if row["result_json"] is None and row["result_digest"] is None:
                refused = dict(response=None, session=session_receipts.snapshot(row), error=dict(code=detail["reason"], message=detail.get("message", detail["reason"])), **detail)
                conn.execute("UPDATE bridge_deliveries SET result_json=?,result_digest=? WHERE delivery_id=?",
                             (session_receipts.dumps(refused), json_digest(refused, strict=False), did))
                session_receipts.telemetry(conn, row, self.claims.now(), provider_candidate)
        # Durable refusal evidence authorizes recovery at each boundary. Keep the
        # delivery in flight until both session invalidation and offset commit.
        self._mark_lost(token, lost_reason)
        self._advance_to(token, rec.position)
        self._fire("bridge.after_refusal_offset_before_ack")
        with self.claims.fenced(token) as conn:
            if conn.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=? AND acked=0", (did,)).rowcount:
                self._evidence(conn, token.stream_id, token.peer_id, "offset_acked", did, STARTED, position=rec.position)

    # ------------------------------------------------------------------ delivery gating

    def _gate(self, token: ClaimToken, runtime: RuntimeTarget, rec: Record, did: str, *, after_marker: bool = False) -> CycleResult | None:
        """Re-check durable intent right before a side effect (session create/resume, runtime invocation)."""
        self._handle_unread_controls(token, runtime)
        st = self.control_state(token.peer_id, token.stream_id)
        cancel = None if st["paused"] else self._cancel_applies(token, rec, did)
        if not st["paused"] and cancel is None:
            return None
        if after_marker:  # the invoke marker is already durable: RESOLVE it (nothing was invoked); certainty is untouched
            self._resolve_invocation(token, did, "control_halt", "halted by control intent before invoke", "control_halt")
        if st["paused"]:
            return CycleResult("paused", rec.record_id, did, NOT_STARTED, detail={"pause_record_id": st["pause_record_id"]})
        if cancel is None:  # not reachable (not paused and no cancel returned above); keeps the narrowing explicit
            return None
        with self.claims.snapshot() as conn:
            may_have_run = conn.execute(
                "SELECT 1 FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND record_id=? AND certainty!=?",
                (token.stream_id, token.peer_id, rec.record_id, NOT_STARTED)).fetchone()
        if may_have_run:  # #1308: a cancel never releases a turn an earlier attempt of which may have run
            return CycleResult("blocked_uncertain", rec.record_id, did, NOT_STARTED, detail={"blocked_by_cancel": cancel})
        self._cancel_attempt(token, rec, did, cancel)
        return CycleResult("cancelled", rec.record_id, did, NOT_STARTED, detail={"cancel_record_id": cancel})
