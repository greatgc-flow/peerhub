"""#517: a writable cx ask may name other writable roots; fresh asks pass --add-dir, resumed ones the config."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget
from tests.communication.adapters.conftest import FAKE


def test_add_dir_is_only_for_writable_cx_and_existing_directories(tmp_path: Path) -> None:
    lane = tmp_path / "lane"
    lane.mkdir()
    with pytest.raises(ValueError, match="writable cx"):
        CliRuntimeTarget("cx", tmp_path, add_dirs=[lane])
    with pytest.raises(ValueError, match="writable cx"):
        CliRuntimeTarget("cc", tmp_path, writable=True, add_dirs=[lane])
    with pytest.raises(ValueError, match="not an existing directory"):
        CliRuntimeTarget("cx", tmp_path, writable=True, add_dirs=[tmp_path / "missing"])
    plain, added = CliRuntimeTarget("cx", tmp_path, writable=True), CliRuntimeTarget("cx", tmp_path, writable=True, add_dirs=[lane])
    assert plain.binding() != added.binding()  # a session made with other roots is not reused without them


def test_fresh_and_resumed_asks_carry_the_roots_and_the_record_names_them(tmp_path: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod

    repo, lane = tmp_path / "repo", tmp_path / "lane"
    repo.mkdir()
    lane.mkdir()
    log = tmp_path / "launch.jsonl"
    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        add_dirs=options.get("add_dirs", ()), env_extra={"FAKE_KIND": kind, "FAKE_LAUNCH_LOG": str(log)}))
    db = tmp_path / "store" / "core.db"
    first = ask_mod.ask(db, "cx", "one", workspace=repo, writable=True, add_dirs=[lane], stream_id="lane", request_id="a1")
    second = ask_mod.ask(db, "cx", "two", workspace=repo, writable=True, add_dirs=[lane], stream_id="lane", request_id="a2")
    assert first["status"] == second["status"] == "delivered"
    fresh, resumed = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    root = str(lane.resolve())
    assert fresh[fresh.index("--add-dir") + 1] == root and fresh[-2:] == ["--json", "-"]
    assert "resume" in resumed and f"sandbox_workspace_write.writable_roots={json.dumps([root])}" in resumed
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(db)) as conn:
        metadata = json.loads(conn.execute("SELECT metadata_json FROM records WHERE kind='prompt' LIMIT 1").fetchone()[0])
    assert metadata["add_dirs"] == [root]
    replay = ask_mod.ask(db, "cx", "two", workspace=repo, writable=True, add_dirs=[lane], stream_id="lane", request_id="a2")
    assert replay["requested_record_id"] == second["requested_record_id"]  # a retry with the same roots replays
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2  # ... without launching the provider again
    classed = ask_mod.ask(db, "cx", "three", workspace=repo, writable=True, add_dirs=[lane], task_class="review",
                          stream_id="lane", request_id="a3")
    again = ask_mod.ask(db, "cx", "three", workspace=repo, writable=True, add_dirs=[lane], task_class="review",
                        stream_id="lane", request_id="a3")
    assert again["requested_record_id"] == classed["requested_record_id"]  # the same --class replays too
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3
    with pytest.raises(Exception, match="conflicts"):  # another class is another request
        ask_mod.ask(db, "cx", "three", workspace=repo, writable=True, add_dirs=[lane], task_class="vote",
                    stream_id="lane", request_id="a3")


def test_cli_rejects_add_dir_without_writable(tmp_path: Path, capsys) -> None:
    from peerhub.cli.app import main

    (tmp_path / "lane").mkdir()
    code = main(["--db", str(tmp_path / "core.db"), "ask", "cx", "x", "--add-dir", str(tmp_path / "lane"), "--json"])
    assert code != 0 and "writable cx" in capsys.readouterr().out + capsys.readouterr().err
