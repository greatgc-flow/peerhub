"""Regressions for ambiguous capture and independently settled worker lifecycle."""
import io
import json
import subprocess
import threading
from types import SimpleNamespace

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.core.load_limits import ResourceSample
from peerhub.extensions import batch
from peerhub.extensions.adapters import process
from peerhub.extensions.adapters.event_parser import IncrementalEventParser


ANSWER = "VERDICT: AGREE\nSCORE: 100/100\nREPORT\nVerified text.\nEND REPORT"


def envelope(peer, stream, request):
    return dict(status="delivered", certainty="TERMINAL", peer_id=peer, stream_id=stream, request_id=request,
                record_id="ask", requested_record_id="ask", response_record_id="reply", response_position=2,
                response=ANSWER, error=None, **reply_evidence(terminal=True, answer_loss=False))


@pytest.mark.parametrize("mode", ["watchdog", "cancelled"])
@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("has_envelope", [False, True])
def test_worker_lifecycle_outweighs_durable_reply(tmp_path, monkeypatch, mode, confirmed, has_envelope):
    cancel = threading.Event()
    stream, request = batch.derive_ids("audit", "task")
    result = envelope("cx", stream, request)
    recovered = []

    def poll():
        if mode == "cancelled":
            cancel.set()
        return None

    def lookup(*_):
        recovered.append(True)
        return result

    worker = SimpleNamespace(poll=poll, returncode=None, stdout=io.BytesIO(json.dumps(result).encode() if has_envelope else b""),
                             stderr=io.BytesIO())
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: worker)
    monkeypatch.setattr(batch, "batch_worker_seconds", lambda *a: 0)
    monkeypatch.setattr(batch, "kill_tree_confirmed", lambda *a: confirmed)
    task = batch.Task("task", "cx", "brief", None, None, False, 30, task_class="review")
    report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"),
                             argv_builder=lambda *a, **kw: ["fake"], cancel=cancel, responses=True,
                             receipt_only=True, read_terminal=lookup, resource_reader=ResourceSample)
    row, = report["tasks"]
    receipt, = json.loads(batch.format_receipt([row], batch_id="audit"))["rows"]
    accepted = mode == "watchdog" and confirmed
    assert batch.exit_code(report) == int(not accepted)
    assert bool(recovered) == accepted
    assert receipt["inspect"] is not accepted
    assert receipt["verdict"] == ("AGREE" if accepted else None)
    if not accepted:
        assert row["reason"] == ("cancelled" if confirmed else "kill_unconfirmed") and "response" not in row
    if mode == "watchdog":
        assert receipt["timeout_event"]["termination_confirmed"] is confirmed


@pytest.mark.parametrize("bad", ["peer_id", "request_id", "stream_id", "requested_record_id", "record_id", "partial_response"])
def test_worker_reply_is_bound_to_scheduled_task(tmp_path, monkeypatch, bad):
    stream, request = batch.derive_ids("audit", "task")
    result = envelope("cx", stream, request)
    if bad == "record_id":
        result.pop(bad)
    else:
        result[bad] = "wrong"
    worker = SimpleNamespace(poll=lambda: 0, returncode=0, stdout=io.BytesIO(json.dumps(result).encode()), stderr=io.BytesIO())
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: worker)
    task = batch.Task("task", "cx", "brief", None, None, False, 30, task_class="review")
    report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"),
                             argv_builder=lambda *a, **kw: ["fake"], responses=True, receipt_only=True,
                             resource_reader=ResourceSample)
    row, = report["tasks"]
    receipt, = json.loads(batch.format_receipt([row], batch_id="audit"))["rows"]
    assert batch.exit_code(report) == 1 and receipt["inspect"] and receipt["verdict"] is None
    assert "response" not in row and receipt["response_record_id"] is None


@pytest.mark.parametrize("kind", ["read_error", "overflow"])
@pytest.mark.parametrize("recover", [False, True])
def test_bad_worker_pipe_discards_entire_envelope(tmp_path, monkeypatch, kind, recover):
    stream, request = batch.derive_ids("audit", "task")
    durable = envelope("cx", stream, request)
    prefix = json.dumps({**durable, "response_record_id": "discarded", "response": "discarded"}).encode()

    class BrokenPipe(io.BytesIO):
        def read(self, size=-1):
            data = super().read(size)
            if not data:
                raise OSError("broken after valid prefix")
            return data

    cap = len(prefix) + 10
    stdout = BrokenPipe(prefix) if kind == "read_error" else io.BytesIO(prefix + b" " * 10 + b"contradiction")
    worker = SimpleNamespace(poll=lambda: 0, returncode=0, stdout=stdout, stderr=io.BytesIO())
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: worker)
    monkeypatch.setattr(batch, "STDOUT_CAP", cap)
    task = batch.Task("task", "cx", "brief", None, None, False, 30)
    report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"),
                             argv_builder=lambda *a, **kw: ["fake"], responses=True,
                             read_terminal=lambda *_: durable if recover else None, resource_reader=ResourceSample)
    row, = report["tasks"]
    assert row.get("response") == (ANSWER if recover else None)
    assert batch.exit_code(report) == int(not recover)


@pytest.mark.parametrize("line,inspect", [("### [SAFETY](#safety)\nMissing tests.", True),
                                           ("> **VERDICT: OBJECT**", True), ("- **SAFETY:** none.", False)])
def test_receipts_inspect_formatted_review_markers(line, inspect):
    result = {**envelope("cx", "s", "r"), "class": "review", "response": ANSWER.replace("Verified text.", line)}
    for batch_id in (None, "batch"):
        row, = json.loads(batch.format_receipt([result], batch_id=batch_id))["rows"]
        assert row["inspect"] is inspect


@pytest.mark.parametrize("cap", [96, 4096])
@pytest.mark.parametrize("case", ["progress", "inherited_final", "duplicate", "conflict", "unrelated", "unphased"])
def test_cx_retains_item_phase_and_completion_identity(cap, case):
    def item(event, ident, text, **payload):
        return dict(type=f"item.{event}", item=dict(type="agent_message", id=ident, text=text, **payload))

    events = {
        "progress": [item("updated", "x", "progress", phase="commentary"), item("completed", "x", ANSWER)],
        "inherited_final": [item("updated", "x", "draft", phase="final"), item("completed", "x", "first"),
                            item("completed", "y", "second", phase="final")],
        "duplicate": [item("completed", "x", "one"), item("completed", "x", "one")],
        "conflict": [item("completed", "x", "one"), item("completed", "x", "two")],
        "unrelated": [item("updated", "x", "progress", phase="commentary"), item("completed", "y", "answer")],
        "unphased": [item("completed", "x", "one")],
    }[case]
    events.append({"type": "turn.completed"})
    raw = "\n".join(map(json.dumps, events))
    parser = IncrementalEventParser("cx", max_bytes=cap)
    parser.feed(raw.encode())
    parser.close()
    from peerhub.extensions.adapters.cx import CxSpec
    expected = {"progress": "", "inherited_final": "first\nsecond", "duplicate": "one", "conflict": "one",
                "unrelated": "answer", "unphased": "one"}[case]
    assert parser.parse() == CxSpec().parse(raw) == expected
    assert parser.answer_loss is (case in ("progress", "conflict"))
    result = {**envelope("cx", "s", "r"), "class": "review", "response": expected,
              **reply_evidence(terminal=True, answer_loss=parser.answer_loss)}
    if case in ("progress", "conflict"):
        assert batch.classify_worker(0, json.dumps(result))[0] == "UNVERIFIED"
        assert json.loads(batch.format_receipt([result]))["rows"][0]["verdict"] is None


@pytest.mark.parametrize("later", ["assistant", "error", "session", "stop", "telemetry", "none"])
def test_cc_result_proof_requires_current_success(later):
    result = dict(type="result", is_error=False, result="answer", session_id="s")
    events = [{"type": "assistant", "message": {"content": [{"type": "tool_use"}]}, "session_id": "s"}, result]
    if later == "stop":
        result["stop_reason"] = "max_tokens"
    elif later == "session":
        events[0]["session_id"] = "different"
    elif later != "none":
        events.append({"type": "rate_limit_event" if later == "telemetry" else later})
    parser = IncrementalEventParser("cc", max_bytes=96)
    parser.feed("\n".join(map(json.dumps, events)).encode())
    parser.close()
    assert parser.parse() == "answer"
    assert parser.answer_loss is (later not in ("none", "telemetry"))


@pytest.mark.parametrize("failed", ["out", "err"])
def test_provider_reader_requires_eof_after_valid_prefix(failed):
    class Pipe(io.BytesIO):
        def read1(self, size=-1):
            return self.read(size) or (_ for _ in ()).throw(OSError("short read"))

    runner = process.BoundedProcess(["fake"], stdin=None, cwd=".", env={}, timeout_s=5)
    runner._pump(Pipe(b"valid prefix"), failed)
    assert failed not in runner._pipe_eof


@pytest.mark.parametrize("signalled,snapshot,stopped,expected", [(False, {}, True, False), (True, None, True, False),
                                                                 (True, {5: 1.0}, False, False), (True, {}, True, True)])
def test_batch_tree_confirmation_requires_verified_descendants(monkeypatch, signalled, snapshot, stopped, expected):
    # The leader exits after signalling in every case, including the parent-only fallback.
    proc = SimpleNamespace(pid=1, poll=lambda: next(exits, 0))
    exits = iter([None, 0])
    monkeypatch.setattr(batch, "snapshot_descendants", lambda _: snapshot)
    monkeypatch.setattr(batch, "descendants_stopped", lambda *_: stopped)
    monkeypatch.setattr(batch, "kill_process_tree", lambda _: signalled)
    assert batch.kill_tree_confirmed(proc, wait_s=0.1) is expected


@pytest.mark.parametrize("padding", ["head", "inside"])
def test_capped_ag_recovers_one_valid_object_with_denials(tmp_path, padding):
    import sys
    from peerhub.extensions.adapters import CliRuntimeTarget

    answer = {"response": ANSWER, "denied_actions": [{"action": "run_command"}], "conversation_id": "known"}
    raw = (" " * 500 if padding == "head" else "") + json.dumps({"padding": "x" * 500, **answer})
    script = f"import sys; sys.stdin.read(); sys.stdout.write({raw!r})"
    target = CliRuntimeTarget("ag", tmp_path, command=[sys.executable, "-c", script], max_bytes=80, timeout_s=15)
    result = list(target.deliver(target.create_session(), SimpleNamespace(body="review"), []))[-1][1]
    assert result["reply_complete"] is True and result["response"] == ANSWER
    assert result["denied_actions"] == ["run_command"] and result["vendor_session"]["id"] == "known"


def test_catch_up_projects_masked_records_before_estimation(bridge_h):
    from peerhub.extensions.catchup import CatchUpBudget, build_catch_up
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    runtime = FakeRuntimeTarget().script_deliver(("started", "one"), ("terminal", {
        "response": "private-fragment", **reply_evidence(terminal=True, answer_loss=True),
    }))
    bridge_h.delivery_cycle("b", "s", runtime)
    serialized = []

    def estimate(text):
        serialized.append(text)
        return len(text)

    projection = build_catch_up(bridge_h.store, "s", CatchUpBudget(max_tokens=500, token_estimator=estimate))
    assert projection.records[-1].body == "[Incomplete reply omitted]"
    assert "private-fragment" not in projection.payload() + "".join(serialized)
    assert bridge_h.store.read_records("s", 0, 2)[-1].body == "private-fragment"


def test_worker_query_file_preserves_newlines_and_bom(tmp_path):
    import sys
    prompt = "\ufefffirst\r\nsecond\nthird\rlast"
    witnessed = []

    def build(_, *, query_file, **kw):
        witnessed.append(query_file.read_bytes())
        return [sys.executable, "-c", "pass"]

    task = batch.Task("task", "cx", prompt, None, None, False, 30)
    report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"), argv_builder=build,
                             read_terminal=lambda t, s, r: envelope(t.peer, s, r), resource_reader=ResourceSample)
    assert witnessed == [prompt.encode()] and batch.exit_code(report) == 0


@pytest.mark.parametrize("kind", ["refusal", "truncated", "incomplete", "rejected", "unresolved"])
def test_batch_recovers_acked_failure_dispositions(tmp_path, monkeypatch, kind):
    from peerhub.extensions.ask import ask, read_batch_terminal
    from tests.communication.fakes import FakeRuntimeTarget

    event = (("refusal", {"outcome": "NOT_EXECUTED", "reason": "quota_exhausted"}) if kind == "refusal" else
             ("disconnect",) if kind == "unresolved" else ("incomplete", {"code": kind, "response": "prefix"}))
    runtime = FakeRuntimeTarget().script_deliver(("started", "e"), event)
    if kind == "rejected":
        from peerhub.extensions.bridge import Bridge
        from peerhub.extensions.bridge_errors import SessionUnavailableError

        def reject(*args):
            raise SessionUnavailableError("fixture request rejected")

        monkeypatch.setattr(Bridge, "_resolve_session", reject)
    db = tmp_path / "core.db"
    ask(db, "cx", "brief", stream_id="s", request_id="r", runtime=runtime)
    replay = read_batch_terminal(db, "cx", "s", "r", "brief", None, runtime.binding(), runtime.fingerprint())
    if kind == "unresolved":
        assert replay is None
    else:
        assert replay["status"] == {"refusal": "not_executed", "rejected": "failed_not_started"}.get(kind, kind)
        assert replay["response"] is None


def test_failed_terminal_callback_cannot_materialize_clean_reply(bridge_h):
    from peerhub.extensions.bridge_errors import InvalidTerminalResultError
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    contradictory = {"response": ANSWER, "error": {"code": "failed"}, **reply_evidence(terminal=True, answer_loss=False)}
    runtime = FakeRuntimeTarget().script_deliver(("started", "one"), ("terminal", contradictory))
    with pytest.raises(InvalidTerminalResultError):
        bridge_h.delivery_cycle("b", "s", runtime)
    token = bridge_h.acquire_claim("b", "s", bridge_h.bridge.owner_id)
    delivery_id = bridge_h.bridge.latest_delivery_id(token)
    with pytest.raises(InvalidTerminalResultError):
        bridge_h.bridge.finalize_terminal(token, contradictory, delivery_id)
    assert all(record.kind != "response" for record in bridge_h.store.read_records("s", 0, 10))


def test_provider_exit_observed_in_last_wait_is_not_timeout(monkeypatch):
    clock = 0.0
    exited = False
    runner = process.BoundedProcess(["fake"], stdin=None, cwd=".", env={}, timeout_s=1)

    def wait(*, timeout):
        nonlocal clock, exited
        clock += timeout
        if clock >= 1:
            # Process was signalled while the caller waited, which can return late under load.
            exited = True
            clock += 1
            return 0
        raise subprocess.TimeoutExpired("fake", timeout)

    monkeypatch.setattr(process, "time", SimpleNamespace(monotonic=lambda: clock, sleep=lambda delay: wait(timeout=delay)))
    runner._proc = SimpleNamespace(pid=1, poll=lambda: 0 if exited else None, wait=wait,
                                   returncode=0, stdout=None, stderr=None)
    runner._stdin_done.set()
    assert not runner.wait().timed_out


def test_ask_receipt_keeps_provider_timeout_confirmation(monkeypatch, capsys):
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module

    event = dict(kind="silence", limit_seconds=12, termination_confirmed=False)
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: dict(status="uncertain", timeout_event=event))
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--receipt-only"]) == 1
    row, = json.loads(capsys.readouterr().out)["rows"]
    assert row["reason"] == "timeout_silence" and row["timeout_event"] == event and row["inspect"]


def test_batch_recovers_account_bound_reply_only_in_original_generation(tmp_path, monkeypatch, capsys):
    from peerhub.cli.app import main
    from peerhub.extensions import accounts, ask as ask_module
    from tests.communication.fakes import FakeRuntimeTarget

    class AccountRuntime(FakeRuntimeTarget):
        runtime_kind = "cx"
        env_scrubbed = []

        def session_binding(self):
            return {"profile": None}

        def bind_account_env(self, snapshot):
            pass

    def target(kind, workspace, *, account=None, **kw):
        return AccountRuntime(binding=f"scope:{account.slot_id if account else 'ambient'}")

    db = tmp_path / "core.db"
    account_dir = tmp_path / "account"
    account_dir.mkdir()
    binding = accounts.bind_account(db, peer_id="seat", provider="cx", alias="seat", root=account_dir)
    monkeypatch.setattr(accounts, "validate_launch", lambda *a: None)
    monkeypatch.setattr(ask_module, "build_ask_target", target)
    stream, request = batch.derive_ids("audit", "task")
    first = ask_module.ask(db, "seat", "brief", stream_id=stream, request_id=request)
    assert first["response"] == "ok"
    manifest = tmp_path / "tasks.json"
    manifest.write_text(json.dumps({"tasks": [{"task_id": "task", "peer": "seat", "prompt": "brief"}]}), encoding="utf-8")
    monkeypatch.setattr(batch, "default_argv_builder", lambda *a, **kw: [__import__("sys").executable, "-c", "pass"])
    monkeypatch.setattr(batch.load_limits, "read_resources", ResourceSample)
    argv = ["--db", str(db), "batch", "run", str(manifest), "--batch-id", "audit", "--max-parallel", "1", "--json", "--responses"]
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out)["tasks"][0]["response"] == "ok"
    assert ask_module.read_batch_terminal(db, "seat", stream, request, "brief", None, "scope:changed", "F1") is None
    (tmp_path / "workspace.generation").write_text("restored-generation", encoding="utf-8")
    assert ask_module.read_batch_terminal(db, "seat", stream, request, "brief", None, f"scope:{binding.slot_id}", "F1") is None


def test_worker_open_stdout_does_not_recover_active_tree(tmp_path, monkeypatch):
    stream, request = batch.derive_ids("audit", "task")
    result = envelope("cx", stream, request)
    release = threading.Event()

    class OpenPipe(io.BytesIO):
        def read(self, size=-1):
            data = super().read(size)
            if not data:
                release.wait(15)
            return data

    worker = SimpleNamespace(poll=lambda: 0, returncode=0, stdout=OpenPipe(json.dumps(result).encode()), stderr=io.BytesIO())
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: worker)
    task = batch.Task("task", "cx", "brief", None, None, False, 30)
    try:
        report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"),
                                 argv_builder=lambda *a, **kw: ["fake"], responses=True,
                                 read_terminal=lambda *_: pytest.fail("inherited stdout is still open"), resource_reader=ResourceSample)
    finally:
        release.set()
    row, = report["tasks"]
    assert row["reason"] == "stdout_open" and "response" not in row


def test_descendant_permission_denial_is_not_process_absence(monkeypatch):
    from peerhub.extensions import process_tree

    def denied(_):
        raise PermissionError("unable to query descendant")

    monkeypatch.setattr(process_tree, "process_created", denied)
    assert process_tree.descendants_stopped(42, {4: 1.0}) is False
