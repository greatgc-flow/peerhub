"""Durable follow-up queue for a busy stream.

Stage prompt snapshots per (caller, workspace generation). Staging, listing and
cancelling unclaimed entries touch only this table and spend no quota. The
qualification helper batches an eligible FIFO prefix under its queue transaction
and consults a caller-provided stream claim. Production admission still requires
a joint bridge/queue transaction. A direct ask that wins leaves entries pending. Taint, uncertainty or a changed stream generation
holds entries with their text intact. A claimed batch with a reserved invocation
is never replayed: recover turns it into a hold for E1 reconciliation.
"""

from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import sqlite3
from uuid import uuid4

from peerhub.core.schema_version import SchemaVersionError, future_schema_message

# The queue lives in its own database; this version is independent of the Core schema.
SCHEMA_VERSION = 2
BATCH_ENTRY_LIMIT = 32
BATCH_UTF8_LIMIT = 65_536
_BATCH_SEPARATOR = "\n\n"

# E1 seam: the worker wake. Called after every committed enqueue and release.
WorkerWake = Callable[[str], None]

_COLUMNS = "queue_id, stream, state, seq, allow_heavy, hold_reason, prompt, revision, prompt_ref, receipt_ref"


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
    revision: int = 0
    prompt_ref: str | None = None
    receipt_ref: str | None = None


@dataclass(frozen=True)
class Batch:
    scope: FollowupScope
    batch_id: str
    stream: str
    entries: tuple[Entry, ...]

    @property
    def prompt(self) -> str:
        return _BATCH_SEPARATOR.join(str(entry.prompt) for entry in self.entries)


@dataclass(frozen=True)
class ClaimResult:
    batch: Batch | None
    held_reason: str | None = None


def _entry(row: tuple[object, ...], with_prompt: bool) -> Entry:
    return Entry(str(row[0]), str(row[1]), str(row[2]), int(str(row[3])), bool(row[4]),
                 None if row[5] is None else str(row[5]), str(row[6]) if with_prompt else None,
                 int(str(row[7])), None if row[8] is None else str(row[8]), None if row[9] is None else str(row[9]))


@contextmanager
def _write_transaction(conn: sqlite3.Connection) -> Generator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        if conn.in_transaction:
            conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


class FollowupStore:
    """Use a dedicated database and an idle connection."""

    def __init__(self, conn: sqlite3.Connection, wake: WorkerWake | None = None) -> None:
        self._conn = conn
        self._wake = wake
        with _write_transaction(conn):
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(version, SCHEMA_VERSION))
            if version == 0:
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
            if version < SCHEMA_VERSION:
                conn.execute("ALTER TABLE followups ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
                conn.execute("""
                    CREATE TABLE followup_revisions (
                        queue_id TEXT NOT NULL REFERENCES followups(queue_id),
                        caller TEXT NOT NULL,
                        generation TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        request_key TEXT NOT NULL,
                        prompt_digest BLOB NOT NULL,
                        allow_heavy INTEGER NOT NULL,
                        prior_prompt TEXT NOT NULL,
                        prior_allow_heavy INTEGER NOT NULL,
                        PRIMARY KEY (queue_id, revision),
                        UNIQUE (caller, generation, request_key)
                    )
                """)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def stage(
        self, scope: FollowupScope, request_key: str, stream: str, stream_generation: str,
        predecessor: str, prompt: str, *, allow_heavy: bool = False,
    ) -> str:
        """Commit the snapshot, then wake the worker. Retrying a request key returns its entry."""
        binding = (stream, stream_generation, predecessor, prompt, int(allow_heavy))
        with self._conn:
            if len(prompt.encode("utf-8")) <= BATCH_UTF8_LIMIT:
                self._conn.execute("""
                    INSERT INTO followups (caller, generation, request_key, queue_id, stream,
                        stream_generation, predecessor, prompt, allow_heavy)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (caller, generation, request_key) DO NOTHING
                """, (scope.caller, scope.generation, request_key, uuid4().hex, *binding))
            row = self._conn.execute("""
                SELECT f.queue_id, f.stream, f.stream_generation, f.predecessor,
                    COALESCE(r.prior_prompt, f.prompt), COALESCE(r.prior_allow_heavy, f.allow_heavy)
                FROM followups f LEFT JOIN followup_revisions r ON r.queue_id = f.queue_id AND r.revision = 1
                WHERE f.caller = ? AND f.generation = ? AND f.request_key = ?
            """, (scope.caller, scope.generation, request_key)).fetchone()
        if row is None:
            raise ValueError(f"follow-up prompt exceeds {BATCH_UTF8_LIMIT} UTF-8 bytes")
        if tuple(row[1:]) != binding:
            raise ValueError("request key already binds a different follow-up")
        self._notify(stream)
        return str(row[0])

    def revise(
        self, scope: FollowupScope, queue_id: str, request_key: str, expected_revision: int,
        prompt: str, *, allow_heavy: bool,
    ) -> int | None:
        """Revise a pending entry once per request key and keep its original FIFO position."""
        prompt_bytes = prompt.encode("utf-8")
        if len(prompt_bytes) > BATCH_UTF8_LIMIT:
            raise ValueError(f"follow-up prompt exceeds {BATCH_UTF8_LIMIT} UTF-8 bytes")
        revision = expected_revision + 1
        digest = sha256(prompt_bytes).digest()
        consent = int(allow_heavy)
        with _write_transaction(self._conn):
            row = self._conn.execute("""
                SELECT stream, state, revision, prompt, allow_heavy FROM followups
                WHERE caller = ? AND generation = ? AND queue_id = ?
            """, (scope.caller, scope.generation, queue_id)).fetchone()
            if row is None:
                return None
            applied = self._conn.execute("""
                SELECT queue_id, revision, prompt_digest, allow_heavy FROM followup_revisions
                WHERE caller = ? AND generation = ? AND request_key = ?
            """, (scope.caller, scope.generation, request_key)).fetchone()
            if applied is not None:
                if tuple(applied) != (queue_id, revision, digest, consent):
                    raise ValueError("request key already binds a different revision")
                return revision
            stream, state, current, prior_prompt, prior_consent = row
            if state != "pending" or current != expected_revision:
                return None
            self._conn.execute("""
                UPDATE followups SET prompt = ?, allow_heavy = ?, revision = ? WHERE queue_id = ?
            """, (prompt, consent, revision, queue_id))
            self._conn.execute("""
                INSERT INTO followup_revisions (queue_id, caller, generation, revision, request_key, prompt_digest,
                    allow_heavy, prior_prompt, prior_allow_heavy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (queue_id, scope.caller, scope.generation, revision, request_key, digest, consent, prior_prompt, prior_consent))
        self._notify(stream)
        return revision

    def entries(self, scope: FollowupScope, stream: str, *, with_prompt: bool = False) -> list[Entry]:
        """List unsettled entries in FIFO order. Prompt text is opt-in for the owner."""
        rows = self._conn.execute(f"""
            SELECT {_COLUMNS} FROM followups
            WHERE caller = ? AND generation = ? AND stream = ? AND state IN ('pending', 'claimed', 'held')
            ORDER BY seq
        """, (scope.caller, scope.generation, stream)).fetchall()
        return [_entry(row, with_prompt) for row in rows]

    def inspect(self, scope: FollowupScope, queue_id: str, *, with_prompt: bool = False) -> Entry | None:
        """Read one scoped entry, including an already delivered or cancelled entry."""
        row = self._conn.execute(f"""
            SELECT {_COLUMNS} FROM followups WHERE caller = ? AND generation = ? AND queue_id = ?
        """, (scope.caller, scope.generation, queue_id)).fetchone()
        return _entry(row, with_prompt) if row is not None else None

    def cancel(self, scope: FollowupScope, queue_id: str, *, expected_revision: int = 0) -> bool:
        """Cancel an unclaimed entry at the expected revision. Legacy calls target revision zero.

        An entry with a reserved invocation may already have been delivered: refuse it.
        """
        with self._conn:
            return self._conn.execute("""
                UPDATE followups SET state = 'cancelled'
                WHERE caller = ? AND generation = ? AND queue_id = ? AND state IN ('pending', 'held')
                  AND invocation_id IS NULL AND revision = ?
            """, (scope.caller, scope.generation, queue_id, expected_revision)).rowcount == 1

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
        with _write_transaction(self._conn):
            blocker = self._conn.execute("""
                SELECT state, hold_reason FROM followups
                WHERE caller = ? AND generation = ? AND stream = ? AND state IN ('held', 'claimed')
                ORDER BY seq LIMIT 1
            """, (scope.caller, scope.generation, stream)).fetchone()
            if blocker is not None:  # per-stream FIFO: an unsettled head blocks everything behind it
                return ClaimResult(None, blocker[1] or "batch_in_flight")
            changed = self._conn.execute("""
                SELECT 1 FROM followups
                WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
                  AND stream_generation != ? LIMIT 1
            """, (scope.caller, scope.generation, stream, stream_generation)).fetchone()
            if changed:
                self._conn.execute("""
                    UPDATE followups SET state = 'held', hold_reason = 'stream_generation_changed'
                    WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
                """, (scope.caller, scope.generation, stream))
                return ClaimResult(None, "stream_generation_changed")
            # SQLite may encode text as UTF-8 or UTF-16. Any valid prompt that
            # fits the UTF-8 budget occupies at most twice that budget on disk.
            rows = self._conn.execute("""
                SELECT queue_id, allow_heavy,
                       CASE WHEN length(CAST(prompt AS BLOB)) <= ? THEN prompt END
                FROM followups
                WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
                ORDER BY seq LIMIT ?
            """, (2 * BATCH_UTF8_LIMIT, scope.caller, scope.generation, stream, BATCH_ENTRY_LIMIT))
            prefix: list[str] = []
            size = 0
            blocked = None
            with closing(rows):
                for queue_id, allow_heavy, prompt in rows:
                    prompt_size = len(prompt.encode("utf-8")) if prompt is not None else BATCH_UTF8_LIMIT + 1
                    if prompt_size > BATCH_UTF8_LIMIT and not prefix:
                        self._conn.execute("""
                            UPDATE followups SET state = 'held', hold_reason = 'prompt_too_large'
                            WHERE queue_id = ?
                        """, (queue_id,))
                        blocked = "prompt_too_large"
                        break
                    if heavy and not allow_heavy:
                        blocked = "heavy_consent_required"
                        break
                    cost = prompt_size + (len(_BATCH_SEPARATOR) if prefix else 0)
                    if size + cost > BATCH_UTF8_LIMIT:
                        break
                    size += cost
                    prefix.append(queue_id)
            if not prefix:
                return ClaimResult(None, blocked)
            if not acquire_stream():
                self._conn.execute("ROLLBACK")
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
        return ClaimResult(Batch(scope, batch_id, stream, entries), blocked)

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
