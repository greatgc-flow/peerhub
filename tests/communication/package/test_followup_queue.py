from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from peerhub.extensions.followup_queue import FollowupScope, FollowupStore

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
        assert tables == {"followups", "sqlite_sequence"}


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
        changed = stage(store, "b", "B")
        assert store.claim_prefix(SCOPE, "lane", "sg2", lambda: True).held_reason == "stream_generation_changed"
        assert {e.state for e in store.entries(SCOPE, "lane")} == {"held"} and changed
        assert store.cancel(SCOPE, queue_id)
