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
    bridge_schema,
    caller,
    diag_running,
    followup_queue,
    monitor_read_model,
    stream_health,
)
from peerhub.extensions.bridge_ledger import BridgeLedger
from peerhub.extensions.followup_queue import FollowupScope
from tests.communication.diag.test_monitor_budget import actor, compact_payload, doc_payload, document
from tests.communication.harness.core import CoreHarness

pytestmark = [pytest.mark.integration, pytest.mark.diag]

ROOT = Path(__file__).resolve().parents[3]
MONITOR_DOC = ROOT / "docs" / "monitor.md"
NOW = 1_790_812_800.0
BINDING = "cx.standard/test-model/low#0123456789ab"
SYNTHETIC_JOB_NAME = r"Local\PeerHubAsk-0123456789abcdef0123456789abcdef"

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
    assert h.ws.generation() == generation
    bridge_schema.initialize(bridge_claims.ClaimStore(h.db_path, h.ws.generation), lambda _: None)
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
    p_state: str = "LOST",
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
        # Delivery 1: original peer P -> p_state session P1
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
            ") VALUES (?, ?, ?, 'cli', ?, ?, 'fp-p1', ?, 1, ?, 100.0, 'gen-orig', 100.0)",
            (p_handle, stream, peer_p, f"ext-{p_handle}", p_gen, BINDING, p_state),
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
    # Seed store B with an unrelated healthy s-orig session so unqualified fail-open is observable.
    _seed_stream_and_sessions(db_b, p_handle="sess-b-ok", q_handle="sess-b-q-ok", p_state="ACTIVE")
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


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    try:
        rc = app.main(list(argv))
    except SystemExit as exc:
        rc = int(exc.code or 0)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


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
# Cases 16-23: Scoped evidence (8 variants) via CLI dispatch + helper contracts
# ---------------------------------------------------------------------------

def test_a3_16_to_23_scoped_evidence_variants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_a, db_b = _build_scoped_world(tmp_path, monkeypatch)

    # Variant 16: Original P via real CLI dispatch (`diag health` and `followup list`).
    rc, out, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert "health: TAINTED (tainted) -> fresh" in out
    assert f"followups: 101 queued; head pending; next: {followup_cmd.DRAIN}" in out

    h_p = stream_health.stream_health(db_a, "s-orig", peer="p1")
    assert h_p["verdict"] == "TAINTED"
    assert h_p["facts"]["peer_id"] == "p1"
    assert h_p["facts"]["session_handle"] == "sess-p1-lost"
    assert h_p["facts"]["generation"] == 1

    rc, list_out1, err = _run_cli(["--db", str(db_a), "followup", "list", "--", "s-orig"], capsys)
    assert rc == 0 and err == ""
    lines1 = list_out1.splitlines()
    assert len(lines1) == 101  # 100 entries + continuation hint
    assert [int(line.split("\t", 1)[0]) for line in lines1[:100]] == list(range(4, 104))
    assert [line.split("\t", 2)[1] for line in lines1[:100]] == [f"fq-{s:03d}" for s in range(4, 104)]
    assert lines1[-1] == "next: peerhub followup list s-orig --after 103"
    assert all(seq > 103 for seq in (104, 105, 106))

    rc, list_out2, err = _run_cli(["--db", str(db_a), "followup", "list", "--after", "103", "--", "s-orig"], capsys)
    assert rc == 0 and err == ""
    lines2 = list_out2.splitlines()
    assert len(lines2) == 1 and lines2[0].startswith("107\tfq-107\tpending\t")

    # Variant 17: Later Q (omitted --peer) selects Q and OK verdict; identical queue evidence.
    rc, out_q, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig"], capsys)
    assert rc == 0 and err == ""
    assert "health: OK -> resume" in out_q
    assert f"followups: 101 queued; head pending; next: {followup_cmd.DRAIN}" in out_q
    h_q = stream_health.stream_health(db_a, "s-orig", peer=None)
    assert h_q["facts"]["peer_id"] == "p2" and h_q["facts"]["session_handle"] == "sess-q1-ok"

    # Two-store fail-open pin: omitting --db reads PEERHUB_DB=B (OK, no queue), and switching caller changes queue.
    rc, out_b, err = _run_cli(["diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert str(db_b) in out_b
    assert "health: OK -> resume" in out_b
    assert "followups:" not in out_b

    # Variant 18: Changed caller (--db leaves caller unchanged -> sees caller-other's 2 entries, not caller-orig's 101).
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-other"})
    rc, out_cal, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert "health: TAINTED (tainted) -> fresh" in out_cal
    assert f"followups: 2 queued; head pending; next: {followup_cmd.DRAIN}" in out_cal
    rc, list_cal, err = _run_cli(["--db", str(db_a), "followup", "list", "--", "s-orig"], capsys)
    assert rc == 0 and err == ""
    assert [int(line.split("\t", 1)[0]) for line in list_cal.splitlines()] == [1, 104]

    # Unrelated caller sees no queue annotation at all even with --db A.
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-third"})
    rc, out_third, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert "followups:" not in out_third

    # Variant 19: Changed generation -> count 2, exact ordered sequences 2 and 105.
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-orig"})
    gen_file = db_a.parent / "workspace.generation"
    gen_file.write_text("gen-other", encoding="utf-8")
    rc, out_gen, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert f"followups: 2 queued; head pending; next: {followup_cmd.DRAIN}" in out_gen
    rc, list_gen, err = _run_cli(["--db", str(db_a), "followup", "list", "--", "s-orig"], capsys)
    assert rc == 0 and err == ""
    assert [int(line.split("\t", 1)[0]) for line in list_gen.splitlines()] == [2, 105]

    # Variant 20: Changed stream -> count 2, exact ordered sequences 3 and 106.
    gen_file.write_text("gen-orig", encoding="utf-8")
    qh_strm = followup_cmd.queue_health(str(db_a), "s-other")
    assert qh_strm is not None and qh_strm["count"] == 2 and qh_strm["head"]["queue_id"] == "fq-003"
    rc, list_strm, err = _run_cli(["--db", str(db_a), "followup", "list", "--", "s-other"], capsys)
    assert rc == 0 and err == ""
    assert [int(line.split("\t", 1)[0]) for line in list_strm.splitlines()] == [3, 106]

    # Variant 21: Unidentified caller -> no health annotation and refused scoped listing.
    monkeypatch.setattr(caller, "detect_caller", lambda: {})
    rc, out_unid, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == "" and "followups:" not in out_unid
    rc, _, err = _run_cli(["--db", str(db_a), "followup", "list", "--", "s-orig"], capsys)
    assert rc == 2 and "[followup_caller_unidentified]" in err

    # Variant 22: Missing generation -> no health annotation and refused scoped listing.
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "caller-orig"})
    gen_file.unlink()
    rc, out_nogen, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == "" and "followups:" not in out_nogen
    rc, _, err = _run_cli(["--db", str(db_a), "followup", "list", "--", "s-orig"], capsys)
    assert rc == 2 and "[followup_generation_missing]" in err

    # Variant 23: Held original head -> head 4 with unregistered hold reason produces actual unqualified show hint.
    gen_file.write_text("gen-orig", encoding="utf-8")
    with closing(sqlite3.connect(db_a)) as conn:
        conn.execute(
            "UPDATE followups SET state = 'held', hold_reason = 'unregistered_hold_reason' WHERE queue_id = 'fq-004'"
        )
        conn.commit()
    rc, out_held, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert "followups: 101 queued; head held (unregistered_hold_reason); next: peerhub followup show fq-004" in out_held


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
            assert qh["count"] == 103
            assert [e["seq"] for e in page1["entries"]] == list(range(4, 104))
            assert [e["seq"] for e in page2["entries"]] == [107]
        elif site == "page_initial":
            assert qh["count"] == 101
            assert page1["entries"][0]["seq"] == expected_foreign_before
            assert [e["seq"] for e in page2["entries"]] == [107]
        else:
            assert qh["count"] == 101
            assert [e["seq"] for e in page1["entries"]] == list(range(4, 104))
            assert [e["seq"] for e in page2["entries"]] == [expected_foreign_after, 107]


# ---------------------------------------------------------------------------
# Case 24 + Per-reference authority/order checks & documentation controls
# ---------------------------------------------------------------------------

def _sentences(text: str) -> list[str]:
    flat = " ".join(text.split())
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", flat) if s.strip()]


def _validate_repair_reference(name: str, body: str) -> list[str]:
    """Validate one repair reference for single-sentence 3-effect authority, ordered prerequisites, and recheck."""
    violations: list[str] = []
    sentences = _sentences(body)
    lower_sentences = [s.lower() for s in sentences]

    # Single-sentence authority covering ALL THREE effects together.
    auth_idx: int | None = None
    for idx, sent in enumerate(lower_sentences):
        if (
            "authority" in sent
            and "generation-wide" in sent and "claim" in sent
            and "deadline enforcement" in sent and "orphan" in sent and "tree" in sent
            and "database-wide" in sent and "projection" in sent
        ):
            auth_idx = idx
            break
    if auth_idx is None:
        violations.append(f"{name}: missing single-sentence authority covering all three repair effects")

    # Stop prerequisite (active/unverifiable provider, uncertain scope, insufficient authority -> stop).
    stop_idx = next(
        (i for i, s in enumerate(lower_sentences)
         if "active or unverifiable" in s and "stop" in s and "authority" in s),
        None,
    )
    if stop_idx is None:
        violations.append(f"{name}: missing stop prerequisite for active/unverifiable provider or insufficient authority")

    # Detached-reaper prerequisite.
    reaper_idx = next((i for i, s in enumerate(lower_sentences) if "detached reaper" in s), None)
    if reaper_idx is None:
        violations.append(f"{name}: missing detached-reaper prerequisite")

    # Subsequent scoped recheck after every authorized repair (not gated solely on claim expiry).
    recheck_idx = next(
        (i for i, s in enumerate(lower_sentences)
         if "after every authorized repair" in s and "recheck" in s and "stream health" in s),
        None,
    )
    if recheck_idx is None:
        violations.append(f"{name}: missing subsequent scoped recheck after every authorized repair")

    # Uncertain-effect awareness.
    if not any("uncertain" in s for s in lower_sentences):
        violations.append(f"{name}: missing uncertain-effect requirement")

    # Ordering: reaper/stop/authority must precede the post-repair recheck.
    if recheck_idx is not None:
        if stop_idx is not None and stop_idx >= recheck_idx:
            violations.append(f"{name}: stop prerequisite must precede recheck")
        if auth_idx is not None and auth_idx >= recheck_idx:
            violations.append(f"{name}: authority requirement must precede recheck")
        if reaper_idx is not None and reaper_idx >= recheck_idx:
            violations.append(f"{name}: detached-reaper prerequisite must precede recheck")

    if name == "alerts":
        # ALERTS must link back to the verification step before repair.
        link_idx = next(
            (i for i, s in enumerate(lower_sentences) if "#recover-an-interrupted-ask" in s and "verification" in s),
            None,
        )
        if link_idx is None:
            violations.append("alerts: missing link to verification step in Recover an interrupted ask")
        elif auth_idx is not None and link_idx >= auth_idx:
            violations.append("alerts: verification link must precede repair authority")

    return violations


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

    required_checks = [
        ("absolute database", ("absolute" in lower and "database" in lower)),
        ("shell-appropriate quoting", ("quoting" in lower)),
        ("running sample 20 and non-proof of termination",
         ("20" in lower and "absence" in lower and "truncation" in lower and "expiry" in lower and "termination" in lower)),
        ("health latest session and correlation",
         ("latest session" in lower and "correlate" in lower and "unresolved" in lower)),
        ("queue scoping and caller unchanged by --db",
         ("leaves caller identity unchanged" in lower and "verified original caller" in lower)),
        ("missing annotations or tables caveat",
         ("missing annotations or tables establish neither eligibility nor emptiness" in lower)),
        ("advisory hints and never run worker",
         ("advisory" in lower and "never run the worker" in lower)),
        ("verified scope carried through linked guidance, replay, abandon, downstream",
         ("carry the verified scope" in lower and "replay" in lower
          and "monitor abandon" in lower and "preview and apply" in lower and "downstream" in lower)),
    ]
    for label, ok in required_checks:
        if not ok:
            violations.append(f"missing requirement: {label}")

    prohibited_patterns = [
        ("single-claim isolation claim", re.compile(r"single[- ]claim\s+(only|isolation)", re.I)),
        ("empty running proves clearance",
         re.compile(r"empty\s+running\s+(output\s+)?(proves|means|establishes)\s+(clearance|stopped|termination)", re.I)),
        ("--peer identifies interrupted session",
         re.compile(r"--peer\s+(identifies|proves|guarantees)\s+the\s+interrupted\s+session", re.I)),
        ("run worker as diagnosis/recovery prep",
         re.compile(r"(?<!never )(?<!do not )(run|execute)\s+the\s+worker\s+(as|for)\s+(diagnosis|recovery\s+preparation)", re.I)),
    ]
    for label, pattern in prohibited_patterns:
        if pattern.search(flat):
            violations.append(f"prohibited claim: {label}")

    recover_match = re.search(r"### Recover an interrupted ask(?P<body>.*?)## ALERTS", text, re.S)
    alerts_match = re.search(r"## ALERTS(?P<body>.*?)## LEADS", text, re.S)
    if recover_match is None or alerts_match is None:
        violations.append("missing Recover or ALERTS section")
        return violations

    violations.extend(_validate_repair_reference("recover", recover_match.group("body")))
    violations.extend(_validate_repair_reference("alerts", alerts_match.group("body")))
    return violations


def test_a3_24_documentation_contract_and_per_reference_controls() -> None:
    doc_text = MONITOR_DOC.read_text(encoding="utf-8")
    assert _validate_monitor_doc(doc_text) == []

    # Per-reference single-effect omission: remove ONLY deadline-enforcement authority from one reference at a time,
    # while still mentioning deadline enforcement in a separate non-authority sentence!
    auth_re = re.compile(
        r"Explicit\s+repair\s+requires\s+independent\s+authority\s+for\s+all\s+three\s+effects:\s+"
        r"generation-wide\s+claim\s+recovery,\s+possible\s+deadline\s+enforcement\s+against\s+other\s+"
        r"eligible\s+orphan\s+process\s+trees\s+and\s+database-wide\s+projection\s+reconstruction\."
    )
    matches = list(auth_re.finditer(doc_text))
    assert len(matches) == 2, f"expected 2 repair authority statements, found {len(matches)}"
    mutated_sentence = (
        "Explicit repair requires independent authority for generation-wide claim recovery "
        "and database-wide projection reconstruction. Separate notes mention deadline "
        "enforcement against other eligible orphan process trees."
    )
    m_rec, m_alt = matches
    omit_deadline_auth_recover = doc_text[:m_rec.start()] + mutated_sentence + doc_text[m_rec.end():]
    omit_deadline_auth_alerts = doc_text[:m_alt.start()] + mutated_sentence + doc_text[m_alt.end():]
    omit_missing_tables = re.sub(
        r"Missing\s+annotations\s+or\s+tables\s+establish\s+neither\s+eligibility\s+nor\s+emptiness\.",
        "Missing annotations or tables are omitted.",
        doc_text,
        count=1,
    )

    variants = {
        "single_claim_isolation": doc_text + "\nNote: monitor repair guarantees single-claim isolation.\n",
        "omit_deadline_authority_recover_only": omit_deadline_auth_recover,
        "omit_deadline_authority_alerts_only": omit_deadline_auth_alerts,
        "omit_missing_tables_caveat": omit_missing_tables,
        "empty_running_clearance": doc_text + "\nNote: empty running output proves clearance.\n",
        "peer_equals_session": doc_text + "\nNote: --peer identifies the interrupted session.\n",
        "run_worker_as_diagnosis": doc_text + "\nNote: run the worker as diagnosis before recovery.\n",
    }
    for name, mutated in variants.items():
        assert mutated != doc_text, f"control {name} did not mutate document"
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
# Minimal VT terminal cell emulator (for rows 29-34 real-cell verification)
# ---------------------------------------------------------------------------

_CSI_RE = re.compile(r"\x1b\[([?]?)([0-9;]*)([A-Za-z])")


class _TerminalGrid:
    """Decode FrameOutput VT output into exact width x height terminal cells."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.autowrap = True
        self.alt_screen = False
        self.cursor_row = 0
        self.cursor_col = 0
        self.cells: list[list[str]] = [[" "] * width for _ in range(height)]
        self.spilled = False

    def feed(self, stream: str) -> None:
        idx = 0
        n = len(stream)
        while idx < n:
            ch = stream[idx]
            if ch == "\x1b":
                m = _CSI_RE.match(stream, idx)
                if m:
                    priv, params_s, cmd = m.groups()
                    params = [int(p) if p else 0 for p in params_s.split(";")] if params_s else []
                    self._csi(priv, params, cmd)
                    idx = m.end()
                    continue
                idx += 1
                continue
            if ch == "\r":
                self.cursor_col = 0
            elif ch == "\n":
                self.cursor_row = min(self.height - 1, self.cursor_row + 1)
                self.cursor_col = 0
            else:
                if self.cursor_col < self.width:
                    self.cells[self.cursor_row][self.cursor_col] = ch
                    self.cursor_col += 1
                elif self.autowrap:
                    self.spilled = True
                    self.cursor_row = min(self.height - 1, self.cursor_row + 1)
                    self.cursor_col = 0
                    self.cells[self.cursor_row][self.cursor_col] = ch
                    self.cursor_col += 1
                else:
                    # DECAWM off: characters past the right margin clip at the final cell, never spilling to next row.
                    self.cells[self.cursor_row][self.width - 1] = ch
            idx += 1

    def _csi(self, priv: str, params: list[int], cmd: str) -> None:
        if priv == "?":
            code = params[0] if params else 0
            if code == 1049:
                self.alt_screen = (cmd == "h")
            elif code == 7:
                self.autowrap = (cmd == "h")
            return
        if cmd == "H":
            row = (params[0] if len(params) >= 1 and params[0] else 1) - 1
            col = (params[1] if len(params) >= 2 and params[1] else 1) - 1
            self.cursor_row = max(0, min(self.height - 1, row))
            self.cursor_col = max(0, min(self.width - 1, col))
        elif cmd == "J":
            mode = params[0] if params else 0
            if mode == 2:
                self.cells = [[" "] * self.width for _ in range(self.height)]
            elif mode == 0:
                for c in range(self.cursor_col, self.width):
                    self.cells[self.cursor_row][c] = " "
                for r in range(self.cursor_row + 1, self.height):
                    self.cells[r] = [" "] * self.width
        elif cmd == "K":
            for c in range(self.cursor_col, self.width):
                self.cells[self.cursor_row][c] = " "

    def rows(self) -> list[str]:
        return ["".join(row).rstrip(" ") for row in self.cells]


# ---------------------------------------------------------------------------
# Cases 29-30: Exact timing across activity + full reads, pending retained-page
# boundary focus restoration after Esc, input isolation, terminal restoration
# ---------------------------------------------------------------------------

def _retained_boundary_payload() -> dict[str, Any]:
    """Multi-group payload with activity, capacity, and context having a pending retained-page boundary."""
    actors = [actor(f"old-{i:03d}", "retained") for i in range(5)]
    payload = doc_payload(pools=(1, 1), ended=2, actors=actors)
    payload["selected_groups"] = ["activity", "capacity", "context"]
    payload["groups"]["context"]["data"]["truncated"] = True
    payload["groups"]["context"]["data"]["session_page"] = {
        "shown": 5, "total": 20, "next_before": "cursor-5",
    }
    payload["_retained_session_scope"] = {"source": "s-scope", "db": "db-scope"}
    return payload


class _TimedKeys:
    """Scripted key stream driven by exact virtual clock events."""

    def __init__(self, events: list[tuple[float, list[str]]]) -> None:
        self._events = list(events)
        self.wait_log: list[tuple[float, float]] = []
        self.closed = False
        self.now = 0.0

    def wait(self, timeout: float) -> list[str]:
        self.wait_log.append((round(self.now, 6), round(timeout, 6)))
        if not self._events:
            raise KeyboardInterrupt
        target_t, keys = self._events[0]
        deadline = self.now + timeout
        if target_t <= deadline + 1e-9:
            self._events.pop(0)
            self.now = max(self.now, target_t)
            return list(keys)
        self.now = deadline
        return []

    def close(self) -> None:
        self.closed = True


def _run_timed_watch(
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    events: list[tuple[float, list[str]]],
    *,
    width: int = 80,
    height: int = 16,
    on_key: Any = None,
) -> dict[str, Any]:
    read_events: list[tuple[tuple[str, ...], float]] = []
    retained_calls: list[tuple[str, float]] = []
    forbidden: list[str] = []
    created_views: list[ViewState] = []

    class _TTYBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = _TTYBuffer()
    keys = _TimedKeys(events)

    orig_view_cls = monitor_viewport_viewstate = ViewState

    class _RecordingView(monitor_viewport_viewstate):
        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, **kw)
            created_views.append(self)

        def handle(self, key: str) -> bool:
            if on_key is not None:
                on_key("before", key, self)
            res = super().handle(key)
            if on_key is not None:
                on_key("after", key, self)
            return res

    def _fake_render(_db: Any, selected_groups: Any = (), **kw: Any) -> dict[str, Any]:
        groups = tuple(selected_groups or kw.get("selected_groups") or ())
        read_events.append((groups, round(keys.now, 6)))
        return _retained_boundary_payload()

    def _fake_retained_page(*a: Any, **kw: Any) -> bool:
        retained_calls.append((str(a[-1] if a else ""), round(keys.now, 6)))
        return False

    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("sys.stdout", tty)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console, "_console_mode", lambda: None)
    monkeypatch.setattr(_console, "_restore_console_mode", lambda _m: None)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (width, height)))
    monkeypatch.setattr("shutil.get_terminal_size", lambda fallback=(100, 24): os.terminal_size((width, height)))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", _fake_render)
    monkeypatch.setattr(monitor, "_read_retained_page", _fake_retained_page)
    monkeypatch.setattr(monitor, "_usable_rows", lambda *a, **kw: [])
    monkeypatch.setattr(monitor, "monotonic", lambda: keys.now)
    monkeypatch.setattr(monitor, "_open_keys", lambda _trace: keys)
    monkeypatch.setattr("peerhub.cli.monitor_viewport.ViewState", _RecordingView)

    # Trap queue, health, and subprocess calls.
    monkeypatch.setattr(followup_cmd, "queue_health", lambda *a, **kw: forbidden.append("queue_health"))
    monkeypatch.setattr(followup_cmd, "run_followup", lambda *a, **kw: forbidden.append("run_followup"))
    monkeypatch.setattr(stream_health, "stream_health", lambda *a, **kw: forbidden.append("stream_health"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: forbidden.append("subprocess.run"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: forbidden.append("subprocess.Popen"))

    args = argparse.Namespace(
        db=str(db_path), db_source="explicit", json=False, view="plain", cycles=0, interval=10,
        peers=["cc"], no_probe=True, sys_dir=None, timeout=15, allow_agy_token_use=False, expand=True,
    )
    rc = monitor._run_monitor_grouped_watch(args, ["activity", "capacity", "context"], {})  # pyright: ignore[reportPrivateUsage]
    assert orig_view_cls is ViewState
    return {
        "rc": rc,
        "read_events": read_events,
        "retained_calls": retained_calls,
        "forbidden": forbidden,
        "wait_log": keys.wait_log,
        "closed": keys.closed,
        "output": tty.getvalue(),
        "view": created_views[0] if created_views else None,
    }


@pytest.mark.parametrize("queue_mode", ["absent", "foreign"])
@pytest.mark.parametrize("exit_key", ["q", "ctrl-c"])
def test_a3_29_30_repeated_input_exact_timing_focus_and_terminal_state(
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
        _seed_scoped_queue(db, orig_caller="other-owner", orig_gen="gen-foreign")

    # Baseline no-input watch running t=0..10.5 so activity fires at t=5.0 and full read fires at t=0.0, 10.0.
    baseline = _run_timed_watch(monkeypatch, db, [(10.5, [exit_key])])
    assert baseline["rc"] == 0
    assert baseline["read_events"] == [
        (("activity", "capacity", "context"), 0.0),
        (("activity",), 5.0),
        (("activity", "capacity", "context"), 10.0),
    ]

    # Scripted watch: focus a known row on a pending retained-page boundary, open help, hammer inert keys,
    # scroll through help across both activity (t=5) and full-read (t=10) ticks, close with Esc, verify focus.
    snapshots: dict[str, tuple[str, int, bool]] = {}

    def _on_key(stage: str, key: str, view: ViewState) -> None:
        if stage == "before" and key == "?" and "before_help" not in snapshots:
            # Verify we are sitting on a known retained-boundary focus with page_pending=True.
            head_ret = next((r for r in view.rows if r.id == "head:retained"), None)
            assert head_ret is not None and head_ret.page_pending is True
            view.focus_id = "head:retained"
            view._reveal()  # pyright: ignore[reportPrivateUsage]
            snapshots["before_help"] = (view.focus_id, view.top, view.pane is not None)
        elif stage == "after" and key == "esc":
            snapshots["after_esc"] = (view.focus_id, view.top, view.pane is not None)

    scripted = _run_timed_watch(
        monkeypatch,
        db,
        [
            (0.2, ["?"]),
            (0.4, ["enter", "space", "right", "?", "click:2:3"]),
            (2.5, ["down", "pgdn", "end"]),
            (5.5, ["enter", "space", "right", "click:1:1"]),
            (7.5, ["home"]),
            (10.2, ["esc"]),
            (10.5, [exit_key]),
        ],
        on_key=_on_key,
    )

    assert scripted["rc"] == 0 and scripted["closed"]
    # Exact read/activity timestamps match the no-input baseline identically.
    assert scripted["read_events"] == baseline["read_events"]
    # Zero retained-page calls, zero queue/health/subprocess calls.
    assert scripted["retained_calls"] == []
    assert scripted["forbidden"] == []
    # Every wait call targeted the exact next integer tick deadline (no moved deadlines).
    for now_t, remaining in scripted["wait_log"]:
        expected_next = float(int(now_t) + 1)
        assert round(now_t + remaining, 6) == expected_next, (now_t, remaining)
    # Exact focus and scroll restored after Esc from the pending retained-page boundary.
    assert snapshots["before_help"] == ("head:retained", snapshots["before_help"][1], False)
    assert snapshots["after_esc"] == snapshots["before_help"]

    # Verify anchored rows, disabled wrapping on start, and restored terminal state on exit.
    raw = scripted["output"]
    assert "\x1b[?1049h" in raw
    assert _console.NO_AUTOWRAP in raw
    assert "\x1b[1;1H" in raw
    assert "\x1b[?1049l" in raw
    assert _console.AUTOWRAP in raw
    assert "\x1b[?25h" in raw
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
    view.update([r for r in rows if r.id != "row:9"], height=12)
    view.handle("esc")
    assert view.pane is None and view.focus_id == "row:10"

    keys = _TimedKeys([])
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: (_ for _ in ()).throw(BrokenPipeError("pipe")))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: _retained_boundary_payload())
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
# Cases 31-34: Real FrameOutput + terminal cell verification at widths 29, 30, 32, 80
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("width", [29, 30, 32, 80])
def test_a3_31_to_34_help_widths_real_terminal_cells(
    monkeypatch: pytest.MonkeyPatch,
    width: int,
) -> None:
    height = 5  # 4 body rows + 1 footer row

    class _TTYBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = _TTYBuffer()
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("sys.stdout", tty)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console, "_console_mode", lambda: None)
    monkeypatch.setattr(_console, "_restore_console_mode", lambda _m: None)
    monkeypatch.setattr("shutil.get_terminal_size", lambda fallback=(100, 24): os.terminal_size((width, height)))

    grid = _TerminalGrid(width, height)
    output = _console.FrameOutput(interactive=True, anchor_rows=True, alternate=True)
    assert output.live is True

    view = ViewState([Row("head:pools", "pools", "heading", "POOLS 1 [?]")], height=height)
    assert view.body == 4
    view.handle("?")

    observed_body_rows: list[str] = []
    cursor_pos = 0
    while True:
        output.write(view.paint())
        chunk = tty.getvalue()[cursor_pos:]
        cursor_pos = len(tty.getvalue())
        grid.feed(chunk)
        assert grid.autowrap is False
        assert grid.spilled is False
        for row_text in grid.rows()[:view.body]:
            if row_text not in observed_body_rows:
                observed_body_rows.append(row_text)
        before = view.pane_top
        view.handle("down")
        if view.pane_top == before:
            break

    output.close()
    grid.feed(tty.getvalue()[cursor_pos:])
    assert grid.alt_screen is False
    assert grid.autowrap is True

    # No executable text anywhere in the reconstructed terminal cells at any width (even after clipping at 29/30).
    for row_text in observed_body_rows:
        for pat in EXECUTABLE_PATTERNS:
            assert not pat.search(row_text), f"executable text {pat.pattern!r} in cell row {row_text!r} at width {width}"

    if width in (32, 80):
        # Complete guidance fits verbatim in reconstructed terminal cells with >= 1 free right-margin column.
        for expected in EXPECTED_DIAGNOSTIC_HELP:
            assert expected in observed_body_rows, (width, expected, observed_body_rows)
            assert len(expected) <= width - 1
    elif width == 30:
        # 30-char line occupies all 30 columns (clipped to 30 cells, no wrap spill).
        for expected in EXPECTED_DIAGNOSTIC_HELP:
            assert expected in observed_body_rows
    elif width == 29:
        # At 29 columns, the 30-char line clips at column 29 without spilling into row+1 or becoming executable.
        assert "Verify original DB and stream." not in observed_body_rows
        assert any(row.startswith("Verify original DB and strea") and len(row) == 29 for row in observed_body_rows)
        for expected in EXPECTED_DIAGNOSTIC_HELP:
            if len(expected) <= 29:
                assert expected in observed_body_rows


# ---------------------------------------------------------------------------
# Case 35: Same-peer supersession (CLI output + stream_health contract)
# ---------------------------------------------------------------------------

def test_a3_35_same_peer_supersession(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_a, _db_b = _build_scoped_world(tmp_path, monkeypatch)

    # Before supersession: CLI diag health reports TAINTED and 101 queued follow-ups.
    rc, out_before, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert "health: TAINTED (tainted) -> fresh" in out_before
    assert f"followups: 101 queued; head pending; next: {followup_cmd.DRAIN}" in out_before

    before = stream_health.stream_health(db_a, "s-orig", peer="p1")
    assert before["verdict"] == "TAINTED"
    assert before["facts"]["session_handle"] == "sess-p1-lost"
    assert before["facts"]["generation"] == 1

    # Add newer healthy session P2 on the SAME peer p1 with distinct handle, session generation, and workspace gen.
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

    rc, out_after, err = _run_cli(["--db", str(db_a), "diag", "health", "--stream=s-orig", "--peer=p1"], capsys)
    assert rc == 0 and err == ""
    assert "health: OK -> resume" in out_after
    assert f"followups: 101 queued; head pending; next: {followup_cmd.DRAIN}" in out_after
    assert "sess-p2-healthy" not in out_after
    assert "sess-p1-lost" not in out_after

    after = stream_health.stream_health(db_a, "s-orig", peer="p1")
    assert after["verdict"] == "OK"
    assert after["facts"]["session_handle"] == "sess-p2-healthy"
    assert after["facts"]["generation"] == 2
    line = stream_health.health_line(after)
    assert "sess-p2-healthy" not in line and "sess-p1-lost" not in line and "generation" not in line.lower()


# ---------------------------------------------------------------------------
# Case 36: Truncated running sample (21 active leases with bridge_invocations rows)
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
                "INSERT INTO bridge_invocations (delivery_id, invocation_no, stream_id, peer_id, claim_generation) "
                "VALUES (?, ?, ?, ?, ?)",
                (f"d{n:02d}", 1, stream, "cx", 1),
            )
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
# Case 37: Expired orphan with named synthetic Job Object & inert opener
# ---------------------------------------------------------------------------

def test_a3_37_expired_orphan_absent_from_running_but_selected_for_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _init_store(tmp_path / "ws-orphan", generation="gen-orphan")
    with closing(sqlite3.connect(db)) as conn:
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
                "provider_job": SYNTHETIC_JOB_NAME, "deadline_monotonic": 50.0, "limit_seconds": 5,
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

    # Inert identity and Job Object opener doubles only; never dispatch repair, signal a process, or run a worker.
    fake_job = Mock()
    fake_job.active.return_value = True
    opened_names: list[str] = []

    def _inert_open_ask_job(name: str) -> Any:
        opened_names.append(name)
        return fake_job

    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(bridge_ledger, "open_ask_job", _inert_open_ask_job)

    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        activity = BridgeLedger.claim_activity(conn, "gen-orphan", NOW, include_expired=True).fetchall()
        deadlines = BridgeLedger.orphan_deadlines(activity)

    assert len(deadlines) == 1
    row, launch = deadlines[0]
    assert row["delivery_id"] == "d-orph"
    assert row["stream_id"] == "s-second"
    assert launch.job == SYNTHETIC_JOB_NAME
    # Exercise real DeadlineLaunch.observe() -> tree() -> open_ask_job(self.job) -> verdict(job).
    assert launch.observe() == "active"
    assert opened_names == [SYNTHETIC_JOB_NAME]
    fake_job.close.assert_called_once()
    fake_job.terminate.assert_not_called()
    # Stored deadline has elapsed relative to simulated monotonic clock 100.0 >= 50.0.
    assert 100.0 >= launch.deadline
