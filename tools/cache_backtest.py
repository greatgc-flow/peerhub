"""Replay the resume estimate (#1295) over the resumed turns of a store, read-only.

    python -m tools.cache_backtest PATH_TO_core.db [--workspace DIR]

Each turn is estimated with the facts known before it started. Exit 0: the gate passes; 1: `fresh` fires on more
than 20% of the cc turns that have an estimate; 2: no store, or no cc turn has an estimate.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median
from typing import Any

from peerhub.extensions import ask_budgets, cache_estimate
from peerhub.extensions.adapters.profiles import cache_facts
from peerhub.extensions.session_receipts import json_object, valid_observed_at

GATE_FRESH_SHARE = 0.2  # a chosen limit, not a measured one
IDLE_BUCKETS = ((300, "<5m"), (1800, "5-30m"), (3600, "30-60m"), (10800, "1-3h"), (float("inf"), ">=3h"))
_RESUMED = """
    SELECT d.delivery_id,d.seq,d.peer_id,d.session_handle,h.runtime_kind,h.vendor_session_id
    FROM bridge_deliveries d JOIN bridge_session_history h ON h.session_handle=d.session_handle
    WHERE d.certainty='TERMINAL' AND h.runtime_kind IN ('cc','cx')
      AND json_extract(d.session_snapshot_json,'$.mode')='resumed' ORDER BY d.seq
"""


def _started_at(conn: sqlite3.Connection, delivery_id: str) -> float | None:
    row = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='session_call' "
                       "ORDER BY seq LIMIT 1", (delivery_id,)).fetchone()
    value: object = json_object(row[0] if row else None).get("started_at")
    return value if valid_observed_at(value) else None


def _backtest(conn: sqlite3.Connection, workspace: str | None) -> int:
    layers = cache_estimate.load_layers(workspace)
    caches = cache_facts(layers)
    verdicts: Counter[str] = Counter()
    silent: Counter[str] = Counter()
    saving = 0.0
    saving_units: set[str] = set()
    measured: defaultdict[tuple[str, str, str], list[int]] = defaultdict(list)
    for row in conn.execute(_RESUMED).fetchall():
        delivery, kind = row["delivery_id"], row["runtime_kind"]
        prior = ask_budgets._previous_session_delivery(conn, delivery)  # pyright: ignore[reportPrivateUsage]
        started = _started_at(conn, delivery)
        before = cache_estimate._telemetry(conn, prior)  # pyright: ignore[reportPrivateUsage]
        observed: object = before.get("observed_at")
        if prior is None or started is None or not valid_observed_at(observed) or started < observed:
            if kind == "cc":
                silent["no_prior_facts"] += 1
            continue
        idle = started - observed
        cache = caches.get(kind)
        counts = ask_budgets.ask_delivery_tokens(conn, delivery, cache_estimate._telemetry(conn, delivery))  # pyright: ignore[reportPrivateUsage]
        total, cached = counts["input_tokens"], counts["cache_read_tokens"]
        if cache is not None and total is not None and cached is not None and total >= cached:
            state = "warm" if idle < cache["ttl_seconds"] else cache["after_ttl"]
            bucket = next(name for limit, name in IDLE_BUCKETS if idle < limit)
            measured[kind, bucket, state].append(total - cached)
        if kind != "cc":
            continue
        try:
            estimate: dict[str, Any] = cache_estimate.turn_estimate(
                conn, prior, handle=row["session_handle"], peer=row["peer_id"], kind=kind,
                vendor_session_id=row["vendor_session_id"], layers=layers, now=started,
                fresh_sizes={row["peer_id"]: cache_estimate.fresh_size(conn, row["peer_id"], row["seq"])})
        except cache_estimate.Silent as exc:
            silent[str(exc)] += 1
            continue
        verdicts[estimate["verdict"] or "none"] += 1
        if estimate["verdict"] == "fresh":
            saving += estimate["resume_low"] - estimate["fresh"]
            saving_units.add(estimate["unit"])

    estimated = sum(verdicts.values())
    print(f"cc resumed turns: {estimated + sum(silent.values())}, with an estimate: {estimated}")
    print("verdicts: " + ", ".join(f"{name}={verdicts[name]}" for name in ("fresh", "resume", "none")))
    print(f"modelled saving of following `fresh` (X - Y, not measured): {saving:.2f} {'/'.join(sorted(saving_units))}")
    print("silent cc turns: " + (", ".join(f"{name}={count}" for name, count in sorted(silent.items())) or "none"))
    print("measured uncached input per turn (kind, idle, predicted state: turns, median):")
    for (kind, bucket, state), sizes in sorted(measured.items()):
        print(f"  {kind} {bucket} {state}: {len(sizes)}, {median(sizes):.0f}")
    print("cx verdicts are not backtested: past cx contexts are not stored.")
    if not estimated:
        print("GATE NO DATA: no cc turn has an estimate")
        return 2
    share = verdicts["fresh"] / estimated
    passed = share <= GATE_FRESH_SHARE
    print(f"GATE {'PASS' if passed else 'FAIL'}: fresh on {share:.0%} of cc turns with an estimate "
          f"(limit {GATE_FRESH_SHARE:.0%})")
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backtest the cache-aware resume estimate on a store (read-only).")
    parser.add_argument("db", help="the store, for example .peerhub/core.db")
    parser.add_argument("--workspace", help="configuration workspace (default: the current directory)")
    args = parser.parse_args(argv)
    path = Path(args.db)
    if not path.is_file():
        print(f"store not found: {path}", file=sys.stderr)
        return 2
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        return _backtest(conn, args.workspace)


if __name__ == "__main__":
    sys.exit(main())
