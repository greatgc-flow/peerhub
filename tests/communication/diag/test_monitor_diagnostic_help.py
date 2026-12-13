"""G2.1 / Appendix A3: scope-safe diagnostic guidance, caller scope, and input isolation."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from peerhub import _console
from peerhub.cli import app, diag_cmd, followup_cmd, monitor, support
from peerhub.cli.app import build_parser
from peerhub.cli.monitor_document import Row
from peerhub.cli.monitor_viewport import HELP_LINES, ViewState
from peerhub.extensions import (
    bridge_claims,
    bridge_ledger,
    bridge_registry,
    bridge_schema,
    caller,
    diag_running,
    followup_queue,
    monitor_read_model,
    stream_health,
)
from peerhub.extensions.bridge_ledger import BridgeLedger
from peerhub.extensions.followup_queue import FollowupScope
from tests.communication.diag.test_monitor_budget import compact_payload, document
from tests.communication.diag.test_monitor_plain_golden import full_payload
from tests.communication.harness.core import CoreHarness

pytestmark = [pytest.mark.integration, pytest.mark.diag]

ROOT = Path(__file__).resolve().parents[3]
MONITOR_DOC = ROOT / "docs" / "monitor.md"
NOW = 1_790_812_800.0
BINDING = "cx.standard/test-model/low#0123456789ab"

EXPECTED_DIAGNOSTIC_HELP = (
    "Diagnostic guidance",
    "Verify original DB and stream.",
    "Verify original peer.",
    "Same caller and generation.",
    "Match the original session.",
    "Labels may lose spaces.",
    "If unsure, stop.",
    "See docs/monitor.md.",
)

EXECUTABLE_PATTERNS = (
    re.compile(r"\bpeerhub\b"),
    re.compile(r"--db\b"),
    re.compile(r"\bdiag\s+(running|health)\b"),
    re.compile(r"\bfollowup\s+(list|show|enqueue|revise|cancel|import)\b"),
    re.compile(r"\bmonitor\s+(repair|abandon|open)\b"),
    re.compile(r"\brun\s+work\b"),
    re.compile(r"PEERHUB_RUN_WORKER"),
)


# ---------------------------------------------------------------------------
# Helpers for A3 fixtures
# ---------------------------------------------------------------------------

def _init_store(workspace: Path, *, generation: str = "gen-orig") -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "workspace.generation").write_text(generation, encoding="utf-8")
    h = CoreHarness(workspace)
    bridge_schema.initialize(bridge_claims.ClaimStore(h.db_path, generation), lambda _: None)
    with closing(sqlite3.connect(h.db_path)) as conn:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_be_session_call_once "
            "ON bridge_evidence(delivery_id) WHERE kind='session_call'"
        )
        followup_queue.ensure_schema(conn)
        conn.commit()
    return h.db_path


def _seed_stream_and_sessions(
    db: Path,
    *,
    stream: str = "s-orig",
    peer_p: str = "p1",
    peer_q: str = "p2",
    p_handle: str = "sess-p1-lost",
    p_gen: int = 1,
    q_handle: str = "sess-q1-ok",
    q_gen: int = 1,
) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO streams (stream_id, title, state, created_at) VALUES (?, ?, 'OPEN', ?)",
            (stream, stream, "2026-10-01T00:00:00Z"),
        )
        for peer in (peer_p, peer_q):
            conn.execute(
                "INSERT OR IGNORE INTO peers (peer_id, display_name, adapter_ref, created_at) VALUES (?, ?, ?, ?)",
                (peer, peer, "cli", "2026-10-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO stream_members (stream_id, peer_id) VALUES (?, ?)",
                (stream, peer),
            )
        # Delivery 1: original peer P -> LOST session P1
        conn.execute(
            "INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, metadata_json, "
            "idempotency_key, payload_digest, created_at, appended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("rec-p1", stream, 1, "user", "prompt", json.dumps({}), "ask:req-p1", "dig-p1",
             "2026-10-01T00:00:01Z", "2026-10-01T00:00:01Z"),
        )
        conn.execute(
            "INSERT INTO bridge_deliveries (delivery_id, seq, stream_id, peer_id, record_id, record_position, "
            "attempt, certainty, claim_generation, session_handle, acked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("del-p1", 1, stream, peer_p, "rec-p1", 1, 1, "NOT_STARTED", 1, p_handle, 0),
        )
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='del-p1'")
        conn.execute("UPDATE bridge_deliveries SET certainty='TERMINAL', acked=1 WHERE delivery_id='del-p1'")
        conn.execute(
            "INSERT INTO bridge_session_history ("
            "session_handle, stream_id, peer_id, runtime_kind, external_session_id, session_generation, "
            "adapter_fingerprint, binding, resumable, state, last_seen, workspace_generation, created_at"
            ") VALUES (?, ?, ?, 'cli', ?, ?, 'fp-p1', ?, 1, 'LOST', 100.0, 'gen-orig', 100.0)",
            (p_handle, stream, peer_p, f"ext-{p_handle}", p_gen, BINDING),
        )
        # Delivery 2: later peer Q -> healthy ACTIVE session Q1
        conn.execute(
            "INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, metadata_json, "
            "idempotency_key, payload_digest, created_at, appended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("rec-q1", stream, 2, "user", "prompt", json.dumps({}), "ask:req-q1", "dig-q1",
             "2026-10-01T00:00:02Z", "2026-10-01T00:00:02Z"),
        )
        conn.execute(
            "INSERT INTO bridge_deliveries (delivery_id, seq, stream_id, peer_id, record_id, record_position, "
            "attempt, certainty, claim_generation, session_handle, acked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("del-q1", 2, stream, peer_q, "rec-q1", 2, 1, "NOT_STARTED", 1, q_handle, 0),
        )
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='del-q1'")
        conn.execute("UPDATE bridge_deliveries SET certainty='TERMINAL', acked=1 WHERE delivery_id='del-q1'")
        conn.execute(
            "INSERT INTO bridge_session_history ("
            "session_handle, stream_id, peer_id, runtime_kind, external_session_id, session_generation, "
            "adapter_fingerprint, binding, resumable, state, last_seen, workspace_generation, created_at"
            ") VALUES (?, ?, ?, 'cli', ?, ?, 'fp-q1', ?, 1, 'ACTIVE', 200.0, 'gen-orig', 200.0)",
            (q_handle, stream, peer_q, f"ext-{q_handle}", q_gen, BINDING),
        )
        conn.commit()


def _seed_scoped_queue(
    db: Path,
    *,
    orig_caller: str = "caller-orig",
    other_caller: str = "caller-other",
    orig_gen: str = "gen-orig",
    other_gen: str = "gen-other",
    orig_stream: str = "s-orig",
    other_stream: str = "s-other",
) -> None:
    """Insert pending entries in exact sequence 1..107 per A3."""
    entries: list[tuple[int, str, str, str]] = [
        (1, other_caller, orig_gen, orig_stream),
        (2, orig_caller, other_gen, orig_stream),
        (3, orig_caller, orig_gen, other_stream),
        *((seq, orig_caller, orig_gen, orig_stream) for seq in range(4, 104)),
        (104, other_caller, orig_gen, orig_stream),
        (105, orig_caller, other_gen, orig_stream),
        (106, orig_caller, orig_gen, other_stream),
        (107, orig_caller, orig_gen, orig_stream),
    ]
    with closing(sqlite3.connect(db)) as conn:
        for seq, cal, gen, strm in entries:
            qid = f"fq-{seq:03d}"
            conn.execute(
                "INSERT INTO followups ("
                "seq, queue_id, caller, generation, request_key, stream, stream_generation, predecessor, "
                "submission_digest, prompt, state, allow_heavy, revision, created_at, updated_at, peer_id"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, 1, ?, ?, 'p1')",
                (seq, qid, cal, gen, f"req-{seq:03d}", strm, "2026-10-01T00:00:00Z", "rec-p1",
                 f"dig-{seq:03d}".encode(), f"prompt {seq}", 1000.0 + seq, 1000.0 + seq),
            )
        conn.commit()


def _build_scoped_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    ws_a = tmp_path / "Team  A"
    ws_b = tmp_path / "Team A"
    db_a = _init_store(ws_a, generation="gen-orig")
    db_b = _init_store(ws_b, generation="gen-b")
    _seed_stream_and_sessions(db_a)
    _seed_scoped_queue(db_a)
    monkeypatch.setenv("PEERHUB_DB", str(db_b))
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-orig"})
    return db_a, db_b


def _select_only(argv: list[str]) -> argparse.Namespace:
    """Run normalize -> parse -> validate -> store selection, stopping before dispatch."""
    parser = build_parser(prog="peerhub")
    actual = followup_cmd.normalize_argv(list(argv))
    args = parser.parse_args(actual)
    explicit_db = any(a == "--db" or a.startswith("--db=") for a in actual)
    if args.subcommand == "diag":
        diag_cmd.validate_health_args(args, parser)
    app._select_command_store(args, explicit_db)  # pyright: ignore[reportPrivateUsage]
    return args


# ---------------------------------------------------------------------------
# Cases 1-2: Label collision and independent-verification guidance
# ---------------------------------------------------------------------------

def test_a3_01_02_label_collision_and_verification_guidance(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path_a = str((tmp_path / "Team  A" / "core.db").resolve())
    path_b = str((tmp_path / "Team A" / "core.db").resolve())
    assert path_a != path_b
    # Whitespace normalization (e.g., support.error_line) collapses repeated spaces, causing a label collision.
    support.error_line("check", f"store {path_a}")
    line_a = capsys.readouterr().err
    support.error_line("check", f"store {path_b}")
    line_b = capsys.readouterr().err
    assert line_a == line_b
    assert " ".join(path_a.split()) == " ".join(path_b.split())

    # Help lines must carry the literal independent-verification guidance.
    assert HELP_LINES[-len(EXPECTED_DIAGNOSTIC_HELP):] == EXPECTED_DIAGNOSTIC_HELP
    assert "Verify original DB and stream." in HELP_LINES
    assert "Labels may lose spaces." in HELP_LINES
    assert "If unsure, stop." in HELP_LINES


# ---------------------------------------------------------------------------
# Cases 3-12: Selection across all five documented command forms
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("cmd_tail", "expected"),
    [
        (["diag", "running"], {"subcommand": "diag", "action": "running"}),
        (["diag", "health", "--stream=s-orig", "--peer=p1"],
         {"subcommand": "diag", "action": "health", "stream_id": "s-orig", "health_peer": "p1"}),
        (["followup", "list", "--", "s-orig"],
         {"subcommand": "followup", "followup_action": "list", "stream": "s-orig", "after": 0}),
        (["followup", "list", "--after", "103", "--", "s-orig"],
         {"subcommand": "followup", "followup_action": "list", "stream": "s-orig", "after": 103}),
        (["monitor", "repair"], {"subcommand": "monitor", "monitor_action": "repair"}),
    ],
)
@pytest.mark.parametrize("explicit", [True, False], ids=["explicit_A", "env_B"])
def test_a3_03_to_12_documented_command_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_tail: list[str],
    expected: dict[str, Any],
    explicit: bool,
) -> None:
    db_a = (tmp_path / "Team  A" / "core.db").resolve()
    db_b = (tmp_path / "Team A" / "core.db").resolve()
    db_a.parent.mkdir(parents=True, exist_ok=True)
    db_b.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PEERHUB_DB", str(db_b))

    argv = (["--db", str(db_a), *cmd_tail] if explicit else list(cmd_tail))
    args = _select_only(argv)

    if explicit:
        assert args.db == str(db_a)
        assert args.db_source == "explicit"
    else:
        assert args.db == str(db_b)
        assert args.db_source == "env"
    for attr, value in expected.items():
        assert getattr(args, attr) == value


# ---------------------------------------------------------------------------
# Cases 13-15: Option-like stream (-incident)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("cmd_tail", "expected"),
    [
        (["diag", "health", "--stream=-incident", "--peer=p1"],
         {"subcommand": "diag", "action": "health", "stream_id": "-incident", "health_peer": "p1"}),
        (["followup", "list", "--", "-incident"],
         {"subcommand": "followup", "followup_action": "list", "stream": "-incident", "after": 0}),
        (["followup", "list", "--after", "103", "--", "-incident"],
         {"subcommand": "followup", "followup_action": "list", "stream": "-incident", "after": 103}),
    ],
)
def test_a3_13_to_15_option_like_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_tail: list[str],
    expected: dict[str, Any],
) -> None:
    db_a = (tmp_path / "Team  A" / "core.db").resolve()
    db_a.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    args = _select_only(["--db", str(db_a), *cmd_tail])
    assert args.db == str(db_a) and args.db_source == "explicit"
    for attr, value in expected.items():
        assert getattr(args, attr) == value


# ---------------------------------------------------------------------------
# Cases 16-23: Scoped evidence (8 variants)
# ---------------------------------------------------------------------------

def test_a3_16_to_23_scoped_evidence_variants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_a, _db_b = _build_scoped_world(tmp_path, monkeypatch)

    # Variant 16: Original P -> P1 facts & TAINTED, queue count 101, head 4, pending worker hint,
    # first page 4..103 with cursor 103, continuation 107 exhausted.
    h_p = stream_health.stream_health(db_a, "s-orig", peer="p1")
    assert h_p["verdict"] == "TAINTED"
    assert h_p["facts"]["peer_id"] == "p1"
    assert h_p["facts"]["session_handle"] == "sess-p1-lost"
    assert h_p["facts"]["generation"] == 1

    qh = followup_cmd.queue_health(str(db_a), "s-orig")
    assert qh is not None
    assert qh["count"] == 101
    assert qh["head"] == {
        "queue_id": "fq-004",
        "state": "pending",
        "reason": None,
        "next": followup_cmd.DRAIN,
    }
    assert followup_cmd.queue_health_line(qh) == (
        f"followups: 101 queued; head pending; next: {followup_cmd.DRAIN}"
    )

    scope_orig = followup_cmd.resolve_scope(str(db_a))
    page1 = followup_cmd._list(str(db_a), scope_orig, "s-orig", 0, False)  # pyright: ignore[reportPrivateUsage]
    assert [e["seq"] for e in page1["entries"]] == list(range(4, 104))
    assert [e["queue_id"] for e in page1["entries"]] == [f"fq-{s:03d}" for s in range(4, 104)]
    assert page1["next_after"] == 103
    # Verify all three later foreign sequences exceed the saved cursor.
    assert all(seq > page1["next_after"] for seq in (104, 105, 106))
    lines1 = followup_cmd._list_lines(page1)  # pyright: ignore[reportPrivateUsage]
    assert lines1[0].startswith("4\tfq-004\tpending\t")
    assert lines1[-1] == "next: peerhub followup list s-orig --after 103"

    page2 = followup_cmd._list(str(db_a), scope_orig, "s-orig", 103, False)  # pyright: ignore[reportPrivateUsage]
    assert [e["seq"] for e in page2["entries"]] == [107]
    assert [e["queue_id"] for e in page2["entries"]] == ["fq-107"]
    assert page2["next_after"] is None
    lines2 = followup_cmd._list_lines(page2)  # pyright: ignore[reportPrivateUsage]
    assert len(lines2) == 1 and lines2[0].startswith("107\tfq-107\tpending\t")

    # Variant 17: Later Q (omitted peer) selects Q and OK verdict; identical queue evidence.
    h_q = stream_health.stream_health(db_a, "s-orig", peer=None)
    assert h_q["verdict"] == "OK"
    assert h_q["facts"]["peer_id"] == "p2"
    assert h_q["facts"]["session_handle"] == "sess-q1-ok"
    assert followup_cmd.queue_health(str(db_a), "s-orig") == qh

    # Variant 18: Changed caller -> count 2, exact ordered sequences 1 and 104.
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-other"})
    qh_cal = followup_cmd.queue_health(str(db_a), "s-orig")
    assert qh_cal is not None and qh_cal["count"] == 2 and qh_cal["head"]["queue_id"] == "fq-001"
    scope_cal = followup_cmd.resolve_scope(str(db_a))
    page_cal = followup_cmd._list(str(db_a), scope_cal, "s-orig", 0, False)  # pyright: ignore[reportPrivateUsage]
    assert [e["seq"] for e in page_cal["entries"]] == [1, 104]
    assert page_cal["next_after"] is None

    # Variant 19: Changed generation -> count 2, exact ordered sequences 2 and 105.
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-orig"})
    gen_file = db_a.parent / "workspace.generation"
    gen_file.write_text("gen-other", encoding="utf-8")
    qh_gen = followup_cmd.queue_health(str(db_a), "s-orig")
    assert qh_gen is not None and qh_gen["count"] == 2 and qh_gen["head"]["queue_id"] == "fq-002"
    scope_gen = followup_cmd.resolve_scope(str(db_a))
    page_gen = followup_cmd._list(str(db_a), scope_gen, "s-orig", 0, False)  # pyright: ignore[reportPrivateUsage]
    assert [e["seq"] for e in page_gen["entries"]] == [2, 105]
    assert page_gen["next_after"] is None

    # Variant 20: Changed stream -> count 2, exact ordered sequences 3 and 106.
    gen_file.write_text("gen-orig", encoding="utf-8")
    qh_strm = followup_cmd.queue_health(str(db_a), "s-other")
    assert qh_strm is not None and qh_strm["count"] == 2 and qh_strm["head"]["queue_id"] == "fq-003"
    page_strm = followup_cmd._list(str(db_a), scope_orig, "s-other", 0, False)  # pyright: ignore[reportPrivateUsage]
    assert [e["seq"] for e in page_strm["entries"]] == [3, 106]
    assert page_strm["next_after"] is None

    # Variant 21: Unidentified caller -> no health annotation and refused scoped listing.
    monkeypatch.setattr(caller, "detect_caller", lambda: {})
    assert followup_cmd.queue_health(str(db_a), "s-orig") is None
    rc = followup_cmd.run_followup(
        argparse.Namespace(db=str(db_a), followup_action="list", stream="s-orig", after=0,
                           include_terminal=False, json=False)
    )
    assert rc == 2 and "[followup_caller_unidentified]" in capsys.readouterr().err

    # Variant 22: Missing generation -> no health annotation and refused scoped listing.
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-orig"})
    gen_file.unlink()
    assert followup_cmd.queue_health(str(db_a), "s-orig") is None
    rc = followup_cmd.run_followup(
        argparse.Namespace(db=str(db_a), followup_action="list", stream="s-orig", after=0,
                           include_terminal=False, json=False)
    )
    assert rc == 2 and "[followup_generation_missing]" in capsys.readouterr().err

    # Variant 23: Held original head -> head 4 with unregistered hold reason produces actual unqualified show hint.
    gen_file.write_text("gen-orig", encoding="utf-8")
    with closing(sqlite3.connect(db_a)) as conn:
        conn.execute(
            "UPDATE followups SET state = 'held', hold_reason = 'unregistered_hold_reason' WHERE queue_id = 'fq-004'"
        )
        conn.commit()
    qh_held = followup_cmd.queue_health(str(db_a), "s-orig")
    assert qh_held is not None
    assert qh_held["count"] == 101
    assert qh_held["head"] == {
        "queue_id": "fq-004",
        "state": "held",
        "reason": "unregistered_hold_reason",
        "next": "peerhub followup show fq-004",
    }
    assert followup_cmd.queue_health_line(qh_held) == (
        "followups: 101 queued; head held (unregistered_hold_reason); next: peerhub followup show fq-004"
    )


# ---------------------------------------------------------------------------
# Nine independent SQL controls (3 dimensions x 3 sites)
# ---------------------------------------------------------------------------

class _MutatedConn:
    """Connection wrapper that omits one predicate+binding at one exact SQL site."""

    def __init__(self, conn: sqlite3.Connection, *, site: str, dim: str) -> None:
        self._conn = conn
        self._site = site
        self._dim = dim
        self.mutated = 0

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        is_count = "SELECT COUNT(*) FROM followups" in sql
        is_page = "AND seq > ?" in sql
        should_mutate = (
            (self._site == "count" and is_count)
            or (self._site == "page_initial" and is_page and len(params) >= 4 and params[3] == 0)
            or (self._site == "page_continuation" and is_page and len(params) >= 4 and params[3] > 0)
        )
        if should_mutate:
            dim_index = {"caller": 0, "generation": 1, "stream": 2}[self._dim]
            needle = {"caller": "caller = ? AND ", "generation": "generation = ? AND ", "stream": "stream = ? AND "}[self._dim]
            assert needle in sql, (self._site, self._dim, sql)
            sql = sql.replace(needle, "", 1)
            params = tuple(v for i, v in enumerate(params) if i != dim_index)
            self.mutated += 1
        return self._conn.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


@pytest.mark.parametrize("dim", ["caller", "generation", "stream"])
@pytest.mark.parametrize("site", ["count", "page_initial", "page_continuation"])
def test_a3_nine_independent_sql_controls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dim: str,
    site: str,
) -> None:
    db_a, _db_b = _build_scoped_world(tmp_path, monkeypatch)
    scope = FollowupScope("caller-orig", "gen-orig")
    expected_foreign_before = {"caller": 1, "generation": 2, "stream": 3}[dim]
    expected_foreign_after = {"caller": 104, "generation": 105, "stream": 106}[dim]

    with closing(sqlite3.connect(f"{db_a.resolve().as_uri()}?mode=ro", uri=True)) as raw_conn:
        mut = _MutatedConn(raw_conn, site=site, dim=dim)

        def _mut_reader(_db: str | Path):
            return nullcontext(mut)

        monkeypatch.setattr(followup_cmd, "_reader", _mut_reader)

        qh = followup_cmd.queue_health(str(db_a), "s-orig")
        assert qh is not None
        page1 = followup_cmd._list(str(db_a), scope, "s-orig", 0, False)  # pyright: ignore[reportPrivateUsage]
        page2 = followup_cmd._list(str(db_a), scope, "s-orig", 103, False)  # pyright: ignore[reportPrivateUsage]

        assert mut.mutated >= 1
        if site == "count":
            # Health count leaks the 2 foreign rows for that dimension; pages remain intact.
            assert qh["count"] == 103
            assert [e["seq"] for e in page1["entries"]] == list(range(4, 104))
            assert [e["seq"] for e in page2["entries"]] == [107]
        elif site == "page_initial":
            # Initial page leaks the early foreign head (1, 2, or 3); count and continuation stay intact.
            assert qh["count"] == 101
            assert page1["entries"][0]["seq"] == expected_foreign_before
            assert [e["seq"] for e in page2["entries"]] == [107]
        else:
            # Continuation page leaks the late foreign sequence (104, 105, or 106); count and initial stay intact.
            assert qh["count"] == 101
            assert [e["seq"] for e in page1["entries"]] == list(range(4, 104))
            assert [e["seq"] for e in page2["entries"]] == [expected_foreign_after, 107]


# ---------------------------------------------------------------------------
# Case 24 + Five independent documentation controls
# ---------------------------------------------------------------------------

def _validate_monitor_doc(text: str) -> list[str]:
    """Validate G2.1 / A3 documentation invariants; return list of violations."""
    violations: list[str] = []
    flat = " ".join(text.split())
    lower = flat.lower()

    required_commands = (
        "peerhub --db PATH diag running",
        "peerhub --db PATH diag health --stream=STREAM --peer=PEER",
        "peerhub --db PATH followup list -- STREAM",
        "peerhub --db PATH followup list --after N -- STREAM",
        "peerhub --db PATH monitor repair",
    )
    for cmd in required_commands:
        if cmd not in text:
            violations.append(f"missing command: {cmd}")

    # Scoping, quoting, and adverse-evidence caveats
    required_checks = [
        ("absolute database", ("absolute" in lower and "database" in lower)),
        ("shell-appropriate quoting", ("quoting" in lower)),
        ("running sample 20 and non-proof of termination",
         ("20" in lower and "absence" in lower and "truncation" in lower and "expiry" in lower and "termination" in lower)),
        ("health latest session and correlation",
         ("latest session" in lower and "correlate" in lower and "unresolved" in lower)),
        ("queue scoping and missing tables/annotations",
         ("caller" in lower and "generation" in lower and "pending" in lower and "claimed" in lower and "held" in lower)),
        ("advisory hints and never run worker",
         ("advisory" in lower and "never run the worker" in lower)),
        ("preserved downstream and replay",
         ("replay" in lower and "downstream" in lower)),
    ]
    for label, ok in required_checks:
        if not ok:
            violations.append(f"missing requirement: {label}")

    # Prohibited claims
    prohibited_patterns = [
        ("single-claim isolation claim", re.compile(r"single[- ]claim\s+(only|isolation)", re.I)),
        ("empty running proves clearance", re.compile(r"empty\s+running\s+(output\s+)?(proves|means|establishes)\s+(clearance|stopped|termination)", re.I)),
        ("--peer identifies interrupted session", re.compile(r"--peer\s+(identifies|proves|guarantees)\s+the\s+interrupted\s+session", re.I)),
        ("run worker as diagnosis/recovery prep", re.compile(r"(?<!never )(?<!do not )(run|execute)\s+the\s+worker\s+(as|for)\s+(diagnosis|recovery\s+preparation)", re.I)),
    ]
    for label, pattern in prohibited_patterns:
        if pattern.search(flat):
            violations.append(f"prohibited claim: {label}")

    # Both existing repair references must specify all three effects and safety prerequisites.
    recover_match = re.search(r"### Recover an interrupted ask(?P<body>.*?)## ALERTS", text, re.S)
    alerts_match = re.search(r"## ALERTS(?P<body>.*?)## LEADS", text, re.S)
    if recover_match is None or alerts_match is None:
        violations.append("missing Recover or ALERTS section")
        return violations

    for name, body in (("recover", recover_match.group("body")), ("alerts", alerts_match.group("body"))):
        b_lower = " ".join(body.split()).lower()
        for effect_label, ok in (
            ("generation-wide claim recovery", "generation-wide" in b_lower and "claim" in b_lower),
            ("deadline enforcement against orphan process trees", "deadline" in b_lower and "orphan" in b_lower and "tree" in b_lower),
            ("database-wide projection reconstruction", "database-wide" in b_lower and "projection" in b_lower),
            ("independent authority", "authority" in b_lower),
            ("provider-stop / stop condition", "stop" in b_lower and ("unverifiable" in b_lower or "verified" in b_lower)),
            ("uncertain effect", "uncertain" in b_lower),
            ("recheck", "recheck" in b_lower),
            ("detached reaper", "reaper" in b_lower),
        ):
            if not ok:
                violations.append(f"{name} section missing {effect_label}")
    return violations


def test_a3_24_documentation_contract_and_five_controls() -> None:
    doc_text = MONITOR_DOC.read_text(encoding="utf-8")
    assert _validate_monitor_doc(doc_text) == []

    # Five independent mutated documentation variants must each fail validation.
    variants = {
        "single_claim_isolation": doc_text + "\nNote: monitor repair guarantees single-claim isolation.\n",
        "omit_termination_authority": re.sub(r"authority", "permissionless", doc_text, flags=re.I),
        "empty_running_clearance": doc_text + "\nNote: empty running output proves clearance.\n",
        "peer_equals_session": doc_text + "\nNote: --peer identifies the interrupted session.\n",
        "run_worker_as_diagnosis": doc_text + "\nNote: run the worker as diagnosis before recovery.\n",
    }
    for name, mutated in variants.items():
        assert _validate_monitor_doc(mutated), f"control {name} failed to trigger"


# ---------------------------------------------------------------------------
# Cases 25-28: Activation via real document builder
# ---------------------------------------------------------------------------

def _clean_populated_pools_payload() -> dict[str, Any]:
    """Populated quota payload with no notices, shared notes, account details, credits or drift."""
    payload = compact_payload(pools=1, running=0, ended=0, groups=["capacity"])
    payload["configured_profiles"] = []
    payload["_live_refresh"] = {"enabled": True}
    capacity = payload["groups"]["capacity"]["data"]
    for item in capacity.get("observations", []):
        item["pool_ref"] = "C-5H"
    capacity["accounts"] = []
    capacity["reset_credits"] = []
    capacity["early_restarts"] = []
    payload["alerts"] = []
    payload["refresh_warnings"] = []
    return payload


def test_a3_25_to_28_activation_branches() -> None:
    payload = _clean_populated_pools_payload()
    rows = document(payload, layout="expand", width=100, height=40)
    pools_head = next(r for r in rows if r.id == "head:pools")
    assert "[?]" in pools_head.text
    assert pools_head.details == ()

    # Case 25: '?' opens help.
    view = ViewState(rows, height=16)
    view.handle("?")
    assert view.pane == list(HELP_LINES)
    view.handle("esc")
    assert view.pane is None

    # Case 26: Expanded POOLS with visible [?] and empty details opens help.
    view.focus_id = "head:pools"
    view.handle("enter")
    assert view.pane == list(HELP_LINES)
    view.handle("esc")

    # Case 27: Empty-quota details open evidence, not help.
    empty_payload = compact_payload(pools=0, running=0, ended=0, groups=["overview", "capacity"])
    empty_rows = document(empty_payload, layout="expand", width=100, height=40)
    empty_pools_head = next(r for r in empty_rows if r.id == "head:pools")
    assert empty_pools_head.details
    assert "no quota evidence" in empty_pools_head.details
    empty_view = ViewState(empty_rows, height=16)
    empty_view.focus_id = "head:pools"
    empty_view.handle("enter")
    assert empty_view.pane == list(empty_pools_head.details)
    assert empty_view.pane != list(HELP_LINES)

    # Case 28: Closed heading expands first before opening help/details.
    def build_folds(folds: Any) -> list[Row]:
        return document(payload, layout="expand", width=100, height=40, folds=folds)

    closed_view = ViewState(build_folds({"pools": False}), height=16, build=build_folds)
    closed_head = next(r for r in closed_view.rows if r.id == "head:pools")
    assert closed_head.fold == "closed"
    closed_view.focus_id = "head:pools"
    closed_view.handle("enter")
    assert closed_view.pane is None
    opened_head = next(r for r in closed_view.rows if r.id == "head:pools")
    assert opened_head.fold == "open"
    closed_view.handle("enter")
    assert closed_view.pane == list(HELP_LINES)


# ---------------------------------------------------------------------------
# Cases 29-30: Repeated input, input isolation, absent/foreign queues,
# anchored rows, disabled wrapping, restored terminal, resize/removed/write-error
# ---------------------------------------------------------------------------

class _ScriptedKeys:
    def __init__(self, script: list[tuple[float, list[str] | type[BaseException]]]) -> None:
        self._script = list(script)
        self.timeouts: list[float] = []
        self.closed = False

    def wait(self, timeout: float) -> list[str]:
        self.timeouts.append(timeout)
        if not self._script:
            raise KeyboardInterrupt
        advance, item = self._script.pop(0)
        self._advance(advance)
        if isinstance(item, type) and issubclass(item, BaseException):
            raise item()
        return list(item)

    def _advance(self, delta: float) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _run_isolated_watch(
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    script: list[tuple[float, list[str] | type[BaseException]]],
    *,
    width: int = 80,
    height: int = 12,
    exit_key: str | None = None,
) -> dict[str, Any]:
    now = 0.0
    reads: list[int] = []
    forbidden: list[str] = []
    out_buf = io.StringIO()

    class _TTYBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = _TTYBuffer()
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("sys.stdout", tty)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console, "_console_mode", lambda: None)
    monkeypatch.setattr(_console, "_restore_console_mode", lambda _m: None)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (width, height)))
    monkeypatch.setattr("shutil.get_terminal_size", lambda fallback=(100, 24): os.terminal_size((width, height)))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: reads.append(1) or full_payload())
    monkeypatch.setattr(monitor, "_usable_rows", lambda *a, **kw: [])
    monkeypatch.setattr(monitor, "monotonic", lambda: now)

    # Trap any queue, health, subprocess, or dispatch calls during input handling.
    monkeypatch.setattr(followup_cmd, "queue_health", lambda *a, **kw: forbidden.append("queue_health"))
    monkeypatch.setattr(followup_cmd, "run_followup", lambda *a, **kw: forbidden.append("run_followup"))
    monkeypatch.setattr(stream_health, "stream_health", lambda *a, **kw: forbidden.append("stream_health"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: forbidden.append("subprocess.run"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: forbidden.append("subprocess.Popen"))

    final_script = list(script)
    if exit_key is not None:
        final_script.append((0.0, [exit_key]))

    keys = _ScriptedKeys(final_script)

    def _adv(delta: float) -> None:
        nonlocal now
        now += delta

    keys._advance = _adv  # type: ignore[method-assign]
    monkeypatch.setattr(monitor, "_open_keys", lambda _trace: keys)

    args = argparse.Namespace(
        db=str(db_path), db_source="explicit", json=False, view="plain", cycles=0, interval=3600,
        peers=["cc"], no_probe=True, sys_dir=None, timeout=15, allow_agy_token_use=False, expand=False,
    )
    rc = monitor._run_monitor_grouped_watch(args, ["capacity"], {})  # pyright: ignore[reportPrivateUsage]
    out_buf.write(tty.getvalue())
    return {
        "rc": rc,
        "reads": len(reads),
        "forbidden": forbidden,
        "timeouts": keys.timeouts,
        "closed": keys.closed,
        "output": out_buf.getvalue(),
    }


@pytest.mark.parametrize("queue_mode", ["absent", "foreign"])
@pytest.mark.parametrize("exit_key", ["q", "ctrl-c"])
def test_a3_29_30_repeated_input_isolation_and_terminal_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    queue_mode: str,
    exit_key: str,
) -> None:
    ws = tmp_path / f"ws-{queue_mode}-{exit_key}"
    db = _init_store(ws, generation="gen-orig")
    if queue_mode == "absent":
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("DROP TABLE IF EXISTS followups")
            conn.commit()
    else:
        _seed_scoped_queue(db, orig_caller="session:other-owner", orig_gen="gen-foreign")

    # Baseline no-input watch with two 1-second virtual ticks.
    baseline = _run_isolated_watch(monkeypatch, db, [(1.0, []), (1.0, [])], exit_key=exit_key)
    # Repeated input inside help across batches: ?, Enter, Space, Right, clicks, scrolls, Esc.
    scripted = _run_isolated_watch(
        monkeypatch,
        db,
        [
            (0.0, ["?"]),
            (0.0, ["enter", "space", "right", "?", "click:2:3"]),
            (0.0, ["down", "pgdn", "end"]),
            (0.0, ["home"]),
            (1.0, []),
            (0.0, ["enter", "click:1:1", "esc"]),
            (1.0, []),
        ],
        exit_key=exit_key,
    )

    assert baseline["rc"] == 0 and scripted["rc"] == 0
    assert baseline["closed"] and scripted["closed"]
    assert scripted["reads"] == baseline["reads"] == 1
    assert scripted["forbidden"] == []
    # Tick deadlines remain unchanged (every wait timeout stays bounded by MONITOR_TICK_SECONDS).
    assert max(scripted["timeouts"]) <= monitor.MONITOR_TICK_SECONDS
    assert sum(1 for t in scripted["timeouts"] if t == monitor.MONITOR_TICK_SECONDS) >= sum(
        1 for t in baseline["timeouts"] if t == monitor.MONITOR_TICK_SECONDS
    )

    # Verify anchored rows, disabled wrapping on start, and restored terminal state on exit.
    raw = scripted["output"]
    assert "\x1b[?1049h" in raw
    assert _console.NO_AUTOWRAP in raw
    assert "\x1b[1;1H" in raw
    assert "\x1b[?1049l" in raw
    assert _console.AUTOWRAP in raw
    assert "\x1b[?25h" in raw
    # Diagnostic guidance appeared while scrolling help, and Esc returned to normal footer before exit.
    assert "Diagnostic guidance" in raw
    assert "Esc closes" in raw


def test_a3_input_resize_removed_focus_and_write_error(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [Row("head:a", "a", "heading", "A"), *(Row(f"row:{i}", "a", "row", f"item {i}") for i in range(20))]
    view = ViewState(rows, height=8)
    for _ in range(10):
        view.handle("down")
    assert view.focus_id == "row:9"
    view.handle("?")
    assert view.pane == list(HELP_LINES)
    # Resize and remove focused row while help pane is open.
    view.update([r for r in rows if r.id != "row:9"], height=12)
    view.handle("esc")
    assert view.pane is None and view.focus_id == "row:10"

    # Write error in FrameOutput still closes/restores cleanly via watch cleanup.
    keys = _ScriptedKeys([])
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: (_ for _ in ()).throw(BrokenPipeError("pipe")))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: full_payload())
    monkeypatch.setattr(monitor, "_usable_rows", lambda *a, **kw: [])
    monkeypatch.setattr(monitor, "_open_keys", lambda _trace: keys)
    args = argparse.Namespace(
        db=__file__, db_source="explicit", json=False, view="plain", cycles=0, interval=3600,
        peers=["cc"], no_probe=True, sys_dir=None, timeout=15, allow_agy_token_use=False, expand=False,
    )
    with pytest.raises(BrokenPipeError):
        monitor._run_monitor_grouped_watch(args, ["capacity"], {})  # pyright: ignore[reportPrivateUsage]
    assert keys.closed


# ---------------------------------------------------------------------------
# Cases 31-34: Widths 29, 30, 32, and 80 with four body rows
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("width", [29, 30, 32, 80])
def test_a3_31_to_34_help_widths_and_no_executable_examples(width: int) -> None:
    rows = [Row("head:pools", "pools", "heading", "POOLS 1 [?]")]
    view = ViewState(rows, height=5)  # 4 body rows + 1 footer row
    assert view.body == 4
    view.handle("?")
    assert view.pane == list(HELP_LINES)

    seen_lines: list[str] = []
    while True:
        body_lines = view.paint().splitlines()[:view.body]
        for line in body_lines:
            if line not in seen_lines:
                seen_lines.append(line)
        before = view.pane_top
        view.handle("down")
        if view.pane_top == before:
            break

    # No executable examples anywhere in real help.
    for line in HELP_LINES:
        for pat in EXECUTABLE_PATTERNS:
            assert not pat.search(line), f"executable example {pat.pattern!r} in {line!r}"

    # Scrolling reaches every diagnostic guidance line.
    for expected in EXPECTED_DIAGNOSTIC_HELP:
        assert expected in seen_lines

    # At widths 32 and 80, every diagnostic guidance line fits completely with 1 column reserved for autowrap.
    if width in (32, 80):
        for expected in EXPECTED_DIAGNOSTIC_HELP:
            assert len(expected) <= width - 1, (width, expected, len(expected))
    elif width == 29:
        # At 29 columns, the 30-char line cannot fit without clipping; verify no executable example could be broadened.
        assert max(len(line) for line in EXPECTED_DIAGNOSTIC_HELP) == 30


# ---------------------------------------------------------------------------
# Case 35: Same-peer supersession
# ---------------------------------------------------------------------------

def test_a3_35_same_peer_supersession(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_a, _db_b = _build_scoped_world(tmp_path, monkeypatch)

    # Before supersession: peer p1 reports LOST session P1 and TAINTED.
    before = stream_health.stream_health(db_a, "s-orig", peer="p1")
    assert before["verdict"] == "TAINTED"
    assert before["facts"]["session_handle"] == "sess-p1-lost"
    assert before["facts"]["generation"] == 1
    qh_before = followup_cmd.queue_health(str(db_a), "s-orig")
    assert qh_before is not None and qh_before["count"] == 101

    # Add newer healthy session P2 on the SAME peer p1 with distinct handle, session generation, and workspace gen.
    (db_a.parent / "workspace.generation").write_text("gen-orig", encoding="utf-8")
    with closing(sqlite3.connect(db_a)) as conn:
        conn.execute(
            "INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, metadata_json, "
            "idempotency_key, payload_digest, created_at, appended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("rec-p2", "s-orig", 3, "user", "prompt", json.dumps({"workspace_generation": "gen-p2-newer"}),
             "ask:req-p2", "dig-p2", "2026-10-01T00:00:03Z", "2026-10-01T00:00:03Z"),
        )
        conn.execute(
            "INSERT INTO bridge_deliveries (delivery_id, seq, stream_id, peer_id, record_id, record_position, "
            "attempt, certainty, claim_generation, session_handle, acked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("del-p2", 3, "s-orig", "p1", "rec-p2", 3, 1, "NOT_STARTED", 2, "sess-p2-healthy", 0),
        )
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='del-p2'")
        conn.execute("UPDATE bridge_deliveries SET certainty='TERMINAL', acked=1 WHERE delivery_id='del-p2'")
        conn.execute(
            "INSERT INTO bridge_session_history ("
            "session_handle, stream_id, peer_id, runtime_kind, external_session_id, session_generation, "
            "adapter_fingerprint, binding, resumable, state, last_seen, workspace_generation, created_at"
            ") VALUES (?, ?, ?, 'cli', ?, ?, 'fp-p2', ?, 1, 'ACTIVE', 300.0, 'gen-p2-newer', 300.0)",
            ("sess-p2-healthy", "s-orig", "p1", "ext-sess-p2-healthy", 2, BINDING),
        )
        conn.commit()

    after = stream_health.stream_health(db_a, "s-orig", peer="p1")
    assert after["verdict"] == "OK"
    assert after["facts"]["session_handle"] == "sess-p2-healthy"
    assert after["facts"]["generation"] == 2
    # P1 attribution is superseded (unresolved by latest-session query); health_line omits both session identity fields.
    line = stream_health.health_line(after)
    assert "sess-p2-healthy" not in line
    assert "sess-p1-lost" not in line
    assert "generation" not in line.lower()
    # Original scoped queue remains unchanged.
    assert followup_cmd.queue_health(str(db_a), "s-orig") == qh_before


# ---------------------------------------------------------------------------
# Case 36: Truncated running sample (21 active leases -> 20 returned, truncated)
# ---------------------------------------------------------------------------

def test_a3_36_truncated_running_sample(tmp_path: Path) -> None:
    db = _init_store(tmp_path / "ws-running", generation="gen-run")
    with closing(sqlite3.connect(db)) as conn:
        for n in range(1, 22):
            stream = f"s{n:02d}"
            conn.execute(
                "INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, metadata_json, "
                "idempotency_key, payload_digest, created_at, appended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"r{n:02d}", stream, 1, "user", "prompt", json.dumps({"binding": BINDING}), f"ask:req-{n:02d}",
                 f"dig-{n:02d}", "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO bridge_claims (stream_id, peer_id, owner_id, generation, expires_at, lease_sec, "
                "workspace_generation) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (stream, "cx", f"owner-{n:02d}", 1, NOW + 60.0, 60.0, "gen-run"),
            )
            conn.execute(
                "INSERT INTO bridge_deliveries (delivery_id, seq, stream_id, peer_id, record_id, record_position, "
                "attempt, certainty, claim_generation, acked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"d{n:02d}", n, stream, "cx", f"r{n:02d}", 1, 1, "NOT_STARTED", 1, 0),
            )
            conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id=?", (f"d{n:02d}",))
            conn.execute(
                "INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) "
                "VALUES (?, ?, ?, 'session_call', 'STARTED', ?)",
                (f"d{n:02d}", stream, "cx", json.dumps({"started_at": NOW - 30.0})),
            )
        conn.commit()

    rep = diag_running.running_report(db, read_at=NOW)
    assert rep["status"] == "OK"
    assert rep["truncated"] is True
    assert len(rep["rows"]) == 20
    ids = [r["delivery_id"] for r in rep["rows"]]
    assert ids == [f"d{n:02d}" for n in range(1, 21)]
    assert "d21" not in ids


# ---------------------------------------------------------------------------
# Case 37: Expired orphan absent from running output, positively selected by read-only recovery logic
# ---------------------------------------------------------------------------

def test_a3_37_expired_orphan_absent_from_running_but_selected_for_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _init_store(tmp_path / "ws-orphan", generation="gen-orphan")
    with closing(sqlite3.connect(db)) as conn:
        # Second-stream, different-caller eligible orphan with expired lease and passed stored deadline.
        conn.execute(
            "INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, metadata_json, "
            "idempotency_key, payload_digest, created_at, appended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("r-orph", "s-second", 1, "user", "prompt", json.dumps({"binding": BINDING}), "ask:req-orph",
             "dig-orph", "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO bridge_claims (stream_id, peer_id, owner_id, generation, expires_at, lease_sec, "
            "workspace_generation) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("s-second", "cx", "other-caller-owner", 1, NOW - 10.0, 60.0, "gen-orphan"),
        )
        conn.execute(
            "INSERT INTO bridge_deliveries (delivery_id, seq, stream_id, peer_id, record_id, record_position, "
            "attempt, certainty, claim_generation, acked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("d-orph", 1, "s-second", "cx", "r-orph", 1, 1, "NOT_STARTED", 1, 0),
        )
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='d-orph'")
        conn.execute(
            "INSERT INTO bridge_invocations (delivery_id, invocation_no, stream_id, peer_id, claim_generation) "
            "VALUES (?, ?, ?, ?, ?)",
            ("d-orph", 1, "s-second", "cx", 1),
        )
        evidence = [
            ("about_to_invoke", "NOT_STARTED", json.dumps({"invocation_no": 1, "caller": {"session": "other-caller"}})),
            ("launch_reserved", "NOT_STARTED", json.dumps({
                "invocation_no": 1, "provider_pid": 4242, "provider_created": 123.0,
                "deadline_monotonic": 50.0, "limit_seconds": 5,
            })),
        ]
        conn.executemany(
            "INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) VALUES (?, ?, ?, ?, ?, ?)",
            [("d-orph", "s-second", "cx", kind, cert, detail) for kind, cert, detail in evidence],
        )
        conn.commit()

    # Absent from running output (expired lease is excluded by diag running).
    rep = diag_running.running_report(db, read_at=NOW)
    assert rep["status"] == "OK"
    assert rep["rows"] == []

    # Inert identity and tree doubles only; never dispatch repair, signal a process, or run a worker.
    fake_tree = Mock()
    fake_tree.active.return_value = True
    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", lambda *_args, **_kwargs: False)

    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        activity = BridgeLedger.claim_activity(conn, "gen-orphan", NOW, include_expired=True).fetchall()
        deadlines = BridgeLedger.orphan_deadlines(activity)

    assert len(deadlines) == 1
    row, launch = deadlines[0]
    assert row["delivery_id"] == "d-orph"
    assert row["stream_id"] == "s-second"
    assert launch.verdict(fake_tree) == "active"
    # Stored deadline has elapsed relative to simulated monotonic clock 100.0 >= 50.0.
    assert 100.0 >= launch.deadline
    fake_tree.terminate.assert_not_called()
