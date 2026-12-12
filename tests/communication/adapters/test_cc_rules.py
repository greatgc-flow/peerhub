"""Worker-local Claude Code permission rules and launch receipts."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.cli import main
from peerhub.extensions import ask as ask_module, batch
from peerhub.extensions.runtime_contract import reply_evidence
from tests.communication.fakes import FakeRuntimeTarget


RULES = Path(".claude/settings.local.json")
RECIPE_FIELDS = {"next_action", "rules_source", "rules_target"}


def test_brief_command_spelling(monkeypatch):
    manifest = Path("tasks.json")
    files = {
        manifest: json.dumps({"tasks": [{
            "task_id": "t", "peer": "cc", "role_file": "role.md", "prompt_file": "task.md",
        }]}),
        Path("role.md"): "Implementer grant",
        Path("task.md"): "Implement the change",
    }
    original_read, original_stat = Path.read_text, Path.stat
    size = Path(__file__).stat()
    monkeypatch.setattr(Path, "read_bytes", lambda path: files[Path(path.name)].encode())
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: files[Path(path.name)]
                        if Path(path.name) in files else original_read(path, **kw))
    monkeypatch.setattr(Path, "stat", lambda path, **kw: size
                        if Path(path.name) in files else original_stat(path, **kw))
    monkeypatch.setattr("peerhub.core.workspace.Workspace", lambda _: None)
    monkeypatch.setattr("peerhub.extensions.bridge_ledger.reap_dead_asks", lambda _: None)
    prompts = []

    def deliver(db, peer, prompt, **options):
        prompts.append(prompt)
        return dict(status="delivered", response="OK", certainty="TERMINAL", record_id="ask",
                    requested_record_id="ask", **reply_evidence(terminal=True, answer_loss=False))

    def run(tasks, **options):
        prompts.extend(task.prompt for task in tasks)
        return {"batch_id": "briefs", "max_parallel": 1, "tasks": [
            {"task_id": "t", "peer": "cc", "status": "COMPLETED",
             "stream": "batch:briefs:t", "response_position": 4},
        ]}

    monkeypatch.setattr(ask_module, "ask", deliver)
    monkeypatch.setattr(batch, "run_batch", run)
    common = ["--db", "unused.db"]
    assert main([*common, "ask", "cc", "--json", "--role-file", "role.md", "--query-file", "task.md"]) == 0
    assert main([*common, "batch", "run", str(manifest), "--batch-id", "briefs", "--max-parallel", "1"]) == 0
    assert len(prompts) == 2
    for prompt in prompts:
        assert ("\nTOOLS: Grep and Glob tools for search (Bash rg, grep and findstr are denied), Git display, read-only gh, "
                "pytest (relative paths only), Pyright. Write git diff, git log and git show as "
                "git log --no-ext-diff --no-textconv ARGS, guard first. Grep and Glob may skip directory junctions "
                "(#854): a miss there proves nothing; pass the junction or its target as the search path, or Read by path. "
                "Read-only pytest takes only -q, -v, -x, -s, -k WORD, -m WORD, -p no:NAME, --maxfail=N, --tb=STYLE, "
                "--version, --collect-only and relative test paths.\n") in prompt


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, None], ids=["missing", "inaccessible", "present"])
def test_rules_preflight_stat_only(monkeypatch, error):
    primary = Path(__file__).resolve().parents[3]
    worker = Path(__file__).resolve().parent
    source, target = (root / RULES for root in (primary, worker))
    calls = []
    lstat, open_file = Path.lstat, Path.open

    def git(argv, **kwargs):
        if argv[3:] == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{worker}\n".encode())
        assert argv[3:] == ["worktree", "list", "--porcelain", "-z"]
        return subprocess.CompletedProcess(argv, 0, stdout=f"worktree {primary}\0HEAD test\0\0".encode())

    def rules_lstat(path):
        if path in (source, target):
            calls.append(path)
            if error is not None:
                raise error(path)
            return lstat(worker)
        return lstat(path)

    def rules_open(path, *args, **kwargs):
        if path in (source, target):
            pytest.fail("preflight opened the rules file")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", git)
    monkeypatch.setattr(Path, "lstat", rules_lstat)
    monkeypatch.setattr(Path, "open", rules_open)
    paths = ask_module._missing_cc_rules(worker)
    assert paths == ((source, target) if error is FileNotFoundError else None)
    assert calls == [target]


@pytest.fixture
def lane(tmp_path, monkeypatch, capsys):
    primary, worker = tmp_path / "main checkout", tmp_path / "worker checkout"
    for root in (primary, worker):
        (root / ".claude").mkdir(parents=True)
    (primary / ".git").mkdir()
    source, target = (root / RULES for root in (primary, worker))
    source.write_text("{}", encoding="utf-8")
    db = tmp_path / "store" / "core.db"
    workspace = worker
    runtime = FakeRuntimeTarget()
    state = SimpleNamespace(mode="linked", stat_calls=[], git_calls=[], content_reads=[],
                            source=source, target=target, db=db, worker=worker, runtime=runtime)
    run, lstat, open_file = subprocess.run, Path.lstat, Path.open

    def git(argv, *args, **kwargs):
        if isinstance(argv, list) and argv[:3] == ["git", "-C", str(workspace)]:
            if argv[3:] == ["rev-parse", "--show-toplevel"]:
                state.git_calls.append("root")
                if state.mode == "unresolved":
                    raise subprocess.CalledProcessError(128, argv)
                root = primary if state.mode == "same_checkout" else worker
                return subprocess.CompletedProcess(argv, 0, stdout=f"{root}\n".encode())
            if argv[3:] == ["worktree", "list", "--porcelain", "-z"]:
                state.git_calls.append("listing")
                marker = "\0bare" if state.mode == "bare" else "\0HEAD test"
                return subprocess.CompletedProcess(argv, 0, stdout=f"worktree {primary}{marker}\0\0".encode())
        return run(argv, *args, **kwargs)

    def rules_lstat(path):
        if path in (source, target):
            state.stat_calls.append(path)
            if state.mode == "inaccessible":
                raise PermissionError(path)
        return lstat(path)

    def rules_open(path, *args, **kwargs):
        if path in (source, target):
            state.content_reads.append(path)
        return open_file(path, *args, **kwargs)

    def invoke(*, peer="cc", writable=True, request=None):
        argv = ["--db", str(db), "ask", peer, "run it", "--json", "-w", str(worker), "--class", "implement"]
        if writable:
            argv.append("--writable")
        if request is not None:
            argv.extend(["--request-id", request])
        rc = main(argv)
        return rc, json.loads(capsys.readouterr().out)

    def deny():
        runtime.script_deliver(("started", "exec-denied"),
                               ("terminal", {"response": "", "empty_response": True,
                                             "denied_actions": ["Bash: python -m pytest"]}))

    monkeypatch.setattr(subprocess, "run", git)
    monkeypatch.setattr(Path, "lstat", rules_lstat)
    monkeypatch.setattr(Path, "open", rules_open)
    monkeypatch.setattr(ask_module, "build_ask_target", lambda *args, **kwargs: runtime)
    state.invoke, state.deny = invoke, deny
    return state


def test_missing_worker_file(lane):
    rc, result = lane.invoke()
    assert (rc, result["cc_allow_rules"], lane.runtime.count("deliver")) == (0, "absent", 1)
    assert lane.stat_calls == [lane.target]
    assert RECIPE_FIELDS.isdisjoint(result)


def test_present_worker_file(lane):
    lane.target.write_text("{}", encoding="utf-8")
    lane.content_reads.clear()
    rc, result = lane.invoke()
    assert (rc, result["cc_allow_rules"], lane.runtime.count("deliver")) == (0, "unchecked", 1)
    assert lane.stat_calls == [lane.target]
    assert lane.content_reads == []
    assert RECIPE_FIELDS.isdisjoint(result)


def test_inaccessible_worker_file(lane):
    lane.mode = "inaccessible"
    rc, result = lane.invoke()
    assert (rc, result["cc_allow_rules"], lane.runtime.count("deliver")) == (0, "unchecked", 1)
    assert lane.stat_calls == [lane.target]
    assert lane.content_reads == []
    assert RECIPE_FIELDS.isdisjoint(result)


def test_tool_denied_recipe(lane):
    lane.deny()
    rc, result = lane.invoke()
    assert (rc, result["status"], result["class"], lane.runtime.count("deliver")) == (1, "denied_empty", "tool_denied", 1)
    assert result["cc_allow_rules"] == "absent"
    assert result["next_action"] == "copy_cc_rules"
    assert result["rules_source"] == str(lane.source)
    assert result["rules_target"] == str(lane.target)
    assert lane.content_reads == []


def test_non_cc_peer_has_no_fact(lane):
    rc, result = lane.invoke(peer="cx")
    assert (rc, lane.runtime.count("deliver")) == (0, 1)
    assert "cc_allow_rules" not in result
    assert lane.git_calls == lane.stat_calls == []


def test_read_only_cc_skips_check(lane):
    rc, result = lane.invoke(writable=False)
    assert (rc, lane.runtime.count("deliver")) == (0, 1)
    assert "cc_allow_rules" not in result
    assert lane.git_calls == lane.stat_calls == []


@pytest.mark.parametrize("mode", ["same_checkout", "bare", "unresolved"])
def test_unresolved_copy_pair(lane, mode):
    lane.mode = mode
    rc, result = lane.invoke()
    assert (rc, result["cc_allow_rules"], lane.runtime.count("deliver")) == (0, "unchecked", 1)
    assert lane.stat_calls == []
    assert RECIPE_FIELDS.isdisjoint(result)


def test_denied_present_target_has_no_copy_action(lane):
    lane.target.write_text("{}", encoding="utf-8")
    lane.deny()
    rc, result = lane.invoke()
    assert (rc, result["class"], result["cc_allow_rules"], lane.runtime.count("deliver")) == (1, "tool_denied", "unchecked", 1)
    assert RECIPE_FIELDS.isdisjoint(result)


def test_dangling_symlink_counts_as_present(lane):
    try:
        lane.target.symlink_to("missing-rules.json")
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"cannot create a symlink: {exc}")
    lane.deny()
    rc, result = lane.invoke()
    assert (rc, result["class"], result["cc_allow_rules"]) == (1, "tool_denied", "unchecked")
    assert RECIPE_FIELDS.isdisjoint(result)


def test_settled_replay_skips_check(lane):
    lane.deny()
    rc, first = lane.invoke()
    assert (rc, first["next_action"]) == (1, "copy_cc_rules")
    lane.stat_calls.clear()
    lane.git_calls.clear()
    rc, replay = lane.invoke(request=first["request_id"])
    assert (rc, replay["class"], lane.runtime.count("deliver")) == (1, "tool_denied", 1)
    assert "cc_allow_rules" not in replay
    assert RECIPE_FIELDS.isdisjoint(replay)
    assert lane.git_calls == lane.stat_calls == []


@pytest.mark.parametrize("denied", [False, True], ids=["success", "denied"])
def test_batch_worker_fact(lane, denied):
    if denied:
        lane.deny()
    task = batch.Task(task_id="worker", peer="cc", prompt="run it", workspace=lane.worker, profile=None,
                      writable=True, task_class="implement")

    def worker_argv(task, *, stream, request_id, db, query_file):
        result = ask_module.ask(db, task.peer, task.prompt, stream_id=stream, request_id=request_id,
                                workspace=task.workspace, writable=task.writable, task_class=task.task_class)
        return [sys.executable, "-c", f"import sys; print({json.dumps(result)!r}); sys.exit({int(denied)})"]

    rows = batch.run_batch([task], batch_id="test", max_parallel=1, db=str(lane.db), argv_builder=worker_argv)
    row = rows["tasks"][0]
    assert (row["cc_allow_rules"], lane.runtime.count("deliver")) == ("absent", 1)
    if denied:
        assert (row["reason"], row["next_action"]) == ("denied_empty", "copy_cc_rules")
        assert (row["rules_source"], row["rules_target"]) == (str(lane.source), str(lane.target))
    else:
        assert row["status"] == "COMPLETED"
        assert RECIPE_FIELDS.isdisjoint(row)
