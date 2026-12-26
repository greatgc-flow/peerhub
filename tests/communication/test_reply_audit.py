"""Regressions for ambiguous capture and independently settled worker lifecycle."""
import io
import json
import sqlite3
import subprocess
import threading
from contextlib import closing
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


@pytest.mark.parametrize("kind", ["stdout_read_error", "stderr_read_error", "overflow"])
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
    stdout = (BrokenPipe(prefix) if kind == "stdout_read_error" else
              io.BytesIO(prefix + (b" " * 10 + b"contradiction" if kind == "overflow" else b"")))
    stderr = BrokenPipe() if kind == "stderr_read_error" else io.BytesIO()
    worker = SimpleNamespace(poll=lambda: 0, returncode=0, stdout=stdout, stderr=stderr)
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: worker)
    monkeypatch.setattr(batch, "STDOUT_CAP", cap)
    task = batch.Task("task", "cx", "brief", None, None, False, 30)
    report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"),
                             argv_builder=lambda *a, **kw: ["fake"], responses=True,
                             read_terminal=lambda *_: durable if recover else None, resource_reader=ResourceSample)
    row, = report["tasks"]
    settled = recover and kind == "overflow"
    assert row.get("response") == (ANSWER if settled else None)
    assert batch.exit_code(report) == int(not settled)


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
    result = dict(type="result", is_error=False, result="answer", session_id="s", usage={"output_tokens": 2})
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
    assert parser.parse_usage() == ({"output_tokens": 2} if later in ("none", "telemetry", "stop") else None)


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
def test_capped_ag_recovers_one_valid_object_with_denials(tmp_path, monkeypatch, padding):
    import sys
    from peerhub.extensions.adapters import CliRuntimeTarget, ag

    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the fake CLI is not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission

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


@pytest.mark.parametrize("attribution", ["confirmed", "unknown"])
def test_ask_receipt_keeps_provider_timeout_confirmation(monkeypatch, capsys, attribution):
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module

    event = dict(kind="silence", limit_seconds=12, termination_confirmed=False, signal_attribution=attribution)
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: dict(status="uncertain", timeout_event=event))
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--json"]) == 1
    diagnostic = json.loads(capsys.readouterr().out)
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--receipt-only"]) == 1
    row, = json.loads(capsys.readouterr().out)["rows"]
    assert row["reason"] == "timeout_silence" and row["timeout_event"] == diagnostic["timeout_event"] == event
    assert row["inspect"]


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


@pytest.mark.parametrize("pipe", ["stdout", "stderr"])
@pytest.mark.parametrize("live", [False, True])
def test_worker_open_pipe_does_not_recover_active_tree(tmp_path, monkeypatch, pipe, live):
    stream, request = batch.derive_ids("audit", "task")
    result = envelope("cx", stream, request)
    release = threading.Event()

    class OpenPipe(io.BytesIO):
        def read(self, size=-1):
            data = super().read(size)
            if not data:
                release.wait(15)
            return data

    capture = json.dumps(result).encode() if live else b""
    worker = SimpleNamespace(poll=lambda: 0, returncode=0,
                             stdout=(OpenPipe if pipe == "stdout" else io.BytesIO)(capture),
                             stderr=(OpenPipe if pipe == "stderr" else io.BytesIO)())
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: worker)
    task = batch.Task("task", "cx", "brief", None, None, False, 30)
    try:
        report = batch.run_batch([task], batch_id="audit", max_parallel=1, db=str(tmp_path / "core.db"),
                                 argv_builder=lambda *a, **kw: ["fake"], responses=True,
                                 read_terminal=lambda *_: pytest.fail("inherited worker pipe is still open"), resource_reader=ResourceSample)
    finally:
        release.set()
    row, = report["tasks"]
    assert row["status"] == "UNCERTAIN" and row["reason"] == f"{pipe}_open" and "response" not in row
    assert batch.exit_code(report) == 1
    receipt, = json.loads(batch.format_receipt([row], batch_id="audit"))["rows"]
    assert receipt["inspect"] and receipt["verdict"] is None and receipt["reason"] == f"{pipe}_open"


@pytest.mark.parametrize("with_parent", [False, True])
def test_cc_child_result_cannot_supply_parent_evidence(with_parent):
    from peerhub.extensions.adapters.cc import CcSpec
    from peerhub.extensions.adapters.live_output import LiveOutput
    from peerhub.extensions.adapters.telemetry import parse_provider_usage

    parent = dict(type="result", is_error=False, result="parent", session_id="main", usage={"output_tokens": 2})
    child = dict(parent, result="child", session_id="child", usage={"output_tokens": 999}, parent_tool_use_id="tool")
    events = [dict(type="system", subtype="init", session_id="main"), *([parent] if with_parent else []), child]
    raw = "\n".join(map(json.dumps, events))
    spec = CcSpec()
    parser = IncrementalEventParser("cc", max_bytes=96, spec=spec)
    parser.feed(raw.encode())
    parser.close()
    shown = []

    def show(message):
        shown.append(message)
        return True

    LiveOutput("cc", False, 1024, show, lambda: None).feed((raw + "\n").encode())
    usage = parse_provider_usage("cc", raw)
    if with_parent:
        assert parser.parse() == spec.parse(raw) == "parent"
        assert parser.parse_session_id() == spec.parse_session_id(raw) == "main"
        assert parser.parse_usage() == spec.parse_usage(raw) == {"output_tokens": 2}
        assert shown == ["parent"] and usage["reported"] == {"output_tokens": 2}
    else:
        with pytest.raises(ValueError):
            parser.parse()
        with pytest.raises(ValueError):
            spec.parse(raw)
        assert not parser.has_success
        assert parser.parse_session_id() is spec.parse_session_id(raw) is None
        assert parser.parse_usage() is spec.parse_usage(raw) is None
        assert shown == [] and usage["coverage"]["reason"] == "missing_terminal"


@pytest.mark.parametrize("foreign", ["item", "terminal"])
def test_cx_foreign_turn_cannot_supply_reply_or_usage(foreign):
    from peerhub.extensions.adapters.cx import CxSpec
    from peerhub.extensions.adapters.telemetry import parse_provider_usage

    item = dict(type="agent_message", id="item-1", phase="final_answer", text="answer",
                turn_id="foreign" if foreign == "item" else "main")
    raw = "\n".join(map(json.dumps, [
        dict(type="thread.started", thread_id="s"),
        dict(type="turn.started", turn_id="main"),
        dict(type="item.completed", item=item),
        dict(type="turn.completed", turn_id="foreign" if foreign == "terminal" else "main", usage={"output_tokens": 999}),
    ]))
    spec = CxSpec()
    parser = IncrementalEventParser("cx", max_bytes=96, spec=spec)
    parser.feed(raw.encode())
    parser.close()
    with pytest.raises(ValueError, match="conflicting"):
        parser.parse()
    with pytest.raises(ValueError, match="conflicting"):
        spec.parse(raw)
    assert not parser.has_success and parser.answer_loss
    assert parser.parse_session_id() is spec.parse_session_id(raw) is None
    assert parser.parse_usage() is spec.parse_usage(raw) is None
    assert parse_provider_usage("cx", raw)["coverage"]["reason"] == "session_mismatch"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("chunked", [False, True])
def test_cx_error_item_before_first_turn_is_notice_not_turn_activity(newline, chunked):
    from peerhub.extensions.adapters.cx import CxSpec

    events = [
        dict(type="thread.started", thread_id="thread-1"),
        dict(type="item.started", item=dict(id="item_0", type="error", message="startup notice one")),
        dict(type="item.completed", item=dict(id="item_0", type="error", message="startup notice one")),
        dict(type="item.completed", item=dict(id="item_1", type="error", severity="warning", message="startup notice two")),
        dict(type="turn.started", turn_id="turn-1"),
        dict(type="item.completed", item=dict(id="item_2", type="agent_message", phase="final_answer", text="pong")),
        dict(type="turn.completed", turn_id="turn-1", usage=dict(output_tokens=3)),
    ]
    raw = newline.join(json.dumps(event) for event in events) + newline
    spec = CxSpec()
    parser = IncrementalEventParser("cx", max_bytes=4096, spec=spec)
    if chunked:
        encoded = raw.encode()
        for offset in range(0, len(encoded), 7):
            parser.feed(encoded[offset:offset + 7])
    else:
        parser.feed(raw.encode())
    parser.close()
    assert parser.parse() == "pong"
    assert not parser.answer_loss and not parser.turn_attribution_lost
    assert parser.reply_issue is None
    assert parser.parse_session_id() == "thread-1"
    assert parser.parse_usage() == {"output_tokens": 3}
    assert spec.parse(raw) == "pong"


def test_cc_stop_for_length_withholds_without_an_item_lifecycle_issue():
    from peerhub.extensions.adapters.event_parser import parse_provider_events
    from peerhub.extensions.adapters.registry import CC_SPEC

    parser = parse_provider_events(CC_SPEC, json.dumps(
        dict(type="result", is_error=False, result="partial", stop_reason="max_tokens"),
    ))
    assert parser.parse() == "partial" and parser.answer_loss
    assert parser.reply_issue is None


@pytest.mark.parametrize("item_type", ["agent_message", "reasoning", "command_execution", "future_item"])
def test_cx_non_notice_item_before_turn_still_loses_attribution(item_type):
    from peerhub.extensions.adapters.cx import CxSpec
    from peerhub.extensions.adapters.event_parser import parse_provider_events

    raw = "\n".join(map(json.dumps, [
        dict(type="thread.started", thread_id="thread-1"),
        dict(type="item.completed", item=dict(id="early", type=item_type, text="early")),
        dict(type="turn.started", turn_id="turn-1"),
        dict(type="item.completed", item=dict(id="final", type="agent_message", text="pong")),
        dict(type="turn.completed", turn_id="turn-1"),
    ]))
    parser = parse_provider_events(CxSpec(), raw)
    assert parser.turn_attribution_lost and parser.answer_loss


@pytest.mark.parametrize("tail", [
    [dict(type="turn.started")],
    [dict(type="turn.completed"), dict(type="item.completed", item=dict(type="error", message="late notice"))],
    [dict(type="turn.completed"), dict(type="turn.completed")],
])
def test_cx_notice_exception_does_not_hide_later_activity(tail):
    from peerhub.extensions.adapters.cx import CxSpec
    from peerhub.extensions.adapters.event_parser import parse_provider_events

    events = [dict(type="thread.started", thread_id="thread-1"), dict(type="turn.started"),
              dict(type="item.completed", item=dict(id="final", type="agent_message", text="pong")),
              dict(type="turn.completed"), *tail]
    parser = parse_provider_events(CxSpec(), "\n".join(map(json.dumps, events)))
    assert parser.turn_attribution_lost and parser.answer_loss


def test_ag_conflicting_conversation_cannot_supply_terminal_evidence():
    from peerhub.extensions.adapters.ag import AgSpec, parse_ag_stream_json, terminal_result

    result = {"status": "SUCCESS", "conversation_id": "main", "response": "answer", "usage": {"output_tokens": 999}}
    raw = "\n".join(map(json.dumps, [
        dict(event="init", conversation_id="main"), dict(event="result", conversation_id="foreign", result=result),
    ]))
    assert terminal_result(raw.encode())["reason"] == "session_mismatch"
    assert parse_ag_stream_json(raw)["reason"] == "session_mismatch"
    ambiguous = '{"conversation_id":"main","conversation_id":"foreign","response":"answer","usage":{"output_tokens":999}}'
    spec = AgSpec()
    parser = IncrementalEventParser("ag", max_bytes=24, spec=spec)
    parser.feed(ambiguous.encode())
    parser.close()
    with pytest.raises(ValueError):
        spec.parse(ambiguous)
    with pytest.raises(ValueError):
        parser.parse()
    assert spec.parse_session_id(ambiguous) is parser.parse_session_id() is None
    assert spec.parse_usage(ambiguous) is parser.parse_usage() is None


@pytest.mark.parametrize("termination", [False, None, "unknown"])
def test_unresolved_timeout_blocks_ask_batch_and_receipt(monkeypatch, capsys, tmp_path, termination):
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module

    result = {**envelope("cx", "s", "r"), "class": "review",
              "timeout_event": dict(kind="total", limit_seconds=12, termination_confirmed=termination)}
    assert batch.classify_worker(0, json.dumps(result)) == ("UNCERTAIN", "timeout_total")
    receipt, = json.loads(batch.format_receipt([result]))["rows"]
    assert receipt["inspect"] and receipt["verdict"] is None and receipt["status"] == "uncertain"
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: result.copy())
    path = tmp_path / "answer.txt"
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--json", "--response-out", str(path)]) == 1
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["status"] == "uncertain" and diagnostic["response"] is None and not path.exists()


def test_unresolved_terminal_callback_cannot_materialize_reply(bridge_h):
    from peerhub.extensions.bridge_errors import InvalidTerminalResultError
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    result = {**envelope("cx", "s", "r"), "reason": "stderr_open"}
    runtime = FakeRuntimeTarget().script_deliver(("started", "one"), ("terminal", result))
    assert bridge_h.delivery_cycle("b", "s", runtime).status == "uncertain"
    token = bridge_h.acquire_claim("b", "s", bridge_h.bridge.owner_id)
    with pytest.raises(InvalidTerminalResultError, match="stderr_open"):
        bridge_h.finalize_terminal(token, result)
    with pytest.raises(InvalidTerminalResultError, match="unresolved runtime evidence"):
        bridge_h.finalize_terminal(token, envelope("cx", "s", "r"))
    assert all(record.kind != "response" for record in bridge_h.store.read_records("s"))


def test_late_legacy_callback_is_audit_evidence_only(bridge_h):
    from peerhub.extensions.ask import _read_delivery_result
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    runtime = FakeRuntimeTarget().script_deliver(("started", "e1"), ("disconnect",))
    result = bridge_h.delivery_cycle("b", "s", runtime)
    assert result.status == "uncertain"
    token = bridge_h.acquire_claim("b", "s", bridge_h.bridge.owner_id)
    assert bridge_h.finalize_terminal(token, {"response": "late historical bytes"}).outcome == "first"
    assert bridge_h.store.read_records("s")[-1].body == "late historical bytes"
    with bridge_h.cs.snapshot() as conn:
        row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,)).fetchone()
        projected = _read_delivery_result(conn, row)
    assert projected["response"] is None and projected["status"] == "uncertain"
    receipt, = json.loads(batch.format_receipt([projected]))["rows"]
    assert receipt["inspect"] and receipt["reason"] == "uncertain"


@pytest.mark.parametrize("kind", ["refusal", "refusal_evidence", "incomplete", "cancel", "cancel_pending", "cancel_commit", "cancel_acked", "rejected", "operator",
                                   "processes_dead", "orphan_timeout_requested", "orphan_timeout_signalled", "orphan_reaped"])
def test_callback_cannot_replace_settled_disposition(bridge_h, monkeypatch, kind):
    from peerhub.extensions.bridge_errors import TerminalConflictError
    from peerhub.extensions.bridge_recovery import _settle
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import CrashInjected, FakeRuntimeTarget

    queued = bseed(bridge_h, n=2 if kind == "cancel_acked" else 1)
    record = queued[0]
    token = bridge_h.acquire_claim("b", "s", bridge_h.bridge.owner_id)
    did = bridge_h.bridge.begin_attempt(token, record)
    if kind == "cancel":
        bridge_h.bridge._cancel_attempt(token, record, did, "cancel-fixture")
    elif kind in ("cancel_pending", "cancel_commit"):
        seam = "bridge.cancel_skip_before_ack" if kind == "cancel_pending" else "bridge.cancel_ack_before_offset"

        def crash(point):
            if point == seam:
                raise CrashInjected(point)

        with monkeypatch.context() as interruption:
            interruption.setattr(bridge_h.bridge, "_hook", crash)
            with pytest.raises(CrashInjected):
                bridge_h.bridge._cancel_attempt(token, record, did, "cancel-fixture")
        assert bridge_h.store.get_offset("b", "s").read_through_position == 0
    elif kind == "cancel_acked":
        bridge_h.bridge._note(token, did, "cancelled_before_invoke", record_id=record.record_id, cancel_record_id="cancel-fixture")
        with bridge_h.cs.fenced(token) as conn:
            conn.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=?", (did,))
        assert bridge_h.store.get_offset("b", "s").read_through_position == 0
    elif kind == "rejected":
        bridge_h.bridge._reject_selector(token, record, did, {"code": "delivery_failed", "message": "fixture"})
    else:
        bridge_h.bridge.transition(token, did, "STARTED", "started")
        if kind == "operator":
            with bridge_h.cs.fenced(token) as conn:
                _settle(conn, token, did, "STARTED", "abandoned", {"cause": "fixture"})
                with pytest.raises(ValueError, match="settled disposition"):
                    _settle(conn, token, did, "STARTED", "abandoned", {"cause": "another cause"})
        elif kind == "refusal":
            detail = dict(task_outcome="NOT_EXECUTED", reason="quota_exhausted", message="original refusal")
            bridge_h.bridge._note(token, did, "refusal_detected", "STARTED", **detail)
            bridge_h.bridge._settle_refusal(token, record, did, 1, detail)
        elif kind == "incomplete":
            def crash(point):
                if point == "bridge.after_refusal_offset_before_ack":
                    raise CrashInjected(point)

            with monkeypatch.context() as interruption:
                interruption.setattr(bridge_h.bridge, "_hook", crash)
                with pytest.raises(CrashInjected):
                    bridge_h.bridge._settle_without_response(token, record, did, {"reason": "incomplete", "partial_response": "prefix"}, "incomplete")
        else:
            event = {"refusal_evidence": "refusal_detected", "orphan_reaped": "runtime_timeout"}.get(kind, kind)
            bridge_h.bridge._note(token, did, event, "STARTED", outcome="UNCERTAIN", orphan_deadline=kind == "orphan_reaped")

    def disposition():
        with bridge_h.cs.snapshot() as conn:
            row = conn.execute("SELECT certainty,result_json,result_digest,acked,response_record_id FROM bridge_deliveries "
                               "WHERE delivery_id=?", (did,)).fetchone()
            return tuple(row)

    before = disposition()
    with pytest.raises(TerminalConflictError, match="settled disposition"):
        bridge_h.finalize_terminal(token, envelope("cx", "s", "r"), did)
    assert disposition() == before
    assert all(r.kind != "response" for r in bridge_h.store.read_records("s"))
    with bridge_h.cs.snapshot() as conn:
        assert conn.execute("SELECT 1 FROM bridge_evidence WHERE delivery_id=? AND kind='conflicting_terminal'", (did,)).fetchone()
    if kind == "incomplete":
        runtime = FakeRuntimeTarget()
        recovered = bridge_h.bridge.run_cycle(token, runtime)
        assert recovered.status == "incomplete" and not runtime.count("deliver")
        assert disposition() == (*before[:3], 1, None)
    if kind in ("cancel_pending", "cancel_commit"):
        assert before[3] == 0
        runtime = FakeRuntimeTarget()
        assert bridge_h.bridge.run_cycle(token, runtime).status == "cancelled" and not runtime.count("deliver")
        assert disposition() == (*before[:3], 1, None)
        assert bridge_h.store.get_offset("b", "s").read_through_position == record.position
    if kind == "cancel_acked":
        runtime = FakeRuntimeTarget()
        result = bridge_h.bridge.run_cycle(token, runtime)
        assert (result.status, result.record_id) == ("delivered", queued[1].record_id)
        assert bridge_h.store.get_offset("b", "s").read_through_position == queued[1].position
        assert bridge_h.bridge.run_cycle(token, runtime).status == "idle"
        assert runtime.count("deliver") == 1 and disposition() == before
        with pytest.raises(TerminalConflictError, match="settled disposition"):
            bridge_h.finalize_terminal(token, envelope("cx", "s", "r"), did)
    if kind != "refusal_evidence" and before[3]:
        with bridge_h.cs.fenced(token) as conn:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute("UPDATE bridge_deliveries SET result_json='{}' WHERE delivery_id=?", (did,))
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute("UPDATE bridge_deliveries SET acked=0 WHERE delivery_id=?", (did,))


@pytest.mark.parametrize("kind", ["processes_dead", "invocation_unresolved_recovered", "fenced_mid_delivery", "refusal_detected", "request_rejected"])
def test_unresolved_evidence_blocks_readers_of_an_old_terminal_reply(bridge_h, kind):
    from peerhub.extensions.ask import _read_delivery_result
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    result = bridge_h.delivery_cycle("b", "s", FakeRuntimeTarget())
    assert bridge_h.store.read_records("s", project_replies=True)[-1].metadata["reply_complete"] is True
    token = bridge_h.acquire_claim("b", "s", bridge_h.bridge.owner_id)
    bridge_h.bridge._note(token, result.delivery_id, kind, "STARTED", outcome="UNCERTAIN")
    with bridge_h.cs.snapshot() as conn:
        row = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,)).fetchone()
        assert _read_delivery_result(conn, row)["response"] is None
    projected = bridge_h.store.read_records("s", project_replies=True)[-1]
    assert projected.metadata["reply_complete"] is False


@pytest.mark.parametrize("kind", ["refusal", "incomplete"])
def test_batch_recovery_keeps_disposition_after_callback(tmp_path, kind):
    from peerhub.core.store import CoreStore
    from peerhub.extensions.ask import ask, read_batch_terminal
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore
    from peerhub.extensions.bridge_errors import TerminalConflictError
    from tests.communication.fakes import FakeRuntimeTarget

    db = tmp_path / "core.db"
    outcome = (("refusal", {"outcome": "NOT_EXECUTED", "reason": "quota_exhausted"}) if kind == "refusal"
               else ("incomplete", {"code": "incomplete", "response": "prefix"}))
    runtime = FakeRuntimeTarget().script_deliver(("started", "e1"), outcome)
    first = ask(db, "cx", "brief", stream_id="s", request_id="r", runtime=runtime)
    bridge = Bridge(CoreStore(db), ClaimStore(db, generation=lambda: (db.parent / "workspace.generation").read_text(encoding="utf-8")))
    token = bridge.claims.acquire("cx", "s", bridge.owner_id, 30)
    with pytest.raises(TerminalConflictError):
        bridge.finalize_terminal(token, envelope("cx", "s", "r"), first["delivery_id"])
    recovered = read_batch_terminal(db, "cx", "s", "r", "brief", None, runtime.binding(), runtime.fingerprint())
    assert recovered is not None and recovered["status"] == first["status"] and recovered["response"] is None


@pytest.mark.parametrize("cancellation", ["committed", "legacy-ack-only", "during-replay", "missing-evidence", "foreign-evidence"])
def test_cancelled_ask_replay_leaves_later_prompt_queued(tmp_path, monkeypatch, cancellation):
    from peerhub.core.store import CoreStore, StorageCorruptError
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.ask import ask, read_batch_terminal, read_replay_counts
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore
    from peerhub.extensions.bridge_ledger import ASK_KEY_PREFIX, CycleResult
    from tests.communication.fakes import FakeRuntimeTarget

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget()
    monkeypatch.setattr(ask_mod, "build_ask_target", lambda *args, **kwargs: runtime)
    batch_id, task_id = "audit", "cancelled-task"
    stream, request = batch.derive_ids(batch_id, task_id)
    cancel_id = "cancel-fixture"

    def prepare_attempt(bridge, token, target, **_):
        record, = bridge.store.read_records(stream)
        delivery = bridge.begin_attempt(token, record)
        if cancellation in {"legacy-ack-only", "foreign-evidence"}:
            evidence_record = "foreign" if cancellation == "foreign-evidence" else record.record_id
            bridge._note(token, delivery, "cancelled_before_invoke", record_id=evidence_record,
                         cancel_record_id=cancel_id)
        if cancellation in {"legacy-ack-only", "missing-evidence"}:
            with bridge.claims.fenced(token) as conn:
                conn.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=?", (delivery,))
            if cancellation == "missing-evidence":
                offset = bridge.store.get_offset("cx", stream)
                bridge.store.advance_offset_cas("cx", stream, record.position, offset.revision)
        elif cancellation != "during-replay":
            bridge._cancel_attempt(token, record, delivery, cancel_id)
        status = "paused" if cancellation == "during-replay" else "cancelled"
        return CycleResult(status, record.record_id, delivery, "NOT_STARTED")

    def ask_a(**options):
        return ask(db, "cx", "Prompt A", stream_id=stream, request_id=request, workspace=tmp_path,
                   writable=True, expect_paths=["src/**"], **options)

    with monkeypatch.context() as patch:
        patch.setattr(Bridge, "run_cycle", prepare_attempt)
        first = ask_a()
    store = CoreStore(db)
    first_prompt, = store.read_records(stream)
    queued = store.append_record(stream_id=stream, author_peer_id=first_prompt.author_peer_id, kind="prompt",
                                 body="Prompt B", targets=["cx"], metadata=first_prompt.metadata,
                                 idempotency_key=ASK_KEY_PREFIX + "b", created_at=first_prompt.created_at)

    def commit_cancellation(_):
        claims = ClaimStore(db, generation=lambda: (db.parent / "workspace.generation").read_text(encoding="utf-8"))
        bridge = Bridge(store, claims)
        token = claims.acquire("cx", stream, bridge.owner_id, 30)
        try:
            bridge._cancel_attempt(token, first_prompt, first["delivery_id"], cancel_id)
        finally:
            claims.release(token)

    if cancellation in {"missing-evidence", "foreign-evidence"}:
        with pytest.raises(StorageCorruptError, match="no result or matching cancellation evidence"):
            ask_a()
        assert not runtime.calls
        assert store.get_offset("cx", stream).read_through_position == first_prompt.position < queued.position
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT 1 FROM bridge_deliveries WHERE record_id=?", (queued.record_id,)).fetchone() is None
        return

    replay = ask_a(before_claim=commit_cancellation if cancellation == "during-replay" else None)
    assert not runtime.calls, replay
    assert (replay["status"], replay["certainty"], replay["record_id"], replay["delivery_id"]) == (
        "cancelled", "NOT_STARTED", first_prompt.record_id, first["delivery_id"])
    assert replay["detail"]["cancel_record_id"] == cancel_id
    assert replay["workspace_changes"] == {"status": "unavailable", "reason": "replay"}
    assert replay["scope_breach"] == {"status": "unavailable", "expected": ["src/**"]}
    assert read_replay_counts(db, [(stream, "cx", request)]) == {"settled": 1, "uncertain": 0}

    recovered = read_batch_terminal(db, "cx", stream, request, "Prompt A", None,
                                    runtime.binding(), runtime.fingerprint())
    assert recovered is not None and recovered["status"] == "cancelled"
    assert recovered["requested_record_id"] == first_prompt.record_id
    assert batch.classify_worker(1, json.dumps(recovered)) == ("FAILED", "cancelled_before_invoke")
    receipt, = json.loads(batch.format_receipt([recovered], batch_id=batch_id))["rows"]
    assert receipt["status"] == "cancelled" and receipt["response_record_id"] is None

    expected_offset = 0 if cancellation == "legacy-ack-only" else first_prompt.position
    assert store.get_offset("cx", stream).read_through_position == expected_offset < queued.position
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT 1 FROM bridge_deliveries WHERE record_id=?", (queued.record_id,)).fetchone() is None


@pytest.mark.parametrize("reader", ["record", "mcp-tool", "mcp-resource", "catch-up", "fresh", "chain", "allocated", "search"])
def test_unlinked_record_is_omitted_by_reply_readers(bridge_h, tmp_path, capsys, reader):
    from peerhub.cli.app import main
    from peerhub.extensions.catchup import CatchUpBudget, build_catch_up
    from peerhub.extensions.mcp import MCPServer
    from peerhub.extensions.search import SearchIndex
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    private = "materializationcanary"
    runtime = FakeRuntimeTarget().script_deliver(("started", "e1"), ("terminal", {"response": private}))
    result = bridge_h.delivery_cycle("b", "s", runtime)
    rid = result.response_record_id
    assert rid
    if reader == "allocated":
        token = bridge_h.acquire_claim("a", "s", bridge_h.bridge.owner_id)
        reply = next(r for r in bridge_h.store.read_records("s") if r.record_id == rid)
        bridge_h.bridge.begin_attempt(token, reply)
    if reader == "search":
        search = SearchIndex(tmp_path / "search.db")
        search.rebuild_from_sources(bridge_h.store)
        assert [hit.doc_id for hit in search.search(private)] == [rid]
    with closing(sqlite3.connect(bridge_h.db_path)) as conn, conn:
        conn.execute("UPDATE bridge_deliveries SET response_record_id=NULL WHERE delivery_id=?", (result.delivery_id,))
    if reader in ("chain", "allocated"):
        chained = FakeRuntimeTarget()
        bridge_h.delivery_cycle("a", "s", chained)
        assert not chained.count("deliver")
        return
    if reader == "search":
        assert not SearchIndex(tmp_path / "search.db").search(private)
        search.rebuild_from_sources(bridge_h.store)
        assert not search.search(private)
        return
    if reader in ("catch-up", "fresh"):
        projected = (build_catch_up(bridge_h.store, "s", CatchUpBudget()) if reader == "catch-up"
                     else bridge_h.bridge._fresh_history("b", "s", 100))
        assert private not in projected.payload()
        assert next(r for r in projected.records if r.record_id == rid).body == "[Incomplete reply omitted]"
        return
    if reader == "record":
        assert main(["--db", str(bridge_h.db_path), "record", "read", "--stream", "s", "--json"]) == 0
        records = json.loads(capsys.readouterr().out)
    elif reader == "mcp-tool":
        records = MCPServer(bridge_h.store)._call_tool({
            "name": "peerhub_get_stream_slice", "arguments": {"stream_id": "s"},
        })["records"]
    else:
        records = json.loads(MCPServer(bridge_h.store)._read_resource({"uri": "peerhub://stream/s"})["contents"][0]["text"])
    reply = next(r for r in records if r["record_id"] == rid)
    assert reply["body"] == "[Incomplete reply omitted]" and reply["reply_verification"] == "incomplete"


def test_exact_replay_with_previous_proof_stays_unverified(tmp_path):
    from peerhub.extensions.ask import ask
    from tests.communication.fakes import FakeRuntimeTarget

    db = tmp_path / "core.db"
    previous = {"response": "historical text", "reply_complete": True, "reply_completeness_version": 3}
    runtime = FakeRuntimeTarget().script_deliver(("started", "e1"), ("terminal", previous))
    ask(db, "cx", "brief", request_id="history", runtime=runtime)
    replay_runtime = FakeRuntimeTarget()
    replay = ask(db, "cx", "brief", request_id="history", runtime=replay_runtime)
    assert replay["response"] == "historical text" and replay["reply_verification"] == "unverified"
    assert not replay_runtime.count("deliver")


def test_detached_record_cannot_supply_prompt_text(bridge_h):
    from peerhub.extensions.adapters.common import render_prompt
    from peerhub.extensions.catchup import CatchUpBudget, project_catch_up
    from tests.communication.bridge_helpers import bseed
    from tests.communication.fakes import FakeRuntimeTarget

    bseed(bridge_h)
    bridge_h.delivery_cycle("b", "s", FakeRuntimeTarget())
    raw = bridge_h.store.read_records("s")[-1]
    projected = bridge_h.store.read_records("s", project_replies=True)[-1]
    assert raw.body == projected.body == "ok"
    assert render_prompt(raw, []) == "[Incomplete reply omitted]"
    assert render_prompt(projected, []) == "ok"
    assert project_catch_up([raw], CatchUpBudget()).records[0].body == "[Incomplete reply omitted]"


def test_descendant_permission_denial_is_not_process_absence(monkeypatch):
    from peerhub.extensions import process_tree

    def denied(_):
        raise PermissionError("unable to query descendant")

    monkeypatch.setattr(process_tree, "process_created", denied)
    assert process_tree.descendants_stopped(42, {4: 1.0}) is False
