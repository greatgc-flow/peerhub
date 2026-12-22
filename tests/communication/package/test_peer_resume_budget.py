from __future__ import annotations

import json
import sqlite3
from contextlib import closing


def test_peer_resume_budget_uses_last_turn_delta_and_preserves_unknown_context() -> None:
    from peerhub.extensions.stream_health import last_turn_cost

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE bridge_deliveries (delivery_id TEXT, session_handle TEXT, stream_id TEXT, "
                     "peer_id TEXT, seq INTEGER, session_snapshot_json TEXT)")
        conn.execute("CREATE TABLE bridge_evidence (delivery_id TEXT, kind TEXT, seq INTEGER, detail TEXT)")
        conn.execute("CREATE TABLE records (record_id TEXT, metadata_json TEXT)")
        conn.execute("INSERT INTO bridge_deliveries VALUES ('d', 's', 'stream', 'cx', 1, '{\"mode\": \"fresh\"}')")
        conn.execute("INSERT INTO records VALUES ('r', '{}')")
        conn.execute("UPDATE bridge_deliveries SET session_snapshot_json='{}'")
        for number, (mode, tokens) in enumerate((("fresh", 8_000_000), ("resumed", 8_100_000),
                                                  ("resumed", 13_100_000)), start=1):
            delivery = f"d{number}"
            conn.execute("INSERT INTO bridge_deliveries VALUES (?, 'session', 'stream', 'cx', ?, ?)",
                         (delivery, number, json.dumps({"mode": mode})))
            telemetry = {"provider_kind": "cx", "usage": {"scope": "session_cumulative",
                         "normalized": {"provider_input_tokens": tokens}, "coverage": {"state": "MEASURED"}}}
            conn.execute("INSERT INTO bridge_evidence VALUES (?, 'session_telemetry', 1, ?)",
                         (delivery, json.dumps(telemetry)))

        assert last_turn_cost(conn, "d1") == {
            "last_turn_input_tokens": 8_000_000, "context_tokens": None, "context_source": None,
            "review_resume_advised": True, "resume_costly": False, "estimate": None, "resume_estimate": None,
        }
        assert last_turn_cost(conn, "d2")["last_turn_input_tokens"] == 100_000
        assert last_turn_cost(conn, "d2")["review_resume_advised"] is False
        assert last_turn_cost(conn, "d3")["review_resume_advised"] is True
        assert last_turn_cost(conn, "unknown")["last_turn_input_tokens"] is None
        assert last_turn_cost(conn, None)["review_resume_advised"] is False


def test_peer_resume_budget_warns_when_configured_resume_cost_threshold_is_exceeded(monkeypatch) -> None:
    from peerhub.extensions.stream_health import last_turn_cost

    monkeypatch.setenv("PEERHUB_REVIEW_RESUME_INPUT_TOKENS", "100")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE bridge_deliveries (delivery_id TEXT, session_handle TEXT, stream_id TEXT, "
                     "peer_id TEXT, seq INTEGER, session_snapshot_json TEXT)")
        conn.execute("CREATE TABLE bridge_evidence (delivery_id TEXT, kind TEXT, seq INTEGER, detail TEXT)")
        conn.execute("INSERT INTO bridge_deliveries VALUES ('d', 's', 'stream', 'cx', 1, ?)",
                     (json.dumps({"mode": "fresh"}),))
        telemetry = {"provider_kind": "cx", "handle": "s", "generation": 1,
                     "usage": {"scope": "session_cumulative", "normalized": {"provider_input_tokens": 501_000},
                               "coverage": {"state": "MEASURED"}}}
        conn.execute("INSERT INTO bridge_evidence VALUES ('d', 'session_telemetry', 1, ?)", (json.dumps(telemetry),))
        cost = last_turn_cost(conn, "d")
        assert cost["resume_costly"] is True
        assert cost["last_turn_input_tokens"] == 501_000
