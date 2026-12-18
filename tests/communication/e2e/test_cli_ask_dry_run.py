"""Offline ask resolution through the public CLI."""

import json
from pathlib import Path
import socket
import subprocess
from uuid import uuid4

import pytest

from peerhub.cli.app import build_parser, main
from peerhub._model_config import resolve_ask_timeouts, timeout_policy_payload
from peerhub.core import load_limits
from peerhub.core.store import CoreStore
from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters.api import OaRuntimeTarget, Outcome
from peerhub.extensions.ask import default_stream
from tests.communication.helpers import git_worktree


def _offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("dry run attempted to start a process or access the network")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    # An uncached platform.node() can start a Windows version probe.
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "offline-host")


def test_missing_selected_store_prints_resolved_ask(monkeypatch, capsys):
    db = Path.cwd() / uuid4().hex / "core.db"
    options = ["--db", str(db), "ask", "cx", "hello", "--profile", "cx.standard",
               "--request-id", "preview", "--silence-timeout-seconds", "17", "--writable"]
    parsed = build_parser().parse_args(options)
    runtime = CliRuntimeTarget(parsed.peer, Path.cwd(), profile=parsed.profile, writable=parsed.writable)
    _offline(monkeypatch)
    sample = load_limits.ResourceSample(cpu_busy_pct=load_limits.CPU_BUSY_WARN_PCT)
    monkeypatch.setattr(load_limits, "read_resources", lambda: sample)

    assert main([*options, "--dry-run", "--json"]) == 0
    captured = capsys.readouterr()
    facts = json.loads(captured.out)
    assert not captured.err
    assert facts == {
        "peer_id": parsed.peer,
        **runtime.session_binding(),
        "web": False,
        "timeout_seconds": 600,
        "silence_timeout_seconds": parsed.silence_timeout_seconds,
        "timeout_policy": timeout_policy_payload(resolve_ask_timeouts(None, "cx", Path.cwd(), silence=17), "pipe_activity"),
        "timeout_event": None,
        "workspace": str(Path.cwd()),
        "store_exists": False,
        "stream_id": default_stream(parsed.peer, parsed.request_id, stateless=False),
        "stream_exists": False,
        "session_mode": "fresh",
        "session_handle": None,
        "request_id": parsed.request_id,
        "replay": False,
        "load": load_limits.load_snapshot({}, sample),
        "resource_warnings": load_limits.load_warnings(sample.facts()),
        "stderr": "",
    }
    assert not db.parent.exists()

    assert main([*options, "--dry-run"]) == 0
    output = capsys.readouterr()
    lines = [line.split(": ", 1) for line in output.out.splitlines()]
    assert {key for key, value in lines} == facts.keys() - {"resource_warnings", "timeout_policy", "stderr"} | {"Timeout policy"}
    assert dict(lines)["store_exists"] == "false"
    assert "at or above warning level" in output.err
    assert not db.parent.exists()


def test_final_only_is_ignored_for_dry_run(monkeypatch, capsys, tmp_path):
    _offline(monkeypatch)
    db = tmp_path / "unused" / "core.db"
    assert main(["--db", str(db), "ask", "cx", "hello", "--dry-run", "--final-only", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["peer_id"] == "cx"
    assert not db.parent.exists()


def test_add_dir_that_is_a_file_reports_invalid_arguments_guidance(monkeypatch, capsys, tmp_path):
    """#1061: a rejected ask argument gets argument guidance, not unexpected-failure advice."""
    _offline(monkeypatch)
    not_a_dir = tmp_path / "review.txt"
    not_a_dir.write_text("x", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    rc = main(["--db", str(tmp_path / "store" / "core.db"), "ask", "cx", "Synthetic audit", "--profile", "cx.standard",
               "--class", "review", "--add-dir", str(not_a_dir), "--workspace", str(workspace), "--dry-run", "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert rc == 2
    assert payload["error"]["code"] == "invalid_arguments"
    assert payload["guidance"]["code"] == "invalid_arguments"
    assert "[invalid_arguments]" in captured.err and "peerhub explain invalid_arguments" in captured.err
    assert "ask_unexpected_failure" not in captured.err


def test_non_argument_exception_keeps_unexpected_failure_guidance(monkeypatch, capsys, tmp_path):
    from peerhub.extensions import ask as ask_mod

    def boom(*args, **kwargs):
        raise RuntimeError("dispatch failed")

    monkeypatch.setattr(ask_mod, "ask", boom)
    assert main(["--db", str(tmp_path / "core.db"), "ask", "cx", "hello", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["guidance"]["code"] == "ask_unexpected_failure"


@pytest.mark.parametrize("code, expected_exit", [("custom_code", 2), ("session_lost", 1)])
def test_ask_value_error_guidance_documents_the_actual_exit(monkeypatch, capsys, tmp_path, code, expected_exit):
    from peerhub.cli.recovery import REGISTRY
    from peerhub.extensions import ask as ask_mod

    class Coded(ValueError):
        pass

    def fail(*args, **kwargs):
        exc = Coded("coded failure")
        exc.code = code  # pyright: ignore[reportAttributeAccessIssue]
        raise exc

    monkeypatch.setattr(ask_mod, "ask", fail)
    assert main(["--db", str(tmp_path / "core.db"), "ask", "cx", "hello", "--json"]) == expected_exit
    guidance = json.loads(capsys.readouterr().out)["guidance"]["code"]
    assert (guidance == "invalid_arguments") is (expected_exit == 2)
    assert expected_exit in {case["code"] for case in REGISTRY[guidance].exits}


def test_missing_implicit_store_reports_unavailable_without_process(monkeypatch, capsys):
    import os

    workspace = Path.cwd() / uuid4().hex
    # An explicit workspace limits discovery to its store and the main worktree's store.
    # A nonexistent directory cannot be used by git and cannot contain a store.
    _offline(monkeypatch)
    assert "PEERHUB_DB" not in os.environ
    assert main(["ask", "cx", "hello", "--workspace", str(workspace), "--dry-run", "--json"]) == 5
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "UNAVAILABLE"
    assert "database not found" in captured.err
    assert not workspace.exists()


@pytest.mark.parametrize("args", [
    ["unknown-peer", "hello"],
    ["cx", "hello", "--profile", "cx.does-not-exist"],
    ["cx"],
    ["cx", "  "],
])
def test_usage_and_policy_refusals_match_real_ask(args, monkeypatch, capsys):
    db = Path.cwd() / uuid4().hex / "core.db"
    options = ["--db", str(db), "ask", *args, "--json"]
    _offline(monkeypatch)
    code = main(options)
    original = capsys.readouterr()
    assert code != 0 and not db.parent.exists()
    assert main([*options, "--dry-run"]) == code
    preview = capsys.readouterr()
    assert json.loads(preview.out)["error"] == json.loads(original.out)["error"]
    assert preview.err == original.err


def test_existing_store_unchanged(monkeypatch, capsys, tmp_path):
    db = tmp_path / "core.db"
    CoreStore(db)
    before = _tree_bytes(tmp_path)
    _offline(monkeypatch)
    assert main(["--db", str(db), "ask", "cx", "hello", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["store_exists"] is True
    assert _tree_bytes(tmp_path) == before


def _tree_bytes(root: Path) -> dict[str, bytes]:
    """Every file under root (store sidecars live in a subdirectory), by relative path."""
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_retained_session_and_settled_replay(monkeypatch, capsys, tmp_path):
    from peerhub.extensions.runtime_contract import reply_evidence

    def deliver(self, external_session_id, record, catch_up, *, publish_launch=None):
        yield ("started", "offline")
        self.workspace_tree_exited = True  # the contained provider tree a real delivery waits for has exited
        yield ("terminal", {"response": "ok", "vendor_session": {"id": "offline-native"},
                            **reply_evidence(terminal=True, answer_loss=False)})

    db = tmp_path / "core.db"
    workspace = git_worktree(tmp_path / "ws")  # a read-only ask needs a Git worktree
    def argv(prompt, *extra):  # the prompt stays right after the peer (an option before a positional parses differently on 3.11)
        return ["--db", str(db), "ask", "cx", prompt, "--json", "--profile", "cx.standard", "--workspace", str(workspace),
                *extra]

    first = ("first prompt", "--request-id", "first")
    second = ("second prompt", "--request-id", "second")
    with monkeypatch.context() as dispatch:  # the real ask inventories the Git workspace; only the previews are offline
        dispatch.setattr(CliRuntimeTarget, "deliver", deliver)
        assert main(argv(*first)) == 0
        handle = json.loads(capsys.readouterr().out)["session"]["handle"]
        assert handle
    _offline(monkeypatch)

    before = _tree_bytes(tmp_path)

    def preview(prompt, *extra):
        assert main(argv(prompt, "--dry-run", *extra)) == 0
        return json.loads(capsys.readouterr().out)

    latest = preview(*second)
    assert latest["store_exists"] and latest["stream_exists"] and not latest["replay"]
    assert (latest["session_mode"], latest["session_handle"]) == ("resumed", handle)
    exact = preview(*second, "--session", handle)
    assert (exact["session_mode"], exact["session_handle"]) == ("resumed", handle)
    for flag in ("--fresh", "--writable"):
        fresh = preview(*second, flag)
        assert (fresh["session_mode"], fresh["session_handle"]) == ("fresh", None)
    replay = preview(*first)
    assert replay["replay"] and replay["session_mode"] is None
    assert replay["session_handle"] is None

    assert main(argv("different prompt", "--dry-run", "--request-id", "first")) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "idempotency_conflict"
    assert _tree_bytes(tmp_path) == before

    monkeypatch.undo()  # the real replay may inspect the Git workspace
    assert main(argv(*first)) == 0
    settled = json.loads(capsys.readouterr().out)
    assert (settled["status"], settled["response"], settled["session"]["handle"]) == ("recovered_terminal", "ok", handle)


def test_stateless_second_request_refusal_matches_real_ask(monkeypatch, capsys, tmp_path):
    db = tmp_path / "core.db"
    base = ["--db", str(db), "ask", "oa"]
    options = ["--profile", "oa.standard", "--stream", "api-review", "--json"]
    _offline(monkeypatch)
    with monkeypatch.context() as dispatch:
        dispatch.delenv("OPENAI_API_KEY", raising=False)
        dispatch.setattr(OaRuntimeTarget, "_call_with_key", lambda self, prompt, key: Outcome("complete", "ok"))
        assert main([*base, "first", *options, "--request-id", "first"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "delivered" and first["response"] == "ok"

    second = [*base, "second", *options, "--request-id", "second"]
    before = db.read_bytes()
    code = main(second)
    original = capsys.readouterr()
    assert code != 0
    refusal = json.loads(original.out)
    assert "oa is stateless; use a new stream" in refusal["error"]["message"]
    assert main([*second, "--dry-run"]) == code
    preview = capsys.readouterr()
    assert json.loads(preview.out) == refusal
    assert preview.err == original.err
    assert db.read_bytes() == before


def test_uncertain_prior_invocation_blocks_preview(monkeypatch, capsys, tmp_path):
    def timeout(self, external_session_id, record, catch_up, *, publish_launch=None):
        yield ("started", "offline")
        yield ("timeout", 1)

    db = tmp_path / "core.db"
    workspace = ["--workspace", str(git_worktree(tmp_path / "ws"))]  # a read-only ask needs a Git worktree
    with monkeypatch.context() as dispatch:  # the real ask inventories the Git workspace; only the preview is offline
        dispatch.setattr(CliRuntimeTarget, "deliver", timeout)
        assert main(["--db", str(db), "ask", "cx", "first", "--json", "--request-id", "first", *workspace]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "uncertain"
    before = db.read_bytes()
    _offline(monkeypatch)

    next_ask = ["--db", str(db), "ask", "cx", "second", "--json", "--request-id", "second", *workspace]
    assert main([*next_ask, "--dry-run"]) == 1
    preview = capsys.readouterr()
    assert json.loads(preview.out)["processed_status"] == "blocked_uncertain"
    assert db.read_bytes() == before
    monkeypatch.undo()  # the real ask inspects the Git workspace
    assert main(next_ask) == 1
    real = capsys.readouterr()
    assert json.loads(preview.out)["error"] == json.loads(real.out)["error"]
    assert preview.err == real.err
