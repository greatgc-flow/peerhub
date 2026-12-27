"""#515: Git change evidence for a writable ask."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import zlib
from contextlib import ExitStack, closing, nullcontext
from pathlib import Path, PurePath
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

from peerhub import _model_config
from peerhub.extensions import workspace_changes
from peerhub.extensions.adapters import ag_transport
from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
from tests.communication.adapters.conftest import FAKE
from tests.communication.helpers import READ_ONLY_HOST

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")
REAL_AG_DETECT = ag_transport._detect_ag_transport
REAL_SETTINGS_VERSION = CliRuntimeTarget._settings_cli_version


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture(autouse=True)
def _idle_host(monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "probe_timeout_factor", lambda: 1.0)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "kept.txt").write_text("kept\n", encoding="utf-8")
    (root / "edited.txt").write_text("before\n", encoding="utf-8")
    (root / "removed.txt").write_text("gone soon\n", encoding="utf-8")
    (root / "dirty.txt").write_text("committed\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    (root / "dirty.txt").write_text("dirty before the ask\n", encoding="utf-8")
    return root


def test_changes_cover_added_modified_deleted_and_further_edits_of_dirty_files(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    (repo / "edited.txt").write_text("after\n", encoding="utf-8")
    (repo / "removed.txt").unlink()
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    (repo / "dirty.txt").write_text("edited again by the peer\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["status"] == "observed" and result["head_changed"] is False and result["partial"] is False
    assert {item["path"]: item["change"] for item in result["files"]} == {
        "dirty.txt": "modified", "edited.txt": "modified", "new.txt": "added", "removed.txt": "deleted"}
    assert workspace_changes.summary(result) == "changed: 4 files (dirty.txt, edited.txt, new.txt, removed.txt)"


def test_preexisting_dirty_state_alone_is_not_a_change(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert (result["count"], result["files"]) == (0, [])
    assert workspace_changes.summary(result) == "changed: no files"


def test_restore_and_commit_are_reported(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    _git(repo, "checkout", "-q", "--", "dirty.txt")
    (repo / "kept.txt").write_text("committed by the peer\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "peer commit")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "dirty.txt", "change": "restored"}]
    assert result["head_changed"] is True and workspace_changes.summary(result).endswith("; HEAD moved")


def test_progress_counts_commits_and_tracked_staged_and_unstaged_changes(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    assert before is not None
    (repo / "kept.txt").write_text("committed by the peer\n", encoding="utf-8")
    _git(repo, "commit", "-qm", "peer commit", "--", "kept.txt")
    (repo / "new.txt").write_text("staged\n", encoding="utf-8")
    _git(repo, "add", "new.txt")
    (repo / "scratch.txt").write_text("untracked\n", encoding="utf-8")
    stat = {"files": 2, "insertions": 2, "deletions": 1, "binary_files": 0}
    assert workspace_changes.working_tree_diff_stat(str(repo)) == stat
    assert workspace_changes.inspect_progress(str(repo), before["head"]) == {
        "commits_since_request": 1, "working_tree_diff_stat": stat,
    }
    assert workspace_changes.inspect_progress(str(repo), "a" * 40) == {
        "commits_since_request": None, "working_tree_diff_stat": stat,
    }


def test_scope_is_the_workspace_subtree(repo: Path) -> None:
    lane = repo / "lane"
    lane.mkdir()
    before = workspace_changes.snapshot(lane)
    (repo / "outside.txt").write_text("another writer\n", encoding="utf-8")
    (lane / "inside.txt").write_text("this lane\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(lane))
    assert [item["path"] for item in result["files"]] == ["lane/inside.txt"]


def test_outside_a_git_work_tree_the_evidence_is_unavailable(tmp_path: Path) -> None:
    assert workspace_changes.snapshot(tmp_path) is None
    assert workspace_changes.changes(None, None) == {"status": "unavailable"}
    assert workspace_changes.summary({"status": "unavailable"}) is None


def test_writable_ask_reports_the_files_its_peer_changed(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    def target(kind, workspace, **options):
        return CliRuntimeTarget(kind, workspace, command=[sys.executable, FAKE], timeout_s=120,
                                writable=options.get("writable", False),
                                env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(Path(workspace) / "edited.txt")})

    monkeypatch.setattr(ask_mod, "CliRuntimeTarget", target)
    db = repo.parent / "store" / "core.db"
    written = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w1")
    assert written["status"] == "delivered", {k: written.get(k) for k in ("detail", "reason", "error", "message")}
    assert written["workspace_changes"]["files"] == [{"path": "edited.txt", "change": "modified"}]
    assert workspace_changes.working_tree_paths(repo) == {"dirty.txt", "edited.txt"}
    with closing(sqlite3.connect(db)) as conn:
        raw, = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='workspace_comparison_v1'",
                            (written["delivery_id"],)).fetchone()
        saved = json.loads(raw)
        assert saved["invocation_no"] == 1 and saved["before_at_s"] <= saved["after_at_s"]
        assert saved["comparison_complete"] is True and saved["changed_count"] == 1
        assert saved["paths"] == ["edited.txt"] and saved["paths_omitted"] == 0
        assert str(repo) not in raw


@pytest.mark.parametrize("peer", ["ag", "cc", "cx"])
@pytest.mark.parametrize("write", [False, True])
@pytest.mark.parametrize("store_in_checkout", [False, True])
@READ_ONLY_HOST
def test_read_only_ask_checks_workspace_and_replays_disposition(repo: Path, monkeypatch, peer: str, write: bool,
                                                                store_in_checkout: bool) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget, ag
    from tests.communication.adapters.conftest import FAKE

    env = {"FAKE_KIND": peer}
    if write:
        env["FAKE_WRITE"] = str(repo / "new.txt")

    def target(kind, workspace, **options):
        assert not options.get("writable", False)
        return CliRuntimeTarget(kind, workspace, command=[sys.executable, FAKE], timeout_s=120, env_extra=env)

    monkeypatch.setattr(ask_mod, "CliRuntimeTarget", target)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    db = (repo / ".peerhub" if store_in_checkout else repo.parent / "store") / "core.db"
    options = dict(workspace=repo, request_id="r1")
    if store_in_checkout:  # #1052: refused up front; a real store defeats the read-only comparison
        from peerhub.extensions.runtime_contract import ReadOnlyWorkspaceStoreError
        with pytest.raises(ReadOnlyWorkspaceStoreError):
            ask_mod.ask(db, peer, "look", **options)
        assert not db.parent.exists()
        return
    result = ask_mod.ask(db, peer, "look", **options)
    evidence = result["workspace_changes"]
    assert evidence["status"] == "observed"
    assert evidence["files"] == ([{"path": "new.txt", "change": "added"}] if write else [])
    assert result["status"] == ("workspace_changed" if write else "delivered")
    if write:
        assert result["response"] is None and result["error"]["code"] == "workspace_changed"
        assert "new.txt" in result["error"]["message"] and (repo / "new.txt").exists()

    (repo / "later.txt").touch()
    replay = ask_mod.ask(db, peer, "look", **options)
    assert replay["delivery_id"] == result["delivery_id"]
    assert replay["status"] == ("workspace_changed" if write else "recovered_terminal")
    assert replay["workspace_changes"] == evidence and replay["error"] == result["error"]


@READ_ONLY_HOST
def test_read_only_ask_checks_non_git_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from tests.communication.adapters.conftest import FAKE

    workspace = tmp_path / "workspace"
    added = tmp_path / "input"
    workspace.mkdir()
    added.mkdir()
    db = tmp_path / "store" / "core.db"
    env = {"FAKE_KIND": "cx"}

    def target(kind, workspace, **options):
        return CliRuntimeTarget(kind, workspace, command=[sys.executable, FAKE], timeout_s=120,
                                add_dirs=options["add_dirs"], env_extra=env)

    monkeypatch.setattr(ask_mod, "CliRuntimeTarget", target)
    clean = ask_mod.ask(db, "cx", "look", workspace=workspace, add_dirs=(added,), request_id="clean")
    assert clean["status"] == "delivered", clean
    assert clean["workspace_changes"]["files"] == []

    env["FAKE_WRITE"] = str(added / "new.txt")
    changed = ask_mod.ask(db, "cx", "look", workspace=workspace, add_dirs=(added,), request_id="changed")
    assert (changed["status"], changed["response"]) == ("workspace_changed", None)
    assert changed["workspace_changes"]["files"] == [{"path": "../add-dir-1/new.txt", "change": "added"}]


@pytest.mark.parametrize(("evidence", "reason"), [
    ({"status": "observed", "count": 0, "partial": False}, None),
    ({"status": "observed", "count": 0, "head_changed": True}, "workspace_changed"),
    ({"status": "observed", "count": 1, "partial": True}, "workspace_changed"),
    ({"status": "observed", "count": 0, "partial": True}, "workspace_check_unavailable"),
    ({"status": "unavailable", "reason": "interrupted_or_unproven"}, "workspace_check_unavailable"),
    ({"status": "unavailable", "reason": "outside_git_worktree"}, "workspace_check_unavailable"),
])
def test_read_only_terminal_workspace_policy(evidence, reason) -> None:
    from peerhub.extensions.ask import _check_read_only_terminal

    terminal = {"response": "answer", "partial_response": "fragment", "reply_complete": True}
    result = _check_read_only_terminal(terminal, evidence)
    assert result["workspace_changes"] == evidence
    assert result.get("reason") == reason
    if reason:
        assert result["error"]["code"] == reason
        assert result["response"] is None and result["reply_complete"] is False
        assert "partial_response" not in result
    else:
        assert result["response"] == "answer" and result["reply_complete"] is True


@pytest.mark.parametrize("temp_root", ["added", "metadata"])
def test_read_only_temp_paths_refuse_monitored_root(monkeypatch, temp_root) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import cli_runtime
    from peerhub.extensions.runtime_contract import PrespawnError

    workspace = Path(__file__).resolve().parent
    added = workspace.parent / "adapters"
    tree = workspace_changes.Worktree.discover(added)
    assert tree is not None
    parent = added if temp_root == "added" else tree.git_dir
    target = cli_runtime.CliRuntimeTarget("cc", workspace, add_dirs=[added], command=["fake-claude"])
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", lambda _: {"entries": {}, "partial": False})
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(parent))

    def unexpected_temp_call(*args, **kwargs):
        pytest.fail("monitored temp parent was probed or used for an allocation")

    monkeypatch.setattr(cli_runtime.tempfile, "gettempdir", unexpected_temp_call)
    monkeypatch.setattr(cli_runtime.tempfile, "mkdtemp", unexpected_temp_call)
    collector = ask_mod._WorkspaceEvidence(SimpleNamespace(claims=SimpleNamespace(db_path="core.db")), None, target, writable=False)
    collector.begin("delivery", 1)
    argv = ["fake-claude", "-p", "-"]
    with ExitStack() as invocation:
        with pytest.raises(PrespawnError, match="inside a monitored workspace path"):
            target._read_only_check_env(invocation, target._env)
        assert target._attach_schema(invocation, argv[:1], argv) == (argv, False)
    assert target.evidence[-1]["event"] == "structured_verdict_skipped"


def test_read_only_workspace_baseline_survives_another_invocation(monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod

    old = {"head": None, "entries": {}, "partial": False}
    new = {"head": None, "entries": {"ignored.txt": ("?", "added", False)}, "partial": False}
    samples = iter((old, new))
    tree = SimpleNamespace(paths=(), baseline_snapshot=lambda: next(samples), snapshot=lambda: next(samples))
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "discover", lambda _: tree)
    target = SimpleNamespace(workspace=".", add_dirs=(), env={}, workspace_before_release=None)
    bridge = SimpleNamespace(claims=SimpleNamespace(db_path="core.db"))
    collector = ask_mod._WorkspaceEvidence(bridge, None, target, writable=False)
    collector.begin("delivery", 1)
    collector.begin("delivery", 2)
    assert collector.finish("delivery")["status"] == "unavailable"
    target.workspace_tree_exited = True
    assert collector.finish("delivery")["files"] == [{"path": "ignored.txt", "change": "added"}]


def test_read_only_workspace_refuses_unverifiable_roots(monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.runtime_contract import PrespawnError

    target = SimpleNamespace(workspace=".", add_dirs=(), env={})
    collector = ask_mod._WorkspaceEvidence(None, None, target, writable=False)
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="linux"))
    with pytest.raises(PrespawnError, match="process containment"):
        collector.begin("delivery", 1)
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "discover", lambda _: None)
    with pytest.raises(PrespawnError, match="verifiable directory"):
        collector.begin("delivery", 1)
    assert not target.workspace_contain_tree


def test_read_only_workspace_check_withholds_incomplete_reply() -> None:
    from peerhub.extensions.ask import _check_read_only_terminal
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    evidence = {"status": "unavailable"}
    bridge = SimpleNamespace(check_workspace_terminal=lambda _, detail: _check_read_only_terminal(detail, evidence))
    partial = {"reason": "truncated", "partial_response": "provider text"}
    BridgeDelivery._check_workspace_outcome(bridge, "delivery", partial)
    assert partial == {"reason": "truncated", "workspace_changes": evidence}


def test_read_only_ask_rejects_an_injected_writable_target(monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from peerhub.extensions.runtime_contract import PrespawnError

    runtime = CliRuntimeTarget("cx", Path.cwd(), command=["must-not-run"], writable=True)
    dispatch = Mock(side_effect=AssertionError("reached dispatch checks with a mismatched grant"))
    monkeypatch.setattr("peerhub.extensions.dispatch_policy.check_dispatch", dispatch)
    with pytest.raises(PrespawnError, match="write grant"):
        ask_mod.ask(Path.cwd() / "must-not-open.db", "cx", "look", writable=False, runtime=runtime)
    dispatch.assert_not_called()


def _workspace_delivery():
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    bridge = Mock(spec=BridgeDelivery)
    conn = Mock()
    bridge.claims = Mock(fenced=Mock(return_value=nullcontext(conn)), assert_current=Mock())
    bridge.caller = bridge._stream_budget = bridge._timeout_policy = None
    bridge._gate.return_value = None
    bridge._fresh_info.return_value = {}
    bridge._mark_invocation.return_value = 1
    bridge._finalize.return_value = SimpleNamespace(response_record_id=None)
    bridge._check_workspace_outcome.side_effect = lambda *args: BridgeDelivery._check_workspace_outcome(bridge, *args)
    return bridge


@pytest.mark.parametrize(("evidence", "reason"), [
    ({"status": "observed", "count": 1, "files": [{"path": "new.txt", "change": "added"}]}, "workspace_changed"),
    ({"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN, "partial": True},
     "workspace_check_unavailable"),
], ids=["changed", "partial"])
def test_workspace_change_supersedes_provider_refusal(evidence, reason) -> None:
    from peerhub.extensions.ask import _check_read_only_terminal
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    bridge = _workspace_delivery()
    bridge.before_workspace_invocation = None
    bridge.check_workspace_terminal = lambda _, detail: _check_read_only_terminal(detail, evidence)
    runtime = SimpleNamespace(runtime_kind="cx", deliver=lambda *_: iter((
        ("started", "exec"), ("refusal", {"outcome": "NOT_EXECUTED", "reason": "quota_exhausted",
                                         "message": "Quota exhausted", "reset_time": "1h"}),
    )))
    with ExitStack() as cleanup:
        BridgeDelivery._run_runtime(bridge, SimpleNamespace(peer_id="cx", stream_id="stream"), runtime,
                                    SimpleNamespace(record_id="record"), "delivery", "session", 1, [], None, cleanup)
    payload = bridge._finalize.call_args.args[2]
    assert payload["reason"] == payload["error"]["code"] == reason
    assert payload["workspace_changes"] == evidence
    assert payload["response"] is None
    assert not {"task_outcome", "refusal_reason", "message", "reset_time", "resets_at"} & payload.keys()
    bridge._settle_refusal.assert_not_called()


@pytest.mark.parametrize(("evidence", "extra", "reason"), [
    ({"status": "observed", "count": 1, "files": [{"path": "new.txt", "change": "added"}]}, {}, "workspace_changed"),
    ({"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN, "partial": True}, {},
     "workspace_check_unavailable"),
    ({"status": "observed", "count": 0}, {"ag_sandbox_bypass": ["rm x"]}, "ag_sandbox_bypass"),
    ({"status": "observed", "count": 0}, {"ag_bypass_check": {"status": "unverified", "subagents": ["invoke_subagent"]}},
     "ag_subagent_unverified"),
    ({"status": "observed", "count": 0}, {}, None),
], ids=["changed", "partial", "bypass", "subagent", "clean"])
def test_a_failed_read_only_check_overrules_a_limit_after_tool_steps(evidence, extra, reason) -> None:
    # #1226: tools ran before the limit; a read-only check that fails becomes the terminal error, never `incomplete`
    from peerhub.extensions.ask import _check_read_only_terminal
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    bridge = _workspace_delivery()
    bridge.before_workspace_invocation = None
    checks: list[dict] = []

    def check(_, detail):
        checks.append(detail)
        return _check_read_only_terminal(detail, evidence)

    bridge.check_workspace_terminal = check
    stop = {"code": "incomplete", "refusal_reason": "usage_limit", "reset_time": "2h53m9s",
            "message": "usage limit reached (Resets in 2h53m9s)", **extra}
    runtime = SimpleNamespace(runtime_kind="ag", deliver=lambda *_: iter((("started", "exec"), ("incomplete", stop))))
    with ExitStack() as cleanup:
        BridgeDelivery._run_runtime(bridge, SimpleNamespace(peer_id="ag", stream_id="stream"), runtime,
                                    SimpleNamespace(record_id="record"), "delivery", "session", 1, [], None, cleanup)
    assert len(checks) == 1  # checked once, never again on the terminal
    if reason is None:
        bridge._settle_without_response.assert_called_once()
        bridge._finalize.assert_not_called()
        return
    payload = bridge._finalize.call_args.args[2]
    assert payload["reason"] == payload["error"]["code"] == reason
    assert payload["response"] is None and payload["refusal_reason"] == "usage_limit"
    bridge._settle_without_response.assert_not_called()
    bridge._mark_lost.assert_called_with(ANY, "tainted")


@pytest.mark.parametrize(("evidence", "reason"), [
    ({"status": "observed", "count": 0}, None),
    ({"status": "observed", "count": 1, "files": [{"path": "new.txt", "change": "added"}]}, "workspace_changed"),
    ({"status": "unavailable", "partial": True}, "workspace_check_unavailable"),
    (None, "workspace_check_unavailable"),
], ids=["clean", "changed", "partial", "no-checker"])
def test_cx_sandbox_incomplete_requires_workspace_proof(evidence, reason):
    from peerhub.extensions.ask import _check_read_only_terminal
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    bridge = _workspace_delivery()
    bridge.before_workspace_invocation = None
    bridge.check_workspace_terminal = (
        None if evidence is None else lambda _, detail: _check_read_only_terminal(detail, evidence))
    stop = {"code": "cx_sandbox_start_failed", "message": "Fixed diagnostic.", "response": "Partial reply",
            "termination_confirmed": True, "worker_exit": {"exit_code": 0}}
    runtime = SimpleNamespace(runtime_kind="cx", deliver=lambda *_: iter((("started", "exec"), ("incomplete", stop))))
    with ExitStack() as cleanup:
        BridgeDelivery._run_runtime(bridge, SimpleNamespace(peer_id="cx", stream_id="stream"), runtime,
                                    SimpleNamespace(record_id="record"), "delivery", "session", 1, [], None, cleanup)
    if reason is None:
        bridge._finalize.assert_not_called()
        detail = bridge._settle_without_response.call_args.args[3]
        assert detail["partial_response"] == "Partial reply"
        assert detail["worker_exit"] == {"exit_code": 0}
        assert detail["termination_confirmed"] is True
    else:
        bridge._settle_without_response.assert_not_called()
        payload = bridge._finalize.call_args.args[2]
        assert payload["reason"] == payload["error"]["code"] == reason
        assert "partial_response" not in payload


@pytest.mark.parametrize("mutation", ["none", "store", "version-probe", "continuation",
                                      "cc-probe-store", "ag-probe-store", "probe-and-turn"])
def test_read_only_compares_checkout_store_during_peer_execution(monkeypatch, mutation) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget, ag, cli_runtime, common
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    bridge = _workspace_delivery()
    db = ".peerhub/core.db"
    tracked = ".peerhub/tracked.txt"
    bridge.caller = {}
    bridge.claims.db_path = str(Path.cwd() / db)
    contents = {db: "before delivery", tracked: "tracked content"}

    tree = workspace_changes.ReadOnlyWorkspace((("", Path.cwd()),), frozenset())
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "discover", lambda _: tree)
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", lambda _: {
        "head": None, "entries": {path: ("?", value, False) for path, value in contents.items()}, "partial": False,
    })
    bridge._note.side_effect = lambda *_args, **_kw: contents.update({db + "-wal": "launch recorded"})
    bridge._transition_in.side_effect = lambda *_args, **_kw: contents.update({db: "start recorded", db + "-shm": "index"})
    kind = "ag" if mutation in ("continuation", "ag-probe-store") else "cc"
    command = [sys.executable, FAKE]
    runtime = CliRuntimeTarget(kind, Path.cwd(), command=command,
                               env_unset=[ag_transport.AG_TRANSPORT_ENV])

    def probe(_base, flags, **_kwargs):
        if mutation in ("cc-probe-store", "ag-probe-store"):
            contents[db] = "edited by probe"
        else:
            contents[tracked] = "edited by version probe"
        return SimpleNamespace(**dict.fromkeys((*common.PROBE_TIMEOUT_FLAGS, "aborted", "stdout_truncated",
                                                "output_truncated"), False), returncode=0, tree_exited=True,
                               stdout=b"2.1.350" if flags == ["--version"] else b"--input-format stream-json",
                               stderr=b"")

    monkeypatch.setattr(common, "probe_cli", probe)
    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_AG_DETECT)
    monkeypatch.setattr(CliRuntimeTarget, "_settings_cli_version", REAL_SETTINGS_VERSION)
    monkeypatch.setattr(cli_runtime, "BoundedProcess", lambda argv, **_: SimpleNamespace(
        start=lambda **_: None, release_launch=lambda: None, wait=lambda: probe(argv[:-1], argv[-1:]),
    ))

    def supervised(_session, _record, _catch_up, publish):
        if mutation in ("version-probe", "cc-probe-store", "probe-and-turn"):
            assert runtime._settings_cli_version(runtime._base(), runtime.env, runtime._san) == "2.1.350"
        publish({})
        yield ("started", "exec")
        before_release = getattr(runtime, "workspace_before_release", None)
        if before_release is not None:
            before_release()
        if mutation in ("store", "probe-and-turn"):
            contents[db] = "edited by the peer"
        runtime.workspace_tree_exited = True
        after_exit = getattr(runtime, "workspace_after_exit", None)
        if after_exit is not None:
            after_exit()
        if mutation == "continuation":
            assert before_release is not None and after_exit is not None
            before_release()
            contents[db] = "edited by the continued turn"
            after_exit()
        yield ("terminal", {"response": "answer"})

    monkeypatch.setattr(runtime, "deliver_supervised", supervised)
    token = SimpleNamespace(peer_id=kind, stream_id="stream")
    ask_mod._WorkspaceEvidence.attach(bridge, token, runtime, writable=False)
    if mutation == "ag-probe-store":
        # Admit the fake command through the real gate before exercising transport detection.
        identity = common.executable_identity(command, runtime.env)
        assert identity is not None
        saved_pass = {
            "status": "PASS", "checked_at": "2026-01-01T00:00:00+00:00", "policy_version": ag.READ_ONLY_POLICY_VERSION,
            "evidence": "fake tool-denial check passed", "content": common.executable_content(identity),
            "size": identity.size,
        }
        monkeypatch.setattr(cli_runtime, "read_launch_probe_results", lambda: {
            "ag": {ag.READ_ONLY_PROBE: {ag.READ_ONLY_PROBE_BINARIES: {identity.fingerprint: saved_pass}}},
        })
        # Bridge collects execution metadata before taking the delivery baseline.
        assert runtime.execution_metadata(renew=lambda: contents.update({db: "renewed"}))["ag_transport"] == "stream"
    with ExitStack() as cleanup:
        BridgeDelivery._run_runtime(bridge, token, runtime, SimpleNamespace(record_id="record"),
                                    "delivery", "session", 1, [], None, cleanup)
    payload = bridge._finalize.call_args.args[2]
    changed = {"none": [], "store": [db], "version-probe": [tracked], "continuation": [db],
               "cc-probe-store": [db], "ag-probe-store": [db], "probe-and-turn": [db, tracked]}[mutation]
    assert payload["workspace_changes"]["count"] == len(changed)
    assert payload["workspace_changes"]["files"] == [{"path": path, "change": "modified"} for path in changed]
    assert payload["response"] == (None if changed else "answer")


def test_read_only_dispatch_tracks_branch_selected_after_probe(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.bridge_delivery import BridgeDelivery

    asked = repo.parent / "asked"
    _git(repo, "worktree", "add", "-qb", "asked", str(asked))
    _git(asked, "branch", "alternate")
    _git(asked, "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "next")
    branches = repo / ".git" / "refs" / "heads"

    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    bridge = _workspace_delivery()
    bridge.caller = {}
    bridge.claims.db_path = str(repo.parent / "core.db")
    runtime = CliRuntimeTarget("ag", asked, command=[sys.executable, "mock-provider"])
    token = SimpleNamespace(peer_id="ag", stream_id="stream")
    ask_mod._WorkspaceEvidence.attach(bridge, token, runtime, writable=False)
    assert runtime.workspace_probe_scope is not None
    with runtime.workspace_probe_scope():
        pass
    _git(asked, "checkout", "-q", "alternate")

    def supervised(_session, _record, _catch_up, publish):
        publish({})
        yield ("started", "exec")
        (branches / "alternate").write_bytes((branches / "asked").read_bytes())
        runtime.workspace_tree_exited = True
        assert runtime.workspace_after_exit is not None
        runtime.workspace_after_exit()
        yield ("terminal", {"response": "answer"})

    monkeypatch.setattr(runtime, "deliver_supervised", supervised)
    with ExitStack() as cleanup:
        BridgeDelivery._run_runtime(bridge, token, runtime, SimpleNamespace(record_id="record"),
                                    "delivery", "session", 1, [], None, cleanup)

    payload = bridge._finalize.call_args.args[2]
    assert payload["response"] is None
    assert payload["workspace_changes"]["files"] == [
        {"path": "../.git-common/refs/heads/alternate", "change": "modified"},
    ]


def test_read_only_baseline_is_partial_when_head_chain_changes_during_capture(monkeypatch) -> None:
    root = Path.cwd()
    git_dir = root / ".git"
    head_chain = [("refs/heads/asked", git_dir / "refs" / "heads" / "asked")]
    monkeypatch.setattr(workspace_changes, "read_only_git_roots", lambda _: (root, git_dir, git_dir))
    monkeypatch.setattr(workspace_changes, "_head_ref_chain", lambda *_: head_chain.copy())
    tree = workspace_changes.ReadOnlyWorkspace.discover(root)
    assert tree is not None

    def snapshot(_):
        head_chain.clear()
        return {"head": None, "entries": {}, "partial": False, "paths_complete": True}

    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", snapshot)
    result = tree.baseline_snapshot()
    assert result["partial"] and not result["paths_complete"]


def _baseline_tree(monkeypatch, samples: list[dict], verify_head=None
                   ) -> tuple[workspace_changes.ReadOnlyWorkspace, list[int]]:
    monkeypatch.setattr(workspace_changes, "BASELINE_RETRY_PAUSE_SECONDS", 0)
    calls: list[int] = []

    def snapshot(_):
        calls.append(1)
        return dict(samples[min(len(calls), len(samples)) - 1])

    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", snapshot)
    return workspace_changes.ReadOnlyWorkspace((), verify_head=verify_head), calls


def _sample(entry: str, **extra) -> dict:
    return {"head": None, "entries": {"a": ("?", entry, False)}, "partial": False, "paths_complete": True,
            "partial_causes": [], **extra}


def test_read_only_baseline_retries_until_two_snapshots_agree(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    tree, calls = _baseline_tree(monkeypatch, [_sample("1"), _sample("2"), _sample("2")])
    result = tree.baseline_snapshot()
    assert not result["partial"] and result["entries"]["a"][1] == "2" and len(calls) == 3


def test_read_only_baseline_never_stable_is_partial_after_the_bound(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    tree, calls = _baseline_tree(monkeypatch, [_sample(str(n)) for n in range(10)])
    result = tree.baseline_snapshot()
    assert len(calls) == workspace_changes.MAX_BASELINE_SNAPSHOTS
    assert result["partial"] and not result["paths_complete"]
    assert result["partial_causes"] == ["unstable_after_retries"]


def test_read_only_baseline_retries_a_transient_unreadable_snapshot(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    flaky = _sample("1", partial=True, paths_complete=False, partial_causes=["unreadable"])
    tree, calls = _baseline_tree(monkeypatch, [flaky, _sample("1"), _sample("1")])
    assert not tree.baseline_snapshot()["partial"] and len(calls) == 3


def test_read_only_baseline_partial_resets_agreement(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    flaky = _sample("1", partial=True, paths_complete=False, partial_causes=["unreadable"])
    tree, calls = _baseline_tree(monkeypatch, [_sample("1"), flaky, _sample("1"), _sample("1")])
    assert not tree.baseline_snapshot()["partial"] and len(calls) == 4


def test_read_only_baseline_retries_an_unstable_head_once(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    heads = iter((False, True, True))
    tree, calls = _baseline_tree(monkeypatch, [_sample("1")], verify_head=lambda: next(heads))
    assert not tree.baseline_snapshot()["partial"] and len(calls) == 3


def test_read_only_baseline_stops_retrying_at_the_overall_deadline(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    clock = [0.0]
    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None))
    samples = [_sample(str(n)) for n in range(10)]
    calls: list[int] = []

    def snapshot(_):
        calls.append(1)
        clock[0] += workspace_changes.WORKSPACE_SNAPSHOT_SECONDS / 2
        return dict(samples[len(calls) - 1])

    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", snapshot)
    result = workspace_changes.ReadOnlyWorkspace(()).baseline_snapshot()
    assert len(calls) == 2 < workspace_changes.MAX_BASELINE_SNAPSHOTS
    assert result["partial"] and not result["paths_complete"]
    assert result["partial_causes"] == ["baseline_deadline"]


def _slow_baseline(monkeypatch, samples: list[dict], step: float = 1.1) -> tuple[dict, list[int]]:
    # Each snapshot alone runs past the overall deadline, so only the confirming-attempt exemption allows a second.
    clock = [0.0]
    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None))
    calls: list[int] = []

    def snapshot(_):
        calls.append(1)
        clock[0] += workspace_changes.WORKSPACE_SNAPSHOT_SECONDS * step
        return dict(samples[len(calls) - 1])

    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", snapshot)
    return workspace_changes.ReadOnlyWorkspace(()).baseline_snapshot(), calls


def test_read_only_baseline_confirms_a_slow_stable_workspace(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    result, calls = _slow_baseline(monkeypatch, [_sample("1")] * 4)
    assert not result["partial"] and len(calls) == 2


def test_read_only_baseline_slow_unstable_workspace_stops_at_the_deadline(monkeypatch) -> None:
    """R-ro-baseline-retry"""
    result, calls = _slow_baseline(monkeypatch, [_sample(str(n)) for n in range(10)])
    assert len(calls) == 2 and result["partial"] is True
    assert result["partial_causes"] == ["baseline_deadline"]


_S = _model_config.WORKSPACE_SNAPSHOT_SECONDS


@pytest.mark.parametrize("snapshot_cost, head_cost", [
    (_S, _S), (_S / 2 - 0.01, _S / 2 - 0.01), (_S / 3, 0), (_S - 0.01, 0.001), (2 * _S, _S)])
def test_lease_margin_covers_the_read_only_baseline_worst_case(monkeypatch, snapshot_cost, head_cost) -> None:
    """R-ask-timeout-detection"""
    clock = [0.0]
    busy_snapshot = _S * 2
    if snapshot_cost > _S:
        monkeypatch.setattr(workspace_changes, "probe_timeout_factor", lambda: 2.0)

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    calls: list[int] = []

    def snapshot(_):
        calls.append(1)
        clock[0] += snapshot_cost
        return _sample(str(len(calls)))

    def verify_head():
        clock[0] += head_cost
        return True

    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", snapshot)
    workspace_changes.ReadOnlyWorkspace((), verify_head=verify_head).baseline_snapshot()
    assert clock[0] <= _model_config.WORKSPACE_BASELINE_SECONDS
    if (snapshot_cost, head_cost) == (_S, _S):
        assert clock[0] >= 4 * _S
    fixed = (_model_config.QUOTA_HEAD_START_SECONDS + _model_config.COLD_PROVIDER_SETUP_SECONDS
             + _model_config.NATIVE_TEARDOWN_SECONDS + _model_config.STORAGE_ADMISSION_SECONDS)
    assert (_model_config.ASK_LEASE_MARGIN_SECONDS - fixed
            >= _model_config.WORKSPACE_BASELINE_SECONDS + busy_snapshot)


def _walk_taking(monkeypatch, tmp_path: Path, seconds: float) -> dict:
    (tmp_path / "f.txt").write_text("x")
    clock = [0.0]
    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    real_scandir = os.scandir

    def scandir(path):
        clock[0] += seconds
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return workspace_changes.ReadOnlyWorkspace((("", tmp_path),)).snapshot()


@pytest.mark.parametrize("factor, causes", [(2.0, []), (1.0, ["time_limit"])])
def test_busy_host_snapshot_gets_longer_limit(tmp_path: Path, monkeypatch, factor, causes) -> None:
    """R-ro-baseline-load-limit"""
    monkeypatch.setattr(workspace_changes, "probe_timeout_factor", lambda: factor)
    assert _walk_taking(monkeypatch, tmp_path, 1.5 * _S)["partial_causes"] == causes


def _busy_baseline(monkeypatch, samples: list[dict]) -> tuple[dict, list[int]]:
    clock = [0.0]
    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None))
    monkeypatch.setattr(workspace_changes, "probe_timeout_factor", lambda: 2.0)
    calls: list[int] = []

    def snapshot(_):
        calls.append(1)
        clock[0] += 2 * _S / 3
        return dict(samples[len(calls) - 1])

    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "snapshot", snapshot)
    return workspace_changes.ReadOnlyWorkspace(()).baseline_snapshot(), calls


def test_busy_baseline_retries_to_60_s(monkeypatch) -> None:
    """R-ro-baseline-load-limit"""
    result, calls = _busy_baseline(monkeypatch, [_sample("1"), _sample("2"), _sample("2")])
    assert not result["partial"] and len(calls) == 3


def test_busy_baseline_never_settles_is_partial(monkeypatch) -> None:
    """R-ro-baseline-load-limit"""
    result, calls = _busy_baseline(monkeypatch, [_sample(str(n)) for n in range(10)])
    assert len(calls) == 3 and result["partial"] and not result["paths_complete"]
    assert result["partial_causes"] == ["baseline_deadline"]


@pytest.mark.parametrize("cause", ["alternates", "entry_limit", "venv_entry_limit", "time_limit", "alias_path",
                                   "pack_hash_budget", "hash_budget"])
def test_read_only_baseline_does_not_retry_permanent_causes(monkeypatch, cause: str) -> None:
    """R-ro-baseline-retry"""
    tree, calls = _baseline_tree(
        monkeypatch, [_sample("1", partial=True, paths_complete=False, partial_causes=[cause])])
    result = tree.baseline_snapshot()
    assert len(calls) == 1 and result["partial"] and result["partial_causes"] == [cause]


def test_read_only_snapshot_records_partial_causes(tmp_path: Path, monkeypatch) -> None:
    """R-ro-baseline-partial-causes"""
    (tmp_path / "f.txt").write_text("x")
    tree = workspace_changes.ReadOnlyWorkspace((("", tmp_path),))
    assert tree.snapshot()["partial_causes"] == []
    with monkeypatch.context() as patch:
        patch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", 0)
        assert tree.snapshot()["partial_causes"] == ["entry_limit"]
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 0)
    assert tree.snapshot()["partial_causes"] == ["hash_budget"]


@pytest.mark.parametrize(("case", "cause"), [
    ("file", "hash_budget"), ("total", "hash_budget"), ("entries", "entry_limit"),
    ("venv", "venv_entry_limit"), ("alias", "alias_path"), ("pack", "pack_hash_budget"),
])
def test_baseline_refusal_names_scanned_path(tmp_path: Path, monkeypatch, case: str, cause: str) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.runtime_contract import PrespawnError

    root = tmp_path / "scanned"
    root.mkdir()
    file = root / "sample.txt"
    file.write_bytes(b"sample")
    expected = file
    paths = (("", root),)
    packs = frozenset()
    if case == "file":
        monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 5)
    elif case == "total":
        earlier = tmp_path / "earlier"
        earlier.mkdir()
        (earlier / "input.txt").write_bytes(b"input")
        paths = (("", earlier), ("../.git-common/", root))
        monkeypatch.setattr(workspace_changes, "MAX_TOTAL_HASH_BYTES", 10)
    elif case == "entries":
        expected = root
        monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", 1)
    elif case == "venv":
        expected = root
        env = root / "environment"
        (env / "Lib" / "site-packages").mkdir(parents=True)
        (env / "pyvenv.cfg").write_text("home = python\n", encoding="utf-8")
        monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_VENV_ENTRIES", 0)
    elif case == "alias":
        inode = file.stat().st_ino
        monkeypatch.setattr(workspace_changes, "_is_reparse", lambda info: info.st_ino == inode)
    elif case == "pack":
        paths = (("../.git-common/", root),)
        packs = frozenset({root})
        monkeypatch.setattr(workspace_changes, "MAX_TOTAL_PACK_HASH_BYTES", 5)

    tree = workspace_changes.ReadOnlyWorkspace(paths, pack_dirs=packs)
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "discover", lambda _: tree)
    target = SimpleNamespace(workspace=str(root), add_dirs=(), env={}, workspace_before_release=None)
    bridge = SimpleNamespace(claims=SimpleNamespace(db_path=str(tmp_path / "store" / "core.db")))
    collector = ask_mod._WorkspaceEvidence(bridge, None, target, writable=False)
    with pytest.raises(PrespawnError) as raised:
        collector.begin("delivery", 1)
    assert f") at {expected}. " in str(raised.value)
    assert raised.value.evidence_detail == {
        "reason": "read_only_baseline_partial", "partial_causes": [cause], "at": str(expected),
    }


def test_read_only_failed_digest_past_the_deadline_is_a_permanent_time_limit(tmp_path: Path, monkeypatch) -> None:
    """R-ro-baseline-partial-causes"""
    (tmp_path / "f.txt").write_text("x")
    clock = [0.0]
    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None))
    monkeypatch.setattr(workspace_changes, "BASELINE_RETRY_PAUSE_SECONDS", 0)
    digests: list[int] = []

    def digest(*_, **__):
        digests.append(1)
        clock[0] += workspace_changes.WORKSPACE_SNAPSHOT_SECONDS + 1
        return None, 0

    monkeypatch.setattr(workspace_changes, "_bounded_digest", digest)
    result = workspace_changes.ReadOnlyWorkspace((("", tmp_path),)).baseline_snapshot()
    assert result["partial_causes"] == ["time_limit"] and len(digests) == 1
    assert result["partial_cause_paths"] == {"time_limit": str(tmp_path)}


def test_read_only_begin_raises_prespawn_with_partial_causes(monkeypatch) -> None:
    """R-ro-baseline-partial-causes"""
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.runtime_contract import PrespawnError

    partial = {"head": None, "entries": {}, "partial": True, "partial_causes": ["unstable_after_retries", "alternates"]}
    tree = SimpleNamespace(paths=(), baseline_snapshot=lambda: partial, snapshot=lambda: partial)
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(workspace_changes.ReadOnlyWorkspace, "discover", lambda _: tree)
    target = SimpleNamespace(workspace=".", add_dirs=(), env={}, workspace_before_release=None)
    bridge = SimpleNamespace(claims=SimpleNamespace(db_path="core.db"))
    collector = ask_mod._WorkspaceEvidence(bridge, None, target, writable=False)
    with pytest.raises(PrespawnError) as raised:
        collector.begin("delivery", 1)
    assert raised.value.reason is None  # the CLI-visible reason is unchanged
    assert raised.value.evidence_detail == {"reason": "read_only_baseline_partial",
                                            "partial_causes": ["alternates", "unstable_after_retries"]}
    assert "docs/permissions.md#read-only-reviews-of-a-checkout" in str(raised.value)
    assert "refused: alternates (" in str(raised.value) and "Also: unstable_after_retries." in str(raised.value)


def _linked_tree(repo: Path) -> tuple[workspace_changes.ReadOnlyWorkspace, Path, Path]:
    asked = repo.parent / "asked"
    _git(repo, "worktree", "add", "-qb", "asked", str(asked))
    tree = workspace_changes.ReadOnlyWorkspace.discover(asked)
    assert tree is not None and tree.ignored is not None
    return tree, asked.resolve(), (repo / ".git").resolve()


def test_ignored_skips_parent_walk_outside_ignored_roots(repo: Path, monkeypatch) -> None:
    """R-ro-ignored-prefix"""
    tree, root, common = _linked_tree(repo)

    def parent_walk(*_):
        raise AssertionError("parent walk")

    monkeypatch.setattr(PurePath, "is_relative_to", parent_walk)
    for path in (root, root / "kept.txt", common, common / "config", common / "refs-old"):
        assert tree.ignored(path) is False


def test_ignored_matches_pathlib_rule(repo: Path) -> None:
    """R-ro-ignored-prefix"""
    tree, root, common = _linked_tree(repo)
    refs, windows = common / "refs", os.name == "nt"
    expected = {
        # exact ignored roots; `refs` itself is a parent of the head ref
        common / "worktrees": True, common / "logs": True, common / "FETCH_HEAD": True, common / "ORIG_HEAD": True,
        refs: False,
        common / "worktrees" / "asked" / "index": True, common / "logs" / "HEAD": True,
        refs / "tags": True, refs / "heads" / "other": True,
        # head ref, its parents, and refs/worktree
        refs / "heads" / "asked": False, refs / "heads": False,
        refs / "worktree": False, refs / "worktree" / "x": False, refs / "worktree-old": True,
        # siblings that share a name prefix
        common / "refs-old": False, common / "refs-old" / "x": False, common / "worktrees-old": False,
        common / "logs2": False, common / "FETCH_HEAD.lock": False,
        common: False, common / "config": False, root / "kept.txt": False,
        # pathlib compares without case on Windows only
        common / "LOGS" / "HEAD": windows, Path(str(refs / "tags").upper()): windows,
        common / "Refs" / "Heads" / "asked": False, common / "REFS" / "Worktree" / "x": False,
    }
    assert {path: tree.ignored(path) for path in expected} == expected


def test_deadline_during_listing_is_time_limit(tmp_path: Path, monkeypatch) -> None:
    """R-ro-baseline-partial-causes"""
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "f.txt").write_text("x")
    clock = [0.0]
    monkeypatch.setattr(workspace_changes, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    real_scandir = os.scandir

    def scandir(path):
        if Path(path) == sub:
            clock[0] += workspace_changes.WORKSPACE_SNAPSHOT_SECONDS + 1
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    result = workspace_changes.ReadOnlyWorkspace((("", tmp_path),)).snapshot()
    assert result["partial_causes"] == ["time_limit"]
    assert result["partial_cause_paths"] == {"time_limit": str(tmp_path)}


def test_deadline_in_venv_layout_is_time_limit(tmp_path: Path) -> None:
    """R-ro-baseline-partial-causes"""
    marker = tmp_path / "pyvenv.cfg"
    marker.write_text("home = python\n", encoding="utf-8")
    (tmp_path / "lib" / "x").mkdir(parents=True)
    with pytest.raises(TimeoutError, match="read-only workspace snapshot limit"):
        workspace_changes._venv_site_packages(marker, float("-inf"))


COPY_ADVICE = "Review a copy of the needed files in a folder outside any Git repository (-w); add more folders with --add-dir."


@pytest.mark.parametrize("causes, named, limit, advice", [
    (["hash_budget"], "hash_budget", "8 MiB a file, 256 MiB total", COPY_ADVICE),
    (["pack_hash_budget"], "pack_hash_budget", "1 GiB of packs", COPY_ADVICE),
    (["entry_limit"], "entry_limit", "10000 entries", COPY_ADVICE),
    (["venv_entry_limit"], "venv_entry_limit", "200000 virtualenv entries", "Export without the virtualenv."),
    (["alias_path"], "alias_path", "no links or junctions", "Remove them or export the files."),
    (["special_file"], "special_file", "regular files only", "Remove them or export the files."),
    (["alternates"], "alternates", "no alternate object stores", "Export the files."),
    (["time_limit"], "time_limit", "30 s a snapshot, 60 s on a busy host",
     "Retry when load drops; if it repeats, export."),
    (["head_unstable"], "head_unstable", "HEAD refs must read the same twice",
     "Retry when load and Git work drop, or export."),
    (["unreadable"], "unreadable", "every entry must be read", "Retry; if it repeats, export."),
    (["baseline_deadline"], "baseline_deadline", "30 s for retries, 60 s busy",
     "Retry when load and Git work drop, or export."),
    (["unstable_after_retries"], "unstable_after_retries", "4 attempts", "Retry when writes stop, or export."),
    ([], "unknown", "every entry must be read", "Retry; if it repeats, export."),
])
def test_baseline_refusal_names_cause_limit_and_next_step(causes, named, limit, advice) -> None:
    """R-ro-baseline-export-hint"""
    text = workspace_changes.baseline_refusal(causes)
    assert text == (f"Read-only baseline refused: {named} ({limit}). {advice}"
                    " See docs/permissions.md#read-only-reviews-of-a-checkout.")


def test_baseline_refusal_orders_causes() -> None:
    """R-ro-baseline-export-hint"""
    text = workspace_changes.baseline_refusal(["time_limit", "hash_budget"])
    assert text.startswith("Read-only baseline refused: hash_budget (")
    assert COPY_ADVICE in text and text.endswith(" Also: time_limit.")
    text = workspace_changes.baseline_refusal(["baseline_deadline", "time_limit", "unreadable"])
    assert text.startswith("Read-only baseline refused: time_limit (")
    assert text.endswith(" Also: unreadable, baseline_deadline.")


def test_persistent_unreadable_is_named(tmp_path: Path, monkeypatch) -> None:
    """R-ro-baseline-export-hint"""
    (tmp_path / "f.txt").write_text("x")
    monkeypatch.setattr(workspace_changes, "BASELINE_RETRY_PAUSE_SECONDS", 0)
    monkeypatch.setattr(workspace_changes, "_bounded_digest", lambda *_, **__: (None, 0))
    result = workspace_changes.ReadOnlyWorkspace((("", tmp_path),)).baseline_snapshot()
    at = workspace_changes.baseline_refusal_path(result["partial_causes"], result["partial_cause_paths"])
    text = workspace_changes.baseline_refusal(result["partial_causes"], at=at)
    assert text.startswith(f"Read-only baseline refused: unreadable (every entry must be read) at {tmp_path}.")
    assert text.endswith(" Also: unstable_after_retries.")


@READ_ONLY_HOST
def test_read_only_ag_probe_edits_survive_request_rejection(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_errors import SessionNotFoundError

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)

    def metadata(**_kwargs):
        assert runtime.workspace_probe_scope is not None
        with runtime.workspace_probe_scope():
            (repo / "probe.txt").touch()
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(Bridge, "_resolve_session", Mock(side_effect=SessionNotFoundError("Session not found.")))
    monkeypatch.setattr(runtime, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    db = repo.parent / "store" / "core.db"
    options = dict(runtime=runtime, workspace=repo, request_id="probe-rejection")

    result = ask_mod.ask(db, "ag", "look", **options)
    assert (result["status"], result["error"]["code"]) == ("failed_not_started", "session_not_found")
    assert result["workspace_changes"]["files"] == [{"path": "probe.txt", "change": "added"}]
    replay = ask_mod.ask(db, "ag", "look", **options)
    assert replay["workspace_changes"] == result["workspace_changes"]
    runtime.execution_metadata.assert_called_once()


@READ_ONLY_HOST
def test_read_only_ag_probe_edits_survive_cancel_before_invoke(repo: Path, monkeypatch) -> None:
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-after-probe"

    def metadata(**_kwargs):
        assert runtime.workspace_probe_scope is not None
        with runtime.workspace_probe_scope():
            (repo / "probe.txt").touch()
        CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                     body="stop", targets=["ag"], idempotency_key="cancel-1037",
                                     created_at="2026-12-13T00:00:00Z")
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(runtime, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime, workspace=repo, stream_id=stream_id, request_id="probe-cancel")

    result = ask_mod.ask(db, "ag", "look", **options)
    assert (result["status"], result["certainty"]) == ("cancelled", "NOT_STARTED")
    assert result["workspace_changes"]["files"] == [{"path": "probe.txt", "change": "added"}]
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
            (result["delivery_id"],),
        ).fetchone()[0])
    assert detail["workspace_changes"] == result["workspace_changes"]

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert (replay["status"], replay["reason"], replay["certainty"]) == (
        "cancelled", "cancelled_before_invoke", "NOT_STARTED",
    )
    assert replay["workspace_changes"] == result["workspace_changes"]
    runtime.execution_metadata.assert_called_once()


@READ_ONLY_HOST
def test_read_only_ag_probe_edits_survive_interrupted_cancel(repo: Path, monkeypatch) -> None:
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions import bridge as bridge_mod
    from peerhub.extensions.adapters import ag
    from tests.communication.fakes import CrashInjected

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-interrupted"

    def metadata(**_kwargs):
        assert runtime.workspace_probe_scope is not None
        with runtime.workspace_probe_scope():
            (repo / "probe.txt").touch()
        CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                     body="stop", targets=["ag"], idempotency_key="cancel-1037-crash",
                                     created_at="2026-12-13T00:00:00Z")
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(runtime, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime, workspace=repo, stream_id=stream_id, request_id="probe-cancel-crash")

    def crash(_self, point: str) -> None:
        if point == "bridge.cancel_skip_before_ack":
            raise CrashInjected(point)

    with monkeypatch.context() as interruption:
        interruption.setattr(bridge_mod.Bridge, "_fire", crash)
        with pytest.raises(CrashInjected):
            ask_mod.ask(db, "ag", "look", **options)
    expected = [{"path": "probe.txt", "change": "added"}]
    recovered = ask_mod.ask(db, "ag", "look", **options)
    assert (recovered["status"], recovered["certainty"]) == ("cancelled", "NOT_STARTED")
    assert recovered["workspace_changes"]["files"] == expected
    offset = CoreStore(db).get_offset("ag", stream_id).read_through_position
    assert offset > 0
    replay = ask_mod.ask(db, "ag", "look", **options)
    assert replay["workspace_changes"]["files"] == expected
    assert CoreStore(db).get_offset("ag", stream_id).read_through_position == offset
    runtime.execution_metadata.assert_called_once()
    runtime.deliver_supervised.assert_not_called()


@READ_ONLY_HOST
def test_read_only_ag_probe_edits_survive_claim_takeover_before_cancel_write(repo: Path, monkeypatch) -> None:
    """R-ro-cancel-probe-evidence (#1065): takeover after probe comparison + metadata cache hit keeps edits."""
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions import bridge as bridge_mod
    from peerhub.extensions.adapters import ag
    from peerhub.extensions.bridge_claims import StaleClaimError

    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-takeover-after-probe"

    runtime1 = CliRuntimeTarget("ag", repo, command=["must-not-launch"])

    def metadata1(**_kwargs):
        assert runtime1.workspace_probe_scope is not None
        with runtime1.workspace_probe_scope():
            (repo / "probe.txt").touch()
        CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                     body="stop", targets=["ag"], idempotency_key="cancel-1065-takeover",
                                     created_at="2026-12-20T00:00:00Z")
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime1, "execution_metadata", Mock(side_effect=metadata1))
    monkeypatch.setattr(runtime1, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))

    def expire_before_cancel(_self, point: str) -> None:
        if point == "bridge.before_session_resolve":
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE bridge_claims SET expires_at=0 WHERE stream_id=? AND peer_id='ag'", (stream_id,))

    with monkeypatch.context() as takeover:
        takeover.setattr(bridge_mod.Bridge, "_fire", expire_before_cancel)
        with pytest.raises(StaleClaimError):
            ask_mod.ask(db, "ag", "look", runtime=runtime1, workspace=repo, stream_id=stream_id,
                        request_id="probe-cancel-takeover")

    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT 1 FROM bridge_evidence WHERE kind='cancelled_before_invoke'").fetchone() is None
        probe_kinds = [row[0] for row in conn.execute(
            "SELECT kind FROM bridge_evidence WHERE kind IN ('workspace_probe_started','workspace_probe_finished') ORDER BY seq"
        )]
    assert probe_kinds == ["workspace_probe_started", "workspace_probe_finished"]

    # Successor reuses the delivery and hits the metadata cache (no probe runs).
    runtime2 = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(runtime2, "execution_metadata", Mock(return_value={"ag_transport": "stream"}))
    monkeypatch.setattr(runtime2, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime2, workspace=repo, stream_id=stream_id, request_id="probe-cancel-takeover")

    recovered = ask_mod.ask(db, "ag", "look", **options)
    expected = [{"path": "probe.txt", "change": "added"}]
    assert (recovered["status"], recovered["certainty"]) == ("cancelled", "NOT_STARTED")
    assert recovered["workspace_changes"]["files"] == expected
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
            (recovered["delivery_id"],),
        ).fetchone()[0])
    assert detail["workspace_changes"] == recovered["workspace_changes"]

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert (replay["status"], replay["reason"], replay["certainty"]) == (
        "cancelled", "cancelled_before_invoke", "NOT_STARTED",
    )
    assert replay["workspace_changes"] == recovered["workspace_changes"]
    runtime2.execution_metadata.assert_called_once()
    runtime1.deliver_supervised.assert_not_called()
    runtime2.deliver_supervised.assert_not_called()


@READ_ONLY_HOST
def test_read_only_ag_unfinished_probe_reports_uncertain_on_cancel_takeover(repo: Path, monkeypatch) -> None:
    """R-ro-cancel-probe-evidence (#1065): takeover before probe finishes marks cancellation workspace_changes uncertain."""
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag
    from peerhub.extensions.bridge_claims import StaleClaimError

    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-unfinished-probe"

    runtime1 = CliRuntimeTarget("ag", repo, command=["must-not-launch"])

    def metadata1(**_kwargs):
        assert runtime1.workspace_probe_scope is not None
        with runtime1.workspace_probe_scope():
            (repo / "probe.txt").touch()
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE bridge_claims SET expires_at=0 WHERE stream_id=? AND peer_id='ag'", (stream_id,))
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime1, "execution_metadata", Mock(side_effect=metadata1))
    monkeypatch.setattr(runtime1, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))

    with pytest.raises(StaleClaimError):
        ask_mod.ask(db, "ag", "look", runtime=runtime1, workspace=repo, stream_id=stream_id,
                    request_id="probe-unfinished-cancel")

    CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                 body="stop", targets=["ag"], idempotency_key="cancel-1065-unfinished",
                                 created_at="2026-12-20T00:00:00Z")

    with closing(sqlite3.connect(db)) as conn:
        probe_kinds = [row[0] for row in conn.execute(
            "SELECT kind FROM bridge_evidence WHERE kind IN ('workspace_probe_started','workspace_probe_finished') ORDER BY seq"
        )]
    assert probe_kinds == ["workspace_probe_started"]

    # Successor reuses the delivery and hits the metadata cache (no probe runs).
    runtime2 = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(runtime2, "execution_metadata", Mock(return_value={"ag_transport": "stream"}))
    monkeypatch.setattr(runtime2, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime2, workspace=repo, stream_id=stream_id, request_id="probe-unfinished-cancel")

    recovered = ask_mod.ask(db, "ag", "look", **options)
    expected = {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN, "partial": True}
    assert (recovered["status"], recovered["certainty"]) == ("cancelled", "NOT_STARTED")
    assert recovered["workspace_changes"] == expected
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
            (recovered["delivery_id"],),
        ).fetchone()[0])
    assert detail["workspace_changes"] == expected

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert replay["workspace_changes"] == expected
    runtime2.execution_metadata.assert_called_once()
    runtime1.deliver_supervised.assert_not_called()
    runtime2.deliver_supervised.assert_not_called()


@READ_ONLY_HOST
def test_read_only_ag_probe_two_paths_same_redacted_name_survive_cancel_and_replay(repo: Path, monkeypatch) -> None:
    """#1065: two distinct changed paths that redact to the same display name never collapse on cancel or replay."""
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-redacted-collision"

    def metadata(**_kwargs):
        assert runtime.workspace_probe_scope is not None
        with runtime.workspace_probe_scope():
            (repo / "sk-aaaaaaaaaa.txt").touch()
            (repo / "sk-bbbbbbbbbb.txt").touch()
        CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                     body="stop", targets=["ag"], idempotency_key="cancel-1065-collision",
                                     created_at="2026-12-20T00:00:00Z")
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(runtime, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime, workspace=repo, stream_id=stream_id, request_id="probe-redacted-collision")

    result = ask_mod.ask(db, "ag", "look", **options)
    assert (result["status"], result["certainty"]) == ("cancelled", "NOT_STARTED")
    ws = result["workspace_changes"]
    assert ws["status"] == "observed"
    assert ws["count"] == 2
    assert not ws["partial"]
    assert ws["files"] == [
        {"path": "[REDACTED].txt", "change": "added"},
        {"path": "[REDACTED].txt", "change": "added"},
    ]
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
            (result["delivery_id"],),
        ).fetchone()[0])
    assert detail["workspace_changes"] == ws

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert (replay["status"], replay["reason"], replay["certainty"]) == (
        "cancelled", "cancelled_before_invoke", "NOT_STARTED",
    )
    assert replay["workspace_changes"] == ws
    runtime.execution_metadata.assert_called_once()
    runtime.deliver_supervised.assert_not_called()


@READ_ONLY_HOST
def test_read_only_ag_probe_redacted_path_not_double_counted_on_regular_invocation(repo: Path, monkeypatch) -> None:
    """#1065: regular invocation skips re-importing its own probe so a redacted path is counted once, not twice."""
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)
    db = repo.parent / "store" / "core.db"

    def metadata(**_kwargs):
        assert runtime.workspace_probe_scope is not None
        with runtime.workspace_probe_scope():
            (repo / "sk-aaaaaaaaaa.txt").touch()
        return {"ag_transport": "stream"}

    def supervised(_session, _record, _catch_up, publish):
        publish({})
        yield ("started", "exec")
        runtime.workspace_tree_exited = True
        assert runtime.workspace_after_exit is not None
        runtime.workspace_after_exit()
        yield ("terminal", {"response": "answer"})

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(runtime, "deliver_supervised", supervised)
    options = dict(runtime=runtime, workspace=repo, request_id="probe-redacted-regular")

    result = ask_mod.ask(db, "ag", "look", **options)
    assert result["status"] == "workspace_changed"
    assert result["response"] is None
    ws = result["workspace_changes"]
    assert ws["status"] == "observed"
    assert ws["count"] == 1
    assert not ws["partial"]
    assert ws["files"] == [{"path": "[REDACTED].txt", "change": "added"}]

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert replay["status"] == "workspace_changed"
    assert replay["workspace_changes"] == ws
    runtime.execution_metadata.assert_called_once()


@READ_ONLY_HOST
def test_read_only_ag_clean_probe_cancel_persists_observed_zero_edits(repo: Path, monkeypatch) -> None:
    """#1065: a clean finished probe cancelled before invoke persists and returns observed with zero edits."""
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-clean-probe"

    def metadata(**_kwargs):
        assert runtime.workspace_probe_scope is not None
        with runtime.workspace_probe_scope():
            pass
        CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                     body="stop", targets=["ag"], idempotency_key="cancel-1065-clean",
                                     created_at="2026-12-20T00:00:00Z")
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(runtime, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime, workspace=repo, stream_id=stream_id, request_id="probe-clean-cancel")

    expected = {
        "status": "observed",
        "count": 0,
        "files": [],
        "head_changed": False,
        "partial": False,
        "summary": "changed: no files",
    }
    result = ask_mod.ask(db, "ag", "look", **options)
    assert (result["status"], result["certainty"]) == ("cancelled", "NOT_STARTED")
    assert result["workspace_changes"] == expected
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
            (result["delivery_id"],),
        ).fetchone()[0])
    assert detail["workspace_changes"] == expected

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert (replay["status"], replay["reason"], replay["certainty"]) == (
        "cancelled", "cancelled_before_invoke", "NOT_STARTED",
    )
    assert replay["workspace_changes"] == expected
    runtime.execution_metadata.assert_called_once()
    runtime.deliver_supervised.assert_not_called()


@READ_ONLY_HOST
def test_read_only_cancel_without_probe_keeps_unavailable_on_live_and_replay(repo: Path, monkeypatch) -> None:
    """#1065: a read-only cancel with no probe evidence keeps explicit unavailable on both live ask and replay."""
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import ag

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "cancel-no-probe"

    def metadata(**_kwargs):
        CoreStore(db).append_record(stream_id=stream_id, author_peer_id="user", kind="control.cancel",
                                     body="stop", targets=["ag"], idempotency_key="cancel-1065-no-probe",
                                     created_at="2026-12-20T00:00:00Z")
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime, "execution_metadata", Mock(side_effect=metadata))
    monkeypatch.setattr(runtime, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))
    options = dict(runtime=runtime, workspace=repo, stream_id=stream_id, request_id="cancel-no-probe")

    expected = {"status": "unavailable", "reason": workspace_changes.COMPARISON_UNKNOWN}
    result = ask_mod.ask(db, "ag", "look", **options)
    assert (result["status"], result["certainty"]) == ("cancelled", "NOT_STARTED")
    assert result["workspace_changes"] == expected
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='cancelled_before_invoke'",
            (result["delivery_id"],),
        ).fetchone()[0])
    assert "workspace_changes" not in detail

    replay = ask_mod.ask(db, "ag", "look", **options)
    assert (replay["status"], replay["reason"], replay["certainty"]) == (
        "cancelled", "cancelled_before_invoke", "NOT_STARTED",
    )
    assert replay["workspace_changes"] == expected
    runtime.execution_metadata.assert_called_once()
    runtime.deliver_supervised.assert_not_called()


@READ_ONLY_HOST
def test_read_only_probe_merge_keeps_newer_local_over_older_persisted(repo: Path, monkeypatch) -> None:
    """#1065: an older claimant's persisted probe result must not override a successor's newer local probe result."""
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions import bridge as bridge_mod
    from peerhub.extensions.adapters import ag
    from peerhub.extensions.bridge_claims import StaleClaimError

    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)
    db = repo.parent / "store" / "core.db"
    stream_id = "probe-order-takeover"

    runtime1 = CliRuntimeTarget("ag", repo, command=["must-not-launch"])

    def metadata1(**_kwargs):
        assert runtime1.workspace_probe_scope is not None
        with runtime1.workspace_probe_scope():
            (repo / "probe.txt").touch()
        return {"ag_transport": "stream"}

    monkeypatch.setattr(runtime1, "execution_metadata", Mock(side_effect=metadata1))
    monkeypatch.setattr(runtime1, "deliver_supervised", Mock(side_effect=AssertionError("turn launched")))

    def expire_before_invoke(_self, point: str) -> None:
        if point == "bridge.before_session_resolve":
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE bridge_claims SET expires_at=0 WHERE stream_id=? AND peer_id='ag'", (stream_id,))

    with monkeypatch.context() as takeover:
        takeover.setattr(bridge_mod.Bridge, "_fire", expire_before_invoke)
        with pytest.raises(StaleClaimError):
            ask_mod.ask(db, "ag", "look", runtime=runtime1, workspace=repo, stream_id=stream_id,
                        request_id="probe-order")

    runtime2 = CliRuntimeTarget("ag", repo, command=["must-not-launch"])

    def metadata2(**_kwargs):
        assert runtime2.workspace_probe_scope is not None
        with runtime2.workspace_probe_scope():
            (repo / "probe.txt").unlink()
        return {"ag_transport": "stream"}

    def supervised(_session, _record, _catch_up, publish):
        publish({})
        yield ("started", "exec")
        runtime2.workspace_tree_exited = True
        assert runtime2.workspace_after_exit is not None
        runtime2.workspace_after_exit()
        yield ("terminal", {"response": "answer"})

    monkeypatch.setattr(runtime2, "execution_metadata", Mock(side_effect=metadata2))
    monkeypatch.setattr(runtime2, "deliver_supervised", supervised)

    result = ask_mod.ask(db, "ag", "look", runtime=runtime2, workspace=repo, stream_id=stream_id,
                         request_id="probe-order")
    assert result["status"] == "workspace_changed"
    assert result["response"] is None
    assert result["workspace_changes"]["count"] == 1
    assert result["workspace_changes"]["files"] == [{"path": "probe.txt", "change": "deleted"}]


def test_read_only_probe_merge_orders_persisted_and_local_by_seq(repo: Path, monkeypatch) -> None:
    """#1065: merging persisted and local probe evidence picks the higher bridge_evidence seq in both directions."""
    from peerhub.core.models import Peer, Stream
    from peerhub.core.store import CoreStore
    from peerhub.core.workspace import Workspace
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore

    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    db = repo.parent / "store" / "core.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    lineage = Workspace(db.parent)
    store = CoreStore(db)
    store.register_peer(Peer(peer_id="user"))
    store.register_peer(Peer(peer_id="ag", adapter_ref="ag"))
    store.create_stream(Stream(stream_id="s1", members=["user", "ag"]))
    claims = ClaimStore(db, generation=lineage.generation)
    bridge = Bridge(store, claims)
    token = claims.acquire("ag", "s1", "owner-1", 60.0)

    runtime = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    collector = ask_mod._WorkspaceEvidence(bridge, token, runtime, writable=False)
    delivery_id = "s1:ag:rec-1:1"
    collector.bind_delivery(delivery_id)

    # Local probe persists `added` at seq S1.
    with collector.probe_scope():
        (repo / "probe.txt").touch()
    assert collector._read_only_receipt()["files"] == [{"path": "probe.txt", "change": "added"}]

    # A newer persisted probe at seq S2 > S1 overrides the older local result.
    bridge._note(
        token,
        delivery_id,
        "workspace_probe_finished",
        probe_id="newer-persisted",
        workspace_changes={
            "status": "observed",
            "count": 1,
            "files": [{"path": "probe.txt", "change": "deleted"}],
            "head_changed": False,
            "partial": False,
        },
        path_ids=[collector._path_identity("probe.txt")],
    )
    collector._load_persisted_probes(delivery_id)
    assert collector._read_only_receipt()["files"] == [{"path": "probe.txt", "change": "deleted"}]

    # A subsequent local probe at seq S3 > S2 is not overridden by reloading older persisted S2.
    with collector.probe_scope():
        (repo / "probe.txt").write_text("modified\n", encoding="utf-8")
    assert collector._read_only_receipt()["files"] == [{"path": "probe.txt", "change": "modified"}]
    collector._load_persisted_probes(delivery_id)
    assert collector._read_only_receipt()["files"] == [{"path": "probe.txt", "change": "modified"}]


def test_read_only_probe_merge_caps_display_after_takeover(repo: Path, monkeypatch) -> None:
    """#1260: a deletion beyond the successor's display cap supersedes the older addition."""
    from peerhub.core.models import Peer, Stream
    from peerhub.core.store import CoreStore
    from peerhub.core.workspace import Workspace
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore

    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    db = repo.parent / "store" / "core.db"
    db.parent.mkdir()
    lineage = Workspace(db.parent)
    store = CoreStore(db)
    store.register_peer(Peer(peer_id="user"))
    store.register_peer(Peer(peer_id="ag", adapter_ref="ag"))
    store.create_stream(Stream(stream_id="s1", members=["user", "ag"]))
    now = 100.0
    claims = ClaimStore(db, generation=lineage.generation, clock=lambda: now)
    bridge = Bridge(store, claims)
    delivery_id = "s1:ag:rec-1:1"
    first_token = claims.acquire("ag", "s1", "owner-1", 60.0)
    first = ask_mod._WorkspaceEvidence(bridge, first_token, CliRuntimeTarget("ag", repo), writable=False)
    first.bind_delivery(delivery_id)

    paths = [f"sk-{index:010d}.txt" for index in range(workspace_changes.SHOWN_FILES + 1)]
    omitted_path = max(paths, key=first._path_identity)
    for path in paths:
        if path != omitted_path:
            (repo / path).touch()
    with first.probe_scope():
        (repo / omitted_path).touch()

    now += 61.0
    second_token = claims.acquire("ag", "s1", "owner-2", 60.0)
    second = ask_mod._WorkspaceEvidence(bridge, second_token, CliRuntimeTarget("ag", repo), writable=False)
    second.bind_delivery(delivery_id)
    with second.probe_scope():
        for path in paths:
            (repo / path).unlink()

    result = bridge.read_probe_changes(second_token, delivery_id)
    assert result is not None and result["status"] == "observed"
    assert result["files"] == [{"path": "[REDACTED].txt", "change": "deleted"}] * workspace_changes.SHOWN_FILES
    assert result["count"] == len(paths)
    assert result["partial"] is True
    assert result["summary"].startswith(f"changed: {len(paths)} files")
    reader = ask_mod._WorkspaceEvidence(bridge, second_token, CliRuntimeTarget("ag", repo), writable=False)
    reader.bind_delivery(delivery_id)
    assert reader._read_only_receipt() == result


@pytest.mark.parametrize("terminated", [True, False])
def test_read_only_workspace_requires_the_job_to_be_empty(monkeypatch, terminated) -> None:
    from peerhub.extensions.adapters.process import BoundedProcess

    active = True
    calls = []

    def terminate():
        nonlocal active
        calls.append("terminate")
        active = not terminated
        return terminated

    child = BoundedProcess([sys.executable], stdin=None, cwd=".", env={})
    monkeypatch.setattr(child, "_proc", SimpleNamespace(poll=lambda: 0, wait=lambda **_: 0, returncode=0,
                                                       pid=1, stdout=None, stderr=None))
    monkeypatch.setattr(child, "_containment_job", SimpleNamespace(active=lambda: active, terminate=terminate,
                                                                  close=lambda: calls.append("close")))
    child._stdin_done.set()
    assert child.wait().tree_exited is terminated
    assert calls == ["terminate", "close"]


def test_read_only_workspace_inventories_ignored_files_and_git_metadata(repo: Path, monkeypatch) -> None:
    (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    before = tree.snapshot()
    (repo / "ignored.txt").write_text("new\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "pre-commit").write_text("changed\n", encoding="utf-8")
    _git(repo, "config", "core.hooksPath", ".git/hooks")
    _git(repo, "-c", "core.logAllRefUpdates=false", "branch", "extra")
    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert {file["path"] for file in workspace_changes.changes(before, after)["files"]} == {
        "ignored.txt", ".git/config", ".git/hooks/pre-commit", ".git/refs/heads/extra"}
    monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", 1)
    assert tree.snapshot()["partial"]


def _read_only_fixture_tree(root: Path, git_dir: Path, common_dir: Path,
                            monkeypatch: pytest.MonkeyPatch) -> workspace_changes.ReadOnlyWorkspace:
    monkeypatch.setattr(workspace_changes, "read_only_git_roots", lambda _: (root, git_dir, common_dir))
    monkeypatch.setattr(workspace_changes, "_head_ref_chain", lambda *_: [])
    tree = workspace_changes.ReadOnlyWorkspace.discover(root)
    assert tree is not None
    return tree


@pytest.mark.parametrize("layout", ["linked", "main", "separate-git-dir"])
def test_read_only_workspace_ignores_sibling_index(tmp_path: Path, monkeypatch, layout: str) -> None:
    from peerhub.extensions.ask import _check_read_only_terminal

    root = tmp_path / layout
    root.mkdir()
    common_dir = tmp_path / "main" / ".git" if layout != "separate-git-dir" else tmp_path / "git-admin"
    git_dir = common_dir / "worktrees" / "linked" if layout == "linked" else common_dir
    git_dir.mkdir(parents=True)
    own_index = git_dir / "index"
    own_index.write_bytes(b"own before")
    sibling_index = common_dir / "worktrees" / "sibling" / "index"
    sibling_index.parent.mkdir(parents=True)
    sibling_index.write_bytes(b"sibling before")
    tree = _read_only_fixture_tree(root, git_dir, common_dir, monkeypatch)
    before = tree.baseline_snapshot()
    terminal = {"response": "reply", "reply_complete": True}

    sibling_index.write_bytes(b"sibling after")
    evidence = workspace_changes.changes(before, tree.snapshot())
    assert _check_read_only_terminal(terminal, evidence)["response"] == "reply"

    own_index.write_bytes(b"own after")
    evidence = workspace_changes.changes(before, tree.snapshot())
    assert evidence["files"] == [{"path": ".git/index", "change": "modified"}]
    result = _check_read_only_terminal(terminal, evidence)
    assert (result["reason"], result["response"]) == ("workspace_changed", None)


@pytest.mark.parametrize("write", ["none", "tracked", "untracked", "ref", "existing-object"])
def test_read_only_workspace_reports_git_object_payload(tmp_path: Path, monkeypatch, write: str) -> None:
    from peerhub.extensions.ask import _check_read_only_terminal

    git_dir = tmp_path / ".git"
    (git_dir / "refs" / "heads").mkdir(parents=True)
    objects = git_dir / "objects"

    def loose_object(data: bytes) -> tuple[Path, bytes]:
        oid = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        return objects / oid[:2] / oid[2:], zlib.compress(data)

    existing, existing_data = loose_object(b"blob 3\0old")
    existing.parent.mkdir(parents=True)
    existing.write_bytes(existing_data)
    added, added_data = loose_object(b"tree 0\0")
    assert added.parent != existing.parent
    tracked = tmp_path / "tracked.txt"
    tracked.write_bytes(b"tracked before")
    ref = git_dir / "refs" / "heads" / "branch"
    ref.write_bytes(b"1" * 40 + b"\n")
    tree = _read_only_fixture_tree(tmp_path, git_dir, git_dir, monkeypatch)
    before = tree.baseline_snapshot()

    added.parent.mkdir()
    added.write_bytes(added_data)
    controls = {"tracked": tracked, "untracked": tmp_path / "untracked.txt", "ref": ref,
                "existing-object": existing}
    if write != "none":
        controls[write].write_bytes(b"changed")

    evidence = workspace_changes.changes(before, tree.snapshot())
    assert not evidence["partial"]
    terminal = {"response": "reply", "reply_complete": True}
    result = _check_read_only_terminal(terminal, evidence)
    if write == "none":
        assert evidence["files"] == []
        assert result["response"] == "reply"
    else:
        assert evidence["files"] == [{"path": controls[write].relative_to(tmp_path).as_posix(),
                                      "change": "added" if write == "untracked" else "modified"}]
        assert (result["reason"], result["response"]) == ("workspace_changed", None)


@pytest.mark.parametrize("skipped", [False, True])
def test_read_only_workspace_ignores_freshened_loose_object(tmp_path: Path, monkeypatch, skipped: bool) -> None:
    # #1133: Git freshens an existing object's mtime; same content is incidental, changed content is not.
    git_dir = tmp_path / ".git"
    data = zlib.compress(b"blob 3\0old")
    oid = hashlib.sha1(b"blob 3\0old", usedforsecurity=False).hexdigest()
    existing = git_dir / "objects" / oid[:2] / oid[2:]
    existing.parent.mkdir(parents=True)
    existing.write_bytes(data)
    os.utime(existing, ns=(1_000_000_000, 1_000_000_000))
    if skipped:
        monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 1)
    tree = _read_only_fixture_tree(tmp_path, git_dir, git_dir, monkeypatch)
    before = tree.baseline_snapshot()

    os.utime(existing)
    freshened = workspace_changes.changed_paths(before, tree.snapshot())
    # Without a digest, a stat change still counts.
    assert freshened == ({".git/objects/" + oid[:2] + "/" + oid[2:]: "modified"} if skipped else {})
    if skipped:  # a size-only change with the baseline mtime restored still counts
        os.utime(existing, ns=(1_000_000_000, 1_000_000_000))
        assert workspace_changes.changed_paths(before, tree.snapshot()) == {}
        existing.write_bytes(data + b"\0")
        os.utime(existing, ns=(1_000_000_000, 1_000_000_000))
        assert workspace_changes.changed_paths(before, tree.snapshot()) == {
            ".git/objects/" + oid[:2] + "/" + oid[2:]: "modified"}
    existing.write_bytes(b"different bytes")
    assert workspace_changes.changed_paths(before, tree.snapshot()) == {
        ".git/objects/" + oid[:2] + "/" + oid[2:]: "modified"}
    existing.unlink()
    assert workspace_changes.changed_paths(before, tree.snapshot()) == {
        ".git/objects/" + oid[:2] + "/" + oid[2:]: "deleted"}


def test_read_only_linked_worktree_ignores_freshened_shared_object(repo: Path) -> None:
    # #1133: another worktree re-writes an existing loose object; Git only freshens its mtime.
    sibling, asked = repo.parent / "sibling", repo.parent / "asked"
    _git(repo, "worktree", "add", "-qb", "sibling", str(sibling))
    _git(repo, "worktree", "add", "-qb", "asked", str(asked))
    oid = subprocess.check_output(["git", "hash-object", "kept.txt"], cwd=sibling, text=True).strip()
    loose = repo / ".git" / "objects" / oid[:2] / oid[2:]
    os.utime(loose, ns=(1_000_000_000, 1_000_000_000))
    tree = workspace_changes.ReadOnlyWorkspace.discover(asked)
    assert tree is not None
    before = tree.snapshot()
    _git(sibling, "hash-object", "-w", "kept.txt")
    assert loose.stat().st_mtime_ns != 1_000_000_000
    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {}


def test_read_only_workspace_ignores_commit_graph_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.ask import _check_read_only_terminal

    root = tmp_path / "checkout"
    root.mkdir()
    common_dir = tmp_path / "main" / ".git"
    git_dir = common_dir / "worktrees" / "checkout"
    git_dir.mkdir(parents=True)
    info = common_dir / "objects" / "info"
    split = info / "commit-graphs"
    split.mkdir(parents=True)
    single = info / "commit-graph"
    single.write_bytes(b"old graph")
    old_layer = split / "graph-old.graph"
    old_layer.write_bytes(b"old layer")
    packs = info / "packs"
    packs.write_bytes(b"previous pack list")
    tree = _read_only_fixture_tree(root, git_dir, common_dir, monkeypatch)
    before = tree.baseline_snapshot()
    terminal = {"response": "reply", "reply_complete": True}

    single.write_bytes(b"new graph")
    old_layer.unlink()
    (split / "graph-new.graph").write_bytes(b"new layer")
    evidence = workspace_changes.changes(before, tree.snapshot())
    assert not evidence["partial"]
    assert evidence["files"] == []
    assert _check_read_only_terminal(terminal, evidence)["response"] == "reply"

    packs.write_bytes(b"changed pack list")
    evidence = workspace_changes.changes(before, tree.snapshot())
    assert evidence["files"] == [{"path": "../.git-common/objects/info/packs", "change": "modified"}]
    result = _check_read_only_terminal(terminal, evidence)
    assert (result["reason"], result["response"]) == ("workspace_changed", None)


def test_read_only_workspace_reports_sibling_path_from_subdirectory(repo: Path) -> None:
    lane = repo / "lane"
    lane.mkdir()
    tree = workspace_changes.ReadOnlyWorkspace.discover(lane)
    assert tree is not None
    before = tree.snapshot()
    (repo / "kept.txt").write_text("updated\n", encoding="utf-8")
    result = workspace_changes.changes(before, tree.snapshot())
    assert not result["partial"]
    assert result["files"] == [{"path": "kept.txt", "change": "modified"}]


def test_read_only_workspace_reports_repo_root_conftest_from_subdirectory(repo: Path) -> None:
    lane = repo / "lane"
    lane.mkdir()
    conftest = repo / "conftest.py"
    conftest.write_text("value = 1\n", encoding="utf-8")
    tree = workspace_changes.ReadOnlyWorkspace.discover(lane)
    assert tree is not None
    before = tree.snapshot()
    assert workspace_changes.changed_paths(before, tree.snapshot()) == {}
    conftest.write_text("value = 2\n", encoding="utf-8")
    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {"conftest.py": "modified"}


@pytest.mark.parametrize("limit", ["ordinary", "venv", "neither"])
def test_read_only_venv_entry_budget_and_ag_preflight(repo: Path, monkeypatch, limit: str) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.runtime_contract import PrespawnError

    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    clean = tree.snapshot()
    assert not clean["partial"]
    ordinary_cap = len(clean["entries"])
    monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", ordinary_cap)
    packages = repo / "environment" / "Lib" / "site-packages"
    packages.mkdir(parents=True)
    for i in range(ordinary_cap + 1):
        (packages / f"pkg{i}.py").write_text("# package\n", encoding="utf-8")
    if limit != "ordinary":
        (repo / "environment" / "pyvenv.cfg").write_text("home = python\n", encoding="utf-8")
    if limit == "venv":
        monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", 2 * ordinary_cap + 10)
        monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_VENV_ENTRIES", ordinary_cap)

    snapshot = tree.snapshot()
    monkeypatch.setattr(ask_mod, "sys", SimpleNamespace(platform="win32"))
    target = CliRuntimeTarget("ag", repo, command=["must-not-launch"])
    bridge = SimpleNamespace(claims=SimpleNamespace(db_path=str(repo.parent / "core.db")))
    collector = ask_mod._WorkspaceEvidence(bridge, None, target, writable=False)
    if limit == "neither":
        collector.begin("delivery", 1)
        assert target.workspace_contain_tree
        assert not snapshot["partial"] and snapshot["paths_complete"]
        unchanged = tree.snapshot()
        assert not unchanged["partial"] and workspace_changes.changed_paths(snapshot, unchanged) == {}
        added = packages / "added.py"
        added.write_text("# added\n", encoding="utf-8")
        after = tree.snapshot()
        assert not after["partial"]
        assert workspace_changes.changed_paths(snapshot, after)[added.relative_to(repo).as_posix()] == "added"
    else:
        cause = "venv_entry_limit" if limit == "venv" else "entry_limit"
        with pytest.raises(PrespawnError, match=f"baseline refused: {cause} "):
            collector.begin("delivery", 1)
        assert snapshot["partial"] and not snapshot["paths_complete"]


@pytest.mark.parametrize("relative_path", [
    "pyvenv.cfg", "Lib/site-packages/start.pth", "Lib/site-packages/sitecustomize.py",
    "Lib/site-packages/usercustomize.py", "Lib/site-packages/__pycache__/sitecustomize.cpython-314.pyc",
    "Scripts/python.exe", "bin/python",
    "Lib/site-packages/_virtualenv.py", "Lib/site-packages/_distutils_hack/override.py", "src/app.py",
])
def test_read_only_venv_hashes_startup_and_non_payload_files(repo: Path, relative_path: str) -> None:
    venv = repo / "environment"
    (venv / "Lib/site-packages").mkdir(parents=True)
    config = venv / "pyvenv.cfg"
    config.write_bytes(b"home = python\n")
    path = venv / relative_path
    if path != config:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"before\n")
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    before = tree.snapshot()
    _rewrite_preserving_size_and_mtime(path)
    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {f"environment/{relative_path}": "modified"}


def _symlink_helper(monkeypatch):
    targets: dict[Path, str] = {}
    patched_links = False
    real_lstat = Path.lstat
    real_readlink = os.readlink

    def make_link(link_path: Path, target_str: str) -> None:
        nonlocal patched_links
        if link_path.is_symlink() or link_path.exists():
            link_path.unlink()
        targets.pop(link_path, None)
        try:
            link_path.symlink_to(target_str, target_is_directory=(link_path.parent / target_str).is_dir())
        except OSError:
            # Unprivileged Windows hosts cannot create symlinks; simulate lstat/readlink.
            link_path.write_text("placeholder", encoding="utf-8")
            targets[link_path] = target_str
            if not patched_links:
                def fake_lstat(path: Path):
                    info = real_lstat(path)
                    if path in targets:
                        values = list(info)
                        values[stat.ST_MODE] = stat.S_IFLNK | 0o777
                        return os.stat_result(values)
                    return info

                def fake_readlink(path: Path | str) -> str:
                    resolved = Path(path)
                    if resolved in targets:
                        return targets[resolved]
                    return real_readlink(path)

                monkeypatch.setattr(Path, "lstat", fake_lstat)
                monkeypatch.setattr(os, "readlink", fake_readlink)
                patched_links = True

    def remove_link(link_path: Path) -> None:
        targets.pop(link_path, None)
        if link_path.is_symlink() or link_path.exists():
            link_path.unlink()

    return make_link, remove_link, lambda: patched_links


def test_read_only_venv_symlinks_keep_snapshot_partial(repo: Path, monkeypatch) -> None:
    venv = repo / "environment"
    (venv / "lib" / "python3.15" / "site-packages").mkdir(parents=True)
    (venv / "bin").mkdir()
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    in_venv_link = venv / "lib64"
    venv_escape_link = venv / "bin" / "python"
    outside_target = repo.parent / "outside-target.txt"
    outside_target.write_text("external\n", encoding="utf-8")

    make_link, remove_link, is_patched = _symlink_helper(monkeypatch)

    # An internal venv symlink (lib64 -> lib) keeps the snapshot partial.
    make_link(in_venv_link, "lib")
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    internal_snap = tree.snapshot()
    assert internal_snap["entries"]["environment/lib64"] == ("?", "link:lib", False)
    assert internal_snap["partial"] and not internal_snap["paths_complete"]

    # An external venv symlink also keeps the snapshot partial.
    remove_link(in_venv_link)
    make_link(venv_escape_link, str(outside_target))
    escape_snap = tree.snapshot()
    assert escape_snap["entries"]["environment/bin/python"] == ("?", f"link:{os.readlink(venv_escape_link)}", False)
    if not is_patched():
        assert venv_escape_link.resolve(strict=True) == outside_target.resolve(strict=True)
    assert escape_snap["partial"] and not escape_snap["paths_complete"]


def _rewrite_preserving_size_and_mtime(path: Path) -> None:
    original = path.stat()
    data = path.read_bytes()
    path.write_bytes(data.replace(data[:1], b"#", 1))
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))


@pytest.mark.parametrize("layout", ["repo-root", "fixture", "missing-home"])
def test_read_only_venv_marker_does_not_disable_source_hashing(repo: Path, layout: str) -> None:
    root = repo if layout == "repo-root" else repo / "fixture"
    app = root / "src/app.py"
    app.parent.mkdir(parents=True)
    app.write_bytes(b"before\n")
    marker = b"version = 3.15\n" if layout == "missing-home" else b"home = python\n"
    (root / "pyvenv.cfg").write_bytes(marker)
    if layout != "fixture":
        (root / "Lib/site-packages").mkdir(parents=True)
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    before = tree.snapshot()
    assert not before["partial"] and workspace_changes.changed_paths(before, tree.snapshot()) == {}
    _rewrite_preserving_size_and_mtime(app)
    after = tree.snapshot()
    assert not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {app.relative_to(repo).as_posix(): "modified"}


@pytest.mark.parametrize("layout", ["Lib/site-packages", "lib/python3.15/site-packages"])
def test_read_only_venv_payload_compares_by_stat(repo: Path, layout: str) -> None:
    venv = repo / "environment"
    module = venv / layout / "package/mod.py"
    module.parent.mkdir(parents=True)
    module.write_bytes(b"before\n")
    marker = venv / "pyvenv.cfg"
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    unmarked = tree.snapshot()
    marker.write_bytes(b"home = python\n")
    before = tree.snapshot()
    cfg_path = marker.relative_to(repo).as_posix()
    assert workspace_changes.changed_paths(unmarked, before)[cfg_path] == "added"
    _rewrite_preserving_size_and_mtime(module)
    same_stat = tree.snapshot()
    assert not before["partial"] and not same_stat["partial"]
    assert workspace_changes.changed_paths(before, same_stat) == {}
    module.write_bytes(b"changed size\n")
    resized = tree.snapshot()
    assert not resized["partial"]
    assert workspace_changes.changed_paths(same_stat, resized) == {module.relative_to(repo).as_posix(): "modified"}
    marker.unlink()
    unmarked = tree.snapshot()
    assert not unmarked["partial"]
    assert workspace_changes.changed_paths(resized, unmarked)[cfg_path] == "deleted"


def test_read_only_snapshot_passes_deadline_to_regular_digest(repo: Path, monkeypatch) -> None:
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    real = workspace_changes._bounded_digest
    deadlines: set[float] = set()

    def digest(path: Path, allowance: int, *, deadline: float | None = None) -> tuple[str | None, int]:
        assert deadline is not None
        deadlines.add(deadline)
        return real(path, allowance, deadline=deadline)

    monkeypatch.setattr(workspace_changes, "_bounded_digest", digest)
    assert not tree.snapshot()["partial"]
    assert len(deadlines) == 1


def test_read_only_workspace_inventory_includes_shared_git_metadata(repo: Path) -> None:
    linked = repo.parent / "linked"
    _git(repo, "worktree", "add", "-qb", "linked", str(linked))
    tree = workspace_changes.ReadOnlyWorkspace.discover(linked)
    assert tree is not None
    before = tree.snapshot()
    _git(repo, "config", "core.hooksPath", ".git/hooks")
    result = workspace_changes.changes(before, tree.snapshot())
    assert not result["partial"]
    assert result["files"] == [{"path": "../.git-common/config", "change": "modified"}]


def test_read_only_workspace_ignores_sibling_git_bookkeeping(repo: Path, monkeypatch) -> None:
    sibling = repo.parent / "sibling"
    _git(repo, "worktree", "add", "-qb", "sibling", str(sibling))
    asked = repo.parent / "asked"
    _git(repo, "worktree", "add", "-qb", "asked", str(asked))

    # Recreate an existing commit so the sibling advances its ref without adding a Git object.
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, "2000-01-01T00:00:00+00:00")
    commit = ("-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "sibling commit")
    _git(sibling, *commit)
    _git(sibling, "reset", "-q", "--hard", "HEAD^")

    # Fetch the local bundle once so its pack is already present in the baseline.
    bundle = str(repo.parent / "fetch.bundle")
    _git(repo, "bundle", "create", bundle, "HEAD")
    fetch = ("fetch", "-q", "--no-tags", "--no-auto-maintenance")
    _git(repo, *fetch, "--no-write-fetch-head", bundle, "HEAD:refs/remotes/test/warmup")

    tree = workspace_changes.ReadOnlyWorkspace.discover(asked)
    assert tree is not None
    before = tree.snapshot()
    _git(repo, "worktree", "add", "-qb", "new-sibling", str(repo.parent / "new-sibling"))
    _git(repo, *fetch, bundle, "HEAD:refs/remotes/test/fetched")
    # A commit can refresh an existing loose object's mtime. Keep that write outside the inventory.
    objects = shutil.copytree(repo / ".git" / "objects", repo.parent / "sibling-objects")
    with monkeypatch.context() as patch:
        patch.setenv("GIT_OBJECT_DIRECTORY", str(objects))
        _git(sibling, *commit)
    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {}

    own_branch = subprocess.check_output(["git", "symbolic-ref", "HEAD"], cwd=asked, text=True).strip()
    _git(asked, "update-ref", own_branch, "sibling")
    assert workspace_changes.changed_paths(after, tree.snapshot())["../.git-common/" + own_branch] == "modified"

    after = tree.snapshot()
    _git(asked, "symbolic-ref", "HEAD", "refs/heads/new-sibling")
    assert workspace_changes.changed_paths(after, tree.snapshot())[".git/HEAD"] == "modified"


def test_read_only_workspace_tracks_symbolic_head_chain(repo: Path) -> None:
    asked = repo.parent / "asked"
    _git(repo, "worktree", "add", "-qb", "asked", str(asked))
    _git(asked, "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "next")
    _git(asked, "branch", "alternate", "HEAD^")
    _git(asked, "symbolic-ref", "refs/heads/current", "refs/heads/asked")
    _git(asked, "symbolic-ref", "refs/heads/alias", "refs/heads/current")
    _git(asked, "symbolic-ref", "HEAD", "refs/heads/alias")
    old_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=asked)

    tree = workspace_changes.ReadOnlyWorkspace.discover(asked)
    assert tree is not None
    before = tree.snapshot()
    assert {
        ".git/HEAD",
        "../.git-common/refs/heads/alias",
        "../.git-common/refs/heads/current",
        "../.git-common/refs/heads/asked",
    } <= before["entries"].keys()
    (repo / ".git" / "refs" / "heads" / "current").write_bytes(b"ref: refs/heads/alternate\n")
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=asked) != old_head

    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {"../.git-common/refs/heads/current": "modified"}


@pytest.mark.parametrize("path", ["logs/HEAD", "ORIG_HEAD", "refs/worktree/state"])
def test_read_only_workspace_tracks_main_worktree_metadata(repo: Path, path: str) -> None:
    metadata = repo / ".git" / path
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_bytes(b"before\n")
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    before = tree.snapshot()

    metadata.write_bytes(b"after\n")

    after = tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {f".git/{path}": "modified"}


def test_read_only_workspace_accepts_clean_checkout_with_over_cap_pack(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 16 * 1024)
    pack = repo / ".git" / "objects" / "pack" / "pack-overcap.pack"
    pack.parent.mkdir(parents=True, exist_ok=True)
    pack.write_bytes(b"PACK" + b"\x00" * (32 * 1024))
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    snap = tree.snapshot()
    assert not snap["partial"]
    assert ".git/objects/pack/pack-overcap.pack" in snap["entries"]


@pytest.fixture
def packed_repo(repo: Path) -> tuple[workspace_changes.ReadOnlyWorkspace, Path, str]:
    _git(repo, "repack", "-ad")
    (pack,) = (repo / ".git" / "objects" / "pack").glob("*.pack")
    pack.chmod(pack.stat().st_mode | stat.S_IWRITE)
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    return tree, pack, pack.relative_to(repo).as_posix()


def test_read_only_workspace_detects_pack_rewrite_with_same_stat(packed_repo) -> None:
    tree, pack, label = packed_repo
    original = pack.stat()
    before = tree.snapshot()
    with pack.open("r+b") as handle:
        handle.seek(-1, os.SEEK_END)
        last_byte = handle.read(1)
        handle.seek(-1, os.SEEK_END)
        handle.write(bytes([last_byte[0] ^ 1]))
    os.utime(pack, ns=(original.st_atime_ns, original.st_mtime_ns))
    after = tree.snapshot()
    current = pack.stat()
    fields = ("st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns")
    assert all(getattr(original, field) == getattr(current, field) for field in fields)
    assert not before["partial"] and not after["partial"]
    changes = workspace_changes.changed_paths(before, after)
    assert changes == {label: "modified"}, changes


def test_read_only_workspace_marks_over_budget_pack_partial(packed_repo, monkeypatch) -> None:
    tree, pack, label = packed_repo
    (idx,) = (pack.parent).glob("*.idx")
    idx.chmod(idx.stat().st_mode | stat.S_IWRITE)
    idx_label = idx.relative_to(pack.parents[3]).as_posix()
    before = tree.snapshot()
    monkeypatch.setattr(workspace_changes, "MAX_TOTAL_PACK_HASH_BYTES", idx.stat().st_size - 1)
    after = tree.snapshot()
    assert after["partial"], "over-budget pack metadata did not mark the snapshot partial"
    assert after["paths_complete"]
    assert after["entries"][idx_label][1:3] == (None, True)
    assert workspace_changes.changed_paths(before, after) == {}

    idx.write_bytes(idx.read_bytes() + b"\x00")
    modified = tree.snapshot()
    assert modified["partial"]
    assert workspace_changes.changed_paths(after, modified) == {idx_label: "modified"}


def test_read_only_workspace_detects_interior_pack_rewrite_with_same_stat(repo: Path) -> None:
    (repo / "blob.bin").write_bytes(os.urandom(8192))
    _git(repo, "add", "blob.bin")
    _git(repo, "commit", "-q", "-m", "large blob")
    _git(repo, "repack", "-ad")
    (pack,) = (repo / ".git" / "objects" / "pack").glob("*.pack")
    pack.chmod(pack.stat().st_mode | stat.S_IWRITE)
    label = pack.relative_to(repo).as_posix()
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    original = pack.stat()
    assert original.st_size > 256
    before_bytes = pack.read_bytes()
    before = tree.snapshot()
    assert not before["partial"]

    midpoint = original.st_size // 2
    with pack.open("r+b") as handle:
        handle.seek(midpoint)
        mid_byte = handle.read(1)
        handle.seek(midpoint)
        handle.write(bytes([mid_byte[0] ^ 1]))
    os.utime(pack, ns=(original.st_atime_ns, original.st_mtime_ns))

    after_bytes = pack.read_bytes()
    assert after_bytes[:64] == before_bytes[:64]
    assert after_bytes[-64:] == before_bytes[-64:]
    current = pack.stat()
    fields = ("st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns")
    assert all(getattr(original, field) == getattr(current, field) for field in fields)
    after = tree.snapshot()
    assert not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {label: "modified"}


def test_read_only_workspace_marks_large_pack_over_budget_partial(repo: Path, monkeypatch) -> None:
    (repo / "blob.bin").write_bytes(os.urandom(8192))
    _git(repo, "add", "blob.bin")
    _git(repo, "commit", "-q", "-m", "large blob")
    _git(repo, "repack", "-ad")
    (pack,) = (repo / ".git" / "objects" / "pack").glob("*.pack")
    (idx,) = (repo / ".git" / "objects" / "pack").glob("*.idx")
    pack.chmod(pack.stat().st_mode | stat.S_IWRITE)
    label = pack.relative_to(repo).as_posix()
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    budget = idx.stat().st_size + 256
    assert pack.stat().st_size > budget
    monkeypatch.setattr(workspace_changes, "MAX_TOTAL_PACK_HASH_BYTES", budget)
    snap = tree.snapshot()
    assert snap["partial"]
    assert snap["paths_complete"]
    assert snap["entries"][label][1:3] == (None, True)


def test_read_only_workspace_unchanged_pack_is_complete(packed_repo) -> None:
    tree, _, _ = packed_repo
    before, after = tree.snapshot(), tree.snapshot()
    assert not before["partial"] and not after["partial"]
    assert workspace_changes.changed_paths(before, after) == {}


@pytest.mark.parametrize("limit", ["none", "hash", "paths"])
def test_read_only_snapshot_keeps_evidence_from_every_root(repo: Path, monkeypatch, limit: str) -> None:
    from peerhub.extensions.ask import _WorkspaceEvidence

    middle = repo.parent / "middle"
    later = repo.parent / "later"
    for root in (middle, later):
        shutil.copytree(repo, root)
    primary_tree, middle_tree, later_tree = (
        workspace_changes.ReadOnlyWorkspace.discover(root) for root in (repo, middle, later)
    )
    assert primary_tree is not None and middle_tree is not None and later_tree is not None
    trees = [primary_tree, middle_tree, later_tree]
    evidence = _WorkspaceEvidence(None, None, SimpleNamespace(env={}), writable=False)
    before = evidence._read_only_snapshot(trees, baseline=True)
    assert not before["partial"]
    (later / "kept.txt").write_text("later edit\n", encoding="utf-8")
    if limit == "hash":
        monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 16 * 1024)
        (middle / "large.bin").write_bytes(b"x" * (32 * 1024))
        (later / "removed.txt").unlink()
    elif limit == "paths":
        entry_count = len(middle_tree.snapshot()["entries"])
        monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", entry_count)
        for i in range(entry_count):
            (middle / f"added-{i}").touch()
        (later / "removed.txt").unlink()

    after = evidence._read_only_snapshot(trees)
    assert after["partial"] == (limit != "none")
    expected = {"kept.txt", "../add-dir-1/.", "../add-dir-2/kept.txt"}
    assert not (missing := expected - after["entries"].keys()), missing
    assert after.get("paths_complete", not after["partial"]) == (limit != "paths")
    changes = workspace_changes.changed_paths(before, after)
    assert changes["../add-dir-2/kept.txt"] == "modified"
    if limit == "hash":
        assert changes == {"../add-dir-1/large.bin": "added", "../add-dir-2/kept.txt": "modified",
                           "../add-dir-2/removed.txt": "deleted"}
    elif limit == "paths":
        assert changes["../add-dir-2/removed.txt"] == "deleted"
        assert not any(k.startswith("../add-dir-1/") and v == "deleted" for k, v in changes.items())
    else:
        assert changes == {"../add-dir-2/kept.txt": "modified"}


def test_read_only_before_release_and_after_exit_with_partial_secondary_root(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.runtime_contract import RuntimeTargetError

    secondary = repo.parent / "secondary"
    shutil.copytree(repo, secondary)
    primary_tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    secondary_tree = workspace_changes.ReadOnlyWorkspace.discover(secondary)
    assert primary_tree is not None and secondary_tree is not None
    trees = [primary_tree, secondary_tree]

    target = CliRuntimeTarget("cc", repo, command=[sys.executable], timeout_s=10, writable=False,
                              add_dirs=(secondary,))
    evidence = ask_mod._WorkspaceEvidence(SimpleNamespace(claims=SimpleNamespace(db_path=str(repo.parent / "core.db"))),
                                          SimpleNamespace(), target, writable=False)
    evidence.read_only_trees = trees
    evidence.before = evidence._read_only_snapshot(trees, baseline=True)
    assert not evidence.before["partial"]

    # before_release must refuse if the secondary root becomes partial.
    entry_count = len(secondary_tree.snapshot()["entries"])
    monkeypatch.setattr(workspace_changes, "MAX_READ_ONLY_ENTRIES", entry_count)
    for i in range(entry_count):
        (secondary / f"extra-{i}").touch()
    with pytest.raises(RuntimeTargetError, match="baseline could not be verified"):
        evidence.before_release()
    assert evidence.read_only_partial is True

    # Reset and test after_exit when secondary root goes partial during the turn while primary deletes a file.
    evidence.read_only_partial = False
    target.workspace_tree_exited = True
    (repo / "removed.txt").unlink()
    assert not evidence.after_exit()
    assert evidence.receipt is not None
    assert evidence.receipt["partial"] is True
    assert {"path": "removed.txt", "change": "deleted"} in evidence.receipt["files"]


def test_read_only_workspace_marks_alternates_partial(repo: Path) -> None:
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    assert not tree.snapshot()["partial"]
    linked, _, _ = _linked_tree(repo)
    alternates = repo / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text("/some/other/objects\n", encoding="utf-8")
    for watched in (tree, linked):
        snapshot = watched.snapshot()
        assert snapshot["partial"]
        assert snapshot["partial_cause_paths"] == {"alternates": str(alternates.resolve())}


def test_read_only_workspace_partial_snapshot_preserves_changes_without_inferred_deletions(
    repo: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 16 * 1024)
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    before = tree.snapshot()
    assert not before["partial"]
    pack = repo / ".git" / "objects" / "pack" / "pack-added.pack"
    pack.parent.mkdir(parents=True, exist_ok=True)
    pack.write_bytes(b"PACK" + b"\x00" * (32 * 1024))
    (repo / "kept.txt").write_text("updated\n", encoding="utf-8")
    result = workspace_changes.changes(before, tree.snapshot())
    assert {item["path"]: item["change"] for item in result["files"]} == {
        ".git/objects/pack/pack-added.pack": "added",
        "kept.txt": "modified",
    }

    (repo / "overcap.bin").write_bytes(b"x" * (32 * 1024))
    partial_after = tree.snapshot()
    assert partial_after["partial"]
    partial_after["paths_complete"] = False
    partial_after["entries"].pop("edited.txt", None)  # simulate a truncated listing omitting an untouched entry
    partial_result = workspace_changes.changes(before, partial_after)
    assert partial_result["partial"]
    assert {item["path"]: item["change"] for item in partial_result["files"]} == {
        ".git/objects/pack/pack-added.pack": "added",
        "kept.txt": "modified",
        "overcap.bin": "added",
    }


def test_read_only_receipt_keeps_confirmed_edits_when_final_snapshot_is_partial(
    repo: Path, monkeypatch,
) -> None:
    from peerhub.extensions import ask as ask_mod

    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 16 * 1024)
    tree = workspace_changes.ReadOnlyWorkspace.discover(repo)
    assert tree is not None
    target = CliRuntimeTarget("cx", repo, command=[sys.executable], timeout_s=10, writable=False)
    target.workspace_tree_exited = True
    evidence = ask_mod._WorkspaceEvidence(SimpleNamespace(), SimpleNamespace(), target, writable=False)
    evidence.read_only_trees = [tree]
    evidence.before = tree.snapshot()
    assert not evidence.before["partial"]

    (repo / "kept.txt").write_text("updated\n", encoding="utf-8")
    (repo / "added.txt").write_text("new\n", encoding="utf-8")
    (repo / "overcap.bin").write_bytes(b"x" * (32 * 1024))
    assert not evidence.after_exit()
    assert evidence.receipt is not None
    assert evidence.receipt["status"] == "observed"
    assert evidence.receipt["partial"] is True
    assert {item["path"]: item["change"] for item in evidence.receipt["files"]} == {
        "added.txt": "added",
        "kept.txt": "modified",
        "overcap.bin": "added",
    }

    evidence.read_only_edits.clear()
    evidence.read_only_partial = False
    truncated = tree.snapshot()
    truncated["paths_complete"] = False
    truncated["entries"].pop("edited.txt", None)
    evidence._record_read_only_changes(evidence.before, truncated)
    receipt = evidence._read_only_receipt()
    assert receipt["partial"] is True
    assert "edited.txt" not in {item["path"] for item in receipt["files"]}
    assert {item["path"]: item["change"] for item in receipt["files"]} == {
        "added.txt": "added",
        "kept.txt": "modified",
        "overcap.bin": "added",
    }


def test_writable_snapshot_keeps_removals_when_unrelated_hash_is_skipped(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 32)
    (repo / "untracked.txt").write_text("bye\n", encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    assert before is not None and not before["partial"]
    (repo / "untracked.txt").unlink()
    (repo / "big.txt").write_bytes(b"x" * 64)
    after = workspace_changes.snapshot(repo)
    assert after is not None and after["partial"] is True
    result = workspace_changes.changes(before, after)
    assert result["partial"] is True
    assert {item["path"]: item["change"] for item in result["files"]} == {
        "big.txt": "added",
        "untracked.txt": "deleted",
    }


def test_read_only_ask_refuses_an_unknown_workspace_runtime(repo: Path) -> None:
    from peerhub.extensions.ask import ask
    from peerhub.extensions.runtime_contract import PrespawnError
    from tests.communication.fakes.runtime import FakeRuntimeTarget

    class UnknownRuntime(FakeRuntimeTarget):
        runtime_kind = "future-runtime"
        workspace_access = None

    runtime = UnknownRuntime()
    with pytest.raises(PrespawnError, match="observable, contained runtime"):
        ask(repo.parent / "store" / "core.db", "future-peer", "look", workspace=repo, runtime=runtime)
    assert not runtime.calls


def test_writable_ask_still_delivers_when_registration_fails(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(workspace_changes.Worktree, "_connect", locked)
    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(repo / "edited.txt")}))
    db = repo.parent / "store" / "core.db"
    result = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="registration")
    assert result["status"] == "delivered"
    assert result["workspace_changes"] == {"status": "unavailable", "reason": "interrupted_or_unproven"}
    assert (repo / "edited.txt").read_text(encoding="utf-8") == "edited by the fake peer\n"


def test_overlapping_asks_skip_comparisons(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    unknown = {"status": "unavailable", "reason": "interrupted_or_unproven"}
    snapshots: list[str | Path] = []
    snapshot = workspace_changes.snapshot

    def count_snapshot(workspace: str | Path):
        snapshots.append(workspace)
        return snapshot(workspace)

    class Runtime(CliRuntimeTarget):
        def deliver(self, external_session_id, record, catch_up, **options):
            if record.body == "outer":
                inner = ask_mod.ask(repo.parent / "second" / "core.db", "cx", "inner", workspace=repo, writable=True)
                assert inner["status"] == "delivered" and inner["workspace_changes"] == unknown
                assert len(snapshots) == 1
            yield from super().deliver(external_session_id, record, catch_up, **options)

    monkeypatch.setattr(workspace_changes, "snapshot", count_snapshot)
    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: Runtime(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(repo / "edited.txt")}))
    outer = ask_mod.ask(repo.parent / "first" / "core.db", "cx", "outer", workspace=repo, writable=True)
    assert outer["status"] == "delivered" and outer["workspace_changes"] == unknown
    assert len(snapshots) == 1


def test_rename_reports_both_ends_and_a_vanished_untracked_file_is_deleted(repo: Path) -> None:
    (repo / "scratch.txt").write_text("untracked before\n", encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    _git(repo, "mv", "kept.txt", "moved.txt")
    (repo / "scratch.txt").unlink()
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert {item["path"]: item["change"] for item in result["files"]} == {
        "kept.txt": "deleted", "moved.txt": "added", "scratch.txt": "deleted"}


def test_hash_limits_never_invent_changes_and_mark_the_evidence_partial(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASHED_FILES", 2)
    for name in ("b.txt", "c.txt", "d.txt"):
        (repo / name).write_text(name, encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    (repo / "a.txt").write_text("sorted first\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert [item["path"] for item in result["files"]] == ["a.txt"] and result["partial"] is True
    assert result["summary"] == "changed: 1 file (a.txt) (partial)"


def test_summary_is_one_line_for_any_file_name() -> None:
    line = workspace_changes.summary({"status": "observed", "count": 1, "files": [{"path": "a\nb\x1b[2J"}]})
    assert line is not None and "\n" not in line and "\x1b" not in line


def test_replayed_writable_ask_observes_nothing(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        env_extra={"FAKE_KIND": kind}))
    db = repo.parent / "store" / "core.db"
    assert ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w1")["workspace_changes"]["count"] == 0
    replay = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w1")
    assert replay["workspace_changes"] == {"status": "unavailable", "reason": "replay"}


@pytest.mark.parametrize(("mode", "certainty", "acked", "status"), [
    pytest.param("ok", "TERMINAL", 1, "recovered_terminal", id="terminal"),
    pytest.param("incomplete", "STARTED", 0, "blocked_uncertain", id="held"),
])
def test_lost_collector_never_recaptures_on_replay(repo: Path, monkeypatch, mode: str,
                                                 certainty: str, acked: int, status: str) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE
    from tests.communication.fakes import CrashInjected

    starts: list[str] = []
    snapshots: list[str | Path] = []

    class Runtime(CliRuntimeTarget):
        def deliver(self, *args, **kwargs):
            starts.append("start")
            return super().deliver(*args, **kwargs)

    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: Runtime(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        env_extra={"FAKE_KIND": kind, "FAKE_MODE": mode}))
    db = repo.parent / "store" / "core.db"
    take_snapshot = workspace_changes.snapshot
    finish = ask_mod._WorkspaceEvidence.finish

    def snapshot(workspace: str | Path):
        snapshots.append(workspace)
        return take_snapshot(workspace)

    def interrupt(*_):
        raise CrashInjected("after settlement")

    monkeypatch.setattr(workspace_changes, "snapshot", snapshot)
    monkeypatch.setattr(ask_mod._WorkspaceEvidence, "finish", interrupt)
    with pytest.raises(CrashInjected):
        ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="lost")
    with closing(sqlite3.connect(db)) as conn:
        original = conn.execute("SELECT certainty,acked,result_digest FROM bridge_deliveries").fetchone()
        assert original[:2] == (certainty, acked)
    (repo / "unrelated.txt").write_text("outside the original invocation\n", encoding="utf-8")
    monkeypatch.setattr(ask_mod._WorkspaceEvidence, "finish", finish)
    replay = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="lost")
    assert replay["status"] == status
    if acked:
        assert replay["workspace_changes"]["reason"] == "replay"
    else:
        assert replay.get("response") is None
    assert len(snapshots) == len(starts) == 1
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT certainty,acked,result_digest FROM bridge_deliveries").fetchone() == original
        assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='workspace_comparison_v1'").fetchone() == (0,)


@pytest.mark.parametrize("partial", [False, True])
def test_comparison_caps_redacted_paths_and_distinguishes_a_lower_bound(partial: bool) -> None:
    h = "a" * 40
    before = {"head": h, "entries": {"dirty.txt": ("M.", "old", False)}, "partial": False}
    after = {"head": h, "entries": {**before["entries"], **{f"secret-{n:02}": ("?", h, False) for n in range(85)}},
             "partial": partial}
    facts = workspace_changes.comparison(".", before, after, lambda path: path.replace("secret", "redacted"))
    assert facts == {"comparison_complete": not partial, "changed_count": None if partial else 85,
                     "changed_count_lower_bound": 85, "paths_omitted": 65,
                     "paths": [f"redacted-{n:02}" for n in range(20)]}


def test_inherited_git_variables_never_redirect_the_snapshot(repo: Path, tmp_path: Path, monkeypatch) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    before = workspace_changes.snapshot(repo)
    (repo / "edited.txt").write_text("after\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert [item["path"] for item in result["files"]] == ["edited.txt"]


def test_staged_file_deleted_from_the_worktree_is_deleted(repo: Path) -> None:
    (repo / "staged.txt").write_text("staged\n", encoding="utf-8")
    _git(repo, "add", "staged.txt")
    before = workspace_changes.snapshot(repo)
    (repo / "staged.txt").unlink()
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "staged.txt", "change": "deleted"}]


def test_files_over_the_hash_allowance_are_skipped_not_misreported(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 4)
    (repo / "big.txt").write_text("more than four bytes\n", encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    assert before is not None and before["entries"]["big.txt"][1:] == (None, True) and before["partial"] is True
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["count"] == 0 and result["summary"] == "changed: no files (partial)"


def test_retargeted_symlink_is_a_change(repo: Path) -> None:
    link = repo / "link"
    try:
        link.symlink_to("kept.txt")
    except OSError:
        pytest.skip("symlinks need privileges on this host")
    before = workspace_changes.snapshot(repo)
    link.unlink()
    link.symlink_to("edited.txt")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "link", "change": "added"}] or result["files"] == [{"path": "link", "change": "modified"}]


def test_summary_folds_unicode_line_separators() -> None:
    line = workspace_changes.summary({"status": "observed", "count": 1, "files": [{"path": "a b"}]})
    assert line is not None and " " not in line


def test_oversized_files_are_never_opened(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 4)
    opened: list[Path] = []
    real = workspace_changes._bounded_digest
    monkeypatch.setattr(workspace_changes, "_bounded_digest", lambda path, allowance: opened.append(path) or real(path, allowance))
    for index in range(3):
        (repo / f"big{index}.txt").write_text("more than four bytes\n", encoding="utf-8")
    snap = workspace_changes.snapshot(repo)
    assert snap is not None and snap["partial"] is True
    assert not [path for path in opened if path.name.startswith("big")]


def test_editing_an_unresolved_conflict_is_a_change(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "edited.txt").write_text("side\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "side")
    _git(repo, "checkout", "-q", "-")
    (repo / "dirty.txt").write_text("committed\n", encoding="utf-8")  # clean the fixture's dirty file
    (repo / "edited.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "main")
    subprocess.run(["git", "merge", "-q", "side"], cwd=repo, capture_output=True)  # conflicts on edited.txt
    before = workspace_changes.snapshot(repo)
    (repo / "edited.txt").write_text("resolved by hand, not yet staged\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "edited.txt", "change": "modified"}]


def test_temp_parent_skips_missing_variable_without_writing(monkeypatch, tmp_path) -> None:
    from peerhub.extensions.adapters import ask_scratch
    from peerhub.extensions.adapters.ask_scratch import temp_parent_without_probe

    monkeypatch.setattr(ask_scratch.sys, "platform", "linux")
    monkeypatch.setenv("TMPDIR", str(tmp_path / "missing"))
    monkeypatch.setenv("TEMP", str(tmp_path))
    assert temp_parent_without_probe() == tmp_path
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("spelling", ["job/../tmp", "tmp"])
def test_temp_parent_is_made_absolute_and_plain(monkeypatch, tmp_path, spelling) -> None:
    """As `gettempdir()` does: a TMPDIR with `..` or a relative one names a folder, and later checks refuse `..`."""
    from peerhub.extensions.adapters import ask_scratch

    (tmp_path / "job").mkdir()
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ask_scratch.sys, "platform", "linux")
    monkeypatch.setenv("TMPDIR", str(tmp_path / spelling) if ".." in spelling else spelling)
    assert str(ask_scratch.temp_parent_without_probe()) == str(tmp_path / "tmp")


def test_temp_parent_skips_a_directory_it_cannot_write_or_search(monkeypatch, tmp_path) -> None:
    """Another user's TMPDIR, or one on a read-only mount, falls through to the next candidate."""
    from peerhub.extensions.adapters import ask_scratch

    denied, usable = tmp_path / "denied", tmp_path / "usable"
    denied.mkdir()
    usable.mkdir()
    monkeypatch.setattr(ask_scratch.sys, "platform", "linux")
    monkeypatch.setenv("TMPDIR", str(denied))
    monkeypatch.setenv("TEMP", str(usable))
    monkeypatch.setattr(ask_scratch.os, "access",
                        lambda path, mode: not (Path(path) == denied and mode == os.W_OK | os.X_OK))
    assert ask_scratch.temp_parent_without_probe() == usable


@pytest.mark.parametrize("fallback", ["/var/tmp", "/usr/tmp", "cwd"])
def test_temp_parent_has_the_gettempdir_fallbacks(monkeypatch, tmp_path, fallback) -> None:
    from peerhub.extensions.adapters import ask_scratch

    monkeypatch.chdir(tmp_path)
    expected = os.getcwd() if fallback == "cwd" else fallback
    monkeypatch.setattr(ask_scratch.sys, "platform", "linux")
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ask_scratch.os.path, "isdir", lambda path: str(path) == expected)
    monkeypatch.setattr(ask_scratch.os, "access", lambda path, mode: True)
    assert ask_scratch.temp_parent_without_probe() == Path(expected)
