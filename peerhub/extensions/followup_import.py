"""Explicit, idempotent import of a legacy dedicated follow-up queue (layout 1 or 2) into schema 3.

The source is opened read-only and read inside one read transaction, so the
import sees a consistent snapshot; nothing in the source file is written. The
source identity is derived from the immutable facts of its first row (legacy
stores never delete rows), never from its pathname, so a moved or copied store
keeps its identity. The import key is ``(source_db_identity, source_queue_id)``.

Each source row keeps its queue ID, request key, caller, generation, stream,
stream generation, predecessor, FIFO order and exact prompt UTF-8 bytes. History
the legacy store never recorded (original submission digest, binding, grant
fingerprint, model, effort, creation and delivery times) stays NULL with
``legacy_note = 'legacy_not_recorded'``; the import time is recorded separately in
``followup_imports``. Pending rows lack current binding and grant proof, and
claimed rows may already have run, so both are imported as held. Delivered and
cancelled rows stay historical; a legacy delivered flag is not new bridge proof.

``import_snapshot_sql`` follows the queue transaction contract: it runs inside a
caller-owned writer transaction and never commits or rolls back. It may create
the queue tables before it validates rows, so the caller must roll back on any
exception (``import_legacy_store`` does). It validates every row before inserting
any. A conflicting import key, a destination queue ID or request key owned by
another entry, or an unreadable prompt refuses the whole import. A legacy row that
changed after its import (a legacy worker still running) refuses too: stop the
legacy store first. Re-importing the same rows returns their existing receipts and writes
nothing. ``import_legacy_store`` wraps both steps in one ``BEGIN IMMEDIATE``
transaction. Nothing here starts a provider or touches ``PRAGMA user_version``.
"""

from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any

from peerhub.core.schema_version import SchemaVersionError, future_schema_message
from peerhub.extensions.followup_queue import (
    BATCH_UTF8_LIMIT, LEGACY_NOT_RECORDED, SCHEMA_VERSION, ensure_schema, schema_layout,
)

RECEIPT_KIND = "followup_legacy_import"
MIGRATION_PROMPT_LABEL = b"peerhub.followup.legacy-import.prompt.v1\n"
HOLD_UNPROVEN = "legacy_import_unproven"
HOLD_CLAIMED = "legacy_import_claimed"
HOLD_UNKNOWN_STATE = "legacy_import_unknown_state"
HOLD_TOO_LARGE = "prompt_too_large"
_TERMINAL = ("delivered", "cancelled")


class ImportConflict(ValueError):
    """The import was refused; after the caller's rollback the destination is unchanged."""


@dataclass(frozen=True)
class SourceRow:
    seq: int
    queue_id: str
    caller: str
    generation: str
    request_key: str
    stream: str
    stream_generation: str
    predecessor: str
    prompt: bytes
    allow_heavy: int
    state: str
    batch_id: str | None
    invocation_id: int | None
    hold_reason: str | None
    prompt_ref: str | None
    receipt_ref: str | None
    revision: int
    # Layout 2 audit rows: (revision, request_key, prompt_digest, allow_heavy, prior_prompt, prior_allow_heavy).
    revisions: tuple[tuple[int, str, bytes, int, bytes, int], ...] = ()

    def facts(self) -> dict[str, Any]:
        return {
            "seq": self.seq, "queue_id": self.queue_id, "caller": self.caller, "generation": self.generation,
            "request_key": self.request_key, "stream": self.stream, "stream_generation": self.stream_generation,
            "predecessor": self.predecessor, "prompt_hex": self.prompt.hex(), "allow_heavy": self.allow_heavy,
            "state": self.state, "batch_id": self.batch_id, "invocation_id": self.invocation_id,
            "hold_reason": self.hold_reason, "prompt_ref": self.prompt_ref, "receipt_ref": self.receipt_ref,
            "revision": self.revision,
            "revisions": [[r[0], r[1], r[2].hex(), r[3], r[4].hex(), r[5]] for r in self.revisions],
        }

    @property
    def digest(self) -> bytes:
        return sha256(_canonical(self.facts())).digest()


@dataclass(frozen=True)
class SourceSnapshot:
    layout: int
    identity: str | None  # None when the source holds no rows
    digest: bytes
    rows: tuple[SourceRow, ...]


@dataclass(frozen=True)
class ImportedEntry:
    source_queue_id: str
    queue_id: str
    state: str
    hold_reason: str | None
    receipt: str
    created: bool


@dataclass(frozen=True)
class ImportReport:
    source_db_identity: str | None
    snapshot_digest: bytes
    entries: tuple[ImportedEntry, ...]

    @property
    def created(self) -> int:
        return sum(entry.created for entry in self.entries)


def _canonical(body: Any) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _raw(value: Any, codec: str) -> bytes:
    """Return stored text as UTF-8 bytes: exact for a UTF-8 database, strictly re-encoded for UTF-16."""
    if codec == "utf-8":
        return bytes(value)
    try:
        return bytes(value).decode(codec).encode("utf-8")
    except UnicodeError:
        raise ImportConflict(f"source text is not valid {codec.upper()}: nothing was imported") from None


def _utf8(value: Any, what: str) -> str:
    try:
        return bytes(value).decode("utf-8")
    except UnicodeDecodeError:
        raise ImportConflict(f"{what} is not valid UTF-8: nothing was imported") from None


def migration_prompt_digest(prompt: bytes) -> bytes:
    """SHA-256 of the exact legacy prompt bytes under a migration label, distinct from submission digests."""
    return sha256(MIGRATION_PROMPT_LABEL + prompt).digest()


def read_source_snapshot(path: str | os.PathLike[str]) -> SourceSnapshot:
    """Read a legacy dedicated queue through a read-only connection inside one read transaction."""
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, autocommit=True)) as source:
            source.execute("PRAGMA query_only = ON")
            source.execute("BEGIN")
            try:
                return _snapshot(source)
            finally:
                source.execute("ROLLBACK")
    except sqlite3.OperationalError as exc:
        raise ImportConflict(
            f"cannot read the legacy follow-up store read-only ({exc}); stop its writers, let it recover its "
            "journal, or copy it to a local disk with its -wal file: nothing was imported") from exc


def _snapshot(source: sqlite3.Connection) -> SourceSnapshot:
    version = int(source.execute("PRAGMA user_version").fetchone()[0])
    layout = schema_layout(source)
    if layout > SCHEMA_VERSION or version > SCHEMA_VERSION:
        raise SchemaVersionError("follow-up import source " + future_schema_message(max(layout, version), SCHEMA_VERSION))
    if layout == 0:
        raise ImportConflict("source holds no follow-up queue: nothing was imported")
    if layout == SCHEMA_VERSION:
        raise ImportConflict("source is already follow-up schema 3; open it directly: nothing was imported")
    revision = "revision" if layout == 2 else "0"
    # CAST yields the stored bytes in the database text encoding (UTF-8 or UTF-16).
    codec = str(source.execute("PRAGMA encoding").fetchone()[0]).lower()
    audit: dict[str, list[tuple[int, str, bytes, int, bytes, int]]] = {}
    if layout == 2:
        for row in source.execute("""
            SELECT queue_id, revision, request_key, prompt_digest, allow_heavy, CAST(prior_prompt AS BLOB),
                prior_allow_heavy FROM followup_revisions ORDER BY queue_id, revision
        """):
            audit.setdefault(str(row[0]), []).append(
                (int(row[1]), str(row[2]), bytes(row[3]), int(row[4]), _raw(row[5], codec), int(row[6])))
    rows = tuple(
        SourceRow(int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5]), str(r[6]), str(r[7]), _raw(r[8], codec),
                  int(r[9]), str(r[10]), _text(r[11]), None if r[12] is None else int(r[12]), _text(r[13]),
                  _text(r[14]), _text(r[15]), int(r[16]), tuple(audit.get(str(r[1]), ())))
        for r in source.execute(f"""
            SELECT seq, queue_id, caller, generation, request_key, stream, stream_generation, predecessor,
                CAST(prompt AS BLOB), allow_heavy, state, batch_id, invocation_id, hold_reason, prompt_ref,
                receipt_ref, {revision} FROM followups ORDER BY seq
        """)
    )
    identity = None
    if rows:
        first = rows[0]
        lineage = [first.seq, first.queue_id, first.caller, first.generation, first.request_key]
        identity = "legacy-queue:" + sha256(_canonical(lineage)).hexdigest()
    digest = sha256(_canonical({"layout": layout, "rows": [row.facts() for row in rows]})).digest()
    return SourceSnapshot(layout, identity, digest, rows)


def _target(row: SourceRow) -> tuple[str, str | None]:
    if row.state in _TERMINAL:
        return row.state, row.hold_reason
    if len(row.prompt) > BATCH_UTF8_LIMIT:
        return "held", HOLD_TOO_LARGE
    if row.state == "held":
        return "held", row.hold_reason or HOLD_UNPROVEN
    reason = {"pending": HOLD_UNPROVEN, "claimed": HOLD_CLAIMED}.get(row.state, HOLD_UNKNOWN_STATE)
    return "held", reason


def _receipt(snapshot: SourceSnapshot, row: SourceRow, state: str, reason: str | None, now: float) -> str:
    return _canonical({
        "v": 1, "kind": RECEIPT_KIND, "source_db_identity": snapshot.identity, "source_queue_id": row.queue_id,
        "queue_id": row.queue_id, "source_layout": snapshot.layout, "source_seq": row.seq,
        "source_state": row.state, "source_batch_id": row.batch_id, "source_invocation_id": row.invocation_id,
        "state": state, "hold_reason": reason, "source_snapshot_digest": snapshot.digest.hex(),
        "source_row_digest": row.digest.hex(), "imported_at": now,
    }).decode("utf-8")


def _taken(conn: sqlite3.Connection, sql: str, args: Sequence[Any]) -> bool:
    return conn.execute(sql, tuple(args)).fetchone() is not None


def _check_new(conn: sqlite3.Connection, row: SourceRow) -> None:
    scope = (row.caller, row.generation)
    if _taken(conn, "SELECT 1 FROM followups WHERE queue_id = ?", (row.queue_id,)) or _taken(
            conn, "SELECT 1 FROM followup_imports WHERE queue_id = ?", (row.queue_id,)):
        raise ImportConflict(f"destination queue ID {row.queue_id} already belongs to another entry: nothing was imported")
    if _taken(conn, "SELECT 1 FROM followups WHERE caller = ? AND generation = ? AND request_key = ?",
              (*scope, row.request_key)):
        raise ImportConflict(f"request key of {row.queue_id} already binds another entry: nothing was imported")
    for audit in row.revisions:
        if _taken(conn, "SELECT 1 FROM followup_revisions WHERE caller = ? AND generation = ? AND request_key = ?",
                  (*scope, audit[1])):
            raise ImportConflict(f"revision key of {row.queue_id} already binds another entry: nothing was imported")
    _utf8(row.prompt, f"prompt of {row.queue_id}")
    for audit in row.revisions:
        _utf8(audit[4], f"revision history of {row.queue_id}")


def import_snapshot_sql(conn: sqlite3.Connection, snapshot: SourceSnapshot, *, now: float) -> ImportReport:
    """Import a snapshot inside the caller's writer transaction; roll it back on any exception.

    Rows are validated before any is inserted, but ``ensure_schema`` may already have run DDL.
    """
    ensure_schema(conn)
    identity = snapshot.identity
    done: dict[str, ImportedEntry] = {}
    fresh: list[SourceRow] = []
    for row in snapshot.rows:
        prior = conn.execute("""
            SELECT i.queue_id, i.source_row_digest, i.receipt, f.state, f.hold_reason
            FROM followup_imports i JOIN followups f ON f.queue_id = i.queue_id
            WHERE i.source_db_identity = ? AND i.source_queue_id = ?
        """, (identity, row.queue_id)).fetchone()
        if prior is None:
            _check_new(conn, row)
            fresh.append(row)
        elif bytes(prior[1]) != row.digest:
            raise ImportConflict(
                f"source row {row.queue_id} changed since its import; stop the legacy follow-up store (no worker "
                "may write it) and import a quiescent copy: nothing was imported")
        else:
            done[row.queue_id] = ImportedEntry(row.queue_id, str(prior[0]), str(prior[3]), _text(prior[4]),
                                               str(prior[2]), created=False)
    for row in fresh:
        state, reason = _target(row)
        receipt = _receipt(snapshot, row, state, reason, now)
        conn.execute("""
            INSERT INTO followups (caller, generation, request_key, queue_id, stream, stream_generation, predecessor,
                prompt, allow_heavy, state, invocation_id, hold_reason, prompt_ref, receipt_ref, revision,
                prompt_digest, legacy_note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (row.caller, row.generation, row.request_key, row.queue_id, row.stream, row.stream_generation,
              row.predecessor, _utf8(row.prompt, row.queue_id), row.allow_heavy, state, row.invocation_id, reason,
              row.prompt_ref, row.receipt_ref, row.revision, sha256(row.prompt).digest(), LEGACY_NOT_RECORDED))
        for revision, key, digest, heavy, prior_prompt, prior_heavy in row.revisions:
            conn.execute("""
                INSERT INTO followup_revisions (queue_id, caller, generation, revision, request_key, prompt_digest,
                    allow_heavy, prior_prompt, prior_allow_heavy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (row.queue_id, row.caller, row.generation, revision, key, digest, heavy,
                  _utf8(prior_prompt, row.queue_id), prior_heavy))
        conn.execute("""
            INSERT INTO followup_imports (source_db_identity, source_queue_id, queue_id, source_snapshot_digest,
                source_row_digest, migration_prompt_digest, imported_at, receipt) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (identity, row.queue_id, row.queue_id, snapshot.digest, row.digest, migration_prompt_digest(row.prompt),
              now, receipt))
        done[row.queue_id] = ImportedEntry(row.queue_id, row.queue_id, state, reason, receipt, created=True)
    return ImportReport(identity, snapshot.digest, tuple(done[row.queue_id] for row in snapshot.rows))


def _same_file(conn: sqlite3.Connection, source: Path) -> bool:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            target = Path(str(row[2]))
            return target.exists() and os.path.samefile(target, source)
    return False


def import_legacy_store(
    conn: sqlite3.Connection, source: str | os.PathLike[str], *, now: float | None = None,
) -> ImportReport:
    """Snapshot ``source`` read-only and import it in one destination transaction; any failure rolls back."""
    path = Path(source)
    if _same_file(conn, path):
        raise ImportConflict("source and destination are the same database: nothing was imported")
    snapshot = read_source_snapshot(path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        report = import_snapshot_sql(conn, snapshot, now=time.time() if now is None else now)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return report
