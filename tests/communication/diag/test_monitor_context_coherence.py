"""Context sample coherence at the public monitor boundary."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.diag, pytest.mark.platform_sensitive]
READ_AT = 2_000_000_000.0
ANCIENT_SAMPLE = READ_AT - 31_536_000  # One year old: clearly stale without defining an exact TTL.


def _context_from_public_frame(tmp_path, *, patch_detail=None, read_at: float = READ_AT, kind: str = "cc"):
    from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    harness = BridgeHarness(tmp_path / "workspace")
    bseed(harness)
    result = harness.delivery_cycle("b", "s", _ProviderTelemetryRuntime(kind))
    with harness.cs.transaction() as conn:
        receipt = conn.execute(
            "SELECT seq,detail FROM bridge_evidence WHERE delivery_id=? AND kind='session_telemetry'",
            (result.delivery_id,),
        ).fetchone()
        detail = json.loads(receipt["detail"])
        if patch_detail is not None:
            patch_detail(detail)
            # These adversarial fixtures model corrupted/legacy persisted facts;
            # production receipts remain append-only.
            conn.execute("DROP TRIGGER bridge_evidence_no_update")
            conn.execute("UPDATE bridge_evidence SET detail=? WHERE seq=?",
                         (json.dumps(detail, separators=(",", ":")), receipt["seq"]))
    frame = render_monitor_frame(harness.db_path, ["context"], read_at=read_at)
    return frame["groups"]["context"]["data"]["sessions"][0]["context"]


def _candidate(detail: dict[str, object]) -> None:
    """Attach an explicit sample identity; current writer data has no such sample."""
    handle = str(detail["handle"])
    generation = int(detail["generation"])
    sample_at = 1_999_999_900.0
    detail.update({
        "configured_model": "claude-sonnet",
        "resolved_model": "claude-sonnet",
        "last_input_tokens": 80,
        "context_window": 100,
        "context_pct": 80.0,
        "source": "cc.context.v1",
        "observed_at": sample_at,
        "window_reported_at": sample_at,
        "context_sample": {
            "sample_id": "ctx-1",
            "handle": handle,
            "generation": generation,
            "model": "claude-sonnet",
            "source": "cc.context.v1",
            "observed_at": sample_at,
            "window_sample_id": "ctx-1",
        },
    })


@pytest.mark.parametrize(("name", "mutation"), [
    ("unsupported source", lambda d: (d.update(source="unknown.context.v99"),
                                        d["context_sample"].update(source="unknown.context.v99"))),
    ("stale sample", lambda d: (d.update(observed_at=ANCIENT_SAMPLE, window_reported_at=ANCIENT_SAMPLE),
                                 d["context_sample"].update(observed_at=ANCIENT_SAMPLE))),
    ("future sample", lambda d: (d.update(observed_at=READ_AT + 1, window_reported_at=READ_AT + 1),
                                  d["context_sample"].update(observed_at=READ_AT + 1))),
    ("malformed timestamp", lambda d: (d.update(observed_at="yesterday", window_reported_at="yesterday"),
                                        d["context_sample"].update(observed_at="yesterday"))),
    ("window from different sample", lambda d: d["context_sample"].update(window_sample_id="ctx-other")),
    ("model mismatch", lambda d: d["context_sample"].update(model="gpt-unrelated")),
    ("session mismatch", lambda d: d["context_sample"].update(handle="another-session")),
    ("generation mismatch", lambda d: d["context_sample"].update(generation=int(d["generation"]) + 1)),
    ("occupancy exceeds window", lambda d: d.update(last_input_tokens=101)),
    ("percentage inconsistent", lambda d: d.update(context_pct=79.0)),
])
def test_incoherent_context_is_unknown_with_a_reason(tmp_path, name, mutation):
    def patch(detail: dict[str, object]) -> None:
        _candidate(detail)
        mutation(detail)

    context = _context_from_public_frame(tmp_path, patch_detail=patch)
    assert context["occupancy_tokens"] is None, name
    assert context["window_tokens"] is None, name
    assert context["percent"] is None, name
    assert context["state"] == "UNKNOWN", name
    assert isinstance(context["reason"], str) and context["reason"], name


def test_writer_null_context_stays_unknown_with_reason_on_public_monitor_path(tmp_path):
    context = _context_from_public_frame(tmp_path)
    assert context["occupancy_tokens"] is None
    assert context["window_tokens"] is None
    assert context["percent"] is None
    assert context["state"] == "UNKNOWN"
    assert isinstance(context["reason"], str) and context["reason"]


# ---- #376 P2: the one validated source, an estimate of a cc ask's context at its end ------------------------------------
SAMPLE_AT = 1_999_999_900.0


def _estimate(detail: dict[str, object], **change: object) -> None:
    """The receipt fields the writer fills for a cc ask (no new key), then one change."""
    detail.update({"last_input_tokens": 80, "context_window": 100, "context_pct": 80, "source": "cc.stream.context",
                   "observed_at": SAMPLE_AT, "window_reported_at": SAMPLE_AT})
    detail.update(change)


@pytest.mark.parametrize("change", [
    {}, {"context_pct": 80.0}, {"last_input_tokens": 100, "context_pct": 100},
    {"last_input_tokens": 0, "context_pct": 0},
    {"last_input_tokens": 1, "context_window": 100_000_000, "context_pct": 0}, {"window_reported_at": SAMPLE_AT - 5}])
def test_a_cc_estimate_is_exposed_with_its_time(tmp_path, change):
    stored: dict[str, object] = {}

    def patch(detail: dict[str, object]) -> None:
        _estimate(detail, **change)
        stored.update(detail)

    assert _context_from_public_frame(tmp_path, patch_detail=patch) == {
        "occupancy_tokens": stored["last_input_tokens"], "window_tokens": stored["context_window"],
        "percent": int(stored["last_input_tokens"]) * 100 / int(stored["context_window"]), "source": "cc.stream.context", "observed_at": SAMPLE_AT,
        "window_reported_at": stored["window_reported_at"], "state": "ESTIMATED", "reason": None}


@pytest.mark.parametrize(("name", "change"), [
    ("another source", {"source": "cc.context.v1"}),
    ("no source", {"source": None}),
    ("percentage inconsistent", {"context_pct": 79}),
    ("percentage is a bool", {"last_input_tokens": 1, "context_pct": True}),
    ("percentage is text", {"context_pct": "80"}),
    ("percentage missing", {"context_pct": None}),
    ("occupancy exceeds window", {"last_input_tokens": 101, "context_pct": 100}),
    ("negative occupancy", {"last_input_tokens": -1, "context_pct": -1}),
    ("occupancy is a bool", {"last_input_tokens": True, "context_pct": 1}),
    ("occupancy is a float", {"last_input_tokens": 80.0}),
    ("occupancy is text", {"last_input_tokens": "80"}),
    ("window is zero", {"context_window": 0}),
    ("window is a float", {"context_window": 100.0}),
    ("window is a bool", {"last_input_tokens": 1, "context_window": True, "context_pct": 100}),
    ("window over the bound", {"context_window": 100_000_001, "context_pct": 0}),
    ("window time missing", {"window_reported_at": None}),
    ("window time is text", {"window_reported_at": "yesterday"}),
    ("window time is a bool", {"window_reported_at": True}),
    ("sample time is text", {"observed_at": "yesterday"}),
    ("sample time is not finite", {"observed_at": float("inf")}),
])
def test_a_cc_estimate_that_fails_a_check_is_unknown(tmp_path, name, change):
    context = _context_from_public_frame(tmp_path, patch_detail=lambda detail: _estimate(detail, **change))
    assert (context["occupancy_tokens"], context["window_tokens"], context["percent"]) == (None, None, None), name
    assert (context["observed_at"], context["window_reported_at"]) == (None, None), name
    assert (context["state"], context["reason"]) == ("UNKNOWN", "unvalidated_context_source"), name


@pytest.mark.parametrize("kind", ["cx", "ag"])
def test_the_cc_source_on_another_provider_stays_unknown(tmp_path, kind):
    context = _context_from_public_frame(tmp_path, patch_detail=_estimate, kind=kind)
    assert (context["occupancy_tokens"], context["window_tokens"], context["percent"]) == (None, None, None)
    assert (context["state"], context["reason"]) == ("UNKNOWN", "unvalidated_context_source")


CX_THREAD = "00000000-0000-4000-8000-000000000001"
OTHER_THREAD = "00000000-0000-4000-8000-000000000002"
ROLLOUT = Path(__file__).resolve().parents[1] / "fixtures" / "telemetry" / "cx-monitor-rollout.jsonl"


def _rollout(root: Path, thread: str) -> Path:
    return root / "sessions" / "2026" / "12" / "07" / f"rollout-2026-12-07T00-00-00-{thread}.jsonl"


def _fixture_index(root: Path) -> Path:
    root.mkdir()
    first = _rollout(root, CX_THREAD)
    first.parent.mkdir(parents=True)
    captured = ROLLOUT.read_bytes()
    first.write_bytes(captured)
    other = _rollout(root, OTHER_THREAD)
    other.write_bytes(captured.replace(CX_THREAD.encode(), OTHER_THREAD.encode()).replace(b"55424", b"42000"))
    index = root / "state_5.sqlite"
    with closing(sqlite3.connect(index)) as conn, conn:
        conn.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, model TEXT)")
        conn.executemany("INSERT INTO threads VALUES (?,?,'gpt-6.2-sol')", [(CX_THREAD, str(first)), (OTHER_THREAD, str(other))])
    return index


def test_codex_rollout_fixture_pins_failure_reasons(tmp_path: Path) -> None:
    from peerhub.extensions.lead_sessions import codex_context

    root = tmp_path / "codex"
    index = _fixture_index(root)
    rollout = _rollout(root, CX_THREAD)
    raw = ROLLOUT.read_bytes()
    unknown = codex_context(str(root), None)
    assert unknown["reason"] == "missing_registration"
    assert codex_context(str(root), CX_THREAD, "wrong-model")["reason"] == "turn_or_model_mismatch"
    rollout.write_bytes(raw.replace(CX_THREAD.encode(), OTHER_THREAD.encode()))
    assert codex_context(str(root), CX_THREAD)["reason"] == "thread_mismatch"
    rollout.write_bytes(raw + b'{"type":"compacted","payload":{}}\n')
    assert codex_context(str(root), CX_THREAD)["reason"] == "compaction_without_sample"
    rollout.write_bytes(raw.replace(b'"last_token_usage"', b'"total_token_usage"'))
    assert codex_context(str(root), CX_THREAD)["reason"] == "invalid_sample"
    rollout.write_bytes(raw.rsplit(b"\n", 2)[0] + b"\n")
    assert codex_context(str(root), CX_THREAD)["reason"] == "absent_sample"
    rollout.write_bytes(raw.replace(b',"model_context_window":475000}}}', b'}}}'))
    missing_window = codex_context(str(root), CX_THREAD)
    assert (missing_window["tokens"], missing_window["window"], missing_window["reason"]) == (55424, None, "window_unknown")
    rollout.unlink()
    assert codex_context(str(root), CX_THREAD)["reason"] == "inaccessible_rollout"
    with closing(sqlite3.connect(index)) as conn, conn:
        conn.execute("ALTER TABLE threads RENAME COLUMN rollout_path TO unknown_layout")
    assert codex_context(str(root), CX_THREAD)["reason"] == "thread_index_schema"
    with closing(sqlite3.connect(index)) as conn, conn:
        conn.execute("ALTER TABLE threads RENAME TO old_threads")
        conn.execute("CREATE TABLE threads(id TEXT, rollout_path TEXT, model TEXT, slot TEXT, PRIMARY KEY(id,slot))")
        conn.executemany("INSERT INTO threads VALUES (?,?,?,?)",
                         [(CX_THREAD, str(rollout), "gpt-6.2-sol", slot) for slot in ("one", "two")])
    assert codex_context(str(root), CX_THREAD)["reason"] == "ambiguous_registration"


@pytest.mark.parametrize("foreign", [False, True])
def test_shared_session_evidence_codex_lead_and_peer_generations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, foreign: bool,
) -> None:
    from peerhub.cli.monitor_leads_view import expanded_leads
    from peerhub.core.peer_kinds import config_root_key
    from peerhub.extensions.caller import detect_caller
    from peerhub.extensions import monitor_activity
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime, _start_telemetry_delivery
    from tests.communication.harness.bridge import BridgeHarness

    root = tmp_path / "codex"
    _fixture_index(root)
    monkeypatch.setenv("CODEX_HOME", str(root))
    monkeypatch.setenv("PEERHUB_MONITOR_TEXT", "off")
    harness = BridgeHarness(tmp_path / "workspace")
    _, delivery = _start_telemetry_delivery(harness, _ProviderTelemetryRuntime("cx"))
    registration = detect_caller({"CODEX_THREAD_ID": CX_THREAD, "CODEX_HOME": str(root)})
    registration.update(caller_pid=1, caller_created=1.0)
    if foreign:
        registration["host"] = "other host"
    with harness.cs.transaction() as conn:
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES (?,'s','b','caller','STARTED',?)", (delivery, json.dumps(registration)))
        conn.execute("UPDATE bridge_session_history SET vendor_session_id=?", (CX_THREAD,))
        conn.execute("UPDATE bridge_session_monitor_stats SET binding_json=?",
                     (json.dumps({"model": "gpt-6.2-sol", "codex_root_key": config_root_key(str(root))}),))
        conn.execute("INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
                     "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at,vendor_session_id) "
                     "SELECT 'sess-second',stream_id,peer_id,runtime_kind,'foreign-ext',session_generation+1,"
                     "adapter_fingerprint,'',resumable,state,last_seen,created_at,? FROM bridge_session_history", (OTHER_THREAD,))
        conn.execute("INSERT INTO bridge_session_monitor_stats(session_handle,reuse_count,fresh_count,counts_complete,binding_json) "
                     "SELECT 'sess-second',0,0,1,binding_json FROM bridge_session_monitor_stats")

    def cc_lead(**facts: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        assert facts["text_on"] is False and facts["context_evidence"] is True
        return [{"key": "a" * 64, "_context_evidence": {"tokens": None, "window": None, "reason": "unreadable_or_missing_transcript"}}], {
            "state": "partial", "unreadable": 1, "not_read": 0}

    selected = ["activity", "context"]
    monkeypatch.setattr(monitor_activity, "ask_process_state", lambda *_: "alive")
    options = {"read_at": harness.clock.now(), "lead_reader": cc_lead,
               "liveness": lambda host, *_: host == registration["host"] and not foreign}
    machine = render_monitor_frame(harness.db_path, selected, **options)
    human = render_monitor_frame(harness.db_path, selected, human=True, **options)
    page = machine["groups"]["context"]["data"]["session_evidence"]
    assert page == human["groups"]["context"]["data"]["session_evidence"]
    actors = machine["groups"]["context"]["data"]["actors"]
    assert actors == human["groups"]["context"]["data"]["actors"]
    peer = next(actor for actor in actors if actor.get("generation") == 1)
    assert (peer["used_tokens"], peer["limit_tokens"], peer["basis"], peer["limit_source"]) == (
        55_424, 475_000, "last_call_input", "reported")
    if not foreign:
        cx = next(actor for actor in actors if actor["role"] == "lead" and actor["binding"]["provider"] == "cx")
        assert (cx["used_tokens"], cx["limit_tokens"], cx["basis"], cx["limit_source"]) == (
            55_424, 475_000, "last_call_input", "reported")
        assert (cx["liveness"], cx["liveness_basis"]) == ("active", "caller_process")
    machine_leads = machine["groups"]["activity"]["data"]["leads"]
    assert all("_context_evidence" not in (lead["session"] or {}) for lead in machine_leads)
    assert (page["total"], page["returned"], page["partial"]) == (4, 4, 2 if foreign else 1)
    rows = {(row["kind"], row["provider"], row.get("generation")): row["context"] for row in page["items"]}
    assert (rows["peer", "cx", 1]["tokens"], rows["peer", "cx", 1]["window"]) == (55424, 475000)
    assert rows["peer", "cx", 2]["tokens"] == 42000
    lead = rows["lead", "cx", None]
    if foreign:
        assert lead["tokens"] is None and lead["reason"] == "no_registered_session"
    else:
        assert (lead["tokens"], lead["window"]) == (55424, 475000)
        pairs = {f"{kind}-{provider}-{gen or 0}": [value["tokens"], value["window"]]
                 for (kind, provider, gen), value in rows.items()}
        assert json.dumps(pairs, sort_keys=True, separators=(",", ":")) == (
            '{"lead-cc-0":[null,null],"lead-cx-0":[55424,475000],"peer-cx-1":[55424,475000],"peer-cx-2":[42000,475000]}'
        )
    assert rows["lead", "cc", None]["reason"] == "unreadable_or_missing_transcript"
    lines = expanded_leads(human["groups"]["activity"]["data"], None, 140, False, None, rich=False, paint=False)
    assert any("55,424 last-call input tokens" in line and "475,000" in line for line in lines) is not foreign
    assert CX_THREAD not in json.dumps(machine)


def test_claude_lead_context_counts_each_cache_component_once() -> None:
    from peerhub.extensions.lead_sessions import _inspection_context, _tail_facts  # pyright: ignore[reportPrivateUsage]

    turn = {"type": "assistant", "timestamp": "2026-12-07T00:00:00Z", "requestId": "same-call",
            "message": {"model": "claude-test", "usage": {
                "input_tokens": 4, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 6}}}
    sidechain = {**turn, "isSidechain": True, "message": {**turn["message"], "usage": {"input_tokens": 99}}}
    tail = b"\n".join(json.dumps(event).encode() for event in (turn, turn, sidechain)) + b"\n"
    facts = _tail_facts(tail, 0, False)
    context = _inspection_context(facts["context_evidence"], {"claude-test": 100}, [], cut=False)
    assert (context["tokens"], context["window"], context["percent"]) == (40, 100, 40)


@pytest.fixture
def liveness_store(tmp_path):
    from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime, _start_telemetry_delivery
    from tests.communication.harness.bridge import BridgeHarness

    harness = BridgeHarness(tmp_path / "workspace")
    _start_telemetry_delivery(harness, _ProviderTelemetryRuntime())
    with harness.cs.transaction() as conn:
        conn.execute("UPDATE bridge_session_history SET state='ACTIVE'")
    return harness


def _peer_actor(harness, *, read_at: float):
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    frame = render_monitor_frame(harness.db_path, ["activity", "context"], read_at=read_at)
    return next(actor for actor in frame["groups"]["context"]["data"]["actors"] if actor["role"] == "peer")


def test_stored_active_18_days_old_is_retained(liveness_store):
    actor = _peer_actor(liveness_store, read_at=liveness_store.clock.now() + 18 * 86400)
    assert (actor["state"], actor["liveness"], actor["liveness_basis"]) == ("ACTIVE", "retained", "none")


def test_running_ask_with_live_process_is_active(liveness_store, monkeypatch):
    from peerhub.extensions import monitor_activity

    monkeypatch.setattr(monitor_activity, "ask_process_state", lambda *_: "alive")
    actor = _peer_actor(liveness_store, read_at=liveness_store.clock.now())
    assert (actor["liveness"], actor["liveness_basis"]) == ("active", "running_ask")


@pytest.mark.parametrize(("age", "expected"), [(300, "idle"), (301, "retained")])
def test_idle_boundary_is_300_seconds_inclusive(liveness_store, age, expected):
    actor = _peer_actor(liveness_store, read_at=liveness_store.clock.now() + age)
    assert (actor["liveness"], actor["liveness_basis"]) == (expected, "last_seen" if expected == "idle" else "none")


@pytest.mark.parametrize(("case", "expected"), [
    ("overdue", "retained"),
    ("dead", "lost"),
    ("foreign_lineage", "unknown"),
    ("future", "unknown"),
])
def test_overdue_dead_or_wrong_generation_is_never_active(liveness_store, monkeypatch, case, expected):
    from peerhub.extensions import monitor_activity
    from peerhub.extensions.liveness import PROCESSES_DEAD

    now = liveness_store.clock.now()
    monkeypatch.setattr(monitor_activity, "ask_process_state", lambda *_: PROCESSES_DEAD if case == "dead" else "alive")
    if case == "overdue":
        now += 301
    elif case == "foreign_lineage":
        Path(liveness_store.db_path).with_name("workspace.generation").write_text("another-lineage", encoding="utf-8")
    elif case == "future":
        with liveness_store.cs.transaction() as conn:
            conn.execute("UPDATE bridge_session_history SET last_seen=?", (now + 1,))
    actor = _peer_actor(liveness_store, read_at=now)
    assert actor["liveness"] == expected


@pytest.mark.parametrize(("host", "namespace", "caller_alive", "expected"), [
    ("local-host", "local-ns", None, "active"),
    ("another-host", "local-ns", True, "idle"),
    ("local-host", "another-ns", True, "idle"),
    ("local-host", "local-ns", False, "idle"),
])
def test_registered_lead_claim_requires_matching_process_domain(
    liveness_store, monkeypatch, host, namespace, caller_alive, expected,
):
    from peerhub.extensions import monitor_activity
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    monkeypatch.setattr(monitor_activity, "_this_host", lambda: "local-host")
    monkeypatch.setattr(monitor_activity, "_this_ns", lambda: "local-ns")
    session = "a" * 32
    registration = {"v": 1, "tool": "cc", "session": session, "label": "lead", "host": host, "ns": namespace,
                    "ask_pid": 1, "ask_created": 1.0}
    with liveness_store.cs.transaction() as conn:
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "SELECT delivery_id,stream_id,peer_id,'caller','STARTED',? FROM bridge_deliveries",
                     (json.dumps(registration),))

    def registrations(**_):
        return [{"key": hashlib.sha256(session.encode()).hexdigest(), "alive": True}], {
            "state": "read", "unreadable": 0, "not_read": 0}

    frame = render_monitor_frame(liveness_store.db_path, ["activity", "context"],
                                 read_at=liveness_store.clock.now(), lead_reader=registrations,
                                 liveness=lambda *args: caller_alive)
    lead = next(actor for actor in frame["groups"]["context"]["data"]["actors"] if actor["role"] == "lead")
    assert (lead["activity"]["running"], lead["liveness"]) == (1, expected)


def test_peer_actor_names_the_lead_of_its_latest_in_scope_ask(liveness_store):
    """#950: a peer session row carries `lead: {id, label}` of the ask that used it, and null without caller evidence."""
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    assert _peer_actor(liveness_store, read_at=liveness_store.clock.now())["lead"] is None
    caller = {"v": 1, "tool": "cc", "session": "b" * 32, "label": "lead-a", "host": "h", "ns": "n",
              "ask_pid": 1, "ask_created": 1.0, "cwd": "/private/lead-a"}
    with liveness_store.cs.transaction() as conn:
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "SELECT delivery_id,stream_id,peer_id,'caller','STARTED',? FROM bridge_deliveries", (json.dumps(caller),))
    frame = render_monitor_frame(liveness_store.db_path, ["activity", "context"], read_at=liveness_store.clock.now())
    actors = frame["groups"]["context"]["data"]["actors"]
    lead = next(actor for actor in actors if actor["role"] == "lead")
    peer = next(actor for actor in actors if actor["role"] == "peer")
    assert peer["lead"] == {"id": lead["id"], "label": "lead-a"}
    assert "/private" not in json.dumps(peer)
