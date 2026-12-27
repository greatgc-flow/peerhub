"""Fenced execution evidence, certainty transitions, terminal settlement, and reconciliation.

A separate invocation marker is written before invocation (TD-11/TD-26; D-OWN-A2/A4).
Recovery promotes unresolved markers to MAY_HAVE_STARTED; proven pre-spawn failure and
control halt resolve them. Certainty only advances, and late evidence can promote
MAY_HAVE_STARTED to STARTED or TERMINAL. RETRY authorizes a new attempt row.
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Generator, Iterable, Mapping, cast

from peerhub.core.connection import SQLITE_BUSY_TIMEOUT_SECONDS, storage_timeout, storage_wait
from peerhub.core.helper_python import helper_python
from peerhub.core.models import Record, iso_timestamp, json_digest
from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS
from peerhub.core.shell import format_shell_command
from peerhub.core.store import RUNS_DB, CasMismatchError
from peerhub.extensions import ask_budgets, bridge_registry, delivery_projections, session_receipts
from peerhub._reply_completeness import (
    BRIDGE_RESPONSE_KEY_PREFIX, has_complete_reply, linked_reply_proof_sql, unresolved_lifecycle_evidence_sql,
    unresolved_reply_lifecycle,
)
from peerhub.extensions.runtime_contract import INCOMPLETE_CODES, REPLY_EVIDENCE_KEYS
from peerhub.extensions.usage_normalization import PROVIDER_USAGE_CONTRACT, scope_attribution, usage_scope
from peerhub.extensions.ask_budgets import ASK_KEY_PREFIX as ASK_KEY_PREFIX
from peerhub.extensions.ask_budgets import is_ask_prompt as is_ask_prompt
from peerhub.extensions.bridge_claims import (
    JOB_EXIT_EVIDENCE_SQL, ClaimScopeError, ClaimStore, ClaimToken, StaleClaimError,
    open_ask_snapshot, read_snapshot, serialize_terminal_result,
)
from peerhub.extensions.bridge_control import BUILTIN_PEER_MARKS, MAY_HAVE_STARTED, NOT_STARTED, STARTED, TERMINAL, BridgeControl
from peerhub.extensions.bridge_errors import (
    IllegalCertaintyTransition, InvalidTerminalResultError, InvocationMarkerError, NoDeliveryError,
    OffsetAckConflictError, ReconcileRejectedError, RecordRejectedError, TerminalConflictError,
)
from peerhub.extensions.delivery_reads import LATEST_INVOCATION, invocation_marker_join, invocation_process_fields
from peerhub.extensions.liveness import PROCESSES_DEAD, TreeVerdict, ask_process_state, claim_wrapper_alive, recorded_job_name, tree_verdict
from peerhub.extensions.process_tree import DeadlineSession
from peerhub.extensions.schema_guard import refuse_future_schema
from peerhub.extensions.win_job import CREATE_BREAKAWAY_FROM_JOB, Job, open_ask_job

_ALLOWED = {
    NOT_STARTED: {NOT_STARTED, MAY_HAVE_STARTED, STARTED},
    MAY_HAVE_STARTED: {MAY_HAVE_STARTED, STARTED, TERMINAL},  # forward edges on late evidence only (D-W3-3)
    STARTED: {STARTED, TERMINAL},
    TERMINAL: {TERMINAL},
}

FOLLOWUP_REQUEST_PREFIX = "followup-"  # the request ID of a queued follow-up batch: followup-<batch_id>
RUN_REQUEST_PREFIX = "run-"  # the request ID of a detached run's prompt: run-<run_id>


def _row_exists(db: Path, table: str, column: str, value: str) -> bool:
    """False when the database, the table or the row is absent. An unreadable database cannot rule the row out."""
    if not db.is_file():
        return False
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
                return False
            return conn.execute(f"SELECT 1 FROM {table} WHERE {column}=?", (value,)).fetchone() is not None
    except (OSError, sqlite3.Error):
        return True


def closed_prompt_advice(db: str | Path, record_id: str) -> str | None:
    """#1325: what to do about a closed prompt that the follow-up queue or a detached run sent, else None.

    The queue and the run keep the work, so its caller must not send it again as a new ask."""
    store = Path(db)
    with closing(sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT stream_id, idempotency_key FROM records WHERE record_id=?", (record_id,)).fetchone()
    if row is None:
        return None
    stream, request = str(row[0]), str(row[1]).removeprefix(ASK_KEY_PREFIX)
    command = ["peerhub", "--db", os.path.abspath(store)]  # its reader must open this store, not the default one
    if request.startswith(FOLLOWUP_REQUEST_PREFIX) and _row_exists(
            store, "followup_batches", "batch_id", request.removeprefix(FOLLOWUP_REQUEST_PREFIX)):
        return ("It was a queued follow-up batch: do not send it as a new ask. The caller that queued it can see its "
                f"entries with {format_shell_command([*command, 'followup', 'list', stream])}. Do not queue text again "
                "while its entry is pending or claimed; cancel a held entry before queuing its text again.")
    if request.startswith(RUN_REQUEST_PREFIX) and _row_exists(
            store.parent / RUNS_DB, "runs", "run_id", request.removeprefix(RUN_REQUEST_PREFIX)):
        return ("It was a detached run's prompt: check the run before submitting that work again. The caller that "
                f"submitted it sees it in {format_shell_command([*command, 'run', 'inbox'])} once it has finished or "
                "is held, until acknowledged (needs PEERHUB_RUN_WORKER=1).")
    return None


@dataclass(frozen=True)
class PersistedRecord:
    """Facts of the Core-persisted Record a delivery is bound to (never the caller's copy)."""
    record_id: str
    position: int


@dataclass(frozen=True)
class _PersistedReconcile:
    record_id: str
    stream_id: str
    author: str


@dataclass
class CycleResult:
    status: str  # idle|delivered|recovered_terminal|denied_empty|not_executed|truncated|incomplete|failed_not_started|uncertain|blocked_uncertain|session_unavailable|fenced|paused|cancelled
    record_id: str | None = None
    delivery_id: str | None = None
    certainty: str | None = None
    response_record_id: str | None = None
    session_generation: int | None = None
    detail: dict[str, Any] = field(default_factory=dict[str, Any])
    session: dict[str, Any] | None = None


_REAPER_POLL_SECONDS = 0.25
# Helper start-up is ~1-2 s idle and measured up to ~7 s with two dozen parallel starts on a busy host (#1241). Past this bound the
# ask still fails closed.
_REAPER_READY_SECONDS = 30.0
_REAPER_KILL_SECONDS = 10.0  # reaping the killed helper is independent of how long start-up was allowed
_REAPER_RECOVERY_SECONDS = 60.0
_ZERO_POLL_SECONDS = 5.0


@dataclass(frozen=True)
class DeadlineLaunch:
    pid: int
    created: float | None
    identity: str | None
    job: str | None
    deadline: float
    limit: float

    @classmethod
    def read(cls, raw: str | None) -> DeadlineLaunch | None:
        try:
            decoded: object = json.loads(raw) if raw else None
        except ValueError:
            return None
        if not isinstance(decoded, dict):
            return None
        data = cast(dict[str, object], decoded)
        pid, born = data.get("provider_pid"), data.get("provider_created")
        identity, job = data.get("provider_identity"), data.get("provider_job")
        deadline, limit = data.get("deadline_monotonic"), data.get("limit_seconds")
        if (not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid < 2**32
                or not isinstance(deadline, (float, int)) or isinstance(deadline, bool) or not math.isfinite(deadline) or deadline <= 0
                or not isinstance(limit, (float, int)) or isinstance(limit, bool) or not math.isfinite(limit) or limit <= 0):
            return None
        return cls(pid, born if isinstance(born, (int, float)) and not isinstance(born, bool) else None,
                   identity if isinstance(identity, str) and re.fullmatch(r"linux:[0-9a-f-]{36}:[0-9]+", identity) else None,
                   job if isinstance(job, str) else None, deadline, limit)

    @contextmanager
    def tree(self) -> Generator[DeadlineSession | Job | None]:
        if self.job is None and sys.platform != "win32":
            yield DeadlineSession(self.pid, self.created, self.identity)
            return
        if self.job is None:
            raise ValueError("missing ask Job Object name")
        job = open_ask_job(self.job)
        if job is None:
            yield None
        else:
            with closing(job):
                yield job

    @property
    def reaper_exit_by(self) -> float:
        """Monotonic time by which this launch's reaper leaves its loop (display only; `run_ask_reaper` keeps its own test)."""
        return self.deadline + _REAPER_RECOVERY_SECONDS

    def wrapper_alive(self, caller_detail: object) -> bool | None:
        return claim_wrapper_alive(caller_detail, reused_is_gone=True, require_creation=self.job is not None)

    def verdict(self, tree: Job | DeadlineSession | None) -> TreeVerdict:
        return tree_verdict(None if tree is None else tree.active)

    def observe(self) -> TreeVerdict:
        try:
            with self.tree() as tree:
                return self.verdict(tree)
        except (OSError, ValueError):
            return "unknown"

    def hold_reason(self, caller_detail: object) -> str:
        wrapper = self.wrapper_alive(caller_detail)
        if wrapper is not False:
            return "tree_active" if wrapper is True else "wrapper_unverified"
        return {"active": "tree_active", "empty": "tree_exit_observed", "unknown": "job_unobservable"}[self.observe()]


def reservation_fence(row: sqlite3.Row) -> tuple[Any, ...]:
    return tuple(row[key] for key in ("workspace_generation", "stream_id", "peer_id", "delivery_id", "invocation_no",
                                     "generation", "owner_id", "marker_seq", "launch_detail", "caller_detail"))


class DeadlineWitnesses(ExitStack):
    def __init__(self, borrowed: tuple[DeadlineLaunch, DeadlineSession | Job] | None = None) -> None:
        super().__init__()
        self.borrowed = borrowed
        self.handles: dict[tuple[Any, ...], DeadlineSession | Job | None] = {}

    def tree(self, fence: tuple[Any, ...], launch: DeadlineLaunch) -> DeadlineSession | Job | None:
        if fence not in self.handles:
            try:
                if self.borrowed is not None:
                    original, tree = self.borrowed
                    self.handles[fence] = tree if launch == original else None
                else:
                    self.handles[fence] = self.enter_context(launch.tree())
            except (OSError, ValueError):
                self.handles[fence] = None
        return self.handles[fence]


def arm_ask_reaper(db_path: str, token: ClaimToken, delivery: str, invocation: int, process: dict[str, Any],
                   caller: dict[str, Any]) -> None:
    """Require the detached observer to verify the reserved tree before opening the launch gate."""
    identity = {key: caller.get(key) for key in ("v", "host", "ns", "ask_pid", "ask_created", "ask_identity")}
    # #1131: both spawn paths below run this argv, which never imports from the caller's cwd or PYTHONPATH.
    command = helper_python("from peerhub.extensions.bridge_ledger import run_ask_reaper; run_ask_reaper()",
                            str(Path(db_path).resolve()), token.workspace_generation, token.stream_id, token.peer_id,
                            delivery, str(invocation), json.dumps(process), json.dumps(identity))
    flags = (CREATE_BREAKAWAY_FROM_JOB | subprocess.DETACHED_PROCESS) if sys.platform == "win32" else 0
    try:
        worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=flags, start_new_session=sys.platform != "win32")
    except OSError as exc:
        if not flags or getattr(exc, "winerror", None) != 5:  # enclosing job disallows breakaway
            raise
        worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.DETACHED_PROCESS)
    assert worker.stdout is not None
    pipe = worker.stdout
    output: queue.Queue[bytes] = queue.Queue()

    def read_ready() -> None:
        with pipe:
            try:
                output.put(pipe.readline(16))
            except OSError:
                output.put(b"")

    reader = threading.Thread(target=read_ready, daemon=True)
    try:
        reader.start()
        try:
            if output.get(timeout=_REAPER_READY_SECONDS) != b"ready\n":
                raise OSError("orphan deadline reaper could not verify the launch")
        except queue.Empty as exc:
            raise OSError("orphan deadline reaper did not become ready") from exc
    except BaseException:
        worker.kill()
        worker.wait(timeout=_REAPER_KILL_SECONDS)
        if reader.ident is None:
            pipe.close()
        raise
    threading.Thread(target=worker.wait, daemon=True).start()


def run_ask_reaper() -> None:
    db, generation, stream, peer, delivery, invocation, raw_launch, caller = sys.argv[1:]
    launch = DeadlineLaunch.read(raw_launch)
    if launch is None:
        return
    binding = (generation, stream, peer, delivery, int(invocation))
    with launch.tree() as tree:
        if tree is None or not tree.active() or claim_wrapper_alive(caller) is not True:
            return
        sys.stdout.buffer.write(b"ready\n")
        sys.stdout.buffer.flush()
        sys.stdout.close()
        while time.monotonic() <= launch.deadline + _REAPER_RECOVERY_SECONDS:
            alive = launch.wrapper_alive(caller)
            if alive is None:
                break
            verdict = launch.verdict(tree)
            try:
                if not alive and (verdict != "active" or time.monotonic() >= launch.deadline):
                    if reap_dead_asks(db, _binding=binding, _witness=(launch, tree)):
                        break
                if verdict == "empty" and BridgeLedger.reaper_settlement_committed(Path(db), binding):
                    break
            except (OSError, sqlite3.OperationalError):
                pass  # Retry while the witness still holds the job open.
            time.sleep(_REAPER_POLL_SECONDS)


def reap_dead_asks(db_path: str | Path, *, _binding: tuple[str, str, str, str, int] | None = None,
                  _witness: tuple[DeadlineLaunch, DeadlineSession | Job] | None = None) -> int:
    """Release abandoned asks in an existing workspace, without initializing a store."""
    with DeadlineWitnesses(_witness) as witnesses:
        released, pending = _reap_dead_asks(db_path, _binding, witnesses)
        if not pending:
            return released
        # Commit intent, then signal under a separate write fence on the retained handle.
        end = time.monotonic() + _ZERO_POLL_SECONDS
        count, pending = _reap_dead_asks(db_path, _binding, witnesses, pending)
        released += count
        for poll in range(int(_ZERO_POLL_SECONDS / _REAPER_POLL_SECONDS) + 1):
            if not pending:
                break
            if poll:
                time.sleep(min(_REAPER_POLL_SECONDS, max(0, end - time.monotonic())))
            count, pending = _reap_dead_asks(db_path, _binding, witnesses, pending, observe_only=True)
            released += count
            if time.monotonic() >= end:
                break
        return released


def settle_empty_ask(db: Path, row: sqlite3.Row) -> None:
    """Commit an observed empty reservation without enforcing its deadline."""
    binding = (row["workspace_generation"], row["stream_id"], row["peer_id"], row["delivery_id"], row["invocation_no"])
    with DeadlineWitnesses() as witnesses:
        _reap_dead_asks(db, binding, witnesses, {reservation_fence(row)}, observe_only=True)


def _reap_dead_asks(db_path: str | Path, binding: tuple[str, str, str, str, int] | None, witnesses: DeadlineWitnesses,
                   pending: set[tuple[Any, ...]] | None = None, *, observe_only: bool = False) -> tuple[int, set[tuple[Any, ...]]]:
    db = Path(db_path).resolve()
    generation = db.parent / "workspace.generation"
    if not db.is_file() or not generation.is_file():
        return 0, set()
    refuse_future_schema(db)
    workspace_generation = generation.read_text(encoding="utf-8")
    if binding is not None and binding[0] != workspace_generation:
        return 0, set()
    now = time.time()
    with read_snapshot(db) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"bridge_claims", "bridge_deliveries", "bridge_evidence", "bridge_invocations",
                "bridge_invocation_resolutions", "bridge_monitor_delivery_scope", "bridge_sessions",
                "bridge_session_history", "bridge_session_events"} <= tables:
            return 0, set()
        scope = binding[1:3] if binding is not None else None
        rows = BridgeLedger.claim_activity(conn, workspace_generation, now, include_expired=True, scope=scope).fetchall()
    if binding is not None:
        rows = [row for row in rows if (row["delivery_id"], row["invocation_no"]) == binding[3:]]
    deadlines = BridgeLedger.orphan_deadlines(rows)
    if pending is not None:
        deadlines = [(row, launch) for row, launch in deadlines if reservation_fence(row) in pending]
    active: set[tuple[Any, ...]] = set()
    if observe_only:
        observed = [(row, launch, launch.verdict(witnesses.tree(reservation_fence(row), launch))) for row, launch in deadlines]
        deadlines = [(row, launch) for row, launch, verdict in observed if verdict == "empty"]
        active = {reservation_fence(row) for row, _, verdict in observed if verdict == "active"}
    candidates = BridgeLedger.dead_ask_candidates(rows, now) if pending is None and not observe_only else []
    if not candidates and not deadlines:
        return 0, active
    with storage_wait(), closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True,
                                               timeout=storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS))) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        if generation.read_text(encoding="utf-8") != workspace_generation:
            return 0, set()
        released = BridgeLedger.release_dead_asks(conn, workspace_generation, now, candidates)
        completed, waiting = BridgeLedger.sweep_deadlines(conn, workspace_generation, now, deadlines, witnesses,
                                                        signal=pending is not None and not observe_only, observe_only=observe_only)
        return released + completed, active | waiting


InvocationReservation = Callable[[sqlite3.Connection, int, str], bool]
"""Reservation seam called as (conn, invocation_id, delivery_id) inside the invocation-marker transaction.

invocation_id is the marker's ``bridge_invocations`` rowid, the bridge-wide invocation ID that queue and run
projections store. The callback may write its projection on ``conn`` (same commit) but never commits it. False
refuses: the marker rolls back and no provider starts."""


class InvocationReservationRefused(InvocationMarkerError):
    """The reservation callback refused the invocation; no marker was kept and no provider started."""


TURN_LINEAGE = "turn_lineage"


@dataclass(frozen=True)
class Turn:
    """One stream turn: the prompt record of a delivery, clean when its terminal reply is verified."""
    record_id: str
    delivery_id: str
    seq: int
    clean: bool


def _turns(conn: sqlite3.Connection, where: str, args: tuple[Any, ...]) -> Turn | None:
    if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN "
                    "('records','bridge_deliveries','bridge_evidence','bridge_invocations')").fetchone()[0] != 4:
        return None
    proof = linked_reply_proof_sql("d", "r")
    row = conn.execute(
        "SELECT d.record_id, d.delivery_id, d.seq, "
        f"(d.acked=1 AND d.certainty='TERMINAL' AND {proof}='complete') FROM bridge_deliveries d "
        f"LEFT JOIN records r ON r.record_id=d.response_record_id WHERE {where} ORDER BY d.seq DESC LIMIT 1", args).fetchone()
    return None if row is None else Turn(str(row[0]), str(row[1]), int(row[2]), bool(row[3]))


def latest_turn(conn: sqlite3.Connection, stream_id: str, peer_id: str, *, exclude_record: str | None = None) -> Turn | None:
    """The newest delivery on (stream, peer), optionally ignoring one record's own attempts.

    A prompt closed because it never started (#1308) was never a turn."""
    return _turns(conn, "d.stream_id=? AND d.peer_id=? AND d.record_id IS NOT ? AND NOT EXISTS (SELECT 1 FROM "
                  "bridge_evidence s WHERE s.delivery_id=d.delivery_id AND s.kind='request_superseded')",
                  (stream_id, peer_id, exclude_record))


def record_turn(conn: sqlite3.Connection, stream_id: str, peer_id: str, record_id: str) -> Turn | None:
    """The newest delivery of one prompt record on (stream, peer)."""
    return _turns(conn, "d.stream_id=? AND d.peer_id=? AND d.record_id=?", (stream_id, peer_id, record_id))


def delivery_turn(conn: sqlite3.Connection, delivery_id: str) -> Turn | None:
    return _turns(conn, "d.delivery_id=?", (delivery_id,))


def invocation_turn(conn: sqlite3.Connection, invocation_id: int) -> Turn | None:
    """The delivery whose newest invocation is this bridge invocation ID; an older retried marker never matches."""
    return _turns(conn, "d.delivery_id=(SELECT i.delivery_id FROM bridge_invocations i WHERE i.rowid=? AND i.invocation_no="
                  "(SELECT MAX(n.invocation_no) FROM bridge_invocations n WHERE n.delivery_id=i.delivery_id))",
                  (invocation_id,))


def delivery_request_key(conn: sqlite3.Connection, delivery_id: str) -> str | None:
    """The idempotency key of the prompt record a delivery carries; a reservation checks it is its own request."""
    row = conn.execute("SELECT r.idempotency_key FROM bridge_deliveries d JOIN records r ON r.record_id=d.record_id "
                       "WHERE d.delivery_id=?", (delivery_id,)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def earlier_pending_record(conn: sqlite3.Connection, stream_id: str, peer_id: str, *, own_key: str | None = None) -> str | None:
    """A record the bridge would deliver to the peer before a new prompt, or None.

    That is an unacknowledged delivery, or a record from another author after the peer's offset that is not a
    control and has no acknowledged delivery. Conservative: an unknown record kind counts. When the caller's own
    request (``own_key``) is already stored, only records positioned before it count, so that prompt can continue."""
    own = None if own_key is None else conn.execute(
        "SELECT position FROM records WHERE stream_id=? AND idempotency_key=?", (stream_id, own_key)).fetchone()
    before = (1 << 63) - 1 if own is None else int(own[0])
    row = conn.execute("SELECT d.acked, r.position, d.record_id FROM bridge_deliveries d JOIN records r "
                       "ON r.record_id=d.record_id WHERE d.stream_id=? AND d.peer_id=? ORDER BY d.seq DESC LIMIT 1",
                       (stream_id, peer_id)).fetchone()
    if row is not None and not row[0] and int(row[1]) < before:
        return str(row[2])
    offset = conn.execute("SELECT read_through_position FROM offsets WHERE stream_id=? AND peer_id=?",
                          (stream_id, peer_id)).fetchone()
    row = conn.execute("SELECT r.record_id FROM records r WHERE r.stream_id=? AND r.position>? AND r.position<? "
                       "AND r.author_peer_id<>? AND r.kind NOT LIKE 'control.%' AND NOT EXISTS (SELECT 1 FROM "
                       "bridge_deliveries d WHERE d.record_id=r.record_id AND d.peer_id=? AND d.acked=1) "
                       "ORDER BY r.position LIMIT 1",
                       (stream_id, offset[0] if offset is not None else 0, before, peer_id, peer_id)).fetchone()
    return None if row is None else str(row[0])


def request_invocation(conn: sqlite3.Connection, stream_id: str, key: str) -> tuple[int, str] | None:
    """The newest invocation (ID, delivery) of the stream's prompt stored under this request key, whoever ran it."""
    row = conn.execute("SELECT i.rowid, d.delivery_id FROM records r JOIN bridge_deliveries d ON d.record_id=r.record_id "
                       "AND d.stream_id=r.stream_id JOIN bridge_invocations i ON i.delivery_id=d.delivery_id "
                       "WHERE r.stream_id=? AND r.idempotency_key=? ORDER BY d.seq DESC, i.invocation_no DESC LIMIT 1",
                       (stream_id, key)).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


def request_superseded(conn: sqlite3.Connection, stream_id: str, key: str) -> bool:
    """Whether a later ask closed the never-started prompt stored under this request key (#1308)."""
    return conn.execute("SELECT 1 FROM records r JOIN bridge_deliveries d ON d.record_id=r.record_id "
                        "JOIN bridge_evidence e USING(delivery_id) WHERE r.stream_id=? AND r.idempotency_key=? "
                        "AND e.kind='request_superseded'", (stream_id, key)).fetchone() is not None


def turn_lineage(conn: sqlite3.Connection, stream_id: str, peer_id: str, record_id: str) -> dict[str, Any] | None:
    """The recorded expected-predecessor relation of a clean turn, or None when none was recorded."""
    row = conn.execute("SELECT detail FROM bridge_evidence WHERE stream_id=? AND peer_id=? AND kind=? "
                       "AND json_extract(detail,'$.turn')=? ORDER BY seq LIMIT 1",
                       (stream_id, peer_id, TURN_LINEAGE, record_id)).fetchone()
    return None if row is None else cast(dict[str, Any], json.loads(row[0]))


def record_turn_lineage(conn: sqlite3.Connection, stream_id: str, peer_id: str, turn: Turn, predecessor: str | None, *,
                        workspace_generation: str, binding: str | None) -> bool:
    """Append the turn's expected predecessor once, only for a verified clean terminal turn (stream-level evidence)."""
    if not turn.clean:
        return False
    if turn_lineage(conn, stream_id, peer_id, turn.record_id) is None:
        detail = dict(turn=turn.record_id, delivery=turn.delivery_id, seq=turn.seq, predecessor=predecessor,
                      workspace_generation=workspace_generation, binding=binding)
        conn.execute("INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) "
                     "VALUES (NULL,?,?,?,NULL,?)", (stream_id, peer_id, TURN_LINEAGE, json.dumps(detail, sort_keys=True)))
    return True


class BridgeLedger(BridgeControl):
    """Durable delivery facts and their fenced writes."""

    ack_retries: int
    caller: dict[str, Any] | None
    # Runs inside the invocation-marker transaction before any provider start; see InvocationReservation.
    invocation_reservation: InvocationReservation | None = None

    # ------------------------------------------------------------------ ledger primitives

    @staticmethod
    def operator_closed(row: sqlite3.Row | Mapping[str, Any]) -> bool:
        return bool(row["acked"] and row["certainty"] != TERMINAL and row["result_json"]
                    and json.loads(row["result_json"]).get("reason") == "operator_closed")

    @staticmethod
    def _evidence(conn: sqlite3.Connection, stream_id: str, peer_id: str, kind: str, delivery_id: str | None = None,
                  certainty: str | None = None, **detail: Any) -> None:
        conn.execute("INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) VALUES (?,?,?,?,?,?)",
                     (delivery_id, stream_id, peer_id, kind, certainty, json.dumps(detail, sort_keys=True, default=str)))

    @staticmethod
    def _check_scope(row: sqlite3.Row | Mapping[str, Any], token: ClaimToken) -> None:
        if (row["stream_id"], row["peer_id"]) != (token.stream_id, token.peer_id):
            raise ClaimScopeError(f"claim for ({token.peer_id}, {token.stream_id}) cannot mutate delivery {row['delivery_id']}")

    def _transition_in(self, conn: sqlite3.Connection, delivery_id: str, to: str, kind: str, *,
                       token: ClaimToken | None = None, **detail: Any) -> None:
        self._transition_at(conn, delivery_id, to, kind, self.claims.now(), token=token, **detail)

    @classmethod
    def _transition_at(cls, conn: sqlite3.Connection, delivery_id: str, to: str, kind: str, observed_at: float, *,
                       token: ClaimToken | None = None, **detail: Any) -> None:
        row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
        if row is None:
            raise NoDeliveryError(delivery_id)
        if token is not None:
            cls._check_scope(row, token)  # BEFORE any mutation
        old_certainty = str(row["certainty"])
        if cls.operator_closed(row):
            raise IllegalCertaintyTransition("operator-closed delivery cannot change execution certainty")
        if to == old_certainty == TERMINAL and kind == "terminal":
            return  # The committed terminal receipt already accounts for this transition.
        if row["acked"] or (row["result_json"] is not None and row["terminal_at"] is None):
            raise IllegalCertaintyTransition("settled delivery cannot change execution certainty")
        if to not in _ALLOWED.get(old_certainty, set()):
            raise IllegalCertaintyTransition(f"{row['certainty']} -> {to} is forbidden (TD-11/TD-26)")
        if to != row["certainty"]:
            conn.execute("UPDATE bridge_deliveries SET certainty=? WHERE delivery_id=?", (to, delivery_id))
        if to == TERMINAL and kind == "terminal" and old_certainty != to:
            detail["peerhub_timing"] = session_receipts.terminal_timing(conn, row)
        cls._evidence(conn, row["stream_id"], row["peer_id"], kind, delivery_id, to, **detail)
        current_row = row
        if old_certainty != to or (to == TERMINAL and kind == "terminal"):
            current_row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
            assert current_row is not None
        if old_certainty != to:
            delivery_projections.record_delivery_transition(conn, current_row, old_certainty, to, observed_at=observed_at)
        if to == TERMINAL and kind == "terminal" and old_certainty != to:
            delivery_projections.record_latency(conn, current_row, observed_at, detail["peerhub_timing"])
        if to == STARTED:
            session_receipts.call(conn, row, observed_at)
        if to == MAY_HAVE_STARTED:
            mapping = bridge_registry.generation(conn, row["stream_id"], row["peer_id"], row["session_generation"])
            won = conn.execute("UPDATE bridge_session_history SET state='LOST', vendor_session_id=NULL WHERE stream_id=? AND peer_id=? "
                               "AND session_generation=? AND external_session_id=? AND state NOT IN ('LOST','TOMBSTONED') "
                               f"AND (vendor_session_id IS NOT NULL OR runtime_kind IN ({BUILTIN_PEER_MARKS}))",
                               (row["stream_id"], row["peer_id"], row["session_generation"], row["external_session_id"],
                                *BUILTIN_PEER_KINDS)).rowcount
            if won:
                bridge_registry.repair(conn, row["stream_id"], row["peer_id"], observed_at)
                assert mapping is not None
                conn.execute("INSERT INTO bridge_session_events(stream_id,peer_id,event,from_state,to_state,generation,detail) VALUES (?,?,'session_lost',?,'LOST',?,?)",
                             (row["stream_id"], row["peer_id"], mapping["state"], row["session_generation"], session_receipts.dumps({"reason": "tainted"})))
                cls._evidence(conn, row["stream_id"], row["peer_id"], "session_tainted", delivery_id, to,
                               reason="tainted", session_generation=row["session_generation"])

    def transition(self, token: ClaimToken, delivery_id: str, to: str, kind: str = "transition", **detail: Any) -> None:
        """Fenced certainty transition; forbidden transitions raise IllegalCertaintyTransition with no write."""
        with self.claims.fenced(token) as conn:
            self._transition_in(conn, delivery_id, to, kind, token=token, **detail)

    def _mark_invocation(self, token: ClaimToken, delivery_id: str, **detail: Any) -> int:
        """D-OWN-A4: durable invocation marker BEFORE the runtime can act. Certainty stays NOT_STARTED while it is pending;
        an unresolved marker blocks replay and recovery promotes it to MAY_HAVE_STARTED."""
        with self.claims.fenced(token) as conn:
            row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
            if row is None:
                raise NoDeliveryError(delivery_id)
            self._check_scope(row, token)
            if self.operator_closed(row) or row["certainty"] != NOT_STARTED or self.open_invocation(conn, delivery_id) is not None:
                raise InvocationMarkerError(f"cannot mark an invocation for a {row['certainty']} delivery or one with an unresolved marker")
            n = conn.execute("SELECT COALESCE(MAX(invocation_no),0)+1 FROM bridge_invocations WHERE delivery_id=?", (delivery_id,)).fetchone()[0]
            marker = conn.execute("INSERT INTO bridge_invocations (delivery_id, invocation_no, stream_id, peer_id, claim_generation, "
                         "external_session_id, session_generation) VALUES (?,?,?,?,?,?,?)",
                         (delivery_id, n, token.stream_id, token.peer_id, token.generation, detail.get("external_session_id"),
                          detail.get("session_generation")))
            # #374: durable before the provider can start; once per delivery and process. Another ask process may run a later
            # invocation of the same NOT_STARTED delivery (begin_attempt reuses it), so a new identity gets its own row.
            if self.caller is not None and self._caller_changed(conn, delivery_id):
                conn.execute("INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) VALUES (?,?,?,?,?,?)",
                             (delivery_id, token.stream_id, token.peer_id, "caller", NOT_STARTED,
                              json.dumps(self.caller, sort_keys=True, default=str)))
            self._evidence(conn, token.stream_id, token.peer_id, "about_to_invoke", delivery_id, NOT_STARTED,
                           invocation_no=n, claim_generation=token.generation, caller=self.caller,
                           quota_invoked_at=self.claims.now(), **detail)
            reserve = self.invocation_reservation
            if reserve is not None and not reserve(conn, cast(int, marker.lastrowid), delivery_id):
                raise InvocationReservationRefused(f"invocation reservation refused for delivery {delivery_id}")
            return n

    _CALLER_IDENTITY = ("host", "ns", "ask_pid", "ask_created")

    def _caller_changed(self, conn: sqlite3.Connection, delivery_id: str) -> bool:
        """True when the delivery has no caller row yet or its newest one names another process (or no readable identity). An unknown
        (None) identity value on either side never establishes continuity: two unreadable identities are not one process."""
        assert self.caller is not None
        row = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='caller' ORDER BY seq DESC LIMIT 1",
                           (delivery_id,)).fetchone()
        if row is None:
            return True
        try:
            newest: Any = json.loads(row[0])
        except (ValueError, TypeError):
            return True
        if not isinstance(newest, dict):
            return True
        newest = cast("dict[str, Any]", newest)
        keys = self._CALLER_IDENTITY
        if newest.get("ask_identity") is not None or self.caller.get("ask_identity") is not None:
            keys = ("host", "ns", "ask_pid", "ask_identity")
        if any(newest.get(key) is None or self.caller.get(key) is None for key in keys):
            return True
        return any(newest[key] != self.caller[key] for key in keys)

    @staticmethod
    def open_invocation(conn: sqlite3.Connection, delivery_id: str) -> int | None:
        """Read the latest unresolved invocation marker in the caller's snapshot."""
        r = conn.execute("SELECT i.invocation_no FROM bridge_invocations i WHERE i.delivery_id=? AND NOT EXISTS ("
                         "SELECT 1 FROM bridge_invocation_resolutions r WHERE r.delivery_id=i.delivery_id AND r.invocation_no=i.invocation_no) "
                         "ORDER BY i.invocation_no DESC LIMIT 1", (delivery_id,)).fetchone()
        return None if r is None else r[0]

    def _resolve_invocation(self, token: ClaimToken, delivery_id: str, reason: str, error: str, kind: str, *,
                            usage: dict[str, Any] | None = None, extra: Mapping[str, Any] | None = None) -> None:
        """A fenced, PROVEN pre-spawn failure or a control halt before the invoke resolves the marker. Certainty is never touched."""
        with self.claims.fenced(token) as conn:
            row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
            if row is None:
                raise NoDeliveryError(delivery_id)
            self._check_scope(row, token)
            n = self.open_invocation(conn, delivery_id)
            if row["certainty"] != NOT_STARTED or n is None or row["execution_id"] is not None:
                raise InvocationMarkerError(f"no unresolved invocation marker to resolve on a {row['certainty']} delivery")
            self._evidence(conn, row["stream_id"], row["peer_id"], kind, delivery_id, NOT_STARTED, error=error,
                           invocation_no=n, **({"usage": usage} if usage is not None else {}),
                           **{k: v for k, v in (extra or {}).items() if k in {"reason", "partial_causes", "at"}})
            conn.execute("INSERT INTO bridge_invocation_resolutions (delivery_id, invocation_no, reason, claim_generation) VALUES (?,?,?,?)",
                         (delivery_id, n, reason, token.generation))
        self._fire("bridge.after_invocation_resolved")

    def _promote_unresolved(self, token: ClaimToken) -> None:
        """Recovery: an unresolved marker means the runtime may have been invoked -> durable MAY_HAVE_STARTED with evidence."""
        q = ("SELECT d.delivery_id, i.invocation_no FROM bridge_deliveries d JOIN bridge_invocations i ON i.delivery_id=d.delivery_id "
             "WHERE d.stream_id=? AND d.peer_id=? AND d.certainty=? AND d.acked=0 "
             "AND d.result_json IS NULL AND d.result_digest IS NULL AND NOT EXISTS (SELECT 1 FROM bridge_invocation_resolutions r "
             "WHERE r.delivery_id=i.delivery_id AND r.invocation_no=i.invocation_no)")
        args = (token.stream_id, token.peer_id, NOT_STARTED)
        with self.claims.snapshot() as conn:
            if not conn.execute(q, args).fetchall():
                return  # nothing dangling: a read-only (possibly stale) cycle writes nothing
        with self.claims.fenced(token) as conn:
            for did, n in conn.execute(q, args).fetchall():
                self._promote_invocation(conn, did, n, token.generation, self.claims.now(), token=token)

    @classmethod
    def _promote_invocation(cls, conn: sqlite3.Connection, did: str, invocation_no: int, generation: int,
                            now: float, *, token: ClaimToken | None = None) -> None:
        cls._transition_at(conn, did, MAY_HAVE_STARTED, "invocation_unresolved_recovered", now,
                           token=token, invocation_no=invocation_no)
        conn.execute("INSERT INTO bridge_invocation_resolutions (delivery_id, invocation_no, reason, claim_generation) VALUES (?,?,?,?)",
                     (did, invocation_no, "promoted_may_have_started", generation))

    @staticmethod
    def claim_activity(conn: sqlite3.Connection, workspace_generation: str, now: float,
                        *, include_expired: bool = False, scope: tuple[str, str] | None = None) -> sqlite3.Cursor:
        has_callers = conn.execute("SELECT 1 FROM sqlite_master WHERE name='bridge_claim_callers'").fetchone() is not None
        claim_join = ("LEFT JOIN bridge_claim_callers a ON a.stream_id=c.stream_id AND a.peer_id=c.peer_id "
                      "AND a.claim_generation=c.generation " if has_callers else "")
        claim_detail = "a.detail" if has_callers else "NULL"
        expiry = "c.expires_at>?"
        if include_expired:
            expiry += " OR (i.claim_generation=c.generation AND d.acked=0 AND d.result_json IS NULL AND d.certainty!='TERMINAL')"
        scope_filter = "" if scope is None else " AND c.stream_id=? AND c.peer_id=?"
        return conn.execute(
            "SELECT c.stream_id,c.peer_id,c.workspace_generation,c.generation,c.owner_id,c.expires_at,c.lease_sec,"
            "d.delivery_id,d.certainty,i.invocation_no,"
            "i.claim_generation AS invocation_generation,r.reason AS resolution,"
            "d.claim_generation AS delivery_generation,d.acked,d.result_json IS NULL AS no_result,"
            f"{claim_detail} AS claim_detail,m.seq AS marker_seq,last.seq AS last_seq,last.kind AS last_kind,"
            "EXISTS (SELECT 1 FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id AND e.seq>m.seq "
            f"AND {JOB_EXIT_EVIDENCE_SQL}) AS job_exit,"
            + invocation_process_fields("d.delivery_id")
            + ", (SELECT e.detail FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id "
            "AND e.kind='launch_reserved' AND e.seq>m.seq "
            "AND json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.invocation_no')=i.invocation_no "
            "ORDER BY e.seq DESC LIMIT 1) AS launch_detail, "
            "(SELECT e.kind FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id "
            "AND e.kind IN ('orphan_timeout_requested','orphan_timeout_signalled') AND e.seq>m.seq "
            "AND json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.invocation_no')=i.invocation_no "
            "ORDER BY e.seq DESC LIMIT 1) AS orphan_timeout "
            "FROM bridge_claims c "
            + claim_join
            + "LEFT JOIN bridge_deliveries d ON d.delivery_id=(SELECT delivery_id FROM bridge_deliveries "
            "WHERE stream_id=c.stream_id AND peer_id=c.peer_id ORDER BY seq DESC LIMIT 1) "
            + LATEST_INVOCATION
            + "LEFT JOIN bridge_invocation_resolutions r ON r.delivery_id=i.delivery_id AND r.invocation_no=i.invocation_no "
            + invocation_marker_join("d.delivery_id")
            + "LEFT JOIN bridge_evidence last ON last.seq=(SELECT e.seq FROM bridge_evidence e "
            "WHERE e.delivery_id=d.delivery_id AND (e.kind IN "
            "('about_to_invoke','launch_reserved','started','prespawn_failure','control_halt','no_terminal',"
            "'start_uncertain','processes_dead','refusal_detected','orphan_hold_overridden','cancelled_before_invoke') OR "
            "(e.kind='runtime_timeout' AND json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.orphan_deadline')=1)) "
            "ORDER BY e.seq DESC LIMIT 1) "
            f"WHERE c.workspace_generation=?{scope_filter} AND ({expiry})",
            (workspace_generation, *(scope or ()), now))

    @staticmethod
    def _current_invocation(row: sqlite3.Row) -> bool:
        resolved = row["last_kind"] in ("processes_dead", "runtime_timeout")
        if recorded_job_name(row["launch_detail"]) is not None or recorded_job_name(row["provider_detail"]) is not None:
            resolved = bool(row["job_exit"])
        return (row["acked"] == 0 and bool(row["no_result"]) and row["certainty"] != TERMINAL
                and row["invocation_generation"] == row["generation"]
                and row["resolution"] not in ("prespawn_failure", "control_halt")
                and row["last_kind"] not in ("refusal_detected", "orphan_hold_overridden", "cancelled_before_invoke")
                and not resolved)

    @classmethod
    def reaper_settlement_committed(cls, db: Path, binding: tuple[str, str, str, str, int]) -> bool:
        generation, stream, peer, delivery, invocation = binding
        if (db.resolve().parent / "workspace.generation").read_text(encoding="utf-8") != generation:
            return False
        # The observer can run while the caller verifies the stopped tree's workspace.
        with closing(open_ask_snapshot(db.resolve())) as conn:
            # Observe settled deliveries after lease expiry as well.
            row = cls.claim_activity(conn, generation, -math.inf, scope=(stream, peer)).fetchone()
            return (row is not None and (row["delivery_id"], row["invocation_no"]) == (delivery, invocation)
                    and row["invocation_generation"] == row["generation"] and not cls._current_invocation(row))

    @classmethod
    def _activity_source(cls, row: sqlite3.Row) -> str | None:
        if cls._current_invocation(row):
            return "invocation"
        if row["claim_detail"] is not None:
            return "claim"
        if (row["delivery_generation"] == row["generation"] and row["acked"] == 0
                and row["certainty"] in (NOT_STARTED, STARTED)
                and row["last_kind"] not in ("processes_dead", "refusal_detected", "runtime_timeout", "orphan_hold_overridden")):
            return "invocation"  # legacy lease-active delivery
        return None

    @classmethod
    def launch_check(cls, claims: ClaimStore) -> Callable[[sqlite3.Connection, str, float], bool]:
        """Build the gate's reservation check from probes made outside its transaction."""
        with claims.snapshot() as conn:
            rows = cls.claim_activity(conn, claims.workspace_generation(), claims.now()).fetchall()
        inactive = cls.inactive_claims(rows)
        return lambda conn, generation, now: cls.has_active_asks(conn, generation, now, inactive)

    @classmethod
    def inactive_claims(cls, rows: Iterable[sqlite3.Row]) -> set[tuple[Any, ...]]:
        inactive: set[tuple[Any, ...]] = set()
        for row in rows:
            source = cls._activity_source(row)
            if ((source == "invocation" and DeadlineLaunch.read(row["launch_detail"]) is None
                 and recorded_job_name(row["launch_detail"]) is None
                 and recorded_job_name(row["provider_detail"]) is None
                 and ask_process_state(row["caller_detail"], row["provider_detail"], require_parent_exit=False) == PROCESSES_DEAD)
                    or (source == "claim" and claim_wrapper_alive(row["claim_detail"]) is False)):
                inactive.add(tuple(row))
        return inactive

    @classmethod
    def has_active_asks(cls, conn: sqlite3.Connection, workspace_generation: str, now: float,
                        inactive: set[tuple[Any, ...]]) -> bool:
        """Use revalidated evidence while reserving a launch. Changed claims count as active."""
        return any(cls._activity_source(row) is not None and tuple(row) not in inactive
                   for row in cls.claim_activity(conn, workspace_generation, now))

    @classmethod
    def dead_ask_candidates(cls, rows: Iterable[sqlite3.Row], now: float) -> list[sqlite3.Row]:
        """Find dead processes for claims read outside the writer transaction."""
        dead: list[sqlite3.Row] = []
        for row in rows:
            if cls._current_invocation(row):
                if (DeadlineLaunch.read(row["launch_detail"]) is None and cls._can_reap_invocation(row, now)
                        and recorded_job_name(row["launch_detail"]) is None
                        and recorded_job_name(row["provider_detail"]) is None
                        and ask_process_state(row["caller_detail"], row["provider_detail"], require_parent_exit=False) == PROCESSES_DEAD):
                    dead.append(row)
            elif row["expires_at"] > now and claim_wrapper_alive(row["claim_detail"]) is False:
                dead.append(row)
        return dead

    @staticmethod
    def _can_reap_invocation(row: sqlite3.Row, now: float) -> bool:
        return row["expires_at"] > now or row["last_kind"] in ("about_to_invoke", "launch_reserved", "started")

    @classmethod
    def reserved_job(cls, row: sqlite3.Row) -> DeadlineLaunch | None:
        launch = DeadlineLaunch.read(row["launch_detail"])
        return launch if launch is not None and launch.job is not None and cls._current_invocation(row) else None

    @classmethod
    def orphan_deadlines(cls, rows: Iterable[sqlite3.Row]) -> list[tuple[sqlite3.Row, DeadlineLaunch]]:
        deadlines: list[tuple[sqlite3.Row, DeadlineLaunch]] = []
        for row in rows:
            if cls._current_invocation(row) and (launch := DeadlineLaunch.read(row["launch_detail"])) is not None:
                if launch.wrapper_alive(row["caller_detail"]) is False:
                    deadlines.append((row, launch))
        return deadlines

    @classmethod
    def sweep_deadlines(cls, conn: sqlite3.Connection, workspace_generation: str, now: float,
                        deadlines: Iterable[tuple[sqlite3.Row, DeadlineLaunch]], witnesses: DeadlineWitnesses,
                        *, signal: bool = True, observe_only: bool = False) -> tuple[int, set[tuple[Any, ...]]]:
        released = 0
        pending: set[tuple[Any, ...]] = set()
        for candidate, launch in deadlines:
            row = cls.claim_activity(conn, workspace_generation, now, include_expired=True,
                                     scope=(candidate["stream_id"], candidate["peer_id"])).fetchone()
            if (row is None or tuple(row) != tuple(candidate)
                    or launch.wrapper_alive(row["caller_detail"]) is not False):
                continue
            stream, peer, delivery, invocation = (row[key] for key in ("stream_id", "peer_id", "delivery_id", "invocation_no"))
            fence = reservation_fence(row)
            tree = witnesses.tree(fence, launch)
            verdict = launch.verdict(tree)
            if verdict == "unknown":
                continue
            if verdict == "active":
                if tree is None or time.monotonic() < launch.deadline:
                    continue
                pending.add(fence)
                if observe_only:
                    continue
                if row["orphan_timeout"] is None:
                    cls._evidence(conn, stream, peer, "orphan_timeout_requested", delivery, row["certainty"],
                                  invocation_no=invocation, observed_at_s=now)
                elif signal and row["orphan_timeout"] == "orphan_timeout_requested":
                    try:
                        signalled = tree.terminate()
                    except (OSError, ValueError):
                        signalled = False
                    if signalled:
                        cls._evidence(conn, stream, peer, "orphan_timeout_signalled", delivery, row["certainty"],
                                      invocation_no=invocation, observed_at_s=now)
                continue
            proof = {"proof": "job_active_zero"} if launch.job is not None else {}
            certainty = row["certainty"]
            if certainty == NOT_STARTED:
                cls._promote_invocation(conn, delivery, invocation, row["generation"], now)
                certainty = MAY_HAVE_STARTED
            if row["orphan_timeout"] is None:
                cls._evidence(conn, stream, peer, "processes_dead", delivery, certainty, reason="processes_dead",
                              outcome="UNCERTAIN", invocation_no=invocation, observed_at_s=now, **proof)
            else:
                cls._evidence(conn, stream, peer, "runtime_timeout", delivery, certainty, orphan_deadline=True,
                              timeout_kind="total", limit_seconds=launch.limit,
                              error=f"Orphaned runtime reached its total deadline after {launch.limit:g} seconds",
                              termination_confirmed=True,
                              signal_attribution="confirmed" if row["orphan_timeout"] == "orphan_timeout_signalled" else "unknown",
                              local_invocation_finished=True, outcome="UNCERTAIN", invocation_no=invocation,
                              observed_at_s=now, **proof)
            cls.expire_dead_claim(conn, row, workspace_generation, now)
            released += 1
        return released, pending

    @staticmethod
    def expire_dead_claim(conn: sqlite3.Connection, row: sqlite3.Row, workspace_generation: str, now: float) -> None:
        conn.execute("UPDATE bridge_claims SET expires_at=MIN(expires_at,?) WHERE stream_id=? AND peer_id=? "
                     "AND generation=? AND workspace_generation=? AND owner_id=?",
                     (now, row["stream_id"], row["peer_id"], row["generation"], workspace_generation, row["owner_id"]))

    @classmethod
    def release_dead_asks(cls, conn: sqlite3.Connection, workspace_generation: str, now: float,
                          candidates: Iterable[sqlite3.Row]) -> int:
        """Revalidate claims and invocation evidence under BEGIN IMMEDIATE, then expire matched leases."""
        count = 0
        for candidate in candidates:
            row = cls.claim_activity(conn, workspace_generation, now, include_expired=True,
                                      scope=(candidate["stream_id"], candidate["peer_id"])).fetchone()
            if row is None or tuple(row) != tuple(candidate):
                continue
            if cls._current_invocation(row):
                if not cls._can_reap_invocation(row, now):
                    continue
                certainty = row["certainty"]
                did = row["delivery_id"]
                if certainty == NOT_STARTED:
                    cls._promote_invocation(conn, did, row["invocation_no"], row["generation"], now)
                    certainty = MAY_HAVE_STARTED
                cls._evidence(conn, row["stream_id"], row["peer_id"], "processes_dead", did, certainty,
                              reason="processes_dead", outcome="UNCERTAIN", observed_at_s=now,
                              invocation_no=row["invocation_no"])
            elif row["expires_at"] <= now:
                continue
            cls.expire_dead_claim(conn, row, workspace_generation, now)
            count += 1
        return count

    @staticmethod
    def _authentic_record(conn: sqlite3.Connection, token: ClaimToken, record: object) -> "PersistedRecord":
        """Never trust a caller copy: the Record must exist in Core, belong to the claim's Stream, be addressed to the claim's peer and match
        the persisted position/author/kind. Returns the persisted facts."""
        pr = conn.execute("SELECT * FROM records WHERE record_id=?", (getattr(record, "record_id", None),)).fetchone()
        if pr is None:
            raise RecordRejectedError(f"record {getattr(record, 'record_id', None)!r} is not durable")
        if pr["stream_id"] != token.stream_id:
            raise RecordRejectedError("record belongs to another Stream than the claim")
        if pr["author_peer_id"] == token.peer_id:
            raise RecordRejectedError("a peer's own Record is never delivered to it")
        targets = json.loads(pr["targets_json"] or "[]")
        if targets and token.peer_id not in targets:
            raise RecordRejectedError("record is not addressed to the claim's peer")
        for attr, col in (("position", "position"), ("author_peer_id", "author_peer_id"), ("kind", "kind"), ("stream_id", "stream_id")):
            if getattr(record, attr, pr[col]) != pr[col]:
                raise RecordRejectedError(f"caller copy disagrees with the persisted Record ({attr})")
        return PersistedRecord(pr["record_id"], pr["position"])

    def begin_attempt(self, token: ClaimToken, record: object, *, reconcile_of: str | None = None) -> str:
        """Create (or, for NOT_STARTED retry, reuse) the attempt row for `record`; returns delivery_id."""
        with self.claims.fenced(token) as conn:
            s, p = token.stream_id, token.peer_id
            record = self._authentic_record(conn, token, record)
            last = conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND record_id=? "
                                "ORDER BY attempt DESC LIMIT 1", (s, p, record.record_id)).fetchone()
            if last is not None and self.operator_closed(last):
                raise IllegalCertaintyTransition("operator-closed prompt cannot be retried")
            if last is not None and last["certainty"] == NOT_STARTED and reconcile_of is None:
                return last["delivery_id"]
            if last is not None and reconcile_of is None:
                raise IllegalCertaintyTransition(f"record already has a {last['certainty']} attempt; replay needs reconcile.retry")
            attempt = 1 if last is None else last["attempt"] + 1
            rec_rec = None
            if reconcile_of is not None:
                auth = conn.execute("SELECT * FROM bridge_reconciliations WHERE delivery_id=?", (reconcile_of,)).fetchone()
                if auth is None or auth["consumed_attempt"] is not None or last is None or last["delivery_id"] != reconcile_of:
                    raise ReconcileRejectedError("no unconsumed reconcile.retry authorization for this delivery")
                conn.execute("UPDATE bridge_reconciliations SET consumed_attempt=? WHERE delivery_id=?", (attempt, reconcile_of))
                rec_rec = auth["reconcile_record_id"]
            return self.insert_attempt(conn, token, record, attempt, rec_rec)

    @classmethod
    def insert_attempt(cls, conn: sqlite3.Connection, token: ClaimToken, record: PersistedRecord,
                       attempt: int, reconcile_record_id: str | None = None) -> str:
        """Insert an authenticated prompt's attempt and its projection within the caller's fenced transaction."""
        s, p = token.stream_id, token.peer_id
        did = f"{s}:{p}:{record.record_id}:{attempt}"
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM bridge_deliveries").fetchone()[0]
        conn.execute(
            "INSERT INTO bridge_deliveries (delivery_id, seq, stream_id, peer_id, record_id, record_position, attempt, certainty, "
            "claim_generation, reconcile_record_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (did, seq, s, p, record.record_id, record.position, attempt, NOT_STARTED, token.generation, reconcile_record_id))
        inserted = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
        assert inserted is not None
        delivery_projections.record_delivery_created(conn, inserted)
        cls._evidence(conn, s, p, "attempt_created", did, NOT_STARTED, attempt=attempt, reconcile_record_id=reconcile_record_id,
                      claim_generation=token.generation)
        return did

    @staticmethod
    def operator_closed_records(conn: sqlite3.Connection, stream: str, peer: str) -> set[str]:
        """Records no later cycle runs or sends as history: an operator closed them, or a later ask did (#1308)."""
        return {r[0] for r in conn.execute(
            "SELECT d.record_id FROM bridge_evidence e JOIN bridge_deliveries d USING(delivery_id) "
            "WHERE e.stream_id=? AND e.kind IN ('operator_closed','request_superseded') AND e.peer_id=?", (stream, peer))}

    def _note(self, token: ClaimToken, delivery_id: str | None, kind: str, certainty: str | None = None,
              **detail: Any) -> str | None:
        with self.claims.fenced(token) as conn:
            if kind in ("workspace_progress_v1", "workspace_comparison_v1"):
                return self._note_workspace(conn, token, delivery_id, kind, detail)
            if delivery_id is not None and certainty == STARTED and kind in ("runtime_error", "no_terminal", "output"):
                detail["observed_at_s"] = self.claims.now()
            self._evidence(conn, token.stream_id, token.peer_id, kind, delivery_id, certainty, **detail)
        return None

    def _note_workspace(self, conn: sqlite3.Connection, token: ClaimToken, did: str | None, kind: str,
                        detail: dict[str, Any]) -> str | None:
        invocation = detail.get("invocation_no")
        row = conn.execute(
            "SELECT d.stream_id,d.peer_id,d.delivery_id,d.acked,d.certainty,i.invocation_no,i.claim_generation "
            "FROM bridge_deliveries d JOIN bridge_invocations i USING(delivery_id) "
            "WHERE d.delivery_id=? AND i.stream_id=d.stream_id AND i.peer_id=d.peer_id "
            "ORDER BY i.invocation_no DESC LIMIT 1", (did,)).fetchone()
        if row is None:
            raise InvocationMarkerError("workspace evidence requires a concrete invocation")
        self._check_scope(row, token)
        scope = ("invocation_no", "claim_generation", "workspace_generation", "workspace_id", "collector_id")
        if (type(invocation) is not int or (invocation, detail.get("claim_generation"), detail.get("workspace_generation"))
                != (row["invocation_no"], row["claim_generation"], token.workspace_generation)
                or row["claim_generation"] != token.generation
                or any(not isinstance(detail.get(key), str) or not detail[key] for key in scope[3:])):
            raise InvocationMarkerError("workspace evidence invocation scope changed")
        progress = detail.get("progress")
        beginning = kind == "workspace_progress_v1" and progress == "invoked"
        marker = conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND stream_id=? AND peer_id=? "
            "AND kind='workspace_progress_v1' "
            "AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.invocation_no')=? "
            "AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.progress')='invoked' "
            "ORDER BY seq LIMIT 1", (did, token.stream_id, token.peer_id, invocation)).fetchone()
        if beginning:
            if marker is not None or row["acked"] or row["certainty"] != NOT_STARTED:
                raise InvocationMarkerError("workspace collector already registered or invocation settled")
        else:
            saved_scope: dict[str, Any] = json.loads(marker[0]) if marker is not None else {}
            if any(saved_scope.get(key) != detail[key] for key in scope):
                raise InvocationMarkerError("workspace collector scope changed")
        if kind == "workspace_progress_v1":
            if not beginning and (progress != "output" or row["acked"] or row["certainty"] != STARTED):
                raise InvocationMarkerError("workspace progress requires a running invocation")
            self._evidence(conn, token.stream_id, token.peer_id, kind, did, observed_at_s=self.claims.now(), **detail)
            return None
        if row["certainty"] == NOT_STARTED:
            raise InvocationMarkerError("workspace comparison requires a possible provider start")
        previous = conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND stream_id=? AND peer_id=? AND kind=? "
            "AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.invocation_no')=? ORDER BY seq LIMIT 1",
            (did, token.stream_id, token.peer_id, kind, invocation)).fetchone()
        digest = json_digest(detail, strict=False)
        if previous is not None:
            saved = json.loads(previous[0])
            stored = saved.pop("digest", None)
            if stored != digest or saved != detail:
                raise InvocationMarkerError("workspace comparison conflicts with existing evidence")
            return stored
        self._evidence(conn, token.stream_id, token.peer_id, kind, did, digest=digest, **detail)
        return digest

    def _late(self, token: ClaimToken, did: str | None, kind: str, **detail: Any) -> None:
        """Unfenced evidence-only write for stale/late callbacks (TD-25): never touches delivery state."""
        with self.claims.transaction() as conn:
            self._evidence(conn, token.stream_id, token.peer_id, kind, did, None, claim_generation=token.generation, **detail)

    # ------------------------------------------------------------------ delivery lookup

    @staticmethod
    def stream_peer_conflicts(conn: sqlite3.Connection, stream: str, peer: str) -> sqlite3.Cursor:
        return conn.execute(ask_budgets.STREAM_PEER_CONFLICTS_SQL, {"stream": stream, "peer": peer})

    def _inflight(self, token: ClaimToken) -> sqlite3.Row | None:
        with self.claims.snapshot() as conn:
            return self._read_inflight(conn, token.peer_id, token.stream_id)

    @staticmethod
    def _read_inflight(conn: sqlite3.Connection, peer: str, stream: str) -> sqlite3.Row | None:
        row = conn.execute("SELECT * FROM bridge_deliveries WHERE stream_id=? AND peer_id=? ORDER BY seq DESC LIMIT 1",
                           (stream, peer)).fetchone()
        return row if row is not None and row["acked"] == 0 else None  # sequential per scope: only the newest attempt can be in flight

    @staticmethod
    def has_unsettled_delivery(conn: sqlite3.Connection, peer: str, stream: str) -> bool:
        return conn.execute("SELECT 1 FROM bridge_deliveries WHERE stream_id=? AND peer_id=? AND acked=0 LIMIT 1",
                            (stream, peer)).fetchone() is not None

    def _record_by_id(self, stream_id: str, position: int, record_id: str) -> Record:
        for r in self.store.read_records(stream_id, position - 1, 1):
            if r.record_id == record_id:
                return r
        raise NoDeliveryError(f"record {record_id} not found")

    def latest_delivery_id(self, token: ClaimToken) -> str | None:
        with self.claims.snapshot() as conn:
            r = conn.execute("SELECT delivery_id FROM bridge_deliveries WHERE stream_id=? AND peer_id=? ORDER BY seq DESC LIMIT 1",
                             (token.stream_id, token.peer_id)).fetchone()
        return r[0] if r else None

    def execution_evidence(self, record_id: str, peer_id: str) -> dict[str, Any]:
        with self.claims.snapshot() as conn:
            dels = [dict(r) for r in conn.execute("SELECT * FROM bridge_deliveries WHERE record_id=? AND peer_id=? ORDER BY attempt",
                                                  (record_id, peer_id))]
            ev = [dict(r) for r in conn.execute(
                "SELECT e.* FROM bridge_evidence e WHERE e.peer_id=? AND e.delivery_id IN "
                "(SELECT delivery_id FROM bridge_deliveries WHERE record_id=? AND peer_id=?) ORDER BY e.seq",
                (peer_id, record_id, peer_id))]
        for e in ev:
            e["detail"] = json.loads(e["detail"])
        return {"deliveries": dels, "events": ev}

    def delivery_details(self, delivery_id: str | None) -> dict[str, Any]:
        with self.claims.snapshot() as conn:
            return self._read_delivery_details(conn, delivery_id)

    @staticmethod
    def _read_delivery_details(conn: sqlite3.Connection, delivery_id: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for kind, detail in conn.execute("SELECT kind, detail FROM bridge_evidence WHERE delivery_id=? AND kind IN "
                                         "('execution_metadata','terminal','refusal_detected') ORDER BY seq", (delivery_id,)):
            data = json.loads(detail)
            if kind == "execution_metadata":
                for key in ("env_scrubbed", "ag_transport", "ag_transport_source", "ag_cli_version", "launch_options"):
                    if key in data:
                        out[key] = data[key]
            if kind == "terminal":
                if "effective_mode" in data:
                    out.update({key: data[key] for key in ("effective_mode", "fallback_reason", "injected_record_ids")})
                if "output_truncated" in data:
                    out["output_truncated"] = data["output_truncated"]
                for key in REPLY_EVIDENCE_KEYS:
                    if key in data:
                        out[key] = data[key]
                if "display_truncated" in data:
                    out["display_truncated"] = data["display_truncated"]
                if "ag_stream_validation" in data:
                    out["ag_stream_validation"] = data["ag_stream_validation"]
            elif kind == "refusal_detected":
                for key in ("task_outcome", "reason", "refusal_reason", "reset_time", "resets_at", "message",
                            "termination_confirmed", "usage", "workspace_changes", "provider_limit"):
                    if key in data:
                        out[key] = data[key]
        return out

    @staticmethod
    def _stored_incomplete(inflight: sqlite3.Row) -> dict[str, Any] | None:
        saved: object = json.loads(inflight["result_json"]) if inflight["certainty"] == STARTED and inflight["result_json"] else None
        stored = cast("dict[str, Any]", saved) if isinstance(saved, dict) else {}
        return stored if stored.get("reason") in INCOMPLETE_CODES else None

    # ------------------------------------------------------------------ terminal finalization (BRG-006/014/019)

    @dataclass
    class FinalizeOutcome:
        outcome: str  # first | duplicate
        response_record_id: str | None

    @staticmethod
    def _validate_result(result: Any) -> str:
        if not isinstance(result, dict) or "response" not in result:
            raise InvalidTerminalResultError("terminal result must be a dict with a 'response' key")
        payload = cast(dict[str, Any], result)
        if reason := unresolved_reply_lifecycle(payload):
            raise InvalidTerminalResultError(f"terminal result has unresolved lifecycle evidence: {reason}")
        if payload.get("reply_complete") is True and payload.get("error") is not None:
            raise InvalidTerminalResultError("a failed terminal result cannot prove a complete reply")
        try:
            return json_digest(result, strict=False)
        except (TypeError, ValueError) as e:
            raise InvalidTerminalResultError(f"terminal result is not strict JSON: {e}") from e

    def finalize_terminal(self, token: ClaimToken, result: Any, delivery_id: str) -> "BridgeLedger.FinalizeOutcome":
        """Callbacks are bound to the delivery_id they belong to (never inferred from 'newest')."""
        return self._finalize(token, delivery_id, result)

    def _finalize(self, token: ClaimToken, did: str, result: Any, provenance: dict[str, Any] | None = None) -> "BridgeLedger.FinalizeOutcome":
        """Commit terminal truth under the claim fence.

        | Disposition path | Allowed write |
        | --- | --- |
        | Terminal, duplicate and late callbacks | Commit once; record conflicts without touching the result. |
        | Refusal or incomplete settlement and recovery | Persist the failure once; recovery only completes acknowledgement. |
        | Selector rejection and pre-invoke cancel | Consume the attempt once, including an acknowledgement without a result. |
        | Operator closure | Close a still-open attempt and eligible queue entries in the fenced transaction. |
        | Reaper and orphan deadline | Record lifecycle evidence and release the lease; callbacks cannot turn reaping into success. |
        | Materialization and schema repair | Recovery attaches the original response and acknowledges it; repaired guards preserve existing dispositions. |
        """
        # Validate the outer terminal payload before inspecting optional fields;
        # direct callers and malformed runtime callbacks may violate the type hint.
        if not isinstance(result, dict):
            self._validate_result(result)
        typed_result = cast(dict[str, Any], result)
        provider_candidate = typed_result.get("provider_telemetry")
        # Provider telemetry is internal evidence, not part of terminal truth,
        # result digests, replay snapshots, or public response metadata.
        supplied_result = {key: value for key, value in typed_result.items() if key != "provider_telemetry"}
        result = supplied_result
        dig = self._validate_result(result)  # before anything is committed
        conflict = False
        try:
            with self.claims.fenced(token) as conn:
                row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
                if row is None:
                    raise NoDeliveryError(did)
                self._check_scope(row, token)
                accepted = session_receipts.snapshot(row)
                if accepted is not None:
                    result = dict(result, session=accepted)
                    result.setdefault("error", None)
                    dig = self._validate_result(result)
                    if (accepted.get("mode") == "resumed" and has_complete_reply(result)
                            and (row["certainty"] != TERMINAL or row["result_digest"] != dig)):
                        mapping = bridge_registry.generation(conn, token.stream_id, token.peer_id, row["session_generation"])
                        if (mapping is None or mapping["session_handle"] != row["session_handle"]
                                or mapping["external_session_id"] != row["external_session_id"]
                                or mapping["state"] in ("LOST", "TOMBSTONED")
                                or (bridge_registry.native_mapping(mapping) and (
                                    mapping["vendor_session_id"] is None
                                    or bridge_registry.observed_vendor_session(result) != mapping["vendor_session_id"]))):
                            result["reply_complete"] = False
                            dig = self._validate_result(result)
                settled = row["acked"] or row["result_json"] is not None or row["result_digest"] is not None
                barred = conn.execute(
                    "SELECT 1 FROM bridge_evidence WHERE delivery_id=? AND "
                    "(kind IN ('refusal_detected','request_rejected','cancelled_before_invoke','operator_closed','processes_dead',"
                    "'orphan_timeout_requested','orphan_timeout_signalled') OR "
                    "(kind='runtime_timeout' AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.orphan_deadline')=1)) "
                    "LIMIT 1", (did,),
                ).fetchone() is not None
                if row["certainty"] == TERMINAL or settled or barred:
                    if row["certainty"] == TERMINAL and row["result_digest"] == dig:
                        outcome = "duplicate"
                        self._evidence(conn, row["stream_id"], row["peer_id"], "duplicate_terminal", did, TERMINAL, digest=dig)
                    else:
                        conflict, outcome = True, "conflict"
                        self._evidence(conn, row["stream_id"], row["peer_id"], "conflicting_terminal", did, row["certainty"],
                                       digest=dig, committed_digest=row["result_digest"], result=supplied_result)
                else:
                    # Legacy callbacks can add late evidence. Record readers still
                    # withhold reply acceptance whenever lifecycle remains uncertain.
                    unresolved = bool(conn.execute(f"SELECT {unresolved_lifecycle_evidence_sql('?')}", (did,)).fetchone()[0])
                    if has_complete_reply(result) and unresolved:
                        raise InvalidTerminalResultError("terminal result follows unresolved runtime evidence")
                    stopped = self.claims.now()
                    conn.execute("UPDATE bridge_deliveries SET result_json=?, result_digest=?, terminal_at=? WHERE delivery_id=?",
                                 (serialize_terminal_result(result), dig, iso_timestamp(stopped), did))
                    native = self._commit_native_terminal(conn, token, row, result, unresolved=unresolved)
                    if native and provenance is not None:
                        native.update(provenance)
                        if "session_bound" in native and provenance["effective_mode"] == "fresh":
                            conn.execute("UPDATE bridge_session_history SET bootstrap_truncated=? WHERE stream_id=? AND peer_id=? AND session_generation=?",
                                         (int(provenance["bootstrap_truncated"]), token.stream_id, token.peer_id, row["session_generation"]))
                    term_detail: dict[str, Any] = dict(digest=dig, **native)
                    for key in ("env_scrubbed", "ag_stream_validation", *REPLY_EVIDENCE_KEYS):
                        if key in result:
                            term_detail[key] = result[key]
                    if result.get("output_truncated"):
                        term_detail["output_truncated"] = True
                    if result.get("display_truncated"):
                        term_detail["display_truncated"] = True
                    self._transition_in(conn, did, TERMINAL, "terminal", token=token, **term_detail)  # illegal source state rolls the tx back
                    completed = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
                    session_receipts.telemetry(conn, completed, self.claims.now(), provider_candidate)
                    delivery_projections.record_usage_coverage(conn, completed, self.claims.now())
                    ask_budgets.record_ask_pool_delta(conn, completed, stopped)
                    mapping = bridge_registry.generation(conn, token.stream_id, token.peer_id, row["session_generation"])
                    if (mapping is not None and not unresolved and mapping["state"] not in ("LOST", "TOMBSTONED")
                            and mapping["external_session_id"] == row["external_session_id"]
                            and (not bridge_registry.native_mapping(mapping) or "session_bound" in native)):
                        conn.execute("UPDATE bridge_session_history SET last_seen=? WHERE session_handle=?", (self.claims.now(), mapping["session_handle"]))
                        bridge_registry.point(conn, mapping, self.claims.now())
                    outcome = "first"
        except StaleClaimError as e:
            self._late(token, did, "stale_terminal_callback", digest=dig, error=str(e))
            raise
        if conflict:
            raise TerminalConflictError(f"delivery {did} already has committed terminal truth or a settled disposition; differing result rejected")
        self._fire("bridge.after_terminal_evidence_before_response_append")
        rid = self._materialize(token, did)
        return BridgeLedger.FinalizeOutcome(outcome, rid)

    def _commit_native_terminal(self, conn: sqlite3.Connection, token: ClaimToken,
                                delivery: sqlite3.Row, result: dict[str, Any], *, unresolved: bool) -> dict[str, Any]:
        """Advance native history on explicit evidence for the accepted session.

        | Advance path | Required proof |
        | --- | --- |
        | CC, CX and AG first turn | Terminal output names the observed session before binding its first watermark. |
        | CC, CX and AG resumed turn | Terminal output confirms the requested vendor ID; session selection alone changes no history. |
        | Terminal callback or recovery | Only a first, attributable terminal commit advances history; duplicates only materialize. |
        | Legacy reconstruction and retained-history repair | Every consumed turn needs an explicit matching terminal ID and linked context evidence. |
        """
        m = bridge_registry.generation(conn, token.stream_id, token.peer_id, delivery["session_generation"])
        usage = result.get("usage")
        detail: dict[str, Any] = {}
        raw_usage: dict[str, Any] | None = cast("dict[str, Any] | None", result.get("usage"))
        scope = usage_scope(m["runtime_kind"] if m is not None else "", "session_cumulative")
        labels = {"usage_scope": scope, "usage_attribution": scope_attribution(scope)}
        if m is not None and m["runtime_kind"] in PROVIDER_USAGE_CONTRACT and isinstance(raw_usage, dict):
            detail.update(labels, usage=raw_usage)
        if (m is not None and not unresolved and m["state"] not in ("LOST", "TOMBSTONED") and m["session_generation"] == delivery["session_generation"]
                    and m["external_session_id"] == delivery["external_session_id"]):
            vendor_id = bridge_registry.observed_vendor_session(result)
            if vendor_id is None or m["vendor_session_id"] not in (None, vendor_id):
                if bridge_registry.native_mapping(m):
                    detail["session_attribution"] = "unverified"
                return detail
            watermark = max(m["context_watermark"] or 0, delivery["record_position"])
            won = conn.execute(
                "UPDATE bridge_session_history SET vendor_session_id=?, context_watermark=?, usage_json=?, state='ACTIVE' "
                "WHERE stream_id=? AND peer_id=? AND session_generation=? AND external_session_id=? "
                "AND state=? AND vendor_session_id IS ? AND context_watermark IS ? AND usage_json IS ?",
                (vendor_id, watermark, json.dumps(raw_usage) if raw_usage is not None else m["usage_json"],
                 token.stream_id, token.peer_id, m["session_generation"], m["external_session_id"], m["state"],
                 m["vendor_session_id"], m["context_watermark"], m["usage_json"])).rowcount
            if won:
                detail["session_bound"] = dict(
                    vendor_session_digest=json_digest(vendor_id, strict=False) if vendor_id else None,
                    watermark=watermark, binding=m["binding"], adapter_fingerprint=m["adapter_fingerprint"],
                    claim_generation=token.generation, session_generation=m["session_generation"],
                    execution_id=delivery["execution_id"])
        if detail:
            detail.setdefault("usage", usage)
            if detail.get("usage") is not None:
                for key, value in labels.items():
                    detail.setdefault(key, value)
        return detail

    @staticmethod
    def _native_reply_seen(conn: sqlite3.Connection, reply: Record, mapping: Mapping[str, Any]) -> bool:
        if reply.kind != "response" or reply.author_peer_id != mapping["peer_id"] or reply.reply_to is None:
            return False
        did = reply.metadata.get("delivery_id")
        if not isinstance(did, str):
            return False
        # The metadata locates the delivery. The ledger must link it to this exact response and native session.
        vendor_id = mapping["vendor_session_id"]
        receipts = conn.execute(
            "SELECT e.detail, d.result_digest, d.record_position, d.execution_id "
            "FROM bridge_deliveries d JOIN bridge_evidence e ON e.delivery_id=d.delivery_id "
            "AND e.stream_id=d.stream_id AND e.peer_id=d.peer_id "
            "WHERE d.delivery_id=? AND d.stream_id=? AND d.peer_id=? AND d.session_generation=? "
            "AND d.external_session_id=? AND d.record_position<=? AND d.record_id=? AND d.response_record_id=? "
            "AND d.certainty=? AND e.kind='terminal' AND e.certainty=? "
            "AND json_extract(CASE WHEN json_valid(d.result_json) THEN d.result_json END, '$.vendor_session.id')=? LIMIT 2",
            (did, reply.stream_id, reply.author_peer_id, mapping["session_generation"], mapping["external_session_id"],
             mapping["context_watermark"], reply.reply_to, reply.record_id, TERMINAL, TERMINAL, vendor_id)).fetchall()
        if len(receipts) != 1:
            return False
        detail_json, digest, position, execution_id = receipts[0]
        try:
            detail: object = json.loads(detail_json)
        except ValueError:
            return False
        if not isinstance(detail, dict) or digest is None:
            return False
        receipt = cast(dict[str, object], detail)
        bound = receipt.get("session_bound")
        if receipt.get("digest") != digest or not isinstance(bound, dict):
            return False
        session = cast(dict[str, object], bound)
        return all(session.get(key) == value for key, value in {
            "vendor_session_digest": json_digest(vendor_id, strict=False), "watermark": position, "binding": mapping["binding"],
            "adapter_fingerprint": mapping["adapter_fingerprint"], "session_generation": mapping["session_generation"],
            "execution_id": execution_id,
        }.items())

    def _materialize(self, token: ClaimToken, did: str) -> str:
        """Idempotent: append the response Record (fenced, idempotency key), then ack the Offset; each step safe to repeat."""
        with self.claims.transaction() as conn:
            d = dict(conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone())
        self._check_scope(d, token)
        if d["certainty"] != TERMINAL or d["result_json"] is None:
            raise TerminalConflictError("only a committed terminal result can be materialized")
        result = json.loads(d["result_json"])
        with self.claims.transaction() as conn:
            ev = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='terminal' ORDER BY seq LIMIT 1", (did,)).fetchone()
        terminal_detail: dict[str, Any] = json.loads(ev[0]) if ev else {}
        usage: Any = terminal_detail.get("usage", result.get("usage"))
        include_usage = usage is not None if "session_bound" in terminal_detail else "usage" in result
        resp_metadata: dict[str, Any] = {"delivery_id": did, "execution_id": d["execution_id"]}
        if include_usage:
            resp_metadata["usage"] = usage
            if "usage_scope" in terminal_detail:
                resp_metadata["usage_scope"] = terminal_detail.get("usage_scope", "session_cumulative")
                resp_metadata["usage_attribution"] = terminal_detail.get("usage_attribution", "unattributed")
        if result.get("output_truncated") or terminal_detail.get("output_truncated"):
            resp_metadata["output_truncated"] = True
        if result.get("display_truncated") or terminal_detail.get("display_truncated"):
            resp_metadata["display_truncated"] = True
        key = f"{BRIDGE_RESPONSE_KEY_PREFIX}{did}"
        proof = {field: result[field] for field in REPLY_EVIDENCE_KEYS if field in result}
        if proof:
            existing = self.store.find_record_by_idempotency(d["stream_id"], d["peer_id"], key)
            # Replay an append made by earlier code using its original digest and metadata.
            if existing is None or any(field in existing.metadata for field in REPLY_EVIDENCE_KEYS):
                resp_metadata.update(proof)
        resp = self.store.append_record(
            guard=self.claims.guard(token), stream_id=d["stream_id"], author_peer_id=d["peer_id"], kind="response",
            body=result.get("response", result), reply_to=d["record_id"], created_at=d["terminal_at"],
            idempotency_key=key, metadata=resp_metadata)
        with self.claims.fenced(token) as conn:
            if conn.execute("UPDATE bridge_deliveries SET response_record_id=? WHERE delivery_id=? AND response_record_id IS NULL",
                            (resp.record_id, did)).rowcount:
                self._evidence(conn, d["stream_id"], d["peer_id"], "response_appended", did, TERMINAL, record_id=resp.record_id)
        self._fire("bridge.after_terminal_evidence_before_offset_ack")
        for _ in range(self.ack_retries):
            off = self.store.get_offset(d["peer_id"], d["stream_id"])
            if off.read_through_position >= d["record_position"]:
                break
            try:
                self.store.advance_offset_cas(d["peer_id"], d["stream_id"], d["record_position"], off.revision,
                                              guard=self.claims.guard(token))
                break
            except CasMismatchError:
                continue
        else:
            if self.store.get_offset(d["peer_id"], d["stream_id"]).read_through_position < d["record_position"]:
                raise OffsetAckConflictError(f"offset CAS conflicted {self.ack_retries} times for {did}; delivery NOT acked")
        with self.claims.fenced(token) as conn:
            if conn.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=? AND acked=0", (did,)).rowcount:
                self._evidence(conn, d["stream_id"], d["peer_id"], "offset_acked", did, TERMINAL, position=d["record_position"])
        return resp.record_id

    def _advance_to(self, token: ClaimToken, position: int) -> None:
        peer, stream = token.peer_id, token.stream_id
        for _ in range(self.ack_retries):
            off = self.store.get_offset(peer, stream)
            if off.read_through_position >= position:
                return
            try:
                self.store.advance_offset_cas(peer, stream, position, off.revision, guard=self.claims.guard(token))
                return
            except CasMismatchError:
                continue
        raise OffsetAckConflictError(f"offset CAS conflicted {self.ack_retries} times advancing to {position}")

    # ------------------------------------------------------------------ reconciliation (TD-26, CERT-002/003)

    @staticmethod
    def _retry_authorization(conn: sqlite3.Connection, delivery: str, certainty: str) -> sqlite3.Row | None:
        if certainty != MAY_HAVE_STARTED:
            return None
        return conn.execute("SELECT * FROM bridge_reconciliations WHERE delivery_id=? AND consumed_attempt IS NULL",
                            (delivery,)).fetchone()

    def reconcile_uncertain(self, record_id: str, reconciliation_record: Record) -> dict[str, Any]:
        """Register a durable control.reconcile RETRY for the uncertain delivery of `record_id`; idempotent, one authorization per delivery."""
        # authenticate against the PERSISTED Record only; the caller's object contributes nothing but its id
        with self.claims.transaction() as conn:
            pr = conn.execute("SELECT * FROM records WHERE record_id=?", (getattr(reconciliation_record, "record_id", None),)).fetchone()
        if pr is None:
            raise ReconcileRejectedError("reconciliation Record is not durable")
        if pr["kind"] != "control.reconcile":
            raise ReconcileRejectedError(f"persisted kind {pr['kind']!r} is not control.reconcile")
        body_raw: object = json.loads(pr["body_json"])
        body: dict[str, Any] = cast("dict[str, Any]", body_raw) if isinstance(body_raw, dict) else {}
        if body.get("decision") != "RETRY":
            raise ReconcileRejectedError(f"decision {body.get('decision')!r} is not authorized in M1 (only RETRY, TD-26)")
        rr = _PersistedReconcile(pr["record_id"], pr["stream_id"], pr["author_peer_id"])
        did = body.get("delivery_id")
        with self.claims.transaction() as conn:
            d = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (did,)).fetchone()
            if d is None or d["record_id"] != record_id or d["stream_id"] != rr.stream_id:
                raise ReconcileRejectedError("reconcile does not reference a delivery of this Record in this Stream")
            if rr.author == d["peer_id"]:
                raise ReconcileRejectedError("the bridged peer cannot authorize its own retry")
            targets = json.loads(pr["targets_json"] or "[]")
            if targets and d["peer_id"] not in targets:
                raise ReconcileRejectedError("the reconcile Record does not address the delivery's peer")
            if d["certainty"] != MAY_HAVE_STARTED:
                raise ReconcileRejectedError(f"delivery is {d['certainty']}; only MAY_HAVE_STARTED can be reconciled")
            cur = conn.execute("SELECT r.reconcile_record_id, r.consumed_attempt, p.position FROM bridge_reconciliations r "
                               "LEFT JOIN records p ON p.record_id = r.reconcile_record_id WHERE r.delivery_id=?", (did,)).fetchone()
            if cur is None:
                conn.execute("INSERT INTO bridge_reconciliations (delivery_id, reconcile_record_id, decision) VALUES (?,?,?)",
                             (did, rr.record_id, "RETRY"))
            elif cur["consumed_attempt"] is None and pr["position"] > (cur["position"] or 0):  # D-W4-9b: latest decision by position wins
                conn.execute("UPDATE bridge_reconciliations SET reconcile_record_id=? WHERE delivery_id=?", (rr.record_id, did))
            auth = dict(conn.execute("SELECT * FROM bridge_reconciliations WHERE delivery_id=?", (did,)).fetchone())
            self._evidence(conn, d["stream_id"], d["peer_id"], "reconcile_registered", did, d["certainty"],
                           reconcile_record_id=rr.record_id, authorized_by=auth["reconcile_record_id"])
        self._fire("bridge.after_reconcile_commit")
        return auth
