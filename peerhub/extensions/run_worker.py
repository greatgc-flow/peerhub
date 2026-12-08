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
without a reserved invocation can return to pending.
"""

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
import time
from typing import Literal, Protocol
from uuid import uuid4

from peerhub.extensions.process_tree import capture_process_identity

ENABLE_ENV = "PEERHUB_RUN_WORKER"
_SEQ = "(SELECT COALESCE(MAX(done_seq), 0) + 1 FROM runs)"


def enabled(env: dict[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(ENABLE_ENV) == "1"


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
class InboxRow:
    cursor: int
    run_id: str
    stream: str
    outcome: str
    next_action: str


class RunStore:
    """Use a dedicated run database and an idle connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        # Migrate under an explicit write lock so two first-time openers cannot both ALTER.
        previous = conn.isolation_level
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._migrate(conn)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.isolation_level = previous

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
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
                PRIMARY KEY (caller, generation, request_key)
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
        for name, kind in (("done_seq", "INTEGER"), ("owner_pid", "INTEGER"), ("owner_identity", "TEXT")):
            if name not in columns:
                conn.execute(f"ALTER TABLE runs ADD COLUMN {name} {kind}")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS run_cursors (
                caller TEXT NOT NULL,
                generation TEXT NOT NULL,
                acked INTEGER NOT NULL,
                PRIMARY KEY (caller, generation)
            )
        """)

    def submit(self, scope: RunScope, request_key: str, stream: str, ask_json: str) -> str:
        """Commit the serialized ask snapshot before returning its opaque ID."""
        with self._conn:
            self._conn.execute("""
                INSERT INTO runs (caller, generation, request_key, run_id, stream, ask_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (caller, generation, request_key) DO NOTHING
            """, (scope.caller, scope.generation, request_key, uuid4().hex, stream, ask_json))
            row = self._conn.execute("""
                SELECT run_id, stream, ask_json FROM runs
                WHERE caller = ? AND generation = ? AND request_key = ?
            """, (scope.caller, scope.generation, request_key)).fetchone()
            if row[1:] != (stream, ask_json):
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
            claim, f"state = 'completed', receipt_ref = ?, done_seq = {_SEQ}", (receipt_ref,),
            "invocation_id = ?", (invocation_id,),
        )

    def recover(self, claim: Claim) -> bool:
        """Recover the observed claim after its owner exited without a receipt."""
        return self._update_claim(
            claim,
            "state = CASE WHEN invocation_id IS NULL THEN 'pending' ELSE 'held' END, "
            f"done_seq = CASE WHEN invocation_id IS NULL THEN NULL ELSE {_SEQ} END",
            (), "1 = 1", (),
        )

    def completion(self, scope: RunScope, run_id: str) -> Completion | None:
        row = self._conn.execute("""
            SELECT state, invocation_id, receipt_ref FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND state IN ('completed', 'held')
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return Completion(row[0], row[1], row[2]) if row else None

    def acked(self, scope: RunScope) -> int:
        row = self._conn.execute(
            "SELECT acked FROM run_cursors WHERE caller = ? AND generation = ?",
            (scope.caller, scope.generation),
        ).fetchone()
        return int(row[0]) if row else 0

    def inbox(self, scope: RunScope, after: int | None = None) -> list[InboxRow]:
        """Return this caller's settled runs past the acknowledged cursor, or past after."""
        floor = self.acked(scope) if after is None else after
        rows = self._conn.execute("""
            SELECT done_seq, run_id, stream, state FROM runs
            WHERE caller = ? AND generation = ? AND done_seq > ? ORDER BY done_seq
        """, (scope.caller, scope.generation, floor)).fetchall()
        return [InboxRow(r[0], r[1], r[2], r[3],
                         "read the result" if r[3] == "completed" else "inspect the stream before resubmitting")
                for r in rows]

    def ack(self, scope: RunScope, cursor: int) -> int:
        """Advance the durable cursor; it never moves backward or past this caller's highest settled sequence."""
        with self._conn:
            top = self._conn.execute(
                "SELECT COALESCE(MAX(done_seq), 0) FROM runs WHERE caller = ? AND generation = ?",
                (scope.caller, scope.generation),
            ).fetchone()[0]
            if cursor > top:
                raise ValueError(f"cursor {cursor} is past the highest settled sequence {top}")
            self._conn.execute("""
                INSERT INTO run_cursors (caller, generation, acked) VALUES (?, ?, ?)
                ON CONFLICT (caller, generation) DO UPDATE SET acked = MAX(acked, excluded.acked)
            """, (scope.caller, scope.generation, cursor))
        return self.acked(scope)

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

    def wait(self, seen: int, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while self.mark() == seen and time.monotonic() < deadline:
            time.sleep(0.05)


def await_inbox(store: RunStore, scope: RunScope, wake: Wake, after: int, timeout: float) -> list[InboxRow]:
    """Read committed rows, subscribe to the wake, then read again so no completion is missed."""
    mark = wake.mark()
    rows = store.inbox(scope, after)
    if rows:
        return rows
    wake.wait(mark, timeout)
    return store.inbox(scope, after)


class Launcher(Protocol):
    def __call__(self, claim: Claim, reserve: Callable[[int], bool]) -> tuple[int, str] | None:
        """Call reserve(invocation_id) before the provider starts; return (id, receipt_ref) once settled."""


def run_pending(
    store: RunStore, scope: RunScope, launch: Launcher, wake: Wake,
    owner_alive: Callable[[int | None, str | None], bool], receipt_for: Callable[[int], str | None],
) -> int:
    """Reconcile claims whose owner exited, then launch pending runs; return runs settled."""
    settled = 0
    for claim, owner, identity in store.claimed(scope):
        if owner_alive(owner, identity):
            continue
        receipt = None if claim.invocation_id is None else receipt_for(claim.invocation_id)
        if claim.invocation_id is not None and receipt is not None:
            settled += store.complete(claim, claim.invocation_id, receipt)
        elif store.recover(claim) and claim.invocation_id is not None:
            settled += 1
    for run_id in store.pending(scope):
        claim = store.claim(scope, run_id, os.getpid(), capture_process_identity(os.getpid()))
        if claim is None:
            continue
        # An exception leaves the claim for owner-exit reconciliation: the provider may have started.
        result = launch(claim, lambda invocation, held=claim: store.reserve_invocation(held, invocation))
        if result is not None and store.complete(claim, result[0], result[1]):
            settled += 1
    if settled:
        wake.signal()
    return settled
