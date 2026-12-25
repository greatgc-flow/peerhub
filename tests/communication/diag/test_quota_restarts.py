"""Issue #546 quota facts, using sanitized captures and an in-memory observation store."""
import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from itertools import count
from uuid import uuid4

import pytest

from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.cli.view import render_plan, render_view
from peerhub.extensions import observation
from peerhub.extensions.diag import ReadonlyDiag
from peerhub.extensions.diag_read_model import dashboard_data, plan_data
from peerhub.extensions.monitor_queries import capacity_rows
from peerhub.extensions.monitor_quota import read_quota_groups
from peerhub.extensions.observation_model import (
    EvidenceState,
    Observation,
    epoch_to_iso,
    quota_projection_sample_count,
)
from peerhub.extensions.quota_restarts import (
    EARLY_RESTART_TOLERANCE_SECONDS,
    EARLY_RESTART_VISIBLE_SECONDS,
    RESTART_PROBE_ORDER_TOLERANCE_SECONDS,
    early_restarts_from_sql,
    read_early_restarts,
)


def epoch(iso):
    return int(datetime.fromisoformat(iso).timestamp())


WEEK = 7 * 24 * 60 * 60
REDEEMED = epoch("2026-12-01T08:37:38Z")
WITHOUT_CREDIT = epoch("2026-12-02T04:45:22Z")
PRIOR_START = epoch("2026-11-25T12:12:34Z")
QUOTA = "quota:cx:X-7D"
CREDIT = "credit:cx:reset"
SOURCE = "codex_app_server"
G_SHORT = "quota:ag:G-5H"
G_WEEK = "quota:ag:G-7D"
C_WEEK = "quota:cc:C-7D"
F_WEEK = "quota:cc:F-7D"


@pytest.fixture
def store():
    uri = f"file:quota-{uuid4().hex}?mode=memory&cache=shared"

    def connect(_=""):
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    with closing(connect()) as writer:
        writer.executescript(observation._DDL)  # pyright: ignore[reportPrivateUsage]
        for sql in observation._TRIGGERS:  # pyright: ignore[reportPrivateUsage]
            writer.execute(sql)
        writer.executemany("INSERT INTO resource_pools VALUES (?,?,?, '{}')",
                           [(QUOTA, "cx", "QUOTA"), (CREDIT, "cx", "ACCOUNT"), (G_SHORT, "ag", "QUOTA"),
                            (G_WEEK, "ag", "QUOTA"), (C_WEEK, "cc", "QUOTA"), (F_WEEK, "cc", "QUOTA")])
        return_diag = ReadonlyDiag(":memory:", connection_factory=connect)
        yield writer, return_diag


LIVE_UNTIL = epoch("2027-01-01T00:00:00Z")


def credit_payload(count, *, status="available", expires_at=LIVE_UNTIL, labels=None, extra=()):
    """The stored reset-credit payload: `count` credits with that status, plus any `extra` (label, status, expires_at)."""
    entries = [(label, status, expires_at) for label in (labels or [f"c{i}" for i in range(count)])] + list(extra)
    return {"available_count": count, "credits": [
        {"id_ref": label, "status": state, "granted_at": PRIOR_START, "expires_at": until} for label, state, until in entries]}


def captured(conn, at, *, start, left, credits=None, peer="cx", quota_state=EvidenceState.MEASURED,
             pool=QUOTA, span=WEEK, source=SOURCE):
    quota = {"window_started_at": start, "resets_at": start + span, "remaining_fraction": left}
    save(conn, at, peer, "quota", pool, quota if quota_state == EvidenceState.MEASURED else {}, quota_state, source=source)
    if credits is not None:
        save(conn, at, peer, "reset_credit", CREDIT, credits if isinstance(credits, dict) else credit_payload(credits))


_IDS = count()


def save(conn, at, peer, kind, pool, payload, state=EvidenceState.MEASURED, source=SOURCE):
    stamp = epoch_to_iso(at)
    observation.ObservationStore.append(conn, Observation(
        observation_id=f"reading-{next(_IDS)}", subject_ref=peer, kind=kind, resource_pool_ref=pool,
        payload=payload, state=state, source=source, observed_at=stamp, captured_at=stamp,
    ))


def snapshot(diag, now):
    report = diag.render(["resource_pools", "observations"], read_at=now, include_quota_samples=True)
    assert report.status == "OK", report.sections
    return report


def monitor(conn, now):
    groups, errors, statements = {}, {}, []
    conn.set_trace_callback(statements.append)
    try:
        read_quota_groups(conn, ["capacity"], groups, errors, now)
    finally:
        conn.set_trace_callback(None)
    assert not errors
    assert groups["capacity"]["status"] == "OK"
    assert len(statements) == 1, statements
    return {"read_at": now, "groups": groups, "selected_groups": ["capacity"]}


def restart_row(rendered):
    """The one early-restart row. The compact monitor wraps a fact at its fixed width, so a wrapped tail is rejoined."""
    rows = [row.strip() for row in rendered.splitlines()]
    index, = [i for i, row in enumerate(rows) if "restarted early" in row]
    return rows[index] if rows[index].endswith("Z") else f"{rows[index]} {rows[index + 1]}"


@pytest.mark.parametrize("credit_probe_offset", [0, -12, 12])
def test_observed_restarts_match_plan_dashboard_and_both_monitor_views(store, credit_probe_offset):
    conn, diag = store
    last_pre = epoch("2026-12-01T08:34:07Z")
    first_post = epoch("2026-12-01T08:37:37Z")
    captured(conn, last_pre, start=PRIOR_START, left=0)
    captured(conn, first_post, start=REDEEMED, left=1)
    save(conn, last_pre + credit_probe_offset, "cx", "reset_credit", CREDIT, credit_payload(1))
    save(conn, first_post + credit_probe_offset, "cx", "reset_credit", CREDIT, credit_payload(0))
    captured(conn, epoch("2026-12-01T08:41:07Z"), start=REDEEMED + 19, left=1, credits=0)
    captured(conn, epoch("2026-12-01T08:43:01Z"), start=REDEEMED + 18, left=1, credits=0)
    captured(conn, epoch("2026-12-01T08:53:33Z"), start=REDEEMED + 19, left=1, credits=0)
    captured(conn, epoch("2026-12-02T04:43:04Z"), start=REDEEMED + 18, left=.79, credits=0)
    captured(conn, epoch("2026-12-02T04:46:47Z"), start=WITHOUT_CREDIT, left=1, credits=0)
    captured(conn, epoch("2026-12-02T04:50:24Z"), start=WITHOUT_CREDIT, left=1, credits=0)

    for now, start, prior_reset, cause, before, line in (
        (epoch("2026-12-01T08:53:43Z"), REDEEMED, PRIOR_START + WEEK, "credit_used", 1,
         "cx X-7D restarted early 12-01 08:37:38Z (credit used); next reset 12-08 08:37:38Z"),
        (epoch("2026-12-02T04:50:34Z"), WITHOUT_CREDIT, REDEEMED + 18 + WEEK, "unexplained", 0,
         "cx X-7D restarted early 12-02 04:45:22Z (zero available in both captures); next reset 12-09 04:45:22Z"),
    ):
        report = snapshot(diag, now)
        frame = monitor(conn, now)
        expected = [
            {"peer": "cx", "pool": "X-7D", "resource_pool_ref": QUOTA, "previous_resets_at": prior_reset,
             "restarted_at": start, "next_resets_at": start + WEEK, "cause": cause,
             "credit_count_before": before, "credit_count_after": 0},
        ]
        assert plan_data(report, {})["early_restarts"] == expected
        assert dashboard_data(report)["early_restarts"] == expected
        assert frame["groups"]["capacity"]["data"]["early_restarts"] == expected
        for rendered in (
            render_plan(report, tz=timezone.utc), render_view(report, tz=timezone.utc, width=110),  # the zero-credit line is 103 columns
            render_grouped_frame(frame, view="plain", width=110, expand=False),
            render_grouped_frame(frame, view="rich", width=110, expand=True),
        ):
            assert restart_row(rendered) == line
    assert "cx reset credits: 0 available" in render_plan(report)
    assert plan_data(report, {}, peers=frozenset({"cc"}))["early_restarts"] == []
    assert EARLY_RESTART_VISIBLE_SECONDS == 24 * 60 * 60
    cutoff = WITHOUT_CREDIT + EARLY_RESTART_VISIBLE_SECONDS
    assert plan_data(snapshot(diag, cutoff), {})["early_restarts"] == []
    assert monitor(conn, cutoff)["groups"]["capacity"]["data"]["early_restarts"] == []
    frame["display_elapsed_seconds"] = cutoff - now
    assert "restarted early" not in render_grouped_frame(frame, view="plain", width=110)


def test_monitor_early_restart_does_not_rescan_history_per_capture(store):
    conn, _ = store
    now = REDEEMED + EARLY_RESTART_VISIBLE_SECONDS - 10
    cutoff = now - EARLY_RESTART_VISIBLE_SECONDS
    for index in range(2_000):
        captured(conn, cutoff - index - 1, start=PRIOR_START - WEEK, left=.5,
                 source=SOURCE if index % 2 == 0 else "other-source")
    # Use the highest capture sequence when predecessors share a timestamp at the cutoff.
    captured(conn, cutoff, start=PRIOR_START - WEEK, left=.5)
    captured(conn, cutoff, start=PRIOR_START, left=.5)
    captured(conn, REDEEMED, start=REDEEMED, left=.9)

    ticks = 0

    def limit_sql_work():
        nonlocal ticks
        ticks += 1
        return int(ticks >= 200)

    # Allow 200,000 VM instructions for the capacity statement, independent of wall time.
    conn.set_progress_handler(limit_sql_work, 1_000)
    try:
        frame = monitor(conn, now)
    finally:
        conn.set_progress_handler(None, 0)
    restart, = frame["groups"]["capacity"]["data"]["early_restarts"]
    assert (restart["restarted_at"], restart["previous_resets_at"]) == (REDEEMED, PRIOR_START + WEEK)


@pytest.mark.parametrize("indexed", [True, False], ids=["indexed", "without_index"])
def test_the_source_walk_reports_the_same_events_in_both_callers(store, indexed):
    conn, _ = store
    if not indexed:
        conn.execute("DROP INDEX IF EXISTS idx_obs_quota_source")
    now = WITHOUT_CREDIT + 3600
    cutoff = now - EARLY_RESTART_VISIBLE_SECONDS
    captured(conn, cutoff - 7200, start=PRIOR_START, left=.5, source="a-old-only")
    captured(conn, cutoff - 3600, start=PRIOR_START, left=.5, source="a-old-only")
    captured(conn, WITHOUT_CREDIT - 900, start=PRIOR_START, left=.5, source="b-recent-only")
    captured(conn, WITHOUT_CREDIT - 600, start=WITHOUT_CREDIT - 600, left=.9, source="b-recent-only")
    captured(conn, cutoff - 100, start=PRIOR_START, left=.5, source="c-both")
    captured(conn, WITHOUT_CREDIT, start=WITHOUT_CREDIT, left=.9, source="c-both")
    captured(conn, WITHOUT_CREDIT - 900, start=PRIOR_START, left=.5, peer="worker", pool=C_WEEK, source="y-other")
    captured(conn, WITHOUT_CREDIT - 300, start=WITHOUT_CREDIT - 300, left=.9, peer="worker", pool=C_WEEK, source="y-other")
    expected = [
        {"peer": peer, "pool": pool.rsplit(":", 1)[-1], "resource_pool_ref": pool, "previous_resets_at": PRIOR_START + WEEK,
         "restarted_at": start, "next_resets_at": start + WEEK, "cause": "unexplained",
         "credit_count_before": None, "credit_count_after": None}
        for peer, pool, start in (("cx", QUOTA, WITHOUT_CREDIT), ("worker", C_WEEK, WITHOUT_CREDIT - 300))
    ]
    pools = [("cx", QUOTA), ("cx", F_WEEK), ("worker", C_WEEK)]
    assert read_early_restarts(conn, pools, now * 1_000_000) == expected
    assert [event for row in capacity_rows(conn, now, include_restarts=True)
            for event in early_restarts_from_sql(row["subject_ref"], row["resource_pool_ref"], row["early_restarts"])] == expected
    source, = [row for row in conn.execute("PRAGMA table_info(observations)") if row["name"] == "source"]
    assert source["notnull"] == 1  # a NULL source would end the walk early


def sql_steps(conn, read):
    steps = 0

    def step():
        nonlocal steps
        steps += 1
        return 0

    conn.set_progress_handler(step, 1)
    try:
        read()
    finally:
        conn.set_progress_handler(None, 0)
    return steps


@pytest.mark.parametrize("newest", [
    {"window_started_at": WITHOUT_CREDIT, "resets_at": WITHOUT_CREDIT + WEEK, "remaining_fraction": .5},
    {"remaining_fraction": .5},
], ids=["unique_reset", "without_reset"])
@pytest.mark.parametrize("caller", ["read_early_restarts", "capacity_rows"])
def test_restart_and_sample_reads_do_not_grow_with_history(store, caller, newest):
    conn, _ = store
    now = WITHOUT_CREDIT + 3600
    save(conn, WITHOUT_CREDIT + 60, "cx", "quota", QUOTA, newest)
    reads = {"read_early_restarts": lambda: read_early_restarts(conn, [("cx", QUOTA)], now * 1_000_000),
             "capacity_rows": lambda: capacity_rows(conn, now, include_restarts=True)}
    steps = []
    for first, last in ((0, 2_000), (2_000, 6_000)):
        conn.execute("BEGIN")
        for index in range(first, last):
            captured(conn, now - EARLY_RESTART_VISIBLE_SECONDS - index - 1, start=PRIOR_START, left=.5)
        conn.execute("COMMIT")
        steps.append(sql_steps(conn, reads[caller]))
    assert steps[1] < steps[0] * 1.1, steps


@pytest.mark.parametrize("caller", ["read_early_restarts", "capacity_rows"])
def test_the_source_walk_and_predecessor_lookup_use_the_quota_source_index(store, caller):
    conn, _ = store
    now = WITHOUT_CREDIT + 3600
    captured(conn, WITHOUT_CREDIT, start=WITHOUT_CREDIT, left=.5)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        if caller == "capacity_rows":
            capacity_rows(conn, now, include_restarts=True)
        else:
            read_early_restarts(conn, [("cx", QUOTA)], now * 1_000_000)
    finally:
        conn.set_trace_callback(None)
    statement, = statements
    used = [row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + statement) if "idx_obs_quota_source" in row["detail"]]
    # The walk's first source, next source and predecessor, plus the capacity refill lookup.
    assert len(used) == (4 if caller == "capacity_rows" else 3), used
    assert any("source>?" in detail for detail in used), used
    assert any("source=?" in detail for detail in used), used


def test_sample_count_of_the_current_reset_window(store):
    conn, _ = store
    start = WITHOUT_CREDIT

    def count_of(pool, *readings):
        for at, payload in readings:
            save(conn, at, "cx", "quota", pool, payload)
        newest = conn.execute("SELECT MAX(capture_seq) FROM observations").fetchone()[0]
        return quota_projection_sample_count(conn, newest)

    window = {"window_started_at": start, "resets_at": start + WEEK}
    assert count_of(QUOTA, (start, {"remaining_fraction": .5})) == 0
    assert count_of(QUOTA, (start + 60, window)) == 1
    assert count_of(G_SHORT, (start, window), (start + 600, window)) == 2  # the older capture is at the window start
    bare = {"resets_at": start + WEEK}
    assert count_of(G_WEEK, (start - 2 * WEEK, bare), (start + 600, bare)) == 2  # no window start: all history counts
    assert count_of(C_WEEK, (start - 7200, window)) == 1  # captured over an hour before its own window start
    assert count_of(C_WEEK, (start - 600, window), (start + 60, window)) == 2  # a clock may be off by up to an hour
    conn.execute("INSERT INTO observations (observation_id, subject_ref, resource_pool_ref, kind, source, state, payload_json,"
                 " observed_at, effective_at_us) VALUES ('broken', 'cx', ?, 'quota', ?, 'MEASURED', '{', ?, ?)",
                 (F_WEEK, SOURCE, epoch_to_iso(start), start * 1_000_000))
    assert count_of(F_WEEK) == 0
    assert count_of(F_WEEK, (start + 60, window)) == 1


def test_opening_the_store_adds_the_quota_source_index_once(tmp_path):
    path = tmp_path / "observations.db"

    def schema(sql=""):
        with closing(sqlite3.connect(path)) as conn:
            if sql:
                conn.execute(sql)
            return (conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='idx_obs_quota_source'").fetchone()[0],
                    conn.execute("PRAGMA schema_version").fetchone()[0])

    observation.ObservationStore(path)
    assert schema("DROP INDEX IF EXISTS idx_obs_quota_source")[0] == 0
    observation.ObservationStore(path)
    upgraded = schema()
    assert upgraded[0] == 1
    observation.ObservationStore(path)
    assert schema() == upgraded


def test_plan_reports_unknown_without_credit_data_for_the_selected_family(store):
    conn, diag = store
    captured(conn, REDEEMED, start=PRIOR_START, left=.74, peer="worker")
    save(conn, REDEEMED, "cx", "reset_credit", CREDIT, {"available_count": 2})
    report = snapshot(diag, REDEEMED)
    peers = frozenset({"worker"})
    data = plan_data(report, {}, peers=peers)
    assert data["reset_credits"] == [{"subject_ref": "worker", "provider": "cx", "state": "UNKNOWN", "payload": {}}]
    assert "worker reset credits: unknown" in render_plan(report, peers=peers)
    assert "cx reset credits:" not in render_plan(report, peers=peers)
    assert "cx reset credits: 2 available (nearest expiry unknown)" in render_plan(report)
    assert "reset_credit_legend" not in plan_data(report, {}, peers=frozenset({"cc"}))
    assert "restarts the window at use" not in render_plan(report, peers=frozenset({"cc"}))


@pytest.mark.parametrize("peers", [frozenset({"codex"}), frozenset({"cx"})], ids=["alias", "kind"])
def test_a_configured_family_selected_by_its_alias_keeps_its_unknown_credit_row(store, peers):
    from peerhub.extensions.diag_read_model import plan_reset_credits

    conn, diag = store
    captured(conn, REDEEMED, start=PRIOR_START, left=.5, peer="cc", pool=C_WEEK)  # no cx reading at all
    report = snapshot(diag, REDEEMED)
    facts = {"cx.effort": {"pools": ["X-7D"]}}
    row = {"subject_ref": "cx", "provider": "cx", "state": "UNKNOWN", "payload": {}}
    assert plan_reset_credits(report, peers, facts)[0] == [row]  # `codex` is the alias of the configured kind `cx`
    assert plan_reset_credits(report, peers, facts, frozenset({"cx"}))[0] == [row]
    assert plan_reset_credits(report, frozenset({"claude"}), facts)[0] == []  # another family's selection adds none


def test_plan_preserves_credit_expiry_order_and_sanitized_fields(store):
    conn, diag = store
    first = epoch("2026-12-03T21:01:16Z")
    entries = [
        {"id_ref": f"fixture-{label}", "title": "Full reset", "reset_type": "codexRateLimits",
         "status": status, "granted_at": PRIOR_START, "expires_at": expires_at}
        for label, status, expires_at in (("used", "redeemed", first - 12), ("first", "available", first),
                                          ("last", "available", first + 40))
    ]
    captured(conn, REDEEMED, start=PRIOR_START, left=.75,
             credits={"available_count": 2, "credits": entries, "nearest_expires_at": first})
    report = snapshot(diag, REDEEMED + 1)
    data = plan_data(report, {})
    credit, = data["reset_credits"]
    assert credit["state"] == "MEASURED"
    assert credit["payload"]["available_count"] == 2 and credit["payload"]["nearest_expires_at"] == first
    assert credit["payload"]["credits"] == [
        {key: value for key, value in entry.items() if key != "id_ref"}
        | {"id_hash": hashlib.sha256(entry["id_ref"].encode()).hexdigest()[:12]}
        for entry in entries
    ]
    legend, = data["reset_credit_legend"]
    displayed = render_plan(report)
    assert "cx reset credits: 2 available (nearest expiry 2026-12-03 21:01:16Z)" in displayed
    # #877 e301: the reset-credit note wraps at the plan width instead of running past it
    assert " ".join(legend.split()) in " ".join(displayed.split())
    assert "next reset = use time + window length (X-7D, 2026-12-01 capture, #546)" in legend
    assert len(legend) > 100 and max(map(len, displayed.splitlines())) <= 100
    assert "expiry 2026-12-03 21:01:16Z" in render_view(report, tz=timezone.utc)
    frame = monitor(conn, REDEEMED + 1)
    for expand in (False, True):
        output = render_grouped_frame(frame, view="plain", expand=expand, width=110)
        assert "cx reset credits: 2" in output and "2026-12-03 21:01:16Z" in output
    later = snapshot(diag, REDEEMED + 2 * 60 * 60)
    stale, = plan_data(later, {})["reset_credits"]
    assert stale["state"] == "STALE" and stale["payload"] == credit["payload"]
    assert "cx reset credits: unknown" in render_plan(later)


def test_credit_use_requires_consecutive_matching_captures(store):
    conn, diag = store
    before = WITHOUT_CREDIT - EARLY_RESTART_VISIBLE_SECONDS - 30
    save(conn, before - RESTART_PROBE_ORDER_TOLERANCE_SECONDS - 1, "cx", "reset_credit", CREDIT, credit_payload(2))
    captured(conn, before, start=PRIOR_START, left=.79, credits=1)
    save(conn, WITHOUT_CREDIT + 60, "cx", "reset_credit", CREDIT, credit_payload(0), source="other-probe")
    save(conn, WITHOUT_CREDIT + 60, "worker", "reset_credit", CREDIT, credit_payload(0))
    captured(conn, WITHOUT_CREDIT + 60, start=WITHOUT_CREDIT, left=1)
    out_of_range = WITHOUT_CREDIT + 60 + RESTART_PROBE_ORDER_TOLERANCE_SECONDS + 1
    save(conn, out_of_range, "cx", "reset_credit", CREDIT, credit_payload(0))
    report = snapshot(diag, out_of_range + 1)
    event, = plan_data(report, {})["early_restarts"]
    assert event["cause"] == "unexplained" and event["credit_count_before"] == 1 and event["credit_count_after"] is None
    assert "(cause unknown)" in render_plan(report)


def test_on_schedule_reset_and_inconclusive_pool_capture_do_not_show_early_restart(store):
    conn, diag = store
    captured(conn, WITHOUT_CREDIT - 140, start=WITHOUT_CREDIT - WEEK, left=.5, credits=1)
    captured(conn, WITHOUT_CREDIT + 60, start=WITHOUT_CREDIT, left=1, credits=0)
    captured(conn, WITHOUT_CREDIT + 70, start=WITHOUT_CREDIT, left=1, quota_state=EvidenceState.UNKNOWN)
    captured(conn, WITHOUT_CREDIT + 100, start=WITHOUT_CREDIT + 85, left=1, credits=0)
    report = snapshot(diag, WITHOUT_CREDIT + 110)
    assert plan_data(report, {})["early_restarts"] == []


def test_rolling_idle_anchor_requires_a_credit_drop_to_show_a_restart(store):
    conn, diag = store
    advance = EARLY_RESTART_TOLERANCE_SECONDS + 1
    captured(conn, REDEEMED - advance, start=REDEEMED - advance, left=1, credits=1)
    captured(conn, REDEEMED, start=REDEEMED, left=1, credits=1)
    assert plan_data(snapshot(diag, REDEEMED), {})["early_restarts"] == []
    captured(conn, REDEEMED + advance, start=REDEEMED + advance, left=1, credits=0)
    event, = plan_data(snapshot(diag, REDEEMED + advance), {})["early_restarts"]
    assert event["restarted_at"] == REDEEMED + advance and event["cause"] == "credit_used"


@pytest.mark.parametrize(("before", "after", "cause", "text"), [
    (credit_payload(1), credit_payload(0, extra=[("c0", "redeemed", LIVE_UNTIL)]), "credit_used", "credit used"),
    (credit_payload(1), credit_payload(0), "credit_used", "credit used"),  # gone while its expiry was still ahead
    (credit_payload(1, expires_at=WITHOUT_CREDIT - 100), credit_payload(0, extra=[("c0", "expired", WITHOUT_CREDIT - 100)]),
     "unexplained", "count fell, no redemption seen"),  # the credit expired: a count drop, not a redemption
    (credit_payload(1, expires_at=WITHOUT_CREDIT - 100), credit_payload(0), "unexplained", "count fell, no redemption seen"),
    ({"available_count": 1}, {"available_count": 0}, "unexplained", "count fell, no redemption seen"),  # a count alone is no evidence
    (credit_payload(0), credit_payload(0), "unexplained", "zero available in both captures"),
], ids=["redeemed_status", "gone_before_expiry", "expired_status", "expired_absent", "count_only", "zero_zero"])
def test_a_credit_drop_is_used_only_with_redemption_evidence(store, before, after, cause, text):
    conn, diag = store
    captured(conn, WITHOUT_CREDIT - 300, start=PRIOR_START, left=.5, credits=before)
    captured(conn, WITHOUT_CREDIT + 20, start=WITHOUT_CREDIT, left=1, credits=after)
    report = snapshot(diag, WITHOUT_CREDIT + 30)
    event, = plan_data(report, {})["early_restarts"]
    assert event["cause"] == cause
    assert f"({text})" in render_plan(report)


def test_an_interleaved_source_does_not_hide_a_restart_seen_by_another(store):
    conn, diag = store
    now = WITHOUT_CREDIT + 3600
    # Source A saw the restart; source B reported in between each of A's captures and has not seen it yet.
    captured(conn, now - 25 * 3600, start=PRIOR_START, left=.5, source="probe-a")
    captured(conn, now - 24 * 3600 - 1800, start=PRIOR_START, left=.5, source="probe-b")
    captured(conn, now - 1800, start=WITHOUT_CREDIT, left=1, source="probe-a")
    captured(conn, now - 1200, start=PRIOR_START, left=.4, source="probe-b")
    event, = plan_data(snapshot(diag, now), {})["early_restarts"]
    assert event["restarted_at"] == WITHOUT_CREDIT and event["next_resets_at"] == WITHOUT_CREDIT + WEEK
    assert monitor(conn, now)["groups"]["capacity"]["data"]["early_restarts"] == [event]


@pytest.mark.parametrize(("pool", "span", "captures"), [
    (G_SHORT, 5 * 3600, [
        ("2026-12-01T23:38:58Z", "2026-12-01T23:39:04Z", 1),
        ("2026-12-01T23:42:32Z", "2026-12-01T23:42:37Z", 1),
        ("2026-12-01T23:46:12Z", "2026-12-01T23:45:17Z", .9610259532928467),
        ("2026-12-01T23:47:45Z", "2026-12-01T23:45:17Z", .9406259059906006),
    ]),
    (G_WEEK, WEEK, [
        ("2026-12-01T06:32:58Z", "2026-12-01T06:33:03Z", 1),
        ("2026-12-01T06:36:28Z", "2026-12-01T06:36:33Z", 1),
        ("2026-12-01T06:39:59Z", "2026-12-01T06:39:33Z", .9999833106994629),
        ("2026-12-01T06:43:30Z", "2026-12-01T06:39:33Z", .989983320236206),
    ]),
])
def test_ag_idle_window_anchors_at_first_use_without_an_early_restart(store, pool, span, captures):
    conn, diag = store
    for at, start, left in captures:
        captured(conn, epoch(at), start=epoch(start), left=left, peer="ag", pool=pool, span=span, source="agy_cli_usage")
    now = epoch(captures[-1][0]) + 1
    assert plan_data(snapshot(diag, now), {})["early_restarts"] == []
    assert monitor(conn, now)["groups"]["capacity"]["data"]["early_restarts"] == []


def test_ag_short_window_scheduled_rollover_and_return_to_idle_are_not_early(store):
    conn, diag = store
    captures = [
        ("2026-12-02T04:43:08Z", "2026-12-01T23:45:17Z", .34898287057876587),
        ("2026-12-02T04:46:46Z", "2026-12-02T04:45:17Z", 1),
        ("2026-12-02T05:19:29Z", "2026-12-02T04:45:17Z", 1),
        ("2026-12-02T05:23:00Z", "2026-12-02T05:23:07Z", 1),
        ("2026-12-02T05:26:30Z", "2026-12-02T05:26:35Z", 1),
    ]
    for at, start, left in captures:
        captured(conn, epoch(at), start=epoch(start), left=left, peer="ag", pool=G_SHORT, span=5 * 3600, source="agy_cli_usage")
    now = epoch(captures[-1][0]) + 1
    assert plan_data(snapshot(diag, now), {})["early_restarts"] == []
    assert monitor(conn, now)["groups"]["capacity"]["data"]["early_restarts"] == []


def test_ag_used_weekly_window_refilled_days_early_is_still_reported(store):
    conn, diag = store
    captures = [
        ("2026-12-01T06:12:45Z", "2026-11-26T08:02:27Z", .04146739840507507),
        ("2026-12-01T06:15:24Z", "2026-12-01T06:15:30Z", 1),
        ("2026-12-01T06:18:55Z", "2026-12-01T06:19:00Z", 1),
    ]
    for at, start, left in captures:
        captured(conn, epoch(at), start=epoch(start), left=left, peer="ag", pool=G_WEEK, source="agy_cli_usage")
    now = epoch(captures[-1][0]) + 10
    expected, = plan_data(snapshot(diag, now), {})["early_restarts"]
    assert expected["restarted_at"] == epoch("2026-12-01T06:15:30Z") and expected["cause"] == "unexplained"
    assert monitor(conn, now)["groups"]["capacity"]["data"]["early_restarts"] == [expected]


@pytest.mark.parametrize(("pool", "prior_left"), [(C_WEEK, 0), (F_WEEK, .41)])
def test_cc_scheduled_weekly_rollover_and_minute_jitter_do_not_report_early(store, pool, prior_left):
    conn, diag = store
    captures = [
        ("2026-12-01T12:55:37Z", "2026-11-24T12:59:00Z", prior_left),
        ("2026-12-01T12:59:08Z", "2026-11-24T13:00:00Z", prior_left),
        ("2026-12-01T13:02:38Z", "2026-12-01T13:00:00Z", 1),
        ("2026-12-01T13:09:38Z", "2026-12-01T12:59:00Z", 1),
        ("2026-12-01T13:16:55Z", "2026-12-01T13:00:00Z", 1),
        ("2026-12-01T13:37:01Z", "2026-12-01T12:59:00Z", 1),
        ("2026-12-01T13:56:50Z", "2026-12-01T13:00:00Z", 1),
    ]
    for at, start, left in captures:
        captured(conn, epoch(at), start=epoch(start), left=left, peer="cc", pool=pool, source="claude_cli_usage")
    now = epoch(captures[-1][0]) + 1
    assert plan_data(snapshot(diag, now), {})["early_restarts"] == []
    assert monitor(conn, now)["groups"]["capacity"]["data"]["early_restarts"] == []


@pytest.mark.parametrize(("lead_seconds", "detection_delay", "reported"), [
    (-1, 0, False), (0, 0, False), (60, 0, False), (61, 0, True),
    (61, 1, False), (90, 91, False),
])
def test_early_restart_requires_a_margin_at_restart_and_at_first_confirmation(store, lead_seconds, detection_delay, reported):
    conn, diag = store
    assert EARLY_RESTART_TOLERANCE_SECONDS == 60
    captured(conn, WITHOUT_CREDIT - 300, start=WITHOUT_CREDIT + lead_seconds - WEEK, left=.61, credits=0)
    captured(conn, WITHOUT_CREDIT + detection_delay, start=WITHOUT_CREDIT, left=1, credits=0)
    now = WITHOUT_CREDIT + detection_delay + 1
    assert bool(plan_data(snapshot(diag, now), {})["early_restarts"]) is reported


def test_latest_restart_deduplicates_reporters_and_respects_plan_peer_filter(store):
    conn, diag = store
    for peer in ("cx", "mirror"):
        captured(conn, WITHOUT_CREDIT - 120, start=REDEEMED, left=.79, credits=0, peer=peer)
        captured(conn, WITHOUT_CREDIT + 60, start=WITHOUT_CREDIT, left=1, credits=0, peer=peer)
    now = WITHOUT_CREDIT + 65
    report = snapshot(diag, now)
    assert [e["peer"] for e in plan_data(report, {})["early_restarts"]] == ["cx"]
    assert [e["peer"] for e in plan_data(report, {}, peers=frozenset({"mirror"}))["early_restarts"]] == ["mirror"]
    assert [e["peer"] for e in monitor(conn, now)["groups"]["capacity"]["data"]["early_restarts"]] == ["cx"]
