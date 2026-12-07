"""Batch CLI contracts using scratch stores and fake workers only."""
import json
import hashlib
import os
import signal
import sqlite3
import sys
from dataclasses import replace
from io import BytesIO
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.cli.app import main
from peerhub.core.load_limits import ResourceSample
from peerhub.extensions import batch

@pytest.fixture(autouse=True)
def machine_resources(monkeypatch):
    monkeypatch.setattr("peerhub.core.load_limits.read_resources", ResourceSample)


FAKE = str(Path(__file__).resolve().parent / "harness" / "fake_worker.py")


def manifest(tmp_path, *, peer="cx", prompt="mode:ok", rows=None):
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps({"tasks": rows or [{"task_id": "a", "peer": peer, "prompt": prompt}]}), encoding="utf-8")
    return path


@pytest.mark.parametrize("mode", ["invalid", "dry-run", "execute"])
def test_implicit_miss_is_checked_after_manifest_validation(tmp_path, monkeypatch, capsys, mode):
    monkeypatch.chdir(tmp_path)
    path = manifest(tmp_path)
    if mode == "invalid":
        path.write_text("invalid", encoding="utf-8")
    monkeypatch.setattr(batch, "run_batch", lambda *a, **kw: pytest.fail("unexpected workers"))
    command = ["batch", "run", str(path), "--batch-id", "b", "--max-parallel", "1", "--json"]
    assert main(command + (["--dry-run"] if mode == "dry-run" else [])) == {
        "invalid": 1, "dry-run": 0, "execute": 5}[mode]
    output = capsys.readouterr()
    if mode == "invalid":
        assert json.loads(output.out)["error"]["code"] == "invalid_manifest"
    elif mode == "dry-run":
        assert json.loads(output.out)["dry_run"] is True
    else:
        assert "[store_missing]" in output.err
    assert not (tmp_path / ".peerhub").exists()


def argv(tmp_path, path, *options):
    return ["--db", str(tmp_path / "missing" / "core.db"), "batch", "run", str(path),
            "--batch-id", "b1", "--max-parallel", "2", *options]


@pytest.mark.parametrize("case", ["preview", "parallel", "late-dependency", "writable", "gate", "policy-only", "duplicate-key"])
def test_chain_preflight_rejects_unsafe_inputs(monkeypatch, capsys, case):
    rows = [dict(task_id="first", peer="cx", prompt="Check facts", **{"class": "lookup"}),
            dict(task_id="last", peer="cx", prompt="Review facts", after="first", **{"class": "review"})]
    changes = {"late-dependency": {"after": "missing"}, "writable": {"writable": True},
               "gate": {"when": {"verdict": "OBJECT"}}, "policy-only": {"peer": "cc"}}
    rows[-1].update(changes.get(case, {}))
    path = Path("chain-manifest.json")
    db = Path("unused-chain-test-store.db")
    data = json.dumps({"tasks": rows})
    if case == "duplicate-key":
        data = data.replace('"peer": "cx"', '"peer": "cc", "peer": "cx"', 1)
    read_text = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda p, **kw: data if p == path else read_text(p, **kw))
    monkeypatch.setattr(batch, "claim_chain", lambda *a, **kw: pytest.fail("unexpected chain claim"))
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected worker or provider"))
    options = ["--dry-run"] if case == "preview" else []
    args = ["--db", str(db), "batch", "run", str(path), "--batch-id", "chain-id", "--chain",
            "--max-parallel", "2" if case == "parallel" else "1", *options]
    assert main(args) == (0 if case == "preview" else 2)
    if case == "preview":
        stream, request = batch.derive_ids("chain-id", "first", chain=True)
        output = capsys.readouterr().out
        assert stream in output and request in output
    assert not db.exists() and not db.with_name(db.name + ".chains").exists()


@pytest.mark.parametrize("first_reply", ["verified", "incomplete", "wrong_request"])
def test_chain_cli_emits_the_committed_receipt(tmp_path, monkeypatch, capsys, first_reply):
    from peerhub._model_config import BATCH_CHAIN_ENV

    rows = [dict(task_id="first", peer="cx", prompt="Check facts\r\nOffline", **{"class": "lookup"}),
            dict(task_id="last", peer="cx", prompt="Review facts", after="first", **{"class": "review"})]
    path = manifest(tmp_path, rows=rows)
    db = tmp_path / "chain.db"
    batch_id = "a" * 64
    digest = hashlib.sha256(b"peerhub:chain:claim:v1\0" + batch_id.encode("ascii")).hexdigest()
    claim = db.with_name(db.name + ".chains") / digest
    calls = []

    def popen(args, *, env, **kwargs):
        task_id = env["PEERHUB_BATCH_TASK"]
        calls.append(task_id)
        stream, request = batch.derive_ids(batch_id, task_id, chain=True)
        assert args[args.index("--stream") + 1] == stream and args[args.index("--request-id") + 1] == request
        assert "--fresh" in args
        query = Path(args[args.index("--query-file") + 1]).read_bytes()
        binding, prompt_digest, attempt = json.loads(env[BATCH_CHAIN_ENV])
        assert len(attempt) == 32
        assert binding[0] == "cx" and prompt_digest == hashlib.sha256(query).hexdigest()
        if task_id == "first":
            assert query == b"Check facts\nOffline"
        else:
            assert query.endswith(batch.CHAIN_REVIEW_FRAME.encode()) and (claim / "step-1.json").is_file()
        response = "VERDICT: AGREE\nSCORE: 100/100\nREPORT\nChecked.\nEND REPORT"
        evidence = reply_evidence(terminal=True, answer_loss=task_id == "first" and first_reply == "incomplete")
        reply = dict(status="delivered", certainty="TERMINAL", response=response, record_id=request,
                     peer_id="cx", stream_id=stream, request_id="other" if task_id == "first" and first_reply == "wrong_request" else request,
                     requested_record_id=request, response_record_id="reply", response_position=1, **evidence)
        return SimpleNamespace(stdout=BytesIO(json.dumps(reply).encode()), stderr=BytesIO(), poll=lambda: 0, returncode=0)

    monkeypatch.setattr(batch.subprocess, "Popen", popen)
    args = ["--db", str(db), "batch", "run", str(path), "--batch-id", batch_id, "--chain", "--max-parallel", "1"]
    verified = first_reply == "verified"
    assert main(args) == (0 if verified else 1)
    output = capsys.readouterr()
    assert output.out.encode("ascii") == (claim / "final.json").read_bytes()
    final = json.loads(output.out)
    assert final["status"] == ("completed" if verified else "blocked")
    assert final["rows"][0]["inspect"] is not verified
    expected_calls = ["first", "last"] if verified else ["first"]
    assert len(output.out) <= 16528 and calls == expected_calls
    assert main(args) == 4
    assert capsys.readouterr().err == "chain ID already used; inspect saved evidence\n"
    assert calls == expected_calls


def test_chain_recovery_ignores_ordinary_batch_ids(tmp_path, monkeypatch, capsys):
    from peerhub.extensions import ask

    rows = [dict(task_id="first", peer="cx", prompt="Review facts", **{"class": "review"}),
            dict(task_id="last", peer="cx", prompt="Review facts", after="first", **{"class": "review"})]
    path = manifest(tmp_path, rows=rows)
    db = tmp_path / "chain.db"
    ordinary = batch.derive_ids("same", "first")
    expected = batch.derive_ids("same", "first", chain=True)
    reads = []
    launches = []

    def read_terminal(db_path, peer, stream, request, prompt, *binding, writable, web, session_selector, chain_attempt):
        assert writable is web is False and session_selector == "fresh" and len(chain_attempt) == 32
        reads.append((stream, request))
        if (stream, request) == ordinary:
            reply = "VERDICT: AGREE\nSCORE: 100/100\nREPORT\nChecked.\nEND REPORT"
            return dict(status="recovered_terminal", certainty="TERMINAL", response=reply, record_id=request,
                        requested_record_id=request, response_record_id="stale", response_position=1,
                        peer_id=peer, stream_id=stream, request_id=request,
                        **reply_evidence(terminal=True, answer_loss=False))
        return None

    def lost_worker(args, **kwargs):
        launches.append(args[args.index("--stream") + 1])
        return SimpleNamespace(stdout=BytesIO(), stderr=BytesIO(), poll=lambda: 0, returncode=0)

    monkeypatch.setattr(ask, "read_batch_terminal", read_terminal)
    monkeypatch.setattr(batch.subprocess, "Popen", lost_worker)
    args = ["--db", str(db), "batch", "run", str(path), "--batch-id", "same", "--chain", "--max-parallel", "1"]
    assert main(args) == 1
    final = json.loads(capsys.readouterr().out)
    assert final["status"] == "blocked" and final["rows"][0]["inspect"]
    assert reads == [expected] and launches == [expected[0]]


def test_chain_terminal_recovery_requires_fresh_session(tmp_path):
    from peerhub.extensions.ask import ask, read_batch_terminal
    from tests.communication.fakes import FakeRuntimeTarget

    db = tmp_path / "chain.db"
    runtime = FakeRuntimeTarget()
    for fresh in (False, True):
        stream, request = batch.derive_ids("chain", str(fresh), chain=True)
        delivered = ask(db, "cx", "Brief", stream_id=stream, request_id=request, fresh=fresh, runtime=runtime)
        recovered = read_batch_terminal(db, "cx", stream, request, "Brief", None,
                                        runtime.binding(), runtime.fingerprint(), writable=False, session_selector="fresh")
        if fresh:
            assert recovered is not None and recovered["response_record_id"] == delivered["response_record_id"]
            assert read_batch_terminal(db, "cx", stream, request, "Brief", None, runtime.binding(),
                                       runtime.fingerprint(), writable=False, session_selector="fresh",
                                       chain_attempt="a" * 32) is None
        else:
            assert recovered is None


@pytest.mark.parametrize("profile,error,dry_run", [
    ("cx.no-such-profile", "unknown model profile", False),
    ("cx.no-such-profile", "unknown model profile", True),
    ("cc.standard", "target provider", False),
    ("cc.standard", "target provider", True),
    ("standard", None, True),
])
def test_batch_validates_explicit_profiles_before_dispatch(profile, error, dry_run, capsys, monkeypatch):
    base = batch.Task(task_id="valid-first", peer="cx", prompt="OK", workspace=None,
                      profile="cx.standard", writable=False, timeout_s=batch.DEFAULT_TIMEOUT_S)
    tasks = [base, replace(base, task_id="profile-check", profile=profile)]
    monkeypatch.setattr(batch, "load_manifest", lambda *args, **kwargs: tasks)
    monkeypatch.setattr(batch, "run_batch", lambda *args, **kwargs: pytest.fail("unexpected workers"))
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "batch-test-host")
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected provider probe"))
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(Path(__file__) / "no-global"))
    options = ["--dry-run"] if dry_run else []
    assert main(argv(Path(__file__), "tasks.json", "--json", *options)) == int(error is not None)
    output = json.loads(capsys.readouterr().out)
    if error is None:
        assert output["tasks"][1]["profile_display"] == profile
    else:
        assert output["error"]["code"] == "invalid_manifest"
        assert "profile-check" in output["error"]["message"] and error in output["error"]["message"]


@pytest.mark.parametrize("peer", ["ca", "oa", "ga"])
@pytest.mark.parametrize("named,dry_run", [(False, False), (False, True), (True, True)])
def test_batch_validates_api_profiles_offline(peer, named, dry_run, capsys, monkeypatch):
    profile = f"{peer}.standard" if named else None
    task = batch.Task("api", peer, "offline", None, profile, False, batch.DEFAULT_TIMEOUT_S)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(Path(__file__) / "no-global"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(batch, "load_manifest", lambda *args, **kwargs: [task])
    monkeypatch.setattr(batch, "run_batch", lambda *args, **kwargs: pytest.fail("unexpected workers"))
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "batch-test-host")
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected provider probe"))
    options = ["--dry-run"] if dry_run else []
    assert main(argv(Path(__file__), "tasks.json", "--json", *options)) == int(not named)
    output = json.loads(capsys.readouterr().out)
    if named:
        assert output["tasks"][0]["profile_display"] == profile
    else:
        assert output["error"]["code"] == "invalid_manifest"
        assert "task api:" in output["error"]["message"] and f"{peer} needs --profile" in output["error"]["message"]


@pytest.mark.parametrize("flag", ["--batch-id", "--max-parallel"])
def test_required_options(tmp_path, flag):
    args = argv(tmp_path, manifest(tmp_path))
    at = args.index(flag)
    del args[at:at + 2]
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2


@pytest.mark.parametrize("limit", ["0", "-1"])
@pytest.mark.parametrize("json_output", [False, True])
def test_parallel_limit_error(tmp_path, capsys, limit, json_output):
    args = argv(tmp_path, manifest(tmp_path), *(["--json"] if json_output else []))
    args[args.index("--max-parallel") + 1] = limit
    assert main(args) == 1
    output = capsys.readouterr()
    if json_output:
        result = json.loads(output.out)
        assert result["status"] == "error" and result["error"]["code"] == "invalid_manifest"
        assert "--max-parallel" in result["error"]["message"] and "[invalid_manifest]" in output.err
    else:
        assert "[invalid_manifest]" in output.err and "--max-parallel" in output.err and not output.out
    assert len(output.err.splitlines()) == 1 and "next:" in output.err


@pytest.mark.parametrize("peer,writable", [("cx", False), ("ag", False), ("agy", False)])  # #512: ag honours the flag
def test_dry_run_no_spawn_or_store(tmp_path, capsys, monkeypatch, peer, writable):
    def forbidden(*args, **kwargs):
        raise AssertionError("dry run must not execute workers")

    monkeypatch.setattr(batch, "run_batch", forbidden)
    assert main(argv(tmp_path, manifest(tmp_path, peer=peer), "--dry-run", "--json")) == 0
    plan = json.loads(capsys.readouterr().out)
    stream, request = batch.derive_ids("b1", "a")
    timeout_policy = plan["tasks"][0].pop("timeout_policy")
    assert timeout_policy["total_seconds"] == 600 and timeout_policy["silence_mode"] == "off"
    assert plan == {"dry_run": True, "batch_id": "b1", "max_parallel": 2, "tasks": [
        {"task_id": "a", "peer": peer, "stream": stream, "request_id": request, "writable": writable, "web": False,
         "profile": None, "profile_display": "(peer default)", "workspace": os.path.normcase(os.path.realpath(Path.cwd()))}], "warnings": plan["warnings"],
        "load": plan["load"], "shared_configured_models": []}
    assert plan["load"]["active"] is None or isinstance(plan["load"]["active"], int)
    assert set(plan["load"]["active_by_relation"]) == {"mine", "other", "unknown"}
    assert isinstance(plan["warnings"], list)  # facts only (batch_run_facts); never changes the exit code
    assert not (tmp_path / "missing").exists()


def test_unknown_peer(tmp_path, capsys):
    assert main(argv(tmp_path, manifest(tmp_path, peer="unknown"), "--dry-run", "--json")) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "invalid_manifest" and "unknown peer" in error["message"]
    assert not (tmp_path / "missing").exists()


def test_batch_profile_resolution_uses_each_task_workspace(tmp_path, monkeypatch, capsys):
    """The same named profile can be valid in one task's workspace and invalid in another."""
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    monkeypatch.setattr(batch, "run_batch", lambda *a, **kw: pytest.fail("dry run has no workers"))
    configured, other = tmp_path / "configured", tmp_path / "other"
    policy = configured / ".peerhub" / "config" / "models.toml"
    policy.parent.mkdir(parents=True)
    other.mkdir()
    policy.write_text('[profiles."cx.review-local"]\nselection_mode = "pinned"\nmodel = "gpt-review"\n', encoding="utf-8")
    row = {"task_id": "local", "peer": "codex", "prompt": "offline", "profile": "cx.review-local",
           "workspace": str(configured)}
    assert main(argv(tmp_path, manifest(tmp_path, rows=[row]), "--dry-run", "--json")) == 0
    assert json.loads(capsys.readouterr().out)["tasks"][0]["profile_display"] == "cx.review-local"
    rows = [row, {**row, "task_id": "other", "workspace": str(other)}]
    assert main(argv(tmp_path, manifest(tmp_path, rows=rows), "--dry-run", "--json")) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert "task other:" in error["message"] and "unknown model profile" in error["message"]
    assert not (tmp_path / "missing").exists()


def test_batch_profile_cache_distinguishes_windows_workspace_case(monkeypatch, capsys):
    configured = PureWindowsPath("C:/Repo")
    other = PureWindowsPath("C:/repo")
    task = batch.Task("configured", "cx", "offline", configured, "cx.review-local", False, batch.DEFAULT_TIMEOUT_S)
    tasks = [task, replace(task, task_id="other", workspace=other)]
    monkeypatch.setattr(batch, "load_manifest", lambda *a, **kw: tasks)
    monkeypatch.setattr(batch, "validate_tasks", lambda *a, **kw: {t.task_id: str(t.workspace) for t in tasks})
    monkeypatch.setattr(batch, "run_batch", lambda *a, **kw: pytest.fail("dry run has no workers"))
    opened = []

    def build_target(kind, workspace, *, profile, writable, web):
        assert web is False
        opened.append(str(workspace))
        if str(workspace) == str(other):
            raise ValueError("unknown model profile")
        return SimpleNamespace(session_binding=lambda: {"profile": profile})

    monkeypatch.setattr("peerhub.extensions.ask.build_ask_target", build_target)
    assert main(argv(Path(__file__), "tasks.json", "--dry-run", "--json")) == 1
    assert opened == [str(configured), str(other)]
    error = json.loads(capsys.readouterr().out)["error"]
    assert "task other:" in error["message"] and "unknown model profile" in error["message"]


@pytest.mark.parametrize("adapter", ["codex", "agy", "unsupported", None])
def test_registered_peer_readonly_lookup(tmp_path, capsys, adapter):
    db = tmp_path / "missing" / "core.db"
    db.parent.mkdir()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE peers (peer_id TEXT, adapter_ref TEXT)")
        conn.execute("INSERT INTO peers VALUES (?, ?)", ("worker", adapter))
    before = db.read_bytes()
    code = main(argv(tmp_path, manifest(tmp_path, peer="worker"), "--dry-run", "--json"))
    result = json.loads(capsys.readouterr().out)
    if adapter in ("codex", "agy"):
        assert code == 0 and result["tasks"][0]["writable"] is False  # #512: an ag task runs in plan mode
    else:
        assert code == 1 and result["error"]["code"] == "invalid_manifest"
    assert db.read_bytes() == before
    assert not (db.parent / ".peerhub").exists()


def test_missing_peers_table(tmp_path, capsys):
    db = tmp_path / "missing" / "core.db"
    db.parent.mkdir()
    sqlite3.connect(db).close()
    assert main(argv(tmp_path, manifest(tmp_path, peer="worker"), "--dry-run", "--json")) == 1
    assert "unknown peer" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_ag_overlap_rejected_before_spawn(tmp_path, capsys, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("invalid batches must not execute")

    monkeypatch.setattr(batch, "run_batch", forbidden)
    path = manifest(tmp_path, rows=[{"task_id": "a", "peer": "ag", "prompt": "x"},
                                    {"task_id": "b", "peer": "cx", "prompt": "x"}])
    assert main(argv(tmp_path, path, "--json")) == 1
    assert "overlap" in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize("mode,status,code", [("ok", "COMPLETED", 0), ("uncertain", "UNCERTAIN", 1)])
def test_fake_worker_run(tmp_path, capsys, monkeypatch, mode, status, code):
    monkeypatch.chdir(tmp_path)
    seen = []

    def builder(task, *, stream, request_id, db, query_file):
        seen.append(db)
        return [sys.executable, FAKE, str(query_file), str(tmp_path), task.task_id, stream, request_id, task.peer]

    monkeypatch.setattr(batch, "default_argv_builder", builder)
    args = argv(tmp_path, manifest(tmp_path, prompt=f"mode:{mode}"), "--json")
    args[1] = "relative/core.db"
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    assert main(args) == code
    report = json.loads(capsys.readouterr().out)
    assert report["batch_id"] == "b1" and report["max_parallel"] == 2
    assert report["tasks"][0]["status"] == status and "response" not in report["tasks"][0]
    assert seen == [str(tmp_path / "relative" / "core.db")]
    assert all(signal.getsignal(sig) == handler for sig, handler in previous.items())


@pytest.mark.parametrize("fail", [False, True])
def test_signal_cancellation_and_restore(tmp_path, capsys, monkeypatch, fail):
    signals = [signal.SIGINT, signal.SIGTERM]
    if sys.platform == "win32":
        signals.append(signal.SIGBREAK)
    previous = {sig: signal.getsignal(sig) for sig in signals}

    def run(tasks, *, cancel, **kwargs):
        for sig in signals:
            handler = signal.getsignal(sig)
            assert callable(handler)
            handler(sig, None)
        assert cancel.is_set()
        if fail:
            raise RuntimeError("injected failure")
        return {"batch_id": "b1", "max_parallel": 2, "tasks": [{"task_id": "a", "peer": "cx", "status": "BLOCKED"}]}

    monkeypatch.setattr(batch, "run_batch", run)
    assert main(argv(tmp_path, manifest(tmp_path), "--json")) == 1
    assert all(signal.getsignal(sig) == handler for sig, handler in previous.items())
    output = capsys.readouterr()
    if fail:
        assert "injected failure" in output.err
    else:
        assert json.loads(output.out)["tasks"][0]["status"] == "BLOCKED"


def test_text_output(tmp_path, capsys, monkeypatch):
    path = manifest(tmp_path)
    assert main(argv(tmp_path, path, "--dry-run")) == 0
    assert "TASK PEER STREAM REQUEST_ID WRITABLE" in capsys.readouterr().out

    def builder(task, *, stream, request_id, db, query_file):
        return [sys.executable, FAKE, str(query_file), str(tmp_path), task.task_id, stream, request_id, task.peer]

    monkeypatch.setattr(batch, "default_argv_builder", builder)
    assert main(argv(tmp_path, path)) == 0
    assert "COMPLETED" in capsys.readouterr().out


@pytest.mark.parametrize("responses", [False, True])
@pytest.mark.parametrize("json_output", [False, True])
def test_responses_flag_text_and_json(tmp_path, capsys, monkeypatch, responses, json_output):
    def builder(task, *, stream, request_id, db, query_file):
        return [sys.executable, FAKE, str(query_file), str(tmp_path), task.task_id, stream, request_id, task.peer]

    monkeypatch.setattr(batch, "default_argv_builder", builder)
    options = [*(["--responses"] if responses else []), *(["--json"] if json_output else [])]
    assert main(argv(tmp_path, manifest(tmp_path), *options)) == 0
    out = capsys.readouterr().out
    assert ("pong" in out) is responses
    if json_output:
        row = json.loads(out)["tasks"][0]
        assert row.get("response") == ("pong" if responses else None) and ("response" in row) is responses


def test_responses_flag_failed_task_has_no_reply(tmp_path, capsys, monkeypatch):
    def builder(task, *, stream, request_id, db, query_file):
        return [sys.executable, FAKE, str(query_file), str(tmp_path), task.task_id, stream, request_id, task.peer]

    monkeypatch.setattr(batch, "default_argv_builder", builder)
    assert main(argv(tmp_path, manifest(tmp_path, prompt="mode:uncertain"), "--responses", "--json")) == 1
    row = json.loads(capsys.readouterr().out)["tasks"][0]
    assert row["status"] == "UNCERTAIN" and "response" not in row


def test_responses_flag_dry_run_shows_no_replies(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(batch, "run_batch", lambda *a, **kw: pytest.fail("dry run must not execute workers"))
    assert main(argv(tmp_path, manifest(tmp_path), "--dry-run", "--responses", "--json")) == 0
    assert "response" not in capsys.readouterr().out
    assert main(argv(tmp_path, manifest(tmp_path), "--dry-run", "--responses")) == 0
    assert "TASK PEER STREAM REQUEST_ID WRITABLE" in capsys.readouterr().out


def test_ask_timeout_default_matches_batch():
    from peerhub._model_config import UNSET
    from peerhub.cli.app import build_parser
    parser = build_parser()
    assert parser.parse_args(["ask", "cx", "x"]).timeout_seconds is UNSET
    assert parser.parse_args(["batch", "run", "--batch-id", "demo", "--max-parallel", "1"]).timeout_seconds is UNSET


def test_real_run_creates_workspace_generation_before_launching_workers(tmp_path, monkeypatch, capsys):
    """First-use race: concurrent workers must never be the ones creating workspace.generation."""
    from peerhub.cli.app import main
    from peerhub.extensions import batch
    seen = []

    def fake_run(tasks, *, batch_id, max_parallel, db, **kw):
        seen.append((tmp_path / "ws" / "workspace.generation").is_file())
        return {"batch_id": batch_id, "max_parallel": max_parallel, "tasks": []}

    monkeypatch.setattr(batch, "run_batch", fake_run)
    m = tmp_path / "m.json"
    m.write_text('{"tasks":[{"task_id":"a","peer":"cc","prompt":"x"}]}', encoding="utf-8")
    main(["--db", str(tmp_path / "ws" / "core.db"), "batch", "run", str(m), "--batch-id", "b", "--max-parallel", "1", "--json"])
    assert seen == [True]
