"""Read stored ask telemetry and benchmark measurements for profile inspection."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
from statistics import median
import subprocess
from typing import Any, Iterable, Mapping, cast

from peerhub.core.connection import create_connection
from peerhub.core.models import utc_now_iso
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.store import storage_errors
from peerhub.core.text import strip_terminal_controls
from peerhub.extensions.adapters.common import limit_reason
from peerhub.extensions.ask_budgets import ASK_RECORD, ask_delivery_tokens, install_ask_metrics
from peerhub.extensions.quota_probes import real_command, resolve_sys_dir
from peerhub.extensions.schema_guard import refuse_future_schema
from peerhub.extensions.session_receipts import json_object


OUTCOMES = ("accepted", "rejected", "retried")
RELIABILITY_WINDOW_HOURS = 24  # the window of the usable-reply line in the monitor and diag --plan
TOKEN_METRICS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "prompt_tokens")
METRICS = ("wall_seconds", *TOKEN_METRICS, "cache_read_pct", "pool_delta_pp", "model", "effort", "mode")


class AskNotFoundError(ValueError):
    code = "ask_not_found"


def mark_outcome(db: str, ask_id: str, outcome: str) -> None:
    path = Path(db)
    if not path.is_file():
        raise AskNotFoundError(f"ask {ask_id!r} was not found in the selected store")
    refuse_future_schema(path)
    with storage_errors(), closing(create_connection(path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if (not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone()
                or not conn.execute(f"SELECT 1 FROM records r WHERE r.record_id=? AND {ASK_RECORD}", (ask_id,)).fetchone()):
            raise AskNotFoundError(f"ask {ask_id!r} was not found in the selected store")
        install_ask_metrics(conn)
        conn.execute("INSERT INTO bridge_ask_outcomes(record_id,outcome,marked_at) VALUES (?,?,?)",
                     (ask_id, outcome, utc_now_iso()))


def _binding(raw: str) -> tuple[str | None, str | None, str | None]:
    parts = raw.split("#", 1)[0].split("/")
    profile, model, effort = (parts if len(parts) == 3 else [None, *parts] if len(parts) == 2 else [None, None, None])
    return profile, model if model != "default" else None, effort if effort != "default" else None


def _ask_rows(conn: sqlite3.Connection, ask_id: str | None, since: str | None = None) -> Iterable[sqlite3.Row]:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "records" not in tables:
        return
    columns = {r[1] for r in conn.execute("PRAGMA table_info(bridge_deliveries)")}
    joins: list[str] = []
    fields = ["r.record_id", "r.created_at", "json_extract(r.targets_json,'$[0]') AS peer",
              "json_extract(r.metadata_json,'$.binding') AS binding",
              "json_extract(r.metadata_json,'$.task_class') AS task_class"]
    if columns:
        joins.append("LEFT JOIN bridge_deliveries d ON d.delivery_id=(SELECT delivery_id FROM bridge_deliveries "
                     "WHERE record_id=r.record_id AND peer_id=json_extract(r.targets_json,'$[0]') ORDER BY attempt DESC LIMIT 1)")
    fields.append("d.delivery_id AS delivery_id" if "session_handle" in columns else "NULL AS delivery_id")
    fields.append("d.session_snapshot_json AS session" if "session_snapshot_json" in columns else "NULL AS session")
    fields.append("d.terminal_at AS terminal_at" if columns else "NULL AS terminal_at")
    fields.append("d.result_json AS result" if "result_json" in columns else "NULL AS result")
    # a delivery without a terminal result is still running only while its claim lease is live (epoch seconds)
    claim_columns = {r[1] for r in conn.execute("PRAGMA table_info(bridge_claims)")}
    fields.append("EXISTS(SELECT 1 FROM bridge_claims c WHERE c.stream_id=d.stream_id AND c.peer_id=d.peer_id "
                  "AND c.generation=d.claim_generation AND c.expires_at > (julianday('now') - 2440587.5) * 86400.0) AS live"
                  if {"stream_id", "peer_id", "generation", "expires_at"} <= claim_columns
                  and {"claim_generation", "stream_id", "peer_id"} <= columns else "0 AS live")
    # a prompt not yet claimed into a delivery is still open while a live claim holds its stream for the peer
    fields.append("EXISTS(SELECT 1 FROM bridge_claims c WHERE c.stream_id=r.stream_id "
                  "AND c.peer_id=json_extract(r.targets_json,'$[0]') "
                  "AND c.expires_at > (julianday('now') - 2440587.5) * 86400.0) AS stream_live"
                  if {"stream_id", "peer_id", "expires_at"} <= claim_columns else "0 AS stream_live")
    if columns and "bridge_evidence" in tables:
        joins.append("LEFT JOIN bridge_evidence u ON u.seq=(SELECT seq FROM bridge_evidence WHERE delivery_id=d.delivery_id "
                     "AND kind='session_telemetry' ORDER BY seq DESC LIMIT 1)")
        joins.append("LEFT JOIN bridge_evidence t ON t.seq=(SELECT seq FROM bridge_evidence WHERE delivery_id=d.delivery_id "
                     "AND kind='terminal' AND certainty='TERMINAL' ORDER BY seq LIMIT 1)")
        fields.extend(("u.detail AS telemetry", "t.detail AS terminal"))
        # the evidence a not-usable reply's cause is read from (reply_cause); NULL for a usable or open reply's cost
        fields.extend(f"(SELECT detail FROM bridge_evidence WHERE delivery_id=d.delivery_id AND kind='{kind}' "
                      f"ORDER BY seq DESC LIMIT 1) AS ev_{kind}" for kind in _CAUSE_EVIDENCE)
    else:
        fields.extend(("NULL AS telemetry", "NULL AS terminal", *(f"NULL AS ev_{kind}" for kind in _CAUSE_EVIDENCE)))
    fields.append("d.certainty AS certainty" if "certainty" in columns else "NULL AS certainty")
    if "bridge_ask_pool_deltas" in tables and columns:
        joins.append("LEFT JOIN bridge_ask_pool_deltas p ON p.delivery_id=d.delivery_id")
        fields.extend(("p.delta_pp AS pool_delta_pp", "p.pool_id AS pool_id"))
    else:
        fields.extend(("NULL AS pool_delta_pp", "NULL AS pool_id"))
    outcome = ("(SELECT outcome FROM bridge_ask_outcomes WHERE record_id=r.record_id ORDER BY seq DESC LIMIT 1)"
               if "bridge_ask_outcomes" in tables else "NULL")
    fields.append(f"COALESCE({outcome},'unknown') AS outcome")
    where, params = ASK_RECORD, []
    if ask_id is not None:
        where, params = f"{where} AND r.record_id=?", [ask_id]
    if since is not None:  # ISO-8601 UTC, the format records.created_at uses
        where, params = f"{where} AND r.created_at >= ?", [*params, since]
    yield from conn.execute(f"SELECT {', '.join(fields)} FROM records r {' '.join(joins)} WHERE {where}", params)


def _timestamp(value: object) -> datetime | None:
    try:
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value)
            return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
        if type(value) in (float, int):
            return datetime.fromtimestamp(cast(float, value), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


_CAUSE_EVIDENCE = ("refusal_detected", "prespawn_failure", "runtime_error", "runtime_timeout", "processes_dead")
REFUSED_CAUSES = ("no_delivery", "prespawn", "quota", "limit", "cancelled")  # no reply was spent
FAILED_CAUSES = ("denied", "empty", "error", "quota", "config", "provider", "timeout", "process_lost", "no_result")
_LIMIT_CAUSES = {"quota_exhausted": "quota", "usage_limit": "quota", "invalid_model": "config", "auth_failure": "config"}


def reply_cause(row: sqlite3.Row | Mapping[str, Any]) -> tuple[str, str | None]:
    """(state, cause) of one ask from stored evidence, derived when read so old rows classify too (R-reply-cause).

    state is `usable`, `open`, `refused` (no peer spend: no delivery, a prespawn failure, a provider refusal before
    work) or `failed`; cause is None for usable and open, else one of REFUSED_CAUSES or FAILED_CAUSES, first match wins.
    A runtime error outranks `processes_dead`, which the reaper adds later to the same delivery."""
    state = reply_state(row["terminal_at"], row["result"], row["live"])
    if state != "failed":
        return state, None
    if row["delivery_id"] is None:
        return ("open", None) if row["stream_live"] else ("refused", "no_delivery")
    if row["certainty"] == "NOT_STARTED" and json_object(row["result"]).get("disposition") == "cancelled":
        return "refused", "cancelled"
    if row["ev_refusal_detected"] is not None:
        reason = json_object(row["ev_refusal_detected"]).get("reason")
        return "refused", "quota" if _LIMIT_CAUSES.get(str(reason)) == "quota" else "limit"
    if row["ev_prespawn_failure"] is not None and row["certainty"] == "NOT_STARTED":
        return "refused", "prespawn"
    if row["terminal_at"] is not None:
        stored = json_object(row["result"]) if isinstance(row["result"], str) else {}
        reply = stored.get("response")
        if not (isinstance(reply, str) and reply.strip()):
            denied = json_object(row["terminal"]).get("denied_actions") or stored.get("denied_actions")
            return "failed", "denied" if denied else "empty"
        return "failed", "error"
    if row["ev_runtime_error"] is not None:
        error = json_object(row["ev_runtime_error"]).get("error")
        return "failed", _LIMIT_CAUSES.get(limit_reason(str(error or "")) or "", "provider")
    if row["ev_runtime_timeout"] is not None:
        return "failed", "timeout"
    if row["ev_processes_dead"] is not None:
        return "failed", "process_lost"
    return "failed", "no_result"  # started, no result and no claim: the caller or its process ended unrecorded


def reply_state(terminal_at: object, result: object, live: object = False) -> str:
    """`usable` for a terminal non-empty reply without an error; `open` while a delivery without a result still holds a
    live claim; otherwise `failed` (an error, an empty reply, or an ask that ended without a result: timeout, refusal)."""
    if terminal_at is None:
        return "open" if live else "failed"
    stored = json_object(result) if isinstance(result, str) else {}
    reply = stored.get("response")
    return "usable" if isinstance(reply, str) and reply.strip() and stored.get("error") is None else "failed"


def cache_share(read: int | None, prompt: int | None) -> float | None:
    return 100 * read / prompt if read is not None and prompt and 0 <= read <= prompt else None


def ask_measurements(db: str, ask_id: str | None = None, *, since: str | None = None) -> Iterable[dict[str, Any]]:
    path = Path(db)
    if not path.is_file() or not path.stat().st_size:
        return
    refuse_future_schema(path)
    with storage_errors(), closing(create_connection(path, readonly=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")  # schema discovery and evidence reads share one snapshot
        for row in _ask_rows(conn, ask_id, since):
            profile, model, effort = _binding(row["binding"])
            session = json_object(row["session"])
            telemetry = json_object(row["telemetry"])
            tokens = ask_delivery_tokens(conn, row["delivery_id"], telemetry)
            elapsed = json_object(row["terminal"]).get("peerhub_timing", {}).get("elapsed_ns")
            stamp = (_timestamp(row["terminal_at"]) or _timestamp(telemetry.get("observed_at"))
                     or _timestamp(row["created_at"]))
            yield dict(ask_id=row["record_id"], peer=row["peer"], profile=profile, model=model, effort=effort,
                       mode=session.get("mode"), wall_seconds=elapsed / 1e9 if type(elapsed) is int and elapsed >= 0 else None,
                       **tokens, cache_read_pct=cache_share(tokens["cache_read_tokens"], tokens["prompt_tokens"]),
                       pool_delta_pp=row["pool_delta_pp"], pool_id=row["pool_id"], outcome=row["outcome"], measured_at=stamp,
                       task_class=row["task_class"], **dict(zip(("reply", "cause"), reply_cause(row))))


def aggregate_profile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    observed = {metric: [r[metric] for r in rows if r.get(metric) is not None] for metric in METRICS}
    outcome_counts = Counter(row["outcome"] for row in rows)
    accepted = outcome_counts["accepted"]
    cache_rows = [r for r in rows if r.get("cache_read_pct") is not None]
    deltas = observed["pool_delta_pp"]
    tokens_measured = sum(row.get("input_tokens") is not None and row.get("output_tokens") is not None for row in rows)
    # the signal needs no mark: a usable reply counts unless the lead marked it rejected or retried
    usable = [r for r in rows if r.get("reply") == "usable" and r.get("outcome") not in ("rejected", "retried")]
    open_count = sum(r.get("reply") == "open" for r in rows)
    refused = [r for r in rows if r.get("reply") == "refused"]
    finished = len(rows) - open_count - len(refused)  # a refusal spent no reply, so it is not a failure (R-reply-cause)
    kept = {id(r) for r in usable}
    failed_causes = Counter(r.get("cause") or "marked" for r in rows if r.get("reply") in ("usable", "failed")
                            and id(r) not in kept)  # `marked`: a usable reply the lead marked rejected or retried
    usable_deltas = [r["pool_delta_pp"] for r in rows if r.get("reply") in ("usable", "failed")
                     and r.get("pool_delta_pp") is not None]
    return {
        "n": len(rows),
        "coverage_pct": {metric: 100 * len(values) / len(rows) if rows else None for metric, values in observed.items()},
        "token_coverage_pct": 100 * tokens_measured / len(rows) if rows else None,
        "p50_wall_seconds": median(observed["wall_seconds"]) if observed["wall_seconds"] else None,
        "cache_read_pct": cache_share(sum(r["cache_read_tokens"] for r in cache_rows), sum(r["prompt_tokens"] for r in cache_rows)),
        "tokens_per_ask": {m: sum(observed[m]) / len(observed[m]) if observed[m] else None for m in TOKEN_METRICS},
        "pool_pct_per_accepted_answer": sum(deltas) / accepted if accepted and deltas else None,
        "outcomes": {outcome: outcome_counts[outcome] for outcome in ("unknown", *OUTCOMES)},
        "replies": {"usable": len(usable), "failed": finished - len(usable), "open": open_count, "refused": len(refused)},
        "failed_causes": dict(failed_causes.most_common()),
        "refused_causes": dict(Counter(str(r.get("cause")) for r in refused).most_common()),
        "usable_pct": 100 * len(usable) / finished if finished else None,
        "pool_pct_per_usable_answer": sum(usable_deltas) / len(usable) if usable and usable_deltas else None,
    }


def usable_by_profile(db: str, *, now: datetime | None = None,
                      hours: float = RELIABILITY_WINDOW_HOURS) -> list[dict[str, Any]]:
    """Per profile with asks in the window: usable and failed replies (profile stats definitions) and input per usable
    reply, most asks first. Reads only the window's asks."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cohorts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ask_measurements(db, since=since):
        if row["profile"] is not None:
            cohorts[row["profile"]].append(row)
    result: list[dict[str, Any]] = []
    for profile, rows in cohorts.items():
        summary = aggregate_profile(rows)
        replies = summary["replies"]
        finished = replies["usable"] + replies["failed"]
        measured = [r["input_tokens"] for r in rows if r.get("reply") in ("usable", "failed")
                    and r.get("input_tokens") is not None]
        # the input of every finished ask (failures cost too) per usable reply; an ask without telemetry counts at the
        # measured mean instead of zero, so missing telemetry cannot understate the cost
        cost = sum(measured) / len(measured) * finished / replies["usable"] if replies["usable"] and measured else None
        result.append(dict(profile=profile, n=finished, **replies, usable_pct=summary["usable_pct"],
                           input_per_usable=cost, failed_causes=summary["failed_causes"]))
    return sorted(result, key=lambda item: (-item["n"], item["profile"]))


def _benchmarks(workspace: Path) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    suite = workspace / "docs" / "benchmarks" / "suite-v1"
    for path in sorted(suite.glob("results*.jsonl")):
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    row = json_object(line)
                except ValueError:
                    continue  # a runner may still be appending the final line
                profile, stamp = row.get("profile"), _timestamp(row.get("finished_at"))
                if isinstance(profile, str) and stamp is not None and (profile not in latest or stamp >= latest[profile]["measured_at"]):
                    latest[profile] = dict(row, measured_at=stamp)
    return latest


def _configured_binding(profile: Mapping[str, Any]) -> tuple[str | None, str | None]:
    fields = profile["fields"]
    return fields["model"]["value"], fields["effort"]["value"]


def _is_measured(row: Mapping[str, Any]) -> bool:
    return row["measured_at"] is not None and any(row[key] is not None for key in ("wall_seconds", "pool_delta_pp", *TOKEN_METRICS))


def _stamp(stamp: datetime) -> str:
    return stamp.isoformat().replace("+00:00", "Z")


def read_profile_stats(db: str, workspace: Path, profiles: list[dict[str, Any]],
                       task_class: str | None = None) -> list[dict[str, Any]]:
    """Per-profile aggregates; with `task_class`, only asks recorded with that class (`ask --class`)."""
    cohorts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ask_measurements(db):
        if task_class is not None and row["task_class"] != task_class:
            continue
        if row["profile"] is not None:
            cohorts[row["profile"]].append(row)
    benchmarks = _benchmarks(workspace)
    result: list[dict[str, Any]] = []
    for profile in profiles:
        name = profile["profile"]
        rows = cohorts[name]
        benchmark = benchmarks.get(name)
        measurements = [r for r in rows if _is_measured(r)]
        if benchmark is not None and "model" in benchmark and "effort" in benchmark:
            measurements.append(benchmark)
        latest = max(measurements, key=lambda r: (r["measured_at"], r.get("ask_id", "")), default=None)
        model, effort = _configured_binding(profile)
        stale = latest is not None and (latest.get("model"), latest.get("effort")) != (model, effort)
        measurement = profile["fields"]["measurement"]["value"]
        if measurement == "unmeasured" and any((r.get("model"), r.get("effort")) == (model, effort) for r in measurements):
            measurement = "measured"
        result.append(dict(profile=name, model=model, effort=effort, **aggregate_profile(rows),
                           last_benchmark_run=_stamp(benchmark["measured_at"]) if benchmark else None,
                           last_measured_at=_stamp(latest["measured_at"]) if latest else None,
                           stale=stale, measurement=measurement))
    return result


def _catalog_slug(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    slug = strip_terminal_controls(value).strip()
    if re.fullmatch(r"[a-z0-9][a-z0-9._:-]*", slug) and slug not in {"model", "slug", "id"}:
        return slug
    return None


CATALOG_TIMEOUT_SECONDS = 30  # `agy models` fetches the catalog over the network before it prints
catalog_failures: dict[str, str] = {}  # provider -> why the last installed_models read was inconclusive


def _json_catalog(stdout: str) -> set[str] | None:
    """Slugs of a `{"models": [{"slug": ...}]}` listing, or None when the output is not one."""
    payload: object = json.JSONDecoder().raw_decode(stdout.lstrip())[0]
    entries: object = cast(dict[str, Any], payload).get("models") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return None
    raw_slugs: Iterable[object] = (cast(dict[str, object], entry).get("slug") for entry in cast(list[object], entries)
                                   if isinstance(entry, dict))
    return {slug for raw in raw_slugs if (slug := _catalog_slug(raw)) is not None} or None


def _tab_catalog(stdout: str, stderr: str) -> set[str] | None:
    """Slugs of a tab listing, or None when the output is not one. agy prints `Fetching available models...`, then
    one `<id>\\t<label>` line per model; rows are read from stdout first and from stderr when stdout has none."""
    for text in (stdout, stderr):
        rows = (slug for line in text.splitlines() for slug, tab, label in [line.partition("\t")] if tab and label.strip())
        if models := {slug for raw in rows if (slug := _catalog_slug(raw)) is not None}:
            return models
    return None  # an empty or unrecognized response is inconclusive


def installed_models(provider: str, workspace: Path) -> set[str] | None:
    """The model ids the installed CLI lists; None (with the cause in `catalog_failures`) when it cannot say."""
    catalog_failures.pop(provider, None)
    try:
        command = real_command(provider, resolve_sys_dir())
        if command is None:
            catalog_failures[provider] = "CLI not found"
            return None
        tail = ["debug", "models"] if provider == "cx" else ["models"]
        result = subprocess.run([*command, *tail], cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=CATALOG_TIMEOUT_SECONDS, encoding="utf-8", errors="replace", check=False)
        stdout, stderr = strip_terminal_controls(result.stdout or ""), strip_terminal_controls(result.stderr or "")
        models = _json_catalog(stdout) if provider == "cx" else _tab_catalog(stdout, stderr)
        if models is None:
            catalog_failures[provider] = f"exit {result.returncode}, no model rows" if result.returncode else "no model rows"
        elif result.returncode:
            catalog_failures[provider] = f"exit {result.returncode}"
            return None
        return models
    except subprocess.TimeoutExpired:
        catalog_failures[provider] = f"no answer in {CATALOG_TIMEOUT_SECONDS}s"
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        catalog_failures[provider] = type(exc).__name__
    return None


def check_profiles(profiles: list[dict[str, Any]], stats: list[dict[str, Any]], workspace: Path) -> dict[str, Any]:
    catalog_failures.clear()
    catalogs = {provider: installed_models(provider, workspace) for provider in ("cx", "ag")}
    missing: dict[str, str] = {}
    for profile in profiles:
        name = profile["profile"]
        model, _ = _configured_binding(profile)
        models = catalogs.get(name.split(".", 1)[0])
        if model is not None and models is not None and model not in models:
            missing[name] = model
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    overdue: list[str] = []
    for row in stats:
        measured = _timestamp(row["last_measured_at"])
        if row["stale"] or measured is None or measured < cutoff:
            overdue.append(row["profile"])
    return {"schema_version": "1.0", "missing_models": missing, "measurement_overdue": overdue,
            "catalog_status": {provider: "MEASURED" if models is not None else "UNKNOWN"
                               for provider, models in catalogs.items()},
            "catalog_failures": {provider: catalog_failures[provider] for provider, models in catalogs.items()
                                 if models is None and provider in catalog_failures}}


def read_receipt_measurements(db: str, ask_id: str) -> dict[str, Any]:
    """Read optional telemetry without changing a completed ask's exit status."""
    empty: dict[str, Any] = {}
    try:
        return next(iter(ask_measurements(db, ask_id)), empty)
    except (OSError, sqlite3.Error, SchemaVersionError):
        return empty
