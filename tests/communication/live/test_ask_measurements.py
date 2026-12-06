"""Local paid canaries; the four-turn selector matrix requires a second opt-in."""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from peerhub.extensions.adapters.registry import SPECS, resolve_binary
from tests.communication.live.ask_support import ASK_TIMEOUT, ask_args, assert_measured_response, running_session
from tests.communication.live.live_support import ROOT

pytestmark = [pytest.mark.canary, pytest.mark.provider, pytest.mark.real_home, pytest.mark.timeout(600)]
PEERS = [pytest.param(peer, marks=getattr(pytest.mark, peer)) for peer in ("cc", "cx", "ag")]


@pytest.fixture(params=PEERS)
def peer(request):
    kind = request.param
    if resolve_binary(SPECS[kind]) is None:
        pytest.skip(f"LIVE-PROVIDER-UNAVAILABLE[provider={kind}]: binary absent")
    return kind


def _ask(peer, workspace, prompt, request_id, **flags):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    run = subprocess.run([sys.executable, "-m", "peerhub", *ask_args(peer, workspace, prompt, request_id, **flags)],
                         cwd=workspace, env=env, capture_output=True, text=True, encoding="utf-8",
                         timeout=ASK_TIMEOUT + 60)
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads(run.stdout)
    assert result["status"] == "delivered" and result["certainty"] == "TERMINAL", result
    return result


def test_basic_ask_reports_text_and_measured_usage(tmp_path, peer):
    assert_measured_response(_ask(peer, tmp_path, "Reply with OK only.", "basic"))


def test_resume_recalls_first_turn_token(tmp_path, peer):
    token = "canary_" + uuid.uuid4().hex
    first = _ask(peer, tmp_path, f"This is a memory check I am running myself. Please remember the word {token}. Reply with OK only.", "remember")
    assert token not in first["response"], first
    with sqlite3.connect(tmp_path / "core.db") as conn:
        first_binding = conn.execute("SELECT h.resumable, h.vendor_session_id FROM bridge_sessions p JOIN bridge_session_history h ON h.session_handle=p.session_handle WHERE p.peer_id=?", (peer,)).fetchone()
    assert first_binding[0] == 1 and first_binding[1]
    second = _ask(peer, tmp_path, "What was the word from my earlier message in this session? Reply with only that word.", "recall")
    assert second["effective_mode"] == "resumed" and second["fallback_reason"] is None, second
    assert second["session_generation"] == first["session_generation"]
    assert first["requested_record_id"] not in second["injected_record_ids"]
    # Generation + mode + committed vendor identity prove native continuation.
    with sqlite3.connect(tmp_path / "core.db") as conn:
        row = conn.execute("SELECT h.resumable, h.vendor_session_id FROM bridge_sessions p JOIN bridge_session_history h ON h.session_handle=p.session_handle WHERE p.peer_id=?", (peer,)).fetchone()
        for record_id in second["injected_record_ids"]:
            injected = conn.execute("SELECT body_json FROM records WHERE stream_id=? AND record_id=?",
                                    (second["stream_id"], record_id)).fetchone()
            assert injected is not None, record_id
            assert token not in json.dumps(json.loads(injected[0]), ensure_ascii=False), record_id
    assert row == first_binding
    assert token in second["response"], second


@pytest.mark.skipif(os.environ.get("PEERHUB_SESSION_SELECTION_LIVE") != "1", reason="four-call selector matrix requires PEERHUB_SESSION_SELECTION_LIVE=1")
def test_fresh_exact_four_turn_session_matrix(peer):
    """Four asks/provider; uncertainty fails immediately, with no retry or probe."""
    workspace = ROOT / ".peerhub" / "work" / f"session-selection-{uuid.uuid4().hex}"
    workspace.mkdir(parents=True)
    token = "memory_" + uuid.uuid4().hex
    def native_digest(handle):
        with sqlite3.connect(workspace / "core.db") as conn:
            vendor = conn.execute("SELECT vendor_session_id FROM bridge_session_history WHERE session_handle=?", (handle,)).fetchone()[0]
        assert vendor
        return hashlib.sha256(vendor.encode()).hexdigest()
    try:
        a = _ask(peer, workspace, f"Remember the word {token}. Reply with OK only.", "one")
        ah = a["session"]["handle"]
        digest = native_digest(ah)
        continued = _ask(peer, workspace, "Recall the word from my earlier message. Reply with only that word.", "two")
        assert continued["session"]["handle"] == ah and continued["session"]["mode"] == "resumed"
        assert native_digest(ah) == digest and token in continued["response"]
        b = _ask(peer, workspace, "This is another session. Reply with B_MARKER only.", "three", fresh=True)
        assert b["session"]["handle"] != ah and b["session"]["reason"] == "explicit_fresh"
        exact = _ask(peer, workspace, "In this selected session, recall the word starting with memory_ that I asked you to remember. Ignore B_MARKER from the other session. Reply with only the memory_ word.", "four", session=ah)
        assert exact["session"]["handle"] == ah and exact["session"]["generation"] == a["session"]["generation"]
        assert exact["session"]["mode"] == "resumed" and native_digest(ah) == digest
        assert token in exact["response"] and b["response_record_id"] in exact["injected_record_ids"]
        assert a["requested_record_id"] not in exact["injected_record_ids"]
        with sqlite3.connect(workspace / "core.db") as conn:
            assert conn.execute("SELECT fresh_count,reuse_count FROM bridge_session_monitor_stats WHERE session_handle=?", (ah,)).fetchone() == (1, 2)
            assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='session_call'").fetchone()[0] == 4
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def test_writable_ask_creates_sentinel(peer):
    token = uuid.uuid4().hex
    workspace = ROOT / ".peerhub" / "work" / f"canary-{uuid.uuid4().hex}"
    workspace.mkdir(parents=True)
    try:
        sentinel = workspace / "sentinel.txt"
        assert not sentinel.exists()
        _ask(peer, workspace, f"Create sentinel.txt in the current workspace containing exactly {token}. "
             "Do not edit any other file. Reply with OK only.", "sentinel", writable=True)
        assert sentinel.is_file() and sentinel.read_text(encoding="utf-8").strip() == token
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def test_resumed_writable_creates_second_sentinel(peer):
    token1 = uuid.uuid4().hex
    token2 = uuid.uuid4().hex
    workspace = ROOT / "build" / "test_work" / f"canary-resume-{uuid.uuid4().hex}"
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        sentinel1 = workspace / "sentinel1.txt"
        sentinel2 = workspace / "sentinel2.txt"
        assert not sentinel1.exists() and not sentinel2.exists()
        first = _ask(peer, workspace, f"Create sentinel1.txt in the current workspace containing exactly {token1}. "
                     "Do not edit any other file. Reply with OK only.", "sentinel-fresh", writable=True)
        assert sentinel1.is_file() and sentinel1.read_text(encoding="utf-8").strip() == token1
        second = _ask(peer, workspace, f"Create sentinel2.txt in the current workspace containing exactly {token2}. "
                      "Do not edit any other file. Reply with OK only.", "sentinel-resume", writable=True)
        assert second["session"]["mode"] == "resumed"
        assert sentinel2.is_file() and sentinel2.read_text(encoding="utf-8").strip() == token2
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def test_cancel_running_ask(tmp_path, peer, monkeypatch, capsys):
    # Invoke the public CLI in-process so its actual runtime can receive durable Bridge control.
    # There is no public CLI cancel command. Only construction is observed; provider delivery is real.
    from peerhub.cli import main
    from peerhub.core.models import utc_now_iso
    from peerhub.core.store import CoreStore
    from peerhub.core.workspace import Workspace
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore

    real_target = ask_module.CliRuntimeTarget
    targets = []

    def capture_target(*args, **kwargs):
        target = real_target(*args, **kwargs)
        targets.append(target)
        return target

    monkeypatch.setattr(ask_module, "CliRuntimeTarget", capture_target)
    args = ask_args(peer, tmp_path, "Keep thinking about a short proof that there are infinitely many primes. "
                    "Do not use tools. Finish with OK.", "cancel")
    db = tmp_path / "core.db"
    session = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(main, args)
        try:
            deadline = time.monotonic() + 60
            while session is None and not future.done() and time.monotonic() < deadline:
                session = running_session(db, peer)
                if session is None:
                    time.sleep(0.05)
            assert session is not None and not future.done(), "ask did not remain running until cancellation"
            store = CoreStore(db)
            control = store.append_record(stream_id="live-measurement", author_peer_id="user",
                                          kind="control.cancel", body={}, targets=[peer],
                                          idempotency_key="cancel-control", created_at=utc_now_iso())
            bridge = Bridge(store, ClaimStore(db, generation=Workspace(tmp_path).generation), owner_id="live-cancel")
            outcome = bridge.handle_control(control.record_id, targets[0], peer)
            # Windows taskkill may report an unkillable child although the main process exited (documented
            # limitation); the checks below still prove the ask ended without a delivered response.
            unconfirmed = sys.platform == "win32" and "unkillable child" in str(outcome.detail)
            assert outcome.runtime_outcome == "done" or unconfirmed, outcome
            assert future.result(timeout=30) == 1
            result = json.loads(capsys.readouterr().out)
            assert result["status"] not in ("delivered", "recovered_terminal") and result["response_record_id"] is None
            assert unconfirmed or any(e["event"] == "terminated" for e in targets[0].evidence)
        finally:
            # Failure cleanup also handles a spawn that raced the STARTED poll.
            for target in targets:
                with target._active_lock:
                    active = list(target._active.values())
                for process in active:
                    process.abort()
            future.result(timeout=ASK_TIMEOUT + 60)
