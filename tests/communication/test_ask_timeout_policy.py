import tempfile
import json
import shlex
from pathlib import Path
from uuid import uuid4

import pytest

from peerhub import _model_config as policy
from peerhub.cli.app import build_parser, main
from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS
from peerhub.extensions.batch import ManifestError, parse_manifest
from peerhub.extensions.adapters.api import OaRuntimeTarget
from peerhub.extensions.adapters.process import BoundedProcess
from peerhub.extensions.ask import ask
from tests.communication.fakes.runtime import FakeRuntimeTarget


def test_packaged_timeout_classes_and_silence():
    totals = {"vote": 1800, "review": 1800, "plan": 1800, "lookup": 600,
              "other": 600, "implement": 3600}
    for task_class, seconds in totals.items():
        for kind in BUILTIN_PEER_KINDS:
            resolved = policy.resolve_ask_timeouts(task_class, kind, None, packaged_only=True)
            assert (resolved.total_seconds, resolved.silence_seconds) == (seconds, None)
            assert resolved.sources["total_seconds"].layer == "packaged"


def test_timeout_layers_and_batch_worker_agree(monkeypatch, tmp_path, capsys):
    profile_paths, read_table = policy.profile_config_paths, policy._read_timeout_table
    paths = [("global", Path("global/models.toml")), ("workspace", Path("workspace/models.toml"))]
    layers = {
        paths[0][1]: {"vote": {"total_seconds": 1900, "silence_seconds": 100, "silence_by_adapter": {"cx": 75}}},
        paths[1][1]: {"vote": {"total_seconds": 2000}},
    }
    monkeypatch.setattr(policy, "profile_config_paths", lambda _: paths)
    monkeypatch.setattr(policy, "_read_timeout_table", layers.__getitem__)
    vote = policy.resolve_ask_timeouts("vote", "cx", Path("workspace"))
    assert (vote.total_seconds, vote.silence_seconds) == (2000, 75)
    assert vote.sources["total_seconds"].layer == "workspace"
    assert vote.sources["silence_seconds"].key == "ask_timeouts.vote.silence_by_adapter.cx"
    layers[paths[1][1]]["vote"]["silence_seconds"] = 30
    assert policy.resolve_ask_timeouts("vote", "cx", Path("workspace")).silence_seconds == 30
    parser = build_parser()
    omitted = parser.parse_args(["ask", "cx", "x"])
    explicit = parser.parse_args(["ask", "cx", "x", "--timeout-seconds", "12", "--silence-timeout-seconds", "off"])
    assert omitted.timeout_seconds is omitted.silence_timeout_seconds is policy.UNSET
    assert (explicit.timeout_seconds, explicit.silence_timeout_seconds) == (12, None)
    overridden = policy.resolve_ask_timeouts("vote", "cx", Path("workspace"), total=12, silence=None)
    assert (overridden.total_seconds, overridden.silence_seconds) == (12, None)
    assert overridden.sources["silence_seconds"].layer == "argument"
    row = {"task_id": "a", "peer": "cx", "prompt": "x"}
    assert parse_manifest({"tasks": [row]}, base=Path.cwd(), batch_id="b")[0].timeout_s is policy.UNSET
    row["silence_timeout_s"] = "off"
    assert parse_manifest({"tasks": [row]}, base=Path.cwd(), batch_id="b")[0].silence_timeout_s is None
    row["silence_timeout_s"] = None
    with pytest.raises(ManifestError, match="silence_timeout_s"):
        parse_manifest({"tasks": [row]}, base=Path.cwd(), batch_id="b")

    from peerhub.extensions import batch
    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget

    monkeypatch.setattr(policy, "profile_config_paths", profile_paths)
    monkeypatch.setattr(policy, "_read_timeout_table", read_table)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    db = tmp_path / "core.db"
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps({"tasks": [{"task_id": "vote", "peer": "cx", "prompt": "Vote", "class": "vote",
                                               "workspace": str(tmp_path), "profile": "cx.deepthink"}]}), encoding="utf-8")
    argv = ["--db", str(db), "batch", "run", str(manifest), "--batch-id", "batch", "--max-parallel", "1", "--json"]
    assert main([*argv, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)["tasks"][0]["timeout_policy"]
    stream, request = batch.derive_ids("batch", "vote")
    task = batch.load_manifest(manifest, batch_id="batch")[0]
    snapshot = batch.task_timeouts(task, "cx")
    scope = policy.batch_timeout_scope("batch", "vote", str(db), stream, request, "cx", tmp_path)
    monkeypatch.setenv("PEERHUB_BATCH_ID", "batch")
    monkeypatch.setenv("PEERHUB_BATCH_TASK", "vote")
    monkeypatch.setenv(policy.BATCH_TIMEOUT_ENV, policy.encode_batch_timeouts(scope, snapshot))
    overlay = tmp_path / ".peerhub/config/models.toml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("[ask_timeouts.vote]\ntotal_seconds = 10\n", encoding="utf-8")

    def target(kind, workspace, **settings):
        import os

        assert policy.BATCH_TIMEOUT_ENV not in os.environ
        assert settings["timeout_s"] == 1800
        real = CliRuntimeTarget(kind, workspace, env_extra={policy.BATCH_TIMEOUT_ENV.lower(): "private"}, **settings)
        assert policy.BATCH_TIMEOUT_ENV not in {key.upper() for key in real._env}
        fixture_times = [20, 40, 60, 80, 100, 120, 300, 800, 1500, 2400]
        assert fixture_times[8] < real.timeout_s < fixture_times[9]  # nearest-rank p90 of the ten fake turns
        fake = FakeRuntimeTarget().script_deliver(("started", "vote"), ("terminal", {"response": "yes"}))
        fake.silence_mode = real.silence_mode
        return fake

    monkeypatch.setattr("peerhub.extensions.ask.CliRuntimeTarget", target)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)
    worker = ["--db", str(db), "ask", "cx", "Vote", "--class", "vote", "--profile", "cx.deepthink",
              "--stream", stream, "--request-id", request, "--workspace", str(tmp_path), "--json"]
    assert main(worker) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["response"] == "yes" and receipt["timeout_policy"] == preview
    monkeypatch.setenv(policy.BATCH_TIMEOUT_ENV, policy.encode_batch_timeouts(scope, snapshot))
    assert main([*worker, "--silence-timeout-seconds", "off"]) == 2
    assert "conflicts with timeout flags" in capsys.readouterr().err


@pytest.mark.parametrize("entry", [
    {"total_seconds": 0}, {"total_seconds": None}, {"total_seconds": True},
    {"silence_seconds": -1}, {"silence_seconds": float("inf")}, {"silence_seconds": None},
    {"silence_by_adapter": {"typo": 60}}, {"silence_by_adapter": {"cx": False}}, {"typo": 60},
])
def test_timeout_layer_rejects_invalid_entries(entry):
    with pytest.raises(ValueError, match="ask_timeouts"):
        policy.validate_timeout_table({"other": entry})


def test_timeout_layer_rejects_unknown_class():
    with pytest.raises(ValueError, match="ask_timeouts"):
        policy.validate_timeout_table({"typo": {"total_seconds": 20}})


def test_worker_and_claim_budget(tmp_path, monkeypatch):
    assert policy.NATIVE_TEARDOWN_SECONDS == 26
    assert policy.COLD_PROVIDER_SETUP_SECONDS == 198
    assert policy.ask_lease_seconds(1800, 2000) == 2526
    assert policy.ask_lease_seconds(1800, None) == 2326
    assert policy.batch_worker_seconds(1800, 1) == 2476
    assert policy.batch_worker_seconds(1800, 900) == 2700
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.bridge_claims import ClaimStore

    seconds = 0.0
    db = tmp_path / "core.db"
    claims = ClaimStore

    def with_clock(path, **options):
        return claims(path, clock=lambda: seconds, **options)

    class SlowTarget(FakeRuntimeTarget):
        timeout_s = 2000
        silence_timeout_s = None

        def deliver(self, session_id, record, catch_up):
            nonlocal seconds
            seconds += policy.COLD_PROVIDER_SETUP_SECONDS
            seconds += self.timeout_s  # before the first started event, as on an API target
            seconds += policy.NATIVE_TEARDOWN_SECONDS
            yield "started", "api"
            yield "terminal", {"response": "completed"}

    def gate(acquire):
        nonlocal seconds
        seconds += policy.ASK_ADMISSION_SECONDS + policy.BATCH_STARTUP_SECONDS
        return acquire(False)

    monkeypatch.setattr(ask_module, "ClaimStore", with_clock)
    started = ask(db, "worker", "Review", task_class="review", runtime=SlowTarget(), launch_gate=gate)
    assert started["status"] == "delivered"
    assert started["timeout_policy"]["sources"]["total_seconds"]["layer"] == "runtime"


def test_low_level_timeout_default_and_validation():
    cwd = str(Path.cwd())
    proc = BoundedProcess(["unused"], stdin=None, cwd=cwd, env={})
    assert proc._timeout_s == 600
    with pytest.raises(ValueError, match="positive"):
        BoundedProcess(["unused"], stdin=None, cwd=cwd, env={}, timeout_s=0)
    assert OaRuntimeTarget(cwd, model="gpt-test").timeout_s == 600


def test_ask_uses_vote_policy_without_creating_store(monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(Path.cwd() / uuid4().hex))
    db = Path(tempfile.gettempdir()) / f"peerhub-{uuid4().hex}" / "core.db"  # #1052: outside the workspace
    result = ask(db, "cx", "Vote", task_class="vote", dry_run=True)
    assert result["timeout_seconds"] == 1800
    assert result["silence_timeout_seconds"] is None
    assert not db.parent.exists()


def test_timeout_receipt_survives_overlay_change(tmp_path, monkeypatch):
    from peerhub.extensions.bridge import Bridge

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": "reply"}))
    scope = {"stream_id": "vote", "request_id": "same", "task_class": "vote", "runtime": runtime}
    workspace = tmp_path / ".peerhub/config"
    workspace.mkdir(parents=True)
    config = workspace / "models.toml"
    config.write_text("[ask_timeouts.vote]\ntotal_seconds = 2000\n", encoding="utf-8")
    first = ask(db, "worker", "Vote", workspace=tmp_path, **scope)
    assert first["timeout_policy"]["total_seconds"] == 2000
    config.write_text("[ask_timeouts.vote]\ntotal_seconds = 900\n", encoding="utf-8")
    replay = ask(db, "worker", "Vote", workspace=tmp_path, **scope)
    assert replay["timeout_policy"] == first["timeout_policy"]
    mark = Bridge._mark_invocation

    def older_writer(self, token, delivery_id, **detail):
        detail.pop("timeout_policy", None)
        return mark(self, token, delivery_id, **detail)

    monkeypatch.setattr(Bridge, "_mark_invocation", older_writer)
    runtime.script_deliver(("started", "older"), ("terminal", {"response": "legacy"}))
    scope.update(stream_id="legacy", request_id="older")
    ask(db, "worker", "Vote", workspace=tmp_path, **scope)
    legacy = ask(db, "worker", "Vote", workspace=tmp_path, **scope)
    assert legacy["timeout_policy"]["silence_mode"] == "unknown"
    assert legacy["timeout_policy"]["total_seconds"] is None


def test_timeout_clocks_and_settlement(tmp_path, monkeypatch):
    from peerhub.core.store import CoreStore
    from peerhub.extensions.adapters import api
    from types import SimpleNamespace

    seconds = 0.0

    class InlineThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()

        def join(self, timeout):
            pass

    monkeypatch.setattr(api, "threading", SimpleNamespace(Thread=InlineThread))
    monkeypatch.setattr(api, "time", SimpleNamespace(monotonic=lambda: seconds))
    for silence, elapsed, expect in [(3, 3, "silence"), (10, 10, "total"), (3, 11, "total"), (None, 10, "total")]:
        seconds = 0

        def socket_timeout(request, *, timeout):
            nonlocal seconds
            assert timeout == min(10, silence or 10)
            seconds += elapsed
            raise TimeoutError()

        monkeypatch.setattr(api, "http_opener", lambda: SimpleNamespace(open=socket_timeout))
        outcome = OaRuntimeTarget(tmp_path, model="gpt-test", timeout_s=10, silence_timeout_s=silence)._call_with_key("Q", "fake")
        assert (outcome.kind, outcome.timeout_kind, outcome.termination_confirmed) == ("timeout", expect, None)

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("timeout", 17, False,
        {"kind": "silence", "error": "silent (background work)", "background_cause": "background work"}))
    result = ask(db, "worker", "Question", stream_id="lane", request_id="one", runtime=runtime)
    assert result["status"] == "uncertain" and result["certainty"] == "STARTED"
    assert result["timeout_event"] == {"kind": "silence", "limit_seconds": 17, "termination_confirmed": False}
    assert result["background_cause"] == "background work"
    assert CoreStore(db).get_offset("worker", "lane").read_through_position == 0
    blocked = ask(db, "worker", "Again", stream_id="lane", request_id="two", runtime=runtime, dry_run=True)
    assert blocked["blocked_by"] == {"record_id": result["requested_record_id"], "delivery_id": result["delivery_id"],
                                     "certainty": "STARTED", "cause": "silent (background work)",
                                     "timeout_event": result["timeout_event"]}
    assert blocked["downstream"]["suggested_stream"] is None


def test_downstream_collision_and_replay(tmp_path, monkeypatch):
    from peerhub.core.models import Stream, StreamState
    from peerhub.core.store import CoreStore
    from peerhub.core.workspace import Workspace
    from peerhub.extensions.ask import DownstreamReservationError
    from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore
    from peerhub.extensions.stream_health import stream_health

    db = tmp_path / "core.db"
    old = "-lane~2"
    runtime = FakeRuntimeTarget().script_deliver(("started", "lost"), ("timeout", 17, True))
    ask(db, "worker", "Question", stream_id=old, request_id="one", runtime=runtime)
    store = CoreStore(db)
    store.create_stream(Stream(stream_id=f"{old}~2", state=StreamState.CLOSED, members=["user", "worker"]))
    child = f"{old}~3"
    candidate = stream_health(db, old)["downstream"]
    assert candidate["suggested_stream"] == child
    bash = shlex.split(candidate["ask_commands"]["git_bash"])
    parsed = build_parser().parse_args(bash[1:])
    assert (parsed.downstream_of, parsed.stream_id) == (old, child)
    assert f"'--downstream-of={old}' '--stream={child}'" in candidate["ask_commands"]["powershell"]
    claims = ClaimStore(db, Workspace(db.parent).generation)
    claim = claims.acquire("worker", old, "live", 60)
    assert stream_health(db, old)["downstream"]["suggested_stream"] is None
    claims.release(claim)
    request = dict(stream_id=child, request_id="two", runtime=runtime, downstream_of=old, fresh=True)
    with pytest.raises(DownstreamReservationError) as collision:
        ask(db, "worker", "New question", **{**request, "stream_id": f"{old}~2"})
    assert collision.value.downstream["suggested_stream"] == child
    append = CoreStore.append_record

    def interrupted(self, **fields):
        raise RuntimeError("stopped between reservation and append")

    with monkeypatch.context() as patch:
        patch.setattr(CoreStore, "append_record", interrupted)
        with pytest.raises(RuntimeError, match="between reservation and append"):
            ask(db, "worker", "New question", **request)
    assert not store.read_records(child)
    with pytest.raises(DownstreamReservationError, match="reserved"):
        ask(db, "worker", "New question", stream_id=child, request_id="two", runtime=runtime, fresh=True)
    assert CoreStore.append_record is append

    def concurrent_predecessor():
        with pytest.raises(ClaimHeldError, match="downstream ask"):
            ask(db, "worker", "Question", stream_id=old, request_id="one", runtime=runtime)

    runtime.script_deliver(("started", "child"), ("call", concurrent_predecessor), ("terminal", {"response": "reply"}))
    result = ask(db, "worker", "New question", **request)
    assert result["status"] == "delivered" and result["downstream"]["from_stream"] == old
    assert stream_health(db, child)["downstream"]["from_stream"] == old
    assert ask(db, "worker", "New question", **request)["response"] == "reply"
    assert stream_health(db, old)["downstream"]["children"] == [child]


def _held_store(tmp_path):
    from peerhub.core.workspace import Workspace
    from peerhub.extensions.bridge_claims import ClaimStore

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "one"), ("terminal", {"response": "reply"}))
    ask(db, "worker", "Question", stream_id="held-lane", request_id="one", runtime=runtime)
    claims = ClaimStore(db, Workspace(db.parent).generation)
    return db, claims, claims.acquire("worker", "held-lane", "live-wrapper", 60), runtime


def _claim_refused(db):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(db)) as conn:
        return [(row[0], row[1], row[2], json.loads(row[3])) for row in conn.execute(
            "SELECT subject_ref,source,state,payload_json FROM observations WHERE kind='claim_refused'")]


def test_claim_held_refusal_records_one_observation(tmp_path):  # R-claim-refused-observation
    from peerhub.extensions.bridge_claims import ClaimHeldError

    db, _claims, token, runtime = _held_store(tmp_path)
    with pytest.raises(ClaimHeldError) as held:
        ask(db, "worker", "Again", stream_id="held-lane", request_id="two", runtime=runtime)
    assert held.value.owner_id == "live-wrapper"
    (subject, source, state, payload), = _claim_refused(db)
    assert (subject, source, state) == ("worker", "session_bridge.ask", "MEASURED")
    assert payload["stream_id"] == "held-lane" and payload["request_id"] == "two"
    assert payload["owner_id"] == "live-wrapper" and payload["claim_generation"] == token.generation
    assert isinstance(payload["lease_expires_at"], float)


def test_claim_refused_observation_failure_keeps_claim_held_error(tmp_path, monkeypatch):  # R-claim-refused-observation
    from peerhub.extensions.bridge_claims import ClaimHeldError
    from peerhub.extensions.observation import ObservationStore

    db, _claims, _token, runtime = _held_store(tmp_path)

    def broken(conn, obs, **_):
        raise OSError("observation store down")

    monkeypatch.setattr(ObservationStore, "append", staticmethod(broken))
    with pytest.raises(ClaimHeldError) as held:
        ask(db, "worker", "Again", stream_id="held-lane", request_id="two", runtime=runtime)
    assert held.value.owner_id == "live-wrapper"
    assert _claim_refused(db) == []


def test_claim_refused_record_has_a_short_busy_budget(tmp_path, monkeypatch):  # R-claim-refused-observation
    """A writer holding the store lock delays the refusal by at most the short busy budget; the record is skipped."""
    import sqlite3
    import time
    from contextlib import closing
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore

    from peerhub.extensions.observation import ObservationStore

    db, claims, token, runtime = _held_store(tmp_path)
    acquire, append = ClaimStore.acquire, ObservationStore.append
    locked: list[float] = []
    appended_while_locked: list[bool] = []
    with closing(sqlite3.connect(db, isolation_level=None)) as locker:
        def acquire_then_lock(self, *args, **kwargs):
            try:
                return acquire(self, *args, **kwargs)
            except ClaimHeldError:
                if not locked:
                    locker.execute("BEGIN IMMEDIATE")  # another writer takes the lock right as the refusal is recorded
                    locked.append(time.monotonic())
                raise

        def spy(conn, obs, **kwargs):
            appended_while_locked.append(locker.in_transaction)
            return append(conn, obs, **kwargs)

        monkeypatch.setattr(ClaimStore, "acquire", acquire_then_lock)
        monkeypatch.setattr(ObservationStore, "append", staticmethod(spy))
        with pytest.raises(ClaimHeldError):
            ask(db, "worker", "Again", stream_id="held-lane", request_id="two", runtime=runtime)
        elapsed = time.monotonic() - locked[0]
        assert appended_while_locked == []  # the busy store refused the write transaction before any append
        locker.execute("ROLLBACK")
        # each lock wait (snapshot, schema, WAL, write tx) is capped; never the 30 s shared busy timeout
        assert elapsed < 4 * ask_module.CLAIM_REFUSED_BUSY_SECONDS + 1.0
        assert _claim_refused(db) == []  # best effort: the busy record is skipped, not queued
        with pytest.raises(ClaimHeldError):  # the lock is gone: the next refusal records (the skip is not permanent)
            ask(db, "worker", "Again", stream_id="held-lane", request_id="three", runtime=runtime)
    assert appended_while_locked == [False]
    (_, _, _, payload), = _claim_refused(db)
    assert (payload["branch"], payload["request_id"]) == ("claim_held", "three")
    with claims.snapshot() as conn:
        row = ClaimStore.read_claim(conn, "worker", "held-lane")
    assert (row["owner_id"], row["generation"]) == ("live-wrapper", token.generation)


def test_downstream_initial_refusal_records_its_own_branch(tmp_path):  # R-claim-refused-observation
    from peerhub.core.models import Stream
    from peerhub.core.store import CoreStore
    from peerhub.core.workspace import Workspace
    from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "one"), ("terminal", {"response": "reply"}))
    ask(db, "worker", "Question", stream_id="old-lane", request_id="one", runtime=runtime)
    CoreStore(db).create_stream(Stream(stream_id="child-lane", members=["user", "worker"]))
    claims = ClaimStore(db, Workspace(db.parent).generation)
    claims.acquire("worker", "child-lane", "child-ask", 60, caller={"downstream_initial_from": "old-lane"})
    for request in ("two", "three"):
        with pytest.raises(ClaimHeldError, match="downstream ask") as refused:
            ask(db, "worker", "Again", stream_id="old-lane", request_id=request, runtime=runtime)
        assert refused.value.owner_id is None
    (_, _, _, payload), = _claim_refused(db)
    assert (payload["branch"], payload["owner_id"], payload["stream_id"]) == ("downstream_initial", None, "old-lane")


@pytest.mark.parametrize("change", ["branch", "stream", "generation_unknown"])
def test_claim_refused_dedup_key_keeps_distinct_refusals(tmp_path, monkeypatch, change):  # R-claim-refused-observation
    from peerhub.extensions.ask import record_claim_refused
    from peerhub.extensions.bridge_claims import ClaimHeldError

    db, claims, token, _ = _held_store(tmp_path)
    exc = ClaimHeldError("held", owner_id="live-wrapper")
    record_claim_refused(db, claims, "worker", "held-lane", "a", exc)
    record_claim_refused(db, claims, "worker", "held-lane", "b", exc)  # identical key: coalesced
    assert [p["request_id"] for *_, p in _claim_refused(db)] == ["a"]
    sid, branch = "held-lane", "claim_held"
    if change == "branch":
        branch = "blocked_uncertain"
    elif change == "stream":
        sid = "other-lane"
    else:
        def unreadable():
            raise OSError("snapshot unavailable")

        monkeypatch.setattr(claims, "snapshot", unreadable)
    record_claim_refused(db, claims, "worker", sid, "c", exc, branch=branch)
    first, second = (p for *_, p in _claim_refused(db))
    assert (first["claim_generation"], second["request_id"], second["stream_id"], second["branch"]) == (
        token.generation, "c", sid, branch)
    if change == "generation_unknown":
        assert second["claim_generation"] is None


def test_repeated_claim_refusals_coalesce_within_the_window(tmp_path, monkeypatch):  # R-claim-refused-observation
    import sqlite3
    from contextlib import closing
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.bridge_claims import ClaimHeldError

    db, claims, token, runtime = _held_store(tmp_path)
    for request in ("two", "three", "four"):  # a retry loop against one holder adds one row
        with pytest.raises(ClaimHeldError):
            ask(db, "worker", "Again", stream_id="held-lane", request_id=request, runtime=runtime)
    (_, _, _, first), = _claim_refused(db)
    assert (first["request_id"], first["branch"], first["claim_generation"]) == ("two", "claim_held", token.generation)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_claims SET expires_at=0")  # the holder's lease ends; another wrapper takes over
    successor = claims.acquire("worker", "held-lane", "next-wrapper", 60)
    with pytest.raises(ClaimHeldError):
        ask(db, "worker", "Again", stream_id="held-lane", request_id="five", runtime=runtime)
    assert [(p["owner_id"], p["claim_generation"]) for *_, p in _claim_refused(db)] == [
        ("live-wrapper", token.generation), ("next-wrapper", successor.generation)]
    monkeypatch.setattr(ask_module, "CLAIM_REFUSED_DEDUP_SECONDS", 0.0)  # the window lapsed: the same holder records again
    with pytest.raises(ClaimHeldError):
        ask(db, "worker", "Again", stream_id="held-lane", request_id="six", runtime=runtime)
    assert [p["request_id"] for *_, p in _claim_refused(db)] == ["two", "five", "six"]


def test_caller_loss_recovery(tmp_path, monkeypatch, capsys):
    import io
    from peerhub.extensions import bridge_ledger

    class ClosedPipe(io.StringIO):
        def write(self, message):
            raise BrokenPipeError("caller closed stdout")

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "done"), ("terminal", {"response": "saved"}))
    monkeypatch.setattr("peerhub.extensions.ask.CliRuntimeTarget", lambda *args, **kwargs: runtime)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)
    command = ["--db", str(db), "ask", "cx", "Question", "--stream", "lane", "--request-id", "same", "--json"]
    with monkeypatch.context() as patch:
        patch.setattr("sys.stdout", ClosedPipe())
        assert main(command) != 0
    assert main(command) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "recovered_terminal" and receipt["response"] == "saved"
    assert runtime.count("deliver") == 1

    def orphan_provider_is_running():
        with monkeypatch.context() as patch:
            patch.setattr(bridge_ledger, "ask_process_state", lambda *_, **_options: "orphan running")
            assert bridge_ledger.reap_dead_asks(db) == 0

    runtime.script_deliver(("started", "lost"), ("call", orphan_provider_is_running), ("timeout", 20, True))
    lost = ask(db, "cx", "Lost", stream_id="lost", request_id="lost", runtime=runtime)
    assert lost["status"] == "uncertain" and lost["response"] is None
    assert lost["downstream"]["suggested_stream"] == "lost~2"


def test_timeout_note_waits_after_many_heartbeats(tmp_path, monkeypatch):
    import sqlite3
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event
    from types import SimpleNamespace

    from peerhub.core import connection
    from peerhub.extensions.bridge import Bridge

    db = tmp_path / "core.db"
    heartbeat_time = 0
    active = False
    output_notes = 0

    def begin_work():
        nonlocal active
        active = True

    def monotonic():
        nonlocal heartbeat_time
        heartbeat_time += int(active)
        return heartbeat_time

    monkeypatch.setattr(connection, "time", SimpleNamespace(monotonic=monotonic))
    note = Bridge._note
    locked = Event()

    def writer():
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            locked.set()
            time.sleep(0.2)

    def contend(self, token, delivery_id, kind, certainty=None, **detail):
        nonlocal output_notes
        if kind == "output":
            output_notes += 1
        if kind != "runtime_timeout":
            return note(self, token, delivery_id, kind, certainty, **detail)
        assert output_notes == 70
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(writer)
            assert locked.wait(5)
            started = time.monotonic()
            note(self, token, delivery_id, kind, certainty, **detail)
            assert time.monotonic() - started >= 0.12
            pending.result()

    monkeypatch.setattr(Bridge, "_note", contend)
    runtime = FakeRuntimeTarget().script_deliver(
        ("started", "exec"), ("call", begin_work), *[("output", "chunk")] * 70, ("timeout", 1800, True))
    result = ask(db, "worker", "Review", stream_id="lane", task_class="review", runtime=runtime)
    assert result["status"] == "uncertain"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='runtime_timeout'").fetchone() == (1,)


def test_timeout_event_text_and_blocked_cause(tmp_path, monkeypatch, capsys):
    import sqlite3
    from contextlib import closing

    from peerhub.extensions.adapters.api import Outcome
    from peerhub.extensions.batch import render_text

    db = tmp_path / "core.db"
    runtime = OaRuntimeTarget(tmp_path, model="gpt-test", timeout_s=19)
    monkeypatch.setattr(runtime, "_call_with_key", lambda *_: Outcome("timeout"))
    monkeypatch.setattr("peerhub.extensions.ask.build_ask_target", lambda *args, **kwargs: runtime)
    argv = ["--db", str(db), "ask", "oa", "Question", "--stream", "lane", "--request-id", "one", "--verbose"]
    assert main(argv) == 1
    line = "Timeout event: total, limit 19s, termination confirmed unknown"
    assert line in capsys.readouterr().err
    with closing(sqlite3.connect(db)) as conn:
        detail = json.loads(conn.execute("SELECT detail FROM bridge_evidence WHERE kind='runtime_timeout'").fetchone()[0])
    assert detail["limit_seconds"] == 19 and "timed out" in detail["error"]
    blocked = ask(db, "oa", "Question", stream_id="lane", request_id="one", runtime=runtime, dry_run=True)
    assert blocked["blocked_by"]["cause"] == detail["error"]
    row = dict(task_id="one", peer="oa", status="BLOCKED", blocked_by=blocked["blocked_by"])
    assert line in render_text(dict(batch_id="batch", max_parallel=1, tasks=[row]))


def test_legacy_timeout_and_missing_policy_are_unknown(tmp_path, monkeypatch):
    from peerhub.extensions.bridge import Bridge

    db = tmp_path / "core.db"
    mark, note = Bridge._mark_invocation, Bridge._note

    def older_mark(self, token, delivery_id, **detail):
        detail.pop("timeout_policy", None)
        return mark(self, token, delivery_id, **detail)

    cases = [
        ("legacy_pair", {"payload": [17, False]}, {"kind": None, "limit_seconds": 17, "termination_confirmed": False}, "runtime_timeout"),
        ("missing_payload", {}, {"kind": None, "limit_seconds": None, "termination_confirmed": None}, "no_terminal"),
        ("truncated_payload", {"payload": [17]}, {"kind": None, "limit_seconds": 17, "termination_confirmed": None}, "runtime_timeout"),
        ("malformed_values", {"payload": ["bad", "no"]}, {"kind": None, "limit_seconds": None, "termination_confirmed": None}, "no"),
        ("malformed_bool_and_int", {"payload": [True, 1]}, {"kind": None, "limit_seconds": None, "termination_confirmed": None}, "runtime_timeout"),
        ("malformed_nonlist", {"payload": "not-a-list"}, {"kind": None, "limit_seconds": None, "termination_confirmed": None}, "runtime_timeout"),
        ("independent_limit", {"payload": [17, "bad"]}, {"kind": None, "limit_seconds": 17, "termination_confirmed": None}, "bad"),
        ("independent_confirm", {"payload": [0, True]}, {"kind": None, "limit_seconds": None, "termination_confirmed": True}, "runtime_timeout"),
        ("named_preferred", {"timeout_kind": "silence", "limit_seconds": 25, "termination_confirmed": True, "payload": [17, False]},
         {"kind": "silence", "limit_seconds": 25, "termination_confirmed": True}, "runtime_timeout"),
    ]
    current_detail: dict[str, object] = {}

    def older_note(self, token, delivery_id, kind, certainty=None, **detail):
        if kind == "runtime_timeout":
            detail = dict(current_detail)
        elif kind == "no_terminal":
            detail.pop("error", None)
        return note(self, token, delivery_id, kind, certainty, **detail)

    monkeypatch.setattr(Bridge, "_mark_invocation", older_mark)
    monkeypatch.setattr(Bridge, "_note", older_note)
    for stream, detail, expected, expected_cause in cases:
        current_detail = detail
        runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("timeout", 17, False))
        scope = dict(stream_id=stream, request_id="one", runtime=runtime)
        first = ask(db, "worker", "Question", **scope)
        replay = ask(db, "worker", "Question", **scope)
        for result in (first, replay):
            assert result["timeout_policy"] == policy.read_timeout_policy(None)
        assert first["timeout_event"] == expected
        assert replay["blocked_by"]["timeout_event"] == expected
        assert replay["blocked_by"]["cause"] == expected_cause


def test_settlement_busy_timeout_is_pinned(tmp_path):
    import sqlite3
    from contextlib import closing

    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.bridge_claims import read_snapshot

    assert policy.STORAGE_ADMISSION_SECONDS == 60
    assert not hasattr(policy, "STORAGE_SETTLEMENT_SECONDS")
    assert ask_module.read_snapshot is read_snapshot

    db = tmp_path / "core.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY)")
    with read_snapshot(db) as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30_000


@pytest.mark.parametrize("write_kind", ["no_terminal", "mark_lost", "release"])
def test_each_settlement_write_survives_writer_lock(tmp_path, monkeypatch, write_kind):
    import sqlite3
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event

    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore

    db = tmp_path / "core.db"
    locked, released = Event(), Event()

    def hold_lock():
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            locked.set()
            time.sleep(0.2)
            conn.commit()
        released.set()

    def run_under_lock(fn, *args, **kwargs):
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(hold_lock)
            assert locked.wait(5)
            started = time.monotonic()
            out = fn(*args, **kwargs)
            assert released.is_set()
            assert time.monotonic() - started >= 0.12
            pending.result()
            return out

    if write_kind == "no_terminal":
        orig_note = Bridge._note

        def wrap_note(self, token, delivery_id, kind, certainty=None, **detail):
            if kind == "no_terminal":
                return run_under_lock(orig_note, self, token, delivery_id, kind, certainty, **detail)
            return orig_note(self, token, delivery_id, kind, certainty, **detail)

        monkeypatch.setattr(Bridge, "_note", wrap_note)
    elif write_kind == "mark_lost":
        orig_lost = Bridge._mark_lost

        def wrap_lost(self, token, reason):
            return run_under_lock(orig_lost, self, token, reason)

        monkeypatch.setattr(Bridge, "_mark_lost", wrap_lost)
    else:
        orig_release = ClaimStore.release

        def wrap_release(self, token):
            return run_under_lock(orig_release, self, token)

        monkeypatch.setattr(ClaimStore, "release", wrap_release)

    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("timeout", 17, False))
    runtime.runtime_kind = "cx"
    result = ask(db, "worker", "Question", stream_id="lane", request_id="one", runtime=runtime)
    assert result["status"] == "uncertain" and result["certainty"] == "STARTED"
    assert released.is_set()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='runtime_timeout'").fetchone() == (1,)
        assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='no_terminal'").fetchone() == (1,)
        claim_row = conn.execute("SELECT expires_at FROM bridge_claims WHERE stream_id='lane' AND peer_id='worker'").fetchone()
        assert claim_row is not None and claim_row[0] <= time.time()
        assert conn.execute("SELECT state FROM bridge_session_history WHERE stream_id='lane' AND peer_id='worker'").fetchone() == ("LOST",)


def test_batch_terminal_recovery_normalizes_registered_adapter_denials(tmp_path):
    from peerhub.core.models import Peer
    from peerhub.core.store import CoreStore
    from peerhub.extensions.ask import read_batch_terminal

    db = tmp_path / "core.db"
    CoreStore(db).register_peer(Peer(peer_id="worker", adapter_ref="ag"))
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {
        "response": "reply", "denied_actions": ["run_command", "run_command", "command with arguments"],
    }))
    first = ask(db, "worker", "Question", stream_id="lane", request_id="one", runtime=runtime)
    assert first["denied_actions"] == ["run_command", "<other>"]
    receipt = read_batch_terminal(db, "worker", "lane", "one", "Question", None, runtime.binding(), runtime.fingerprint())
    assert receipt is not None and receipt["denied_actions"] == first["denied_actions"]
