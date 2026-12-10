"""Stored root diagnostics use the selected database without creating or changing files."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli import diag_roots
from peerhub.cli.app import main
from peerhub.core.migrations import get_migration_registry, run_migrations
from peerhub.extensions import accounts, bridge_registry, skill_projection
from tests.communication.harness.core import CoreHarness

pytestmark = pytest.mark.diag
_CREATED = "2026-12-01T00:00:00Z"


def _counts(current: int = 0, stale: int = 0, foreign: int = 0) -> dict[str, int]:
    return {"CURRENT": current, "STALE": stale, "FOREIGN": foreign}


def _store_state(db: Path) -> dict[str, tuple[bytes, int]]:
    return {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in db.parent.iterdir() if path.is_file()}


def test_reports_roots_without_changing_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    current = tmp_path / "workspace"
    old = tmp_path / "before-move"
    foreign = tmp_path / "workspace-other"
    foreign.mkdir()
    db = CoreHarness(current / ".peerhub").db_path
    skill_projection.initialize(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        for statement in (*bridge_registry.DDL, bridge_registry.POINTER_DDL, accounts.DDL):
            conn.execute(statement)
        conn.execute("INSERT INTO peers(peer_id, created_at) VALUES ('cx', ?)", (_CREATED,))
        conn.execute("INSERT INTO streams(stream_id, state, created_at) VALUES ('s1', 'OPEN', ?)", (_CREATED,))
        for i, root in enumerate((old, old, foreign, current), 1):
            conn.execute(
                "INSERT INTO records(record_id, stream_id, position, author_peer_id, kind, metadata_json, "
                "idempotency_key, payload_digest, created_at, appended_at) VALUES (?, 's1', ?, 'cx', 'prompt', ?, ?, 'd', ?, ?)",
                (f"r{i}", i, json.dumps({"ask_workspace": str(root), "binding": f"fixture#hash{i}"}), f"k{i}",
                 _CREATED, _CREATED),
            )
        conn.execute(
            "INSERT INTO bridge_session_history(session_handle, stream_id, peer_id, runtime_kind, external_session_id, "
            "session_generation, adapter_fingerprint, binding, resumable, state, last_seen, created_at) "
            "VALUES ('h1', 's1', 'cx', 'cx', 'e1', 1, 'fp', ?, 1, 'ACTIVE', 1, 1)",
            (str(old / "nested"),),
        )
        conn.execute("INSERT INTO account_bindings VALUES ('cx', 'cx', 'fixture', 'slot', ?, ?)",
                     (str(old / "profiles" / "cx"), _CREATED))
        conn.execute("INSERT INTO ext_skills(skill_id,stream_id,name,state,revision,tree_digest,file_count,path,created_at,updated_at) "
                     "VALUES ('skill', 's1', 'Fixture', 'DISCOVERED', 1, 'd', 1, ?, ?, ?)",
                     ((foreign / "skills" / "fixture").as_posix(), _CREATED, _CREATED))

    child = current / "child"
    child.mkdir()
    monkeypatch.chdir(child)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    before = _store_state(db)
    assert main(["diag", "--stale-roots", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["store_selection"] == {"path": str(db), "source": "discovered"}
    assert report["workspace_root"] == str(current)
    assert report["columns"]["records.metadata_json.ask_workspace"] == _counts(1, 2, 1)
    assert report["columns"]["records.metadata_json.binding"] == _counts()
    assert report["columns"]["bridge_session_history.binding"] == _counts(stale=1)
    assert report["columns"]["account_bindings.config_root"] == _counts(stale=1)
    assert report["columns"]["ext_skills.path"] == _counts(foreign=1)
    assert "bridge_sessions.binding" not in report["columns"]
    assert report["stale_prefixes"] == [{"root": str(old), "count": 4}]
    assert report["dry_run"] == "dry run: nothing changed"
    assert main(["diag", "--stale-roots"]) == 0
    out = capsys.readouterr().out
    assert "CURRENT" in out and "FOREIGN" in out and "STALE" in out
    assert "Exact resume" in out.splitlines()[-1]
    assert out.rstrip().endswith("dry run: nothing changed")
    assert _store_state(db) == before


def test_skips_missing_tables_and_reads_legacy_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "legacy #1.db"
    run_migrations(db, get_migration_registry()[:1])
    current = tmp_path / "current"
    current.mkdir()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE bridge_sessions (binding TEXT)")
        conn.execute("INSERT INTO bridge_sessions VALUES (?)", (str(current),))
    monkeypatch.setenv("PEERHUB_DB", str(db))
    assert main(["diag", "--stale-roots", "--workspace", str(current), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["store_selection"] == {"path": str(db), "source": "env"}
    assert report["columns"]["bridge_sessions.binding"] == _counts(current=1)
    assert "bridge_session_history.binding" not in report["columns"]
    assert "account_bindings.config_root" not in report["columns"]
    assert report["stale_prefixes"] == []


def test_active_wal_is_left_untouched(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = CoreHarness(tmp_path / ".peerhub").db_path
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO peers(peer_id, created_at) VALUES ('cx', ?)", (_CREATED,))
        conn.commit()
        before = _store_state(db)
        assert "core.db-wal" in before
        assert main(["--db", str(db), "diag", "--stale-roots", "--json"]) == 4
        report = json.loads(capsys.readouterr().out)
        assert report["status"] == "FAILED"
        assert "SQLite sidecars" in report["error"]
        assert _store_state(db) == before


def test_prefix_ranking_and_json_paths_without_scratch() -> None:
    current = Path(__file__).resolve().parent
    old = current / ".." / "stale-roots-fixture"
    old = old.resolve()
    two = old.with_name("another-stale-roots-fixture")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(
            "CREATE TABLE records(kind TEXT, metadata_json TEXT, body_json TEXT);"
            "CREATE TABLE bridge_deliveries(result_json TEXT);"
            "CREATE TABLE bridge_claim_callers(detail TEXT);"
        )
        conn.executemany("INSERT INTO records VALUES ('prompt', ?, NULL)", [
            (json.dumps({"ask_workspace": str(old.with_name(f"stale-roots-fixture-{i:02d}"))}),)
            for i in range(10)
        ])
        conn.execute("INSERT INTO records VALUES ('prompt', ?, NULL)", (json.dumps({
            "ask_workspace": str(old), "binding": str(old / "session"), "add_dirs": [str(two), "relative", str(current)]
        }),))
        conn.execute("INSERT INTO records VALUES ('m2.skill.registered', '{invalid', ?)",
                     (json.dumps({"path": str(old / "skills" / "example")}),))
        conn.execute("INSERT INTO bridge_deliveries VALUES (?)", (json.dumps({"closure": {"workspace": str(two)}}),))
        conn.execute("INSERT INTO bridge_claim_callers VALUES (?)",
                     (json.dumps({"cwd": str(old / "nested"), "query_file": str(old / "prompt.md")}),))
        report = diag_roots._scan(conn, current, {})  # pyright: ignore[reportPrivateUsage]
    assert report["stale_prefix_count"] == 12
    assert len(report["stale_prefixes"]) == 10
    assert report["stale_prefixes"][:2] == [{"root": str(old), "count": 5}, {"root": str(two), "count": 2}]
    assert report["stale_prefixes"][-1]["root"] == str(old.with_name("stale-roots-fixture-07"))
    assert report["columns"]["records.metadata_json.add_dirs"] == _counts(current=1, stale=1)
    assert report["columns"]["records.body_json.path"] == _counts(stale=1)
    assert report["columns"]["bridge_claim_callers.detail.query_file"] == _counts(stale=1)


def test_rejects_mixed_modes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--db", "unused.db", "diag", "--stale-roots", "--plan"])
    assert exc.value.code == 2
    assert "--stale-roots can be combined with --workspace and --json" in capsys.readouterr().err
