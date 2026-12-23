"""Owner policy stops dispatch before storage or launch. Pool freshness is advisory."""
import io
import json
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from peerhub.cli.app import main
from peerhub.extensions import batch, dispatch_policy
from peerhub.extensions.adapters.profiles import DISPATCH_KEY, dispatch_exclusions
from peerhub.extensions.profile_stats import aggregate_profile, ask_measurements
from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, _item, _report


@pytest.fixture
def configs(monkeypatch):
    """Supply the owner files in memory. Packaged profiles are read normally."""
    root = Path.cwd()
    global_file = root / "global" / "models.toml"
    caller_file = root / ".peerhub" / "config" / "models.toml"
    target_file = root / "tests" / ".peerhub" / "config" / "models.toml"
    files = {path: "" for path in (global_file, caller_file, target_file)}
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(global_file.parent))
    original_open = Path.open
    original_is_file = Path.is_file

    def open_file(path, *args, **kwargs):
        if path in files:
            return io.BytesIO(files[path].encode())
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(Path, "is_file", lambda path: path in files or original_is_file(path))
    return files, global_file, caller_file, target_file


def _policy(*kinds):
    return "[dispatch]\nexclude_peers = " + json.dumps(kinds)


def test_exclusions_unite_all_sources(configs):
    files, global_file, caller_file, target_file = configs
    files.update({global_file: _policy("oa", "cc"), caller_file: _policy("cx", "cc"),
                  target_file: _policy("ga", "cc", "cc")})
    assert dispatch_exclusions(target_file.parents[2]) == {
        "oa": [global_file], "cx": [caller_file], "ga": [target_file], "cc": [global_file, caller_file, target_file]}
    assert dispatch_exclusions(Path.cwd())["cc"] == [global_file, caller_file]


@pytest.mark.parametrize("target", ["cc", "claude"])
def test_ask_enforces_exclusions(configs, target, capsys, monkeypatch):
    files, global_file, caller_file, target_file = configs
    for path in files:
        files[path] = _policy("cc")
    db = Path(__file__) / "missing.db"
    spawn = Mock(side_effect=AssertionError("unexpected provider"))
    monkeypatch.setattr("subprocess.Popen", spawn)
    assert main(["--db", str(db), "ask", target, "hello", "-w", str(target_file.parents[2]), "--json"]) == 2
    out = capsys.readouterr()
    assert json.loads(out.out)["error"]["code"] == "dispatch_excluded"
    assert all(str(source) in out.err for source in (global_file, caller_file, target_file))
    assert DISPATCH_KEY in out.err and not db.exists()
    spawn.assert_not_called()


@pytest.mark.parametrize("value", ['dispatch = "cc"', '[dispatch]\nexclude_peers = "cc"',
                                  _policy("cxx"), _policy("cx.standard"), _policy("codex"), _policy(1), '[dispatch'])
@pytest.mark.parametrize("command", ["ask", "batch"])
def test_invalid_policy_blocks_dispatch(configs, monkeypatch, value, command, capsys):
    files, _, caller_file, _ = configs
    files[caller_file] = value
    db = Path(__file__) / "missing.db"
    if command == "ask":
        args = ["ask", "cx", "hello"]
    else:
        task = batch.Task("review", "cx", "hello", None, None, False, 30)
        monkeypatch.setattr(batch, "load_manifest", lambda *a, **kw: [task])
        args = ["batch", "run", "tasks.json", "--max-parallel", "1", "--batch-id", "b"]
    spawn = Mock(side_effect=AssertionError("unexpected provider"))
    monkeypatch.setattr("subprocess.Popen", spawn)
    assert main(["--db", str(db), *args, "--json"]) == 1
    out = capsys.readouterr()
    assert json.loads(out.out)["error"]["code"] == "profile_config_error"
    assert str(caller_file) in out.err and DISPATCH_KEY in out.err
    assert not db.exists()
    spawn.assert_not_called()


def test_mixed_batch_refuses_before_first_launch(configs, monkeypatch, capsys):
    files, _, caller_file, _ = configs
    files[caller_file] = _policy("cc")
    db = Path(__file__) / "missing.db"
    before = aggregate_profile(list(ask_measurements(str(db))))["replies"]
    tasks = [batch.Task(name, peer, "hello", None, None, False, 30)
             for name, peer in [("eligible-first", "cx"), ("excluded-second", "claude")]]
    monkeypatch.setattr(batch, "load_manifest", lambda *a, **kw: tasks)
    workers = Mock(side_effect=AssertionError("batch started"))
    spawn = Mock(side_effect=AssertionError("unexpected provider"))
    monkeypatch.setattr(batch, "run_batch", workers)
    monkeypatch.setattr("subprocess.Popen", spawn)
    assert main(["--db", str(db), "batch", "run", "tasks.json", "--max-parallel", "2",
                 "--batch-id", "mixed", "--json"]) == 2
    out = capsys.readouterr()
    assert json.loads(out.out)["error"]["code"] == "dispatch_excluded"
    assert "excluded-second" in out.err and str(caller_file) in out.err and DISPATCH_KEY in out.err
    workers.assert_not_called()
    spawn.assert_not_called()
    assert not db.exists() and aggregate_profile(list(ask_measurements(str(db))))["replies"] == before


@pytest.mark.parametrize(("sqlite_code", "code"), [
    (sqlite3.SQLITE_BUSY, "storage_busy"), (sqlite3.SQLITE_LOCKED, "storage_busy"),
    (sqlite3.SQLITE_NOTADB, "storage_corrupt"), (sqlite3.SQLITE_CORRUPT, "storage_corrupt"),
])
def test_batch_reports_dispatch_store_failure_before_launch(configs, monkeypatch, capsys, sqlite_code, code):
    from peerhub.cli import ask_cmd

    files, _, caller_file, _ = configs
    files[caller_file] = _policy("cc")
    failure = sqlite3.OperationalError("store read failed")
    failure.sqlite_errorcode = sqlite_code
    connect = Mock(side_effect=failure)
    monkeypatch.setattr(ask_cmd.sqlite3, "connect", connect)
    task = batch.Task("review", "cx", "hello", None, None, False, 30)
    monkeypatch.setattr(batch, "load_manifest", lambda *a, **kw: [task])
    workers = Mock()
    monkeypatch.setattr(batch, "run_batch", workers)
    args = ["--db", __file__, "batch", "run", "tasks.json", "--max-parallel", "1", "--batch-id", "b", "--json"]
    assert main(args) == 4
    out = capsys.readouterr()
    assert json.loads(out.out)["error"] == {"code": code, "message": "task review: store read failed"}
    assert f"peerhub explain {code}" in out.err
    connect.assert_called_once()
    workers.assert_not_called()
    assert main(["explain", code, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["exit_code"] == 4


def test_registered_alias_uses_its_adapter_and_preserves_store(tmp_path, configs, capsys, monkeypatch):
    from peerhub.core.models import Peer
    from peerhub.core.store import CoreStore
    from peerhub.extensions.ask import ask
    from tests.communication.e2e.test_usable_signal import ScriptedCodex

    files, _, caller_file, _ = configs
    files[caller_file] = _policy("oa")
    db = tmp_path / "core.db"
    empty = ScriptedCodex().script_deliver(("started", "a"), ("terminal", {"response": "", "empty_response": True}))
    ask(db, "cx", "earlier", runtime=empty)
    CoreStore(db).register_peer(Peer(peer_id="reviewer", display_name="reviewer", adapter_ref="oa"))
    before = list(ask_measurements(str(db)))
    assert aggregate_profile(before)["replies"]["failed"] == 1
    spawn = Mock(side_effect=AssertionError("unexpected provider"))
    monkeypatch.setattr("subprocess.Popen", spawn)
    assert main(["--db", str(db), "ask", "reviewer", "hello", "-w", str(tmp_path), "--json"]) == 2
    assert "adapter oa" in capsys.readouterr().err
    packet = tmp_path / "packet.txt"
    packet.write_text("hello", encoding="utf-8")
    assert main(["--db", str(db), "batch", "run", "--prompt-file", str(packet), "--to", "cx",
                 "--to", "reviewer:oa.standard", "--max-parallel", "2", "--batch-id", "mixed", "--json"]) == 2
    assert "task oa.standard" in capsys.readouterr().err
    spawn.assert_not_called()
    assert list(ask_measurements(str(db))) == before


def test_explain_dispatch_excluded(capsys):
    assert main(["explain", "dispatch_excluded", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["code"] == "dispatch_excluded" and entry["exit_code"] == 2


def test_direct_ask_refuses_before_building_adapter_or_creating_store(configs, monkeypatch):
    from peerhub.extensions import ask as ask_module

    files, _, caller_file, _ = configs
    files[caller_file] = _policy("cc")
    build = Mock(side_effect=AssertionError("unexpected adapter"))
    monkeypatch.setattr(ask_module, "build_ask_target", build)
    db = Path(__file__) / "missing.db"
    with pytest.raises(dispatch_policy.DispatchExcluded) as refusal:
        ask_module.ask(db, "claude", "review")
    assert str(caller_file) in str(refusal.value) and not db.exists()
    build.assert_not_called()


def test_injected_runtime_of_an_excluded_kind_is_refused_for_an_unregistered_peer(configs):
    """A library caller passing runtime= for an unregistered peer id must not bypass the ban (fail closed)."""
    from peerhub.extensions import ask as ask_module

    files, _, caller_file, _ = configs
    files[caller_file] = _policy("cc")
    runtime = Mock(runtime_kind="cc")
    runtime.deliver.side_effect = AssertionError("unexpected provider")
    db = Path(__file__) / "missing.db"
    with pytest.raises(dispatch_policy.DispatchExcluded, match="adapter cc"):
        ask_module.ask(db, "custom_reviewer", "review diff", runtime=runtime)
    assert not db.exists()


@pytest.mark.parametrize("command", ["ask", "batch"])
def test_stale_pool_warning_allows_launch(configs, monkeypatch, capsys, command):
    from peerhub.extensions import ask as ask_module

    db = Path(__file__).resolve()  # read seams supply the cache and never open this file as a store
    report = _report(_item("cx", "X-7D", .6, span=7*DAY, elapsed=DAY, age=DAY, state="STALE"),
                     _item("cx", "X-5H", .6, span=5*HOUR, elapsed=HOUR),
                     _item("cc", "C-7D", .6, span=7*DAY, elapsed=DAY, age=DAY, state="STALE"))
    monkeypatch.setattr(ask_module, "open_ask_snapshot", lambda path: sqlite3.connect(":memory:"))
    monkeypatch.setattr(dispatch_policy.ReadonlyDiag, "render", lambda self, sections: report)
    if command == "batch":
        tasks = [batch.Task(task_id, "codex", "hello", None, "standard", False, 30) for task_id in ("one", "two")]
        monkeypatch.setattr(batch, "load_manifest", lambda *a, **kw: tasks)
        monkeypatch.setattr("peerhub.core.workspace.Workspace", lambda *args: None)
        monkeypatch.setattr("peerhub.extensions.bridge_ledger.reap_dead_asks", lambda db: None)
        launch = Mock(return_value={"tasks": [{"status": "COMPLETED"} for _ in tasks]})
        monkeypatch.setattr(batch, "run_batch", launch)
        args = ["batch", "run", "tasks.json", "--max-parallel", "2", "--batch-id", "stale"]
    else:
        from peerhub.extensions.runtime_contract import reply_evidence

        launch = Mock(return_value={"status": "delivered", "response": "ok", **reply_evidence(terminal=True, answer_loss=False)})
        monkeypatch.setattr(ask_module, "ask", launch)
        args = ["ask", "codex", "hello", "-p", "standard"]
    assert main(["--db", str(db), *args, "--json"]) == 0
    launch.assert_called_once()
    output = capsys.readouterr()
    warning = output.err if command == "batch" else json.loads(output.out)["stderr"]
    if command == "ask":
        assert output.err == warning + "\n"
    assert len(warning.splitlines()) == 1 and "stale pool reading: quota:cx:X-7D" in warning
    assert "peerhub observation refresh --peers cx" in warning and "X-5H" not in warning and "C-7D" not in warning


@pytest.mark.parametrize(("flags", "printed"), [
    (["--json"], True),
    (["--json", "--quiet"], False),
    (["--json", "--response-out", "reply.txt"], False),
    (["--final-only", "--quiet"], True),
])
def test_query_and_pool_warnings_follow_pre_dispatch_output_rule(flags, printed, monkeypatch, capsys):
    from peerhub.cli import ask_cmd
    from peerhub.extensions.runtime_contract import reply_evidence

    query = Path("oversized.md")
    prompt = "x" * (64 * 1024 + 1)
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: prompt.encode() if path == query else read_bytes(path))
    pool_warning = "Warning: stale pool reading: quota:cx:X-7D."
    monkeypatch.setattr(dispatch_policy, "stale_pool_warning", lambda *args: pool_warning)
    monkeypatch.setattr(ask_cmd, "_write_response", lambda *args: None)
    monkeypatch.setattr("peerhub.cli.app._record_lead_dir", lambda: None)
    seen = []

    def launch(db, peer, text, **kwargs):
        assert text == prompt
        seen.append(capsys.readouterr().err)
        return {"status": "delivered", "certainty": "TERMINAL", "record_id": "p", "requested_record_id": "p", "response": "ok",
                **reply_evidence(terminal=True, answer_loss=False)}

    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: launch)
    assert main(["--db", __file__, "ask", "cx", "-p", "standard", "--query-file", str(query), *flags]) == 0
    warning = f"Warning: inlined query exceeds 64 KB. Consider paths or a diff.\n{pool_warning}"
    assert seen == ([warning + "\n"] if printed else [""])
    captured = capsys.readouterr()
    assert captured.err == ""
    output = json.loads(captured.out)
    if "--json" in flags:
        assert output["stderr"] == warning
    else:
        assert "stderr" not in output
