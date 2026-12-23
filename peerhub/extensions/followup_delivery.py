"""Queue-side bridge seams for follow-up delivery; detached operation and scheduling stay off.

The follow-up tables live in the selected bridge database. deliver_next claims the
eligible FIFO prefix inside ClaimStore.acquire(prepare=...), so the queue claim and
the stream claim commit or roll back together, and a direct ask that holds the stream
leaves every entry pending. The batch then runs through ask() under the same claim
owner. The invocation-marker transaction reserves the batch before any provider
start. The settlement hook links the batch to its verified receipt and advances the
dispatch frontier in one bridge transaction. direct_ask reuses the frontier hook for
a direct ask, then wakes the queue once.

Ancestry. The dispatch predecessor is the newest turn on (stream, peer). It must be a
verified clean turn reached from each entry's immutable anchor through recorded turn
lineage, which ask() writes on verified settlement, with one workspace generation
and binding. NO_TURN anchors a stream without turns. Anything else holds the prefix
with a reason. The frontier is compared and swapped in the claim transaction, and
losing the CAS re-reads the proof.

Only a scan creates a frontier, after checking the head anchor against the newest
turn, and records that anchor as the frontier base. Later walks stop at the verified
frontier for anchors it covers. A head queued behind the newest clean turn needs no
walk: the scan records a new base at that turn and moves the frontier to it, whatever
binding the turns since the old frontier had. An earlier undelivered record on the
stream keeps the queue busy before any batch prompt is stored.

recover_stream reconciles a claimed batch only after its owner is verified gone (PID
plus process identity or creation time). A verified receipt repairs the projection.
A batch prompt that another ask delivered is adopted from its invocation. A reserved
invocation without a receipt holds. An unreserved claim returns only that batch to
pending, unless its prompt was already stored, which holds.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from peerhub.core.store import UnknownReferenceError
from peerhub.core.workspace import Workspace
from peerhub.extensions.ask import ask, record_claim_refused
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore, StaleClaimError, read_snapshot
from peerhub.extensions.bridge_ledger import (
    ASK_KEY_PREFIX, FOLLOWUP_REQUEST_PREFIX, BridgeLedger, InvocationReservationRefused, Turn, delivery_request_key,
    earlier_pending_record, invocation_turn, latest_turn, record_turn, record_turn_lineage, request_invocation,
    turn_lineage,
)
from peerhub.extensions.followup_queue import (
    SCHEMA_VERSION, Batch, Entry, FollowupScope, WorkerWake, advance_frontier_sql, claim_prefix_sql, ensure_schema,
    hold_batch_sql, hold_stream_sql, inspect_sql, read_frontier_sql, reserve_invocation_sql, schema_layout, settle_sql,
)
from peerhub.extensions.process_tree import capture_process_identity, process_created
from peerhub.extensions.run_launcher import owner_alive as process_owner_alive

NO_TURN = ""
ANCESTRY_LIMIT = 64
CAS_RETRIES = 3
WORKER_LEASE_SECONDS = 60.0  # the worker's own claim until ask() renews it with the bounded ask lease
REQUEST_PREFIX = FOLLOWUP_REQUEST_PREFIX
FRONTIER_BASE = "followup_frontier_base"
_BUSY = frozenset({"batch_in_flight", "stream_busy", "pending_earlier_record", "peer_changes"})
_UNSET = object()
_ANCESTRY_REASONS = frozenset({"predecessor_unproven", "predecessor_unrelated", "predecessor_uncertain",
                               "generation_changed", "binding_changed", "ancestry_unbounded"})
OwnerAlive = Callable[..., bool]


@dataclass(frozen=True)
class Outcome:
    """idle, busy, held, delivered, unsettled or refused, with the reason and batch receipt when known."""
    status: str
    reason: str | None = None
    batch_id: str | None = None
    receipt_ref: str | None = None


@dataclass(frozen=True)
class _ScanClaimed(Outcome):
    """The scan's busy/stream_claimed outcome plus the live holder, for a record taken after the scan tx closes."""
    owner_id: str | None = None


class _Lost(Exception):
    def __init__(self, reason: str | None) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _Verified:
    """The scope's verified frontier turn, plus the anchor and binding checked when that frontier was created."""
    frontier: Turn
    base: str
    binding: str | None


def _base(conn: sqlite3.Connection, scope: FollowupScope, stream: str, peer: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT detail FROM bridge_evidence WHERE stream_id = ? AND peer_id = ? AND kind = ? "
                       "AND json_extract(detail, '$.caller') = ? AND json_extract(detail, '$.generation') = ? "
                       "ORDER BY seq DESC LIMIT 1", (stream, peer, FRONTIER_BASE, scope.caller, scope.generation)).fetchone()
    detail: object = json.loads(row[0]) if row is not None else None
    return cast(dict[str, Any], detail) if isinstance(detail, dict) and "binding" in detail else None


def _verified(conn: sqlite3.Connection, scope: FollowupScope, stream: str, peer: str) -> _Verified | None:
    current = read_frontier_sql(conn, scope, stream)
    if current is None:
        return None
    turn = record_turn(conn, stream, peer, current.frontier)
    base = _base(conn, scope, stream, peer)
    if turn is None or not turn.clean or base is None or not isinstance(base.get("anchor"), str):
        return None
    return _Verified(turn, base["anchor"], base["binding"])


def _covered(conn: sqlite3.Connection, stream: str, peer: str, anchor: str, verified: _Verified) -> bool:
    """An anchor at or after the verified base and not after the frontier lies on the verified chain."""
    if anchor == verified.base:
        return True
    turn = record_turn(conn, stream, peer, anchor) if anchor != NO_TURN else None
    base = record_turn(conn, stream, peer, verified.base) if verified.base != NO_TURN else None
    return (turn is not None and turn.clean and turn.seq <= verified.frontier.seq
            and (verified.base == NO_TURN or (base is not None and base.seq <= turn.seq)))


def ancestry_reason(conn: sqlite3.Connection, stream: str, peer: str, anchor: str, latest: Turn | None,
              generation: str, verified: _Verified | None = None) -> str | None:
    """None when latest descends from anchor through recorded clean lineage; otherwise the hold reason.

    The walk starts at the newest turn. Reaching the verified frontier proves any anchor that frontier covers, so
    the bound counts only turns since the last verified frontier."""
    if latest is None:
        return None if anchor == NO_TURN else "predecessor_unproven"
    current: str | None = latest.record_id
    binding: object = _UNSET
    for _ in range(ANCESTRY_LIMIT):
        at_frontier = verified is not None and current == verified.frontier.record_id
        if current == anchor or (at_frontier and _covered(conn, stream, peer, anchor, cast(_Verified, verified))):
            if at_frontier and binding is not _UNSET and binding != cast(_Verified, verified).binding:
                return "binding_changed"  # the turns after the verified frontier ran under another binding
            if current != anchor:
                return None
            turn = latest if current == latest.record_id else record_turn(conn, stream, peer, anchor)
            return None if turn is not None and turn.clean else "predecessor_uncertain"
        if current is None:
            return None if anchor == NO_TURN else "predecessor_unrelated"
        link = turn_lineage(conn, stream, peer, current)
        if link is None:
            return "predecessor_unproven"
        if link.get("workspace_generation") != generation:
            return "generation_changed"
        if binding is _UNSET:
            binding = link.get("binding")
        elif link.get("binding") != binding:
            return "binding_changed"
        current = link.get("predecessor")
    return "ancestry_unbounded"


def _admit(conn: sqlite3.Connection, scope: FollowupScope, stream: str, peer: str, latest: Turn | None,
           heavy: bool) -> Callable[[Entry], str | None]:
    cache: dict[str, str | None] = {}
    verified = _verified(conn, scope, stream, peer)

    def admit(entry: Entry) -> str | None:
        target = conn.execute("SELECT peer_id FROM followups WHERE queue_id = ?", (entry.queue_id,)).fetchone()
        if target is not None and target[0] is not None and target[0] != peer:
            return "peer_changes"  # FIFO is per stream: another peer's entry ends the prefix and waits for its own drain
        if entry.allow_heavy != heavy:
            return "heavy_consent_changes"  # one ask carries one HEAVY consent; the next batch starts here
        anchor = entry.anchor or NO_TURN
        if anchor not in cache:
            cache[anchor] = ancestry_reason(conn, stream, peer, anchor, latest, scope.generation, verified)
        return cache[anchor]

    return admit


def _head(conn: sqlite3.Connection, scope: FollowupScope, stream: str) -> Entry | None:
    row = conn.execute("SELECT queue_id FROM followups WHERE caller = ? AND generation = ? AND stream = ? "
                       "AND state = 'pending' ORDER BY seq LIMIT 1", (scope.caller, scope.generation, stream)).fetchone()
    return None if row is None else inspect_sql(conn, scope, str(row[0]))


def _prompt(conn: sqlite3.Connection, record_id: str) -> tuple[str | None, str | None]:
    """The prompt's STREAM@POSITION locator and recorded binding."""
    row = conn.execute("SELECT stream_id, position, json_extract(CASE WHEN json_valid(metadata_json) THEN metadata_json END,"
                       "'$.binding') FROM records WHERE record_id = ?", (record_id,)).fetchone()
    return (None, None) if row is None else (f"{row[0]}@{row[1]}", row[2])


def _terminal_at(conn: sqlite3.Connection, delivery_id: str) -> float | None:
    row = conn.execute("SELECT terminal_at FROM bridge_deliveries WHERE delivery_id = ?", (delivery_id,)).fetchone()
    try:
        return datetime.fromisoformat(str(row[0]).replace("Z", "+00:00")).timestamp() if row and row[0] else None
    except ValueError:
        return None


def advance_frontiers(conn: sqlite3.Connection, stream: str, peer: str, turn: Turn, predecessor: str | None,
                      generation: str, *, now: float, batch_id: str | None = None) -> int:
    """Advance each unsettled (or just settled batch) scope's frontier that sits on this clean turn's predecessor.

    The turn's recorded lineage must keep the frontier's generation and binding; otherwise the frontier stays and
    the next walk holds. Call only inside the transaction that verified the turn. Returns how many scopes still
    have pending entries."""
    if schema_layout(conn) != SCHEMA_VERSION:
        return 0
    link = turn_lineage(conn, stream, peer, turn.record_id)
    waiting = 0
    rows = conn.execute("SELECT caller, MIN(seq) FROM followups WHERE generation = ? AND stream = ? "
                        "AND (state IN ('pending', 'held', 'claimed') OR batch_id IS ?) GROUP BY caller",
                        (generation, stream, batch_id)).fetchall()
    for caller, first in rows:
        scope = FollowupScope(str(caller), generation)
        current = read_frontier_sql(conn, scope, stream)
        base = _base(conn, scope, stream, peer)
        if (current is not None and current.frontier == predecessor and link is not None and base is not None
                and link.get("workspace_generation") == generation
                and link.get("binding") == base["binding"]):  # only a scan creates a frontier
            stream_generation = conn.execute("SELECT stream_generation FROM followups WHERE seq = ?", (first,)).fetchone()[0]
            advance_frontier_sql(conn, scope, stream, str(stream_generation), expected=current.frontier,
                                 frontier=turn.record_id, receipt=f"bridge:{turn.seq}", now=now)
        waiting += conn.execute("SELECT 1 FROM followups WHERE caller = ? AND generation = ? AND stream = ? "
                                "AND state = 'pending' LIMIT 1", (caller, generation, stream)).fetchone() is not None
    return waiting


def _settle(conn: sqlite3.Connection, batch: Batch, peer: str, invocation_id: int, turn: Turn, predecessor: str | None,
            generation: str, *, now: float) -> bool:
    locator, _binding = _prompt(conn, turn.record_id)
    if not settle_sql(conn, batch, invocation_id, turn.record_id, f"bridge:{turn.seq}", now=now, locator=locator,
                      delivered_at=_terminal_at(conn, turn.delivery_id)):
        return False
    advance_frontiers(conn, batch.stream, peer, turn, predecessor, generation, now=now, batch_id=batch.batch_id)
    return True


def direct_ask(db: str | Path, peer_id: str, prompt: str, *, stream_id: str | None, wake: WorkerWake | None = None,
               ask_fn: Callable[..., dict[str, Any]] = ask, **options: Any) -> dict[str, Any]:
    """Run a direct ask whose verified clean settlement advances waiting frontiers, then wake the queue once.

    Without a stream, ask() picks its default and the settled prompt record names it. The committed turn stays
    authoritative: a failed wake is a hint lost, recovered by the worker's scan, and never fails the ask."""
    waiting: list[str] = []

    def on_settled(conn: sqlite3.Connection, turn: Turn, predecessor: str | None) -> None:
        row = None if stream_id else conn.execute("SELECT stream_id FROM records WHERE record_id = ?",
                                                  (turn.record_id,)).fetchone()
        sid = stream_id or (None if row is None else str(row[0]))
        if sid is None:
            return
        link = turn_lineage(conn, sid, peer_id, turn.record_id) or {}
        if advance_frontiers(conn, sid, peer_id, turn, predecessor, str(link.get("workspace_generation")), now=time.time()):
            waiting.append(sid)

    result = ask_fn(db, peer_id, prompt, stream_id=stream_id, on_settled=on_settled, **options)
    if wake is not None and waiting:
        try:
            wake(waiting[0])
        except Exception as exc:  # the worker's startup and periodic scans find the pending rows without the hint
            result["wake_error"] = type(exc).__name__
    return result


def _owner_evidence(owner: str, latest: Turn | None) -> str:
    pid = os.getpid()
    return json.dumps({"owner": owner, "pid": pid, "identity": capture_process_identity(pid), "created": process_created(pid),
                       "predecessor": None if latest is None else latest.record_id,
                       "predecessor_receipt": None if latest is None else f"bridge:{latest.seq}"}, sort_keys=True)


def _uncertain(conn: sqlite3.Connection, turn: Turn) -> bool:
    """A turn that may have run: anything but an unstarted, unmarked delivery waiting for its owner."""
    row = conn.execute("SELECT certainty, acked FROM bridge_deliveries WHERE delivery_id = ?", (turn.delivery_id,)).fetchone()
    return not (row is not None and row[0] == "NOT_STARTED" and not row[1]
                and BridgeLedger.open_invocation(conn, turn.delivery_id) is None)


def _status(reason: str | None) -> str:
    return "idle" if reason is None else "busy" if reason in _BUSY else "held"


def _scan(claims: ClaimStore, scope: FollowupScope, stream: str, peer: str,
          stream_generation: str) -> Outcome | tuple[Turn | None, Entry]:
    """Persist holds and catch the frontier up to verified proof; return the dispatch predecessor and head."""
    with claims.transaction() as conn:
        ensure_schema(conn)
        head = _head(conn, scope, stream)
        claim = ClaimStore.read_claim(conn, peer, stream)
        if (head is not None and claim is not None and claim["workspace_generation"] == claims.workspace_generation()
                and claims.now() < claim["expires_at"]):
            # a running ask's turn is not a failed predecessor; deliver_next records the holder once this tx has closed
            return _ScanClaimed("busy", "stream_claimed", owner_id=claim["owner_id"])
        latest = latest_turn(conn, stream, peer)
        if head is not None and latest is not None and not latest.clean and _uncertain(conn, latest):
            hold_stream_sql(conn, scope, stream, "predecessor_uncertain")
            return Outcome("held", "predecessor_uncertain")
        if head is not None and earlier_pending_record(conn, stream, peer) is not None:
            return Outcome("busy", "pending_earlier_record")  # the bridge would deliver it before any batch
        if head is not None and latest is not None and not latest.clean:
            hold_stream_sql(conn, scope, stream, "predecessor_uncertain")
            return Outcome("held", "predecessor_uncertain")
        probe = claim_prefix_sql(conn, scope, stream, stream_generation, now=claims.now(), acquire_stream=lambda: False,
                                 admit=_admit(conn, scope, stream, peer, latest, head is not None and head.allow_heavy))
        if probe.held_reason in _ANCESTRY_REASONS:
            hold_stream_sql(conn, scope, stream, probe.held_reason)
        if probe.held_reason != "stream_busy" or head is None:
            return Outcome(_status(probe.held_reason), probe.held_reason)
        current = read_frontier_sql(conn, scope, stream)
        target = None if latest is None else latest.record_id
        fresh = head.anchor == target  # queued behind the newest (clean) turn: the proof that creates a first frontier
        if current is not None and current.frontier != target and not fresh:
            reason = ancestry_reason(conn, stream, peer, current.frontier, latest, scope.generation,
                                     _verified(conn, scope, stream, peer))
            if reason is not None:
                hold_stream_sql(conn, scope, stream, "frontier_unrelated")
                return Outcome("held", "frontier_unrelated")
        if latest is not None and (current is None or current.frontier != target):
            if current is None or fresh:  # the head anchor was verified against latest: record it as the frontier base
                conn.execute("INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) "
                             "VALUES (NULL, ?, ?, ?, NULL, ?)", (stream, peer, FRONTIER_BASE, json.dumps(
                                 {"caller": scope.caller, "generation": scope.generation, "anchor": head.anchor or NO_TURN,
                                  "frontier": latest.record_id, "binding": _prompt(conn, latest.record_id)[1]},
                                 sort_keys=True)))
            advance_frontier_sql(conn, scope, stream, stream_generation, expected=None if current is None else current.frontier,
                                 frontier=latest.record_id, receipt=f"bridge:{latest.seq}", now=claims.now())
        return latest, head


def deliver_next(db: str | Path, scope: FollowupScope, stream: str, peer: str, *, stream_generation: str,
                 wake: WorkerWake | None = None, lease_sec: float = WORKER_LEASE_SECONDS,
                 ask_fn: Callable[..., dict[str, Any]] = ask, _fault: Callable[[str], None] | None = None,
                 **options: Any) -> Outcome:
    """Claim and deliver one eligible batch in the foreground. Extra keyword arguments pass through to ask()."""
    path = Path(db).resolve()
    claims = ClaimStore(path, generation=Workspace(path.parent).generation)
    fault: Callable[[str], None] = _fault or _no_fault
    owner = f"{REQUEST_PREFIX}{uuid4().hex}"
    claimed: list[Batch] = []
    for _ in range(CAS_RETRIES):
        scanned = _scan(claims, scope, stream, peer, stream_generation)
        if isinstance(scanned, _ScanClaimed):  # the scan tx is closed here, so the record cannot self-block
            record_claim_refused(path, claims, peer, stream, None,
                                 ClaimHeldError("the stream is claimed", owner_id=scanned.owner_id),
                                 branch="followup_scan_claimed", source="followup_delivery")
            return Outcome("busy", "stream_claimed")
        if isinstance(scanned, Outcome):
            return scanned
        latest, head = scanned
        fault("scanned")
        expected = None if latest is None else latest.record_id

        def prepare(conn: sqlite3.Connection, _generation: str, now: float) -> None:
            if earlier_pending_record(conn, stream, peer) is not None:
                raise _Lost("pending_earlier_record")
            current = latest_turn(conn, stream, peer)
            if (None if current is None else current.delivery_id) != (None if latest is None else latest.delivery_id):
                raise _Lost("frontier_changed")
            result = claim_prefix_sql(conn, scope, stream, stream_generation, now=now, check_frontier=True,
                                      expected_frontier=expected, claim_fence=owner,
                                      evidence=_owner_evidence(owner, latest),
                                      admit=_admit(conn, scope, stream, peer, latest, head.allow_heavy))
            if result.batch is None:
                raise _Lost(result.held_reason)
            claimed[:] = [result.batch]
            fault("claimed")

        try:
            claims.acquire(peer, stream, owner, lease_sec, prepare=prepare)
        except ClaimHeldError as exc:  # recorded after the claim tx rolled back; the outcome is unchanged
            record_claim_refused(path, claims, peer, stream, None, exc, branch="followup_claim_held",
                                 source="followup_delivery")
            return Outcome("busy", "stream_claimed")
        except UnknownReferenceError:
            return Outcome("refused", "unknown_stream")
        except _Lost as lost:
            if lost.reason == "frontier_changed":
                continue
            return Outcome(_status(lost.reason), lost.reason)
        break
    else:
        return Outcome("busy", "frontier_changed")
    try:
        fault("acquired")
        outcome = _run_batch(path, claims, scope, stream, peer, claimed[0], owner, ask_fn, wake, options)
    except Exception:
        _release(claims, peer, stream, owner)
        raise
    _release(claims, peer, stream, owner)  # a process that dies here keeps the claim only until its lease ends
    return outcome


def _no_fault(_point: str) -> None:
    pass


def _release(claims: ClaimStore, peer: str, stream: str, owner: str) -> None:
    try:
        with claims.transaction() as conn:
            row = ClaimStore.read_claim(conn, peer, stream)
            if row is not None and row["owner_id"] == owner:
                conn.execute("UPDATE bridge_claims SET expires_at = MIN(expires_at, ?) WHERE stream_id = ? AND peer_id = ?",
                             (claims.now(), stream, peer))
    except (sqlite3.Error, StaleClaimError):
        pass  # the lease still bounds a claim this process could not release


def _run_batch(db: Path, claims: ClaimStore, scope: FollowupScope, stream: str, peer: str, batch: Batch, owner: str,
               ask_fn: Callable[..., dict[str, Any]], wake: WorkerWake | None, options: dict[str, Any]) -> Outcome:
    reserved: list[int] = []
    request_id = f"{REQUEST_PREFIX}{batch.batch_id}"
    key = f"{ASK_KEY_PREFIX}{request_id}"

    def before_append(conn: sqlite3.Connection) -> None:
        if earlier_pending_record(conn, stream, peer, own_key=key) is not None:
            raise ClaimHeldError("an earlier record is pending on the stream")

    def on_invocation(conn: sqlite3.Connection, invocation_id: int, delivery_id: str) -> bool:
        # Only this batch's own prompt, once: an earlier record delivered first is not this batch's turn.
        if (reserved or delivery_request_key(conn, delivery_id) != key
                or not reserve_invocation_sql(conn, batch, invocation_id, delivery_id=delivery_id)):
            return False
        reserved.append(invocation_id)
        return True

    def on_settled(conn: sqlite3.Connection, turn: Turn, predecessor: str | None) -> None:
        if reserved and (own := invocation_turn(conn, reserved[0])) is not None and own.delivery_id == turn.delivery_id:
            _settle(conn, batch, peer, reserved[0], turn, predecessor, scope.generation, now=time.time())

    try:
        result = ask_fn(db, peer, batch.prompt, stream_id=stream, request_id=request_id,
                        claim_owner=owner, on_invocation=on_invocation, on_settled=on_settled,
                        before_append=before_append, allow_heavy=batch.entries[0].allow_heavy, **options)
    except InvocationReservationRefused:
        result = {"status": "reservation_refused"}
    except ClaimHeldError:
        with claims.transaction() as conn:
            _reconcile(conn, scope, stream, peer, batch.batch_id, reason="pending_earlier_record")
        return Outcome("busy", "pending_earlier_record", batch.batch_id)
    except Exception as exc:
        with claims.transaction() as conn:
            _reconcile(conn, scope, stream, peer, batch.batch_id, reason=type(exc).__name__)
        return Outcome("refused", type(exc).__name__, batch.batch_id)
    receipt, waiting = None, False
    with claims.transaction() as conn:
        state = conn.execute("SELECT state FROM followup_batches WHERE batch_id = ?", (batch.batch_id,)).fetchone()[0]
        if state == "delivered":
            receipt = conn.execute("SELECT receipt_ref FROM followups WHERE batch_id = ? LIMIT 1",
                                   (batch.batch_id,)).fetchone()[0]
            waiting = _head(conn, scope, stream) is not None
        else:
            _reconcile(conn, scope, stream, peer, batch.batch_id, reason=str(result.get("status")))
    if state != "delivered":
        return Outcome("unsettled", str(result.get("status")), batch.batch_id)
    if wake is not None and waiting:
        wake(stream)
    return Outcome("delivered", None, batch.batch_id, str(receipt))


def _batch(conn: sqlite3.Connection, scope: FollowupScope, stream: str, batch_id: str) -> Batch:
    rows = conn.execute("SELECT queue_id FROM followups WHERE batch_id = ? AND state = 'claimed' ORDER BY seq",
                        (batch_id,)).fetchall()
    entries = tuple(entry for row in rows if (entry := inspect_sql(conn, scope, str(row[0]))) is not None)
    return Batch(scope, batch_id, stream, entries)


def _reconcile(conn: sqlite3.Connection, scope: FollowupScope, stream: str, peer: str, batch_id: str, *,
               reason: str) -> str:
    """Settle, hold or release one claimed batch from bridge evidence; never starts anything."""
    row = conn.execute("SELECT frontier, invocation_id, delivery_id, state FROM followup_batches WHERE batch_id = ?",
                       (batch_id,)).fetchone()
    if row is None or row[3] not in ("claimed", "reserved"):
        return "settled"
    batch = _batch(conn, scope, stream, batch_id)
    frontier, invocation_id, delivery_id = row[0], row[1], row[2]
    key = f"{ASK_KEY_PREFIX}{REQUEST_PREFIX}{batch_id}"
    if invocation_id is None and (found := request_invocation(conn, stream, key)) is not None:
        # Another ask delivered this batch's stored prompt as an earlier record: adopt that invocation.
        if reserve_invocation_sql(conn, batch, found[0], delivery_id=found[1]):
            invocation_id, delivery_id, reason = found[0], found[1], "delivered_outside_reservation"
    if invocation_id is not None and delivery_id is not None and _running(conn, stream, peer, str(delivery_id)):
        return "deferred"  # another ask still runs this prompt under a live claim: decide after it settles
    if invocation_id is not None:
        turn = invocation_turn(conn, int(invocation_id))
        if (turn is not None and turn.clean and delivery_id in (None, turn.delivery_id)
                and delivery_request_key(conn, turn.delivery_id) == key):
            current = latest_turn(conn, stream, peer, exclude_record=turn.record_id)
            if turn_lineage(conn, stream, peer, turn.record_id) is None and (
                    (None if current is None else current.record_id) == frontier
                    and (current is None or current.seq < turn.seq)):
                _locator, binding = _prompt(conn, turn.record_id)
                record_turn_lineage(conn, stream, peer, turn, frontier, workspace_generation=scope.generation,
                                    binding=binding)
            if _settle(conn, batch, peer, int(invocation_id), turn, frontier, scope.generation, now=time.time()):
                return "repaired"
        hold_batch_sql(conn, batch, "started_unreconciled" if reason in ("delivered", "owner_exited") else reason)
        return "held"
    appended = conn.execute("SELECT 1 FROM records WHERE stream_id = ? AND idempotency_key = ?", (stream, key)).fetchone()
    if appended is not None:
        hold_batch_sql(conn, batch, "prompt_appended_unreserved")
        return "held"
    # Release only this batch: its rows never reserved an invocation and its prompt was never stored.
    conn.execute("UPDATE followup_batches SET state = 'released' WHERE batch_id = ?", (batch_id,))
    conn.execute("UPDATE followups SET state = 'pending', batch_id = NULL, dispatch_frontier = NULL, claimed_at = NULL "
                 "WHERE batch_id = ? AND state = 'claimed' AND invocation_id IS NULL", (batch_id,))
    return "released"


def _running(conn: sqlite3.Connection, stream: str, peer: str, delivery_id: str) -> bool:
    row = conn.execute("SELECT d.acked, c.expires_at FROM bridge_deliveries d LEFT JOIN bridge_claims c "
                       "ON c.stream_id = d.stream_id AND c.peer_id = d.peer_id WHERE d.delivery_id = ? "
                       "AND d.stream_id = ? AND d.peer_id = ?", (delivery_id, stream, peer)).fetchone()
    return row is not None and not row[0] and row[1] is not None and time.time() < float(row[1])


def _owner(evidence: object) -> dict[str, Any] | None:
    try:
        owner: object = json.loads(evidence) if isinstance(evidence, str) else None
    except ValueError:
        return None
    return cast(dict[str, Any], owner) if isinstance(owner, dict) else None


def recover_stream(db: str | Path, scope: FollowupScope, stream: str, peer: str, *,
                   owner_alive: OwnerAlive = process_owner_alive, wake: WorkerWake | None = None) -> dict[str, int]:
    """Reconcile claimed batches whose recorded owner is verified gone. Returns counts by outcome."""
    path = Path(db).resolve()
    counts: dict[str, int] = {}
    with read_snapshot(path) as conn:
        if schema_layout(conn) != SCHEMA_VERSION:
            return counts
        rows = conn.execute("SELECT batch_id, evidence FROM followup_batches WHERE caller = ? AND generation = ? "
                            "AND stream = ? AND state IN ('claimed', 'reserved') ORDER BY claimed_at",
                            (scope.caller, scope.generation, stream)).fetchall()
    gone: list[str] = []
    for batch_id, evidence in rows:
        owner = _owner(evidence)
        if owner is None or owner_alive(owner.get("pid"), owner.get("identity"), created=owner.get("created")):
            counts["alive"] = counts.get("alive", 0) + 1
            continue
        gone.append(str(batch_id))
    claims = ClaimStore(path, generation=Workspace(path.parent).generation)
    for batch_id in gone:
        with claims.transaction() as conn:
            outcome = _reconcile(conn, scope, stream, peer, batch_id, reason="owner_exited")
        counts[outcome] = counts.get(outcome, 0) + 1
    if wake is not None and (counts.get("released") or counts.get("repaired")):
        wake(stream)
    return counts
