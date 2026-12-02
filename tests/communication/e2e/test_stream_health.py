"""Stream health (#522) and the HEAVY guard before dispatch (sync design P1)."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions.ask import ask
from peerhub.extensions.stream_health import StreamHeavyError, workspace_head
from tests.communication.e2e.test_ask_metrics import ScriptedCodex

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
    assert main(["--db", "unused.db", "ask", "cx", "x", "--stream", "work"]) == 2
    err = capsys.readouterr().err
    assert "[stream_heavy]" in err and "peerhub explain stream_heavy" in err
    assert main(["explain", "stream_heavy"]) == 0
    explained = capsys.readouterr().out
    assert "--fresh" in explained and "--allow-heavy" in explained
