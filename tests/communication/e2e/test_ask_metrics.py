"""M2 ask metrics exercised with SQLite and scripted provider evidence."""
import tempfile
from uuid import uuid4
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions import ask_budgets
from peerhub.extensions.ask import ask
from tests.communication.fakes import FakeRuntimeTarget


def test_reported_zero_is_different_from_absent_usage():
    args = {"provider_kind": "cc", "usage": {"scope": "delivery", "coverage": {"state": "MEASURED"}, "normalized": {
        "uncached_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}}}
    assert ask_budgets.ask_tokens(args) == {
        "input_tokens": None, "output_tokens": 0, "cache_read_tokens": 0,
        "cache_write_tokens": None, "prompt_tokens": None,
    }
    args["usage"]["normalized"].update(provider_input_tokens=0, cache_creation_input_tokens=0)
    assert ask_budgets.ask_tokens(args)["input_tokens"] == 0
    assert all(value is None for value in ask_budgets.ask_tokens({}).values())


def test_claude_profile_stats_and_usable_cost_include_all_provider_input(monkeypatch, capsys):
    from peerhub.cli.profile_stats import usable_line
    from peerhub.extensions import profile_stats
    from peerhub.extensions.usage_normalization import normalize_provider_usage

    reported = {"input_tokens": 14, "cache_read_input_tokens": 36_000, "cache_creation_input_tokens": 1_716,
                "output_tokens": 10}
    usage = {"scope": "delivery", "coverage": {"state": "MEASURED"},
             "normalized": normalize_provider_usage("cc", reported)}
    tokens = ask_budgets.ask_tokens({"provider_kind": "cc", "usage": usage})
    row = dict(profile="cc.deepthink", model="claude-opus-5-5", effort="medium", **tokens,
               reply="usable", outcome="unknown", pool_delta_pp=None, wall_seconds=1,
               measured_at=datetime(2026, 12, 2, tzinfo=timezone.utc))
    monkeypatch.setattr(profile_stats, "ask_measurements", lambda *_args, **_kwargs: iter([row]))
    workspace = Path(__file__).resolve().parents[3] / "docs"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(workspace))
    argv = ["--db", str(Path(__file__).resolve()), "profile", "stats", "--workspace", str(workspace)]
    assert main([*argv, "--json"]) == 0
    stats = next(item for item in json.loads(capsys.readouterr().out)["profiles"] if item["profile"] == "cc.deepthink")
    assert stats["tokens_per_ask"]["input_tokens"] == stats["tokens_per_ask"]["prompt_tokens"] == 37_730
    assert stats["token_coverage_pct"] == 100
    assert main(argv) == 0
    text = capsys.readouterr().out
    assert "IN/ASK includes cache reads and writes" in text
    assert "37.7K" in next(line for line in text.splitlines() if line.startswith("cc.deepthink "))
    usable = profile_stats.usable_by_profile("unused.db")
    assert usable[0]["input_per_usable"] == 37_730
    assert "cc.deepthink 100% 0/1 37.7K" in usable_line(usable, width=120, unicode=False, hours=24)


@pytest.mark.parametrize(("second_start", "second_reset", "last_left", "expected"), [
    (None, 100, 0.6, 20),
    (None, 100, 0.8, 0),
    (22, 100, 0.6, None),  # competitor overlaps only the interior of the interval
    (None, 200, 0.6, None),
])
def test_pool_delta_requires_exclusive_same_window_readings(second_start, second_reset, last_left, expected):
    before = ask_budgets.QuotaReading("first", "quota:cx:X-7D", "cx", "source", 20, 20, 0.8, 1, 100)
    after = ask_budgets.QuotaReading("second", "quota:cx:X-7D", "cx", "source", 30, 30, last_left, 1, second_reset)
    competitors = [] if second_start is None else [(second_start, 25)]
    delta = ask_budgets.comparable_pool_delta(before, after, competitors)
    assert delta == (None if expected is None else pytest.approx(expected))


def test_pool_cost_uses_all_accepted_asks_in_cohort():
    from peerhub.extensions.profile_stats import aggregate_profile

    rows = [
        {"wall_seconds": 0, "input_tokens": 0, "pool_delta_pp": 6, "outcome": "rejected"},
        {"wall_seconds": 10, "input_tokens": 100, "pool_delta_pp": 0, "outcome": "accepted"},
        {"wall_seconds": None, "input_tokens": None, "pool_delta_pp": None, "outcome": "accepted"},
    ]
    result = aggregate_profile(rows)
    assert result["n"] == 3
    assert result["p50_wall_seconds"] == 5
    assert result["coverage_pct"]["input_tokens"] == pytest.approx(200 / 3)
    assert result["tokens_per_ask"]["input_tokens"] == 50
    assert result["pool_pct_per_accepted_answer"] == 3
    assert aggregate_profile(rows[:1])["pool_pct_per_accepted_answer"] is None


@pytest.fixture
def old_bridge():
    from peerhub.core.migrations import _baseline
    from peerhub.extensions import bridge_registry, bridge_schema, observation

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        _baseline(conn)
        conn.executescript(observation._DDL)
        for stmt in bridge_schema._DDL:
            conn.execute(stmt)
        bridge_registry.initialize(conn, bridge_schema.upgrade_session_context, lambda _: None)
        conn.execute("INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, targets_json, "
                     "metadata_json,idempotency_key,payload_digest,created_at,appended_at) "
                     "VALUES ('ask-id','s',1,'user','prompt','[\"cx\"]',?, 'ask:request','digest','1970-01-01T00:00:19Z','1970-01-01T00:00:19Z')",
                     (json.dumps({"runtime_kind": "cx", "binding": "cx.standard/gpt-6-luna/low"}),))
        yield conn


@pytest.fixture
def recorded_usage(old_bridge, monkeypatch):
    from peerhub.extensions import profile_stats
    from peerhub.extensions.usage_normalization import normalize_provider_usage

    conn = old_bridge
    # A return to an older retained handle must use its own previous delivery.
    for position, handle, scope, counters in (
        (1, "original", "session_cumulative", (100_000, 1000, 20_000)),
        (2, "original", "session_cumulative", (130_000, 1500, 29_000)),
        (3, "other", "session_cumulative", (80_000, 200, 10_000)),
        (4, "original", "session_cumulative", (160_000, 2000, 38_000)),
        (5, "original", "session_cumulative", (10_000, 50, 1000)),
        (6, "original", "session_cumulative", (210_000, 100, 1000)),
        (7, "original", "session_cumulative", None),
        (8, "original", "session_cumulative", (240_000, 200, 2000)),
        (9, "api", "delivery", (4_000, 0, None)),
        (10, "original", "session_cumulative", None),
        (11, "api", "delivery", None),
    ):
        ask_id = "ask-id" if position == 1 else f"ask-{position}"
        if scope == "delivery":
            provider, binding = "oa", "oa.standard/api-model/default"
        else:
            provider, binding = "cx", "cx.standard/gpt-6-luna/low"
        if position > 1:
            conn.execute(
                "INSERT INTO records (record_id,stream_id,position,author_peer_id,kind,targets_json,metadata_json,"
                "idempotency_key,payload_digest,created_at,appended_at) "
                "VALUES (?,'s',?,'user','prompt',?,?,?,'digest','2026-11-20T00:00:00Z','2026-11-20T00:00:00Z')",
                (ask_id, position, json.dumps([provider]), json.dumps({"runtime_kind": provider, "binding": binding}), f"ask:{position}"),
            )
        delivery_id = f"d{position}"
        conn.execute(
            "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
            "claim_generation,session_handle,session_snapshot_json) VALUES (?,?,'s',?,?,?,1,'NOT_STARTED',1,?,?)",
            (delivery_id, position, provider, ask_id, position, handle, json.dumps({"mode": "resumed"})),
        )
        if position < 10:
            conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id=?", (delivery_id,))
            conn.execute("UPDATE bridge_deliveries SET certainty='TERMINAL' WHERE delivery_id=?", (delivery_id,))
        if counters is not None:
            reported = {key: value for key, value in zip(("input_tokens", "output_tokens", "cached_input_tokens"), counters)
                        if value is not None}
            detail = {"provider_kind": provider, "usage": {"scope": scope, "coverage": {"state": "MEASURED"},
                                                          "normalized": normalize_provider_usage(provider, reported)}}
            conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                         "VALUES (?,'s',?,'session_telemetry','TERMINAL',?)", (delivery_id, provider, json.dumps(detail)))
    conn.commit()

    def read_copy(path, *, readonly):
        copy = sqlite3.connect(":memory:")
        conn.backup(copy)
        return copy

    monkeypatch.setattr(profile_stats, "create_connection", read_copy)
    monkeypatch.setattr(profile_stats, "refuse_future_schema", lambda path: None)
    return conn


def test_stats_and_receipts_use_per_ask_token_deltas(recorded_usage, capsys):
    from peerhub.cli.profile_stats import render_ask_receipt
    from peerhub.extensions.profile_stats import ask_measurements, read_receipt_measurements

    rows = {row["ask_id"]: row for row in ask_measurements(__file__)}
    assert [(rows[ask_id]["input_tokens"], rows[ask_id]["output_tokens"], rows[ask_id]["cache_read_pct"])
            for ask_id in ("ask-id", "ask-2", "ask-3", "ask-4", "ask-5", "ask-6", "ask-8", "ask-9")] == [
        (None, None, None), (30_000, 500, 30), (None, None, None), (30_000, 500, 30),
        (None, None, None), (200_000, 50, 0), (None, None, None), (4000, 0, None),
    ]
    for ask_id, tokens in (("ask-4", "30K/500/30%"), ("ask-id", "-/-/-"), ("ask-5", "-/-/-"), ("ask-9", "4K/0/-")):
        metrics = read_receipt_measurements(__file__, ask_id)
        assert f"tokens {tokens}" in render_ask_receipt(ask_id, None, metrics)
    assert main(["--db", __file__, "profile", "stats", "--json"]) == 0
    stats = {row["profile"]: row for row in json.loads(capsys.readouterr().out)["profiles"]}
    assert stats["cx.standard"]["tokens_per_ask"]["input_tokens"] == pytest.approx(260_000 / 3)
    assert stats["cx.standard"]["coverage_pct"]["input_tokens"] == pytest.approx(100 / 3)
    assert stats["cx.standard"]["token_coverage_pct"] == pytest.approx(100 / 3)
    assert stats["oa.standard"]["tokens_per_ask"]["output_tokens"] == 0


def test_profile_stats_groups_empty_recorded_and_unknown_launch_options(recorded_usage, capsys):
    conn = recorded_usage
    for did, names in (("d1", []), ("d2", ["disable_analytics"]), ("d4", ["disable_analytics"])):
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES (?,'s','cx','execution_metadata','NOT_STARTED',?)",
                     (did, json.dumps({"launch_options": names})))
    conn.commit()
    assert main(["--db", __file__, "profile", "stats", "--json"]) == 0
    stats = {row["profile"]: row for row in json.loads(capsys.readouterr().out)["profiles"]}
    empty, on, unknown = stats["cx.standard"]["launch_option_cohorts"]
    assert (empty["launch_options"], empty["n"]) == ([], 1)
    assert (on["launch_options"], on["n"], on["tokens_per_ask"]["input_tokens"]) == (["disable_analytics"], 2, 30_000)
    assert (unknown["launch_options"], unknown["n"]) == (None, 6)


@pytest.mark.parametrize("timing", [None, [], {"elapsed_ns": {"seconds": 1}}, {"elapsed_ns": True}])
def test_profile_stats_reports_invalid_timing_without_losing_the_ask(recorded_usage, capsys, timing):
    conn = recorded_usage
    for delivery_id, value in (("d2", {"elapsed_ns": 2_000_000_000}), ("d4", timing), ("d5", {"elapsed_ns": None})):
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES (?,'s','cx','terminal','TERMINAL',?)",
                     (delivery_id, json.dumps({"peerhub_timing": value})))
    conn.commit()

    argv = ["--db", __file__, "profile", "stats"]
    assert main([*argv, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    cx = next(row for row in payload["profiles"] if row["profile"] == "cx.standard")
    assert cx["n"] == 9 and cx["p50_wall_seconds"] == 2
    assert cx["coverage_pct"]["wall_seconds"] == pytest.approx(100 / 9)
    assert cx["tokens_per_ask"]["input_tokens"] == pytest.approx(260_000 / 3)
    assert (payload["omitted_asks"], payload["partial_asks"]) == (0, 1)
    assert main(argv) == 0
    assert "0 omitted" in (output := capsys.readouterr().out) and "1 read partly" in output


def test_profile_stats_reports_unattributed_asks_in_the_selected_scope(recorded_usage, capsys):
    conn = recorded_usage
    conn.execute("DROP TRIGGER records_immutable_update")
    for position, binding, task_class in (
        (2, "cx.standard/gpt-6-luna/low", "review"),
        (3, "broken", "review"),
        (4, {"profile": "cx.standard"}, "review"),
        (5, None, "review"),
        (6, "cx.unlisted/gpt-6-luna/low", "review"),
        (7, "broken", "vote"),
    ):
        conn.execute("UPDATE records SET metadata_json=? WHERE record_id=?",
                     (json.dumps({"runtime_kind": "cx", "binding": binding, "task_class": task_class}),
                      f"ask-{position}"))
    conn.commit()

    argv = ["--db", __file__, "profile", "stats", "--class", "review"]
    assert main([*argv, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    cx = next(row for row in payload["profiles"] if row["profile"] == "cx.standard")
    assert cx["n"] == 1 and cx["tokens_per_ask"]["input_tokens"] == 30_000
    assert (payload["omitted_asks"], payload["partial_asks"]) == (3, 0)
    assert main(argv) == 0
    assert "3 omitted" in (output := capsys.readouterr().out) and "0 read partly" in output


@pytest.mark.parametrize("binding", ["claude-sonnet-5-6/high#example", "default/default#example",
                                     "cx.unlisted/gpt-6-luna/low"])
def test_profile_stats_has_no_notice_for_well_formed_asks_without_a_listed_profile(recorded_usage, capsys, binding):
    conn = recorded_usage
    conn.execute("DROP TRIGGER records_immutable_update")
    conn.execute("UPDATE records SET metadata_json=? WHERE record_id='ask-2'",
                 (json.dumps({"runtime_kind": "cx", "binding": binding, "task_class": "review"}),))
    conn.commit()

    argv = ["--db", __file__, "profile", "stats", "--class", "review"]
    assert main([*argv, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {"omitted_asks", "partial_asks"}.isdisjoint(payload)
    assert all(row["n"] == 0 for row in payload["profiles"])
    assert main(argv) == 0
    assert "Stored asks:" not in capsys.readouterr().out


@pytest.mark.parametrize(("metadata", "targets"), [
    ([], ["cx"]),
    ({"runtime_kind": [], "binding": "cx.standard/gpt-6-luna/low"}, ["cx"]),
    ({"runtime_kind": "cx", "binding": "cx.standard/gpt-6-luna/low"}, [5]),
    ({"runtime_kind": "cx", "binding": "cx.standard/gpt-6-luna/low"}, ["cx", "ag"]),
])
def test_profile_stats_omits_asks_with_invalid_attribution_fields(recorded_usage, capsys, metadata, targets):
    conn = recorded_usage
    conn.execute("DROP TRIGGER records_immutable_update")
    conn.execute("UPDATE records SET metadata_json=?, targets_json=? WHERE record_id='ask-2'",
                 (json.dumps(metadata), json.dumps(targets)))
    conn.commit()

    assert main(["--db", __file__, "profile", "stats", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    cx = next(row for row in payload["profiles"] if row["profile"] == "cx.standard")
    assert cx["n"] == 8
    assert (payload["omitted_asks"], payload["partial_asks"]) == (1, 0)


def test_profile_stats_has_no_notice_for_a_failed_ask_without_reply_text(recorded_usage, capsys):
    conn = recorded_usage
    conn.execute("DROP TRIGGER bridge_terminal_immutable")
    conn.execute("INSERT INTO records (record_id,stream_id,position,author_peer_id,kind,body_json,metadata_json,"
                 "reply_to,idempotency_key,payload_digest,created_at,appended_at) "
                 "VALUES ('reply','s',12,'cx','response','null','{}','ask-2','reply:d2','digest','today','today')")
    conn.execute("UPDATE bridge_deliveries SET response_record_id='reply' WHERE delivery_id='d2'")
    conn.commit()

    assert main(["--db", __file__, "profile", "stats", "--json"]) == 0
    assert {"omitted_asks", "partial_asks"}.isdisjoint(json.loads(capsys.readouterr().out))


@pytest.mark.parametrize("finished", [False, True], ids=["unfinished", "finished"])
@pytest.mark.parametrize("column", ["metadata", "targets", "result", "session", "telemetry", "prior_telemetry",
                                    "terminal", "execution_metadata", "refusal_detected", "runtime_error",
                                    "prespawn_failure", "request_superseded", "runtime_timeout", "processes_dead",
                                    "linked_metadata"])
@pytest.mark.parametrize("damage", ["malformed", "shape", "type"])
def test_profile_stats_reports_damaged_stored_json(recorded_usage, capsys, column, damage, finished):
    conn = recorded_usage
    conn.execute("DROP TRIGGER records_immutable_update")
    conn.execute("DROP TRIGGER bridge_terminal_immutable")
    conn.execute("DROP TRIGGER bridge_deliveries_certainty_forward_only")
    conn.execute("DROP TRIGGER bridge_evidence_no_update")
    conn.execute("UPDATE records SET metadata_json=json_set(metadata_json,'$.task_class','review') "
                 "WHERE record_id='ask-2'")
    conn.execute("UPDATE bridge_deliveries SET certainty=?, terminal_at=? WHERE delivery_id='d2'",
                 ("TERMINAL" if finished else "STARTED", "2026-11-20T00:01:00Z" if finished else None))
    omitted = column in ("metadata", "targets")
    valid_json = '["cx"]' if column == "targets" else "{}"
    payload = {"malformed": "{bad", "shape": "null", "type": valid_json.encode()}[damage]
    if omitted:
        field = "metadata_json" if column == "metadata" else "targets_json"
        conn.execute(f"UPDATE records SET {field}=? WHERE record_id='ask-2'", (payload,))
    elif column in ("result", "session"):
        field = "result_json" if column == "result" else "session_snapshot_json"
        conn.execute(f"UPDATE bridge_deliveries SET {field}=? WHERE delivery_id='d2'", (payload,))
        if column == "session":
            conn.execute("UPDATE bridge_deliveries SET session_handle='new-session' WHERE delivery_id='d2'")
    elif column in ("telemetry", "prior_telemetry"):
        conn.execute("UPDATE bridge_evidence SET detail=? WHERE delivery_id=? AND kind='session_telemetry'",
                     (payload, "d1" if column == "prior_telemetry" else "d2"))
    elif column == "linked_metadata":
        conn.execute("INSERT INTO records (record_id,stream_id,position,author_peer_id,kind,body_json,metadata_json,"
                     "reply_to,idempotency_key,payload_digest,created_at,appended_at) "
                     "VALUES ('reply','s',12,'cx','response','\"ok\"',?,'ask-2','reply:d2','digest','today','today')",
                     (payload,))
        conn.execute("UPDATE bridge_deliveries SET response_record_id='reply' WHERE delivery_id='d2'")
    else:
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES ('d2','s','cx',?,'TERMINAL',?)", (column, payload))
    conn.commit()

    argv = ["--db", __file__, "profile", "stats"]
    if not omitted:
        argv += ["--class", "review"]
    assert main([*argv, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["omitted_asks"], report["partial_asks"]) == ((1, 0) if omitted else (0, 1))
    assert main(argv) == 0
    assert ("1 omitted" if omitted else "1 read partly") in capsys.readouterr().out
    if column == "metadata" and damage == "malformed":
        assert main([*argv, "--class", "review", "--json"]) == 0
        assert "omitted_asks" not in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("field", ["mode", "task_class", "pool_delta_pp"])
def test_profile_stats_reports_invalid_measurement_fields(recorded_usage, capsys, field):
    conn = recorded_usage
    if field == "mode":
        conn.execute("UPDATE bridge_deliveries SET session_snapshot_json=? WHERE delivery_id='d2'", ('{"mode":[]}',))
    elif field == "task_class":
        conn.execute("DROP TRIGGER records_immutable_update")
        conn.execute("UPDATE records SET metadata_json=json_set(metadata_json,'$.task_class',json('[]')) "
                     "WHERE record_id='ask-2'")
    else:
        ask_budgets.install_ask_metrics(conn)
        conn.execute("PRAGMA ignore_check_constraints=ON")
        conn.execute("INSERT INTO bridge_ask_pool_deltas VALUES ('d2','pool','before','after',150)")
    conn.commit()
    assert main(["--db", __file__, "profile", "stats", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["omitted_asks"], report["partial_asks"]) == (0, 1)


def test_profile_stats_counts_multiple_invalid_fields_on_one_ask_once(recorded_usage, capsys):
    conn = recorded_usage
    for kind, detail in (
        ("terminal", {"peerhub_timing": {"elapsed_ns": []}}),
        ("execution_metadata", {"launch_options": ["disable_analytics", 5]}),
    ):
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES ('d4','s','cx',?,'TERMINAL',?)", (kind, json.dumps(detail)))
    conn.commit()

    argv = ["--db", __file__, "profile", "stats"]
    assert main([*argv, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["omitted_asks"], payload["partial_asks"]) == (0, 1)
    cx = next(row for row in payload["profiles"] if row["profile"] == "cx.standard")
    assert cx["launch_option_cohorts"][0]["launch_options"] is None
    assert main(argv) == 0
    assert "1 read partly" in capsys.readouterr().out


@pytest.mark.parametrize(("period", "age", "microsecond"), [
    ("90m", timedelta(minutes=90), 123456),
    ("24h", timedelta(hours=24), 0),
    ("7d", timedelta(days=7), 123456),
])
def test_profile_stats_since_uses_recorded_time_and_class(recorded_usage, monkeypatch, capsys, period, age, microsecond):
    from peerhub.cli import profile_cmd

    now = datetime(2026, 12, 26, microsecond=microsecond, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(profile_cmd, "datetime", Clock, raising=False)
    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "_benchmarks",  # a benchmark older than every period
                        lambda _: {"cx.standard": {"measured_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}})
    cutoff = now - age
    conn = recorded_usage
    conn.execute("DROP TRIGGER records_immutable_update")  # Set the recorded times on the synthetic fixture.
    for position, created, task_class, options in (
        (2, cutoff, "vote", ["disable_analytics"]),
        (4, cutoff - timedelta(microseconds=1), "vote", []),
        (6, cutoff + timedelta(microseconds=1), "review", []),
    ):
        conn.execute("UPDATE records SET created_at=?, metadata_json=json_set(metadata_json,'$.task_class',?) "
                     "WHERE record_id=?", (created.isoformat(), task_class, f"ask-{position}"))
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES (?,'s','cx','execution_metadata','NOT_STARTED',?)",
                     (f"d{position}", json.dumps({"launch_options": options})))
    conn.commit()

    argv = ["--db", __file__, "profile", "stats", "--class", "vote"]
    assert main([*argv, "--json"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert "since" not in full and next(row for row in full["profiles"] if row["profile"] == "cx.standard")["n"] == 2
    assert main([*argv, "--since", period, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["class"], payload["since"]) == ("vote", period)
    stats = {row["profile"]: row for row in payload["profiles"]}
    cx, oa = stats["cx.standard"], stats["oa.standard"]
    assert cx["n"] == 1 and cx["tokens_per_ask"]["input_tokens"] == 30_000
    cohort, = cx["launch_option_cohorts"]
    assert (cohort["launch_options"], cohort["n"]) == (["disable_analytics"], 1)
    assert sum(cx["replies"].values()) == 1
    assert oa["n"] == 0 and oa["p50_wall_seconds"] is None and oa["launch_option_cohorts"] == []
    assert main([*argv, "--since", period]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["class: vote", f"since: {period}"]
    assert lines[-1] == profile_cmd.BENCH_PERIOD_LEGEND
    assert main(argv) == 0
    assert profile_cmd.BENCH_PERIOD_LEGEND not in capsys.readouterr().out
    assert max(map(len, lines)) <= 119


def test_profile_stats_since_rejects_invalid_or_unrepresentable_durations(capsys):
    for value in ("0m", "-1d", "+1h", "1.5h", "1h30m", "30", "1s", "1H", " 1m", "999999999d", "9" * 5000 + "m"):
        with pytest.raises(SystemExit) as error:
            main(["--db", __file__, "profile", "stats", f"--since={value}"])
        assert error.value.code == 2
        assert "argument --since:" in capsys.readouterr().err


def test_resumed_budget_counts_resumed_turns_only(recorded_usage):
    # #502: a large per-ask prompt total (d7, d11) sums every model call of the turn, so it no longer warns.
    for delivery in ("d2", "d4", "d5", "d6", "d7", "d10", "d11"):
        assert not ask_budgets.resumed_ask_budget(recorded_usage, delivery, 12), delivery
    recorded_usage.execute("INSERT INTO bridge_session_monitor_stats(session_handle,reuse_count,counts_complete,binding_json) "
                           "VALUES ('original',12,1,'{}')")
    assert ask_budgets.resumed_ask_budget(recorded_usage, "d2", 12)
    assert not ask_budgets.resumed_ask_budget(recorded_usage, "d2", 13)


def test_profile_stats_text_is_a_compact_table(monkeypatch, capsys):
    from peerhub.extensions import profile_stats
    from peerhub._console import visible_len

    def profile(name, n, wall, cache, tokens_in, tokens_out, pool, bench, stale, coverage):
        return dict(profile=name, n=n, p50_wall_seconds=wall, cache_read_pct=cache,
                    tokens_per_ask=dict.fromkeys(profile_stats.TOKEN_METRICS) | {
                        "input_tokens": tokens_in, "output_tokens": tokens_out},
                    pool_pct_per_accepted_answer=None, pool_pct_per_usable_answer=pool, usable_pct=None,
                    last_benchmark_run=bench, stale=stale,
                    coverage_pct={"input_tokens": 100 if n else None, "output_tokens": coverage}, measurement="measured",
                    token_coverage_pct=coverage)

    rows = [
        profile("cx.astra", 3, 10.6, 89.8, 30_120.7, 500.7, 0.25, "2026-11-20T00:00:00Z", False, 200 / 3),
        profile("cx.deepthink", 2, 189.7, None, 1_800_000.5, None, None, None, True, 0),
        profile("oa.standard", 0, None, None, None, None, None, None, False, None),
    ]
    from peerhub.cli.profile_stats import PROFILE_STATS_LEGEND, USABLE_LEGEND

    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda db, workspace, profiles, **_: rows)
    assert main(["profile", "stats"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "\n".join(lines[-len(USABLE_LEGEND.splitlines()):]) == USABLE_LEGEND
    assert max(map(len, lines)) < 120  # the table and both legends
    lines = lines[:-len(USABLE_LEGEND.splitlines())]
    assert [line.split() for line in lines[:-1]] == [
        ["PROFILE", "N", "P50", "CACHE%", "IN/ASK", "OUT/ASK", "POOL/OK", "BENCH", "STALE", "TOK%"],
        ["cx.astra", "3", "11s", "90%", "30.1K", "501", "0.25pp", "2026-11-20", "-", "67%"],
        ["cx.deepthink", "2", "3m10s", "-", "1.8M", "-", "-", "-", "yes", "0%"],
        ["oa.standard", "0", "-", "-", "-", "-", "-", "-", "-", "-"],
    ]
    assert lines[-1] == PROFILE_STATS_LEGEND
    assert main(["profile", "stats", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["profiles"] == rows
    rows[0]["profile"] = "cx." + "測" * 70
    assert main(["profile", "stats"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 8  # the table, the TOK% legend and the three-line usable legend
    assert max(map(visible_len, lines[:-2])) < 120


def test_profile_stats_omits_empty_columns_formats_subsecond_and_prints_legend(monkeypatch, capsys):
    from peerhub.cli.profile_stats import PROFILE_STATS_LEGEND
    from peerhub.extensions import profile_stats

    def profile(name, n, wall, tokens_out, coverage):
        return dict(profile=name, n=n, p50_wall_seconds=wall, cache_read_pct=None,
                    tokens_per_ask=dict.fromkeys(profile_stats.TOKEN_METRICS) | {"output_tokens": tokens_out},
                    pool_pct_per_accepted_answer=None, last_benchmark_run=None, stale=False,
                    coverage_pct={}, measurement="measured", token_coverage_pct=coverage)

    rows = [
        profile("oa.standard", 2, 0.42, 120.0, 100.0),
        profile("cc.standard", 1, 0.0, 2.0, 0.0),
        profile("ga.standard", 1, 1.0, None, None),
    ]
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda db, workspace, profiles, **_: rows)
    assert main(["profile", "stats"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["PROFILE", "N", "P50", "OUT/ASK", "TOK%"]
    for dropped in ("CACHE%", "IN/ASK", "OK%", "POOL/OK", "BENCH", "STALE"):
        assert dropped not in lines[0].split()
    assert [line.split() for line in lines[1:-1]] == [
        ["oa.standard", "2", "<1s", "120", "100%"],
        ["cc.standard", "1", "0s", "2", "0%"],
        ["ga.standard", "1", "1s", "-", "-"],
    ]
    assert lines[-1] == PROFILE_STATS_LEGEND

    empty_rows = [profile("oa.standard", 0, None, None, None)]
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda db, workspace, profiles, **_: empty_rows)
    assert main(["profile", "stats"]) == 0
    empty_lines = capsys.readouterr().out.splitlines()
    assert [line.split() for line in empty_lines] == [["PROFILE", "N"], ["oa.standard", "0"]]
    assert PROFILE_STATS_LEGEND not in "\n".join(empty_lines)


def test_old_bridge_read_and_additive_outcome_migration(old_bridge):
    from peerhub.extensions.profile_stats import _ask_rows

    conn = old_bridge
    before = conn.execute("SELECT * FROM records").fetchone()
    row = next(iter(_ask_rows(conn, None, include_launch_options=True)))
    assert row["outcome"] == "unknown" and row["execution_metadata"] is None
    for outcome in ("accepted", "retried", "rejected"):
        ask_budgets.install_ask_metrics(conn)  # initialization is safe to repeat
        conn.execute("INSERT INTO bridge_ask_outcomes(record_id,outcome,marked_at) VALUES ('ask-id',?,'today')", (outcome,))
        assert next(iter(_ask_rows(conn, None)))["outcome"] == outcome
    assert conn.execute("SELECT * FROM records").fetchone() == before
    assert conn.execute("SELECT COUNT(*) FROM bridge_ask_outcomes").fetchone()[0] == 3
    with pytest.raises(sqlite3.IntegrityError, match="append only"):
        conn.execute("UPDATE bridge_ask_outcomes SET outcome='accepted'")


def _pool_delta_with_other(conn, reset=100, other=None, other_call_started=None):
    """Record the delta of ask 'd' (call 19-35, readings at 20 and 30) beside an optional other cx call."""
    ask_budgets.install_ask_metrics(conn)
    conn.execute("INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
                 "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at) "
                 "VALUES ('session','s','cx','cx','ext',1,'adapter:cx:v1','binding',1,'ACTIVE',10,10)")
    conn.execute("INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
                 "claim_generation,session_handle) VALUES ('d',1,'s','cx','ask-id',1,1,'NOT_STARTED',1,'session')")
    pool = "quota:cx:X-7D"

    def evidence(delivery, kind, detail):
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES (?,'s','cx',?,?)",
                     (delivery, kind, json.dumps(detail)))

    evidence("d", "about_to_invoke", {"invocation_no": 1, "quota_invoked_at": 15, "quota_pools": [pool]})
    evidence("d", "session_call", {"started_at": 19})
    if other is not None:
        invoked_at, terminal_at, launch_limit = other
        conn.execute("INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
                     "claim_generation,terminal_at) VALUES ('other',2,'other','cx','other-prompt',1,1,'NOT_STARTED',1,?)",
                     (terminal_at,))
        conn.execute("INSERT INTO bridge_invocations(delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                     "VALUES ('other',1,'other','cx',1)")
        marker = {"invocation_no": 1, "quota_pools": [pool]}
        if invoked_at is not None:
            marker["quota_invoked_at"] = invoked_at
        evidence("other", "about_to_invoke", marker)
        if other_call_started is not None:
            evidence("other", "session_call", {"started_at": other_call_started})
        if launch_limit is not None:
            evidence("other", "launch_reserved", {"invocation_no": 1, "limit_seconds": launch_limit})

    for observed, left, window in ((20, 0.8, 100), (30, 0.6, reset)):
        iso = datetime.fromtimestamp(observed, timezone.utc).isoformat()
        conn.execute("INSERT INTO observations(observation_id,subject_ref,resource_pool_ref,kind,source,state,payload_json,"
                     "observed_at,captured_at,effective_at_us) VALUES (?,'cx',?,'quota','test','MEASURED',?,?,?,?)",
                     (str(observed), pool, json.dumps(dict(remaining_fraction=left, window_started_at=1, resets_at=window)),
                      iso, iso, observed * 1_000_000))
    ask_budgets.record_ask_pool_delta(conn, conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id='d'").fetchone(), 35)
    return conn.execute("SELECT delta_pp,before_id,after_id FROM bridge_ask_pool_deltas").fetchone()


def _assert_delta(result, expected):
    if expected is None:
        assert result is None
    else:
        assert tuple(result) == (pytest.approx(expected), "20", "30")


@pytest.mark.parametrize(("overlap", "reset", "expected"), [(False, 100, 20), (True, 100, None), (False, 200, None)])
def test_quota_writer_checks_other_invocations_and_reset_evidence(old_bridge, overlap, reset, expected):
    other = (22, "1970-01-01T00:00:25Z", None) if overlap else None
    _assert_delta(_pool_delta_with_other(old_bridge, reset, other), expected)


_LAUNCH_END = 5 + ask_budgets.ASK_LEASE_MARGIN_SECONDS


@pytest.mark.parametrize(("other", "expected"), [
    # #812: an orphan (no terminal_at) older than the age bound no longer blocks every later delta
    ((19 - ask_budgets.ORPHAN_COMPETITOR_SECONDS - 1, None, None), 20),
    ((10, None, None), None),  # an orphan inside the age bound may still be running
    ((19 - _LAUNCH_END - 1, None, 5), 20),  # past its recorded launch deadline, though inside the age bound
    ((10, None, 5), None),  # inside its recorded launch deadline
    ((-1e6, "1970-01-01T00:00:25Z", 5), None),  # terminal_at still decides a finished call
    ((10, "1970-01-01T00:00:18Z", None), 20),
])
def test_quota_writer_bounds_calls_without_terminal_evidence(old_bridge, other, expected):
    _assert_delta(_pool_delta_with_other(old_bridge, other=other), expected)


@pytest.mark.parametrize(("call_started", "expected"), [
    (19 - ask_budgets.ORPHAN_COMPETITOR_SECONDS - 1, 20),  # dated by its session call: past the age bound
    (10, None),  # dated inside the age bound: it may still be running
    (None, None),  # no time evidence at all: it still blocks
])
def test_quota_writer_dates_a_legacy_marker_without_quota_invoked_at(old_bridge, call_started, expected):
    # #1226: 0 rows in the 2026-12-19 store. An uncertain delivery whose marker predates `quota_invoked_at` had no start,
    # so it never ended and blocked every later delta of its provider.
    _assert_delta(_pool_delta_with_other(old_bridge, other=(None, None, None), other_call_started=call_started), expected)


class ScriptedCodex(FakeRuntimeTarget):
    runtime_kind = "cx"

    def __init__(self):
        super().__init__(fingerprint="adapter:cx:v1", binding="cx.standard/gpt-6-luna/low")

    def session_binding(self):
        return {"profile": "cx.standard", "model": "gpt-6-luna", "effort": "low", "writable": False}


def test_outcome_corrections_migrate_old_store_without_changing_ask(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    db = tmp_path / "core.db"
    runtime = ScriptedCodex().script_deliver(("started", "first"), ("terminal", {"response": "ok"}))
    first = ask(db, "cx", "question", request_id="recorded", runtime=runtime)
    ask_id = first["requested_record_id"]
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE bridge_ask_outcomes")
        conn.execute("DROP TABLE bridge_ask_pool_deltas")
        old_version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert main(["--db", str(db), "profile", "stats", "--json"]) == 0
    row = next(row for row in json.loads(capsys.readouterr().out)["profiles"] if row["profile"] == "cx.standard")
    assert row["n"] == 1 and row["outcomes"] == {"unknown": 1, "accepted": 0, "rejected": 0, "retried": 0}
    for outcome in ("accepted", "retried", "rejected"):
        assert main(["--db", str(db), "outcome", ask_id, outcome]) == 0
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == old_version
        assert conn.execute("SELECT outcome FROM bridge_ask_outcomes ORDER BY seq").fetchall() == [
            ("accepted",), ("retried",), ("rejected",)]
    assert ask(db, "cx", "question", request_id="recorded", runtime=ScriptedCodex())["response"] == "ok"
    capsys.readouterr()
    assert main(["--db", str(db), "profile", "stats", "--json"]) == 0
    row = next(row for row in json.loads(capsys.readouterr().out)["profiles"] if row["profile"] == "cx.standard")
    assert row["n"] == 1 and row["outcomes"]["rejected"] == 1


def test_stream_budget_warning_precedes_only_a_resumed_invocation(tmp_path, monkeypatch):
    from peerhub.extensions.adapters.telemetry import parse_provider_usage

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    (tmp_path / ".peerhub" / "config").mkdir(parents=True)  # #502: the budget counts resumed turns only
    (tmp_path / ".peerhub" / "config" / "models.toml").write_text("[stream_budget]\nresumed_turns = 1\n", encoding="utf-8")
    db = tmp_path / "core.db"
    runtime = ScriptedCodex()
    usage = parse_provider_usage("cx", '{"type":"turn.completed","usage":{"input_tokens":128000,"cached_input_tokens":0}}')
    runtime.script_deliver(("started", "first"), ("terminal", {
        "response": "ok", "vendor_session": {"id": "native-first"}, "provider_telemetry": usage,
    }))
    events = []
    options = dict(db_path=db, peer_id="cx", stream_id="work", workspace=tmp_path, runtime=runtime,
                   on_stream_budget=lambda: events.append("warning"))
    assert ask(prompt="first", **options)["session"]["mode"] == "fresh"
    assert events == []
    usage = parse_provider_usage("cx", '{"type":"turn.completed","usage":{"input_tokens":256000,"cached_input_tokens":0}}')
    runtime.script_deliver(("call", lambda: events.append("invoked")), ("started", "second"), ("terminal", {
        "response": "ok", "provider_telemetry": usage,
    }))
    assert ask(prompt="second", **options)["session"]["mode"] == "resumed"
    assert events == ["invoked"]
    runtime.script_deliver(("call", lambda: events.append("invoked")), ("started", "third"), ("terminal", {"response": "ok"}))
    assert ask(prompt="third", allow_heavy=True, **options)["session"]["mode"] == "resumed"  # past the budget
    assert events == ["invoked", "warning", "invoked"]
    assert ask(prompt="fourth", fresh=True, **options)["session"]["mode"] == "fresh"
    assert events == ["invoked", "warning", "invoked"]


def test_profile_check_uses_catalog_evidence_and_measurement_age(monkeypatch, capsys):
    from peerhub.extensions import profile_stats

    from peerhub.extensions.adapters.profiles import packaged_profile_layer

    model = packaged_profile_layer()["profiles"]["cx.standard"]["model"]
    monkeypatch.setattr(profile_stats, "_installed_version", lambda *_: (None, "test unavailable"))
    monkeypatch.setattr(profile_stats, "_installed_catalog",
                        lambda provider, workspace: ({model: None}, None) if provider == "cx" else ({}, "test unavailable"))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda db, workspace, profiles, **_: [
        {"profile": p["profile"], "last_measured_at": "2001-01-01T00:00:00Z", "stale": False} for p in profiles
    ])
    assert main(["profile", "check", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert "cx.effort" in result["missing_models"]
    assert "cx.standard" not in result["missing_models"]
    assert "cc.standard" in result["measurement_overdue"]


def test_profile_check_reports_unknown_catalog_without_an_all_clear(monkeypatch, capsys):
    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "_installed_version", lambda *_: (None, "test unavailable"))
    monkeypatch.setattr(profile_stats, "_installed_catalog", lambda *_: ({}, "test unavailable"))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda db, workspace, profiles, **_: [
        {"profile": p["profile"], "last_measured_at": "2099-01-01T00:00:00Z", "stale": False} for p in profiles
    ])
    assert main(["profile", "check", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["catalog_status"] == {"cx": "UNKNOWN", "ag": "UNKNOWN"}
    assert result["missing_models"] == {}

    assert main(["profile", "check"]) == 0
    text = capsys.readouterr().out
    assert "UNKNOWN" in text and "PARTIAL:" in text
    assert "OK:" not in text


def test_stats_marks_changed_bindings_and_reads_latest_benchmark(monkeypatch):
    from io import StringIO
    from pathlib import Path
    from peerhub.extensions import profile_stats
    from peerhub.extensions.adapters.profiles import list_profiles

    workspace = Path.cwd()
    profile = next(p for p in list_profiles(workspace, include_meta=True) if p["profile"] == "cx.standard")
    monkeypatch.setattr(profile_stats, "ask_measurements", lambda db, **_: iter([]))
    monkeypatch.setattr(Path, "glob", lambda self, suffix: [self / "results.jsonl"])
    monkeypatch.setattr(Path, "open", lambda self, **opts: StringIO(
        '{"profile":"cx.standard","model":"gpt-old","effort":"low","finished_at":"2026-11-18T00:00:00Z"}\n'
        '{"profile":"cx.standard","model":"gpt-6-luna","effort":"low","finished_at":"2026-11-17T00:00:00Z"}\n'
        '{'
    ))
    row, = profile_stats.read_profile_stats("unused.db", workspace, [profile], since="2026-12-01T00:00:00+00:00")
    assert row["stale"] is True and row["n"] == 0
    assert row["last_measured_at"] == row["last_benchmark_run"] == "2026-11-18T00:00:00Z"
    unmeasured = {**profile, "fields": {**profile["fields"], "measurement": {"value": "unmeasured"}}}
    row, = profile_stats.read_profile_stats("unused.db", workspace, [unmeasured], since="2026-12-01T00:00:00+00:00")
    assert row["measurement"] == "unmeasured"  # no benchmark of the configured binding, no ask in the period
    monkeypatch.setattr(Path, "open", lambda self, **opts: StringIO(json.dumps(
        {"profile": "cx.standard", "model": row["model"], "effort": row["effort"], "finished_at": "2026-11-18T00:00:00Z"})))
    row, = profile_stats.read_profile_stats("unused.db", workspace, [unmeasured], since="2026-12-01T00:00:00+00:00")
    assert row["measurement"] == "measured" and row["stale"] is False


@pytest.mark.parametrize("json_mode", [False, True])
def test_profile_list_keeps_catalog_when_telemetry_fails(monkeypatch, capsys, json_mode):
    from peerhub.extensions import profile_stats
    from peerhub.core.store import StorageCorruptError

    def unreadable(db, **_):
        raise StorageCorruptError("unreadable telemetry")

    monkeypatch.setattr(profile_stats, "ask_measurements", unreadable)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", "unused-profile-dir")
    flags = ["--json"] if json_mode else []
    assert main(["profile", "list", *flags]) == 0
    output = capsys.readouterr()
    if json_mode:
        catalog = json.loads(output.out)
        assert catalog["known_models"] and catalog["profiles"]
        assert all(p["stats"] == {"n": None, "stale": None} for p in catalog["profiles"])
    else:
        assert "cx.effort" in output.out and "unavailable" in output.out
    assert main(["profile", "stats", *flags]) == 4
    assert "unreadable telemetry" in capsys.readouterr().err


def test_receipt_and_query_file_warning(monkeypatch, capsys):
    from pathlib import Path
    from peerhub.extensions import profile_stats
    from peerhub.extensions import ask as ask_module

    query = b"a" * (64 * 1024 + 1)
    monkeypatch.setattr(Path, "read_bytes", lambda self: query)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    monkeypatch.delenv("PEERHUB_NO_RECEIPT", raising=False)

    def fake_ask(db, peer, prompt, **options):
        assert prompt == query.decode()
        from peerhub.extensions.runtime_contract import reply_evidence

        return {"status": "delivered", "response": "ok", "certainty": "TERMINAL",
                "record_id": "ask-id", "requested_record_id": "ask-id",
                **reply_evidence(terminal=True, answer_loss=False)}

    monkeypatch.setattr(ask_module, "ask", fake_ask)
    monkeypatch.setattr(profile_stats, "ask_measurements", lambda db, ask_id: iter([{
        "profile": "cx.standard", "wall_seconds": 0, "input_tokens": 0,
    }]))
    argv = ["--db", "unused.db", "ask", "cx", "--query-file", "query.txt"]
    assert main(argv) == 0
    stderr = capsys.readouterr().err.splitlines()
    assert len(stderr) == 2 and "paths or a diff" in stderr[0]
    assert stderr[1].startswith("ask-id - cx.standard - 0") and "tokens 0/-/-" in stderr[1]
    assert main(argv + ["--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err.splitlines() == stderr[:1]
    assert json.loads(captured.out)["stderr"] == stderr[0]
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("sys.stderr.isatty", lambda: False)
    assert main(argv) == 0
    assert len(capsys.readouterr().err.splitlines()) == 1
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    monkeypatch.setenv("PEERHUB_NO_RECEIPT", "1")
    assert main(argv) == 0
    assert len(capsys.readouterr().err.splitlines()) == 1


@pytest.mark.parametrize(("tty", "json_mode", "quiet", "expected"), [
    (True, False, False, True), (False, False, False, False),
    (True, True, False, False), (True, False, True, False),
])
def test_ask_alias_notice_uses_receipt_policy(monkeypatch, capsys, tty, json_mode, quiet, expected):
    from peerhub.extensions.adapters import profiles
    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
    from peerhub.extensions.runtime_contract import PrespawnError
    from peerhub.extensions.adapters.profiles import reset_deprecation_notices

    def fail_policy(self):
        raise PrespawnError("offline policy stop")

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", "unused-profile-dir")
    monkeypatch.setenv("PEERHUB_NO_RECEIPT", "1" if quiet else "0")
    monkeypatch.setattr("sys.stderr.isatty", lambda: tty)
    monkeypatch.setattr(CliRuntimeTarget, "validate_execution_policy", fail_policy)
    load_layers = profiles._load_layers
    monkeypatch.setattr(profiles, "_load_layers", lambda workspace: [
        *load_layers(workspace), ("workspace", {"profiles": {"cx.review_alias": {"alias_of": "cx.effort"}}}),
    ])
    reset_deprecation_notices()
    argv = ["--db", str(Path(tempfile.gettempdir()) / f"peerhub-{uuid4().hex}" / "unused.db"), "ask", "cx", "question", "--profile", "cx.review_alias"]
    assert main(argv + (["--json"] if json_mode else [])) == 1
    assert ("cx.review_alias is deprecated" in capsys.readouterr().err) is expected


@pytest.mark.parametrize(("turns", "warn"), [(None, False), (11, False), (12, True)])
def test_stream_budget_uses_resumed_turns(turns, warn):
    assert ask_budgets.stream_budget_exceeded(turns, 12) is warn


def test_stream_budget_ignores_the_former_prompt_tokens_key(tmp_path, monkeypatch):
    from peerhub.extensions.adapters.profiles import stream_budget
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    config = tmp_path / ".peerhub" / "config"
    config.mkdir(parents=True)
    (config / "models.toml").write_text("[stream_budget]\nprompt_tokens = 1\nresumed_turns = 3\n", encoding="utf-8")
    assert stream_budget(tmp_path) == 3


def _cumulative(kind: str, **normalized: int) -> dict:
    return {"provider_kind": kind, "usage": {"scope": "session_cumulative", "coverage": {"state": "MEASURED"},
                                             "normalized": normalized}}


def test_ag_prompt_adds_cached_input_because_agy_input_excludes_it():
    # #502: stored agy runs report cached_input_tokens above input_tokens, so the prompt is their sum.
    turn1 = _cumulative("ag", provider_input_tokens=11154, cached_input_tokens=0, output_tokens=370)
    turn2 = _cumulative("ag", provider_input_tokens=22200, cached_input_tokens=11194, output_tokens=724)
    tokens = ask_budgets.ask_tokens(turn2, turn1)
    assert (tokens["input_tokens"], tokens["prompt_tokens"], tokens["cache_read_tokens"]) == (22240, 22240, 11194)
    from peerhub.extensions.profile_stats import cache_share
    assert cache_share(tokens["cache_read_tokens"], tokens["prompt_tokens"]) == pytest.approx(50.3, abs=0.1)
    cx = ask_budgets.ask_tokens(_cumulative("cx", provider_input_tokens=100, cached_input_tokens=90, output_tokens=1),
                                _cumulative("cx", provider_input_tokens=0, cached_input_tokens=0, output_tokens=0))
    assert cx["prompt_tokens"] == 100  # cx input already includes cached input


@pytest.mark.parametrize(("mode", "expected"), [("fresh", 11154), ("resumed", None)])
def test_first_delivery_of_a_fresh_session_counts_its_cumulative_usage(mode, expected):
    # #502: most asks open a fresh session, and its first delivery has no previous delivery to subtract.
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE bridge_deliveries (delivery_id TEXT, seq INTEGER, stream_id TEXT, peer_id TEXT, "
                     "session_handle TEXT, session_snapshot_json TEXT)")
        conn.execute("INSERT INTO bridge_deliveries VALUES ('d1', 1, 's', 'ag', 'h1', ?)", (json.dumps({"mode": mode}),))
        telemetry = _cumulative("ag", provider_input_tokens=11154, cached_input_tokens=0, output_tokens=370)
        assert ask_budgets.ask_delivery_tokens(conn, "d1", telemetry)["prompt_tokens"] == expected


@pytest.mark.parametrize("before", [(900, 800, 70), (100, 50, 5)], ids=["counters_fall", "counters_rise"])
def test_old_resumed_cc_row_counts_its_own_ask(before):
    # A stored cc row labelled session_cumulative holds one ask, so the previous delivery is not subtracted.
    def row(input_tokens, cache_read, output):
        return _cumulative("cc", uncached_input_tokens=input_tokens, cache_read_input_tokens=cache_read,
                           cache_creation_input_tokens=0, provider_input_tokens=input_tokens + cache_read,
                           output_tokens=output)

    tokens = ask_budgets.ask_tokens(row(300, 200, 20), row(*before))
    assert (tokens["input_tokens"], tokens["output_tokens"], tokens["cache_read_tokens"]) == (500, 20, 200)


def test_ag_prompt_is_unknown_when_either_cumulative_component_resets():
    # #502 review: deltas come first, so input falling 100 -> 50 is a reset, not 50 prompt tokens.
    before = _cumulative("ag", provider_input_tokens=100, cached_input_tokens=100, output_tokens=1)
    after = _cumulative("ag", provider_input_tokens=50, cached_input_tokens=200, output_tokens=2)
    tokens = ask_budgets.ask_tokens(after, before)
    assert (tokens["input_tokens"], tokens["prompt_tokens"], tokens["cache_read_tokens"]) == (None, None, 100)


def test_bridge_keeps_the_turn_limit_of_a_legacy_budget_pair(tmp_path):
    from tests.communication.harness.bridge import BridgeHarness
    bridge = BridgeHarness(tmp_path / "ws").new_bridge("legacy", stream_budget=(128_000, 12))
    assert bridge._stream_budget == 12


def test_monitor_ag_cache_share_adds_cached_input():
    # #502 review: the monitor USAGE and SESSIONS views agree with profile stats for agy.
    from peerhub.cli.monitor_sections import _input_excludes_cache, _usage_values
    telemetry = {"normalized": {"provider_input_tokens": 5000, "cached_input_tokens": 15000, "output_tokens": 10}}
    assert _usage_values(telemetry, _input_excludes_cache({"peer_id": "ag"})) == (5010, 20000, 15000)
    assert _usage_values(telemetry, _input_excludes_cache({"peer_id": "cx"})) == (5010, None, None)


def test_monitor_reads_the_provider_kind_of_an_aliased_ag_session():
    from peerhub.cli.monitor_sections import _input_excludes_cache
    assert _input_excludes_cache({"peer_id": "agy", "provider": "ag"})
