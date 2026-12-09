"""Extra workspace roots for CLI asks track the native launch and the session binding."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget
from tests.communication.adapters.conftest import FAKE


def test_add_dir_needs_existing_dirs_and_writable_cx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)
    workspace = Path(__file__).parent
    lane = workspace.parent
    with pytest.raises(ValueError, match="writable cx"):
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


@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--verbose"], ["--json"]],
                         ids=["default", "compact", "verbose", "json"])
def test_cli_rejects_add_dir_without_writable(flags, capsys, monkeypatch) -> None:
    from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
    from peerhub.cli.app import main
    from peerhub.extensions import ask

    monkeypatch.setattr(ask, "build_ask_target", lambda *a, **kw: pytest.fail("provider launch reached"))
    code = main(["--db", __file__, "ask", "cx", "review this", "-p", "cx.standard", "--class", "review",
                 "--add-dir", str(Path(__file__).parent), *flags])
    output = capsys.readouterr()
    assert code == INVALID_ARGUMENTS_EXIT
    message = "--add-dir needs a writable cx ask"
    if "--json" in flags:
        assert json.loads(output.out)["error"] == {"code": "invalid_arguments", "message": message}
    elif "--quiet" in flags:
        assert "class=invalid_arguments" in output.out and message in output.out
        assert "remove --add-dir" in output.out and not output.err
    else:
        assert message in output.err and "remove --add-dir" in output.err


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
    args = ["--db", str(db), "ask", "review-lane", "review this", "-p", "cx.standard", "--class", "review",
            "--workspace", str(tmp_path), "--json"]
    assert main([*args, "--add-dir", str(tmp_path)]) == INVALID_ARGUMENTS_EXIT
    assert json.loads(capsys.readouterr().out)["error"]["message"] == "--add-dir needs a writable cx ask"
    assert not log.exists()
    assert main(args) == 0
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
