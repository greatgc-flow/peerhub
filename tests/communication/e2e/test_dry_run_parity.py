"""#1325: `ask --dry-run` answers what the real ask answers, state by state, and writes nothing.

The state table of docs/design/dry-run-matches-ask-2026-12-23.md is the data below. A is the earlier request asked again,
B a new request, B+ a request stored and queued earlier, asked again."""
import json
import os
import re
import sqlite3
from contextlib import closing

import pytest

from peerhub.core.models import Peer, Stream, utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore
from peerhub.extensions.recovery_classification import select_guidance_code
from tests.communication.e2e.test_ask_own_prompt import (
    PREPARATION, STREAM, append, failed_a, failed_retry, reconcile, record, rows, send, uncertain_then_authorized,
)
from tests.communication.fakes import CrashInjected, FakeRuntimeTarget

JOB_NAME = r"Local\PeerHubAsk-0123456789abcdef0123456789abcdef"

# --- how the states are built


def crash_at(db, monkeypatch, point, runtime):
    """Ask A, killed where the bridge fires `point`."""
    fire = Bridge._fire

    def die(self, at):
        if at == point:
            raise CrashInjected(point)
        return fire(self, at)

    with monkeypatch.context() as patch:
        patch.setattr(Bridge, "_fire", die)
        with pytest.raises(CrashInjected):
            send(db, "A", runtime=runtime)


def store_only(db, monkeypatch, runtime, request):
    """The request's prompt is stored and nothing of it ran."""
    def die(*_args, **_kwargs):
        raise CrashInjected("after_append")

    with monkeypatch.context() as patch:
        patch.setattr(Bridge, "run_cycle", die)
        with pytest.raises(CrashInjected):
            send(db, request, runtime=runtime)


def interrupted(db, runtime, request="A"):
    """Killed inside the provider call: the invocation marker stays open."""
    def die():
        raise CrashInjected("after_marker")

    runtime.script_deliver(("call", die))
    with pytest.raises(CrashInjected):
        send(db, request, runtime=runtime)


def hand(db, key="hand"):
    return append(db, "prompt", key, body="by hand", session_selector="latest")


def nothing(db, mp, rt):
    pass


def never_started(db, mp, rt):
    failed_a(db, rt)


def never_started_cancel(db, mp, rt):
    failed_a(db, rt)
    append(db, "control.cancel", "cancel")


def no_delivery(db, mp, rt):
    store_only(db, mp, rt, "A")


def no_delivery_cancel(db, mp, rt):
    store_only(db, mp, rt, "A")
    append(db, "control.cancel", "cancel")


def closed(db, mp, rt):
    failed_a(db, rt)
    assert send(db, "C", runtime=rt)["status"] == "delivered"


def retry_failed(db, mp, rt):
    failed_retry(db, rt)


def retry_failed_cancel(db, mp, rt):
    failed_retry(db, rt)
    append(db, "control.cancel", "cancel")


def retry_unused(db, mp, rt):
    uncertain_then_authorized(db, rt)


def retry_unused_cancel(db, mp, rt):
    uncertain_then_authorized(db, rt)
    append(db, "control.cancel", "cancel")


def uncertain(db, mp, rt):
    rt.script_deliver(("timeout", 5))
    assert send(db, "A", runtime=rt)["certainty"] == "MAY_HAVE_STARTED"


def open_marker(db, mp, rt):
    interrupted(db, rt)


def open_marker_on_retry(db, mp, rt):
    uncertain_then_authorized(db, rt)
    interrupted(db, rt)


def started(db, mp, rt):
    rt.script_deliver(("started", "x"), ("timeout", 5))
    assert send(db, "A", runtime=rt)["certainty"] == "STARTED"


def started_behind_b(db, mp, rt):
    """B is stored before an authorized retry of A starts and ends uncertain."""
    uncertain_then_authorized(db, rt)
    store_only(db, mp, rt, "B")
    rt.script_deliver(("started", "x"), ("timeout", 5))
    assert send(db, "A", runtime=rt)["certainty"] == "STARTED"


def _stored(name, point, *events):
    """A's result is stored and not acknowledged."""
    def build(db, mp, rt):
        if events:
            rt.script_deliver(*events)
        crash_at(db, mp, point, rt)

    build.__name__ = name
    return build


RESPONDED = "bridge.after_terminal_evidence_before_offset_ack"
UNRESPONDED = "bridge.after_terminal_evidence_before_response_append"
REFUSAL = (("started", "x"), ("refusal", {"outcome": "NOT_EXECUTED", "reason": "quota_exhausted"}))
stored_reply = _stored("stored_reply", RESPONDED)
stored_result_only = _stored("stored_result_only", UNRESPONDED)
stored_refusal = _stored("stored_refusal", "bridge.after_refusal_offset_before_ack", *REFUSAL)
stored_refusal_evidence = _stored("stored_refusal_evidence", "bridge.after_refusal_evidence", *REFUSAL)
stored_incomplete = _stored("stored_incomplete", "bridge.after_refusal_offset_before_ack", ("started", "x"),
                            ("incomplete", {"code": "truncated", "response": "part"}))
stored_denied = _stored("stored_denied", UNRESPONDED, ("started", "x"),
                        ("terminal", {"response": "", "denied_actions": ["shell"]}))
stored_violation = _stored("stored_violation", RESPONDED, ("started", "x"), ("terminal", {
    "response": None, "reply_complete": False, "reason": "workspace_changed",
    "workspace_changes": {"status": "observed", "count": 1},
    "error": {"code": "workspace_changed", "message": "changed"}}))


def stored_uncertain(db, mp, rt):
    stored_reply(db, mp, rt)
    with closing(sqlite3.connect(db)) as conn, conn:  # a lifecycle event the reply cannot settle
        conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "SELECT delivery_id,stream_id,peer_id,'runtime_error',certainty,'{}' FROM bridge_evidence "
                     "WHERE kind='terminal' ORDER BY seq DESC LIMIT 1")


def stored_denied_partial(db, mp, rt):
    with closing(sqlite3.connect(db)) as conn, conn:  # only ag goes on after an empty denial
        conn.execute("UPDATE peers SET adapter_ref='ag' WHERE peer_id='cx'")
    stored_denied(db, mp, rt)


def stored_reply_paused(db, mp, rt):
    stored_reply(db, mp, rt)
    append(db, "control.pause", "pause")


def uncertain_paused(db, mp, rt):
    uncertain(db, mp, rt)
    append(db, "control.pause", "pause")


def never_started_paused(db, mp, rt):
    failed_a(db, rt)
    append(db, "control.pause", "pause")


def hand_ahead(db, mp, rt):
    hand(db)
    store_only(db, mp, rt, "A")


def hand_behind_prompt(db, mp, rt):
    store_only(db, mp, rt, "Z")
    hand(db)
    store_only(db, mp, rt, "A")


def hand_failed_cancel(db, mp, rt):
    hand(db)
    rt.script_deliver(PREPARATION)
    assert send(db, "A", runtime=rt)["processed_status"] == "failed_not_started"
    append(db, "control.cancel", "cancel")


def hand_retry(db, mp, rt):
    hand(db)
    rt.script_deliver(("timeout", 5))
    first = send(db, "A", runtime=rt)
    assert first["certainty"] == "MAY_HAVE_STARTED"
    reconcile(db, first)


def hand_retry_cancel(db, mp, rt):
    hand_retry(db, mp, rt)
    append(db, "control.cancel", "cancel")


def paused(db, mp, rt):
    append(db, "control.pause", "pause")


def noted_cancel(db, mp, rt):
    failed_a(db, rt)
    append(db, "control.cancel", "cancel")
    crash_at(db, mp, "bridge.cancel_skip_before_ack", rt)


def claimed(db, mp, rt):
    uncertain(db, mp, rt)
    ClaimStore(db, Workspace(db.parent).generation).acquire("cx", STREAM, "live", 600)


def reserve_job(db):
    """A's lease is over and its provider job has no verified exit: the launch evidence names the job."""
    detail = json.dumps({"invocation_no": 1, "provider_job": JOB_NAME, "provider_pid": os.getpid(),
                         "provider_created": 123.0, "deadline_monotonic": 50.0, "limit_seconds": 5})
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "SELECT delivery_id,stream_id,peer_id,'launch_reserved',certainty,? FROM bridge_evidence "
                     "WHERE kind='about_to_invoke' ORDER BY seq DESC LIMIT 1", (detail,))


def held_job(db, mp, rt):
    crash_at(db, mp, "bridge.before_runtime_invoke", rt)
    reserve_job(db)


def held_job_behind_b(db, mp, rt):
    crash_at(db, mp, "bridge.before_runtime_invoke", rt)
    store_only(db, mp, rt, "B")
    with closing(sqlite3.connect(db)) as conn, conn:  # B was stored under A's claim: a later one would drop the hold
        conn.execute("UPDATE bridge_claims SET generation=(SELECT MAX(claim_generation) FROM bridge_invocations)")
    reserve_job(db)


def claim_downstream(db):
    CoreStore(db).create_stream(Stream(stream_id="child", members=["user", "cx"]))
    ClaimStore(db, Workspace(db.parent).generation).acquire(
        "cx", "child", "child-ask", 600, caller={"downstream_initial_from": STREAM})


def downstream(db, mp, rt):
    failed_a(db, rt)
    claim_downstream(db)


def downstream_behind_b(db, mp, rt):
    failed_a(db, rt)
    store_only(db, mp, rt, "B")
    claim_downstream(db)


STORES_B_ITSELF = (started_behind_b, held_job_behind_b, downstream_behind_b)

# --- the table: the ask's answer per state and asker

DELIVERS = ("delivered",)
CLAIMED = ("ask_claim_held",)
BLOCKED = ("blocked_uncertain",)  # the asker's own turn
CANCELLED = ("cancelled",)


def replay(status):
    return ("replay", status)


def queued(processed):
    return ("pending_earlier_record", processed)


def earlier(processed):
    """The ask settles or runs a record without an ask key: the dry run says `would_run_earlier`."""
    return ("earlier", processed)


def table(builder, **askers):
    # A who ending in `_orphan` asks with `orphan_receipts`, as `peerhub ask` does.
    return [pytest.param(builder, who.replace("_plus", "+"), expected, id=f"{builder.__name__}-{who}")
            for who, expected in askers.items()]


def stored(builder, status):
    return table(builder, A=replay(status), B=queued(status), B_plus=queued(status))


CASES = [
    *table(nothing, B=DELIVERS),
    *table(never_started, A=DELIVERS, B=DELIVERS, B_plus=DELIVERS),
    *table(never_started_cancel, A=CANCELLED, B=DELIVERS),
    *table(no_delivery, A=DELIVERS),
    *table(no_delivery_cancel, A=DELIVERS, B=DELIVERS),
    *table(closed, A=replay("failed_not_started")),
    *table(retry_failed, A=DELIVERS, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(retry_failed_cancel, A=BLOCKED, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(retry_unused, A=DELIVERS, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(retry_unused_cancel, A=BLOCKED, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(uncertain, A=BLOCKED, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(open_marker, A=BLOCKED, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(open_marker_on_retry, A=BLOCKED, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(started, A=BLOCKED, B=queued("blocked_uncertain")),
    *table(started_behind_b, B_plus=queued("blocked_uncertain")),
    *stored(stored_reply, "recovered_terminal"),
    *stored(stored_result_only, "recovered_terminal"),
    *stored(stored_refusal, "not_executed"),
    *stored(stored_refusal_evidence, "not_executed"),
    *stored(stored_incomplete, "truncated"),
    *stored(stored_denied, "denied_empty"),
    *stored(stored_violation, "workspace_changed"),
    *table(hand_ahead, A=earlier("delivered"), B=earlier("delivered"), B_plus=earlier("delivered")),
    *table(hand_behind_prompt, A=earlier("delivered"), B=earlier("delivered"), B_plus=earlier("delivered")),
    *table(hand_failed_cancel, A=earlier("cancelled"), B=earlier("cancelled"), B_plus=earlier("cancelled")),
    *table(hand_retry, B=earlier("delivered"), B_plus=earlier("delivered")),
    *table(hand_retry_cancel, B=queued("blocked_uncertain"), B_plus=queued("blocked_uncertain")),
    *table(paused, B=queued("paused")),
    *table(never_started_paused, A=("paused",), B=queued("paused"), B_plus=queued("paused")),
    *table(uncertain_paused, A=("paused",), B=queued("paused"), B_plus=queued("paused")),
    *stored(stored_reply_paused, "recovered_terminal"),
    *stored(stored_uncertain, "uncertain"),
    *stored(stored_denied_partial, "denied_partial"),
    *table(noted_cancel, A=CANCELLED),
    *table(claimed, A=CLAIMED, B=CLAIMED),
    *table(held_job, A=BLOCKED, A_orphan=BLOCKED, B=CLAIMED, B_orphan=BLOCKED),
    *table(held_job_behind_b, B_plus=CLAIMED, B_plus_orphan=BLOCKED),
    *table(downstream, A=CLAIMED, B=CLAIMED),
    *table(downstream_behind_b, B_plus=CLAIMED),
]

# --- the two answers


def build_state(tmp_path, monkeypatch, builder, who):
    db = tmp_path / "store" / "core.db"
    db.parent.mkdir()
    runtime = FakeRuntimeTarget()
    assert send(db, "seed", runtime=runtime)["status"] == "delivered"
    builder(db, monkeypatch, runtime)
    asker = who.removesuffix("_orphan")
    if asker == "B+" and builder not in STORES_B_ITSELF:
        store_only(db, monkeypatch, runtime, "B")
    runtime.calls.clear()
    return db, runtime, "A" if asker == "A" else "B"


def options_of(who):
    return {"orphan_receipts": True} if who.endswith("_orphan") else {}


def files(db):
    return {str(p.relative_to(db.parent)): p.read_bytes() for p in sorted(db.parent.rglob("*")) if p.is_file()}


def answer(db, request, runtime, **options):
    try:
        return send(db, request, runtime=runtime, **options)
    except ClaimHeldError:
        return {"status": "ask_claim_held"}


def own_record(db, request):
    found = rows(db, "SELECT record_id FROM records WHERE idempotency_key=?", f"ask:{request}")
    return found[0][0] if found else None


def attempts(db, request):
    return rows(db, "SELECT count(*) FROM bridge_deliveries WHERE record_id=?", own_record(db, request))[0][0]


def way_on(result):
    """The tokens of the way past the earlier turn that a refusal names."""
    message = (result.get("error") or {}).get("message") or ""
    found = {name for name, text in (
        ("nothing_stored", "Nothing was stored"), ("stored", "This prompt is stored"),
        ("queued", "queued behind it"), ("queued", "queue it behind it"),
        ("may_have_run", "earlier attempt may have run"), ("control.cancel", "control.cancel"),
        ("new_stream", "new, unique --stream")) if text in message}
    return found | {f"retry {target}" for target in re.findall(r"(?:Retry|Only) (?:request ID|record) ([\w-]+)", message)}


def delivered_ids(runtime):
    return [call[2] for call in runtime.calls if call[0] == "deliver"]


@pytest.mark.parametrize("builder, who, expected", CASES)
def test_the_asks_answer(tmp_path, monkeypatch, builder, who, expected):
    db, runtime, request = build_state(tmp_path, monkeypatch, builder, who)

    result = answer(db, request, runtime, **options_of(who))

    kind = expected[0]
    if kind == "delivered":
        assert (result["status"], result["record_id"]) == ("delivered", record(db, request))
        assert delivered_ids(runtime) == [record(db, request)]
    elif kind == "replay":
        assert (result["status"], result["record_id"]) == (expected[1], record(db, request))
        assert delivered_ids(runtime) == []
    elif kind in ("pending_earlier_record", "earlier"):
        assert (result["status"], result["processed_status"]) == ("pending_earlier_record", expected[1])
        assert own_record(db, request) not in delivered_ids(runtime)
    else:
        assert (result["status"], delivered_ids(runtime)) == (kind, [])


@pytest.mark.parametrize("builder, who, expected", CASES)
def test_the_dry_run_answers_as_the_ask(tmp_path, monkeypatch, builder, who, expected):
    db, runtime, request = build_state(tmp_path, monkeypatch, builder, who)
    before = files(db)

    preview = answer(db, request, runtime, dry_run=True, **options_of(who))

    assert files(db) == before and runtime.calls == []
    own = own_record(db, request)
    had = attempts(db, request) if own else 0
    real = answer(db, request, runtime, **options_of(who))
    kind = expected[0]
    if kind == "earlier" or (kind == "pending_earlier_record" and builder.__name__.startswith("stored_")):
        message = preview["error"]["message"]
        assert "send the same request ID again, before any other ask" in message
        if builder in (hand_retry, hand_ahead):
            assert ("may already have run" in message) is (builder is hand_retry)
    if kind in ("delivered", "replay"):
        assert "status" not in preview, preview
        assert preview["replay"] is (kind == "replay")
        assert real["record_id"] == record(db, request)
    elif kind == "ask_claim_held":
        assert preview["status"] == real["status"] == kind
    elif kind == "earlier":
        assert (preview["status"], preview["processed_status"]) == ("pending_earlier_record", "would_run_earlier"), preview
        assert preview["record_id"] == real["record_id"]
        assert (preview["delivery_id"], preview["certainty"]) == (None, None)
        assert record(db, request) not in delivered_ids(runtime) and attempts(db, request) == had
    else:
        fields = ("status", "processed_status", "record_id", "delivery_id", "certainty")
        assert "status" in preview, preview
        assert {f: preview.get(f) for f in fields} == {f: real.get(f) for f in fields}
        if real.get("processed_status") == "blocked_uncertain" or real["status"] == "blocked_uncertain":
            expected_way = way_on(real)
            if own is None and "queued" in expected_way:
                assert "The ask would store this prompt" in preview["error"]["message"]
            assert way_on(preview) == expected_way
            assert preview["blocked_by"] == real["blocked_by"]
        else:
            assert "blocked_by" not in preview
        if builder in (held_job, held_job_behind_b) and real["status"] == "blocked_uncertain":
            fields = ("prompt_stored", "requested_record_id", "reason", "next", "invocation_no", "recovery_command")
            assert {f: preview.get(f) for f in fields} == {f: real.get(f) for f in fields}
            assert preview["error"] == real["error"]
        if real.get("detail", {}).get("cancel_record_id"):
            assert preview["detail"]["cancel_record_id"] == real["detail"]["cancel_record_id"]


def test_case_ids_are_unique():
    assert len({case.id for case in CASES}) == len(CASES)


def test_the_way_on_of_a_record_without_an_ask_key_names_the_record(tmp_path, monkeypatch):
    db, runtime, request = build_state(tmp_path, monkeypatch, hand_retry_cancel, "B")
    (target,), = rows(db, "SELECT record_id FROM records WHERE idempotency_key='hand'")

    for result in (answer(db, request, runtime, dry_run=True), answer(db, request, runtime)):
        assert f"a retry of record {target};" in result["error"]["message"]


@pytest.mark.parametrize("processed", ["truncated", "incomplete", "paused", "cancelled", "would_run_earlier"])
def test_a_prompt_that_never_ran_gets_no_recovery_code(processed):
    assert select_guidance_code(status="pending_earlier_record", processed_status=processed) == ""


@pytest.mark.parametrize("certainty", ["STARTED", "MAY_HAVE_STARTED"])
def test_a_pause_behind_a_turn_that_may_have_run_keeps_the_warning(certainty):
    code = select_guidance_code(status="pending_earlier_record", processed_status="paused", certainty=certainty)
    assert code == "ask_blocked_uncertain"


def test_a_refused_claim_with_no_invocation_reads_no_store(tmp_path, monkeypatch):
    db, runtime, request = build_state(tmp_path, monkeypatch, nothing, "B")

    def acquire(self, *_args, **_kwargs):
        def fail(_self):
            raise sqlite3.OperationalError("unable to open database file")

        monkeypatch.setattr(ClaimStore, "snapshot", fail)
        raise ClaimHeldError("another ask is running")

    monkeypatch.setattr(ClaimStore, "acquire", acquire)
    with pytest.raises(ClaimHeldError):
        send(db, request, runtime=runtime)


def test_a_store_without_bridge_tables_passes_over_what_the_ask_passes_over(tmp_path, monkeypatch):
    db = tmp_path / "store" / "core.db"
    db.parent.mkdir()
    store = CoreStore(db)
    for peer in ("cx", "user"):
        store.register_peer(Peer(peer_id=peer, adapter_ref="fake"))
    store.create_stream(Stream(stream_id=STREAM, members=["user", "cx"]))
    store.append_record(stream_id=STREAM, author_peer_id="cx", kind="prompt", body="own", targets=["user"],
                        idempotency_key="own", metadata={}, created_at=utc_now_iso())
    append(db, "prompt", "ask:A", body="prompt of A")
    runtime = FakeRuntimeTarget()
    before = files(db)

    preview = answer(db, "B", runtime, dry_run=True)

    assert files(db) == before
    assert "status" not in preview, preview
    assert answer(db, "B", runtime)["status"] == "delivered"
    assert delivered_ids(runtime) == [record(db, "B")]


def test_an_unapplied_resume_over_an_applied_pause_is_seen(tmp_path, monkeypatch):
    """The ask applies the resume first and then closes A; the dry run must not stay at the applied pause."""
    db, runtime, request = build_state(tmp_path, monkeypatch, never_started, "B")
    pause = append(db, "control.pause", "pause")
    Bridge(CoreStore(db), ClaimStore(db, Workspace(db.parent).generation), owner_id="op").handle_control(
        pause.record_id, runtime, "cx")
    append(db, "control.resume", "resume")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM bridge_controls").fetchone()[0] == 1
    runtime.calls.clear()

    assert "status" not in answer(db, request, runtime, dry_run=True)
    assert answer(db, request, runtime)["status"] == "delivered"
