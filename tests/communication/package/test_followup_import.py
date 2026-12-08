import ast
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess

import pytest

from peerhub.core.schema_version import SchemaVersionError
import peerhub.extensions.followup_import as followup_import
from peerhub.extensions.followup_import import (
    HOLD_CLAIMED, HOLD_TOO_LARGE, HOLD_UNPROVEN, MIGRATION_PROMPT_LABEL, ImportConflict, import_legacy_store,
    read_source_snapshot,
)
from peerhub.extensions.followup_queue import (
    BATCH_UTF8_LIMIT, LEGACY_NOT_RECORDED, SCHEMA_VERSION, FollowupScope, FollowupStore, cancel_sql, claim_prefix_sql,
    ensure_schema, schema_layout,
)

SCOPE = FollowupScope("lead", "gen1")
# Verbatim layout of the dedicated v1 store shipped in #781 (stamped user_version 1).
V1_DDL = """
    CREATE TABLE followups (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, caller TEXT NOT NULL, generation TEXT NOT NULL,
        request_key TEXT NOT NULL, queue_id TEXT NOT NULL UNIQUE, stream TEXT NOT NULL,
        stream_generation TEXT NOT NULL, predecessor TEXT NOT NULL, prompt TEXT NOT NULL,
        allow_heavy INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending', batch_id TEXT,
        invocation_id INTEGER, hold_reason TEXT, prompt_ref TEXT, receipt_ref TEXT,
        UNIQUE (caller, generation, request_key)
    );
"""
V2_DDL = """
    ALTER TABLE followups ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE followup_revisions (
        queue_id TEXT NOT NULL REFERENCES followups(queue_id), caller TEXT NOT NULL, generation TEXT NOT NULL,
        revision INTEGER NOT NULL, request_key TEXT NOT NULL, prompt_digest BLOB NOT NULL,
        allow_heavy INTEGER NOT NULL, prior_prompt TEXT NOT NULL, prior_allow_heavy INTEGER NOT NULL,
        PRIMARY KEY (queue_id, revision), UNIQUE (caller, generation, request_key)
    );
"""
# (seq, request_key, queue_id, stream, predecessor, prompt, allow_heavy, state, batch, invocation, hold, prompt_ref, receipt_ref)
ROWS = (
    (3, "k1", "q1", "lane", "t0", "first é\r\n  ", 0, "pending", None, None, None, None, None),
    (4, "k2", "q2", "lane", "t0", "claimed 字", 1, "claimed", "b1", 7, None, None, None),
    (8, "k3", "q3", "lane", "t0", "done", 0, "delivered", "b0", 5, None, "bridge:4", "bridge:5"),
    (9, "k4", "q4", "side", "s0", "dropped", 0, "cancelled", None, None, None, None, None),
    (11, "k5", "q5", "side", "s0", "kept", 0, "held", None, None, "stream_generation_changed", None, None),
    (12, "k6", "q6", "lane", "t0", "later", 0, "pending", None, None, None, None, None),
)
EXPECTED = {
    "q1": ("held", HOLD_UNPROVEN), "q2": ("held", HOLD_CLAIMED), "q3": ("delivered", None),
    "q4": ("cancelled", None), "q5": ("held", "stream_generation_changed"), "q6": ("held", HOLD_UNPROVEN),
}


def legacy_store(path: Path, rows: tuple[tuple[object, ...], ...] = ROWS, *, layout: int = 1) -> Path:
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.executescript(V1_DDL + (V2_DDL if layout == 2 else "") + f"PRAGMA user_version = {layout};")
        conn.executemany("""
            INSERT INTO followups (seq, caller, generation, request_key, queue_id, stream, stream_generation,
                predecessor, prompt, allow_heavy, state, batch_id, invocation_id, hold_reason, prompt_ref, receipt_ref)
            VALUES (?, 'lead', 'gen1', ?, ?, ?, 'sg1', ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
    return path


def core_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute("CREATE TABLE IF NOT EXISTS bridge_claims (stream_id TEXT PRIMARY KEY, owner_id TEXT)")
    conn.execute("PRAGMA user_version = 4")  # stands in for Core schema v4
    return conn


def fingerprint(path: Path) -> tuple[bytes, int, list[str]]:
    return sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns, sorted(p.name for p in path.parent.iterdir())


def dump(conn: sqlite3.Connection) -> list[object]:
    if schema_layout(conn) == 0:
        return []
    return [conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
            for table in ("followups", "followup_revisions", "followup_imports")]


def test_v1_import_preserves_bytes_fifo_and_holds_unproven(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    source = legacy_store(tmp_path / "src" / "legacy.db")
    before = fingerprint(source)
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        report = import_legacy_store(conn, source, now=50.0)
        assert fingerprint(source) == before  # read-only: bytes, mtime and sidecar files unchanged
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4 and schema_layout(conn) == SCHEMA_VERSION
        assert report.created == 6 and report.source_db_identity is not None
        assert report.source_db_identity.startswith("legacy-queue:") and str(source) not in report.source_db_identity
        assert {e.queue_id: (e.state, e.hold_reason) for e in report.entries} == EXPECTED
        rows = conn.execute("""
            SELECT queue_id, request_key, caller, generation, stream, stream_generation, predecessor,
                CAST(prompt AS BLOB), revision, legacy_note, submission, submission_digest, original_prompt_digest,
                binding, grant_fingerprint, model, effort, created_at, delivered_at, invocation_id, receipt_ref
            FROM followups ORDER BY seq
        """).fetchall()
        assert [r[0] for r in rows] == ["q1", "q2", "q3", "q4", "q5", "q6"]  # source FIFO order
        for row, src in zip(rows, ROWS, strict=True):
            assert row[:8] == (src[2], src[1], "lead", "gen1", src[3], "sg1", src[4], str(src[5]).encode("utf-8"))
            assert row[8:19] == (0, LEGACY_NOT_RECORDED, *(None,) * 9)  # absent history stays unknown
            assert row[19:] == (src[9], src[12])
        imports = conn.execute("""
            SELECT source_db_identity, source_queue_id, migration_prompt_digest, source_snapshot_digest, imported_at,
                receipt FROM followup_imports ORDER BY rowid
        """).fetchall()
        assert [r[1] for r in imports] == ["q1", "q2", "q3", "q4", "q5", "q6"]
        assert imports[0][2] == sha256(MIGRATION_PROMPT_LABEL + "first é\r\n  ".encode("utf-8")).digest()
        assert imports[0][2] != sha256("first é\r\n  ".encode("utf-8")).digest()
        assert {r[3] for r in imports} == {report.snapshot_digest} and {r[4] for r in imports} == {50.0}
        assert [r[5] for r in imports] == [e.receipt for e in report.entries]
        # Held legacy rows block the stream and a possibly started one cannot be cancelled.
        conn.execute("BEGIN IMMEDIATE")
        blocked = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=60.0,
                                   acquire_stream=lambda: pytest.fail("legacy row dispatched"))
        assert blocked.batch is None and blocked.held_reason == HOLD_UNPROVEN
        assert not cancel_sql(conn, SCOPE, "q2", expected_revision=0, now=60.0)
        conn.execute("ROLLBACK")


def test_reimport_is_noop_and_new_rows_join_the_same_source(tmp_path: Path) -> None:
    source = legacy_store(tmp_path / "legacy.db")
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        first = import_legacy_store(conn, source, now=1.0)
        state = dump(conn)
        again = import_legacy_store(conn, source, now=2.0)
        assert dump(conn) == state and again.created == 0 and again.entries == tuple(
            type(e)(e.source_queue_id, e.queue_id, e.state, e.hold_reason, e.receipt, False) for e in first.entries)
        with closing(sqlite3.connect(source, autocommit=True)) as writer:
            writer.execute("""
                INSERT INTO followups (caller, generation, request_key, queue_id, stream, stream_generation,
                    predecessor, prompt, allow_heavy) VALUES ('lead', 'gen1', 'k7', 'q7', 'lane', 'sg1', 't0', 'new', 0)
            """)
        grown = import_legacy_store(conn, source, now=3.0)
        assert grown.source_db_identity == first.source_db_identity and grown.created == 1
        assert grown.entries[-1].queue_id == "q7" and grown.entries[-1].state == "held"
        assert conn.execute("SELECT COUNT(*) FROM followup_imports").fetchone()[0] == 7


def _change_source_row(conn: sqlite3.Connection, source: Path) -> None:
    import_legacy_store(conn, source, now=1.0)
    with closing(sqlite3.connect(source, autocommit=True)) as writer:
        writer.execute("UPDATE followups SET state = 'delivered' WHERE queue_id = 'q1'")


def _native_queue_id(conn: sqlite3.Connection, source: Path) -> None:
    conn.execute("BEGIN")
    ensure_schema(conn)
    conn.execute("""
        INSERT INTO followups (caller, generation, request_key, queue_id, stream, stream_generation, predecessor,
            prompt, allow_heavy) VALUES ('other', 'gen9', 'x', 'q4', 'lane', 'sg1', 't0', 'native', 0)
    """)
    conn.execute("COMMIT")


def _native_request_key(conn: sqlite3.Connection, source: Path) -> None:
    conn.execute("BEGIN")
    ensure_schema(conn)
    conn.execute("""
        INSERT INTO followups (caller, generation, request_key, queue_id, stream, stream_generation, predecessor,
            prompt, allow_heavy) VALUES ('lead', 'gen1', 'k5', 'native', 'lane', 'sg1', 't0', 'native', 0)
    """)
    conn.execute("COMMIT")


@pytest.mark.parametrize(("setup", "reason"), [
    (_change_source_row, "source row q1 changed since its import; stop the legacy follow-up store"),
    (_native_queue_id, "destination queue ID q4 already belongs"), (_native_request_key, "request key of q5"),
])
def test_conflicting_source_or_queue_id_refuses_without_overwrite(tmp_path: Path, setup, reason: str) -> None:
    source = legacy_store(tmp_path / "legacy.db")
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        setup(conn, source)
        state = dump(conn)
        with pytest.raises(ImportConflict, match="nothing was imported") as refused:
            import_legacy_store(conn, source, now=5.0)
        assert reason in str(refused.value) and dump(conn) == state and not conn.in_transaction


def test_partial_failure_rolls_back_every_row(tmp_path: Path) -> None:
    source = legacy_store(tmp_path / "legacy.db")
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        conn.execute("BEGIN")
        ensure_schema(conn)
        conn.execute("""
            CREATE TRIGGER fail_mid_import BEFORE INSERT ON followup_imports WHEN NEW.source_queue_id = 'q3'
            BEGIN SELECT RAISE(ABORT, 'disk full'); END
        """)
        conn.execute("COMMIT")
        with pytest.raises(sqlite3.DatabaseError, match="disk full"):
            import_legacy_store(conn, source, now=1.0)
        assert dump(conn) == [[], [], []] and not conn.in_transaction
        conn.execute("DROP TRIGGER fail_mid_import")
        assert import_legacy_store(conn, source, now=2.0).created == 6


def test_layout2_source_keeps_its_recorded_revision(tmp_path: Path) -> None:
    source = legacy_store(tmp_path / "legacy.db", ROWS[:1], layout=2)
    with closing(sqlite3.connect(source, autocommit=True)) as writer:
        writer.execute("UPDATE followups SET revision = 1, prompt = 'revised' WHERE queue_id = 'q1'")
        writer.execute("""
            INSERT INTO followup_revisions VALUES ('q1', 'lead', 'gen1', 1, 'r1', ?, 0, 'first é', 0)
        """, (sha256(b"revised").digest(),))
    with closing(sqlite3.connect(tmp_path / "queue.db")) as conn:  # dedicated store, default isolation
        FollowupStore(conn)
        import_legacy_store(conn, source, now=1.0)
        assert conn.execute("SELECT revision, prompt, state FROM followups").fetchone() == (1, "revised", "held")
        assert conn.execute("SELECT revision, request_key, prior_prompt, revised_at FROM followup_revisions").fetchall() == [
            (1, "r1", "first é", None)]


def test_oversized_legacy_head_is_held_with_visible_reason(tmp_path: Path) -> None:
    big = (0, "k0", "q0", "lane", "t0", "é" * (BATCH_UTF8_LIMIT // 2 + 1), 0, "pending", None, None, None, None, None)
    source = legacy_store(tmp_path / "legacy.db", (big, ROWS[0]))
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        report = import_legacy_store(conn, source, now=1.0)
        assert [(e.queue_id, e.hold_reason) for e in report.entries] == [("q0", HOLD_TOO_LARGE), ("q1", HOLD_UNPROVEN)]


def _future_marker(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("BEGIN")
        ensure_schema(conn)
        conn.execute("UPDATE followup_schema SET version = ?", (SCHEMA_VERSION + 1,))
        conn.execute("COMMIT")


def _future_user_version(path: Path) -> None:
    legacy_store(path)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")


def _schema3_store(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        FollowupStore(conn)


def _no_queue(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("CREATE TABLE unrelated (x)")


@pytest.mark.parametrize(("make", "error"), [
    (_future_marker, SchemaVersionError), (_future_user_version, SchemaVersionError),
    (_schema3_store, ImportConflict), (_no_queue, ImportConflict),
])
def test_future_or_non_legacy_source_is_refused_before_mutation(tmp_path: Path, make, error) -> None:
    (tmp_path / "src").mkdir()
    source = tmp_path / "src" / "src.db"
    make(source)
    before = fingerprint(source)
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        with pytest.raises(error):
            import_legacy_store(conn, source, now=1.0)
        assert schema_layout(conn) == 0 and fingerprint(source) == before


def test_future_destination_and_self_import_are_refused(tmp_path: Path) -> None:
    source = legacy_store(tmp_path / "legacy.db")
    with closing(sqlite3.connect(source, autocommit=True)) as conn:
        with pytest.raises(ImportConflict, match="same database"):
            import_legacy_store(conn, source, now=1.0)
    destination = tmp_path / "future.db"
    _future_marker(destination)
    with closing(sqlite3.connect(destination, autocommit=True)) as conn:
        with pytest.raises(SchemaVersionError, match="follow-up queue"):
            import_legacy_store(conn, source, now=1.0)
        assert conn.execute("SELECT COUNT(*) FROM followups").fetchone()[0] == 0


def test_import_starts_no_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = ast.parse(Path(followup_import.__file__).read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert {name for name in imported if name and name.startswith("peerhub")} == {
        "peerhub.core.schema_version", "peerhub.extensions.followup_queue"}
    assert "subprocess" not in imported

    def no_start(*args: object, **kwargs: object) -> None:
        pytest.fail("import started a process")

    monkeypatch.setattr(subprocess, "Popen", no_start)
    source = legacy_store(tmp_path / "legacy.db")
    snapshot = read_source_snapshot(source)
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        assert import_legacy_store(conn, source, now=1.0).snapshot_digest == snapshot.digest


def test_utf16_source_imports_exact_utf8_prompt_bytes(tmp_path: Path) -> None:
    source = tmp_path / "legacy.db"
    with closing(sqlite3.connect(source, autocommit=True)) as conn:
        conn.execute("PRAGMA encoding = 'UTF-16le'")
        conn.execute("CREATE TABLE unrelated (x)")  # the encoding is fixed when the file is first written
    legacy_store(source, ROWS[:2])
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        with closing(sqlite3.connect(source)) as check:
            assert check.execute("PRAGMA encoding").fetchone()[0] == "UTF-16le"
        assert import_legacy_store(conn, source, now=1.0).created == 2
        assert conn.execute("SELECT CAST(prompt AS BLOB) FROM followups ORDER BY seq").fetchall() == [
            (str(ROWS[0][5]).encode("utf-8"),), ("claimed 字".encode("utf-8"),)]
        digest = conn.execute("SELECT migration_prompt_digest FROM followup_imports WHERE source_queue_id = 'q2'")
        assert digest.fetchone()[0] == sha256(MIGRATION_PROMPT_LABEL + "claimed 字".encode("utf-8")).digest()


@pytest.mark.parametrize(("encoding", "stored", "message"), [
    ("UTF-8", "X'66ff'", "not valid UTF-8"),  # invalid byte
    ("UTF-8", "X'eda080'", "not valid UTF-8"),  # UTF-8-encoded lone surrogate
    ("UTF-16le", "X'00d8'", "not valid UTF-16LE"),  # lone high surrogate
])
def test_undecodable_prompt_refuses_the_whole_import(tmp_path: Path, encoding: str, stored: str, message: str) -> None:
    source = tmp_path / "legacy.db"
    with closing(sqlite3.connect(source, autocommit=True)) as conn:
        conn.execute(f"PRAGMA encoding = '{encoding}'")
        conn.execute("CREATE TABLE unrelated (x)")
    legacy_store(source, ROWS[:1])
    with closing(sqlite3.connect(source, autocommit=True)) as conn:
        conn.execute(f"""
            INSERT INTO followups (caller, generation, request_key, queue_id, stream, stream_generation, predecessor,
                prompt, allow_heavy) VALUES ('lead', 'gen1', 'bad', 'qbad', 'lane', 'sg1', 't0', CAST({stored} AS TEXT), 0)
        """)
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        with pytest.raises(ImportConflict, match=message):
            import_legacy_store(conn, source, now=1.0)
        assert schema_layout(conn) == 0 and not conn.in_transaction


def test_empty_legacy_source_writes_nothing(tmp_path: Path) -> None:
    source = legacy_store(tmp_path / "legacy.db", ())
    with closing(core_db(tmp_path / "bridge.db")) as conn:
        conn.execute("BEGIN")
        ensure_schema(conn)
        conn.execute("COMMIT")
        report = import_legacy_store(conn, source, now=1.0)
        assert (report.source_db_identity, report.entries, report.created) == (None, (), 0)
        assert dump(conn) == [[], [], []]
