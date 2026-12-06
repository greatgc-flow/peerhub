import json
import sqlite3
from contextlib import closing

import pytest

from peerhub.extensions import ask_budgets


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("""
            CREATE TABLE records(record_id TEXT, stream_id TEXT, author_peer_id TEXT, metadata_json TEXT);
            CREATE TABLE bridge_deliveries(delivery_id TEXT, seq INTEGER, record_id TEXT, stream_id TEXT,
                peer_id TEXT, session_handle TEXT, session_generation INTEGER, certainty TEXT);
            CREATE TABLE bridge_session_history(session_handle TEXT, stream_id TEXT, peer_id TEXT,
                session_generation INTEGER, runtime_kind TEXT, workspace_generation TEXT);
            CREATE TABLE bridge_evidence(seq INTEGER PRIMARY KEY, delivery_id TEXT, stream_id TEXT,
                peer_id TEXT, kind TEXT, certainty TEXT, detail TEXT);
            INSERT INTO bridge_session_history VALUES ('h', 'task:3', 'cx', 1, 'cx', 'first');
        """)
        yield conn


def deliver(db, n, counts=None, *, epoch="first", handle="h", generation=1, scope="session_cumulative"):
    db.execute("INSERT INTO records VALUES (?, 'task:3', 'lead', ?)",
               (f"p{n}", json.dumps({"workspace_generation": epoch})))
    db.execute("INSERT INTO bridge_deliveries VALUES (?, ?, ?, 'task:3', 'cx', 'h', 1, 'TERMINAL')",
               (f"d{n}", n, f"p{n}"))
    if counts is not None:
        telemetry = dict(handle=handle, generation=generation, provider_kind="cx", observed_at=n,
                         usage=dict(scope=scope, coverage={"state": "MEASURED"},
                                    normalized=dict(zip(("provider_input_tokens", "output_tokens"), counts))))
        db.execute("INSERT INTO bridge_evidence VALUES (?, ?, 'task:3', 'cx', 'session_telemetry', 'TERMINAL', ?)",
                   (n, f"d{n}", json.dumps(telemetry)))


def test_consecutive_delta(db):
    deliver(db, 1, (100, 10))
    deliver(db, 2, (160, 25))
    assert ask_budgets.cohort_delivery_delta(db, "d2", "first") == (60, 15, None)


def test_first_in_session_unknown(db):
    deliver(db, 1, (100, 10))
    assert ask_budgets.cohort_delivery_delta(db, "d1", "first") == (None, None, "no_baseline")


@pytest.mark.parametrize("counts", [(40, 5), (160, 5), (40, 15)])
def test_counter_reset(db, counts):
    deliver(db, 1, (100, 10))
    deliver(db, 2, counts)
    assert ask_budgets.cohort_delivery_delta(db, "d2", "first") == (None, None, "meter_regressed")


def test_foreign_session(db):
    deliver(db, 1, (100, 10), handle="j")
    deliver(db, 2, (160, 25))
    assert ask_budgets.cohort_delivery_delta(db, "d2", "first") == (None, None, "foreign_session")


def test_resume_after_restore(db):
    deliver(db, 1, (100, 10))
    deliver(db, 2, (160, 25), epoch="second")
    assert ask_budgets.cohort_delivery_delta(db, "d2", "second") == (None, None, "restore_boundary")


def test_missing_middle_delivery(db):
    deliver(db, 1, (100, 10))
    deliver(db, 2)
    deliver(db, 3, (160, 25))
    assert ask_budgets.cohort_delivery_delta(db, "d3", "first") == (None, None, "meter_gap")


def test_legacy_unbound(db):
    deliver(db, 1, (100, 10), generation=None)
    assert ask_budgets.cohort_delivery_delta(db, "d1", "first") == (None, None, "legacy_unbound")


def test_delivery_scope_does_not_require_baseline(db):
    deliver(db, 1, (60, 15), scope="delivery")
    assert ask_budgets.cohort_delivery_delta(db, "d1", "first") == (60, 15, None)
