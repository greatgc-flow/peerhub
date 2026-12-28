"""Per-ask token budgets, outcome schema and quota-delta attribution."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, cast

from peerhub._model_config import ASK_LEASE_MARGIN_SECONDS, ASK_USAGE_PHASES
from peerhub.core.models import iso_timestamp
from peerhub.core.peer_kinds import CLI_PEER_ALIASES
from peerhub.extensions.session_receipts import cumulative_meter_regressed, json_object, valid_observed_at
from peerhub.extensions.usage_normalization import usage_scope


ASK_METRIC_DDL = (
    """CREATE TABLE IF NOT EXISTS bridge_ask_outcomes (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, record_id TEXT NOT NULL REFERENCES records(record_id),
        outcome TEXT NOT NULL CHECK(outcome IN ('accepted','rejected','retried')), marked_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_ask_outcome_latest ON bridge_ask_outcomes(record_id,seq DESC)",
    """CREATE TRIGGER IF NOT EXISTS bridge_ask_outcomes_no_update BEFORE UPDATE ON bridge_ask_outcomes
        BEGIN SELECT RAISE(ABORT,'ask outcomes are append only'); END""",
    """CREATE TRIGGER IF NOT EXISTS bridge_ask_outcomes_no_delete BEFORE DELETE ON bridge_ask_outcomes
        BEGIN SELECT RAISE(ABORT,'ask outcomes are append only'); END""",
    """CREATE TRIGGER IF NOT EXISTS bridge_ask_outcomes_no_replace BEFORE INSERT ON bridge_ask_outcomes
        WHEN EXISTS(SELECT 1 FROM bridge_ask_outcomes WHERE seq=NEW.seq)
        BEGIN SELECT RAISE(ABORT,'ask outcomes are append only'); END""",
    """CREATE TABLE IF NOT EXISTS bridge_ask_pool_deltas (
        delivery_id TEXT PRIMARY KEY REFERENCES bridge_deliveries(delivery_id), pool_id TEXT NOT NULL,
        before_id TEXT NOT NULL, after_id TEXT NOT NULL,
        delta_pp REAL NOT NULL CHECK(delta_pp BETWEEN 0 AND 100))""",
)

# The prompt Record is the ask identity. An idempotent replay or a reconciled delivery
# never adds another ask to this cohort.
ASK_KEY_PREFIX = "ask:"


def is_ask_prompt(kind: str, key: object) -> bool:
    """#1308: whether a Record counts as an ask's own, however it was stored: a prompt with an ask key."""
    return kind == "prompt" and str(key).startswith(ASK_KEY_PREFIX)


ASK_PROMPT = f"r.kind='prompt' AND r.idempotency_key GLOB '{ASK_KEY_PREFIX}*'"
ASK_RECORD = (f"{ASK_PROMPT} AND json_type(r.metadata_json,'$.binding')='text' "
              "AND json_type(r.metadata_json,'$.runtime_kind')='text'")

# Legacy prompts can have non-text metadata values. Leave unclassified JSON
# for the Python guard, which also preserves the original mismatch messages.
_STREAM_PROMPT = (
    f"kind='prompt' AND idempotency_key GLOB '{ASK_KEY_PREFIX}*' AND "
    "CASE WHEN json_valid(metadata_json) AND json_valid(targets_json) THEN "
    "json_type(metadata_json,'$.binding') IS NOT NULL AND json_type(metadata_json,'$.runtime_kind') IS NOT NULL "
    "AND json_array_length(targets_json)>0 ELSE 1 END"
)
_STREAM_TARGET = (
    "CASE WHEN json_valid(targets_json) THEN CASE WHEN json_array_length(targets_json)=1 "
    r"AND json_type(targets_json,'$[0]')='text' AND instr(targets_json,'\u0000')=0 "
    "THEN json_extract(targets_json,'$[0]') END END"
)
STREAM_PEER_CONFLICTS_SQL = " UNION ALL ".join(
    f"SELECT targets_json,metadata_json,position FROM records WHERE stream_id=:stream AND {_STREAM_PROMPT} AND {_STREAM_TARGET} {bound}"
    for bound in ("IS NULL", "<:peer", ">:peer")
) + " ORDER BY position"

# Only well-formed, whole-second UTC timestamps can be ordered lexically.
# Unknown and legacy ends take their own index range and retain the Python fallback.
_CONFIRMED_END = (
    "CASE WHEN length(CAST(terminal_at AS BLOB))=20 "
    "AND terminal_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' "
    "AND substr(terminal_at,1,4)<>'0000' AND substr(terminal_at,12,2)<'24' "
    "AND date(substr(terminal_at,1,10),'+0 days')=substr(terminal_at,1,10) THEN terminal_at END"
)
WRITE_PATH_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS idx_records_ask_target ON records(stream_id,{_STREAM_TARGET},position) WHERE {_STREAM_PROMPT}",
    f"CREATE INDEX IF NOT EXISTS idx_bd_confirmed_end ON bridge_deliveries({_CONFIRMED_END})",
)


def install_ask_metrics(conn: sqlite3.Connection) -> None:
    for stmt in ASK_METRIC_DDL:
        conn.execute(stmt)


def _meter_fields(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def _scope(telemetry: Mapping[str, Any]) -> object:
    return usage_scope(str(telemetry.get("provider_kind")), _meter_fields(telemetry.get("usage")).get("scope"))


def _token_counts(telemetry: Mapping[str, Any]) -> dict[str, int | None]:
    usage = _meter_fields(telemetry.get("usage"))
    coverage = _meter_fields(usage.get("coverage"))
    normalized: Mapping[str, Any] = _meter_fields(usage.get("normalized")) if coverage.get("state") == "MEASURED" else {}
    cc = telemetry.get("provider_kind") == "cc"
    counts = {
        "input_tokens": normalized.get("uncached_input_tokens" if cc else "provider_input_tokens"),
        "output_tokens": normalized.get("output_tokens"),
        "cache_read_tokens": normalized.get("cache_read_input_tokens" if cc else "cached_input_tokens"),
        "cache_write_tokens": normalized.get("cache_creation_input_tokens" if cc else "cache_write_tokens"),
        # Normalization sums CC's three reported prompt counters. cx input already includes cached input,
        # so adding it again would double count.
        "prompt_tokens": normalized.get("provider_input_tokens"),
    }
    factor_payload = usage.get("factors")
    raw_factors = cast(Mapping[str, object], factor_payload).get("tokens") if isinstance(factor_payload, Mapping) else None
    factors: Mapping[str, int | None] = cast(Mapping[str, int | None], raw_factors) if isinstance(raw_factors, Mapping) else {}
    if _scope(telemetry) == "delivery" and factors.get("prompt") is not None:
        counts.update(prompt_tokens=factors.get("prompt"), cache_read_tokens=factors.get("cache_read"),
                      cache_write_tokens=factors.get("cache_write"))
    return {key: value if type(value) is int and value >= 0 else None for key, value in counts.items()}


def _ask_counts(telemetry: Mapping[str, Any], counts: dict[str, int | None]) -> dict[str, int | None]:
    """Use total provider input for each ask after checking the reported session deltas.

    agy's input excludes cached input (#502), so add both counters after taking their deltas.
    """
    if telemetry.get("provider_kind") != "ag":
        return {**counts, "input_tokens": counts["prompt_tokens"]}
    reported, cached = counts["input_tokens"], counts["cache_read_tokens"]
    whole = reported + cached if reported is not None and cached is not None else None
    return {**counts, "input_tokens": whole, "prompt_tokens": whole}


def ask_tokens(
    telemetry: Mapping[str, Any], previous: Mapping[str, Any] | None = None,
) -> dict[str, int | None]:
    """Convert measured delivery evidence into counters attributable to one ask."""
    scope = _scope(telemetry)
    counts = _token_counts(telemetry)
    if scope == "delivery":
        return _ask_counts(telemetry, counts)
    if (scope != "session_cumulative" or previous is None
            or _scope(previous) != scope
            or any(previous.get(key) != telemetry.get(key) for key in ("provider_kind", "handle", "generation"))):
        return dict.fromkeys(counts)
    baseline = _token_counts(previous)
    deltas: dict[str, int | None] = {}
    for key, value in counts.items():
        prior = baseline[key]
        deltas[key] = value - prior if value is not None and prior is not None and value >= prior else None
    return _ask_counts(telemetry, deltas)


def _previous_session_delivery(conn: sqlite3.Connection, delivery_id: str, *, strict: bool = False) -> str | None:
    scope = "p.stream_id=d.stream_id AND p.peer_id=d.peer_id"
    adjacent = (
        f"(p.session_handle=d.session_handle OR (p.session_handle IS NULL AND {scope})) "
        "AND p.seq<=d.seq AND p.delivery_id<>d.delivery_id"
        if strict else f"p.session_handle=d.session_handle AND {scope} AND p.seq<d.seq"
    )
    row = conn.execute(
        "SELECT p.delivery_id FROM bridge_deliveries d JOIN bridge_deliveries p "
        f"ON {adjacent} "
        "WHERE d.delivery_id=? ORDER BY p.seq DESC LIMIT 1",
        (delivery_id,)).fetchone()
    return row[0] if row else None


def _delivery_telemetry(conn: sqlite3.Connection, delivery_id: str | None, *,
                        read_object: Callable[[str | None], dict[str, Any]] = json_object) -> dict[str, Any]:
    if delivery_id is None:
        return {}
    row = conn.execute(
        "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='session_telemetry' ORDER BY seq DESC LIMIT 1",
        (delivery_id,)).fetchone()
    return read_object(row[0] if row else None)


def ask_delivery_tokens(
    conn: sqlite3.Connection, delivery_id: str | None, telemetry: Mapping[str, Any], *,
    read_object: Callable[[str | None], dict[str, Any]] = json_object,
) -> dict[str, int | None]:
    previous = None
    if delivery_id is not None and _scope(telemetry) == "session_cumulative":
        prior = _previous_session_delivery(conn, delivery_id)
        if prior is None and _session_mode(conn, delivery_id, read_object=read_object) == "fresh":
            return _ask_counts(telemetry, _token_counts(telemetry))  # #502: a fresh session starts at zero
        previous = _delivery_telemetry(conn, prior, read_object=read_object)
    return ask_tokens(telemetry, previous)


def read_phase_usage(conn: sqlite3.Connection, delivery_id: str) -> dict[str, Any] | None:
    """Read one attempt's meter under the durable delivery identity used for deduplication."""
    row = conn.execute(
        "SELECT d.attempt,r.metadata_json FROM bridge_deliveries d JOIN records r ON r.record_id=d.record_id "
        "WHERE d.delivery_id=?", (delivery_id,),
    ).fetchone()
    phase = json_object(row[1]).get("usage_phase") if row else None
    if phase not in ASK_USAGE_PHASES:
        return None
    counts = ask_delivery_tokens(conn, delivery_id, _delivery_telemetry(conn, delivery_id))
    total, cached = counts["input_tokens"], counts["cache_read_tokens"]
    meter = {"input_tokens": total, "cached_input_tokens": cached,
             "uncached_input_tokens": total - cached if total is not None and cached is not None and total >= cached else None,
             "output_tokens": counts["output_tokens"]}
    if counts["cache_write_tokens"] is not None:
        meter["cache_creation_input_tokens"] = counts["cache_write_tokens"]
    return {"phase": phase, "delivery_id": delivery_id, "attempt": row[0], "meter": meter}


_COHORT_DELIVERY = """
    SELECT d.seq,d.stream_id,d.peer_id,d.session_handle,d.session_generation,d.certainty,
           r.author_peer_id,h.runtime_kind,h.workspace_generation AS bound_epoch,
           CASE WHEN json_valid(r.metadata_json) THEN json_extract(r.metadata_json,'$.workspace_generation') END AS epoch,
           e.seq AS meter_seq,e.detail,e.certainty AS meter_certainty
    FROM bridge_deliveries d
    LEFT JOIN records r ON r.record_id=d.record_id AND r.stream_id=d.stream_id
    LEFT JOIN bridge_session_history h ON h.session_handle=d.session_handle AND h.stream_id=d.stream_id
        AND h.peer_id=d.peer_id AND h.session_generation=d.session_generation
    LEFT JOIN bridge_evidence e ON e.seq=(
        SELECT t.seq FROM bridge_evidence t WHERE t.delivery_id=d.delivery_id AND t.kind='session_telemetry'
        AND t.stream_id=d.stream_id AND t.peer_id=d.peer_id ORDER BY t.seq DESC LIMIT 1)
    WHERE d.delivery_id=?
"""


def _cohort_reading(row: sqlite3.Row, epoch: str | None) -> tuple[dict[str, Any], str | None]:
    telemetry = json_object(row["detail"])
    if not telemetry:
        return {}, "meter_gap"
    handle = telemetry.get("handle")
    generation = telemetry.get("generation")
    if (not row["session_handle"] or not isinstance(handle, str) or not handle
            or type(generation) is not int or type(row["session_generation"]) is not int):
        return {}, "legacy_unbound"
    if (handle != row["session_handle"] or generation != row["session_generation"]
            or row["runtime_kind"] != telemetry.get("provider_kind")):
        return {}, "foreign_session"
    if not epoch or not row["epoch"] or not row["bound_epoch"]:
        return {}, "unknown_epoch"
    if epoch != row["epoch"] or epoch != row["bound_epoch"]:
        return {}, "restore_boundary"
    raw_usage = telemetry.get("usage")
    usage = cast(dict[str, Any], raw_usage) if isinstance(raw_usage, dict) else {}
    raw_coverage = usage.get("coverage")
    coverage = cast(dict[str, object], raw_coverage) if isinstance(raw_coverage, dict) else {}
    if (row["certainty"] != "TERMINAL" or row["meter_certainty"] != "TERMINAL"
            or usage.get("scope") not in ("delivery", "session_cumulative")
            or not isinstance(usage.get("normalized"), dict) or coverage.get("state") != "MEASURED"):
        return {}, "meter_gap"
    return telemetry, None


def cohort_delivery_delta(
    conn: sqlite3.Connection, delivery_id: str, epoch: str | None,
) -> tuple[int | None, int | None, str | None]:
    """Read a bound delivery's meter without the budget reader's fresh zero baseline."""
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    try:
        current = cursor.execute(_COHORT_DELIVERY, (delivery_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc).startswith(("no such table:", "no such column:")):
            return None, None, "legacy_unbound"
        raise
    if current is None:
        return None, None, "meter_gap"
    telemetry, reason = _cohort_reading(current, epoch)
    if reason is not None:
        return None, None, reason
    if _scope(telemetry) == "delivery":
        counts = ask_tokens(telemetry)
    else:
        # Check potential gaps as well as the immediately preceding bound delivery.
        # An unbound attempt in this scope could have used the same session.
        if type(current["seq"]) is not int or current["seq"] <= 0:
            return None, None, "unknown_order"
        candidate = _previous_session_delivery(conn, delivery_id, strict=True)
        if candidate is None:
            return None, None, "no_baseline"
        prior = cursor.execute(_COHORT_DELIVERY, (candidate,)).fetchone()
        if prior is None:
            return None, None, "meter_gap"
        if type(prior["seq"]) is not int or not 0 < prior["seq"] < current["seq"]:
            return None, None, "unknown_order"
        if (prior["stream_id"], prior["peer_id"], prior["session_handle"]) != (
            current["stream_id"], current["peer_id"], current["session_handle"]
        ):
            return None, None, "meter_gap"
        previous, reason = _cohort_reading(prior, epoch)
        if reason is not None:
            return None, None, reason
        if not current["author_peer_id"] or current["author_peer_id"] != prior["author_peer_id"]:
            return None, None, "foreign_owner"
        if _scope(previous) != "session_cumulative":
            return None, None, "meter_gap"
        start, end = previous.get("observed_at"), telemetry.get("observed_at")
        if not (valid_observed_at(start) and valid_observed_at(end) and 0 <= start <= end
                and prior["meter_seq"] < current["meter_seq"]):
            return None, None, "unknown_order"
        if cumulative_meter_regressed(previous, telemetry):
            return None, None, "meter_regressed"
        counts = ask_tokens(telemetry, previous)
    input_tokens, output_tokens = counts["input_tokens"], counts["output_tokens"]
    if input_tokens is None or output_tokens is None:
        return None, None, "meter_gap"
    return input_tokens, output_tokens, None


def _session_mode(conn: sqlite3.Connection, delivery_id: str, *,
                  read_object: Callable[[str | None], dict[str, Any]] = json_object) -> object:
    row = conn.execute("SELECT session_snapshot_json FROM bridge_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
    return read_object(row[0] if row else None).get("mode")


def stream_budget_exceeded(turns: int | None, turn_limit: int) -> bool:
    return turns is not None and turns >= turn_limit


def resumed_ask_budget(conn: sqlite3.Connection, delivery_id: str, turn_limit: int) -> bool:
    row = conn.execute(
        "SELECT d.session_snapshot_json,s.reuse_count "
        "FROM bridge_deliveries d LEFT JOIN bridge_session_monitor_stats s ON s.session_handle=d.session_handle "
        "WHERE d.delivery_id=?", (delivery_id,)).fetchone()
    if row is None or json_object(row["session_snapshot_json"]).get("mode") != "resumed":
        return False
    return stream_budget_exceeded(row["reuse_count"], turn_limit)


@dataclass(frozen=True)
class QuotaReading:
    observation_id: str
    pool: str
    subject: str
    source: str
    observed: float
    captured: float
    remaining: float
    window_start: float
    reset: float


def comparable_pool_delta(before: QuotaReading, after: QuotaReading,
                          competitors: list[tuple[float | None, float | None]]) -> float | None:
    if ((before.pool, before.subject, before.source, before.window_start, before.reset)
            != (after.pool, after.subject, after.source, after.window_start, after.reset)
            or not 0 <= before.window_start <= before.observed < after.observed < before.reset
            or before.captured > after.captured
            or not 0 <= after.remaining <= before.remaining <= 1
            or any((start is None or start <= after.observed) and (end is None or end >= before.observed)
                   for start, end in competitors)):
        return None
    return (before.remaining - after.remaining) * 100


def _epoch(value: str | None) -> float | None:
    try:
        stamp = datetime.fromisoformat(value) if value else None
        return stamp.timestamp() if stamp is not None and stamp.tzinfo is not None else None
    except ValueError:
        return None


# A call with no terminal_at and no recorded launch limit stops counting as a competitor
# after this age (#812). Ask totals are configurable without a cap, so the bound sits far
# above the longest packaged ask lease (3600 s + ASK_LEASE_MARGIN_SECONDS): such a call is
# then a crashed or abandoned delivery, not a provider still spending quota.
ORPHAN_COMPETITOR_SECONDS = 24 * 3600.0


def _orphan_end(start: object, launch_limit: object) -> float | None:
    """Bound a call without terminal evidence by its launch deadline, else by its age."""
    if not valid_observed_at(start):
        return None
    if valid_observed_at(launch_limit) and launch_limit > 0:
        # The launch follows the marker, and the runtime limit plus the ask lease margin
        # covers setup, teardown and storage around it, as the ask lease does.
        return start + launch_limit + ASK_LEASE_MARGIN_SECONDS
    return start + ORPHAN_COMPETITOR_SECONDS


def _competing_calls(conn: sqlite3.Connection, delivery_id: str, provider: str, started: float,
                     stopped: float) -> list[tuple[float | None, float | None, list[str] | None]]:
    competitors: list[tuple[float | None, float | None, list[str] | None]] = []
    for row in conn.execute(
        "WITH candidates AS ("
        f"SELECT delivery_id FROM bridge_deliveries WHERE {_CONFIRMED_END}>=? UNION ALL "
        f"SELECT delivery_id FROM bridge_deliveries WHERE {_CONFIRMED_END} IS NULL) "
        "SELECT e.detail,d.terminal_at,d.result_digest,t.detail AS telemetry,"
        "(SELECT json_extract(CASE WHEN json_valid(l.detail) THEN l.detail END,'$.limit_seconds') "
        "FROM bridge_evidence l WHERE l.delivery_id=d.delivery_id AND l.kind='launch_reserved' "
        "AND json_extract(CASE WHEN json_valid(l.detail) THEN l.detail END,'$.invocation_no')=i.invocation_no "
        "ORDER BY l.seq DESC LIMIT 1) AS launch_limit,"
        "(SELECT json_extract(CASE WHEN json_valid(s.detail) THEN s.detail END,'$.started_at') "
        "FROM bridge_evidence s WHERE s.delivery_id=d.delivery_id AND s.kind='session_call' "
        "ORDER BY s.seq LIMIT 1) AS call_started,r.appended_at "
        "FROM candidates c CROSS JOIN bridge_deliveries d ON d.delivery_id=c.delivery_id "
        "CROSS JOIN bridge_invocations i ON i.delivery_id=d.delivery_id "
        "LEFT JOIN records r ON r.record_id=d.record_id "
        "LEFT JOIN bridge_session_history h ON h.session_handle=d.session_handle "
        "LEFT JOIN bridge_evidence t ON t.delivery_id=d.delivery_id AND t.kind='session_telemetry' "
        "LEFT JOIN bridge_evidence e ON e.delivery_id=d.delivery_id AND e.kind='about_to_invoke' "
        "AND json_extract(e.detail,'$.invocation_no')=i.invocation_no "
        "LEFT JOIN bridge_invocation_resolutions x ON x.delivery_id=i.delivery_id AND x.invocation_no=i.invocation_no "
        "WHERE d.delivery_id<>? AND COALESCE(h.runtime_kind,json_extract(r.metadata_json,'$.runtime_kind'),d.peer_id)=? "
        "AND (x.reason IS NULL OR x.reason='promoted_may_have_started')",
        (iso_timestamp(started), delivery_id, provider)):
        marker = json_object(row["detail"])
        start = marker.get("quota_invoked_at")
        launch_limit = row["launch_limit"]
        if not valid_observed_at(start):
            # #1226: a marker written before `quota_invoked_at` existed. Without a start such a call never ended, so
            # one old uncertain delivery blocked every later delta of its provider. Its first session call, else its
            # prompt's append time (never after the call began), dates it. Such a date can precede the launch, so
            # only the age bound ends it, never the launch limit.
            start = row["call_started"] if valid_observed_at(row["call_started"]) else _epoch(row["appended_at"])
            launch_limit = None
        end = _epoch(row["terminal_at"])
        if end is None and row["result_digest"] is not None:
            end = json_object(row["telemetry"]).get("observed_at")
        if end is None:
            end = _orphan_end(start, launch_limit)
        if (start is None or start <= stopped) and (end is None or end >= started):
            competitors.append((start, end, marker.get("quota_pools")))
    return competitors


def record_ask_pool_delta(conn: sqlite3.Connection, delivery: sqlite3.Row, stopped: float) -> None:
    """Persist a delta only for committed readings inside a confirmed, exclusive call."""
    row = conn.execute(
        "SELECT h.runtime_kind,c.detail,m.detail "
        "FROM bridge_session_history h JOIN records r ON r.record_id=? "
        "JOIN bridge_evidence c ON c.delivery_id=? AND c.kind='session_call' "
        "JOIN bridge_evidence m ON m.delivery_id=c.delivery_id AND m.kind='about_to_invoke' "
        f"WHERE h.session_handle=? AND {ASK_RECORD} ORDER BY m.seq DESC LIMIT 1",
        (delivery["record_id"], delivery["delivery_id"], delivery["session_handle"])).fetchone()
    if row is None:
        return
    provider, call, marker = row[0], json_object(row[1]), json_object(row[2])
    pools: list[str] | None = marker.get("quota_pools")
    started: float | None = call.get("started_at")
    if (not pools or started is None or started >= stopped
            or not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone()
            or not any(column[1] == "effective_at_us" for column in conn.execute("PRAGMA table_info(observations)"))):
        return
    alias = CLI_PEER_ALIASES[provider]
    pool_order = {pool: rank for rank, pool in enumerate(pools)}
    readings: dict[tuple[str, str], tuple[QuotaReading, QuotaReading]] = {}
    selected: tuple[QuotaReading, QuotaReading, float] | None = None
    selected_rank = (len(pools), 0.0)
    competitors: list[tuple[float | None, float | None, list[str] | None]] | None = None
    for obs in conn.execute(
        "SELECT observation_id,resource_pool_ref,subject_ref,source,state,payload_json,observed_at,captured_at "
        "FROM observations WHERE subject_ref IN (?,?) AND kind='quota' AND effective_at_us BETWEEN ? AND ? "
        "ORDER BY effective_at_us,capture_seq", (provider, alias, int(started * 1e6), int(stopped * 1e6))):
        obs_id, pool, subject, source, state, payload, observed_at, captured_at = tuple(obs)
        if pool not in pool_order:
            continue
        prior = readings.pop((pool, subject), None)
        observed, captured = _epoch(observed_at), _epoch(captured_at)
        data = json_object(payload)
        remaining, window_start, reset = (data.get(k) for k in ("remaining_fraction", "window_started_at", "resets_at"))
        if (state != "MEASURED" or observed is None or captured is None or not started <= observed <= captured <= stopped
                or not valid_observed_at(remaining) or not valid_observed_at(window_start) or not valid_observed_at(reset)):
            continue
        after = QuotaReading(obs_id, pool, subject, source, observed, captured, remaining, window_start, reset)
        readings[pool, subject] = (after, after)
        if prior is None:
            continue
        if competitors is None:
            competitors = _competing_calls(conn, delivery["delivery_id"], provider, started, stopped)
        anchor, before = prior
        # Default Claude models can change outside PeerHub, so any Claude call
        # may be a competitor on the provider's Fable-only pool.
        overlap = [(start, end) for start, end, scope in competitors
                   if scope is None or pool in scope or pool == "quota:cc:F-7D"]
        if comparable_pool_delta(before, after, overlap) is None:
            continue
        readings[pool, subject] = (anchor, after)
        rank = (pool_order[pool], anchor.observed - after.observed)
        if rank < selected_rank:
            selected = (anchor, after, (anchor.remaining - after.remaining) * 100)
            selected_rank = rank
    if selected is not None:
        before, after, delta = selected
        conn.execute("INSERT INTO bridge_ask_pool_deltas VALUES (?,?,?,?,?)",
                     (delivery["delivery_id"], before.pool, before.observation_id, after.observation_id, delta))
