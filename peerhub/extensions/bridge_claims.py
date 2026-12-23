"""Fenced single-owner delivery claims (minimal kernel; TD-04 fencing, TD-19 expiry, TD-25 guard).

Extension-owned table `bridge_claims`; Core never imports this module. A token carries workspace generation + claim
generation + owner id. Takeover of an expired claim (`now >= expires_at`) increments the claim generation; a claim minted
under another workspace generation is stale. `guard(token)` plugs into Core writes (append response / Offset ack) so the
fence check and the write share one transaction. Full Bridge semantics (sessions, certainty) arrive in Wave 3.
"""
from __future__ import annotations

from peerhub.extensions.schema_guard import refuse_future_schema

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Generator

from peerhub.core.migrations import rollback_quietly
from peerhub.core.connection import SQLITE_BUSY_TIMEOUT_SECONDS, cap_busy_timeout, storage_timeout, storage_wait
from peerhub.core.store import UnknownReferenceError, storage_errors


# The surrounding query scopes e to the delivery and to evidence after marker m.
_EVENT_DETAIL = "CASE WHEN json_valid(e.detail) THEN e.detail END"
JOB_EXIT_EVIDENCE_SQL = (
    f"((e.kind IN ('processes_dead','runtime_timeout') AND json_extract({_EVENT_DETAIL},'$.proof')='job_active_zero' "
    f"AND json_extract({_EVENT_DETAIL},'$.invocation_no')="
    "json_extract(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.invocation_no')) "
    f"OR (e.kind IN ('runtime_timeout','runtime_error','no_terminal') AND json_type({_EVENT_DETAIL},'$.termination_confirmed')='true' "
    f"AND json_type({_EVENT_DETAIL},'$.orphan_deadline') IS NULL "
    f"AND (json_type({_EVENT_DETAIL},'$.invocation_no') IS NULL OR json_extract({_EVENT_DETAIL},'$.invocation_no')="
    "json_extract(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.invocation_no'))))"
)


def serialize_terminal_result(result: dict[str, Any]) -> str:
    """Encode terminal result text for the bridge's durable tables."""
    return json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ClaimHeldError(RuntimeError):
    """An existing owner still holds the claim fence."""

    def __init__(self, message: str, *, owner_id: str | None = None, invocation: sqlite3.Row | None = None) -> None:
        super().__init__(message)
        self.owner_id = owner_id
        self.invocation = invocation


class LaunchBusyError(RuntimeError):
    """The store already has activity and the resource gate is waiting."""


class StaleClaimError(RuntimeError):
    """Token is not the current claim (superseded, expired, wrong owner/generation, or another workspace generation)."""


class ClaimFinalizedError(RuntimeError):
    """This claim generation already recorded its terminal finalization."""


class ClaimScopeError(RuntimeError):
    """A valid claim was presented for a write targeting a different (stream, peer) scope."""


@dataclass(frozen=True)
class ClaimToken:
    workspace_generation: str
    generation: int
    owner_id: str
    peer_id: str
    stream_id: str


_DDL = """
CREATE TABLE IF NOT EXISTS bridge_claims (
    stream_id TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    expires_at REAL NOT NULL,
    lease_sec REAL NOT NULL,
    workspace_generation TEXT NOT NULL,
    PRIMARY KEY (stream_id, peer_id)
)"""
_DDL_FINAL = """
CREATE TABLE IF NOT EXISTS bridge_finalizations (
    stream_id TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    claim_generation INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    PRIMARY KEY (stream_id, peer_id, claim_generation)
)"""
_DDL_CALLERS = """
CREATE TABLE IF NOT EXISTS bridge_claim_callers (
    stream_id TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    claim_generation INTEGER NOT NULL,
    detail TEXT NOT NULL,
    PRIMARY KEY (stream_id, peer_id)
)"""
_DDL_LIVE_CLAIMS = ("CREATE INDEX IF NOT EXISTS idx_bc_workspace_expiry "
                    "ON bridge_claims(workspace_generation,expires_at)")
_SCHEMA_OBJECTS = {"bridge_claims", "bridge_finalizations", "bridge_claim_callers", "idx_bc_workspace_expiry"}


_FINALIZATION_TRIGGERS: dict[str, str] = {
    'bridge_finalizations_no_update': "CREATE TRIGGER bridge_finalizations_no_update BEFORE UPDATE ON bridge_finalizations BEGIN SELECT RAISE(ABORT, 'bridge_finalizations is append-only'); END",
    'bridge_finalizations_no_replace': "CREATE TRIGGER bridge_finalizations_no_replace BEFORE INSERT ON bridge_finalizations WHEN EXISTS (SELECT 1 FROM bridge_finalizations WHERE stream_id = NEW.stream_id AND peer_id = NEW.peer_id AND claim_generation = NEW.claim_generation) BEGIN SELECT RAISE(ABORT, 'bridge_finalizations is append-only'); END",
    'bridge_finalizations_no_rowid_replace': "CREATE TRIGGER bridge_finalizations_no_rowid_replace BEFORE INSERT ON bridge_finalizations WHEN NEW.rowid IS NOT NULL AND EXISTS (SELECT 1 FROM bridge_finalizations WHERE rowid = NEW.rowid) BEGIN SELECT RAISE(ABORT, 'bridge_finalizations is append-only'); END",
    'bridge_finalizations_no_delete': "CREATE TRIGGER bridge_finalizations_no_delete BEFORE DELETE ON bridge_finalizations BEGIN SELECT RAISE(ABORT, 'bridge_finalizations is append-only'); END",
}


def open_ask_snapshot(db: Path) -> sqlite3.Connection:
    """Open committed store state without initializing SQLite sidecars on an idle store."""
    wal = db.with_name(db.name + "-wal")
    uri = db.as_uri() + "?mode=ro&readonly_shm=1"
    try:
        has_wal = wal.stat().st_size > 0
    except FileNotFoundError:
        has_wal = False
    if not has_wal:
        uri += "&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def read_snapshot(db_path: str | os.PathLike[str]) -> Generator[sqlite3.Connection, None, None]:
    path = Path(db_path).resolve()
    uri = path.as_uri()
    with storage_errors(), storage_wait():
        for mode in ("ro", "rw"):
            conn = None
            try:
                try:
                    conn = sqlite3.connect(f"{uri}?mode={mode}", uri=True,
                                           timeout=storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS), isolation_level=None)
                    conn.row_factory = sqlite3.Row
                    conn.execute("PRAGMA query_only = ON")
                    conn.execute("BEGIN")
                    conn.execute("PRAGMA schema_version").fetchone()  # pin the snapshot and surface WAL startup errors
                except sqlite3.OperationalError as exc:
                    code = (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xFF
                    if code == sqlite3.SQLITE_CANTOPEN and not path.is_file():
                        raise FileNotFoundError(f"database not found: {path}") from exc
                    if mode == "rw" or code not in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY):
                        raise
                    # A writable handle can initialize or recover WAL sidecars. Keep queries read-only.
                    continue
                yield conn
                return
            finally:
                if conn is not None:
                    rollback_quietly(conn)
                    conn.close()


class ClaimStore:
    def __init__(self, db_path: str | os.PathLike[str], generation: Callable[[], str], clock: Callable[[], float] = time.time) -> None:
        self.db_path = str(db_path)
        self._generation = generation
        self._clock = clock
        refuse_future_schema(self.db_path)  # MIG-003: refuse a future schema before any DDL/DML
        if Path(self.db_path).is_file():
            with self.snapshot() as conn:
                if self._schema_state(conn) == (True, _FINALIZATION_TRIGGERS):
                    return
        with self._tx() as conn:
            ready, installed = self._schema_state(conn)
            if not ready:
                for statement in (_DDL, _DDL_FINAL, _DDL_CALLERS, _DDL_LIVE_CLAIMS):
                    conn.execute(statement)
            if installed != _FINALIZATION_TRIGGERS:
                for name in installed:
                    quoted = '"' + name.replace('"', '""') + '"'
                    conn.execute(f"DROP TRIGGER {quoted}")
                for statement in _FINALIZATION_TRIGGERS.values():
                    conn.execute(statement)

    @staticmethod
    def _schema_state(conn: sqlite3.Connection) -> tuple[bool, dict[str, str]]:
        objects = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','index') AND tbl_name IN "
            "('bridge_claims','bridge_finalizations','bridge_claim_callers')")}
        triggers = dict(conn.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name IN ('bridge_claims','bridge_finalizations')"))
        return _SCHEMA_OBJECTS <= objects, triggers

    def snapshot(self):
        return read_snapshot(self.db_path)

    @contextmanager
    def _tx(self):
        with self._writer(self.db_path) as conn:
            yield conn

    @staticmethod
    @contextmanager
    def _writer(path: str, *, uri: bool = False) -> Generator[sqlite3.Connection]:
        with storage_wait(), closing(sqlite3.connect(path, timeout=storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS),
                                                    isolation_level=None, uri=uri)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA recursive_triggers = ON;")  # INSERT OR REPLACE must fire the immutability triggers
            cap_busy_timeout(conn, SQLITE_BUSY_TIMEOUT_SECONDS)
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                rollback_quietly(conn)
                raise
            cap_busy_timeout(conn, SQLITE_BUSY_TIMEOUT_SECONDS)
            conn.execute("COMMIT")

    @classmethod
    def existing_transaction(cls, db: Path):
        """Open the writer boundary without creating or initializing the store."""
        refuse_future_schema(db)
        return cls._writer(db.resolve().as_uri() + "?mode=rw", uri=True)

    def workspace_generation(self) -> str:
        return self._generation()

    @staticmethod
    def read_claim(conn: sqlite3.Connection, peer_id: str, stream_id: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM bridge_claims WHERE stream_id=? AND peer_id=?", (stream_id, peer_id)).fetchone()

    @staticmethod
    def check_available(row: sqlite3.Row, peer_id: str, stream_id: str, owner_id: str | None,
                        workspace_generation: str | None, now: float) -> bool:
        live = row["workspace_generation"] == workspace_generation and now < row["expires_at"]
        if live and row["owner_id"] != owner_id:
            raise ClaimHeldError(f"claim for ({peer_id}, {stream_id}) held by {row['owner_id']!r}", owner_id=row["owner_id"])
        return live

    @staticmethod
    def check_no_downstream_initial(conn: sqlite3.Connection, stream: str, workspace_generation: str | None,
                                    now: float) -> None:
        """An initial downstream ask holds its predecessor `stream` while its claim is live. Reads only."""
        if conn.execute("SELECT 1 FROM bridge_claims c JOIN bridge_claim_callers a "
                        "ON a.stream_id=c.stream_id AND a.peer_id=c.peer_id AND a.claim_generation=c.generation "
                        "WHERE c.workspace_generation=? AND c.expires_at>? "
                        "AND json_extract(a.detail,'$.downstream_initial_from')=?",
                        (workspace_generation, now, stream)).fetchone():
            raise ClaimHeldError(f"an initial downstream ask holds a claim for predecessor {stream!r}")

    @staticmethod
    def reserved_job_hold(conn: sqlite3.Connection, claim: sqlite3.Row) -> sqlite3.Row | None:
        """Keep the matching job reservation across lease expiry until verified or overridden."""
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"bridge_deliveries", "bridge_invocations", "bridge_invocation_resolutions", "bridge_evidence"} <= tables:
            return None
        return conn.execute(
            "SELECT d.delivery_id,d.record_id,d.certainty,i.invocation_no FROM bridge_deliveries d "
            "JOIN bridge_invocations i ON i.delivery_id=d.delivery_id AND i.invocation_no="
            "(SELECT MAX(n.invocation_no) FROM bridge_invocations n WHERE n.delivery_id=d.delivery_id) "
            "JOIN bridge_evidence m ON m.seq=(SELECT MAX(seq) FROM bridge_evidence WHERE delivery_id=d.delivery_id "
            "AND kind='about_to_invoke') "
            "WHERE d.delivery_id=(SELECT delivery_id FROM bridge_deliveries WHERE stream_id=? AND peer_id=? "
            "ORDER BY seq DESC LIMIT 1) AND i.claim_generation=? AND d.acked=0 AND d.result_json IS NULL "
            "AND d.certainty!='TERMINAL' AND NOT EXISTS (SELECT 1 FROM bridge_invocation_resolutions r "
            "WHERE r.delivery_id=d.delivery_id AND r.invocation_no=i.invocation_no "
            "AND r.reason IN ('prespawn_failure','control_halt')) "
            "AND EXISTS (SELECT 1 FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id AND e.seq>m.seq "
            "AND e.kind IN ('launch_reserved','started') "
            f"AND (json_extract({_EVENT_DETAIL},'$.invocation_no')=i.invocation_no "
            f"OR (e.kind='started' AND json_type({_EVENT_DETAIL},'$.invocation_no') IS NULL)) "
            f"AND json_type({_EVENT_DETAIL},'$.provider_job')='text') "
            "AND NOT EXISTS (SELECT 1 FROM bridge_evidence e WHERE e.delivery_id=d.delivery_id AND e.seq>m.seq "
            "AND (e.kind IN ('refusal_detected','cancelled_before_invoke') OR "
            f"(e.kind='orphan_hold_overridden' AND json_extract({_EVENT_DETAIL},'$.invocation_no')=i.invocation_no) OR "
            f"{JOB_EXIT_EVIDENCE_SQL}))",
            (claim["stream_id"], claim["peer_id"], claim["generation"])).fetchone()

    def acquire(self, peer_id: str, stream_id: str, owner_id: str, lease_sec: float, *,
                caller: dict[str, Any] | None = None,
                busy: Callable[[sqlite3.Connection, str, float], bool] | None = None,
                prepare: Callable[[sqlite3.Connection, str, float], None] | None = None) -> ClaimToken:
        gen = self._generation()
        with self._tx() as conn:
            now = self._clock()
            if busy is not None and busy(conn, gen, now):
                raise LaunchBusyError()
            if prepare is not None:
                prepare(conn, gen, now)
            for table, col, val in (("peers", "peer_id", peer_id), ("streams", "stream_id", stream_id)):
                if conn.execute(f"SELECT 1 FROM {table} WHERE {col} = ?", (val,)).fetchone() is None:
                    raise UnknownReferenceError(f"unknown {col} {val!r}")
            row = self.read_claim(conn, peer_id, stream_id)
            live = row is not None and self.check_available(row, peer_id, stream_id, owner_id, gen, now)
            if row is not None and row["workspace_generation"] == gen:
                if self._generation() != gen:
                    raise StaleClaimError("workspace generation changed")
                if (held := self.reserved_job_hold(conn, row)) is not None:
                    raise ClaimHeldError("The reserved invocation has no verified exit", owner_id=row["owner_id"], invocation=held)
            if row is None:
                claim_gen = 1
                conn.execute("INSERT INTO bridge_claims VALUES (?,?,?,?,?,?,?)",
                             (stream_id, peer_id, owner_id, claim_gen, now + lease_sec, lease_sec, gen))
            else:
                claim_gen = row["generation"] if live else row["generation"] + 1  # renewal keeps G; takeover fences old tokens
                conn.execute(
                    "UPDATE bridge_claims SET owner_id=?, generation=?, expires_at=?, lease_sec=?, workspace_generation=? "
                    "WHERE stream_id=? AND peer_id=?",
                    (owner_id, claim_gen, now + lease_sec, lease_sec, gen, stream_id, peer_id))
            if caller is not None:
                conn.execute("INSERT INTO bridge_claim_callers VALUES (?,?,?,?) ON CONFLICT(stream_id,peer_id) "
                             "DO UPDATE SET claim_generation=excluded.claim_generation,detail=excluded.detail",
                             (stream_id, peer_id, claim_gen, json.dumps(caller, sort_keys=True, default=str)))
            elif live:
                conn.execute("DELETE FROM bridge_claim_callers WHERE stream_id=? AND peer_id=?", (stream_id, peer_id))
        return ClaimToken(gen, claim_gen, owner_id, peer_id, stream_id)

    def _check(self, conn: sqlite3.Connection, token: ClaimToken) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM bridge_claims WHERE stream_id=? AND peer_id=?",
                           (token.stream_id, token.peer_id)).fetchone()
        if row is None:
            raise StaleClaimError("no such claim")
        if token.workspace_generation != self._generation() or row["workspace_generation"] != token.workspace_generation:
            raise StaleClaimError("workspace generation changed")
        if row["owner_id"] != token.owner_id or row["generation"] != token.generation:
            raise StaleClaimError(f"claim superseded (current owner {row['owner_id']!r} generation {row['generation']})")
        if self._clock() >= row["expires_at"]:
            raise StaleClaimError("claim expired")
        return row

    def heartbeat(self, token: ClaimToken) -> ClaimToken:
        with self._tx() as conn:
            row = self._check(conn, token)
            conn.execute("UPDATE bridge_claims SET expires_at=? WHERE stream_id=? AND peer_id=?",
                         (self._clock() + row["lease_sec"], token.stream_id, token.peer_id))
        return token

    def renew(self, token: ClaimToken) -> ClaimToken:
        """Extend the current claim before expiry; generation is unchanged (CLM-001). Expired/superseded -> StaleClaimError."""
        return self.heartbeat(token)

    def release(self, token: ClaimToken) -> None:
        """Expire only the current owner's claim; preserve generation/fencing history."""
        with self._tx() as conn:
            self._check(conn, token)
            conn.execute("UPDATE bridge_claims SET expires_at=? WHERE stream_id=? AND peer_id=?",
                         (self._clock(), token.stream_id, token.peer_id))

    def transaction(self):  # public entry for the Bridge (same serialized write transaction)
        return self._tx()

    def now(self) -> float:
        return self._clock()

    def check(self, conn: sqlite3.Connection, token: ClaimToken) -> sqlite3.Row:
        return self._check(conn, token)

    @contextmanager
    def fenced(self, token: ClaimToken):
        """Write transaction that first verifies the current token (TD-25); raising inside rolls everything back."""
        with self._tx() as conn:
            self._check(conn, token)
            yield conn

    def assert_current(self, token: ClaimToken) -> None:
        with self._tx() as conn:
            self._check(conn, token)

    def finalize_terminal(self, token: ClaimToken, result: dict[str, Any]) -> None:
        """Authoritative terminal finalization write; fenced by the current token in the same transaction (TD-25)."""
        with self._tx() as conn:
            self._check(conn, token)
            try:
                conn.execute("INSERT INTO bridge_finalizations VALUES (?,?,?,?)",
                             (token.stream_id, token.peer_id, token.generation, serialize_terminal_result(result)))
            except sqlite3.IntegrityError as e:
                raise ClaimFinalizedError(f"claim generation {token.generation} already finalized") from e

    def guard(self, token: ClaimToken) -> Callable[[sqlite3.Connection], None]:
        """Fence check to run inside a Core write transaction (same connection, same serialization point)."""

        def check(conn: sqlite3.Connection, *, stream_id: str | None = None, peer_id: str | None = None) -> None:
            if (stream_id is not None and stream_id != token.stream_id) or (peer_id is not None and peer_id != token.peer_id):
                raise ClaimScopeError(f"claim for ({token.peer_id}, {token.stream_id}) cannot authorize ({peer_id}, {stream_id})")
            self._check(conn, token)

        return check
