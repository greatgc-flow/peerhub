"""Run store, worker loop and completion inbox.

Dispatch is off unless PEERHUB_RUN_WORKER=1 (see enabled). The store lives in a
dedicated database beside core.db. E2 and E3 consume the runs table: one row
per run_id with state (pending, claimed, completed, held), fence,
invocation_id, receipt_ref ("bridge:<seq>" when settled from a bridge receipt)
and done_seq, the inbox cursor. holds_fence lets a follower deliver only while
its claim is current. A process-lifetime claim carries a fence that
reserve_invocation, complete and recover must match. Commit the bridge
invocation ID before launch. Settle with its terminal receipt locator via
complete, then read the result via completion. After proving the owner
exited, reconcile any matching receipt before calling recover. Only a claim
without a reserved invocation can return to pending. A request key binds the
canonical JSON digest of its ask (ask_digest): a retry with reordered keys or
different whitespace returns the same run, a changed field conflicts. Rows from
before ask_digest compare by canonicalizing their stored ask_json.
"""

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Literal, Protocol
from uuid import uuid4

from peerhub.extensions.process_tree import capture_process_identity, process_created

ENABLE_ENV = "PEERHUB_RUN_WORKER"


def enabled(env: dict[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(ENABLE_ENV) == "1"


INBOX_PAGE_SIZE = 64
INBOX_MAX_WAIT_SECONDS = 30
_INBOX_POLL_SECONDS = 0.1
_NEXT_SEQUENCE = "(SELECT COALESCE(MAX(done_seq), 0) + 1 FROM runs)"


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ask has a duplicate key")
    return obj


def ask_digest(ask_json: str) -> str:
    """SHA-256 of the canonical ask: sorted keys, compact separators, UTF-8, no NaN or duplicate keys."""
    ask = json.loads(ask_json, object_pairs_hook=_unique_object)
    canonical = json.dumps(ask, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _same_ask(stored_digest: str | None, stored_json: str, ask_json: str, digest: str) -> bool:
    if stored_digest is not None:
        return stored_digest == digest
    try:  # A row from before ask_digest stored only the raw snapshot.
        return ask_digest(stored_json) == digest
    except ValueError:
        return stored_json == ask_json


@dataclass(frozen=True)
class RunScope:
    caller: str
    generation: str


@dataclass(frozen=True)
class Claim:
    scope: RunScope
    run_id: str
    fence: int
    stream: str
    ask_json: str
    invocation_id: int | None


@dataclass(frozen=True)
class Completion:
    outcome: Literal["completed", "held"]
    invocation_id: int
    receipt_ref: str | None


@dataclass(frozen=True)
class RunStatus:
    state: Literal["pending", "claimed", "completed", "held"]
    stream: str
    invocation_id: int | None
    receipt_ref: str | None


@dataclass(frozen=True)
class InboxRow:
    run_id: str
    stream: str
    outcome: Literal["completed", "held"]

    @property
    def cursor(self) -> str:
        return self.run_id


class RunInbox:
    """Read an initialized qualification database, including on a read-only connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def completion(self, scope: RunScope, run_id: str) -> Completion | None:
        run = self.lookup_run(scope, run_id)
        if run is None or run.state not in ("completed", "held") or run.invocation_id is None:
            return None
        return Completion(run.state, run.invocation_id, run.receipt_ref)

    def lookup_run(self, scope: RunScope, run_id: str) -> RunStatus | None:
        """Read scoped lifecycle evidence without returning the submitted intent."""
        row = self._conn.execute("""
            SELECT state, stream, invocation_id, receipt_ref FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ?
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return RunStatus(*row) if row else None

    def inbox(self, scope: RunScope, *, after: str | None = None, limit: int = INBOX_PAGE_SIZE) -> list[InboxRow]:
        """Return a bounded page after a scoped cursor or the durable acknowledgement."""
        if not 1 <= limit <= INBOX_PAGE_SIZE:
            raise ValueError("invalid inbox page limit")
        floor = self._cursor_sequence(scope, after) if after is not None else self._acked_sequence(scope)
        rows = self._conn.execute("""
            SELECT run_id, stream, state FROM runs
            WHERE caller = ? AND generation = ? AND done_seq > ?
            ORDER BY done_seq LIMIT ?
        """, (scope.caller, scope.generation, floor, limit))
        return [InboxRow(*row) for row in rows]

    def await_page(
        self, scope: RunScope, *, after: str | None = None, limit: int = INBOX_PAGE_SIZE, timeout: float = 0,
    ) -> list[InboxRow]:
        """Check committed rows until the deadline using a dedicated connection with no active statements."""
        if not 0 <= timeout <= INBOX_MAX_WAIT_SECONDS:
            raise ValueError("invalid inbox timeout")
        conn = self._conn
        if conn.in_transaction:
            raise ValueError("inbox await requires an idle connection")
        busy_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        conn.execute("PRAGMA busy_timeout=0").close()
        try:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    page = self.inbox(scope, after=after, limit=limit)
                except sqlite3.OperationalError as exc:
                    if ((getattr(exc, "sqlite_errorcode", 0) & 0xff) != sqlite3.SQLITE_BUSY
                            or time.monotonic() >= deadline):
                        raise
                else:
                    if page or time.monotonic() >= deadline:
                        return page
                time.sleep(max(0, min(_INBOX_POLL_SECONDS, deadline - time.monotonic())))
        finally:
            conn.execute(f"PRAGMA busy_timeout={busy_timeout}").close()

    def _cursor_sequence(self, scope: RunScope, cursor: str) -> int:
        """Resolve a settled run in scope; pending, claimed, foreign and unknown runs are indistinguishable."""
        row = self._conn.execute("""
            SELECT done_seq FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND done_seq IS NOT NULL
                AND state IN ('completed', 'held')
        """, (scope.caller, scope.generation, cursor)).fetchone()
        if row is None:
            raise ValueError("unknown settled cursor")
        return int(row[0])

    def _acked_sequence(self, scope: RunScope) -> int:
        row = self._conn.execute("""
            SELECT acked FROM run_cursors WHERE caller = ? AND generation = ?
        """, (scope.caller, scope.generation)).fetchone()
        return int(row[0]) if row else 0


class RunStore(RunInbox):
    """Use a dedicated qualification database and an idle connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS runs (
                    caller TEXT NOT NULL,
                    generation TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE,
                    stream TEXT NOT NULL,
                    ask_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    fence INTEGER NOT NULL DEFAULT 0,
                    invocation_id INTEGER,
                    receipt_ref TEXT,
                    done_seq INTEGER,
                    owner_pid INTEGER,
                    owner_identity TEXT,
                    ask_digest TEXT,
                    PRIMARY KEY (caller, generation, request_key)
                )
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
            for name, kind in (("owner_pid", "INTEGER"), ("owner_identity", "TEXT"), ("ask_digest", "TEXT")):
                if name not in columns:
                    conn.execute(f"ALTER TABLE runs ADD COLUMN {name} {kind}")
            if "done_seq" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN done_seq INTEGER")
                # Qualification databases predate inbox ordering. Use their existing
                # insertion order for historical completions, then sequence new ones.
                conn.execute("UPDATE runs SET done_seq = rowid WHERE state IN ('completed', 'held')")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS runs_done_seq ON runs(done_seq)")
            conn.execute("""
                CREATE INDEX IF NOT EXISTS runs_scope_done_seq ON runs(caller, generation, done_seq)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS run_cursors (
                    caller TEXT NOT NULL,
                    generation TEXT NOT NULL,
                    acked INTEGER NOT NULL,
                    PRIMARY KEY (caller, generation)
                )
            """)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def submit(self, scope: RunScope, request_key: str, stream: str, ask_json: str) -> str:
        """Commit the serialized ask snapshot before returning its opaque ID.

        Retrying the key with the same stream and canonical ask returns the same ID;
        a changed stream or ask (mode, binding or any other field) raises ValueError.
        """
        digest = ask_digest(ask_json)
        with self._conn:
            self._conn.execute("""
                INSERT INTO runs (caller, generation, request_key, run_id, stream, ask_json, ask_digest)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (caller, generation, request_key) DO NOTHING
            """, (scope.caller, scope.generation, request_key, uuid4().hex, stream, ask_json, digest))
            row = self._conn.execute("""
                SELECT run_id, stream, ask_json, ask_digest FROM runs
                WHERE caller = ? AND generation = ? AND request_key = ?
            """, (scope.caller, scope.generation, request_key)).fetchone()
            if row[1] != stream or not _same_ask(row[3], row[2], ask_json, digest):
                raise ValueError("request key already binds a different ask snapshot")
            return str(row[0])

    def pending(self, scope: RunScope) -> list[str]:
        rows = self._conn.execute("""
            SELECT run_id FROM runs
            WHERE caller = ? AND generation = ? AND state = 'pending' ORDER BY rowid
        """, (scope.caller, scope.generation)).fetchall()
        return [str(row[0]) for row in rows]

    def claim(
        self, scope: RunScope, run_id: str, owner_pid: int | None = None, owner_identity: str | None = None,
    ) -> Claim | None:
        with self._conn:
            row = self._conn.execute("""
                UPDATE runs SET state = 'claimed', fence = fence + 1, owner_pid = ?, owner_identity = ?
                WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'pending'
                RETURNING fence, stream, ask_json
            """, (owner_pid, owner_identity, scope.caller, scope.generation, run_id)).fetchone()
            return Claim(scope, run_id, row[0], row[1], row[2], None) if row else None

    def active_claim(self, scope: RunScope, run_id: str) -> Claim | None:
        row = self._conn.execute("""
            SELECT fence, stream, ask_json, invocation_id FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'claimed'
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return Claim(scope, run_id, row[0], row[1], row[2], row[3]) if row else None

    def claimed(self, scope: RunScope) -> list[tuple[Claim, int | None, str | None]]:
        """Return each claimed run with the PID and process identity that claimed it."""
        rows = self._conn.execute("""
            SELECT run_id, fence, stream, ask_json, invocation_id, owner_pid, owner_identity FROM runs
            WHERE caller = ? AND generation = ? AND state = 'claimed' ORDER BY rowid
        """, (scope.caller, scope.generation)).fetchall()
        return [(Claim(scope, r[0], r[1], r[2], r[3], r[4]), r[5], r[6]) for r in rows]

    def holds_fence(self, claim: Claim) -> bool:
        """Report whether claim is still the current lease; deliver only while true."""
        row = self._conn.execute("""
            SELECT 1 FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'claimed' AND fence = ?
        """, (claim.scope.caller, claim.scope.generation, claim.run_id, claim.fence)).fetchone()
        return row is not None

    def reserve_invocation(self, claim: Claim, invocation_id: int) -> bool:
        return self._update_claim(
            claim, "invocation_id = ?", (invocation_id,), "invocation_id IS NULL", (),
        )

    def complete(self, claim: Claim, invocation_id: int, receipt_ref: str) -> bool:
        return self._update_claim(
            claim, f"state = 'completed', receipt_ref = ?, done_seq = {_NEXT_SEQUENCE}", (receipt_ref,),
            "invocation_id = ?", (invocation_id,),
        )

    def recover(self, claim: Claim) -> bool:
        """Recover the observed claim after its owner exited without a receipt."""
        return self._update_claim(
            claim, "state = CASE WHEN invocation_id IS NULL THEN 'pending' ELSE 'held' END, "
            f"done_seq = CASE WHEN invocation_id IS NULL THEN NULL ELSE {_NEXT_SEQUENCE} END",
            (), "1 = 1", (),
        )

    def ack(self, scope: RunScope, cursor: str) -> str:
        """Advance only to an existing settled run owned by the same caller and generation.

        A future ACK (a run not yet completed or held) is rejected rather than
        skipping completions that settle later; an older cursor never moves it back.
        """
        with self._conn:
            sequence = self._cursor_sequence(scope, cursor)
            self._conn.execute("""
                INSERT INTO run_cursors (caller, generation, acked) VALUES (?, ?, ?)
                ON CONFLICT (caller, generation) DO UPDATE SET acked = MAX(acked, excluded.acked)
            """, (scope.caller, scope.generation, sequence))
            row = self._conn.execute("""
                SELECT run_id FROM runs WHERE caller = ? AND generation = ? AND done_seq = ?
            """, (scope.caller, scope.generation, self._acked_sequence(scope))).fetchone()
            return str(row[0])

    def _update_claim(
        self, claim: Claim, update: str, values: tuple[int | str, ...],
        condition: str, condition_values: tuple[int, ...],
    ) -> bool:
        with self._conn:
            result = self._conn.execute(f"""
                UPDATE runs SET {update}
                WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'claimed'
                    AND fence = ? AND {condition}
            """, (*values, claim.scope.caller, claim.scope.generation, claim.run_id, claim.fence, *condition_values))
            return result.rowcount == 1


class Wake:
    """Bounded signal file holding a counter; a missed signal is recovered by re-reading the store."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def signal(self) -> None:
        self._path.write_text(str(self.mark() + 1), encoding="ascii")

    def mark(self) -> int:
        try:
            return int(self._path.read_text(encoding="ascii") or 0)
        except (FileNotFoundError, ValueError):
            return 0



class Launcher(Protocol):
    """Frozen launch seam that run_pending calls once per run it has just claimed.

    The run claim is already committed under claim.fence when launch is called.
    A production launcher must, in order:
    1. take the bridge stream claim and reserve the bridge invocation ID;
    2. call reserve(invocation_id) and continue only if it returns True. False
       means the fence was lost: start no provider and return None;
    3. call ask() for claim.stream with the immutable claim.ask_json;
    4. return (invocation_id, "bridge:<seq>") once that invocation has a terminal
       receipt, or None when it has none yet.
    Raising or returning None leaves the claim for owner-exit reconciliation,
    which never replays a reserved invocation. Only launch may start a provider.
    """

    def __call__(self, claim: Claim, reserve: Callable[[int], bool], /) -> tuple[int, str] | None: ...


class ReceiptLookup(Protocol):
    """Frozen reconciliation seam for a claim whose owner has exited.

    Given a reserved bridge invocation ID and the run ID that reserved it, return
    the terminal receipt locator ("bridge:<seq>") or None when no terminal receipt
    of that run's own request exists. The run ID binds the receipt: an invocation
    ID whose bridge marker never committed can be reused by another ask. It only
    reads the bridge ledger: it never starts a provider or writes the run store.
    A hit completes the run; a miss holds it without replay.
    """

    def __call__(self, invocation_id: int, run_id: str, /) -> str | None: ...


def owner_identity(pid: int) -> str | None:
    """The stable process identity, else "created:<start time>" so a reused PID is still told apart."""
    identity = capture_process_identity(pid)
    if identity is None and (created := process_created(pid)) is not None:
        identity = f"created:{created!r}"
    return identity


def run_pending(
    store: RunStore, scope: RunScope, launch: Launcher, wake: Wake,
    owner_alive: Callable[[int | None, str | None], bool], receipt_for: ReceiptLookup,
) -> int:
    """Reconcile claims whose owner exited, then launch pending runs; return runs settled."""
    settled = 0
    for claim, owner, identity in store.claimed(scope):
        if owner_alive(owner, identity):
            continue
        receipt = None if claim.invocation_id is None else receipt_for(claim.invocation_id, claim.run_id)
        if claim.invocation_id is not None and receipt is not None:
            settled += store.complete(claim, claim.invocation_id, receipt)
        elif store.recover(claim) and claim.invocation_id is not None:
            settled += 1
    for run_id in store.pending(scope):
        claim = store.claim(scope, run_id, os.getpid(), owner_identity(os.getpid()))
        if claim is None:
            continue
        # An exception leaves the claim for owner-exit reconciliation: the provider may have started.
        result = launch(claim, lambda invocation, held=claim: store.reserve_invocation(held, invocation))
        if result is not None and store.complete(claim, result[0], result[1]):
            settled += 1
    if settled:
        wake.signal()
    return settled
