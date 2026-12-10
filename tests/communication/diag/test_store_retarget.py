"""Retarget uses the real store schema and preserves evidence outside its path allowlist."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

import pytest

from peerhub.cli import store_retarget
from peerhub.cli.app import main
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION
from peerhub.extensions import accounts, bridge_schema, skill_projection
from peerhub.extensions.bridge_claims import ClaimStore
from tests.communication.bridge_helpers import downgrade_registry
from tests.communication.harness.core import CoreHarness

pytestmark = pytest.mark.diag
_CREATED = "2026-12-01T00:00:00Z"
_BINDING = "fixture/model/default#0123456789ab"


def _json_path(path: Path | str) -> str:
    return json.dumps(str(path))


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path, Path]:
    old, new = tmp_path / "old" / "root", tmp_path / "new"
    db = CoreHarness(new / ".peerhub").db_path
    claims = ClaimStore(db, lambda: "test-generation")
    bridge_schema.initialize(claims, lambda _: None)
    skill_projection.initialize(db)
    prefix_sibling = old.with_name("rootX")
    source = (str(old).swapcase().replace("\\", "/") if os.name == "nt" else str(old)) + "/"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(accounts.DDL)
        conn.execute("INSERT INTO peers(peer_id,created_at) VALUES ('cx', ?)", (_CREATED,))
        conn.execute("INSERT INTO streams(stream_id,state,metadata_json,created_at) VALUES ('s1','OPEN',?,?)",
                     ('{"downstream_request_digest":"request-digest"}', _CREATED))
        for i, metadata in enumerate((
            '{ "ask_workspace" : ' + _json_path(source) + ', "binding": ' + _json_path(old / "session") +
            ', "add_dirs": [' + _json_path(old / "extra") + '], "keep": {"n": 1.234567890123456789e+090, "n": true} }',
            json.dumps({"ask_workspace": str(prefix_sibling), "binding": _BINDING}),
        ), 1):
            conn.execute(
                "INSERT INTO records(record_id,stream_id,position,author_peer_id,kind,metadata_json,idempotency_key,"
                "payload_digest,created_at,appended_at) VALUES (?,'s1',?,'cx','prompt',?,?,'payload',?,?)",
                (f"r{i}", i, metadata, f"k{i}", _CREATED, _CREATED),
            )
        for i, (binding, state) in enumerate(((str(old / "native"), "ACTIVE"), (_BINDING, "ACTIVE"),
                                              (str(old / "tombstone"), "TOMBSTONED")), 1):
            conn.execute(
                "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
                "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at) "
                "VALUES (?,'s1','cx','cx',?,?,'adapter:cx:v2',?,1,?,1,1)",
                (f"h{i}", f"e{i}", i, binding, state),
            )
        conn.execute("INSERT INTO bridge_sessions VALUES ('s1','cx','h1',1,1)")
        conn.execute("INSERT INTO account_bindings VALUES ('cx','cx','fixture','slot',?,?)",
                     (str(old / "profiles" / "cx"), _CREATED))
        conn.execute(
            "INSERT INTO ext_skills(skill_id,stream_id,name,state,revision,tree_digest,file_count,path,created_at,updated_at) "
            "VALUES ('skill','s1','Example','DISCOVERED',1,'tree',1,?,?,?)",
            (str(old / "skills" / "example"), _CREATED, _CREATED),
        )
        conn.execute("INSERT INTO bridge_claim_callers VALUES ('s1','cx',1,?)",
                     (json.dumps({"codex_root_key": "a" * 64}),))
        conn.execute("INSERT INTO bridge_evidence(stream_id,peer_id,kind,detail) VALUES ('s1','cx','fixture',?)",
                     (json.dumps({"caller": {"codex_root_key": "b" * 64}, "binding": _BINDING}),))
    return db, old, new


def _argv(roots: tuple[Path, Path, Path]) -> list[str]:
    db, old, new = roots
    return ["--db", str(db), "store", "retarget", "--from", str(old) + "/", "--to", str(new) + "/"]


def _state(db: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in db.parent.glob(db.name + "*")}


def _triggers(conn: sqlite3.Connection) -> dict[str, str]:
    return dict(conn.execute("SELECT name,sql FROM sqlite_schema WHERE type='trigger'"))


def test_dry_run_leaves_store_bytes_unchanged(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    db, old, new = roots
    before = _state(db)
    assert main(_argv(roots)) == 0
    out = capsys.readouterr().out
    assert "records.metadata_json.ask_workspace: 1" in out
    assert f"{old / 'session'} -> {new / 'session'}" in out
    assert out.rstrip().endswith("dry run: nothing changed")
    assert main([*_argv(roots), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] == "dry run: nothing changed"
    assert report["columns"]["bridge_session_history.binding"]["count"] == 2
    assert report["not_rewritable"] == {"payload_digest": 2, "downstream_request_digest": 1,
                                       "root-key hashes": 2, "hashed bindings": 3}
    assert "Exact resume" in report["consequence"] and "hashes the workspace path" in report["consequence"]
    assert _state(db) == before


def test_apply_updates_only_selected_paths_and_keeps_verified_backup(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str],
) -> None:
    db, old, new = roots
    original_bytes = db.read_bytes()
    with closing(sqlite3.connect(db)) as conn:
        original_triggers = _triggers(conn)
        sibling = conn.execute("SELECT metadata_json FROM records WHERE record_id='r2'").fetchone()[0]
    assert main([*_argv(roots), "--apply", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    backup = Path(report["backup_path"])
    assert backup.parent == db.parent and backup.name.startswith("core.db.retarget-") and backup.suffix == ".bak"
    assert backup.read_bytes() == original_bytes
    assert report["remaining_stale_count"] == 2
    assert report["remaining_old_root_count"] == 1  # The unchanged add_dirs entry still points under OLD.
    assert "stop all store users" in report["restore"]
    with closing(sqlite3.connect(db)) as conn:
        assert _triggers(conn) == original_triggers
        one, two = conn.execute("SELECT metadata_json,payload_digest FROM records ORDER BY position").fetchall()
        assert one == (
            '{ "ask_workspace" : ' + _json_path(new) + ', "binding": ' + _json_path(new / "session") +
            ', "add_dirs": [' + _json_path(old / "extra") + '], "keep": {"n": 1.234567890123456789e+090, "n": true} }',
            "payload",
        )
        assert two == (sibling, "payload")
        assert conn.execute("SELECT binding FROM bridge_session_history ORDER BY session_generation").fetchall() == [
            (str(new / "native"),), (_BINDING,), (str(new / "tombstone"),),
        ]
        assert conn.execute("SELECT config_root FROM account_bindings").fetchone() == (str(new / "profiles" / "cx"),)
        assert conn.execute("SELECT path FROM ext_skills").fetchone() == (str(new / "skills" / "example"),)
        assert conn.execute("SELECT metadata_json FROM streams").fetchone() == ('{"downstream_request_digest":"request-digest"}',)
        assert conn.execute("SELECT detail FROM bridge_claim_callers").fetchone() == (json.dumps({"codex_root_key": "a" * 64}),)
        with pytest.raises(sqlite3.IntegrityError, match="records are immutable"):
            conn.execute("UPDATE records SET metadata_json='{}' WHERE record_id='r1'")
        with pytest.raises(sqlite3.IntegrityError, match="session identity is immutable"):
            conn.execute("UPDATE bridge_session_history SET binding='other' WHERE session_handle='h1'")


def test_legacy_session_binding(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    db, _, new = roots
    with closing(sqlite3.connect(db)) as conn, conn:
        downgrade_registry(conn)
    assert main([*_argv(roots), "--apply"]) == 0
    assert "bridge_sessions.binding: 1" in capsys.readouterr().out
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT binding FROM bridge_sessions").fetchone() == (str(new / "native"),)


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_refuses_sidecars(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], suffix: str) -> None:
    db, _, _ = roots
    db.with_name(db.name + suffix).write_bytes(b"existing sidecar")
    _refuses(roots, capsys, "SQLite sidecars")


def _refuses(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], reason: str) -> None:
    before = _state(roots[0])
    assert main([*_argv(roots), "--apply", "--json"]) != 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "FAILED" and reason in report["error"]
    assert _state(roots[0]) == before


def test_refuses_existing_old_root(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    roots[1].mkdir(parents=True)
    _refuses(roots, capsys, "OLD still exists")


@pytest.mark.parametrize("flag", ["--from", "--to"])
def test_dry_run_rejects_relative_paths(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], flag: str,
) -> None:
    before = _state(roots[0])
    argv = _argv(roots)
    argv[argv.index(flag) + 1] = "relative"
    assert main([*argv, "--json"]) == 2
    assert "OLD and NEW must be absolute paths" in json.loads(capsys.readouterr().out)["error"]
    assert _state(roots[0]) == before


@pytest.mark.parametrize("file_instead", [False, True], ids=["missing", "file"])
def test_refuses_new_root_except_directory(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], file_instead: bool,
) -> None:
    db, old, new = roots
    invalid = new / "not-a-directory"
    if file_instead:
        invalid.write_text("fixture", encoding="utf-8")
    _refuses((db, old, invalid), capsys, "NEW must exist and be a directory")


@pytest.mark.parametrize("distance", [-1, 1], ids=["older", "future"])
def test_refuses_unknown_schema(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], distance: int) -> None:
    with closing(sqlite3.connect(roots[0])) as conn, conn:
        conn.execute(f"PRAGMA user_version={SUPPORTED_SCHEMA_VERSION + distance}")
    _refuses(roots, capsys, "Expected store schema version")


def test_refuses_running_ask(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    ClaimStore(roots[0], lambda: "test-generation").acquire("cx", "s1", "owner", 600)
    _refuses(roots, capsys, "running or reserved asks")


def test_refuses_reserved_invocation_after_claim_expiry(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str],
) -> None:
    db, _, _ = roots
    token = ClaimStore(db, lambda: "test-generation", clock=lambda: 1).acquire("cx", "s1", "owner", 60)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
            "claim_generation) VALUES ('d',1,'s1','cx','r1',1,1,'NOT_STARTED',?)", (token.generation,),
        )
        conn.execute("INSERT INTO bridge_invocations VALUES ('d',1,'s1','cx',?,NULL,NULL)", (token.generation,))
        conn.execute(
            "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d','s1','cx',?,?)",
            ("about_to_invoke", '{"invocation_no":1}'),
        )
        conn.execute(
            "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d','s1','cx',?,?)",
            ("launch_reserved", '{"invocation_no":1,"provider_job":"fixture"}'),
        )
    _refuses(roots, capsys, "running or reserved asks")


def test_refuses_empty_downstream_reservation(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    with closing(sqlite3.connect(roots[0])) as conn, conn:
        conn.execute("INSERT INTO streams(stream_id,state,metadata_json,created_at) VALUES ('s1~2','OPEN',?,?)",
                     ('{"from_stream":"s1","downstream_request_digest":"request-digest"}', _CREATED))
    _refuses(roots, capsys, "running or reserved asks")


def test_existing_backup_is_never_overwritten(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FixedClock:
        @staticmethod
        def now(_tz: object) -> datetime:
            return datetime(2026, 12, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(store_retarget, "datetime", FixedClock)
    backup = roots[0].with_name("core.db.retarget-20261201T000000.000000Z.bak")
    backup.write_bytes(b"existing backup")
    _refuses(roots, capsys, backup.name)


def test_backup_sha_mismatch_refuses_updates(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def corrupt_copy(source: BinaryIO, dest: BinaryIO) -> None:
        original = source.read()
        dest.write(bytes([original[0] ^ 1]) + original[1:])

    monkeypatch.setattr(store_retarget.shutil, "copyfileobj", corrupt_copy)
    db = roots[0]
    before = db.read_bytes()
    assert main([*_argv(roots), "--apply", "--json"]) != 0
    assert "Backup verification failed" in json.loads(capsys.readouterr().out)["error"]
    (backup,) = db.parent.glob("core.db.retarget-*.bak")
    assert backup.stat().st_size == len(before)
    assert db.read_bytes() == before


def test_failure_after_an_update_rolls_back_data_and_guards(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str],
) -> None:
    db, old, new = roots
    # This trigger raises only if the earlier update is visible in the same transaction.
    with closing(sqlite3.connect(db)) as conn, conn:
        expected = str(new / "session").replace("'", "''")
        conn.execute(
            "CREATE TRIGGER fail_retarget BEFORE UPDATE ON ext_skills WHEN EXISTS (SELECT 1 FROM records "
            f"WHERE record_id='r1' AND json_extract(metadata_json,'$.binding')='{expected}') "
            "BEGIN SELECT RAISE(ABORT,'injected retarget failure'); END",
        )
    before = db.read_bytes()
    assert main([*_argv((db, old, new)), "--apply", "--json"]) != 0
    error = json.loads(capsys.readouterr().out)["error"]
    assert "injected retarget failure" in error
    assert "Verified backup:" in error
    (backup,) = db.parent.glob("core.db.retarget-*.bak")
    assert backup.read_bytes() == db.read_bytes() == before
