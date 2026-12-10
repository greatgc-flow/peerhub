"""Retarget uses the real store schema and preserves evidence outside its path allowlist."""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from peerhub.cli import store_retarget
from peerhub.cli.app import main
from peerhub.core.migrations import get_migration_registry
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION
from peerhub.extensions import accounts, bridge_registry, bridge_schema, skill_projection
from peerhub.extensions.bridge_claims import ClaimStore
from tests.communication.bridge_helpers import downgrade_registry
from tests.communication.harness.core import CoreHarness

pytestmark = pytest.mark.diag
_CREATED = "2026-12-01T00:00:00Z"
_HASH = "0123456789ab"
_BINDING = f"fixture/model/default#{_HASH}"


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
            json.dumps({"ask_workspace": str(prefix_sibling), "binding": str(old / f"native#{_HASH}")}),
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


def test_rewrite_metadata_preserves_literal_unicode_in_new_path() -> None:
    raw = '{"binding":"C:/old/연습","untouched":"\\u65e7"}'
    rewritten = store_retarget._rewrite_metadata(raw, {"binding": "C:/new/연습"})  # pyright: ignore[reportPrivateUsage]
    assert rewritten == '{"binding":"C:/new/연습","untouched":"\\u65e7"}'


def test_real_schema_suspends_only_the_two_update_guards_without_scratch() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        for step in get_migration_registry():
            step.apply(conn)
        for stmt in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
            conn.execute(stmt)
        bridge_registry.initialize(conn, lambda _: None, lambda _: None)
        conn.execute(f"PRAGMA user_version={SUPPORTED_SCHEMA_VERSION}")
        store_retarget._require_schema(conn, apply=True)  # pyright: ignore[reportPrivateUsage]
        changes = [
            store_retarget._Change("records", "metadata_json", 1, '{}'),  # pyright: ignore[reportPrivateUsage]
            store_retarget._Change("bridge_session_history", "binding", 1, "new"),  # pyright: ignore[reportPrivateUsage]
        ]
        guards = store_retarget._guards_for_changes(conn, changes)  # pyright: ignore[reportPrivateUsage]
        assert set(guards) == {"records_immutable_update", "bridge_history_identity_immutable"}


def test_dry_run_leaves_store_bytes_unchanged(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    db, old, new = roots
    before = _state(db)
    assert main(_argv(roots)) == 0
    out = capsys.readouterr().out
    assert "records.metadata_json.ask_workspace: 1" in out
    assert "tombstoned, left unchanged: 1" in out
    assert f"{old / 'session'} -> {new / 'session'}" in out
    assert out.rstrip().endswith("dry run: nothing changed")
    assert main([*_argv(roots), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] == "dry run: nothing changed"
    assert report["columns"]["bridge_session_history.binding"]["count"] == 1
    assert report["not_rewritable"] == {"payload_digest": 2, "downstream_request_digest": 1,
                                       "root-key hashes": 2, "hashed bindings": 3, "tombstoned, left unchanged": 1}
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
    assert not list(db.parent.glob("core.db.retarget-*.partial"))
    assert report["remaining_stale_count"] == 4
    assert report["remaining_old_root_count"] == 3  # add_dirs, path-hash binding and the tombstone.
    assert report["not_rewritable"]["tombstoned, left unchanged"] == 1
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
            (str(new / "native"),), (_BINDING,), (str(old / "tombstone"),),
        ]
        assert conn.execute("SELECT config_root FROM account_bindings").fetchone() == (str(new / "profiles" / "cx"),)
        assert conn.execute("SELECT path FROM ext_skills").fetchone() == (str(new / "skills" / "example"),)
        assert conn.execute("SELECT metadata_json FROM streams").fetchone() == ('{"downstream_request_digest":"request-digest"}',)
        assert conn.execute("SELECT detail FROM bridge_claim_callers").fetchone() == (json.dumps({"codex_root_key": "a" * 64}),)
        with pytest.raises(sqlite3.IntegrityError, match="records are immutable"):
            conn.execute("UPDATE records SET metadata_json='{}' WHERE record_id='r1'")
        with pytest.raises(sqlite3.IntegrityError, match="session identity is immutable"):
            conn.execute("UPDATE bridge_session_history SET binding='other' WHERE session_handle='h1'")
        with pytest.raises(sqlite3.IntegrityError, match="session tombstones are final"):
            conn.execute("UPDATE bridge_session_history SET last_seen=2 WHERE session_handle='h3'")


def test_legacy_session_binding(roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    db, _, _ = roots
    with closing(sqlite3.connect(db)) as conn, conn:
        downgrade_registry(conn)
    assert main(_argv(roots)) == 0
    assert "bridge_sessions.binding: 1" in capsys.readouterr().out
    _refuses(roots, capsys, "Unsupported Bridge registry schema")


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


@pytest.mark.parametrize("suffix", [".bak", ".bak.partial"], ids=["final", "partial"])
def test_existing_backup_is_never_overwritten(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, suffix: str,
) -> None:
    class FixedClock:
        @staticmethod
        def now(_tz: object) -> datetime:
            return datetime(2026, 12, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(store_retarget, "datetime", FixedClock)
    backup = roots[0].with_name(f"core.db.retarget-20261201T000000.000000Z{suffix}")
    backup.write_bytes(b"existing backup")
    _refuses(roots, capsys, backup.name)


def test_backup_sha_mismatch_refuses_updates(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def corrupt_copy(source: BinaryIO, dest: BinaryIO) -> None:
        original = source.read()
        dest.write(bytes([original[0] ^ 1]) + original[1:])

    monkeypatch.setattr(store_retarget.shutil, "copyfileobj", corrupt_copy)
    _refuses(roots, capsys, "Backup verification failed")


def test_failed_backup_copy_removes_its_partial(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupted_copy(source: BinaryIO, dest: BinaryIO) -> None:
        dest.write(source.read(8))
        raise OSError("injected copy failure")

    monkeypatch.setattr(store_retarget.shutil, "copyfileobj", interrupted_copy)
    _refuses(roots, capsys, "injected copy failure")


def test_unknown_target_trigger_refuses_without_backup(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str],
) -> None:
    with closing(sqlite3.connect(roots[0])) as conn, conn:
        conn.execute("CREATE TRIGGER unknown_guard BEFORE UPDATE ON ext_skills BEGIN SELECT 1; END")
    _refuses(roots, capsys, "Unexpected trigger unknown_guard")


def _patch_write_connect(
    monkeypatch: pytest.MonkeyPatch, *, before_open: Callable[[], None] | None = None,
    factory: type[sqlite3.Connection] = sqlite3.Connection,
) -> None:
    original_connect = sqlite3.connect

    def connect(database: str | Path, *, uri: bool = False, timeout: float = 5.0) -> sqlite3.Connection:
        if uri and str(database).endswith("?mode=rw"):
            if before_open is not None:
                before_open()
            return original_connect(database, uri=uri, timeout=timeout, factory=factory)
        return original_connect(database, uri=uri, timeout=timeout)

    monkeypatch.setattr(store_retarget.sqlite3, "connect", connect)


@pytest.mark.parametrize(("race", "reason"), [
    ("store-changed", "Store changed while acquiring the write lock"),
    ("old-reappeared", "OLD still exists"),
    ("ask-started", "running or reserved asks"),
], ids=["store-changed", "old-reappeared", "ask-started"])
def test_under_lock_rechecks_refuse_without_writing(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    race: str, reason: str,
) -> None:
    db, old, _ = roots
    after_race: dict[str, bytes] = {}

    def race_after_preflight() -> None:
        if race == "store-changed":
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE streams SET title=? WHERE stream_id='s1'", ("changed " * 2048,))
        elif race == "old-reappeared":
            old.mkdir(parents=True)
        else:
            # Record the raced lease with a writer. Opening ClaimStore first
            # can leave WAL/SHM from its read-only schema probe on Windows.
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute(
                    "INSERT INTO bridge_claims(stream_id,peer_id,owner_id,generation,expires_at,lease_sec,workspace_generation) "
                    "VALUES ('s1','cx','racing-ask',1,unixepoch()+600,600,'test-generation')"
                )
        after_race.update(_state(db))
        assert set(after_race) == {db.name}

    _patch_write_connect(monkeypatch, before_open=race_after_preflight)
    assert main([*_argv(roots), "--apply", "--json"]) != 0
    assert reason in json.loads(capsys.readouterr().out)["error"]
    assert after_race and _state(db) == after_race
    assert not list(db.parent.glob("core.db.retarget-*"))


def test_busy_writer_lock_refuses_without_backup(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str],
) -> None:
    db, _, _ = roots
    with closing(sqlite3.connect(db)) as other:
        # A reserved rollback-mode writer holds the lock without any sidecar.
        assert other.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        other.execute("BEGIN IMMEDIATE")
        assert set(_state(db)) == {db.name}
        _refuses(roots, capsys, "database is locked")


@pytest.mark.parametrize("fault", ["update", "recreate-guard", "commit"])
def test_transaction_failure_rolls_back_data_and_guards(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    db, _, new = roots
    before = db.read_bytes()
    with closing(sqlite3.connect(db)) as conn:
        original_guards = _triggers(conn)

    class FailingConnection(sqlite3.Connection):
        def fail(self) -> None:
            assert self.in_transaction
            row = self.execute("SELECT json_extract(metadata_json,'$.binding') FROM records WHERE record_id='r1'").fetchone()
            assert row[0] == str(new / "session")
            assert "bridge_history_tombstone_final" in _triggers(self)
            raise sqlite3.OperationalError(f"injected {fault} failure")

        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            if (fault == "update" and sql.startswith("UPDATE ext_skills ")) or (
                fault == "recreate-guard" and sql.startswith("CREATE TRIGGER bridge_history_identity_immutable ")
            ):
                self.fail()
            return super().execute(sql, parameters)

        def commit(self) -> None:
            if fault == "commit":
                assert _triggers(self) == original_guards
                self.fail()
            super().commit()

    _patch_write_connect(monkeypatch, factory=FailingConnection)
    assert main([*_argv(roots), "--apply", "--json"]) != 0
    error = json.loads(capsys.readouterr().out)["error"]
    assert "Retarget transaction failed. Verified backup:" in error and f"injected {fault} failure" in error
    (backup,) = db.parent.glob("core.db.retarget-*.bak")
    assert backup.read_bytes() == db.read_bytes() == before
    with closing(sqlite3.connect(db)) as conn:
        assert _triggers(conn) == original_guards


def test_postcommit_verification_failure_reports_committed_changes(
    roots: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_scan(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("injected verification failure")

    db, _, new = roots
    before = db.read_bytes()
    monkeypatch.setattr(store_retarget, "stored_path_counts", fail_scan)
    assert main([*_argv(roots), "--apply", "--json"]) != 0
    (backup,) = db.parent.glob("core.db.retarget-*.bak")
    error = json.loads(capsys.readouterr().out)["error"]
    assert f"Changes committed, but verification failed. Verified backup: {backup}." in error
    assert "injected verification failure" in error
    assert backup.read_bytes() == before != db.read_bytes()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT binding FROM bridge_session_history WHERE session_handle='h1'").fetchone() == (
            str(new / "native"),)
