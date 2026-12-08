"""Qualification run store.

Resolve run IDs within (caller, workspace generation). A process-lifetime
claim carries a fence that reserve_invocation, complete and recover must match. Commit the
bridge invocation ID before launch. Settle with its terminal receipt locator
via complete, then read the result via completion. After proving the owner
exited, reconcile any matching receipt before calling recover. Only a claim
without a reserved invocation can return to pending.
"""

from dataclasses import dataclass
import sqlite3
import time
from typing import Literal
from uuid import uuid4


INBOX_PAGE_SIZE = 64
INBOX_MAX_WAIT_SECONDS = 30
_INBOX_POLL_SECONDS = 0.1
_NEXT_SEQUENCE = "(SELECT COALESCE(MAX(done_seq), 0) + 1 FROM runs)"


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
        row = self._conn.execute("""
            SELECT done_seq FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND done_seq IS NOT NULL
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
                    PRIMARY KEY (caller, generation, request_key)
                )
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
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

    def claim(self, scope: RunScope, run_id: str) -> Claim | None:
        with self._conn:
            row = self._conn.execute("""
                UPDATE runs SET state = 'claimed', fence = fence + 1
                WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'pending'
                RETURNING fence, stream, ask_json
            """, (scope.caller, scope.generation, run_id)).fetchone()
            return Claim(scope, run_id, row[0], row[1], row[2], None) if row else None

    def active_claim(self, scope: RunScope, run_id: str) -> Claim | None:
        row = self._conn.execute("""
            SELECT fence, stream, ask_json, invocation_id FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'claimed'
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return Claim(scope, run_id, row[0], row[1], row[2], row[3]) if row else None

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
        """Advance only to an existing settled run owned by the same caller and generation."""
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
