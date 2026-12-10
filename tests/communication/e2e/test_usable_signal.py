"""Usable-reply signal (0.29.1): profile stats count usable replies without the lead marking every ask."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions.ask import ask
from peerhub.extensions.profile_stats import aggregate_profile, reply_state
from peerhub.extensions.runtime_contract import reply_evidence
from tests.communication.fakes import FakeRuntimeTarget


class ScriptedCodex(FakeRuntimeTarget):
    runtime_kind = "cx"

    def __init__(self):
        super().__init__(fingerprint="adapter:cx:v1", binding="cx.standard/gpt-6-luna/low")

    def session_binding(self):
        return {"profile": "cx.standard", "model": "gpt-6-luna", "effort": "low", "writable": False}


def test_reply_state_reads_the_stored_terminal_result() -> None:
    assert reply_state(None, None, live=True) == "open"  # still running: its claim lease is live
    assert reply_state(None, None) == "failed"  # ended without a result (timeout, refusal, lost process)
    result = {"response": "ok", "error": None}
    assert reply_state("2026-11-30T00:00:00Z", json.dumps(result)) == "failed"
    for lost in (False, True):
        proof = reply_evidence(terminal=True, answer_loss=lost)
        assert reply_state("2026-11-30T00:00:00Z", json.dumps({**result, **proof})) == ("failed" if lost else "usable")
    assert reply_state("2026-11-30T00:00:00Z", json.dumps({"response": "  \n", "error": None})) == "failed"
    assert reply_state("2026-11-30T00:00:00Z", json.dumps({"response": "partial", "error": {"code": "timeout"}})) == "failed"
    assert reply_state("2026-11-30T00:00:00Z", None) == "failed"  # terminal without a stored result
    assert reply_state("2026-11-30T00:00:00Z", "not json") == "failed"
    assert reply_state("2026-11-30T00:00:00Z", json.dumps({"response": "ok", "error": {}})) == "failed"  # any error object


def test_aggregate_counts_usable_replies_and_marks_override_them() -> None:
    rows = [
        {"reply": "usable", "outcome": "unknown", "pool_delta_pp": 2},
        {"reply": "usable", "outcome": "rejected", "pool_delta_pp": 2},  # the lead's mark wins over the signal
        {"reply": "usable", "outcome": "accepted", "pool_delta_pp": 2},
        {"reply": "failed", "outcome": "unknown", "pool_delta_pp": 2},
        {"reply": "open", "outcome": "unknown", "pool_delta_pp": None},
    ]
    result = aggregate_profile(rows)
    assert result["replies"] == {"usable": 2, "failed": 2, "open": 1, "refused": 0, "unverified": 0}
    assert result["usable_pct"] == 50  # 2 usable of 4 finished asks; the open ask is not counted
    assert result["pool_pct_per_usable_answer"] == 4  # 8 pp over 2 usable answers
    assert result["outcomes"] == {"unknown": 3, "accepted": 1, "rejected": 1, "retried": 0}  # the marks themselves
    assert aggregate_profile([])["usable_pct"] is None
    assert aggregate_profile(rows[-1:])["usable_pct"] is None and aggregate_profile(rows[-1:])["pool_pct_per_usable_answer"] is None


def test_profile_stats_reports_usable_and_failed_replies_end_to_end(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    db = tmp_path / "core.db"
    usable = ask(db, "cx", "first", runtime=ScriptedCodex().script_deliver(("started", "a"), ("terminal", {"response": "ok"})))
    empty = ScriptedCodex().script_deliver(("started", "b"), ("terminal", {"response": "", "empty_response": True}))
    ask(db, "cx", "second", stream_id="other", runtime=empty)
    rejected = ask(db, "cx", "third", stream_id="third", runtime=ScriptedCodex().script_deliver(
        ("started", "c"), ("terminal", {"response": "fine-looking"})))
    assert main(["--db", str(db), "outcome", rejected["requested_record_id"], "rejected"]) == 0
    capsys.readouterr()
    assert main(["--db", str(db), "profile", "stats", "--json"]) == 0
    row = next(r for r in json.loads(capsys.readouterr().out)["profiles"] if r["profile"] == "cx.standard")
    assert row["n"] == 3 and row["replies"] == {"usable": 1, "failed": 2, "open": 0, "refused": 0, "unverified": 0}
    assert row["usable_pct"] == pytest.approx(100 / 3)
    assert usable["response"] == "ok"
    assert main(["--db", str(db), "profile", "stats"]) == 0
    text = capsys.readouterr().out
    header = text.splitlines()[0].split()
    assert "OK%" in header and "33%" in next(line for line in text.splitlines() if line.startswith("cx.standard")).split()
    assert "OK% = finished asks with a usable reply" in text


def test_profile_stats_separates_legacy_unverified_replies(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    db = tmp_path / "core.db"
    ask(db, "cx", "usable", runtime=ScriptedCodex().script_deliver(("started", "u"), ("terminal", {"response": "ok"})))
    ask(db, "cx", "failed", stream_id="failed", runtime=ScriptedCodex().script_deliver(
        ("started", "f"), ("terminal", {"response": "", "empty_response": True})))
    legacy = ask(db, "cx", "legacy", stream_id="legacy", runtime=ScriptedCodex().script_deliver(
        ("started", "l"), ("terminal", {"response": "looks fine"})))
    with sqlite3.connect(db) as conn:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='bridge_deliveries'").fetchall():
            conn.execute(f' DROP TRIGGER "{name}"')
        delivery_id = conn.execute("SELECT delivery_id FROM bridge_deliveries WHERE record_id=? ORDER BY attempt DESC LIMIT 1",
                                   (legacy["requested_record_id"],)).fetchone()[0]
        conn.execute("UPDATE bridge_deliveries SET response_record_id=NULL, result_json=? WHERE delivery_id=?",
                     (json.dumps({"response": "looks fine", "error": None}), delivery_id))
        conn.commit()
    assert main(["--db", str(db), "profile", "stats", "--json"]) == 0
    row = next(r for r in json.loads(capsys.readouterr().out)["profiles"] if r["profile"] == "cx.standard")
    assert row["replies"] == {"usable": 1, "failed": 1, "open": 0, "refused": 0, "unverified": 1}
    assert row["usable_pct"] == pytest.approx(100 / 3)
    assert main(["--db", str(db), "profile", "stats"]) == 0
    text = capsys.readouterr().out
    header, line = text.splitlines()[:2]
    cells = dict(zip(header.split(), line.split()))
    assert cells["FAIL"] == "0" and cells["UNV"] == "0"
    assert "OK% denominator: usable + failed + unverified" in text


@pytest.mark.parametrize("changed", ["missing", "body"])
def test_profile_counts_only_the_exact_materialized_reply(tmp_path: Path, changed: str) -> None:
    from peerhub.extensions.profile_stats import ask_measurements

    db = tmp_path / "core.db"
    result = ask(db, "cx", "first", runtime=ScriptedCodex())
    did, rid = result["delivery_id"], result["response_record_id"]
    assert next(iter(ask_measurements(str(db))))["reply"] == "usable"
    with closing(sqlite3.connect(db)) as conn, conn:
        if changed == "missing":
            conn.execute("UPDATE bridge_deliveries SET response_record_id=NULL WHERE delivery_id=?", (did,))
        else:
            # Simulate a damaged copy of an otherwise immutable response.
            conn.execute("DROP TRIGGER records_immutable_update")
            conn.execute("UPDATE records SET body_json=? WHERE record_id=?", (json.dumps("other reply"), rid))
        conn.commit()
        measured = next(iter(ask_measurements(str(db))))
        assert (measured["reply"], measured["cause"]) == ("failed", "incomplete")
        if changed == "missing":
            conn.execute("UPDATE bridge_deliveries SET response_record_id=? WHERE delivery_id=?", (rid, did))
        else:
            conn.execute("UPDATE records SET body_json=? WHERE record_id=?", (json.dumps(result["response"]), rid))
    assert next(iter(ask_measurements(str(db))))["reply"] == "usable"


def test_interrupted_materialization_delays_usable_count(tmp_path: Path, monkeypatch) -> None:
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.profile_stats import ask_measurements

    class Interrupted(BaseException):
        pass

    def crash(self, point):
        if point == "bridge.after_terminal_evidence_before_response_append":
            raise Interrupted

    db = tmp_path / "core.db"
    with monkeypatch.context() as interruption:
        interruption.setattr(Bridge, "_fire", crash)
        with pytest.raises(Interrupted):
            ask(db, "cx", "first", request_id="interrupted", runtime=ScriptedCodex())
    measurement = next(iter(ask_measurements(str(db))))
    assert (measurement["reply"], measurement["cause"]) == ("failed", "incomplete")
    runtime = ScriptedCodex()
    replay = ask(db, "cx", "first", request_id="interrupted", runtime=runtime)
    assert replay["response"] == "ok" and not runtime.count("deliver")
    assert next(iter(ask_measurements(str(db))))["reply"] == "usable"


def test_mark_hint_asks_only_for_rejections_and_retries(capsys) -> None:
    from peerhub.cli.profile_stats import outcome_command, render_ask_receipt

    assert outcome_command("ask-id") == "peerhub outcome ask-id <rejected|retried>"
    assert render_ask_receipt("ask-id", None, {}).endswith("| mark if unusable: peerhub outcome ask-id <rejected|retried>")
    with pytest.raises(SystemExit):
        main(["outcome", "--help"])
    assert "accepted" in capsys.readouterr().out  # an explicit accept is still recorded


def test_consultation_form_defaults_to_the_review_class(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    monkeypatch.chdir(tmp_path)
    prompt = tmp_path / "packet.md"
    prompt.write_text("READ-ONLY.\n", encoding="utf-8")
    db = tmp_path / "store" / "core.db"
    base = ["--db", str(db), "batch", "run", "--prompt-file", str(prompt), "--to", "cx", "--max-parallel", "1",
            "--dry-run", "--json"]
    assert main([*base, "--batch-id", "b1"]) == 0
    assert [row.get("class") for row in json.loads(capsys.readouterr().out)["tasks"]] == ["review"]
    assert main([*base, "--batch-id", "b2", "--class", "vote"]) == 0
    assert [row.get("class") for row in json.loads(capsys.readouterr().out)["tasks"]] == ["vote"]


def test_an_unfinished_delivery_is_open_only_while_its_claim_lease_is_live(tmp_path: Path, monkeypatch) -> None:
    import sqlite3
    import time

    from peerhub.extensions.profile_stats import ask_measurements

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    db = tmp_path / "core.db"
    ask(db, "cx", "q", runtime=ScriptedCodex().script_deliver(("started", "a"), ("terminal", {"response": "ok"})))
    with sqlite3.connect(db) as conn:  # turn the finished delivery back into one without a result (test-only: lift the guard)
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='bridge_deliveries'").fetchall():
            conn.execute(f'DROP TRIGGER "{name}"')
        stream, peer, generation = conn.execute(
            "UPDATE bridge_deliveries SET terminal_at=NULL, result_json=NULL RETURNING stream_id, peer_id, claim_generation").fetchone()

    def state(expires_at: float, claim_generation: int) -> str:
        with sqlite3.connect(db) as conn:
            conn.execute("DELETE FROM bridge_claims WHERE stream_id=? AND peer_id=?", (stream, peer))
            conn.execute("INSERT INTO bridge_claims(stream_id,peer_id,owner_id,generation,expires_at,lease_sec,workspace_generation)"
                         " VALUES (?,?,?,?,?,?,?)", (stream, peer, "owner", claim_generation, expires_at, 60.0, "w"))
        return next(iter(ask_measurements(str(db))))["reply"]

    assert state(time.time() + 600, generation) == "open"
    assert state(time.time() - 600, generation) == "failed"  # the lease expired: the ask ended without a result
    assert state(time.time() + 600, generation + 1) == "failed"  # a later claim is not this delivery's
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE bridge_claims")
        conn.execute("CREATE TABLE bridge_claims (stream_id TEXT, peer_id TEXT)")  # a legacy shape without lease columns
    assert next(iter(ask_measurements(str(db))))["reply"] == "failed"
