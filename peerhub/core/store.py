"""PeerHub communication Core persistence.

Authoritative SQLite store supporting:
- WAL mode & foreign keys, serialized write transactions (BEGIN IMMEDIATE)
- Per-stream monotonically increasing append position assigned inside the transaction (TD-01)
- Idempotent append scoped (stream_id, author_peer_id, key) (TD-20); conflict on changed canonical payload (TD-02)
- Revision-CAS Stream mutation (TD-09) and Offset CAS (TD-03/TD-10)
- Core invariant: Does NOT import any extension.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, cast

from peerhub._reply_completeness import managed_reply, record_reply_proof_sql, reply_verification
from . import connection
from .migrations import rollback_quietly, run_migrations
from .read_only_probe import probe_table_roots
from .schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from .models import (
    AppendRequest,
    Offset,
    Peer,
    Record,
    Stream,
    StreamState,
    assert_json_value,
    compute_record_digest,
    utc_now_iso,
)


def _is_int(v: object) -> bool:
    """Wire/untyped boundary check: a real int, never a bool."""
    return isinstance(v, int) and not isinstance(v, bool)


class IdempotencyConflictError(Exception):
    """Same (stream, author, idempotency key) reused with a different canonical payload."""


class CasMismatchError(Exception):
    """Revision CAS lost (stale expected revision); nothing was mutated."""


class UnknownReferenceError(LookupError):
    """Referenced Peer/Stream does not exist; nothing was mutated. `kind` and `name` say which one, when known."""

    def __init__(self, message: str, *, kind: str | None = None, name: str | None = None) -> None:
        super().__init__(message)
        self.kind, self.name = kind, name


def is_storage_busy(exception: BaseException | None) -> bool:
    """True for a SQLite busy/locked failure (a retryable lock), not for a corrupt or read-only store."""
    if not isinstance(exception, sqlite3.OperationalError):
        return False
    code = (getattr(exception, "sqlite_errorcode", None) or 0) & 0xFF
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or (
        code == 0 and "locked" in str(exception).lower())


class AlreadyExistsError(ValueError):
    """Stream already exists (create is not an upsert)."""


class StreamClosedError(ValueError):
    """Append to a CLOSED Stream (TD-09)."""


class IllegalTransitionError(ValueError):
    """Stream transition not allowed by Core (no reopen, TD-09)."""


class OffsetRegressionError(ValueError):
    """Offset may not move backward (TD-03)."""


class OffsetBeyondHeadError(ValueError):
    """Offset may not exceed the committed Stream head (TD-10)."""


class StorageReadOnlyError(sqlite3.OperationalError):
    """The database/filesystem is read-only; the operation failed closed with no change (FLT-012)."""


class StorageFullError(sqlite3.OperationalError):
    """SQLITE_FULL: the write was rolled back atomically (FLT-011)."""


class StorageCorruptError(sqlite3.DatabaseError):
    """The database file is corrupt/not a database; nothing was recreated, repaired or written (FLT-013)."""


class StoreReplacedError(RuntimeError):
    """An offline restore replaced this store's lineage; reopen before further use."""


class StoreUnsettledError(OSError):
    """SQLite sidecar files are beside the store: a program may be using it, or a crash left them."""


class StoreChangedError(OSError):
    """The store file changed, or stayed locked, while it was read."""


_STORAGE_ERRORS = (StorageReadOnlyError, StorageFullError, StorageCorruptError)
_CODE_READONLY, _CODE_FULL, _CODE_CORRUPT, _CODE_NOTADB = 8, 13, 11, 26  # SQLite primary result codes


def classify_storage_error(e: sqlite3.DatabaseError) -> sqlite3.DatabaseError | None:
    """Map a raw SQLite failure to a precise storage error (None = not a storage-health failure: callers re-raise it unchanged).
    Busy/locked stays the raw OperationalError (explicit, retryable, MP-001)."""
    if isinstance(e, _STORAGE_ERRORS):
        return None
    code = (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF
    cls = {_CODE_READONLY: StorageReadOnlyError, _CODE_FULL: StorageFullError, _CODE_CORRUPT: StorageCorruptError,
           _CODE_NOTADB: StorageCorruptError}.get(code)
    return None if cls is None else cls(str(e))


@contextmanager
def storage_errors():
    """Re-raise SQLite storage faults as precise Storage*Error (original kept as __cause__); everything else is untouched."""
    try:
        yield
    except sqlite3.DatabaseError as e:
        mapped = classify_storage_error(e)
        if mapped is None:
            raise
        raise mapped from e


DEFAULT_QUICK_CHECK_MAX_BYTES = 256 * 1024 * 1024  # open-time full quick_check is O(size): larger files get the light probe (Q-W6-2)

STREAM_MUTATION_KEYS = frozenset({"state", "members", "title", "metadata"})
RUNS_DB = "runs.db"  # detached runs, beside the store



class CoreStore:
    def __init__(self, db_path: str | Path, fault_hook: Callable[[str], None] | None = None, *,
                 busy_timeout_ms: int = connection.SQLITE_BUSY_TIMEOUT_MS,
                 conn_init: Callable[[sqlite3.Connection], None] | None = None,
                 quick_check_max_bytes: int = DEFAULT_QUICK_CHECK_MAX_BYTES,
                 readonly: bool = False, light_preflight: bool = False) -> None:
        """Test seams: `fault_hook(point)` (CrashInjector points: append.begin, append.before_commit, append.after_commit,
        offset.before_head_check); `conn_init(conn)` runs on every store connection (e.g. a real `PRAGMA max_page_count`);
        `busy_timeout_ms` bounds the writer lock wait. `light_preflight` samples table roots on current-schema opens."""
        self.db_path = str(db_path)
        self._restore_lineage = self._read_restore_lineage()
        self.fault_hook = fault_hook
        self.busy_timeout_ms = int(busy_timeout_ms)
        self.conn_init = conn_init
        self.quick_check_max_bytes = int(quick_check_max_bytes)
        self.readonly = readonly
        self.preflight_mode = "none"  # none (no file yet) | full (quick_check) | light (header+schema+sampled rows); see _preflight
        if readonly:
            if not Path(self.db_path).is_file():
                raise FileNotFoundError(f"database not found: {self.db_path}")
            db_file = Path(self.db_path).resolve()
            wal_file = Path(str(db_file) + "-wal")
            # When no committed WAL needs replay, immutable schema inspection
            # avoids creating transient -shm/-wal sidecars just to refuse a future DB.
            if not wal_file.exists() or wal_file.stat().st_size == 0:
                schema_uri = db_file.as_uri() + "?mode=ro&immutable=1"
                with storage_errors():
                    with closing(sqlite3.connect(schema_uri, uri=True)) as schema_conn:
                        version = int(schema_conn.execute("PRAGMA user_version").fetchone()[0])
                if version > SUPPORTED_SCHEMA_VERSION:
                    raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
            with self.read_uow() as conn:
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if version > SUPPORTED_SCHEMA_VERSION:
                    raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
                probe_table_roots(conn)
            return
        with storage_errors():
            self._preflight(light_current=light_preflight)  # before any migration/WAL change (FLT-013)
            run_migrations(self.db_path)  # ordered, transactional, no-op at current version; rejects future versions (TD-14)

    def _read_restore_lineage(self) -> tuple[str | None, str | None]:
        root = Path(self.db_path).parent
        generation = root / "workspace.generation"
        epoch = root / "restore.epoch"
        # Snapshot restores rotate generation; bundle restores also advance the
        # numeric rollback epoch. Fence on either, including legacy epoch-only stores.
        return (generation.read_text(encoding="utf-8") if generation.exists() else None,
                epoch.read_text(encoding="utf-8") if epoch.exists() else None)

    def _check_restore_lineage(self) -> None:
        current = self._read_restore_lineage()
        # A fresh Core database can precede Workspace initialization. Adopt its
        # first generation, but never ignore a restore epoch change.
        if self._restore_lineage[0] is None and current[1] == self._restore_lineage[1]:
            self._restore_lineage = current
        if current != self._restore_lineage:
            raise StoreReplacedError("workspace restored; this CoreStore belongs to a stale lineage")

    def _preflight(self, *, light_current: bool = False) -> None:
        """Read-only integrity probe of an EXISTING non-empty file: never creates, repairs or migrates anything.
        size <= quick_check_max_bytes: full `PRAGMA quick_check`. Larger: light probe (header + schema read + first/last row of every
        table). Callers can opt into the light probe for current stores while keeping a full check before migrating.
        Deeper damage surfaces as StorageCorruptError on access. Diag always runs the full check."""
        path = Path(self.db_path)
        if not path.exists() or path.stat().st_size == 0:
            return
        conn = connection.create_connection(self.db_path, readonly=True, timeout_ms=self.busy_timeout_ms)
        try:
            conn.execute("BEGIN")
            if light_current:
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if version > SUPPORTED_SCHEMA_VERSION:
                    raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
                if version == SUPPORTED_SCHEMA_VERSION:
                    self.preflight_mode = "light"
                    probe_table_roots(conn)
                    return
            if light_current or path.stat().st_size <= self.quick_check_max_bytes:
                self.preflight_mode = "full"
                rows = conn.execute("PRAGMA quick_check").fetchall()
                if rows != [("ok",)]:
                    raise StorageCorruptError(f"integrity check failed: {[r[0] for r in rows[:3]]}")
            else:
                self.preflight_mode = "light"
                for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
                    quoted = '"' + str(name).replace('"', '""') + '"'
                    for order in ("ASC", "DESC"):
                        conn.execute(f"SELECT * FROM {quoted} ORDER BY rowid {order} LIMIT 1").fetchall()
        finally:
            rollback_quietly(conn)
            conn.close()

    def _fire(self, point: str) -> None:
        if self.fault_hook is not None:
            self.fault_hook(point)

    def fire(self, point: str) -> None:
        """Public fault-seam trigger for first-party importers (same hook as the Core's own commit points)."""
        self._fire(point)

    def insert_record(self, conn: sqlite3.Connection, req: AppendRequest, digest: str) -> Record:
        """Insert one Record inside the caller's write transaction (importer path; same code as append_record)."""
        return self._insert_record(conn, req, digest)

    def connect(self) -> sqlite3.Connection:
        """Raw connection with the Core pragmas (WAL, foreign_keys, busy_timeout). Caller closes it."""
        return self._get_connection()

    @contextmanager
    def read_uow(self):
        """Read-only unit of work: `mode=ro` + `query_only`; any write is rejected by SQLite itself."""
        self._check_restore_lineage()
        conn = connection.create_connection(self.db_path, readonly=True, timeout_ms=self.busy_timeout_ms)
        try:
            with storage_errors():
                conn.row_factory = sqlite3.Row
                conn.isolation_level = None
                conn.execute("BEGIN")  # one read transaction = one committed snapshot for the whole UoW
                conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()  # pins the snapshot now (WAL read mark)
                yield conn
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()

    def _get_connection(self) -> sqlite3.Connection:
        self._check_restore_lineage()
        conn = connection.create_connection(self.db_path, readonly=self.readonly, timeout_ms=self.busy_timeout_ms)
        try:
            with storage_errors():
                conn.row_factory = sqlite3.Row
                if not self.readonly and self.conn_init is not None:
                    self.conn_init(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    @contextmanager
    def _tx(self, point: str | None = None):
        """Serialized write transaction (BEGIN IMMEDIATE); rolls back on any error, always closes.
        With `point`, fires fault hook `<point>.before_commit` after the body and before COMMIT."""
        with connection.storage_wait(), closing(self._get_connection()) as conn:
            conn.isolation_level = None
            with storage_errors():
                connection.cap_busy_timeout(conn, self.busy_timeout_ms / 1000)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    if point is not None:
                        self._fire(f"{point}.before_commit")
                    self._check_restore_lineage()
                except BaseException:
                    rollback_quietly(conn)  # SQLite may already have rolled back (SQLITE_FULL): never mask the original error
                    raise
                connection.cap_busy_timeout(conn, self.busy_timeout_ms / 1000)
                conn.execute("COMMIT")

    @contextmanager
    def _read(self):
        with connection.storage_wait(), closing(self._get_connection()) as conn:
            with storage_errors():
                yield conn

    # --- Peer
    def register_peer(self, peer: Peer) -> Peer:
        """Upsert by peer_id; identity and original created_at are never rewritten (CORE-001)."""
        peer = Peer.model_validate(peer.model_dump())  # re-validate BEFORE the write tx (model may have been mutated after construction)
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO peers (peer_id, display_name, adapter_ref, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(peer_id) DO UPDATE SET
                    display_name=excluded.display_name,
                    adapter_ref=excluded.adapter_ref,
                    metadata_json=excluded.metadata_json
                """,
                (peer.peer_id, peer.display_name, peer.adapter_ref,
                 json.dumps(peer.metadata, ensure_ascii=False, allow_nan=False), peer.created_at),
            )
            row = conn.execute("SELECT * FROM peers WHERE peer_id = ?", (peer.peer_id,)).fetchone()
        return self._row_to_peer(row)

    @staticmethod
    def _row_to_peer(row: sqlite3.Row) -> Peer:
        return Peer(peer_id=row["peer_id"], display_name=row["display_name"], adapter_ref=row["adapter_ref"],
                    metadata=json.loads(row["metadata_json"]), created_at=row["created_at"])

    def get_peer(self, peer_id: str) -> Peer | None:
        with self._read() as conn:
            return self.read_peer_from(conn, peer_id)

    @staticmethod
    def read_peer_from(conn: sqlite3.Connection, peer_id: str) -> Peer | None:
        row = conn.execute("SELECT * FROM peers WHERE peer_id = ?", (peer_id,)).fetchone()
        return CoreStore._row_to_peer(row) if row else None

    def list_peers_page(self, *, after_peer_id: str | None, limit: int) -> list[Peer]:
        if not _is_int(limit) or not 1 <= limit <= 201:
            raise ValueError("page limit must be between 1 and 200")
        with self._read() as conn:
            if after_peer_id is None:
                rows = conn.execute("SELECT * FROM peers ORDER BY peer_id LIMIT ?", (limit,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM peers WHERE peer_id > ? ORDER BY peer_id LIMIT ?",
                                    (after_peer_id, limit)).fetchall()
            return [self._row_to_peer(row) for row in rows]

    @staticmethod
    def _require_peers(conn: sqlite3.Connection, peer_ids: list[str]) -> None:
        for pid in peer_ids:
            if conn.execute("SELECT 1 FROM peers WHERE peer_id = ?", (pid,)).fetchone() is None:
                raise UnknownReferenceError(f"unknown peer {pid!r}", kind="peer", name=pid)

    @staticmethod
    def _require_stream(conn: sqlite3.Connection, stream_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM streams WHERE stream_id = ?", (stream_id,)).fetchone()
        if row is None:
            raise UnknownReferenceError(f"unknown stream {stream_id!r}", kind="stream", name=stream_id)
        return row

    # --- Stream
    @staticmethod
    def _set_members(conn: sqlite3.Connection, stream_id: str, members: list[str]) -> None:
        conn.execute("DELETE FROM stream_members WHERE stream_id = ?", (stream_id,))
        for m in members:  # rowid preserves declared order; member order is never delivery order
            conn.execute("INSERT INTO stream_members (stream_id, peer_id) VALUES (?, ?)", (stream_id, m))

    def create_stream(self, stream: Stream) -> Stream:
        stream = Stream.model_validate(stream.model_dump())  # re-validate BEFORE the write tx
        with self._tx() as conn:
            self.insert_stream(conn, stream)
        return stream

    @classmethod
    def insert_stream(cls, conn: sqlite3.Connection, stream: Stream) -> None:
        """Insert a validated Stream inside the caller's write transaction."""
        if conn.execute("SELECT 1 FROM streams WHERE stream_id = ?", (stream.stream_id,)).fetchone():
            raise AlreadyExistsError(f"stream {stream.stream_id!r} exists")
        cls._require_peers(conn, stream.members)
        conn.execute(
            "INSERT INTO streams (stream_id, title, state, revision, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (stream.stream_id, stream.title, stream.state.value, stream.revision,
             json.dumps(stream.metadata, ensure_ascii=False, allow_nan=False), stream.created_at),
        )
        cls._set_members(conn, stream.stream_id, stream.members)

    @staticmethod
    def _load_stream(conn: sqlite3.Connection, row: sqlite3.Row) -> Stream:
        members = [r["peer_id"] for r in conn.execute(
            "SELECT peer_id FROM stream_members WHERE stream_id = ? ORDER BY rowid", (row["stream_id"],))]
        return Stream(stream_id=row["stream_id"], title=row["title"], state=StreamState(row["state"]), members=members,
                      revision=row["revision"], metadata=json.loads(row["metadata_json"]), created_at=row["created_at"])

    def get_stream(self, stream_id: str) -> Stream | None:
        # The Stream row and its ordered members belong to the same revision.
        with self.read_uow() as conn:
            row = conn.execute("SELECT * FROM streams WHERE stream_id = ?", (stream_id,)).fetchone()
            return self._load_stream(conn, row) if row else None

    def list_streams(self) -> list[Stream]:
        """List stream projections through the public Core read port."""
        with self.read_uow() as conn:
            return [self._load_stream(conn, row) for row in
                    conn.execute("SELECT * FROM streams ORDER BY stream_id").fetchall()]

    def list_streams_page(self, *, after_stream_id: str | None, limit: int) -> list[Stream]:
        if not _is_int(limit) or not 1 <= limit <= 201:
            raise ValueError("page limit must be between 1 and 200")
        with self.read_uow() as conn:
            if after_stream_id is None:
                rows = conn.execute("SELECT * FROM streams ORDER BY stream_id LIMIT ?", (limit,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM streams WHERE stream_id > ? ORDER BY stream_id LIMIT ?",
                                    (after_stream_id, limit)).fetchall()
            stream_ids = [row["stream_id"] for row in rows]
            members: dict[str, list[str]] = {stream_id: [] for stream_id in stream_ids}
            if stream_ids:
                placeholders = ",".join("?" for _ in stream_ids)
                for member in conn.execute(
                    f"SELECT stream_id, peer_id FROM stream_members WHERE stream_id IN ({placeholders}) ORDER BY rowid",
                    stream_ids,
                ):
                    members[member["stream_id"]].append(member["peer_id"])
            return [Stream(stream_id=row["stream_id"], title=row["title"], state=StreamState(row["state"]),
                           members=members[row["stream_id"]], revision=row["revision"],
                           metadata=json.loads(row["metadata_json"]), created_at=row["created_at"])
                    for row in rows]

    def find_record_by_idempotency(self, stream_id: str, author_peer_id: str,
                                   idempotency_key: str) -> Record | None:
        """Read a committed append by its public idempotency scope."""
        with self.read_uow() as conn:
            row = conn.execute(
                "SELECT * FROM records WHERE stream_id=? AND author_peer_id=? AND idempotency_key=?",
                (stream_id, author_peer_id, idempotency_key),
            ).fetchone()
            return self._row_to_record(row) if row else None

    def cas_stream(self, stream_id: str, expected_revision: int, mutation: dict[str, Any]) -> Stream:
        """Revision-CAS mutation (TD-09). Keys: state (OPEN->CLOSED only), members (replacement), title, metadata."""
        if not isinstance(cast(object, mutation), dict) or not mutation or set(mutation) - STREAM_MUTATION_KEYS:
            raise ValueError(f"mutation must be a non-empty dict with keys from {sorted(STREAM_MUTATION_KEYS)}")
        if "metadata" in mutation:
            assert_json_value(mutation["metadata"], "metadata")
        with self._tx() as conn:
            row = self._require_stream(conn, stream_id)
            if row["revision"] != expected_revision:
                raise CasMismatchError(
                    f"stream {stream_id!r}: expected revision {expected_revision}, actual {row['revision']}")
            cur = self._load_stream(conn, row)
            data = cur.model_dump()
            if "state" in mutation:
                new_state = StreamState(mutation["state"])
                if cur.state is StreamState.CLOSED and new_state is StreamState.OPEN:
                    raise IllegalTransitionError("reopen is not a Core API (TD-09)")
                data["state"] = new_state
            for k in ("members", "title", "metadata"):
                if k in mutation:
                    data[k] = mutation[k]
            new = Stream.model_validate({**data, "revision": cur.revision + 1})
            self._require_peers(conn, new.members)
            conn.execute(
                "UPDATE streams SET title=?, state=?, metadata_json=?, revision=? WHERE stream_id=? AND revision=?",
                (new.title, new.state.value, json.dumps(new.metadata, ensure_ascii=False, allow_nan=False),
                 new.revision, stream_id, expected_revision),
            )
            if "members" in mutation:
                self._set_members(conn, stream_id, new.members)
            return new

    # --- Record
    @staticmethod
    def check_append_stream(stream: sqlite3.Row) -> None:
        if stream["state"] == StreamState.CLOSED.value:
            raise StreamClosedError(f"stream {stream['stream_id']!r} is CLOSED")

    def _insert_record(self, conn: sqlite3.Connection, req: AppendRequest, digest: str) -> Record:
        """Validate references and append one Record inside the caller's write transaction (position = MAX + 1, TD-01)."""
        stream = self._require_stream(conn, req.stream_id)
        self._require_peers(conn, [req.author_peer_id])
        self.check_append_stream(stream)
        next_pos = conn.execute(
            "SELECT COALESCE(MAX(position), 0) + 1 FROM records WHERE stream_id = ?", (req.stream_id,)).fetchone()[0]
        now = utc_now_iso()
        rec_id = f"rec-{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, body_json, targets_json,
                reply_to, refs_json, metadata_json, idempotency_key, payload_digest, created_at, appended_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (rec_id, req.stream_id, next_pos, req.author_peer_id, req.kind,
             json.dumps(req.body, ensure_ascii=False, allow_nan=False),
             json.dumps(req.targets, ensure_ascii=False), req.reply_to, json.dumps(req.refs, ensure_ascii=False),
             json.dumps(req.metadata, ensure_ascii=False, allow_nan=False), req.idempotency_key, digest,
             req.created_at, now),
        )
        return self._row_to_record(conn.execute("SELECT * FROM records WHERE record_id = ?", (rec_id,)).fetchone())

    @contextmanager
    def transaction(self, point: str | None = None):
        """Public write transaction for multi-statement units of work: BEGIN IMMEDIATE, all-or-nothing."""
        with self._tx(point) as conn:
            yield conn

    def append_record(self, *, guard: Callable[..., None] | None = None, **request: Any) -> Record:
        """Append (TD-20 scope: stream_id, author_peer_id, idempotency_key). Server-owned fields are rejected (TD-21).
        `guard(conn, stream_id=, peer_id=)` runs first inside the write transaction with the write target scope
        (fencing, TD-25); raising aborts with no mutation."""
        req = AppendRequest(**request)
        digest = compute_record_digest(req.model_dump())
        self._fire("append.begin")
        with self._tx("append") as conn:
            if guard is not None:
                guard(conn, stream_id=req.stream_id, peer_id=req.author_peer_id)
            existing = conn.execute(
                "SELECT * FROM records WHERE stream_id = ? AND author_peer_id = ? AND idempotency_key = ?",
                (req.stream_id, req.author_peer_id, req.idempotency_key),
            ).fetchone()
            if existing:
                if existing["payload_digest"] != digest:
                    raise IdempotencyConflictError(
                        f"idempotency key {req.idempotency_key!r} reused with different payload "
                        f"(stored {existing['payload_digest']}, got {digest})")
                return self._row_to_record(existing)
            rec = self._insert_record(conn, req, digest)
        self._fire("append.after_commit")  # committed; the caller has not been told yet (lost-response seam)
        return rec

    def read_records(self, stream_id: str, after_position: int = 0, limit: int = 100, *,
                     project_replies: bool = False) -> list[Record]:
        """Exclusive of after_position; limit must be positive (TD-22)."""
        if not _is_int(after_position) or after_position < 0:
            raise ValueError("after_position must be an integer >= 0")
        if not _is_int(limit) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with (self.read_uow() if project_replies else self._read()) as conn:
            read = self.projected_records_from if project_replies else self.read_records_from
            return read(conn, stream_id, after_position, limit)

    @staticmethod
    def read_records_from(conn: sqlite3.Connection, stream_id: str, after_position: int, limit: int) -> list[Record]:
        rows = conn.execute(
            "SELECT * FROM records WHERE stream_id = ? AND position > ? ORDER BY position ASC LIMIT ?",
            (stream_id, after_position, limit),
        ).fetchall()
        return [CoreStore._row_to_record(row) for row in rows]

    @staticmethod
    def projected_records_from(conn: sqlite3.Connection, stream_id: str, after_position: int, limit: int) -> list[Record]:
        records = CoreStore.read_records_from(conn, stream_id, after_position, limit)
        return [CoreStore.project_reply(conn, record) for record in records]

    @staticmethod
    def reply_body_from(conn: sqlite3.Connection, record_id: str) -> str | None:
        """Read a verified managed reply from this snapshot, including its delivery linkage."""
        if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                        "AND name IN ('bridge_deliveries','bridge_evidence')").fetchone()[0] != 2:
            return None
        row = conn.execute(
            "SELECT json_extract(r.body_json,'$') FROM records r WHERE r.record_id=? "
            f"AND ({record_reply_proof_sql('r')})='complete'", (record_id,),
        ).fetchone()
        return row[0] if row is not None else None

    @staticmethod
    def project_reply(conn: sqlite3.Connection, record: Record) -> Record:
        """Downgrade detached or conflicting positive evidence before projecting a record."""
        if managed_reply(record.kind, record.metadata) and reply_verification(record.metadata) == "complete":
            body = CoreStore.reply_body_from(conn, record.record_id)
            if body is None or body != record.body:
                return record.model_copy(update={"metadata": {**record.metadata, "reply_complete": False}})
            return record.with_linked_reply(body)
        return record

    def project_current_reply(self, record: Record) -> Record:
        with self.read_uow() as conn:
            return self.project_reply(conn, record)

    def iter_records_snapshot(self, page_size: int = 500, *, project_replies: bool = False) -> Iterator[Record]:
        """Yield all committed Records in (stream_id, position) order, from ONE read snapshot.

        Extension projections can rebuild without coupling to SQLite row layouts
        or private Core mappers. The snapshot stays pinned across page yields.
        """
        if not _is_int(page_size) or page_size < 1:
            raise ValueError("source page size must be a positive integer")
        with self.read_uow() as conn:
            # Keep stream enumeration bounded, too; avoid materializing every ID.
            for stream in conn.execute("SELECT stream_id FROM streams ORDER BY stream_id"):
                position = 0
                while True:
                    rows = conn.execute(
                        "SELECT * FROM records WHERE stream_id=? AND position>? ORDER BY position LIMIT ?",
                        (stream["stream_id"], position, page_size),
                    ).fetchall()
                    if not rows:
                        break
                    for row in rows:
                        record = self._row_to_record(row)
                        yield self.project_reply(conn, record) if project_replies else record
                    position = rows[-1]["position"]

    def stream_head(self, stream_id: str) -> int:
        with self._read() as conn:
            self._require_stream(conn, stream_id)
            return conn.execute(
                "SELECT COALESCE(MAX(position), 0) FROM records WHERE stream_id = ?", (stream_id,)).fetchone()[0]

    # --- Offset
    def get_offset(self, peer_id: str, stream_id: str) -> Offset:
        """Absent row == effective zero (position 0, revision 1); never implies completion (OFF-001)."""
        with self._read() as conn:
            self._require_peers(conn, [peer_id])
            self._require_stream(conn, stream_id)
            row = conn.execute(
                "SELECT * FROM offsets WHERE peer_id = ? AND stream_id = ?", (peer_id, stream_id)).fetchone()
            if not row:
                return Offset(peer_id=peer_id, stream_id=stream_id, read_through_position=0, revision=1)
            return Offset(peer_id=peer_id, stream_id=stream_id,
                          read_through_position=row["read_through_position"], revision=row["revision"])

    def advance_offset_cas(self, peer_id: str, stream_id: str, new_position: int, expected_revision: int,
                           guard: Callable[..., None] | None = None) -> Offset:
        """Checks in order: references, revision CAS, monotonic (TD-03), head bound (TD-10). Accepted write bumps revision once."""
        if not _is_int(new_position) or new_position < 0:
            raise ValueError("new_position must be an integer >= 0")
        self._fire("offset.begin")
        with self._tx() as conn:
            if guard is not None:
                guard(conn, stream_id=stream_id, peer_id=peer_id)
            self._require_peers(conn, [peer_id])
            self._require_stream(conn, stream_id)
            row = conn.execute(
                "SELECT revision, read_through_position FROM offsets WHERE peer_id = ? AND stream_id = ?",
                (peer_id, stream_id)).fetchone()
            cur_rev, cur_pos = (row["revision"], row["read_through_position"]) if row else (1, 0)
            if cur_rev != expected_revision:
                raise CasMismatchError(
                    f"offset ({peer_id}, {stream_id}): expected revision {expected_revision}, actual {cur_rev}")
            if new_position < cur_pos:
                raise OffsetRegressionError(f"offset cannot move backward ({cur_pos} -> {new_position})")
            self._fire("offset.before_head_check")
            head = conn.execute(
                "SELECT COALESCE(MAX(position), 0) FROM records WHERE stream_id = ?", (stream_id,)).fetchone()[0]
            if new_position > head:
                raise OffsetBeyondHeadError(f"offset {new_position} exceeds committed head {head}")
            if row:
                conn.execute(
                    "UPDATE offsets SET read_through_position = ?, revision = revision + 1 "
                    "WHERE peer_id = ? AND stream_id = ? AND revision = ?",
                    (new_position, peer_id, stream_id, expected_revision))
            else:
                conn.execute(
                    "INSERT INTO offsets (peer_id, stream_id, read_through_position, revision) VALUES (?, ?, ?, 2)",
                    (peer_id, stream_id, new_position))
            return Offset(peer_id=peer_id, stream_id=stream_id, read_through_position=new_position,
                          revision=cur_rev + 1)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> Record:
        return Record(
            record_id=row["record_id"],
            stream_id=row["stream_id"],
            position=row["position"],
            author_peer_id=row["author_peer_id"],
            kind=row["kind"],
            body=json.loads(row["body_json"]) if row["body_json"] is not None else None,
            targets=json.loads(row["targets_json"]),
            reply_to=row["reply_to"],
            refs=json.loads(row["refs_json"]),
            metadata=json.loads(row["metadata_json"]),
            idempotency_key=row["idempotency_key"],
            payload_digest=row["payload_digest"],
            created_at=row["created_at"],
            appended_at=row["appended_at"],
        )
