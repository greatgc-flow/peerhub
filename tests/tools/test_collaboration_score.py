import io
import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.core.migrations import _BASELINE
from peerhub.extensions.ask_budgets import install_ask_metrics
from peerhub.extensions.bridge_registry import DDL as SESSION_DDL
from peerhub.extensions.bridge_schema import _DDL


START = "2026-12-01T00:00:00Z"
CUTOFF = "2026-12-02T00:00:00Z"
MERGE = int(datetime(2026, 12, 1, 1, tzinfo=timezone.utc).timestamp())


@pytest.fixture
def snapshot():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_BASELINE)
    for stmt in _DDL + list(SESSION_DDL):
        conn.execute(stmt)
    conn.execute("ALTER TABLE bridge_deliveries ADD COLUMN session_handle TEXT")
    conn.execute("ALTER TABLE bridge_deliveries ADD COLUMN session_snapshot_json TEXT")
    install_ask_metrics(conn)
    yield conn
    conn.close()


def prompt(conn, prompt_id, stream, epoch="one", *, when=START):
    metadata = dict(binding="cx", runtime_kind="cx", workspace_generation=epoch, task_class="implement")
    conn.execute(
        "INSERT INTO records(record_id,stream_id,position,author_peer_id,kind,metadata_json,idempotency_key,"
        "payload_digest,created_at,appended_at) VALUES (?,?,(SELECT count(*)+1 FROM records WHERE stream_id=?),"
        "'lead','prompt',?,?, '',?,?)", (prompt_id, stream, stream, json.dumps(metadata), f"ask:{prompt_id}", when, when))


def delivery(conn, prompt_id, *, complete=False, counts=None, session="lead-session", attempt=1):
    stream, position, raw = conn.execute("SELECT stream_id,position,metadata_json FROM records WHERE record_id=?",
                                         (prompt_id,)).fetchone()
    epoch = json.loads(raw)["workspace_generation"]
    did = f"d-{prompt_id}-{attempt}"
    handle = f"h-{prompt_id}-{attempt}"
    response_id = f"r-{prompt_id}-{attempt}" if complete else None
    proof = reply_evidence(terminal=True, answer_loss=False)
    result = {"response": "done", **proof} if complete else {"status": "failed"}
    conn.execute(
        "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
        "claim_generation,session_generation,session_handle) "
        "VALUES (?,(SELECT count(*)+1 FROM bridge_deliveries),?,'cx',?,?,?,'NOT_STARTED',?,1,?)",
        (did, stream, prompt_id, position, attempt, attempt, handle))
    conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id=?", (did,))
    if complete:
        conn.execute(
            "INSERT INTO records(record_id,stream_id,position,author_peer_id,kind,body_json,reply_to,metadata_json,"
            "idempotency_key,payload_digest,created_at,appended_at) VALUES "
            "(?,?,(SELECT count(*)+1 FROM records WHERE stream_id=?),'cx','response','\"done\"',?,?,'reply','',?,?)",
            (response_id, stream, stream, prompt_id, json.dumps(dict(delivery_id=did, execution_id=None, **proof)),
             START, START))
    conn.execute("UPDATE bridge_deliveries SET certainty='TERMINAL',response_record_id=?,result_json=?,acked=? "
                 "WHERE delivery_id=?", (response_id, json.dumps(result), int(complete), did))
    evidence = [
        ("about_to_invoke", "NOT_STARTED", {"caller": {"v": 1, "session": session}}),
        ("started", "STARTED", {}),
    ]
    if counts is not None:
        conn.execute(
            "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
            "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,workspace_generation,created_at) "
            "VALUES (?,?,'cx','cx','external',1,'adapter:cx:v1','cx',1,'ACTIVE',?, ?,?)",
            (handle, stream, MERGE, epoch, MERGE))
        evidence.append(("session_telemetry", "TERMINAL",
                         dict(handle=handle, generation=1, provider_kind="cx", observed_at=MERGE,
                              usage=dict(scope="delivery", coverage={"state": "MEASURED"},
                                         normalized=dict(zip(("provider_input_tokens", "output_tokens"), counts))))))
    conn.executemany("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES (?,?,'cx',?,?,?)",
                     [(did, stream, kind, certainty, json.dumps(detail)) for kind, certainty, detail in evidence])


def transcript(*results):
    for n, result in enumerate(results):
        command = "peerhub ask cx" if n % 2 == 0 else '& peerhub --db "frozen store.db" ask cx'
        shell = "Bash" if n % 2 == 0 else "PowerShell"
        for block in ({"type": "tool_use", "id": str(n), "name": shell, "input": {"command": command}},
                      {"type": "tool_result", "tool_use_id": str(n), "content": result}):
            yield json.dumps({"sessionId": "lead-session", "message": {"content": [block]}})


def score(conn, monkeypatch, capsys, *, commits=(), lines=()):
    from tools import collaboration_score

    conn.commit()
    monkeypatch.setattr(collaboration_score, "open_ask_snapshot", lambda _: conn)
    monkeypatch.setattr(collaboration_score, "first_parent_history", lambda *_: ("a" * 40, iter(commits)))
    monkeypatch.setattr(Path, "open", lambda *_args, **_kwargs: io.StringIO("\n".join(lines)))
    args = ["--db", "snapshot.db", "--cutoff", CUTOFF, "--revision", "a" * 40]
    if lines:
        args += ["--generation", "one", "--transcript", "lead.jsonl"]
    assert collaboration_score.main(args) == 0
    return json.loads(capsys.readouterr().out)


def test_latest_mark_wins(snapshot, monkeypatch, capsys):
    prompt(snapshot, "p1", "lead")
    snapshot.executemany("INSERT INTO bridge_ask_outcomes(record_id,outcome,marked_at) VALUES ('p1',?,?)",
                         [("accepted", START), ("rejected", START)])
    result = score(snapshot, monkeypatch, capsys)
    assert (result["accepted"], result["rejected"], result["per_acceptance"]) == (0, 1, None)


def test_stream_issue_merge_join(snapshot, monkeypatch, capsys):
    prompt(snapshot, "p1", "task:552")
    result = score(snapshot, monkeypatch, capsys, commits=[(MERGE, "fix (#552) (#668)")])
    assert (result["streams"][0]["brief_to_merge_s"], result["matched"]) == (3600, 1)


def test_unmarked_fallback(snapshot, monkeypatch, capsys):
    for prompt_id in ("p1", "p2"):
        prompt(snapshot, prompt_id, "lead")
        delivery(snapshot, prompt_id, complete=prompt_id == "p1")
    lines = list(transcript("ASK-RESULT ask=p1".ljust(30), "ASK-RESULT ask=p2".ljust(48) + "é"))
    result = score(snapshot, monkeypatch, capsys, lines=lines + lines)
    assert result["joined"] == 2
    assert result["verified_replies"] == 1
    assert result["calls_per_dispatch"] == 1
    assert result["bytes_per_dispatch"] == 40
    assert result["calls_per_verified_reply"] == 2
    assert result["bytes_per_verified_reply"] == 80
    assert result["bytes_per_accepted"] is None


def test_transcript_join_ambiguous(snapshot, monkeypatch, capsys):
    for prompt_id in ("p1", "p2"):
        prompt(snapshot, prompt_id, "lead")
        delivery(snapshot, prompt_id)
    result = score(snapshot, monkeypatch, capsys, lines=list(transcript("ASK-RESULT ask=p1\nASK-RESULT ask=p2")))
    assert (result["joined"], result["join_excluded"], result["attributed_bytes"]) == (0, {"ambiguous_join": 1}, 0)


def test_merged_stream_complete_cohort(snapshot, monkeypatch, capsys):
    for n, counts in enumerate([(60, 15), (40, 5)], 1):
        prompt(snapshot, f"p{n}", f"task:{n}")
        delivery(snapshot, f"p{n}", counts=counts)
    snapshot.execute("""UPDATE bridge_deliveries SET session_snapshot_json=
                     CASE WHEN seq=1 THEN '{"mode":"fresh"}' ELSE '{"mode":"resumed"}' END""")
    result = score(snapshot, monkeypatch, capsys, commits=[(MERGE, "fix (#1)"), (MERGE, "fix (#2)")])
    assert result["deliveries_per_merged_stream"] == 1
    assert result["peer_input_per_merged_stream"] == 50
    assert result["peer_output_per_merged_stream"] == 10
    assert result["meter_coverage"] == {"covered": 2, "total": 2}
    assert result["fresh_resume_observations"][0]["modes"] == {
        "fresh": {"deliveries": 1, "input": 60, "output": 15},
        "resumed": {"deliveries": 1, "input": 40, "output": 5},
    }


def test_merge_restore_boundary(snapshot, monkeypatch, capsys):
    for n, epoch in enumerate(["one", "two"], 1):
        prompt(snapshot, f"p{n}", "task:3", epoch)
        delivery(snapshot, f"p{n}")
    result = score(snapshot, monkeypatch, capsys, commits=[(MERGE, "fix (#3)")])
    assert (result["excluded_restore"], result["merged_streams"], result["meter_coverage"]["covered"]) == (1, 0, 0)


def test_partial_meter_counts_failed_and_repeated_attempts(snapshot, monkeypatch, capsys):
    prompt(snapshot, "p1", "task:1")
    delivery(snapshot, "p1", counts=(60, 15))
    delivery(snapshot, "p1", attempt=2)
    result = score(snapshot, monkeypatch, capsys, commits=[(MERGE, "fix (#1)")])
    assert result["deliveries_per_merged_stream"] == 2
    assert result["covered_input"] == 60
    assert result["peer_input_per_merged_stream"] is result["peer_output_per_merged_stream"] is None
    assert result["meter_coverage"] == {"covered": 1, "total": 2}


def test_owner_and_generation_gate_attribution(snapshot, monkeypatch, capsys):
    prompt(snapshot, "p1", "lead")
    delivery(snapshot, "p1", session="other-session")
    prompt(snapshot, "p2", "lead", epoch="two")
    delivery(snapshot, "p2")
    result = score(snapshot, monkeypatch, capsys, lines=list(transcript("ASK-RESULT ask=p1", "ASK-RESULT ask=p2")))
    assert result["attributed_bytes"] == result["joined"] == 0
    assert result["join_excluded"] == {"no_owned_start": 1, "unknown_prompt_or_generation": 1}


def test_merge_exclusions_and_post_merge_delivery(snapshot, monkeypatch, capsys):
    for n in range(1, 6):
        prompt(snapshot, f"p{n}", f"task:{n}")
    prompt(snapshot, "followup", "task:1", when="2026-12-01T02:00:00Z")
    delivery(snapshot, "followup")
    prompt(snapshot, "future", "task:1", when="2026-12-03T00:00:00Z")
    delivery(snapshot, "future")
    result = score(snapshot, monkeypatch, capsys, commits=[
        (MERGE, "(#1) (#1) (#2)"), (MERGE + 1, "(#2)"), (MERGE - 3601, "(#3)"),
        (MERGE + 86400, "(#4)"), (MERGE, "(#55)"),
    ])
    assert result["merged_streams"] == 1
    assert result["excluded_multiple_matches"] == result["excluded_predated"] == 1
    assert result["excluded_no_match"] == 2
    assert result["streams"][0]["post_merge_deliveries"] == 1
    assert result["meter_coverage"] == {"covered": 0, "total": 1}


def test_reads_frozen_snapshot(snapshot, tmp_path, capsys):
    from tools import collaboration_score

    prompt(snapshot, "p1", "lead")
    snapshot.commit()
    db = tmp_path / "frozen.db"
    with sqlite3.connect(db) as target:
        snapshot.backup(target)
    target.close()
    before = db.read_bytes()
    repo = Path(__file__).resolve().parents[2]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    assert collaboration_score.main(
        ["--db", str(db), "--cutoff", CUTOFF, "--repo", str(repo), "--revision", revision]
    ) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["unmarked"] == 1
    assert result["revision"] == revision
    assert db.read_bytes() == before
    assert list(tmp_path.iterdir()) == [db]
