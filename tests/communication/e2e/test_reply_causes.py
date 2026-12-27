"""Failure causes and their fixes (0.29.2 second part): R-reply-cause, R-quota-refusal-gate, R-ask-blocked-no-append."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.extensions.ask import ask
from peerhub.extensions.profile_stats import FAILED_CAUSES, REFUSED_CAUSES, aggregate_profile, reply_cause
from peerhub.extensions.runtime_contract import reply_evidence
from peerhub.extensions.quota_refusal import (QuotaBlockedError, REFUSAL_SOURCE, covering_pool, record_refusal,
                                              refuse_blocked_pool, reset_in_seconds)
from tests.communication.fakes import FakeRuntimeTarget

DONE = "2026-11-30T00:00:00Z"


def _row(**facts: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(terminal_at=None, result=None, live=0, stream_live=0, delivery_id="d1", certainty="STARTED",
                               terminal=None, ev_refusal_detected=None, ev_prespawn_failure=None, ev_request_superseded=None,
                               ev_runtime_error=None, ev_runtime_timeout=None, ev_processes_dead=None)
    row.update(facts)
    return row


def _error(text: str) -> str:
    return json.dumps({"error": text})


CASES = [  # (evidence, expected state and cause): one per class of the 2026-11-30 MECE count
    (_row(terminal_at=DONE, certainty="TERMINAL", materialized_reply="complete",
          result=json.dumps({"response": "ok", **reply_evidence(terminal=True, answer_loss=False)})), ("usable", None)),
    (_row(terminal_at=DONE, certainty="TERMINAL", materialized_reply="incomplete",
          result=json.dumps({"response": "ok", **reply_evidence(terminal=True, answer_loss=False)})), ("failed", "incomplete")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "ok"})), ("failed", "unverified")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "cut", **reply_evidence(terminal=True, answer_loss=True)})),
     ("failed", "incomplete")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "", **reply_evidence(terminal=True, answer_loss=True)})),
     ("failed", "incomplete")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "", **reply_evidence(terminal=True, answer_loss=False)})),
     ("failed", "empty")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "", "error": {"code": "e"}})), ("failed", "error")),
    *[(_row(live=live, result=json.dumps({"reason": reason, "error": {"code": reason}})), ("failed", "incomplete"))
      for reason in ("truncated", "incomplete") for live in (0, 1)],
    # #1226: an ag turn a provider limit ended after tool steps
    (_row(result=json.dumps({"reason": "incomplete", "refusal_reason": "usage_limit", "error": {"code": "incomplete"}})),
     ("failed", "quota")),
    (_row(live=1), ("open", None)),
    (_row(delivery_id=None, stream_live=1), ("open", None)),  # appended, its claim still about to create the delivery
    (_row(delivery_id=None), ("refused", "no_delivery")),  # C: queued behind an uncertain turn, never claimed
    (_row(certainty="NOT_STARTED", ev_prespawn_failure=_error("cannot determine agy stdin support")), ("refused", "prespawn")),
    (_row(certainty="NOT_STARTED", ev_request_superseded=json.dumps({"cause": "busy"})), ("refused", "prespawn")),  # #1308
    (_row(ev_refusal_detected=json.dumps({"reason": "quota_exhausted"})), ("refused", "quota")),
    (_row(ev_refusal_detected=json.dumps({"reason": "auth_failure"})), ("refused", "limit")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "", "error": None}),
          terminal=json.dumps({"denied_actions": ["command"]})), ("failed", "denied")),  # B
    (_row(terminal_at=DONE, result=json.dumps({"response": " ", "error": None})), ("failed", "empty")),
    (_row(terminal_at=DONE, result=json.dumps({"response": "x", "error": {"code": "e"}})), ("failed", "error")),
    # A: the reaper later adds processes_dead to the same delivery; the runtime error still names the cause
    (_row(ev_runtime_error=_error("Individual quota reached (Resets in 50m1s)"), ev_processes_dead="{}"), ("failed", "quota")),
    (_row(ev_runtime_error=json.dumps({"error": "unparseable cc output", "provider_limit": {"reason": "usage_limit"}})),
     ("failed", "quota")),
    (_row(ev_runtime_error=json.dumps({"error": "usage limit reached", "provider_limit": None})), ("failed", "provider")),
    (_row(ev_runtime_error=_error('ag stream invalid (missing_init) (exit 1); stderr: error: invalid model selection (--model "m")')),
     ("failed", "config")),
    (_row(ev_runtime_error=_error("ag stream incomplete (stdout_truncated) (exit 0); stderr: ")), ("failed", "provider")),  # F
    (_row(ev_runtime_timeout="{}"), ("failed", "timeout")),
    (_row(ev_processes_dead="{}"), ("failed", "process_lost")),  # E
    (_row(), ("failed", "no_result")),  # E: started, then nothing recorded and no claim
]


@pytest.mark.parametrize(("row", "expected"), CASES)
def test_every_ask_has_exactly_one_state_and_cause(row: dict[str, Any], expected: tuple[str, str | None]) -> None:
    state, cause = reply_cause(row)
    assert (state, cause) == expected
    assert cause is None or cause in (REFUSED_CAUSES if state == "refused" else FAILED_CAUSES)


def test_refusals_are_not_failures_in_the_usable_rate() -> None:
    rows = [{"reply": "usable", "outcome": "unknown"}, {"reply": "usable", "outcome": "rejected"},
            {"reply": "failed", "cause": "quota", "outcome": "unknown"},
            {"reply": "refused", "cause": "no_delivery", "outcome": "unknown"},
            {"reply": "open", "outcome": "unknown"}]
    summary = aggregate_profile(rows)
    assert summary["replies"] == {"usable": 1, "failed": 2, "open": 1, "refused": 1, "unverified": 0}
    assert summary["usable_pct"] == pytest.approx(100 / 3)  # the refusal spent no reply
    assert summary["failed_causes"] == {"marked": 1, "quota": 1}
    assert summary["refused_causes"] == {"no_delivery": 1}


def test_reset_text_and_the_covering_pool() -> None:
    assert reset_in_seconds("Individual quota reached (Resets in 50m1s)") == 3001
    assert reset_in_seconds("try again in 2h") == 7200
    assert reset_in_seconds("usage limit reached, resets at 3pm") is None  # a clock time names no duration
    pools = ["G-5H", "G-7D", "3P-5H", "3P-7D"]
    assert covering_pool(pools, 3001, third_party=False) == "G-5H"
    assert covering_pool(pools, 6 * 3600, third_party=False) == "G-7D"
    assert covering_pool(pools, 3001, third_party=True) == "3P-5H"
    assert covering_pool(["G-5H"], 6 * 3600, third_party=False) is None
    assert covering_pool(["3P-5H", "3P-7D"], 3001, third_party=False) == "3P-5H"  # one kind only: its own pools


def test_a_quota_refusal_blocks_the_pool_until_its_reset(tmp_path: Path) -> None:
    db = tmp_path / "core.db"
    ask(db, "cx", "warm the store", runtime=FakeRuntimeTarget().script_deliver(("started", "a"), ("terminal", {"response": "ok"})))
    refusal = {"status": "uncertain", "detail": {"error": "Individual quota reached (Resets in 50m1s)",
                                                "provider_limit": {"reason": "quota_exhausted", "reset_time": "50m1s"}},
               "requested_record_id": "rec-1"}
    assert record_refusal(db, "ag", ["G-5H", "G-7D"], {"status": "delivered", "error": None}, now=1000) is None
    assert record_refusal(db, "ag", ["G-5H", "G-7D"], refusal, now=1000) == "quota:ag:G-5H"
    text_only = {**refusal, "detail": {"error": refusal["detail"]["error"]}}
    assert record_refusal(db, "ag", ["G-7D"], text_only, now=1000) is None
    with closing(sqlite3.connect(db)) as conn:
        source, payload = conn.execute("SELECT source, payload_json FROM observations WHERE resource_pool_ref='quota:ag:G-5H'").fetchone()
    assert source == REFUSAL_SOURCE and json.loads(payload)["remaining_fraction"] == 0
    assert json.loads(payload)["resets_at"] == 1000 + 3001
    with pytest.raises(QuotaBlockedError) as blocked:
        refuse_blocked_pool(db, "ag", ["G-5H", "G-7D"], now=1000 + 60)
    assert blocked.value.code == "quota_blocked" and "G-5H" in str(blocked.value)
    refuse_blocked_pool(db, "ag", ["G-5H", "G-7D"], now=1000 + 3002)  # reset passed
    refuse_blocked_pool(db, "ag", ["3P-5H"], now=1000 + 60)  # another pool is not blocked
    refuse_blocked_pool(db, "cx", ["G-5H"], now=1000 + 60)  # another peer is not blocked
    # a structured refusal keeps the third-party marker; a fractional deadline rounds up, never early
    structured = {"reason": "quota_exhausted", "reset_time": "1s", "message": "Third-party quota reached"}
    assert record_refusal(db, "ag", ["G-5H", "3P-5H"], structured, now=2000.9) == "quota:ag:3P-5H"
    with pytest.raises(QuotaBlockedError):
        refuse_blocked_pool(db, "ag", ["3P-5H"], now=2001.95)
    refuse_blocked_pool(db, "ag", ["3P-5H"], now=2002.0)
    for detail in ("Third-party quota reached", {"message": "Third-party quota reached"}):  # mixed pools, either form
        refusal = {"reason": "quota_exhausted", "reset_time": "5m", "detail": detail}
        assert record_refusal(db, "ag", ["G-5H", "3P-5H"], refusal, now=3000) == "quota:ag:3P-5H"
    incomplete = {"detail": {"reason": "incomplete", "refusal_reason": "usage_limit", "reset_time": "5m",
                             "message": "5-hour third-party usage limit reached"}}
    assert record_refusal(db, "ag", ["G-5H", "3P-5H"], incomplete, now=4000) == "quota:ag:3P-5H"


def test_a_new_ask_on_an_uncertain_stream_stores_no_prompt(tmp_path: Path) -> None:
    db = tmp_path / "core.db"
    lost = FakeRuntimeTarget().script_deliver(("started", "exec"), ("timeout", 5))
    first = ask(db, "cx", "first", request_id="R1", runtime=lost)
    assert first["status"] == "uncertain"
    retry = FakeRuntimeTarget()
    second = ask(db, "cx", "second", request_id="R2", runtime=retry)
    assert second["status"] == "pending_earlier_record" and second["processed_status"] == "blocked_uncertain"
    assert retry.calls == [] and second["prompt_stored"] is False
    with closing(sqlite3.connect(db)) as conn:
        prompts = conn.execute("SELECT idempotency_key FROM records WHERE kind='prompt'").fetchall()
    assert len(prompts) == 1  # only R1: the blocked ask left nothing queued
