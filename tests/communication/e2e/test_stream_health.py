"""Stream health (#522) and the HEAVY guard before dispatch (sync design P1)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli import app
from peerhub.cli.app import main
from peerhub.core.models import Peer, Stream
from peerhub.extensions import bridge_claims, bridge_schema, stream_health, workspace_changes
from peerhub.extensions.ask import ask
from peerhub.extensions.stream_health import StreamHeavyError, workspace_head
from tests.communication.diag.test_diag_running import add
from tests.communication.e2e.test_ask_metrics import ScriptedCodex
from tests.communication.harness.core import CoreHarness

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    (root / ".peerhub" / "config").mkdir(parents=True)
    _budget(root, 2)
    return root


def _budget(root: Path, turns: int) -> None:
    (root / ".peerhub" / "config" / "models.toml").write_text(f"[stream_budget]\nresumed_turns = {turns}\n", encoding="utf-8")


def _turn(runtime: ScriptedCodex, name: str) -> None:
    runtime.script_deliver(("started", name), ("terminal", {"response": "ok", "vendor_session": {"id": "native-1"}}))


@pytest.mark.parametrize("discovery_error", [False, True])
def test_workspace_head_skips_git_when_no_repository_is_visible(monkeypatch, discovery_error):
    def git_marker_exists(path):
        assert path.name == ".git"
        if discovery_error:
            raise PermissionError("repository marker unreadable")
        return False

    def unexpected_subprocess(*args, **kwargs):
        pytest.fail("spawned Git outside a known worktree")

    monkeypatch.setattr(Path, "exists", git_marker_exists)
    monkeypatch.setattr(subprocess, "Popen", unexpected_subprocess)
    assert workspace_head(Path.cwd()) is None


def test_abandon_preview_shows_commits_and_working_tree_changes(repo: Path, tmp_path: Path, capsys):
    def change_workspace():
        (repo / "a.txt").write_text("committed\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "work")
        (repo / "pending.txt").write_text("pending\n", encoding="utf-8")

    db = tmp_path / "store" / "core.db"
    runtime = ScriptedCodex()
    runtime.script_deliver(("started", "turn"), ("call", change_workspace), ("timeout", 1, True))
    first = ask(db, "worker", "question", runtime=runtime, stream_id="work", workspace=repo)
    assert main(["--db", str(db), "monitor", "abandon", "--stream", "work", "--ask", first["record_id"], "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["recorded_head_source"] == "at_request" and preview["recorded_head"] != preview["current_head"]
    assert preview["committed_files_since_recorded_head"] == ["a.txt"]
    assert "pending.txt" in preview["working_tree_files"]


def _health(db: Path, repo: Path, stream: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.chdir(repo.parent)  # another directory: the budget and the HEAD come from the ask's workspace
    assert main(["--db", str(db), "diag", "health", "--stream", stream, "--json"]) == 0
    return json.loads(capsys.readouterr().out)["health"]


def test_health_verdicts_from_turns_taint_and_head_drift(repo: Path, tmp_path: Path, capsys, monkeypatch) -> None:
    db = tmp_path / "store" / "core.db"
    runtime = ScriptedCodex()
    options = dict(db_path=db, peer_id="cx", stream_id="work", workspace=repo, runtime=runtime)
    _turn(runtime, "first")
    ask(prompt="first", **options)
    health = _health(db, repo, "work", capsys, monkeypatch)
    assert health["verdict"] == "OK" and health["action"] == "resume" and health["reasons"] == []
    facts = health["facts"]
    assert facts["peer_id"] == "cx" and facts["resumed_turns"] == 0 and facts["turn_budget"] == 2
    assert facts["head_at_last_turn"] == facts["head_now"] and len(facts["head_now"]) == 40
    assert facts["context_tokens"] is None  # cx reports no per-call context

    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "moved")
    health = _health(db, repo, "work", capsys, monkeypatch)
    assert health["verdict"] == "DRIFTED" and health["action"] == "delta" and health["reasons"] == ["head_moved"]

    runtime.script_deliver(("call", lambda: _git(repo, "commit", "-q", "--allow-empty", "-m", "by the lane")),
                           ("started", "second"), ("terminal", {"response": "ok", "vendor_session": {"id": "native-1"}}))
    ask(prompt="second", **options)
    health = _health(db, repo, "work", capsys, monkeypatch)
    assert health["verdict"] == "OK"  # the HEAD is taken after the turn: a lane's own commit is not drift
    _turn(runtime, "third")
    ask(prompt="third", allow_heavy=True, **options)
    health = _health(db, repo, "work", capsys, monkeypatch)
    assert health["facts"]["resumed_turns"] == 2
    assert health["verdict"] == "HEAVY" and health["action"] == "handoff+fresh"
    assert health["facts"]["head_at_last_turn"] == health["facts"]["head_now"]  # the last turn saw the new HEAD

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_session_history SET state='LOST' WHERE stream_id='work'")
    health = _health(db, repo, "work", capsys, monkeypatch)
    assert health["verdict"] == "TAINTED" and set(health["reasons"]) == {"tainted", "turn_budget"}
    assert health["action"] == "handoff+fresh"  # the strongest action any reason needs

    monkeypatch.chdir(repo)
    assert main(["--db", str(db), "diag", "health", "--stream", "work"]) == 0
    assert "health: TAINTED (tainted; resumed 2/2) -> handoff+fresh" in capsys.readouterr().out


def test_health_is_unknown_without_a_session(repo: Path, tmp_path: Path, capsys, monkeypatch) -> None:
    from peerhub.core.store import CoreStore
    from peerhub.core.models import Peer, Stream

    db = tmp_path / "store" / "core.db"
    db.parent.mkdir()
    store = CoreStore(db)
    store.register_peer(Peer(peer_id="user"))
    store.register_peer(Peer(peer_id="cx", adapter_ref="cx"))
    store.create_stream(Stream(stream_id="empty", members=["user", "cx"]))
    health = _health(db, repo, "empty", capsys, monkeypatch)
    assert health == {"verdict": "UNKNOWN", "reasons": ["no_session"], "action": "-", "facts": health["facts"]}


def test_heavy_session_resume_is_refused_before_spawn_unless_overridden(repo: Path, tmp_path: Path, capsys,
                                                                        monkeypatch) -> None:
    _budget(repo, 1)
    db = tmp_path / "store" / "core.db"
    runtime = ScriptedCodex()
    calls: list[str] = []
    options = dict(db_path=db, peer_id="cx", stream_id="work", workspace=repo, runtime=runtime)
    for name in ("first", "second"):
        runtime.script_deliver(("call", lambda: calls.append("invoked")), ("started", name),
                               ("terminal", {"response": "ok", "vendor_session": {"id": "native-1"}}))
        last = ask(prompt=name, **options)
    assert calls == ["invoked", "invoked"]  # the first turn is fresh; the second resumes once (1/1)
    assert last["stream_budget"] == {"resumed_turns": 1, "turn_budget": 1}  # told one turn ahead
    with pytest.raises(StreamHeavyError, match="--allow-heavy"):
        ask(prompt="third", **options)
    assert calls == ["invoked", "invoked"]  # refused before any provider call
    runtime.script_deliver(("call", lambda: calls.append("invoked")), ("started", "third"), ("terminal", {"response": "ok"}))
    assert ask(prompt="third", allow_heavy=True, **options)["session"]["mode"] == "resumed"
    with closing(sqlite3.connect(db)) as conn:
        metadata = [json.loads(row[0]) for row in conn.execute("SELECT metadata_json FROM records WHERE kind='prompt'")]
    assert [m.get("allow_heavy") for m in metadata] == [None, None, True]  # the override is recorded
    runtime.script_deliver(("started", "fourth"), ("terminal", {"response": "ok"}))
    assert ask(prompt="fourth", fresh=True, **options)["session"]["mode"] == "fresh"  # a fresh ask is never refused


def test_cli_reports_stream_heavy_with_the_renewal_path(monkeypatch, capsys) -> None:
    from peerhub.extensions import ask as ask_module

    def refuse(db, peer, prompt, **options):
        assert options["allow_heavy"] is False
        raise StreamHeavyError("session s1 has 12/12 resumed turns")

    monkeypatch.setattr(ask_module, "ask", refuse)
    assert main(["--db", "unused.db", "ask", "cx", "x", "--stream", "work", "--verbose"]) == 2
    err = capsys.readouterr().err
    assert "[stream_heavy]" in err and "peerhub explain stream_heavy" in err
    assert main(["explain", "stream_heavy"]) == 0
    explained = capsys.readouterr().out
    assert "--fresh" in explained and "--allow-heavy" in explained


@pytest.fixture
def touches_db(tmp_path: Path) -> Path:
    harness = CoreHarness(tmp_path / "store")
    for peer in ("user", "cx", "cc"):
        harness.store.register_peer(Peer(peer_id=peer))
    for stream in ("work", "decoy", "another"):
        harness.store.create_stream(Stream(stream_id=stream, members=["user", "cx", "cc"]))
    with closing(sqlite3.connect(harness.db_path)) as conn, conn:
        for statement in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
            conn.execute(statement)
        conn.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]
    return harness.db_path


def test_touches_reports_dirty_paths_for_active_delivery(
    repo: Path, touches_db: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane = repo.parent / "lane"
    _git(repo, "worktree", "add", "--detach", str(lane))
    (lane / "clean.txt").touch()
    _git(lane, "add", "clean.txt")
    _git(lane, "commit", "-qm", "clean path")
    (lane / "sub").mkdir()
    _git(lane, "mv", "a.txt", "sub/renamed.txt")
    (lane / "café.txt").touch()
    (repo / "decoy.txt").touch()
    expires = time.time() + 3600
    for n, stream in enumerate(("decoy", "another", "work"), 1):
        add(touches_db, n, stream=stream, claim_expires=expires,
            metadata={"ask_workspace": str(lane if stream == "work" else repo)})
    selection_reads: list[sqlite3.Connection] = []
    running_delivery_rows = stream_health.running_delivery_rows
    working_tree_paths = stream_health.working_tree_paths

    def read_deliveries(conn: sqlite3.Connection, **kwargs):
        selection_reads.append(conn)
        return running_delivery_rows(conn, **kwargs)

    def sample_worktree(path: Path) -> set[str] | None:
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            selection_reads[-1].execute("SELECT 1")
        return working_tree_paths(path)

    monkeypatch.setattr(stream_health, "running_delivery_rows", read_deliveries)
    monkeypatch.setattr(stream_health, "working_tree_paths", sample_worktree)
    monkeypatch.chdir(repo)
    command = ["--db", str(touches_db), "diag", "health", "--stream", "work"]
    options = ["--touches", " café.txt, sub\\renamed.txt, clean.txt ",
               "--touches", "a.txt,café.txt,decoy.txt,CAFÉ.txt"]
    assert main([*command, *options, "--json"]) == 0
    health = json.loads(capsys.readouterr().out)["health"]
    assert health["verdict"] == "UNKNOWN" and health["reasons"] == ["no_session"]
    assert health["overlap"] == {
        "status": "observed", "delivery_id": "d3",
        "requested": ["café.txt", "sub/renamed.txt", "clean.txt", "a.txt", "decoy.txt", "CAFÉ.txt"],
        "dirty": ["café.txt", "sub/renamed.txt", "a.txt"], "reason": None,
    }
    assert main([*command, *options]) == 0
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("dirty overlap:")] == [
        "dirty overlap: café.txt, sub/renamed.txt, a.txt",
    ]

    def unexpected_git(*args: object, **kwargs: object) -> None:
        pytest.fail("spawned Git without --touches")

    monkeypatch.setattr(subprocess, "Popen", unexpected_git)
    assert main([*command, "--json"]) == 0
    assert "overlap" not in json.loads(capsys.readouterr().out)["health"]


@pytest.mark.parametrize(("case", "reason", "delivery_id"), [
    ("clean", None, "d1"),
    ("expired", "no_active_delivery", None),
    ("other_generation", "no_active_delivery", None),
    ("not_started", "no_active_delivery", None),
    ("ambiguous", "ambiguous_delivery", None),
    ("selected_peer", None, "d1"),
    ("legacy", None, "d1"),
    ("missing_workspace", "workspace_unavailable", "d1"),
    ("inaccessible_workspace", "workspace_unavailable", "d1"),
    ("remote_workspace", "workspace_unavailable", "d1"),
    ("failed_git", "status_unavailable", "d1"),
    ("failed_read", "status_unavailable", None),
    ("dead", "no_active_delivery", None),
    ("terminal", "no_active_delivery", None),
])
def test_touches_unknown_is_distinct_from_clean(
    case: str, reason: str | None, delivery_id: str | None, repo: Path, touches_db: Path,
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    expires = time.time() + (-1 if case == "expired" else 3600)
    workspace = "//server/share/worktree" if case == "remote_workspace" else str(repo)
    evidence = [("processes_dead", "STARTED", "{}")] if case == "dead" else None
    add(touches_db, 1, stream="work", claim_expires=expires,
        certainty={"terminal": "TERMINAL", "not_started": "NOT_STARTED"}.get(case, "STARTED"),
        workspace_generation="old" if case in ("other_generation", "legacy") else None,
        metadata={} if case == "missing_workspace" else {"ask_workspace": workspace},
        evidence_rows=evidence)
    if case == "legacy":
        (touches_db.parent / "workspace.generation").unlink()
    if case in ("ambiguous", "selected_peer"):
        add(touches_db, 2, stream="work", peer="cc", claim_expires=expires, with_record=False)
    if case == "inaccessible_workspace":
        scandir = os.scandir

        def deny_access(path):
            if path == repo:
                raise PermissionError("workspace is unreadable")
            return scandir(path)

        monkeypatch.setattr(os, "scandir", deny_access)
    if case == "failed_git":
        def fail_git(*args: object, **kwargs: object) -> bytes | None:
            return None

        monkeypatch.setattr(workspace_changes, "_git", fail_git)
    if case == "failed_read":
        def fail_read(*args: object, **kwargs: object) -> None:
            raise sqlite3.OperationalError("cannot read active deliveries")

        monkeypatch.setattr(stream_health, "running_delivery_rows", fail_read)
    command = ["--db", str(touches_db), "diag", "health", "--stream", "work"]
    if case == "selected_peer":
        command += ["--peer", "cx"]
    assert main([*command, "--json"]) == 0
    baseline = json.loads(capsys.readouterr().out)["health"]
    options = ["--touches", "a.txt"]
    assert main([*command, *options, "--json"]) == 0
    health = json.loads(capsys.readouterr().out)["health"]
    overlap = health.pop("overlap")
    assert health == baseline
    assert overlap == {
        "status": "unavailable" if reason else "observed", "delivery_id": delivery_id,
        "requested": ["a.txt"], "dirty": None if reason else [], "reason": reason,
    }
    assert main([*command, *options]) == 0
    expected = f"unknown ({reason})" if reason else "none"
    assert capsys.readouterr().out.splitlines().count(f"dirty overlap: {expected}") == 1


@pytest.mark.parametrize("path", [
    "", "a.txt,,b.txt", "a.txt, ", "/a.txt", "\\a.txt", "C:a.txt", "C:/a.txt",
    "sub/../a.txt", "a/./b.txt", "a//b.txt", "a.txt\x1f", "a\x7f.txt", "*.txt", "a?.txt", "a[bc].txt", None,
])
def test_touches_rejects_invalid_paths_before_store_read(
    path: str | None, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_io(*args: object, **kwargs: object) -> None:
        pytest.fail("touched the store or spawned Git for invalid arguments")

    monkeypatch.setattr(app, "select_store", unexpected_io)
    monkeypatch.setattr(subprocess, "Popen", unexpected_io)
    options = ["--touches", "a.txt"] if path is None else ["--stream", "work", f"--touches={path}"]
    with pytest.raises(SystemExit) as raised:
        main(["--db", "unused.db", "diag", "health", *options])
    assert raised.value.code == 2
    detail = "--touches requires --stream" if path is None else "--touches requires literal relative file paths"
    assert detail in capsys.readouterr().err
