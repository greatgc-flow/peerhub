"""B23 pre-extraction ask tape captured on origin/main at 42e14649."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from io import BytesIO
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from peerhub.cli.app import main
from peerhub.core.models import json_digest
from peerhub.core.store import CoreStore, IdempotencyConflictError
from peerhub.extensions import ask, batch, bridge_registry
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_ledger import ASK_KEY_PREFIX, CycleResult
from tests.communication.fakes import FakeRuntimeTarget


STAMP = "2026-12-06T00:00:00+00:00"
PROMPT = "Review fixture"
PROMPT_ID = "rec-000000000001"
SECOND_RECORD_ID = "rec-000000000002"
SESSION_TRAILER = b"session: sess_0123456789abcdef fresh gen1 reason=no_prior\n"
HISTORICAL_REPLY = "VERDICT: AGREE\nSCORE: 90/100\nREPORT\nHistorical reply.\nEND REPORT\n"


@dataclass(frozen=True)
class StoredTrace:
    records: tuple[tuple[str, str, str | None], ...]
    deliveries: tuple[tuple[str, str, int], ...]
    evidence: tuple[str, ...]
    invocations: int


# A verified clean ask records the turn it followed as stream-level turn_lineage evidence (RT17, RT20: direct and
# queued asks record their expected predecessor through the shared bridge boundary).
SETTLED_TRACE = StoredTrace(
    ((PROMPT_ID, "prompt", None), (SECOND_RECORD_ID, "response", PROMPT_ID)),
    ((PROMPT_ID, "TERMINAL", 1),),
    ("attempt_created", "caller", "about_to_invoke", "started", "session_call", "terminal",
     "session_telemetry", "response_appended", "offset_acked", "turn_lineage"),
    1,
)
# An unverified terminal reply is not clean proof, so it records no lineage.
UNVERIFIED_TRACE = replace(SETTLED_TRACE, evidence=SETTLED_TRACE.evidence[:-1])


@dataclass(frozen=True)
class AskTape:
    db: Path
    runtime: FakeRuntimeTarget
    capture: pytest.CaptureFixture[bytes]

    def cli(self, *flags: str, stream: str = "tape", request: str = "first") -> tuple[int, bytes, bytes]:
        rc = main(["--db", str(self.db), "ask", "cx", PROMPT, "--workspace", str(self.db.parent),
                   "--stream", stream, "--request-id", request, *flags])
        output = self.capture.readouterr()
        return rc, output.out, output.err

    def trace(self) -> StoredTrace:
        with closing(sqlite3.connect(self.db)) as conn:
            records = tuple(conn.execute("SELECT record_id, kind, reply_to FROM records ORDER BY position"))
            deliveries = tuple(conn.execute("SELECT record_id, certainty, acked FROM bridge_deliveries ORDER BY seq"))
            evidence = tuple(kind for kind, in conn.execute("SELECT kind FROM bridge_evidence ORDER BY seq"))
            invocations, = conn.execute("SELECT count(*) FROM bridge_invocations").fetchone()
        return StoredTrace(records, deliveries, evidence, invocations)


@pytest.fixture
def ask_tape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]) -> AskTape:
    record_sequence = count(1)

    def record_uuid() -> UUID:
        return UUID(f"{next(record_sequence):012x}" + "0" * 20)

    monkeypatch.setattr("peerhub.core.store.uuid", SimpleNamespace(uuid4=record_uuid))
    monkeypatch.setattr("peerhub.core.store.utc_now_iso", lambda: STAMP)
    monkeypatch.setattr(ask, "utc_now_iso", lambda: STAMP)
    monkeypatch.setattr(bridge_registry, "generate_session_handle", lambda: "sess_0123456789abcdef")
    monkeypatch.setenv("PEERHUB_NO_RECEIPT", "1")
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)
    runtime = FakeRuntimeTarget()
    monkeypatch.setattr(ask, "build_ask_target", lambda *args, **kwargs: runtime)
    return AskTape(tmp_path / "core.db", runtime, capsysbinary)


def test_historical_exact(ask_tape: AskTape, monkeypatch: pytest.MonkeyPatch) -> None:
    batch_id, task_id = "ask-tape", "historical"
    stream, request = batch.derive_ids(batch_id, task_id)

    def legacy_delivery(session, record, catch_up):
        # Model the retained 0.30.4 wire result without contemporary reply proof.
        ask_tape.runtime.calls.append(("deliver", session, record.record_id, len(catch_up)))
        yield "started", "legacy-execution"
        yield "terminal", {"response": HISTORICAL_REPLY}

    with monkeypatch.context() as seed:
        seed.setattr(ask_tape.runtime, "deliver", legacy_delivery)
        rc, original, _ = ask_tape.cli("--class", "review", "--json", stream=stream, request=request)
    assert rc == 1 and json.loads(original)["reply_verification"] == "unverified"
    assert ask_tape.trace() == UNVERIFIED_TRACE

    monkeypatch.setattr(ask_tape.runtime, "deliver", lambda *_: pytest.fail("historical replay dispatched"))
    assert ask_tape.cli("--class", "review", "--verbose", stream=stream, request=request) == (
        0, HISTORICAL_REPLY.encode("utf-8") + SESSION_TRAILER, b"Historical reply is unverified.\n",
    )
    rc, worker_stdout, stderr = ask_tape.cli("--class", "review", "--json", stream=stream, request=request)
    replay = json.loads(worker_stdout)
    assert (rc, stderr, replay["reply_verification"], replay["requested_record_id"], replay["response_record_id"]) == (
        0, b"", "unverified", PROMPT_ID, SECOND_RECORD_ID,
    )
    assert replay["response"] == HISTORICAL_REPLY

    def replay_worker(argv, **kwargs):
        assert argv[argv.index("--request-id") + 1] == request
        return SimpleNamespace(stdout=BytesIO(worker_stdout), stderr=BytesIO(), poll=lambda: rc, returncode=rc)

    monkeypatch.setattr(batch.subprocess, "Popen", replay_worker)
    task = batch.Task(task_id, "cx", PROMPT, ask_tape.db.parent, None, False, task_class="review")
    report = batch.run_batch([task], batch_id=batch_id, max_parallel=1, db=str(ask_tape.db), receipt_only=True)
    row, = report["tasks"]
    assert (batch.exit_code(report), row["status"], row["reason"]) == (1, "UNVERIFIED", "reply_unverified")
    receipt, = json.loads(batch.format_receipt([row], batch_id=batch_id))["rows"]
    assert (receipt["inspect"], receipt["verdict"], receipt["response_record_id"]) == (True, None, SECOND_RECORD_ID)
    assert ask_tape.runtime.count("deliver") == 1
    assert ask_tape.trace() == UNVERIFIED_TRACE


def test_cancelled_with_later_prompt(ask_tape: AskTape, monkeypatch: pytest.MonkeyPatch) -> None:
    def cancel_before_invoke(bridge, token, runtime, **_):
        prompt, = bridge.store.read_records("tape")
        delivery = bridge.begin_attempt(token, prompt)
        bridge._cancel_attempt(token, prompt, delivery, "cancel-fixture")
        return CycleResult("cancelled", prompt.record_id, delivery, "NOT_STARTED")

    options = dict(stream_id="tape", request_id="first", workspace=ask_tape.db.parent, runtime=ask_tape.runtime)
    with monkeypatch.context() as seed:
        seed.setattr(Bridge, "run_cycle", cancel_before_invoke)
        first = ask.ask(ask_tape.db, "cx", PROMPT, **options)
    store = CoreStore(ask_tape.db)
    prompt, = store.read_records("tape")
    later = store.append_record(stream_id="tape", author_peer_id=prompt.author_peer_id, kind="prompt",
                                body="Later fixture", targets=["cx"], metadata=prompt.metadata,
                                idempotency_key=ASK_KEY_PREFIX + "later", created_at=STAMP)

    replay = ask.ask(ask_tape.db, "cx", PROMPT, **options)
    assert (replay["status"], replay["certainty"], replay["requested_record_id"], replay["delivery_id"]) == (
        "cancelled", "NOT_STARTED", PROMPT_ID, first["delivery_id"],
    )
    assert ask_tape.runtime.count("deliver") == 0
    assert store.get_offset("cx", "tape").read_through_position == 1 < later.position == 2
    assert ask_tape.trace() == StoredTrace(
        ((PROMPT_ID, "prompt", None), (SECOND_RECORD_ID, "prompt", None)), ((PROMPT_ID, "NOT_STARTED", 1),),
        ("attempt_created", "cancelled_before_invoke"), 0,
    )


def test_same_id_changed_options(ask_tape: AskTape) -> None:
    options = dict(stream_id="tape", request_id="first", workspace=ask_tape.db.parent, runtime=ask_tape.runtime)
    first = ask.ask(ask_tape.db, "cx", PROMPT, task_class="review", **options)
    assert first["requested_record_id"] == PROMPT_ID
    assert ask_tape.trace() == SETTLED_TRACE
    prompt = CoreStore(ask_tape.db).read_records("tape")[0]
    assert prompt.created_at == STAMP
    option_fields = ("adapter_fingerprint", "binding", "runtime_kind", "session_selector", "task_class")
    assert json_digest({key: prompt.metadata[key] for key in option_fields}) == (
        "ec3ec463a0f6a2723bd28a1a2e4e0c2873de89abf0477ac207e68cedb1482f20"
    )

    with pytest.raises(IdempotencyConflictError, match="request 'first' conflicts with its stored identity"):
        ask.ask(ask_tape.db, "cx", PROMPT, task_class="vote", **options)
    assert ask_tape.trace() == SETTLED_TRACE
    assert ask_tape.runtime.count("deliver") == 1


def test_render_after_settlement(ask_tape: AskTape) -> None:
    ask_tape.runtime.script_deliver(("started", "exec"), ("terminal", {"response": "Settled café"}))
    rendered = (0, b"Settled caf\xc3\xa9\n" + SESSION_TRAILER, b"")
    assert ask_tape.cli("--verbose") == rendered
    assert ask_tape.trace() == SETTLED_TRACE
    assert ask_tape.cli("--verbose") == rendered
    assert ask_tape.trace() == SETTLED_TRACE
    assert ask_tape.runtime.count("deliver") == 1


def test_timeout_no_second_effect(ask_tape: AskTape) -> None:
    ask_tape.runtime.script_deliver(("started", "exec"), ("timeout", 17, False, {"kind": "total"}))
    rc, receipt, stderr = ask_tape.cli("--receipt-only")
    assert rc == 1 and stderr.startswith(b"[ask_uncertain]")
    row, = json.loads(receipt)["rows"]
    assert (row["status"], row["reason"], row["timeout_event"], row["response_record_id"]) == (
        "uncertain", "timeout_total", {"kind": "total", "limit_seconds": 17.0, "termination_confirmed": False}, None,
    )
    assert row.pop("message") == "Runtime timed out after 17 seconds"
    assert row.pop("next") == stderr.split(b"; next: ", 1)[1].splitlines()[0].decode()[:200]
    stored = ask_tape.trace()
    assert stored == StoredTrace(
        ((PROMPT_ID, "prompt", None),), ((PROMPT_ID, "STARTED", 0),),
        ("attempt_created", "caller", "about_to_invoke", "started", "session_call", "runtime_timeout", "no_terminal"), 1,
    )

    rc, replay_receipt, stderr = ask_tape.cli("--receipt-only")
    assert rc == 1 and stderr.startswith(b"[ask_blocked_uncertain]")
    replay, = json.loads(replay_receipt)["rows"]
    blocked_message, hint = stderr.splitlines()[0].decode().removeprefix("[ask_blocked_uncertain] ").rsplit("; next: ", 1)
    message = replay.pop("message")
    assert 120 <= len(message) <= 400
    assert (blocked_message + ".").startswith(message)
    assert blocked_message.startswith(f"stream tape is blocked by earlier record {PROMPT_ID} (STARTED):")
    assert replay.pop("next") == hint[:200]
    assert replay == {**row, "status": "blocked_uncertain"}
    rc, worker_stdout, _ = ask_tape.cli("--json")
    assert batch.classify_worker(rc, worker_stdout)[0] == "UNCERTAIN"
    assert ask.read_replay_counts(ask_tape.db, [("tape", "cx", "first")]) == {"settled": 0, "uncertain": 1}
    assert ask_tape.trace() == stored
    assert ask_tape.runtime.count("deliver") == 1
