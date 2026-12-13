"""Extra workspace roots for CLI asks track the native launch and the session binding."""
from __future__ import annotations

import json
import tomllib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget
from tests.communication.adapters.conftest import FAKE
from tests.communication.helpers import git_worktree

CX_READ_ONLY_ADD_DIR_ERROR = (
    "Codex --add-dir grants writable roots. For read-only cx, remove --add-dir and use --workspace DIR "
    "with all review inputs in that workspace. For multiple roots, use a read-only cc or ag ask."
)


def test_add_dir_needs_existing_dirs_and_writable_cx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)
    workspace = Path(__file__).parent
    lane = workspace.parent
    with pytest.raises(ValueError, match="remove --add-dir and use --workspace DIR"):
        CliRuntimeTarget("cx", workspace, add_dirs=[lane])
    with pytest.raises(ValueError, match="not an existing directory"):
        CliRuntimeTarget("cx", workspace, writable=True, add_dirs=[Path(__file__)])
    for kind in ("cc", "cx", "ag"):
        writable = kind == "cx"
        plain = CliRuntimeTarget(kind, workspace, writable=writable)
        added = CliRuntimeTarget(kind, workspace, writable=writable, add_dirs=[lane, lane])
        assert added.add_dirs == (str(lane.resolve()),) and added.binding() != plain.binding()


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
    prefix = "sandbox_workspace_write.writable_roots="
    [resumed_roots] = [tomllib.loads("v=" + arg.removeprefix(prefix))["v"] for arg in resumed if arg.startswith(prefix)]
    assert "resume" in resumed and resumed_roots[0] == root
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


@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--verbose"], ["--json"], ["--dry-run", "--json"]],
                         ids=["default", "compact", "verbose", "json", "dry-run"])
def test_cli_rejects_add_dir_without_writable(flags, capsys, monkeypatch) -> None:
    from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
    from peerhub.cli import ask_cmd
    from peerhub.cli.app import main

    db = Path(__file__).with_name("s2-uninitialized.db")
    assert not db.exists()
    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda *_: pytest.fail("ask dispatch reached"))
    code = main(["--db", str(db), "ask", "cx", "review this", "-p", "cx.standard", "--class", "review",
                 "--add-dir", str(Path(__file__).parent), *flags])
    assert not db.exists()
    output = capsys.readouterr()
    assert code == INVALID_ARGUMENTS_EXIT
    message = CX_READ_ONLY_ADD_DIR_ERROR
    if "--json" in flags:
        assert json.loads(output.out)["error"] == {"code": "invalid_arguments", "message": message}
    elif "--quiet" in flags:
        assert "class=invalid_arguments" in output.out and message in output.out
        assert not output.err
    else:
        assert message in output.err


@pytest.mark.parametrize("profile", [["-p", "cx.standard"], []], ids=["qualified-profile", "no-profile"])
def test_locked_cx_alias_with_extra_root_stops_before_dispatch(profile, monkeypatch, capsys) -> None:
    from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
    from peerhub.cli import ask_cmd
    from peerhub.cli.app import main

    db = Path(__file__).with_name("s2-locked.db").resolve()
    path_is_file = Path.is_file
    connect = sqlite3.connect
    memory_uri = "file:s2-locked-alias?mode=memory&cache=shared"
    reads: list[str] = []

    def open_selected_store(path, *args, **kwargs):
        if path == db.as_uri() + "?mode=ro":
            reads.append(path)
            return connect(memory_uri, uri=True)
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", lambda path: path == db or path_is_file(path))
    monkeypatch.setattr(ask_cmd.sqlite3, "connect", open_selected_store)
    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda *_: pytest.fail("locked alias reached ask dispatch"))
    with closing(connect(memory_uri, uri=True, isolation_level=None)) as registry:
        registry.execute("CREATE TABLE peers(peer_id TEXT PRIMARY KEY, adapter_ref TEXT)")
        registry.execute("INSERT INTO peers VALUES ('review-lane', 'cx')")
        assert ask_cmd.resolve_peer_kind(str(db), "review-lane", require_read=True) == "cx"
        reads.clear()
        registry.execute("BEGIN EXCLUSIVE")
        code = main(["--db", str(db), "ask", "review-lane", "review this", *profile, "--class", "review",
                     "--add-dir", str(db.parent), "--json"])
    error = json.loads(capsys.readouterr().out)["error"]
    if profile:
        assert code == INVALID_ARGUMENTS_EXIT
        assert error == {"code": "invalid_arguments", "message": CX_READ_ONLY_ADD_DIR_ERROR}
        assert len(reads) == 1
    else:
        assert code != 0 and "locked" in error["message"]


def test_cx_alias_add_dir_denial_and_no_extra_root_control(tmp_path: Path, capsys, monkeypatch) -> None:
    from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
    from peerhub.cli.app import main
    from peerhub.core.models import Peer
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask

    db, log = tmp_path / "core.db", tmp_path / "launch.jsonl"
    CoreStore(db).register_peer(Peer(peer_id="review-lane", adapter_ref="cx"))
    monkeypatch.setattr(ask, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120,
        env_extra={"FAKE_KIND": kind, "FAKE_LAUNCH_LOG": str(log)}))
    workspace = git_worktree(tmp_path / "ws")  # a read-only ask needs an unchanging Git worktree
    args = ["--db", str(db), "ask", "review-lane", "review this", "-p", "cx.standard", "--class", "review",
            "--workspace", str(workspace), "--json"]
    assert main([*args, "--add-dir", str(tmp_path)]) == INVALID_ARGUMENTS_EXIT
    assert json.loads(capsys.readouterr().out)["error"]["message"] == CX_READ_ONLY_ADD_DIR_ERROR
    assert not log.exists()
    assert main(args) == 0
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


def test_cx_review_warns_on_unreadable_venv_base_but_continues(tmp_path: Path, capsys, monkeypatch) -> None:
    from peerhub.core.models import Peer
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask
    from peerhub.cli.app import main

    db = tmp_path / "core.db"
    CoreStore(db).register_peer(Peer(peer_id="review-lane", adapter_ref="cx"))
    workspace = git_worktree(tmp_path / "ws")
    base = tmp_path / "private-python"
    venv = workspace / ".venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")
    log = tmp_path / "launch.jsonl"
    monkeypatch.setattr("peerhub.cli.ask_cmd.resolve_peer_kind", lambda *a, **k: "cx")
    monkeypatch.setattr(ask, "build_ask_target", lambda kind, root, **options: CliRuntimeTarget(
        kind, root, command=[sys.executable, FAKE], timeout_s=120,
        env_extra={"FAKE_KIND": kind, "FAKE_LAUNCH_LOG": str(log)}))

    assert main(["--db", str(db), "ask", "review-lane", "review this", "--class", "review",
                 "--workspace", str(workspace), "--json"]) == 0
    from peerhub.extensions.venv_base import base_interpreter_issue
    assert base_interpreter_issue(workspace) == {"class": "venv_base_unreadable", "path": str(base)}
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
