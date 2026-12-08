from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from peerhub.core.schema_version import SchemaVersionError
from peerhub.extensions.followup_queue import (
    LEGACY_NOT_RECORDED, PAGE_LIMIT, SCHEMA_VERSION, FollowupScope, FollowupStore, Submission,
    advance_frontier_sql, canonical_submission, claim_prefix_sql, ensure_schema, list_page_sql, read_frontier_sql,
    schema_layout, settle_sql, stage_sql,
)

SCOPE = FollowupScope("lead", "gen1")


class Stream:
    """One stream claim: whoever acquires first starts the single provider turn."""

    def __init__(self) -> None:
        self.holder: str | None = None
        self.starts = 0

    def acquire(self, who: str) -> bool:
        if self.holder is not None:
            return False
        self.holder = who
        self.starts += 1
        return True


def stage(store: FollowupStore, key: str, text: str, *, heavy: bool = False) -> str:
    return store.stage(SCOPE, key, "lane", "sg1", "turn1", text, allow_heavy=heavy)


def test_staging_spends_no_quota(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "q.db")) as conn:
        wakes: list[str] = []
        store = FollowupStore(conn, wakes.append)
        first = stage(store, "r1", "one")
        assert stage(store, "r1", "one") == first
        with pytest.raises(ValueError, match="different follow-up"):
            stage(store, "r1", "other")
        assert store.cancel(SCOPE, stage(store, "r2", "two"))
        assert [e.prompt for e in store.entries(SCOPE, "lane")] == [None]
        assert wakes and set(wakes) == {"lane"}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert tables == {
            "followups", "followup_revisions", "followup_batches", "followup_frontiers", "followup_imports",
            "followup_schema", "sqlite_sequence",
        }


def test_idle_enqueue_races_direct_ask() -> None:
    for direct_first in (False, True):
        with closing(sqlite3.connect(":memory:")) as conn:
            store = FollowupStore(conn)
            stream = Stream()
            ids = [stage(store, "a", "A"), stage(store, "b", "B")]
            if direct_first:
                assert stream.acquire("direct")
            result = store.claim_prefix(SCOPE, "lane", "sg1", lambda: stream.acquire("queue"))
            if direct_first:
                assert result.batch is None and result.held_reason == "stream_busy"
                assert [e.queue_id for e in store.entries(SCOPE, "lane")] == ids
                assert {e.state for e in store.entries(SCOPE, "lane")} == {"pending"}
                stream.holder = None  # settlement wake
                result = store.claim_prefix(SCOPE, "lane", "sg1", lambda: stream.acquire("queue"))
            else:
                assert result.batch is not None
                assert not stream.acquire("direct")
            assert result.batch is not None and [e.queue_id for e in result.batch.entries] == ids
            assert stream.starts == (2 if direct_first else 1) and result.batch.prompt == "A\n\nB"


def test_clean_terminal_drains_fifo_prefix_as_one_resume() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        ids = [stage(store, key, key) for key in ("x", "y", "z")]
        first = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True)
        assert first.batch is not None and [e.queue_id for e in first.batch.entries] == ids
        late = stage(store, "late", "late")
        assert store.reserve_invocation(first.batch, 7)
        assert store.settle(first.batch, 7, "prompt:1", "receipt:7")
        second = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True)
        assert second.batch is not None and [e.queue_id for e in second.batch.entries] == [late]
        assert store.entries(SCOPE, "lane")[0].state == "claimed"


def test_cancel_racing_claim_has_one_winner() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        queue_id = stage(store, "a", "A")
        claimed = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True)
        assert claimed.batch is not None and not store.cancel(SCOPE, queue_id)
        other = stage(store, "b", "B")
        assert store.cancel(SCOPE, other)
        assert store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch is None
        assert not store.cancel(FollowupScope("other", "gen1"), queue_id)


def test_restart_after_claim_never_double_sends(tmp_path: Path) -> None:
    path = tmp_path / "q.db"
    with closing(sqlite3.connect(path)) as conn:
        store = FollowupStore(conn)
        stage(store, "a", "A")
        stage(store, "b", "B")
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None
    with closing(sqlite3.connect(path)) as conn:  # restart before invocation: resumes the queue
        store = FollowupStore(conn)
        assert store.recover(SCOPE, "lane") == 2
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None and store.reserve_invocation(batch, 9)
    with closing(sqlite3.connect(path)) as conn:  # restart after provider start: hold, never resend
        store = FollowupStore(conn)
        assert store.recover(SCOPE, "lane") == 2
        assert store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch is None
        assert {(e.state, e.hold_reason) for e in store.entries(SCOPE, "lane")} == {("held", "started_unreconciled")}


def test_followup_revision_preserves_original_retry_and_fifo(tmp_path: Path) -> None:
    path = tmp_path / "q.db"
    with closing(sqlite3.connect(path)) as conn:
        store = FollowupStore(conn)
        head = stage(store, "head", "original")
        tail = stage(store, "tail", "tail")
        assert store.revise(SCOPE, head, "rev-1", 0, "edited 🪶", allow_heavy=True) == 1
        assert store.revise(SCOPE, head, "rev-2", 1, "latest", allow_heavy=True) == 2
        assert not store.cancel(SCOPE, head)
        assert not store.cancel(SCOPE, head, expected_revision=1)

    with closing(sqlite3.connect(path)) as conn:
        store = FollowupStore(conn)
        assert stage(store, "head", "original") == head
        with pytest.raises(ValueError, match="different follow-up"):
            stage(store, "head", "latest", heavy=True)
        assert store.revise(SCOPE, head, "rev-1", 0, "edited 🪶", allow_heavy=True) == 1
        for changed_rev, changed_text, changed_consent in ((1, "edited 🪶", True), (0, "changed", True), (0, "edited 🪶", False)):
            with pytest.raises(ValueError, match="different revision"):
                store.revise(SCOPE, head, "rev-1", changed_rev, changed_text, allow_heavy=changed_consent)
        assert store.revise(SCOPE, head, "stale", 1, "stale", allow_heavy=False) is None
        assert store.revise(FollowupScope("other", "gen1"), head, "rev-1", 0, "edited 🪶", allow_heavy=True) is None
        assert store.inspect(FollowupScope("lead", "old"), head) is None
        pending = store.inspect(SCOPE, head)
        assert pending is not None and (pending.revision, pending.prompt, pending.allow_heavy) == (2, None, True)
        with pytest.raises(ValueError, match="UTF-8"):
            store.revise(SCOPE, head, "oversized", 2, "🪶" * 16385, allow_heavy=False)
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None and batch.prompt == "latest\n\ntail"
        assert [(e.queue_id, e.revision) for e in batch.entries] == [(head, 2), (tail, 0)]
        assert store.revise(SCOPE, head, "too-late", 2, "after claim", allow_heavy=False) is None
        assert store.reserve_invocation(batch, 1) and store.settle(batch, 1, "p", "r")
        delivered = store.inspect(SCOPE, head, with_prompt=True)
        assert delivered is not None
        assert (delivered.state, delivered.revision, delivered.prompt, delivered.prompt_ref, delivered.receipt_ref) == (
            "delivered", 2, "latest", "p", "r",
        )


def test_followup_revision_and_cancel_compete_on_same_version(tmp_path: Path) -> None:
    path = tmp_path / "q.db"
    with closing(sqlite3.connect(path)) as conn:
        queue_id = stage(FollowupStore(conn), "head", "original")
    ready = Barrier(2, timeout=10)

    def race(revise: bool) -> bool:
        with closing(sqlite3.connect(path, autocommit=True)) as conn:
            store = FollowupStore(conn)
            ready.wait()
            if revise:
                return store.revise(SCOPE, queue_id, "rev", 0, "revised", allow_heavy=False) == 1
            return store.cancel(SCOPE, queue_id, expected_revision=0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        revised, cancelled = pool.map(race, (True, False))
    assert revised != cancelled
    with closing(sqlite3.connect(path)) as conn:
        entry = FollowupStore(conn).inspect(SCOPE, queue_id, with_prompt=True)
        assert entry is not None
        assert (entry.state, entry.revision, entry.prompt) == (
            ("pending", 1, "revised") if revised else ("cancelled", 0, "original")
        )


def test_followup_revision_request_key_cannot_retarget_same_scope() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        head = stage(store, "head", "first")
        tail = stage(store, "tail", "second")
        assert store.revise(SCOPE, head, "rev", 0, "amended", allow_heavy=False) == 1
        with pytest.raises(ValueError, match="different revision"):
            store.revise(SCOPE, tail, "rev", 0, "amended", allow_heavy=False)
        assert store.revise(SCOPE, tail, "rev-tail", 0, "amended", allow_heavy=False) == 1
        for elsewhere in (FollowupScope("other", "gen1"), FollowupScope("lead", "gen2")):
            assert store.revise(elsewhere, head, "rev", 0, "amended", allow_heavy=False) is None
            own = store.stage(elsewhere, "head", "lane", "sg1", "turn1", "one")
            assert store.revise(elsewhere, own, "rev", 0, "amended", allow_heavy=False) == 1


def test_heavy_without_consent_holds_prefix() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        stage(store, "a", "A", heavy=True)
        blocked = stage(store, "b", "B")
        stage(store, "c", "C", heavy=True)
        result = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True, heavy=True)
        assert result.batch is not None and len(result.batch.entries) == 1
        assert result.held_reason == "heavy_consent_required"
        assert store.entries(SCOPE, "lane")[1].queue_id == blocked
        assert [e.state for e in store.entries(SCOPE, "lane")] == ["claimed", "pending", "pending"]
        head = FollowupStore(sqlite3.connect(":memory:"))
        head.stage(SCOPE, "h", "lane", "sg1", "t", "H")
        result = head.claim_prefix(SCOPE, "lane", "sg1", lambda: True, heavy=True)
        assert result.batch is None and result.held_reason == "heavy_consent_required"
        assert [e.state for e in head.entries(SCOPE, "lane")] == ["pending"]


def test_uncertain_writable_turn_retains_followups() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        queue_id = stage(store, "a", "A secret")
        assert store.hold_stream(SCOPE, "lane", "uncertain") == 1
        assert store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch is None
        (entry,) = store.entries(SCOPE, "lane", with_prompt=True)
        assert (entry.queue_id, entry.state, entry.hold_reason, entry.prompt) == (queue_id, "held", "uncertain", "A secret")
        assert store.cancel(SCOPE, queue_id)
        changed = stage(store, "b", "B")
        assert store.claim_prefix(SCOPE, "lane", "sg2", lambda: True).held_reason == "stream_generation_changed"
        assert {e.state for e in store.entries(SCOPE, "lane")} == {"held"} and changed


def test_staging_after_hold_is_not_claimed_ahead_of_held_head() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        stage(store, "a", "A")
        assert store.hold_stream(SCOPE, "lane", "uncertain") == 1
        stage(store, "b", "B")
        starts: list[int] = []
        result = store.claim_prefix(SCOPE, "lane", "sg1", lambda: starts.append(1) is None)
        assert result.batch is None and result.held_reason == "uncertain" and not starts
        assert [e.state for e in store.entries(SCOPE, "lane")] == ["held", "pending"]


def test_claimed_batch_blocks_later_claims() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        stage(store, "a", "A")
        assert store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch is not None
        stage(store, "b", "B")
        assert store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch is None


def test_hold_batch_moves_live_claim_to_held() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        stage(store, "a", "A")
        stage(store, "b", "B")
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None and store.reserve_invocation(batch, 3)
        assert store.hold_batch(batch, "uncertain") == 2
        assert not store.settle(batch, 3, "p", "r")
        got = store.entries(SCOPE, "lane", with_prompt=True)
        assert {(e.state, e.hold_reason) for e in got} == {("held", "uncertain")}
        assert [e.prompt for e in got] == ["A", "B"]
        assert store.hold_batch(batch, "again") == 0


def test_cancel_refuses_started_entry() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        queue_id = stage(store, "a", "A")
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None and store.reserve_invocation(batch, 4)
        assert store.recover(SCOPE, "lane") == 1
        assert not store.cancel(SCOPE, queue_id)
        assert store.entries(SCOPE, "lane")[0].state == "held"


def test_schema_version_stamped_and_future_refused(tmp_path: Path) -> None:
    path = tmp_path / "q.db"
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        FollowupStore(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        FollowupStore(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with closing(sqlite3.connect(path)) as conn, pytest.raises(SchemaVersionError):
        FollowupStore(conn)


def test_followup_v1_migration_preserves_bytes_and_rolls_back_on_failure(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    original = "prefix\r\n한글 🪶\n"
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.executescript("""
            CREATE TABLE followups (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, caller TEXT NOT NULL, generation TEXT NOT NULL,
                request_key TEXT NOT NULL, queue_id TEXT NOT NULL UNIQUE, stream TEXT NOT NULL,
                stream_generation TEXT NOT NULL, predecessor TEXT NOT NULL, prompt TEXT NOT NULL,
                allow_heavy INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending', batch_id TEXT,
                invocation_id INTEGER, hold_reason TEXT, prompt_ref TEXT, receipt_ref TEXT,
                UNIQUE (caller, generation, request_key)
            );
            PRAGMA user_version = 1;
        """)
        conn.execute("""
            INSERT INTO followups (seq, caller, generation, request_key, queue_id, stream, stream_generation,
                predecessor, prompt, allow_heavy) VALUES (7, ?, ?, 'original', 'legacy', 'lane', 'sg1', 'turn1', ?, 1)
        """, (SCOPE.caller, SCOPE.generation, original))

        def fail_audit_ddl(action: int, name: str | None, *_: object) -> int:
            if action == sqlite3.SQLITE_CREATE_TABLE and name == "followup_revisions":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(fail_audit_ddl)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            FollowupStore(conn)
        conn.set_authorizer(None)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "revision" not in {row[1] for row in conn.execute("PRAGMA table_info(followups)")}

        store = FollowupStore(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        entry = store.inspect(SCOPE, "legacy", with_prompt=True)
        assert entry is not None and (entry.seq, entry.revision, entry.prompt, entry.allow_heavy) == (7, 0, original, True)
        assert store.revise(SCOPE, "legacy", "change", 0, "changed", allow_heavy=False) == 1
        assert stage(store, "original", original, heavy=True) == "legacy"

    with closing(sqlite3.connect(path)) as conn:
        store = FollowupStore(conn)
        assert conn.execute("SELECT prior_prompt FROM followup_revisions").fetchone()[0] == original
        assert store.revise(SCOPE, "legacy", "change", 0, "changed", allow_heavy=False) == 1


def test_followup_revision_rolls_back_body_when_audit_write_fails(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "q.db", autocommit=True)) as conn:
        wakes: list[str] = []
        store = FollowupStore(conn, wakes.append)
        head = stage(store, "head", "original")
        conn.execute("""
            CREATE TRIGGER reject_audit BEFORE INSERT ON followup_revisions
            BEGIN SELECT RAISE(ABORT, 'test blocked the audit'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="test blocked the audit"):
            store.revise(SCOPE, head, "revision", 0, "new", allow_heavy=True)
        entry = store.inspect(SCOPE, head, with_prompt=True)
        assert entry is not None and (entry.revision, entry.prompt, entry.allow_heavy) == (0, "original", False)
        assert wakes == ["lane"]
        conn.execute("DROP TRIGGER reject_audit")
        assert store.revise(SCOPE, head, "revision", 0, "new", allow_heavy=True) == 1
        assert wakes == ["lane", "lane"]


def test_followup_claim_drains_batches_of_32_without_skipping_fifo() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        ids = [stage(store, str(i), str(i)) for i in range(33)]
        first = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert first is not None
        assert [entry.queue_id for entry in first.entries] == ids[:32]
        assert store.reserve_invocation(first, 1)
        assert store.settle(first, 1, "prompt:1", "receipt:1")
        second = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert second is not None
        assert [entry.queue_id for entry in second.entries] == ids[32:]


def test_followup_batch_utf8_limit_includes_separator_and_holds_legacy_head() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        text = "🪶" * 16383
        with pytest.raises(ValueError, match="UTF-8"):
            stage(store, "oversized", text + "🪶x")
        head = stage(store, "head", text)
        boundary = stage(store, "boundary", "ab")
        rest = stage(store, "tail", "🪶")
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None
        assert [entry.queue_id for entry in batch.entries] == [head, boundary]
        assert len(batch.prompt.encode("utf-8")) == 65536
        assert store.reserve_invocation(batch, 1)
        assert store.settle(batch, 1, "prompt:1", "receipt:1")

        # A pre-limit v1 queue may already have retained an oversized prompt and recorded no submission digest.
        with conn:
            conn.execute("UPDATE followups SET prompt = ?, submission_digest = NULL WHERE queue_id = ?", (text + "🪶x", rest))
        assert stage(store, "tail", text + "🪶x") == rest
        later = stage(store, "later", "safe")
        claimed = store.claim_prefix(SCOPE, "lane", "sg1", lambda: pytest.fail("oversized head started"))
        assert claimed.batch is None and claimed.held_reason == "prompt_too_large"
        assert [(row.queue_id, row.state) for row in store.entries(SCOPE, "lane")] == [
            (rest, "held"), (later, "pending"),
        ]


@pytest.mark.parametrize("heavy", [False, True])
def test_oversized_legacy_hold_persists_in_autocommit_mode(tmp_path: Path, heavy: bool) -> None:
    database = tmp_path / "followups.db"
    with closing(sqlite3.connect(database, autocommit=True)) as conn:
        store = FollowupStore(conn)
        head = stage(store, "head", "intact")
        conn.execute("UPDATE followups SET prompt = ? WHERE queue_id = ?", ("x" * 65537, head))
        result = store.claim_prefix(SCOPE, "lane", "sg1", lambda: pytest.fail("legacy head dispatched"), heavy=heavy)
        assert result.batch is None and result.held_reason == "prompt_too_large"
        assert not conn.in_transaction
        with closing(sqlite3.connect(database, timeout=0)) as reader:
            assert reader.execute("SELECT state, hold_reason FROM followups WHERE queue_id = ?", (head,)).fetchone() == (
                "held", "prompt_too_large",
            )


LEGACY_V1_DDL = """
    CREATE TABLE followups (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, caller TEXT NOT NULL, generation TEXT NOT NULL,
        request_key TEXT NOT NULL, queue_id TEXT NOT NULL UNIQUE, stream TEXT NOT NULL,
        stream_generation TEXT NOT NULL, predecessor TEXT NOT NULL, prompt TEXT NOT NULL,
        allow_heavy INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending', batch_id TEXT,
        invocation_id INTEGER, hold_reason TEXT, prompt_ref TEXT, receipt_ref TEXT,
        UNIQUE (caller, generation, request_key)
    );
"""
LEGACY_V2_DDL = """
    ALTER TABLE followups ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE followup_revisions (
        queue_id TEXT NOT NULL REFERENCES followups(queue_id), caller TEXT NOT NULL, generation TEXT NOT NULL,
        revision INTEGER NOT NULL, request_key TEXT NOT NULL, prompt_digest BLOB NOT NULL,
        allow_heavy INTEGER NOT NULL, prior_prompt TEXT NOT NULL, prior_allow_heavy INTEGER NOT NULL,
        PRIMARY KEY (queue_id, revision), UNIQUE (caller, generation, request_key)
    );
"""


def layout_of(conn: sqlite3.Connection) -> dict[str, set[str]]:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'followup%'")]
    return {table: {r[1] for r in conn.execute(f"PRAGMA table_info({table})")} for table in tables}


def test_queue_helpers_join_caller_transaction_and_leave_core_version(tmp_path: Path) -> None:
    path = tmp_path / "bridge.db"
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("CREATE TABLE bridge_claims (stream_id TEXT PRIMARY KEY, owner_id TEXT)")
        conn.execute("PRAGMA user_version = 4")  # stands in for Core schema v4
        for commit in (False, True):
            conn.execute("BEGIN IMMEDIATE")
            ensure_schema(conn)
            queue_id = stage_sql(conn, SCOPE, "r1", "lane", "sg1", "turn1", "A", now=1.0)
            result = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=2.0, claim_fence="g1:c1")
            conn.execute("INSERT INTO bridge_claims VALUES ('lane', 'queue')")
            assert conn.in_transaction and result.batch is not None
            assert [e.queue_id for e in result.batch.entries] == [queue_id]
            conn.execute("COMMIT" if commit else "ROLLBACK")  # e.g. a failed stream-claim check
            if not commit:
                assert schema_layout(conn) == 0 and conn.execute("SELECT * FROM bridge_claims").fetchall() == []
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert schema_layout(conn) == SCHEMA_VERSION
        assert conn.execute("SELECT state FROM followups").fetchall() == [("claimed",)]
        assert conn.execute("SELECT claim_fence, claimed_at FROM followup_batches").fetchone() == ("g1:c1", 2.0)
        with pytest.raises(SchemaVersionError):  # the dedicated wrapper refuses a Core database
            FollowupStore(conn)


def test_future_queue_marker_is_refused_before_mutation() -> None:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as conn:
        conn.execute("BEGIN")
        ensure_schema(conn)
        conn.execute("UPDATE followup_schema SET version = ?", (SCHEMA_VERSION + 1,))
        conn.execute("COMMIT")
        before = conn.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
        conn.execute("BEGIN")
        with pytest.raises(SchemaVersionError, match="follow-up queue"):
            ensure_schema(conn)
        assert conn.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall() == before
        conn.execute("ROLLBACK")


@pytest.mark.parametrize("legacy", [1, 2])
def test_dedicated_legacy_queue_upgrades_to_fresh_layout(tmp_path: Path, legacy: int) -> None:
    fresh = tmp_path / "fresh.db"
    with closing(sqlite3.connect(fresh)) as conn:
        FollowupStore(conn)
        expected = layout_of(conn)
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.executescript(LEGACY_V1_DDL + (LEGACY_V2_DDL if legacy == 2 else "") + f"PRAGMA user_version = {legacy};")
        conn.execute("""
            INSERT INTO followups (seq, caller, generation, request_key, queue_id, stream, stream_generation,
                predecessor, prompt, allow_heavy, state) VALUES (5, 'lead', 'gen1', 'k', 'old', 'lane', 'sg1', 't0', 'é', 0,
                'claimed')
        """)
        assert schema_layout(conn) == legacy
        store = FollowupStore(conn, clock=lambda: 9.0)
        assert layout_of(conn) == expected and conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        old = store.inspect(SCOPE, "old", with_prompt=True)
        assert old is not None
        assert (old.seq, old.state, old.prompt, old.anchor, old.legacy_note, old.created_at, old.submission_digest) == (
            5, "claimed", "é", "t0", LEGACY_NOT_RECORDED, None, None)
        new = store.inspect(SCOPE, stage(store, "n", "N"))
        assert new is not None and (new.legacy_note, new.created_at, new.seq) == (None, 9.0, 6)


def test_original_submission_identity_survives_revision() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        facts = Submission(store_lineage="store-1", anchor_receipt="bridge:4", peer_id="cx", binding="b1",
                           model="m", effort="high", mode="readonly", grants=("web", "rg"), grant_fingerprint="fp")
        queue_id = store.stage(SCOPE, "r", "lane", "sg1", "turn1", "hello", submission=facts)
        reordered = Submission(**{**facts.__dict__, "grants": ("rg", "web")})
        assert store.stage(SCOPE, "r", "lane", "sg1", "turn1", "hello", submission=reordered) == queue_id
        assert store.revise(SCOPE, queue_id, "rev", 0, "edited", allow_heavy=True) == 1
        assert store.stage(SCOPE, "r", "lane", "sg1", "turn1", "hello", submission=facts) == queue_id
        for changed in ({"model": "other"}, {"effort": None}, {"grant_fingerprint": "fp2"}, {"binding": "b2"},
                        {"anchor_receipt": "bridge:5"}, {"grants": ("web",)}):
            with pytest.raises(ValueError, match="different follow-up"):
                store.stage(SCOPE, "r", "lane", "sg1", "turn1", "hello", submission=Submission(**{**facts.__dict__, **changed}))
        with pytest.raises(ValueError, match="different follow-up"):
            store.stage(SCOPE, "r", "lane", "sg1", "turn1", "hello")
        entry = store.inspect(SCOPE, queue_id)
        body = canonical_submission(SCOPE, "lane", "sg1", "turn1", "hello", False, facts)
        assert entry is not None and entry.submission_digest == sha256(body).digest()
        assert conn.execute("SELECT submission, model, effort, grant_fingerprint FROM followups").fetchone() == (
            body, "m", "high", "fp")
        assert entry.revision == 1 and entry.anchor == "turn1"


def test_followup_list_pages_by_seq_cursor_and_shows_history() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        ids = [stage(store, str(i), str(i)) for i in range(PAGE_LIMIT + 5)]
        assert store.cancel(SCOPE, ids[0])
        seen: list[str] = []
        after = 0
        while True:
            page = store.page(SCOPE, "lane", after_seq=after, limit=10_000)
            assert len(page.entries) <= PAGE_LIMIT
            seen += [e.queue_id for e in page.entries]
            if page.next_after is None:
                break
            after = page.next_after
        assert seen == ids[1:]
        stage(store, "late", "late")  # later enqueue appears after the cursor, never before
        history = list_page_sql(conn, SCOPE, "lane", limit=2, include_terminal=True)
        assert [(e.queue_id, e.state) for e in history.entries] == [(ids[0], "cancelled"), (ids[1], "pending")]
        assert history.next_after == history.entries[-1].seq
        assert list_page_sql(conn, FollowupScope("other", "gen1"), "lane", include_terminal=True).entries == ()


def test_dispatch_frontier_cas_is_separate_from_enqueue_anchor() -> None:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as conn:
        FollowupStore(conn)
        conn.execute("BEGIN")
        head = stage_sql(conn, SCOPE, "a", "lane", "sg1", "turn1", "A", now=1.0)
        assert advance_frontier_sql(conn, SCOPE, "lane", "sg1", expected=None, frontier="turn2", receipt="bridge:2", now=2.0)
        assert not advance_frontier_sql(conn, SCOPE, "lane", "sg1", expected="turn1", frontier="turn3", receipt=None, now=3.0)
        lost = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=4.0, check_frontier=True, expected_frontier="turn1")
        assert lost.batch is None and lost.held_reason == "frontier_changed"
        assert [r[0] for r in conn.execute("SELECT state FROM followups")] == ["pending"]
        won = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=4.0, check_frontier=True, expected_frontier="turn2")
        assert won.batch is not None and won.batch.frontier == "turn2"
        assert won.batch.entries[0].anchor == "turn1"
        assert conn.execute("SELECT members, frontier FROM followup_batches").fetchone() == (f'[["{head}",0]]', "turn2")
        conn.execute("UPDATE followups SET invocation_id = 1")
        assert settle_sql(conn, won.batch, 1, "p", "r", now=5.0, locator="lane@3", delivered_at=5.0)
        assert advance_frontier_sql(conn, SCOPE, "lane", "sg1", expected="turn2", frontier="turn3", receipt="r", now=5.0)
        frontier = read_frontier_sql(conn, SCOPE, "lane")
        assert frontier is not None and (frontier.frontier, frontier.version) == ("turn3", 2)
        conn.execute("COMMIT")


def test_admit_recheck_stops_prefix_without_bypass() -> None:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as conn:
        FollowupStore(conn)
        conn.execute("BEGIN")
        ids = [stage_sql(conn, SCOPE, key, "lane", "sg1", "t", key, now=1.0) for key in ("a", "revoked", "c")]
        head = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=2.0, admit=lambda e: "pact_unknown")
        assert head.batch is None and head.held_reason == "pact_unknown"
        assert [r[0] for r in conn.execute("SELECT state FROM followups")] == ["pending"] * 3
        result = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=2.0,
                                  admit=lambda e: "grant_revoked" if e.prompt == "revoked" else None)
        assert result.batch is not None and [e.queue_id for e in result.batch.entries] == ids[:1]
        assert result.held_reason == "grant_revoked"
        blocked = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=3.0, admit=lambda e: "grant_revoked")
        assert blocked.batch is None and blocked.held_reason == "batch_in_flight"
        conn.execute("ROLLBACK")


def test_stale_or_foreign_batch_writes_nothing() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        store = FollowupStore(conn)
        ids = [stage(store, key, key) for key in ("a", "b")]
        batch = store.claim_prefix(SCOPE, "lane", "sg1", lambda: True).batch
        assert batch is not None
        snapshot = conn.execute("SELECT * FROM followups ORDER BY seq").fetchall()
        for wrong in (replace(batch, entries=batch.entries[:1]), replace(batch, scope=FollowupScope("other", "gen1")),
                      replace(batch, batch_id="missing")):
            assert not store.reserve_invocation(wrong, 5)
        assert store.reserve_invocation(batch, 5)
        reserved = conn.execute("SELECT * FROM followups ORDER BY seq").fetchall()
        assert reserved != snapshot
        for wrong in (replace(batch, entries=batch.entries[:1]), replace(batch, scope=FollowupScope("lead", "gen2"))):
            assert not store.settle(wrong, 5, "p", "r")
        assert not store.settle(batch, 6, "p", "r")
        assert conn.execute("SELECT * FROM followups ORDER BY seq").fetchall() == reserved
        assert store.settle(batch, 5, "p", "r")
        assert {e.state for e in store.page(SCOPE, "lane", include_terminal=True).entries} == {"delivered"}
        assert [e.queue_id for e in batch.entries] == ids


@pytest.mark.parametrize("version", [1, 3])
def test_dedicated_store_refuses_versioned_non_queue_file(tmp_path: Path, version: int) -> None:
    path = tmp_path / "bridge.db"
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("CREATE TABLE bridge_claims (stream_id TEXT)")
        conn.execute(f"PRAGMA user_version = {version}")
        before = conn.execute("SELECT name FROM sqlite_master").fetchall()
        with pytest.raises(SchemaVersionError, match="not a follow-up queue"):
            FollowupStore(conn)
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == before
        assert conn.execute("PRAGMA user_version").fetchone()[0] == version


def test_admit_never_sees_an_unloaded_oversized_prompt() -> None:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as conn:
        FollowupStore(conn)
        conn.execute("BEGIN")
        head = stage_sql(conn, SCOPE, "a", "lane", "sg1", "t", "A", now=1.0)
        tail = stage_sql(conn, SCOPE, "b", "lane", "sg1", "t", "B", now=1.0)
        conn.execute("UPDATE followups SET prompt = ? WHERE queue_id = ?", ("x" * (2 * 65_536 + 1), tail))
        seen: list[str | None] = []
        result = claim_prefix_sql(conn, SCOPE, "lane", "sg1", now=2.0, admit=lambda e: seen.append(e.prompt))
        assert result.batch is not None and [e.queue_id for e in result.batch.entries] == [head]
        assert seen == ["A"]
        conn.execute("ROLLBACK")
