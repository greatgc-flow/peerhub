"""Durable follow-up queue for a busy stream.

Stage prompt snapshots per (caller, workspace generation). Staging, listing and
cancelling unclaimed entries touch only this table and spend no quota. Claim
the eligible FIFO prefix of one stream as a single resume batch inside the same
transaction as the stream claim that direct asks acquire. A direct ask that wins
leaves every entry pending. Taint, uncertainty or a changed stream generation
holds entries with their text intact. A claimed batch with a reserved invocation
is never replayed: recover turns it into a hold for E1 reconciliation.
"""

from collections.abc import Callable
from dataclasses import dataclass
import sqlite3
from uuid import uuid4

from peerhub.core.schema_version import SchemaVersionError, future_schema_message

# The queue lives in its own database; this version is independent of the Core schema.
SCHEMA_VERSION = 1

# E1 seam: the worker wake. Called after every committed enqueue and release.
WorkerWake = Callable[[str], None]

_COLUMNS = "queue_id, stream, state, seq, allow_heavy, hold_reason, prompt"


@dataclass(frozen=True)
class FollowupScope:
    caller: str
    generation: str


@dataclass(frozen=True)
class Entry:
    queue_id: str
    stream: str
    state: str
    seq: int
    allow_heavy: bool
    hold_reason: str | None
    prompt: str | None = None


@dataclass(frozen=True)
class Batch:
    scope: FollowupScope
    batch_id: str
    stream: str
    entries: tuple[Entry, ...]

    @property
    def prompt(self) -> str:
        return "\n\n".join(str(entry.prompt) for entry in self.entries)


@dataclass(frozen=True)
class ClaimResult:
    batch: Batch | None
    held_reason: str | None = None


def _entry(row: tuple[object, ...], with_prompt: bool) -> Entry:
    return Entry(str(row[0]), str(row[1]), str(row[2]), int(str(row[3])), bool(row[4]),
                 None if row[5] is None else str(row[5]), str(row[6]) if with_prompt else None)


class FollowupStore:
    """Use a dedicated database and an idle connection."""

    def __init__(self, conn: sqlite3.Connection, wake: WorkerWake | None = None) -> None:
        self._conn = conn
        self._wake = wake
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(version, SCHEMA_VERSION))
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS followups (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    caller TEXT NOT NULL,
                    generation TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    queue_id TEXT NOT NULL UNIQUE,
                    stream TEXT NOT NULL,
                    stream_generation TEXT NOT NULL,
                    predecessor TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    allow_heavy INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    batch_id TEXT,
                    invocation_id INTEGER,
                    hold_reason TEXT,
                    prompt_ref TEXT,
                    receipt_ref TEXT,
                    UNIQUE (caller, generation, request_key)
                )
            """)
            # Migration steps: version 0 -> 1 is the table above; later steps gate on `version` here.
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def stage(
        self, scope: FollowupScope, request_key: str, stream: str, stream_generation: str,
        predecessor: str, prompt: str, *, allow_heavy: bool = False,
    ) -> str:
        """Commit the snapshot, then wake the worker. Retrying a request key returns its entry."""
        binding = (stream, stream_generation, predecessor, prompt, int(allow_heavy))
        with self._conn:
            self._conn.execute("""
                INSERT INTO followups (caller, generation, request_key, queue_id, stream,
                    stream_generation, predecessor, prompt, allow_heavy)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (caller, generation, request_key) DO NOTHING
            """, (scope.caller, scope.generation, request_key, uuid4().hex, *binding))
            row = self._conn.execute("""
                SELECT queue_id, stream, stream_generation, predecessor, prompt, allow_heavy FROM followups
                WHERE caller = ? AND generation = ? AND request_key = ?
            """, (scope.caller, scope.generation, request_key)).fetchone()
        if tuple(row[1:]) != binding:
            raise ValueError("request key already binds a different follow-up")
        self._notify(stream)
        return str(row[0])

    def entries(self, scope: FollowupScope, stream: str, *, with_prompt: bool = False) -> list[Entry]:
        """List unsettled entries in FIFO order. Prompt text is opt-in for the owner."""
        rows = self._conn.execute(f"""
            SELECT {_COLUMNS} FROM followups
            WHERE caller = ? AND generation = ? AND stream = ? AND state IN ('pending', 'claimed', 'held')
            ORDER BY seq
        """, (scope.caller, scope.generation, stream)).fetchall()
        return [_entry(row, with_prompt) for row in rows]

    def cancel(self, scope: FollowupScope, queue_id: str) -> bool:
        """Win only while unclaimed. Claim and cancel race on the same state transition.

        An entry with a reserved invocation may already have been delivered: refuse it.
        """
        with self._conn:
            return self._conn.execute("""
                UPDATE followups SET state = 'cancelled'
                WHERE caller = ? AND generation = ? AND queue_id = ? AND state IN ('pending', 'held')
                  AND invocation_id IS NULL
            """, (scope.caller, scope.generation, queue_id)).rowcount == 1

    def hold_stream(self, scope: FollowupScope, stream: str, reason: str) -> int:
        """Retain pending entries after taint or uncertainty. Never converts them to a turn."""
        with self._conn:
            return self._conn.execute("""
                UPDATE followups SET state = 'held', hold_reason = ?
                WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
            """, (reason, scope.caller, scope.generation, stream)).rowcount

    def hold_batch(self, batch: Batch, reason: str) -> int:
        """Move a claimed batch whose turn ended tainted or uncertain to held. Text and invocation stay."""
        with self._conn:
            return self._conn.execute("""
                UPDATE followups SET state = 'held', hold_reason = ?
                WHERE batch_id = ? AND state = 'claimed'
            """, (reason, batch.batch_id)).rowcount

    def claim_prefix(
        self, scope: FollowupScope, stream: str, stream_generation: str,
        acquire_stream: Callable[[], bool], *, heavy: bool = False,
    ) -> ClaimResult:
        """Claim the eligible FIFO prefix with the stream claim, or leave all entries pending.

        acquire_stream runs inside the queue transaction and returns False when a
        direct ask holds the stream; the rollback leaves every entry pending.
        """
        with self._conn:
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            blocker = self._conn.execute("""
                SELECT state, hold_reason FROM followups
                WHERE caller = ? AND generation = ? AND stream = ? AND state IN ('held', 'claimed')
                ORDER BY seq LIMIT 1
            """, (scope.caller, scope.generation, stream)).fetchone()
            if blocker is not None:  # per-stream FIFO: an unsettled head blocks everything behind it
                return ClaimResult(None, blocker[1] or "batch_in_flight")
            rows = self._conn.execute("""
                SELECT queue_id, stream_generation, allow_heavy FROM followups
                WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
                ORDER BY seq
            """, (scope.caller, scope.generation, stream)).fetchall()
            if any(row[1] != stream_generation for row in rows):
                self._conn.execute("""
                    UPDATE followups SET state = 'held', hold_reason = 'stream_generation_changed'
                    WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
                """, (scope.caller, scope.generation, stream))
                return ClaimResult(None, "stream_generation_changed")
            prefix: list[str] = []
            for queue_id, _, allow_heavy in rows:
                if heavy and not allow_heavy:
                    break
                prefix.append(queue_id)
            if not prefix:
                return ClaimResult(None, "heavy_consent_required" if rows else None)
            if not acquire_stream():
                self._conn.rollback()
                return ClaimResult(None, "stream_busy")
            batch_id = uuid4().hex
            marks = ",".join("?" * len(prefix))
            self._conn.execute(
                f"UPDATE followups SET state = 'claimed', batch_id = ? WHERE queue_id IN ({marks})",
                (batch_id, *prefix),
            )
            claimed = self._conn.execute(
                f"SELECT {_COLUMNS} FROM followups WHERE batch_id = ? ORDER BY seq", (batch_id,),
            ).fetchall()
        entries = tuple(_entry(row, True) for row in claimed)
        return ClaimResult(Batch(scope, batch_id, stream, entries),
                           "heavy_consent_required" if len(prefix) < len(rows) else None)

    def reserve_invocation(self, batch: Batch, invocation_id: int) -> bool:
        """Commit the invocation before provider start so restart cannot replay."""
        with self._conn:
            return self._conn.execute("""
                UPDATE followups SET invocation_id = ?
                WHERE batch_id = ? AND state = 'claimed' AND invocation_id IS NULL
            """, (invocation_id, batch.batch_id)).rowcount == len(batch.entries)

    def settle(self, batch: Batch, invocation_id: int, prompt_ref: str, receipt_ref: str) -> bool:
        """Link every entry to the resulting prompt and terminal receipt."""
        with self._conn:
            return self._conn.execute("""
                UPDATE followups SET state = 'delivered', prompt_ref = ?, receipt_ref = ?
                WHERE batch_id = ? AND state = 'claimed' AND invocation_id = ?
            """, (prompt_ref, receipt_ref, batch.batch_id, invocation_id)).rowcount == len(batch.entries)

    def recover(self, scope: FollowupScope, stream: str) -> int:
        """After a restart, unstarted claims return to pending; started ones hold for reconciliation."""
        where = "caller = ? AND generation = ? AND stream = ? AND state = 'claimed'"
        args = (scope.caller, scope.generation, stream)
        with self._conn:
            held = self._conn.execute(
                f"UPDATE followups SET state = 'held', hold_reason = 'started_unreconciled' "
                f"WHERE {where} AND invocation_id IS NOT NULL", args).rowcount
            released = self._conn.execute(
                f"UPDATE followups SET state = 'pending', batch_id = NULL "
                f"WHERE {where} AND invocation_id IS NULL", args).rowcount
        if released:
            self._notify(stream)
        return held + released

    def _notify(self, stream: str) -> None:
        if self._wake is not None:
            self._wake(stream)
