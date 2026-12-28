"""Task classes on asks and batch rows, profile stats per class, and the outcome hint (peer efficiency, Slice B)."""
from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions import batch
from peerhub.core.peer_kinds import TASK_CLASSES
from tests.communication.helpers import git_worktree


def _fake_cx(monkeypatch):
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        profile=options.get("profile"), env_extra={"FAKE_KIND": kind}))
    return ask_mod


def _prompt_metadata(db: Path) -> list[dict]:
    with closing(sqlite3.connect(db)) as conn:
        return [json.loads(row[0]) for row in conn.execute("SELECT metadata_json FROM records WHERE kind='prompt' ORDER BY position")]


def test_class_is_recorded_and_unknown_class_fails_before_spawn(tmp_path: Path, monkeypatch, capsys) -> None:
    assert TASK_CLASSES == ("vote", "review", "lookup", "plan", "implement", "other")
    ask_mod = _fake_cx(monkeypatch)
    db = tmp_path / "store" / "core.db"
    workspace = git_worktree(tmp_path / "ws")  # a read-only ask needs a Git worktree
    result = ask_mod.ask(db, "cx", "look", workspace=workspace, task_class="review", request_id="c1", stream_id="s1")
    assert result["status"] == "delivered"
    assert _prompt_metadata(db)[0]["task_class"] == "review"
    with pytest.raises(ValueError, match="task class"):
        ask_mod.ask(db, "cx", "look", workspace=tmp_path, task_class="bogus", request_id="c2", stream_id="s2")
    assert len(_prompt_metadata(db)) == 1  # refused before any prompt was stored
    try:
        code = main(["--db", str(db), "ask", "cx", "x", "--class", "bogus", "--json"])
    except SystemExit as exc:
        code = exc.code
    assert code != 0 and "invalid choice" in capsys.readouterr().err
    assert len(_prompt_metadata(db)) == 1


def test_batch_rows_carry_the_class_to_the_ask(tmp_path: Path) -> None:
    manifest = tmp_path / "tasks.json"
    manifest.write_text(json.dumps({"tasks": [{"task_id": "r", "peer": "cx", "prompt": "p", "class": "review"}]}), encoding="utf-8")
    task = batch.load_manifest(manifest, batch_id="b1")[0]
    assert task.task_class == "review"
    argv = batch.default_argv_builder(task, stream="s", request_id="r", db="core.db", query_file=tmp_path / "q.txt")
    assert argv[argv.index("--class") + 1] == "review"
    for bad in ("bogus", None):  # an explicit null is not an omitted class
        manifest.write_text(json.dumps({"tasks": [{"task_id": "r", "peer": "cx", "prompt": "p", "class": bad}]}), encoding="utf-8")
        with pytest.raises(batch.ManifestError, match="class must be one of"):
            batch.load_manifest(manifest, batch_id="b1")


def test_profile_stats_filters_by_task_class(tmp_path: Path, monkeypatch, capsys) -> None:
    ask_mod = _fake_cx(monkeypatch)
    db = tmp_path / "store" / "core.db"
    for rid, task_class in (("v1", "vote"), ("v2", "vote"), ("i1", "implement"), ("n1", None)):
        ask_mod.ask(db, "cx", "go", workspace=tmp_path / "ws", task_class=task_class, request_id=rid, stream_id=f"s-{rid}",
                    profile="cx.standard")
    assert main(["--db", str(db), "profile", "stats", "--json", "--class", "vote"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["class"] == "vote"
    stats = {row["profile"]: row for row in payload["profiles"]}
    assert stats["cx.standard"]["n"] == 2
    assert main(["--db", str(db), "profile", "stats", "--json"]) == 0
    unfiltered = {row["profile"]: row for row in json.loads(capsys.readouterr().out)["profiles"]}
    assert unfiltered["cx.standard"]["n"] == 4
    assert main(["--db", str(db), "profile", "stats", "--class", "implement"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "class: implement"


def test_class_statistics_read_only_the_asks_of_the_class(tmp_path: Path, monkeypatch) -> None:
    """A rare class must not cost a read of the whole ask history (17,000 asks: 8.4 s for 33 of them)."""
    from peerhub.extensions import profile_stats

    ask_mod = _fake_cx(monkeypatch)
    db = str(tmp_path / "store" / "core.db")
    for rid, task_class in (("r1", "review"), ("r2", "implement"), ("r3", None)):
        ask_mod.ask(db, "cx", "go", workspace=tmp_path / "ws", task_class=task_class, request_id=rid, stream_id=f"s-{rid}")
    read: list[str] = []
    real = profile_stats.reply_cause
    monkeypatch.setattr(profile_stats, "reply_cause",
                        lambda row, **kwargs: read.append(json.loads(row["metadata"])["task_class"]) or real(row, **kwargs))
    profile_stats.read_profile_stats(db, tmp_path, [], task_class="review")
    assert read == ["review"]


def test_receipt_and_json_carry_the_outcome_command(monkeypatch, capsys) -> None:
    from peerhub.cli.profile_stats import render_ask_receipt
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions import profile_stats

    assert render_ask_receipt("ask-id", None, {}).endswith("| mark if unusable: peerhub outcome ask-id <rejected|retried>")
    from peerhub.extensions.runtime_contract import reply_evidence

    assert "mark:" not in render_ask_receipt(None, None, {})
    monkeypatch.setattr(ask_module, "ask", lambda db, peer, prompt, **options: {
        "status": "delivered", "response": "ok", "requested_record_id": "ask-id",
        **reply_evidence(terminal=True, answer_loss=False)})
    monkeypatch.setattr(profile_stats, "ask_measurements", lambda db, ask_id: iter([]))
    assert main(["--db", "unused.db", "ask", "cx", "x", "--json"]) == 0
    hint = json.loads(capsys.readouterr().out)["outcome_command"]
    assert hint.startswith("peerhub --db '") and hint.endswith("unused.db' outcome ask-id <rejected|retried>")
    assert render_ask_receipt("ask-id", None, {}, db="C:/my $store/core.db").endswith(
        "| mark if unusable: peerhub --db 'C:/my $store/core.db' outcome ask-id <rejected|retried>")  # no $ expansion
    monkeypatch.setenv("PEERHUB_DB", "env.db")
    assert main(["ask", "cx", "x", "--json"]) == 0  # a store from the environment is the same in the next command
    assert json.loads(capsys.readouterr().out)["outcome_command"] == "peerhub outcome ask-id <rejected|retried>"
