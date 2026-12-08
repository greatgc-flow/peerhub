"""Durable follow-up queue for a busy stream (extension-owned tables, schema 3, frozen).

Stage prompt snapshots per (caller, workspace generation). Staging, listing,
revising and cancelling touch only these tables and spend no quota. A claim takes
an eligible FIFO prefix as one resume batch. A direct ask that wins leaves entries
pending. Taint, uncertainty or a changed stream generation holds entries with their
text intact. A claimed batch with a reserved invocation is never replayed: recover
turns it into a hold for reconciliation.

Transaction contract
    The module-level ``*_sql`` helpers take a caller-owned connection inside an open
    writer transaction. They never BEGIN, COMMIT or ROLLBACK. A helper may raise
    after a partial write (for example a failed audit insert), so the caller must
    roll back its transaction on any exception. Production runs them inside the bridge writer transaction
    (``ClaimStore.acquire(prepare=...)``), so the prefix claim and the stream claim
    commit or roll back together. ``FollowupStore`` is the dedicated-database
    wrapper: it owns ``BEGIN IMMEDIATE``/``COMMIT`` per call and wakes the worker
    after commit.

Version marker
    ``followup_schema`` holds the extension-owned version. The helpers never read or
    write ``PRAGMA user_version``, so the tables can live beside Core schema v4. Only
    ``FollowupStore`` also stamps ``user_version`` on its dedicated file, so an older
    dedicated-store build refuses a newer file. Layouts 1 and 2 (dedicated stores
    without the marker) are recognised by structure and upgraded additively in one
    transaction: prompts, IDs, scope, predecessor and FIFO ``seq`` stay as stored,
    and unknown history stays NULL with ``legacy_note = 'legacy_not_recorded'``. A
    newer marker is refused before any DDL.

Schema 3 (times are UTC epoch seconds; NULL means not recorded)
    followups: one row per queued message.
        seq INTEGER PK AUTOINCREMENT, stable FIFO order and list cursor;
        queue_id TEXT UNIQUE; caller, generation TEXT (caller identity, workspace
        generation); request_key TEXT, UNIQUE (caller, generation, request_key);
        store_lineage TEXT; stream, stream_generation TEXT; predecessor TEXT, the
        immutable enqueue anchor turn; anchor_receipt TEXT.
        Original submission: submission BLOB (canonical JSON, UTF-8),
        submission_digest BLOB (SHA-256 of submission), original_prompt_digest
        BLOB, peer_id, binding, model, effort, mode, grant_fingerprint TEXT.
        Current revision: prompt TEXT, prompt_digest BLOB, allow_heavy INTEGER,
        revision INTEGER, created_at, updated_at REAL.
        State: state TEXT (pending | claimed | held | delivered | cancelled),
        hold_reason TEXT, legacy_note TEXT.
        Claim link: batch_id TEXT, dispatch_frontier TEXT, claimed_at REAL,
        invocation_id INTEGER, delivery_id TEXT.
        Terminal receipt: prompt_ref, receipt_ref, locator TEXT, delivered_at
        (proven delivery), observed_at REAL (observed completion or cancel).
    followup_revisions: audit, PK (queue_id, revision), UNIQUE (caller,
        generation, request_key); prompt_digest BLOB and allow_heavy of the new
        revision, prior_prompt TEXT and prior_allow_heavy INTEGER, revised_at REAL.
    followup_batches: batch_id TEXT PK; caller, generation, stream,
        stream_generation TEXT; members TEXT (JSON [[queue_id, revision], ...] in
        FIFO order); frontier TEXT (dispatch predecessor); claim_fence, evidence
        TEXT (caller-supplied, opaque); claimed_at REAL; invocation_id INTEGER,
        delivery_id TEXT; state TEXT (claimed | reserved | held | released |
        delivered).
    followup_frontiers: PK (caller, generation, stream); stream_generation,
        frontier, frontier_receipt TEXT; version INTEGER; updated_at REAL. The
        dispatch frontier is compared-and-swapped, separate from each anchor.
    followup_imports: PK (source_db_identity, source_queue_id); queue_id TEXT
        UNIQUE; source_snapshot_digest, source_row_digest, migration_prompt_digest
        BLOB; imported_at REAL; receipt TEXT. Written only by an explicit import.
    followup_schema: singleton (id = 1) version INTEGER.
"""

from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3
import time
from typing import Any
from uuid import uuid4

from peerhub.core.schema_version import SchemaVersionError, future_schema_message

SCHEMA_VERSION = 3
BATCH_ENTRY_LIMIT = 32
BATCH_UTF8_LIMIT = 65_536
PAGE_LIMIT = 100
LEGACY_NOT_RECORDED = "legacy_not_recorded"
_BATCH_SEPARATOR = "\n\n"
_UNSETTLED = ("pending", "claimed", "held")

# E1 seam: the worker wake. Called after every committed enqueue and release.
WorkerWake = Callable[[str], None]
# Per-entry admission recheck: None admits the entry, a reason stops the prefix there.
Admit = Callable[["Entry"], str | None]

_FIELDS = (
    "queue_id", "stream", "state", "seq", "allow_heavy", "hold_reason", "prompt", "revision", "prompt_ref",
    "receipt_ref", "stream_generation", "predecessor", "created_at", "updated_at", "batch_id", "invocation_id",
    "locator", "delivered_at", "legacy_note", "submission_digest",
)
_COLUMNS = ", ".join(_FIELDS)

_V1_DDL = """
    CREATE TABLE followups (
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
"""
_V2_DDL = (
    "ALTER TABLE followups ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
    """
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
    """,
)
_V3_COLUMNS = (
    "store_lineage TEXT", "anchor_receipt TEXT", "submission BLOB", "submission_digest BLOB",
    "original_prompt_digest BLOB", "peer_id TEXT", "binding TEXT", "model TEXT", "effort TEXT", "mode TEXT",
    "grant_fingerprint TEXT", "prompt_digest BLOB", "created_at REAL", "updated_at REAL", "legacy_note TEXT",
    "dispatch_frontier TEXT", "claimed_at REAL", "delivery_id TEXT", "locator TEXT", "delivered_at REAL",
    "observed_at REAL",
)
_V3_DDL = (
    *(f"ALTER TABLE followups ADD COLUMN {column}" for column in _V3_COLUMNS),
    "ALTER TABLE followup_revisions ADD COLUMN revised_at REAL",
    f"UPDATE followups SET legacy_note = '{LEGACY_NOT_RECORDED}'",
    "CREATE INDEX followups_scope_stream ON followups (caller, generation, stream, state, seq)",
    "CREATE INDEX followups_batch ON followups (batch_id)",
    """
    CREATE TABLE followup_batches (
        batch_id TEXT PRIMARY KEY,
        caller TEXT NOT NULL,
        generation TEXT NOT NULL,
        stream TEXT NOT NULL,
        stream_generation TEXT NOT NULL,
        members TEXT NOT NULL,
        frontier TEXT,
        claim_fence TEXT,
        evidence TEXT,
        claimed_at REAL NOT NULL,
        invocation_id INTEGER,
        delivery_id TEXT,
        state TEXT NOT NULL DEFAULT 'claimed'
    )
    """,
    """
    CREATE TABLE followup_frontiers (
        caller TEXT NOT NULL,
        generation TEXT NOT NULL,
        stream TEXT NOT NULL,
        stream_generation TEXT NOT NULL,
        frontier TEXT NOT NULL,
        frontier_receipt TEXT,
        version INTEGER NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (caller, generation, stream)
    )
    """,
    """
    CREATE TABLE followup_imports (
        source_db_identity TEXT NOT NULL,
        source_queue_id TEXT NOT NULL,
        queue_id TEXT NOT NULL UNIQUE REFERENCES followups(queue_id),
        source_snapshot_digest BLOB NOT NULL,
        source_row_digest BLOB NOT NULL,
        migration_prompt_digest BLOB NOT NULL,
        imported_at REAL NOT NULL,
        receipt TEXT,
        PRIMARY KEY (source_db_identity, source_queue_id)
    )
    """,
    "CREATE TABLE followup_schema (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)",
)


@dataclass(frozen=True)
class FollowupScope:
    caller: str
    generation: str


@dataclass(frozen=True)
class Submission:
    """Immutable original intent beyond scope, stream, anchor and prompt. Unknown facts stay None."""

    store_lineage: str | None = None
    anchor_receipt: str | None = None
    peer_id: str | None = None
    binding: str | None = None
    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    grants: tuple[str, ...] = ()
    grant_fingerprint: str | None = None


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
    stream_generation: str | None = None
    anchor: str | None = None
    created_at: float | None = None
    updated_at: float | None = None
    batch_id: str | None = None
    invocation_id: int | None = None
    locator: str | None = None
    delivered_at: float | None = None
    legacy_note: str | None = None
    submission_digest: bytes | None = None


@dataclass(frozen=True)
class Page:
    entries: tuple[Entry, ...]
    next_after: int | None  # pass as after_seq for the next page; None when this page is the last


@dataclass(frozen=True)
class Frontier:
    stream_generation: str
    frontier: str
    receipt: str | None
    version: int


@dataclass(frozen=True)
class Batch:
    scope: FollowupScope
    batch_id: str
    stream: str
    entries: tuple[Entry, ...]
    frontier: str | None = None

    @property
    def prompt(self) -> str:
        return _BATCH_SEPARATOR.join(str(entry.prompt) for entry in self.entries)


@dataclass(frozen=True)
class ClaimResult:
    batch: Batch | None
    held_reason: str | None = None


def _opt(value: Any, kind: Callable[[Any], Any]) -> Any:
    return None if value is None else kind(value)


def _entry(row: Sequence[Any], with_prompt: bool) -> Entry:
    return Entry(
        str(row[0]), str(row[1]), str(row[2]), int(row[3]), bool(row[4]), _opt(row[5], str),
        str(row[6]) if with_prompt and row[6] is not None else None, int(row[7]), _opt(row[8], str),
        _opt(row[9], str), _opt(row[10], str), _opt(row[11], str), _opt(row[12], float), _opt(row[13], float),
        _opt(row[14], str), _opt(row[15], int), _opt(row[16], str), _opt(row[17], float), _opt(row[18], str),
        _opt(row[19], bytes),
    )


def _digest(text: str) -> bytes:
    return sha256(text.encode("utf-8")).digest()


def _check_size(prompt: str) -> None:
    if len(prompt.encode("utf-8")) > BATCH_UTF8_LIMIT:
        raise ValueError(f"follow-up prompt exceeds {BATCH_UTF8_LIMIT} UTF-8 bytes")


def canonical_submission(
    scope: FollowupScope, stream: str, stream_generation: str, anchor: str, prompt: str, allow_heavy: bool,
    submission: Submission,
) -> bytes:
    """Return the canonical original-submission bytes; their SHA-256 is the retry identity."""
    body = {
        "v": 1, "caller": scope.caller, "generation": scope.generation, "store_lineage": submission.store_lineage,
        "stream": stream, "stream_generation": stream_generation, "anchor": anchor,
        "anchor_receipt": submission.anchor_receipt, "prompt_sha256": _digest(prompt).hex(),
        "allow_heavy": allow_heavy, "peer_id": submission.peer_id, "binding": submission.binding,
        "model": submission.model, "effort": submission.effort, "mode": submission.mode,
        "grants": sorted(submission.grants), "grant_fingerprint": submission.grant_fingerprint,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def schema_layout(conn: sqlite3.Connection) -> int:
    """Read the queue layout without writing: 0 absent, 1 or 2 legacy dedicated store, else the marker."""
    tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "followup_schema" in tables:
        row = conn.execute("SELECT version FROM followup_schema WHERE id = 1").fetchone()
        if row is None:
            raise SchemaVersionError("follow-up queue version marker is empty: nothing was changed")
        return int(row[0])
    if "followups" not in tables:
        return 0
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(followups)")}
    if "revision" not in columns:
        return 1
    if "followup_revisions" in tables:
        return 2
    raise SchemaVersionError("unrecognised follow-up queue layout without a version marker: nothing was changed")


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create or upgrade the queue tables inside the caller's writer transaction."""
    layout = schema_layout(conn)
    if layout > SCHEMA_VERSION:
        raise SchemaVersionError("follow-up queue " + future_schema_message(layout, SCHEMA_VERSION))
    if layout == SCHEMA_VERSION:
        return
    if layout == 0:
        conn.execute(_V1_DDL)
    for statement in (*(_V2_DDL if layout < 2 else ()), *_V3_DDL):
        conn.execute(statement)
    conn.execute("INSERT INTO followup_schema (id, version) VALUES (1, ?)", (SCHEMA_VERSION,))


def stage_sql(
    conn: sqlite3.Connection, scope: FollowupScope, request_key: str, stream: str, stream_generation: str,
    anchor: str, prompt: str, *, allow_heavy: bool = False, submission: Submission | None = None, now: float,
) -> str:
    """Insert the snapshot or return the entry the request key already binds to the same original submission."""
    facts = submission or Submission()
    body = canonical_submission(scope, stream, stream_generation, anchor, prompt, allow_heavy, facts)
    digest = sha256(body).digest()
    row = conn.execute("""
        SELECT f.queue_id, f.submission_digest, f.stream, f.stream_generation, f.predecessor,
            COALESCE(r.prior_prompt, f.prompt), COALESCE(r.prior_allow_heavy, f.allow_heavy)
        FROM followups f LEFT JOIN followup_revisions r ON r.queue_id = f.queue_id AND r.revision = 1
        WHERE f.caller = ? AND f.generation = ? AND f.request_key = ?
    """, (scope.caller, scope.generation, request_key)).fetchone()
    if row is not None:
        if row[1] is not None:
            same = bytes(row[1]) == digest
        else:  # a legacy row recorded only these facts
            same = submission in (None, Submission()) and tuple(row[2:]) == (
                stream, stream_generation, anchor, prompt, int(allow_heavy))
        if not same:
            raise ValueError("request key already binds a different follow-up")
        return str(row[0])
    _check_size(prompt)
    queue_id = uuid4().hex
    prompt_digest = _digest(prompt)
    conn.execute("""
        INSERT INTO followups (caller, generation, request_key, queue_id, stream, stream_generation, predecessor,
            prompt, allow_heavy, store_lineage, anchor_receipt, submission, submission_digest, original_prompt_digest,
            peer_id, binding, model, effort, mode, grant_fingerprint, prompt_digest, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (scope.caller, scope.generation, request_key, queue_id, stream, stream_generation, anchor, prompt,
          int(allow_heavy), facts.store_lineage, facts.anchor_receipt, body, digest, prompt_digest, facts.peer_id,
          facts.binding, facts.model, facts.effort, facts.mode, facts.grant_fingerprint, prompt_digest, now, now))
    return queue_id


def revise_sql(
    conn: sqlite3.Connection, scope: FollowupScope, queue_id: str, request_key: str, expected_revision: int,
    prompt: str, *, allow_heavy: bool, now: float,
) -> int | None:
    """Apply one revision per request key at the expected pending revision. FIFO position stays."""
    _check_size(prompt)
    revision = expected_revision + 1
    digest = _digest(prompt)
    consent = int(allow_heavy)
    row = conn.execute("""
        SELECT state, revision, prompt, allow_heavy FROM followups
        WHERE caller = ? AND generation = ? AND queue_id = ?
    """, (scope.caller, scope.generation, queue_id)).fetchone()
    if row is None:
        return None
    applied = conn.execute("""
        SELECT queue_id, revision, prompt_digest, allow_heavy FROM followup_revisions
        WHERE caller = ? AND generation = ? AND request_key = ?
    """, (scope.caller, scope.generation, request_key)).fetchone()
    if applied is not None:
        if (str(applied[0]), int(applied[1]), bytes(applied[2]), int(applied[3])) != (queue_id, revision, digest, consent):
            raise ValueError("request key already binds a different revision")
        return revision
    state, current, prior_prompt, prior_consent = row
    if state != "pending" or current != expected_revision:
        return None
    conn.execute("""
        INSERT INTO followup_revisions (queue_id, caller, generation, revision, request_key, prompt_digest,
            allow_heavy, prior_prompt, prior_allow_heavy, revised_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (queue_id, scope.caller, scope.generation, revision, request_key, digest, consent, prior_prompt,
          prior_consent, now))
    conn.execute("""
        UPDATE followups SET prompt = ?, allow_heavy = ?, revision = ?, prompt_digest = ?, updated_at = ?
        WHERE queue_id = ?
    """, (prompt, consent, revision, digest, now, queue_id))
    return revision


def cancel_sql(
    conn: sqlite3.Connection, scope: FollowupScope, queue_id: str, *, expected_revision: int, now: float,
) -> bool:
    """Cancel an unclaimed entry at the expected revision. A reserved invocation refuses: it may have run."""
    return conn.execute("""
        UPDATE followups SET state = 'cancelled', observed_at = ?
        WHERE caller = ? AND generation = ? AND queue_id = ? AND state IN ('pending', 'held')
          AND invocation_id IS NULL AND revision = ?
    """, (now, scope.caller, scope.generation, queue_id, expected_revision)).rowcount == 1


def list_page_sql(
    conn: sqlite3.Connection, scope: FollowupScope, stream: str, *, after_seq: int = 0, limit: int = PAGE_LIMIT,
    include_terminal: bool = False, with_prompt: bool = False,
) -> Page:
    """Read one FIFO page after a seq cursor, at most PAGE_LIMIT rows. Prompt text is opt-in for the owner."""
    size = min(max(limit, 1), PAGE_LIMIT)
    states = "" if include_terminal else f"AND state IN {_UNSETTLED!r}"
    rows = conn.execute(f"""
        SELECT {_COLUMNS} FROM followups
        WHERE caller = ? AND generation = ? AND stream = ? AND seq > ? {states}
        ORDER BY seq LIMIT ?
    """, (scope.caller, scope.generation, stream, after_seq, size + 1)).fetchall()
    entries = tuple(_entry(row, with_prompt) for row in rows[:size])
    return Page(entries, entries[-1].seq if len(rows) > size else None)


def inspect_sql(conn: sqlite3.Connection, scope: FollowupScope, queue_id: str, *, with_prompt: bool = False) -> Entry | None:
    """Read one scoped entry in any state. Unknown and foreign IDs both return None."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM followups WHERE caller = ? AND generation = ? AND queue_id = ?",
                       (scope.caller, scope.generation, queue_id)).fetchone()
    return _entry(row, with_prompt) if row is not None else None


def hold_stream_sql(conn: sqlite3.Connection, scope: FollowupScope, stream: str, reason: str) -> int:
    """Retain pending entries after taint or uncertainty. Never converts them to a turn."""
    return conn.execute("""
        UPDATE followups SET state = 'held', hold_reason = ?
        WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
    """, (reason, scope.caller, scope.generation, stream)).rowcount


def hold_batch_sql(conn: sqlite3.Connection, batch: Batch, reason: str) -> int:
    """Move a claimed batch whose turn ended tainted or uncertain to held. Text and invocation stay."""
    held = conn.execute("UPDATE followups SET state = 'held', hold_reason = ? WHERE batch_id = ? AND state = 'claimed'",
                        (reason, batch.batch_id)).rowcount
    if held:
        conn.execute("UPDATE followup_batches SET state = 'held' WHERE batch_id = ?", (batch.batch_id,))
    return held


def read_frontier_sql(conn: sqlite3.Connection, scope: FollowupScope, stream: str) -> Frontier | None:
    row = conn.execute("""
        SELECT stream_generation, frontier, frontier_receipt, version FROM followup_frontiers
        WHERE caller = ? AND generation = ? AND stream = ?
    """, (scope.caller, scope.generation, stream)).fetchone()
    return None if row is None else Frontier(str(row[0]), str(row[1]), _opt(row[2], str), int(row[3]))


def advance_frontier_sql(
    conn: sqlite3.Connection, scope: FollowupScope, stream: str, stream_generation: str, *, expected: str | None,
    frontier: str, receipt: str | None, now: float,
) -> bool:
    """Compare-and-swap the dispatch frontier. Call only with verified terminal proof; anchors never change."""
    current = read_frontier_sql(conn, scope, stream)
    if (None if current is None else current.frontier) != expected:
        return False
    if current is None:
        conn.execute("""
            INSERT INTO followup_frontiers (caller, generation, stream, stream_generation, frontier, frontier_receipt,
                version, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
        """, (scope.caller, scope.generation, stream, stream_generation, frontier, receipt, now))
        return True
    return conn.execute("""
        UPDATE followup_frontiers SET stream_generation = ?, frontier = ?, frontier_receipt = ?, version = version + 1,
            updated_at = ?
        WHERE caller = ? AND generation = ? AND stream = ? AND version = ?
    """, (stream_generation, frontier, receipt, now, scope.caller, scope.generation, stream, current.version)).rowcount == 1


def claim_prefix_sql(
    conn: sqlite3.Connection, scope: FollowupScope, stream: str, stream_generation: str, *, now: float,
    heavy: bool = False, acquire_stream: Callable[[], bool] | None = None, admit: Admit | None = None,
    check_frontier: bool = False, expected_frontier: str | None = None, claim_fence: str | None = None,
    evidence: str | None = None,
) -> ClaimResult:
    """Claim the eligible bounded FIFO prefix present now, or leave every entry pending.

    A held or claimed head blocks the stream. Over-limit heads are held; HEAVY
    without consent or an ``admit`` reason ends the prefix without bypass. With
    ``check_frontier`` a frontier other than ``expected_frontier`` loses the CAS.
    ``acquire_stream`` (qualification only) runs before the first claim write; when
    it is None the caller's transaction owns the stream claim and rolls back both.
    """
    blocker = conn.execute("""
        SELECT hold_reason FROM followups
        WHERE caller = ? AND generation = ? AND stream = ? AND state IN ('held', 'claimed')
        ORDER BY seq LIMIT 1
    """, (scope.caller, scope.generation, stream)).fetchone()
    if blocker is not None:
        return ClaimResult(None, _opt(blocker[0], str) or "batch_in_flight")
    unsettled = (scope.caller, scope.generation, stream)
    if conn.execute("""
        SELECT 1 FROM followups
        WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending' AND stream_generation != ? LIMIT 1
    """, (*unsettled, stream_generation)).fetchone():
        hold_stream_sql(conn, scope, stream, "stream_generation_changed")
        return ClaimResult(None, "stream_generation_changed")
    current = read_frontier_sql(conn, scope, stream)
    frontier = None if current is None else current.frontier
    if check_frontier and frontier != expected_frontier:
        return ClaimResult(None, "frontier_changed")
    # SQLite may encode text as UTF-8 or UTF-16. Any valid prompt that fits the
    # UTF-8 budget occupies at most twice that budget on disk.
    guarded = ", ".join("CASE WHEN length(CAST(prompt AS BLOB)) <= ? THEN prompt END" if field == "prompt" else field
                        for field in _FIELDS)
    rows = conn.execute(f"""
        SELECT {guarded} FROM followups
        WHERE caller = ? AND generation = ? AND stream = ? AND state = 'pending'
        ORDER BY seq LIMIT ?
    """, (2 * BATCH_UTF8_LIMIT, *unsettled, BATCH_ENTRY_LIMIT))
    prefix: list[Entry] = []
    size = 0
    blocked = None
    with closing(rows):
        for row in rows:
            entry = _entry(row, True)
            prompt_size = len(entry.prompt.encode("utf-8")) if entry.prompt is not None else BATCH_UTF8_LIMIT + 1
            if prompt_size > BATCH_UTF8_LIMIT and not prefix:
                conn.execute("UPDATE followups SET state = 'held', hold_reason = 'prompt_too_large' WHERE queue_id = ?",
                             (entry.queue_id,))
                blocked = "prompt_too_large"
                break
            cost = prompt_size + (len(_BATCH_SEPARATOR) if prefix else 0)
            if size + cost > BATCH_UTF8_LIMIT:  # also stops before an oversized non-head prompt reaches admit
                break
            if heavy and not entry.allow_heavy:
                blocked = "heavy_consent_required"
                break
            if admit is not None and (blocked := admit(entry)) is not None:
                break
            size += cost
            prefix.append(entry)
    if not prefix:
        return ClaimResult(None, blocked)
    if acquire_stream is not None and not acquire_stream():
        return ClaimResult(None, "stream_busy")
    batch_id = uuid4().hex
    members = json.dumps([[entry.queue_id, entry.revision] for entry in prefix], separators=(",", ":"))
    conn.execute("""
        INSERT INTO followup_batches (batch_id, caller, generation, stream, stream_generation, members, frontier,
            claim_fence, evidence, claimed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (batch_id, scope.caller, scope.generation, stream, stream_generation, members, frontier, claim_fence,
          evidence, now))
    marks = ",".join("?" * len(prefix))
    conn.execute(
        f"UPDATE followups SET state = 'claimed', batch_id = ?, dispatch_frontier = ?, claimed_at = ? "
        f"WHERE queue_id IN ({marks})", (batch_id, frontier, now, *(entry.queue_id for entry in prefix)),
    )
    claimed = conn.execute(f"SELECT {_COLUMNS} FROM followups WHERE batch_id = ? ORDER BY seq", (batch_id,)).fetchall()
    return ClaimResult(Batch(scope, batch_id, stream, tuple(_entry(row, True) for row in claimed), frontier), blocked)


def _whole_batch(conn: sqlite3.Connection, batch: Batch, invocation: str, args: tuple[object, ...]) -> bool:
    """True when the claimed rows matching ``invocation`` are exactly the batch's entries in its scope."""
    rows = conn.execute(f"""
        SELECT queue_id FROM followups
        WHERE caller = ? AND generation = ? AND batch_id = ? AND state = 'claimed' AND invocation_id {invocation}
    """, (batch.scope.caller, batch.scope.generation, batch.batch_id, *args)).fetchall()
    return sorted(str(row[0]) for row in rows) == sorted(entry.queue_id for entry in batch.entries)


def reserve_invocation_sql(
    conn: sqlite3.Connection, batch: Batch, invocation_id: int, *, delivery_id: str | None = None,
) -> bool:
    """Record the invocation before provider start so a restart cannot replay. A stale or foreign batch writes nothing."""
    if not batch.entries or not _whole_batch(conn, batch, "IS NULL", ()):
        return False
    conn.execute("UPDATE followups SET invocation_id = ?, delivery_id = ? "
                 "WHERE batch_id = ? AND state = 'claimed' AND invocation_id IS NULL",
                 (invocation_id, delivery_id, batch.batch_id))
    conn.execute("UPDATE followup_batches SET invocation_id = ?, delivery_id = ?, state = 'reserved' WHERE batch_id = ?",
                 (invocation_id, delivery_id, batch.batch_id))
    return True


def settle_sql(
    conn: sqlite3.Connection, batch: Batch, invocation_id: int, prompt_ref: str, receipt_ref: str, *, now: float,
    locator: str | None = None, delivered_at: float | None = None,
) -> bool:
    """Link every entry to the resulting prompt and terminal receipt. Pass delivered_at only when proven.

    A stale or foreign batch, or another invocation, writes nothing."""
    if not batch.entries or not _whole_batch(conn, batch, "= ?", (invocation_id,)):
        return False
    conn.execute("""
        UPDATE followups SET state = 'delivered', prompt_ref = ?, receipt_ref = ?, locator = ?, delivered_at = ?,
            observed_at = ?
        WHERE batch_id = ? AND state = 'claimed' AND invocation_id = ?
    """, (prompt_ref, receipt_ref, locator, delivered_at, now, batch.batch_id, invocation_id))
    conn.execute("UPDATE followup_batches SET state = 'delivered' WHERE batch_id = ?", (batch.batch_id,))
    return True


def recover_sql(conn: sqlite3.Connection, scope: FollowupScope, stream: str) -> tuple[int, int]:
    """Hold claims with a reserved invocation and release unstarted ones. Returns (held, released).

    Call only after the claim owner is verified gone; liveness is the caller's proof.
    """
    where = "caller = ? AND generation = ? AND stream = ? AND state = 'claimed'"
    args = (scope.caller, scope.generation, stream)
    for started, state in (("IS NOT NULL", "held"), ("IS NULL", "released")):
        conn.execute(f"UPDATE followup_batches SET state = ? WHERE batch_id IN "
                     f"(SELECT batch_id FROM followups WHERE {where} AND invocation_id {started})", (state, *args))
    held = conn.execute(f"UPDATE followups SET state = 'held', hold_reason = 'started_unreconciled' "
                        f"WHERE {where} AND invocation_id IS NOT NULL", args).rowcount
    released = conn.execute(f"UPDATE followups SET state = 'pending', batch_id = NULL, dispatch_frontier = NULL, "
                            f"claimed_at = NULL WHERE {where} AND invocation_id IS NULL", args).rowcount
    return held, released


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
    """Dedicated-database wrapper over the SQL helpers. Use an idle connection."""

    def __init__(self, conn: sqlite3.Connection, wake: WorkerWake | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._conn = conn
        self._wake = wake
        self._clock = clock
        with _write_transaction(conn):
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(version, SCHEMA_VERSION))
            if version and schema_layout(conn) == 0:
                raise SchemaVersionError(f"database schema version {version} is not a follow-up queue: nothing was changed. "
                                         "Use a dedicated follow-up queue file")
            ensure_schema(conn)
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def stage(
        self, scope: FollowupScope, request_key: str, stream: str, stream_generation: str,
        predecessor: str, prompt: str, *, allow_heavy: bool = False, submission: Submission | None = None,
    ) -> str:
        """Commit the snapshot, then wake the worker. Retrying a request key returns its entry."""
        with _write_transaction(self._conn):
            queue_id = stage_sql(self._conn, scope, request_key, stream, stream_generation, predecessor, prompt,
                                 allow_heavy=allow_heavy, submission=submission, now=self._clock())
        self._notify(stream)
        return queue_id

    def revise(
        self, scope: FollowupScope, queue_id: str, request_key: str, expected_revision: int,
        prompt: str, *, allow_heavy: bool,
    ) -> int | None:
        """Revise a pending entry once per request key and keep its original FIFO position."""
        with _write_transaction(self._conn):
            revision = revise_sql(self._conn, scope, queue_id, request_key, expected_revision, prompt,
                                  allow_heavy=allow_heavy, now=self._clock())
            entry = inspect_sql(self._conn, scope, queue_id) if revision is not None else None
        if entry is not None:
            self._notify(entry.stream)
        return revision

    def page(self, scope: FollowupScope, stream: str, *, after_seq: int = 0, limit: int = PAGE_LIMIT,
             include_terminal: bool = False, with_prompt: bool = False) -> Page:
        return list_page_sql(self._conn, scope, stream, after_seq=after_seq, limit=limit,
                             include_terminal=include_terminal, with_prompt=with_prompt)

    def entries(self, scope: FollowupScope, stream: str, *, with_prompt: bool = False) -> list[Entry]:
        """List the first page of unsettled entries in FIFO order."""
        return list(self.page(scope, stream, with_prompt=with_prompt).entries)

    def inspect(self, scope: FollowupScope, queue_id: str, *, with_prompt: bool = False) -> Entry | None:
        """Read one scoped entry, including an already delivered or cancelled entry."""
        return inspect_sql(self._conn, scope, queue_id, with_prompt=with_prompt)

    def cancel(self, scope: FollowupScope, queue_id: str, *, expected_revision: int = 0) -> bool:
        """Cancel an unclaimed entry at the expected revision. Legacy calls target revision zero."""
        with _write_transaction(self._conn):
            return cancel_sql(self._conn, scope, queue_id, expected_revision=expected_revision, now=self._clock())

    def hold_stream(self, scope: FollowupScope, stream: str, reason: str) -> int:
        with _write_transaction(self._conn):
            return hold_stream_sql(self._conn, scope, stream, reason)

    def hold_batch(self, batch: Batch, reason: str) -> int:
        with _write_transaction(self._conn):
            return hold_batch_sql(self._conn, batch, reason)

    def claim_prefix(
        self, scope: FollowupScope, stream: str, stream_generation: str,
        acquire_stream: Callable[[], bool], *, heavy: bool = False,
    ) -> ClaimResult:
        """Qualification claim: acquire_stream runs inside the queue transaction and returns False when a
        direct ask holds the stream, leaving every entry pending."""
        with _write_transaction(self._conn):
            return claim_prefix_sql(self._conn, scope, stream, stream_generation, now=self._clock(), heavy=heavy,
                                    acquire_stream=acquire_stream)

    def reserve_invocation(self, batch: Batch, invocation_id: int) -> bool:
        with _write_transaction(self._conn):
            return reserve_invocation_sql(self._conn, batch, invocation_id)

    def settle(self, batch: Batch, invocation_id: int, prompt_ref: str, receipt_ref: str) -> bool:
        with _write_transaction(self._conn):
            return settle_sql(self._conn, batch, invocation_id, prompt_ref, receipt_ref, now=self._clock())

    def recover(self, scope: FollowupScope, stream: str) -> int:
        """After a restart, unstarted claims return to pending; started ones hold for reconciliation."""
        with _write_transaction(self._conn):
            held, released = recover_sql(self._conn, scope, stream)
        if released:
            self._notify(stream)
        return held + released

    def _notify(self, stream: str) -> None:
        if self._wake is not None:
            self._wake(stream)
