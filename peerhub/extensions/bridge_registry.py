"""Retained Bridge sessions, MRU pointers and fenced transaction operations."""
from __future__ import annotations

import re
import secrets
import sqlite3
from typing import Any, Callable, Mapping, cast

from peerhub.core.peer_kinds import CLI_PEER_ALIASES
from peerhub.extensions import delivery_projections, session_receipts

MAX_RETAINED = 20
MAX_AGE_S = 30 * 86400
POINTER_DDL = """CREATE TABLE IF NOT EXISTS bridge_sessions (
    stream_id TEXT NOT NULL, peer_id TEXT NOT NULL, session_handle TEXT NOT NULL REFERENCES bridge_session_history(session_handle),
    session_generation INTEGER NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(stream_id,peer_id))"""
DDL = (
    """CREATE TABLE IF NOT EXISTS bridge_session_history (
        session_handle TEXT PRIMARY KEY, stream_id TEXT NOT NULL, peer_id TEXT NOT NULL, runtime_kind TEXT NOT NULL,
        external_session_id TEXT NOT NULL, session_generation INTEGER NOT NULL, adapter_fingerprint TEXT NOT NULL,
        binding TEXT NOT NULL, resumable INTEGER NOT NULL CHECK(resumable IN (0,1)),
        state TEXT NOT NULL CHECK(state IN ('ACTIVE','FRESH','LOST','TOMBSTONED')), last_seen REAL NOT NULL,
        workspace_generation TEXT NOT NULL DEFAULT '', vendor_session_id TEXT, context_watermark INTEGER,
        bootstrap_truncated INTEGER, usage_json TEXT, context_watermark_version INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL, tombstoned_at REAL, UNIQUE(stream_id,peer_id,session_generation))""",
    """CREATE TABLE IF NOT EXISTS bridge_session_counters (
        stream_id TEXT NOT NULL, peer_id TEXT NOT NULL, next_generation INTEGER NOT NULL CHECK(next_generation>0), PRIMARY KEY(stream_id,peer_id))""",
    "CREATE INDEX IF NOT EXISTS idx_bsh_monitor_scope ON bridge_session_history(stream_id,peer_id,last_seen DESC,session_generation DESC,session_handle DESC)",
    "CREATE INDEX IF NOT EXISTS idx_bsh_monitor_live ON bridge_session_history(stream_id,peer_id,last_seen DESC,session_generation DESC,session_handle DESC) WHERE state!='TOMBSTONED'",
    "CREATE INDEX IF NOT EXISTS idx_bsh_monitor_active ON bridge_session_history(stream_id,peer_id,last_seen) WHERE state='ACTIVE' AND resumable=1 AND vendor_session_id IS NOT NULL AND context_watermark IS NOT NULL",
    """CREATE TRIGGER IF NOT EXISTS bridge_history_identity_immutable BEFORE UPDATE OF
        session_handle,stream_id,peer_id,session_generation,runtime_kind,external_session_id,adapter_fingerprint,binding,workspace_generation,created_at
        ON bridge_session_history BEGIN SELECT RAISE(ABORT,'session identity is immutable'); END""",
    "CREATE TRIGGER IF NOT EXISTS bridge_history_no_delete BEFORE DELETE ON bridge_session_history BEGIN SELECT RAISE(ABORT,'session audit rows are retained'); END",
    """CREATE TRIGGER IF NOT EXISTS bridge_history_no_replace BEFORE INSERT ON bridge_session_history
        WHEN EXISTS(SELECT 1 FROM bridge_session_history WHERE rowid=NEW.rowid OR session_handle=NEW.session_handle OR
            (stream_id=NEW.stream_id AND peer_id=NEW.peer_id AND session_generation=NEW.session_generation))
        BEGIN SELECT RAISE(ABORT,'session history is never replaced'); END""",
    """CREATE TRIGGER IF NOT EXISTS bridge_history_tombstone_final BEFORE UPDATE ON bridge_session_history
        WHEN OLD.state='TOMBSTONED' BEGIN SELECT RAISE(ABORT,'session tombstones are final'); END""",
)
_POINTER_INDEX = "CREATE INDEX IF NOT EXISTS idx_bs_monitor_peer ON bridge_sessions(peer_id,updated_at DESC,stream_id)"
_DELIVERY_SESSION_INDEX = "CREATE INDEX IF NOT EXISTS idx_bd_session ON bridge_deliveries(session_handle,seq)"
_QUOTA_INDEX = ("CREATE INDEX IF NOT EXISTS idx_obs_session_quota "
                "ON observations(subject_ref,kind,resource_pool_ref,effective_at_us DESC,capture_seq DESC)")
_PENDING_STATS_PREFIX = "pending_stats:"
_PROJECTION_REPAIR_DDL = (
    f"""CREATE TRIGGER IF NOT EXISTS bridge_history_track_stats AFTER INSERT ON bridge_session_history
        WHEN NOT EXISTS (SELECT 1 FROM bridge_session_monitor_stats WHERE session_handle=NEW.session_handle)
        BEGIN INSERT OR IGNORE INTO bridge_session_monitor_meta(name,version)
            VALUES ('{_PENDING_STATS_PREFIX}' || NEW.session_handle,0); END""",
    f"""CREATE TRIGGER IF NOT EXISTS bridge_stats_track_delete AFTER DELETE ON bridge_session_monitor_stats
        WHEN EXISTS (SELECT 1 FROM bridge_session_history WHERE session_handle=OLD.session_handle)
        BEGIN INSERT OR IGNORE INTO bridge_session_monitor_meta(name,version)
            VALUES ('{_PENDING_STATS_PREFIX}' || OLD.session_handle,0); END""",
    f"""CREATE TRIGGER IF NOT EXISTS bridge_stats_clear_pending AFTER INSERT ON bridge_session_monitor_stats
        BEGIN DELETE FROM bridge_session_monitor_meta WHERE name='{_PENDING_STATS_PREFIX}' || NEW.session_handle; END""",
)
SCHEMA_DDL = (*DDL, POINTER_DDL, _POINTER_INDEX, *delivery_projections.DDL, *_PROJECTION_REPAIR_DDL, _DELIVERY_SESSION_INDEX)


def needs_projection_repair(conn: sqlite3.Connection) -> bool:
    # A zero marks a pending per-session rebuild or an unfinished telemetry upgrade.
    return bool(conn.execute("SELECT COALESCE(MIN(version),0)<1 FROM bridge_session_monitor_meta").fetchone()[0])


def generate_session_handle() -> str:
    return "sess_" + secrets.token_hex(8)


def current(conn: sqlite3.Connection, stream: str, peer: str) -> sqlite3.Row | None:
    return conn.execute("SELECT h.* FROM bridge_sessions p JOIN bridge_session_history h ON h.session_handle=p.session_handle "
                        "AND h.stream_id=p.stream_id AND h.peer_id=p.peer_id AND h.session_generation=p.session_generation "
                        "WHERE p.stream_id=? AND p.peer_id=?", (stream, peer)).fetchone()


def generation(conn: sqlite3.Connection, stream: str, peer: str, gen: int | None) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM bridge_session_history WHERE stream_id=? AND peer_id=? AND session_generation=?", (stream, peer, gen)).fetchone()


def point(conn: sqlite3.Connection, row: Mapping[str, Any] | sqlite3.Row, now: float) -> None:
    conn.execute("INSERT INTO bridge_sessions VALUES (?,?,?,?,?) ON CONFLICT(stream_id,peer_id) DO UPDATE SET "
                 "session_handle=excluded.session_handle,session_generation=excluded.session_generation,updated_at=excluded.updated_at",
                 (row["stream_id"], row["peer_id"], row["session_handle"], row["session_generation"], now))


def native_mapping(row: Mapping[str, Any] | sqlite3.Row) -> bool:
    return row["runtime_kind"] in CLI_PEER_ALIASES or row["vendor_session_id"] is not None


def observed_vendor_session(result: Mapping[str, Any]) -> str | None:
    vendor = result.get("vendor_session")
    identity = cast(Mapping[str, Any], vendor).get("id") if isinstance(vendor, dict) else None
    return identity if (result.get("error") is None and isinstance(identity, str)
                        and re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", identity)) else None


def eligible(row: Mapping[str, Any] | sqlite3.Row, now: float) -> bool:
    if row["state"] not in ("ACTIVE", "FRESH") or not row["resumable"] or not 0 <= now-row["last_seen"] <= MAX_AGE_S:
        return False
    if native_mapping(row):
        return row["vendor_session_id"] is not None and row["context_watermark"] is not None and row["context_watermark_version"] == 1
    return True  # custom local RuntimeTarget continuity needs no native watermark


def ordered(conn: sqlite3.Connection, stream: str, peer: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM bridge_session_history WHERE stream_id=? AND peer_id=? AND state!='TOMBSTONED' "
                        "ORDER BY last_seen DESC,session_generation DESC,session_handle DESC", (stream, peer)).fetchall()


def repair(conn: sqlite3.Connection, stream: str, peer: str, now: float) -> None:
    pointer = current(conn, stream, peer)
    if pointer is not None and eligible(pointer, now):
        return
    candidate = next((r for r in ordered(conn, stream, peer) if eligible(r, now)), None)
    if candidate is None:
        conn.execute("DELETE FROM bridge_sessions WHERE stream_id=? AND peer_id=?", (stream, peer))
    else:
        point(conn, candidate, now)


def retention_removals(rows: list[sqlite3.Row], now: float) -> dict[str, str]:
    alive = [row for row in rows if now - row["last_seen"] <= MAX_AGE_S]
    removals = {row["session_handle"]: "retention_quota" for row in alive[MAX_RETAINED:]}
    removals.update({row["session_handle"]: "retention_max_age" for row in rows if now - row["last_seen"] > MAX_AGE_S})
    return removals


def prune(conn: sqlite3.Connection, stream: str, peer: str, now: float) -> None:
    retained = ordered(conn, stream, peer)
    removals = retention_removals(retained, now)
    for row in retained:
        reason = removals.get(row["session_handle"])
        if reason is not None:
            conn.execute("UPDATE bridge_session_history SET state='TOMBSTONED',tombstoned_at=? WHERE session_handle=? AND state!='TOMBSTONED'",
                         (now, row["session_handle"]))
            conn.execute("INSERT INTO bridge_session_events(stream_id,peer_id,event,from_state,to_state,generation,detail) VALUES (?,?,'tombstoned',?,'TOMBSTONED',?,?)",
                         (stream, peer, row["state"], row["session_generation"], session_receipts.dumps({
                             "session_handle": row["session_handle"], "reason": reason})))
    repair(conn, stream, peer, now)


def initialize(conn: sqlite3.Connection, upgrade: Callable[[sqlite3.Connection], None], fire: Callable[[str], None]) -> None:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(bridge_sessions)")}
    legacy = bool(columns) and "session_handle" not in columns
    # PR2 creates and seeds these tables atomically. Check before DDL: their
    # presence proves completed initialization, not the integrity of each row.
    seeded = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('bridge_session_counters','bridge_session_monitor_scope')")}
    need_scope_seed = legacy or len(seeded) != 2
    if legacy:
        for name, kind in (("workspace_generation", "TEXT NOT NULL DEFAULT ''"), ("vendor_session_id", "TEXT"),
                           ("context_watermark", "INTEGER"), ("bootstrap_truncated", "INTEGER"), ("usage_json", "TEXT"),
                           ("context_watermark_version", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:
                conn.execute(f"ALTER TABLE bridge_sessions ADD COLUMN {name} {kind}")
        upgrade(conn)  # PR1 consumed-context proof is permanent
    for stmt in DDL:
        conn.execute(stmt)
    if legacy:
        rows = conn.execute("SELECT * FROM bridge_sessions").fetchall()
        conn.execute("DROP TABLE bridge_sessions")
    else:
        rows = []
    conn.execute(POINTER_DDL)
    conn.execute(_POINTER_INDEX)
    for stmt in delivery_projections.DDL:
        conn.execute(stmt)
    for stmt in _PROJECTION_REPAIR_DDL:
        conn.execute(stmt)
    scope_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(bridge_session_monitor_scope)")}
    retained_columns_added = ("bridge_session_monitor_scope" not in seeded or
                              not {"retained_session_count", "retained_complete"} <= scope_columns)
    if "retained_session_count" not in scope_columns:
        conn.execute("ALTER TABLE bridge_session_monitor_scope ADD COLUMN retained_session_count INTEGER "
                     "CHECK(retained_session_count IS NULL OR retained_session_count>=0)")
    if "retained_complete" not in scope_columns:
        conn.execute("ALTER TABLE bridge_session_monitor_scope ADD COLUMN retained_complete INTEGER NOT NULL DEFAULT 0 "
                     "CHECK(retained_complete IN (0,1))")
    historical_cache: dict[tuple[str, str], tuple[dict[int, tuple[int | None, int | None, int]], tuple[int | None, int | None, int]]] = {}
    def historical(stream: str, peer: str) -> tuple[dict[int, tuple[int | None, int | None, int]], tuple[int | None, int | None, int]]:
        key = (stream, peer)
        if key not in historical_cache:
            historical_cache[key] = delivery_projections.historical_counts_by_generation(conn, stream, peer)
        return historical_cache[key]
    for row in rows:
        values = dict(row)
        values.update(session_handle=generate_session_handle(), created_at=row["last_seen"], tombstoned_at=None)
        names = list(values)
        conn.execute(f"INSERT INTO bridge_session_history ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", [values[n] for n in names])
        per_generation, scope_counts = historical(row["stream_id"], row["peer_id"])
        delivery_projections.initialize_stats(
            conn, values, session_receipts.binding_attributes(None), legacy=True,
            historical=per_generation.get(row["session_generation"], (None, None, 0)),
            historical_scope=scope_counts, history_created=True,
        )
        # Seed from all durable generation evidence, including overwritten legacy slots.
        maximum = conn.execute("SELECT MAX(g) FROM (SELECT session_generation g FROM bridge_deliveries WHERE stream_id=? AND peer_id=? "
                               "UNION ALL SELECT generation FROM bridge_session_events WHERE stream_id=? AND peer_id=? "
                               "UNION ALL SELECT session_generation FROM bridge_session_history WHERE stream_id=? AND peer_id=?)",
                               (row["stream_id"], row["peer_id"])*3).fetchone()[0]
        conn.execute("INSERT INTO bridge_session_counters VALUES (?,?,?)", (row["stream_id"], row["peer_id"], maximum+1))
        point(conn, values, row["last_seen"])
    # Historical/overwritten scopes need seeding on upgrade, not every ask.
    # Ordinary allocation and confirmed-call writers maintain the projections.
    if need_scope_seed:
        for scope in conn.execute("SELECT stream_id,peer_id,MAX(g) FROM (SELECT stream_id,peer_id,session_generation g FROM bridge_deliveries "
                                  "UNION ALL SELECT stream_id,peer_id,generation g FROM bridge_session_events) GROUP BY stream_id,peer_id").fetchall():
            conn.execute("INSERT INTO bridge_session_counters VALUES (?,?,?) ON CONFLICT(stream_id,peer_id) DO UPDATE SET next_generation=MAX(next_generation,excluded.next_generation)",
                         (scope[0], scope[1], (scope[2] or 0)+1))
            if not conn.execute("SELECT 1 FROM bridge_session_monitor_scope WHERE stream_id=? AND peer_id=?", (scope[0], scope[1])).fetchone():
                high = conn.execute("SELECT COALESCE(MAX(seq),0) FROM bridge_evidence").fetchone()[0]
                _generations, scope_counts = historical(scope[0], scope[1])
                retained = conn.execute("SELECT COUNT(*) FROM bridge_session_history WHERE stream_id=? AND peer_id=?",
                                        (scope[0], scope[1])).fetchone()[0]
                conn.execute("INSERT INTO bridge_session_monitor_scope(stream_id,peer_id,reuse_count,fresh_count,counts_complete,"
                             "coverage_start_seq,retained_session_count,retained_complete) VALUES (?,?,?,?,?,?,?,?)",
                             (scope[0], scope[1], *scope_counts, high, retained, int(not legacy)))
    # Older or repaired registries may retain session history without its
    # rebuildable per-session projection. Reconstruct only those missing rows;
    # terminal writers can then require the projection update to affect one row.
    missing_stats = conn.execute(
        "SELECT h.* FROM bridge_session_history h LEFT JOIN bridge_session_monitor_stats s "
        "ON s.session_handle=h.session_handle WHERE s.session_handle IS NULL").fetchall()
    for mapping in missing_stats:
        per_generation, scope_counts = historical(mapping["stream_id"], mapping["peer_id"])
        delivery_projections.initialize_stats(
            conn, mapping, session_receipts.binding_attributes(None), legacy=True,
            historical=per_generation.get(mapping["session_generation"], (None, None, 0)),
            historical_scope=scope_counts,
        )
    if retained_columns_added:
        complete = int(not legacy)
        grouped = conn.execute("SELECT stream_id,peer_id,COUNT(*) FROM bridge_session_history GROUP BY stream_id,peer_id").fetchall()
        for stream, peer, retained_count in grouped:
            high = int(conn.execute("SELECT COALESCE(MAX(seq),0) FROM bridge_evidence").fetchone()[0])
            conn.execute("INSERT INTO bridge_session_monitor_scope(stream_id,peer_id,reuse_count,fresh_count,counts_complete,"
                         "coverage_start_seq,retained_session_count,retained_complete) VALUES (?,?,NULL,NULL,0,?,?,?) "
                         "ON CONFLICT(stream_id,peer_id) DO UPDATE SET retained_session_count=excluded.retained_session_count,"
                         "retained_complete=excluded.retained_complete",
                         (stream, peer, high, int(retained_count), complete))
        conn.execute("UPDATE bridge_session_monitor_scope SET retained_session_count=0,retained_complete=? "
                     "WHERE retained_session_count IS NULL", (complete,))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bridge_deliveries)")}
    for name in ("session_handle", "session_snapshot_json"):
        if name not in cols:
            conn.execute(f"ALTER TABLE bridge_deliveries ADD COLUMN {name} TEXT")
    conn.execute(_DELIVERY_SESSION_INDEX)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='observations'").fetchone():
        conn.execute(_QUOTA_INDEX)
    conn.execute("DELETE FROM bridge_session_monitor_meta WHERE name GLOB ?", (f"{_PENDING_STATS_PREFIX}*",))
    conn.execute("DROP TABLE IF EXISTS bridge_session_stats_pending")  # superseded prototype projection
    session_receipts.repair_latest_telemetry_pointers(conn)
    fire("bridge.registry.before_commit")


def allocate(conn: sqlite3.Connection, values: dict[str, Any], binding: dict[str, Any], now: float) -> dict[str, Any]:
    stream, peer = values["stream_id"], values["peer_id"]
    conn.execute("INSERT OR IGNORE INTO bridge_session_counters VALUES (?,?,1)", (stream, peer))
    gen = conn.execute("SELECT next_generation FROM bridge_session_counters WHERE stream_id=? AND peer_id=?", (stream, peer)).fetchone()[0]
    conn.execute("UPDATE bridge_session_counters SET next_generation=next_generation+1 WHERE stream_id=? AND peer_id=?", (stream, peer))
    while True:
        handle = generate_session_handle()
        if not conn.execute("SELECT 1 FROM bridge_session_history WHERE session_handle=?", (handle,)).fetchone():
            break
    values = dict(values, session_handle=handle, session_generation=gen, last_seen=now, created_at=now,
                  context_watermark_version=1)
    names = list(values)
    conn.execute(f"INSERT INTO bridge_session_history ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", [values[n] for n in names])
    delivery_projections.initialize_stats(conn, values, binding, history_created=True)
    point(conn, values, now)
    prune(conn, stream, peer, now)
    # A newly allocated CLI has no vendor id yet, but remains the active allocation pointer.
    point(conn, values, now)
    return values
