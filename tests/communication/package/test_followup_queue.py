from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from peerhub.core.schema_version import SchemaVersionError
from peerhub.extensions.followup_queue import SCHEMA_VERSION, FollowupScope, FollowupStore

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
        assert tables == {"followups", "followup_revisions", "sqlite_sequence"}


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

        # A pre-limit v1 queue may already have retained an oversized prompt.
        with conn:
            conn.execute("UPDATE followups SET prompt = ? WHERE queue_id = ?", (text + "🪶x", rest))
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
