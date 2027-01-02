"""What resuming a session costs compared with a fresh one (#1295), from list prices and stored facts.

See docs/design/cache-aware-resume-2026-12-22.md. A missing fact is silent: no estimate rather than a guess.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from statistics import median
from typing import Any, Mapping, Sequence, cast

from peerhub.core.peer_kinds import quota_config_root
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text, format_duration
from peerhub.extensions import ask_budgets
from peerhub.extensions.session_receipts import json_object, valid_observed_at

FRESH_SAMPLES = 50
FRESH_SAMPLES_MIN = 5


class Silent(ValueError):
    """Why a turn has no estimate; the message is a short reason code."""


def load_layers(workspace: str | Path | None = None) -> list[tuple[str, dict[str, Any]]]:
    """The configuration layers, or none when they cannot be read."""
    from peerhub.extensions.adapters.profiles import _load_layers  # pyright: ignore[reportPrivateUsage]

    try:
        return _load_layers(workspace or Path.cwd())
    except Exception:  # advisory: configuration can never cost an ask its reply
        return []


def estimate_cost(context: int, turn_input: int, fresh_size: float, rate: Mapping[str, Any],
                  cache: Mapping[str, Any], state: str) -> dict[str, Any]:
    """Resume and fresh cost of one more turn like the last; prices are per million tokens."""
    read, write = rate["cached"], cache["write"] * rate["input"]
    calls = max(1, round(turn_input / context))  # the store has no call count

    def warm(size: float) -> float:
        return calls * size * read / 1e6

    def cold(size: float) -> float:
        return (size * write + (calls - 1) * size * read) / 1e6

    low = cold(context) if state == "cold" else warm(context)
    high = warm(context) if state == "warm" else cold(context)
    fresh = cold(fresh_size)
    verdict = "fresh" if low >= 2 * fresh > 0 else "resume" if fresh >= 2 * high else None
    return dict(unit=rate["unit"], state=state, resume_low=low, resume_high=high, fresh=fresh, verdict=verdict)


def fresh_size(conn: sqlite3.Connection, peer: str, before: int | None = None) -> float | None:
    """Median uncached input of the peer's newest first turns, or None with too few of them."""
    rows = conn.execute(
        "SELECT delivery_id FROM bridge_deliveries WHERE peer_id=? AND (? IS NULL OR seq<?) "
        "AND json_extract(session_snapshot_json,'$.mode')='fresh' ORDER BY seq DESC LIMIT ?",
        (peer, before, before, FRESH_SAMPLES)).fetchall()
    sizes: list[int] = []
    for row in rows:
        counts = ask_budgets.ask_delivery_tokens(conn, row[0], _telemetry(conn, row[0]))
        total, cached = counts["input_tokens"], counts["cache_read_tokens"]
        if total is not None and cached is not None and total >= cached:
            sizes.append(total - cached)
    return median(sizes) if len(sizes) >= FRESH_SAMPLES_MIN else None


def _telemetry(conn: sqlite3.Connection, delivery_id: str | None) -> dict[str, Any]:
    return ask_budgets._delivery_telemetry(conn, delivery_id)  # pyright: ignore[reportPrivateUsage]


def _write_counter(telemetry: Mapping[str, Any], key: str) -> int | None:
    value: object = telemetry
    for name in ("usage", "factors", "tokens", key):
        value = cast(dict[str, object], value).get(name) if isinstance(value, dict) else None
    return value if type(value) is int else None


def _only_five_minute_writes(detail: Mapping[str, Any]) -> bool:
    """The turn wrote the cache with the 5-minute lifetime only. A missing counter proves nothing.

    Only per-ask receipts are read: the one provider that reports write lifetimes (cc) counts per ask."""
    if ask_budgets._scope(detail) != "delivery":  # pyright: ignore[reportPrivateUsage]
        return False
    five = _write_counter(detail, "cache_write_5m")
    return five is not None and five > 0 and _write_counter(detail, "cache_write_1h") == 0


def turn_estimate(conn: sqlite3.Connection, delivery_id: str, *, handle: str, peer: str, kind: str,
                  vendor_session_id: object, layers: list[tuple[str, dict[str, Any]]], now: float,
                  fresh_sizes: dict[str, float | None]) -> dict[str, Any]:
    """The estimate for a turn that resumes after `delivery_id` at `now`; raises Silent without one."""
    from peerhub.extensions.adapters.profiles import _model_rates, cache_facts  # pyright: ignore[reportPrivateUsage]
    from peerhub.extensions.adapters.registry import SPECS
    from peerhub.extensions.monitor_sessions import rollout_context

    detail = _telemetry(conn, delivery_id)
    observed: object = detail.get("observed_at")
    if not valid_observed_at(observed):
        raise Silent("no_telemetry")
    idle = now - observed
    if idle < 0:
        raise Silent("negative_idle")
    cache = cache_facts(layers).get(kind)
    if cache is None:
        raise Silent("no_cache_facts")
    stats = conn.execute("SELECT binding_json FROM bridge_session_monitor_stats WHERE session_handle=?", (handle,)).fetchone()
    binding_json = stats[0] if stats else None
    model = json_object(binding_json).get("model")
    if not isinstance(model, str):
        raise Silent("no_model")
    rate = _model_rates(layers).get(model)
    if rate is None:
        raise Silent("no_rate")
    turn_input = ask_budgets.ask_delivery_tokens(conn, delivery_id, detail)["input_tokens"]
    if not turn_input:
        raise Silent("no_turn_input")
    spec = SPECS.get(kind)
    context: object = (rollout_context(conn, peer, binding_json, vendor_session_id, quota_config_root(kind, os.environ),
                                       None)["last_input_tokens"]
                       if spec is not None and spec.has_rollout_context else detail.get("last_input_tokens"))
    if type(context) is not int or context <= 0:
        raise Silent("no_context")
    if cache["ttl_seconds"] > 300 and _only_five_minute_writes(detail):
        raise Silent("five_minute_writes")
    if peer not in fresh_sizes:
        fresh_sizes[peer] = fresh_size(conn, peer)
    size = fresh_sizes[peer]
    if not size:
        raise Silent("no_fresh_sizes")
    state = "warm" if idle < cache["ttl_seconds"] else cache["after_ttl"]
    return {**estimate_cost(context, turn_input, size, rate, cache, state), "idle_seconds": int(idle)}


def session_estimate(conn: sqlite3.Connection, delivery_id: str, layers: list[tuple[str, dict[str, Any]]], now: float,
                     fresh_sizes: dict[str, float | None]) -> dict[str, Any] | None:
    """The estimate for resuming the session whose last delivery is `delivery_id`, else None. Never raises: it runs
    after the provider turn, and an error here must not lose the reply."""
    try:
        handle, peer = conn.execute("SELECT session_handle,peer_id FROM bridge_deliveries WHERE delivery_id=?",
                                    (delivery_id,)).fetchone()
        state, resumable, kind, vendor = conn.execute(
            "SELECT state,resumable,runtime_kind,vendor_session_id FROM bridge_session_history WHERE session_handle=?",
            (handle,)).fetchone()
        # A newer delivery (a running ask) has no telemetry; older telemetry would overstate the idle time.
        if state not in ("ACTIVE", "FRESH") or not resumable or _last_delivery(conn, handle) != delivery_id:
            return None
        return turn_estimate(conn, delivery_id, handle=handle, peer=peer, kind=kind, vendor_session_id=vendor,
                             layers=layers, now=now, fresh_sizes=fresh_sizes)
    except Exception:
        return None


def _last_delivery(conn: sqlite3.Connection, handle: str) -> str | None:
    row = conn.execute("SELECT delivery_id FROM bridge_deliveries WHERE session_handle=? ORDER BY seq DESC LIMIT 1",
                       (handle,)).fetchone()
    return row[0] if row else None


def session_estimate_text(conn: sqlite3.Connection, handle: str, layers: list[tuple[str, dict[str, Any]]], now: float,
                          fresh_sizes: dict[str, float | None]) -> str | None:
    try:
        delivery_id = _last_delivery(conn, handle)
    except sqlite3.Error:  # a store without deliveries
        return None
    estimate = session_estimate(conn, delivery_id, layers, now, fresh_sizes) if delivery_id is not None else None
    return estimate_text(estimate) if estimate is not None else None


def _money(value: float, unit: str) -> str:
    if value < 0.005:
        return "<$0.01" if unit == "usd" else "<0.01 cr"
    return f"~${value:.2f}" if unit == "usd" else f"~{value:.2f} cr"


def lead_cache_line(sessions: Sequence[Mapping[str, Any]], now: float) -> str | None:
    """Show one cache-expiry cue for the largest eligible lead."""
    from peerhub.extensions.adapters.profiles import _model_rates, cache_facts  # pyright: ignore[reportPrivateUsage]
    from peerhub.extensions.adapters.registry import SPECS

    leads = [row for row in sessions if isinstance(kind := row.get("tool"), str)
             and (spec := SPECS.get(kind)) is not None and spec.has_prompt_cache_estimate and row.get("alive") is True
             and row.get("state") != "busy" and not row.get("compacted_since_sample")
             and type(row.get("context_tokens")) is int and row["context_tokens"] >= 100_000]
    if not leads:
        return None
    try:
        layers = load_layers()
        caches = cache_facts(layers)
        rates = _model_rates(layers)
        for row in sorted(leads, key=lambda row: row["context_tokens"], reverse=True):
            if (cache := caches.get(row["tool"])) is None:
                continue
            ttl = cache["ttl_seconds"]
            model = row.get("model")
            rate = rates.get(model) if isinstance(model, str) else None
            sampled = finite_number(row.get("context_at"))
            if rate is None or sampled is None:
                continue
            idle = now - sampled
            if not ttl - min(900, ttl / 4) <= idle <= 86400:
                continue
            context = row["context_tokens"]
            costs = estimate_cost(context, context, context, rate, cache, "warm")
            warm = _money(costs["resume_low"], costs["unit"])
            cold = _money(costs["fresh"], costs["unit"])
            prefix = f"LEAD {clean_text(row['id'])} {context / 1000:.0f}k, cache"
            if idle < ttl:
                return f"{prefix} ends in {format_duration(ttl - idle)}: compact if pausing ({warm}, then {cold})"
            return f"{prefix} expired {format_duration(idle - ttl)} ago: hand off, start fresh (next {cold})"
    except Exception:  # Advisory configuration must not stop the decision view.
        return None
    return None


def estimate_text(estimate: Mapping[str, Any]) -> str:
    unit, state = estimate["unit"], estimate["state"]
    idle = f"idle {format_duration(estimate['idle_seconds'])}"
    resume = _money(estimate["resume_low"], unit)
    if state == "unknown":
        resume += ".." + _money(estimate["resume_high"], unit).removeprefix("~")
    else:
        idle = f"{state}, {idle}"
    return f"resume {resume} ({idle}) | fresh {_money(estimate['fresh'], unit)}"
