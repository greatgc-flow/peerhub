"""CLI audit 2026-11-22 (3 peers): small additive fixes. PeerHub gives facts; the AI decides.

profile stats/check take --workspace like list/show; diag running filters by peer and sets its row limit; diag and ask help
say who they are for.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from peerhub.cli.app import build_parser, main
from peerhub.extensions import diag_running
from tests.communication.harness.observation import ObservationHarness

pytestmark = [pytest.mark.unit]


def _help(*argv: str, capsys) -> str:
    with pytest.raises(SystemExit):
        build_parser().parse_args([*argv, "--help"])
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("action", ["stats", "check"])
def test_profile_stats_and_check_accept_workspace(action, tmp_path, capsys):
    db = Path(ObservationHarness(tmp_path / "ws").db_path)
    assert main(["--db", str(db), "profile", action, "--workspace", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)


def test_diag_running_filters_by_peer_and_takes_a_limit(monkeypatch):
    seen = {}

    class Stub:
        def __init__(self, db, *, connection_factory=None):
            assert connection_factory is None

        def running(self, *, read_at, limit, workspace_generation=None, peer=None, include_progress=False):
            seen["limit"] = limit
            seen["peer"] = peer
            rows = [{"peer_id": kind} for kind in ("cx", "ag", "cx") if peer is None or kind == peer]
            return {"status": "OK", "rows": rows, "truncated": False, "error": None}

    monkeypatch.setattr(diag_running, "ReadonlyDiag", Stub)
    monkeypatch.setattr(diag_running, "_row", lambda raw, now, reader: raw)
    report = diag_running.running_report("x.db", peer="cx", limit=5)
    assert [r["peer_id"] for r in report["rows"]] == ["cx", "cx"] and seen["limit"] == 5 and report["limit"] == 5
    assert seen["peer"] == "cx"
    assert len(diag_running.running_report("x.db")["rows"]) == 3 and seen["limit"] == diag_running.MAX_ROWS


def test_diag_running_cli_options(tmp_path, capsys):
    db = Path(ObservationHarness(tmp_path / "ws").db_path)
    assert main(["--db", str(db), "diag", "running", "--peer", "cx", "--limit", "5", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["rows"] == [] and data["limit"] == 5


def test_diag_running_rejects_a_non_database_file(capsys):
    assert main(["--db", str(Path(__file__).resolve()), "diag", "running", "--json"]) == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "FAILED" and report["rows"] == []
    assert "file is not a database" in report["error"]


def test_diag_running_caller_facts_agree_in_json_and_text(monkeypatch, capsys):
    from peerhub.extensions import bridge_claims, bridge_schema, caller, diag

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("PEERHUB_OWNER", "current-owner")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "same-session")
    width = 100
    monkeypatch.setenv("COLUMNS", str(width))
    facts = {**caller.detect_caller(), "owner": "foreign-owner", "tool": "cc", "session": "same-session",
             "label": "lead-x", "workspace": "work-root", "cwd": "work-cwd", "batch": "batch-x", "task": "task-x"}
    db_path = str(Path(__file__).resolve())

    def open_fixture_store(path: str) -> sqlite3.Connection:
        assert path == db_path
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE records (record_id TEXT PRIMARY KEY, idempotency_key TEXT, metadata_json TEXT)")
        for statement in (bridge_claims._DDL, *bridge_schema._DDL):  # pyright: ignore[reportPrivateUsage]
            conn.execute(statement)
        conn.execute("INSERT INTO records VALUES ('r1','ask:req','{}')")
        conn.execute("INSERT INTO bridge_claims VALUES ('stream','cx','claim-owner',1,4000000000,60,'sample')")
        conn.execute("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,"
                     "certainty,claim_generation) VALUES ('d1',1,'stream','cx','r1',1,1,'NOT_STARTED',1)")
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='d1'")
        conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,detail) "
                     "VALUES ('d1','stream','cx','caller',?)", (json.dumps(facts),))
        return conn

    monkeypatch.setattr(diag, "_default_factory", open_fixture_store)
    argv = ["--db", db_path, "diag", "running"]
    assert main([*argv, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["rows"][0]
    assert result["relation"] == "other" and result["relation_basis"] == "owner"
    assert result["stall"] is None
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert f"{result['relation']}({result['relation_basis']})" in out
    assert all(len(line) <= width for line in out.splitlines())
    for key in ("tool", "label", "session", "host", "workspace", "cwd", "batch", "task"):
        assert result["caller"][key] == facts[key]
        assert f"{key}={facts[key]}" in out

    monkeypatch.delenv("PEERHUB_OWNER")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    assert main(argv) == 0
    assert capsys.readouterr().out.count("reader: unidentified") == 1


def test_help_says_who_each_command_is_for(capsys):
    diag = _help("diag", capsys=capsys)
    assert "AI agents" in diag and "peerhub monitor" in diag
    assert "human" in _help("diag", capsys=capsys).lower()
    assert "--query-file" in _help("ask", capsys=capsys).split("positional arguments:")[1].split("options:")[0]


@pytest.mark.parametrize(("options", "flag"), [
    (["--live"], "--live"),
    (["--view=rich"], "--view"),
    (["--cycles=1"], "--cycles"),
    (["--interval-seconds=1"], "--interval-seconds"),
    (["--plan", "--json", "--compact"], "--compact"),
])
def test_diag_removed_options_are_rejected(options, flag, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["diag", *options])
    assert exc.value.code == 2
    assert flag in capsys.readouterr().err


def test_guide_help_points_to_profile_list(capsys):
    help_text = _help("guide", capsys=capsys)
    assert "offline quick reference" in help_text
    assert "Use peerhub profile list for model profiles" in help_text
