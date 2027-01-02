"""Quota utilization report per account pool from stored evidence (read-only; never probes providers).

Closed 7D windows get exactly one verdict, checked in order:
EXHAUSTED_EARLY (a sampled 0% with more than EARLY_HOURS to reset), POSSIBLY_UNUSED (last sample within
NEAR_RESET_HOURS of reset shows more than UNUSED_LEFT left), USED (that sample shows UNUSED_LEFT or less),
UNKNOWN (no sample near the reset). Open windows get PACE, or EXHAUSTED_EARLY / USED once a 0% is sampled. Verdicts measure utilization from sampled evidence, not task value,
and pools are shared by every session on the account, so they never attribute use to one peer.

`--backtest` instead replays the forecast against completed windows and classifies each (see CLASSES).
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from peerhub.extensions.quota_projection import project_exhaustion, projection_baseline, quota_used_fraction
from peerhub.extensions.quota_refill import quota_refill_payload, quota_refill_sql

CLASSES = ("threat&exhausted", "threat&ok (FALSE ALARM)",
           "quiet&exhausted (MISSED)", "quiet&ok")
OPEN_NOTICE = "Open windows have unknown outcomes and are not scored."
ACCURACY_NOTICE = "Zero completed exhausted windows: accuracy is NOT demonstrated."

H = 3600.0
EXHAUSTED = 1.0          # exhausted = a measured 0% left (frozen spec); near-zero positive capacity is not exhausted
EARLY_HOURS = 12.0
NEAR_RESET_HOURS = 12.0
UNUSED_LEFT = 0.15
FRESH_HOURS = 6.0        # open-window PACE needs a sample at most this old
PACE_PP = 10.0           # |PACE| above this is slow/fast


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(value) if math.isfinite(value) else None
        except OverflowError:
            pass
    return None


def read_samples(db: Path) -> list[dict[str, Any]]:
    """Use SQLite mode=ro plus query_only; never initialize or migrate storage."""
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(observations)")}
        refill = quota_refill_sql("o") if {"effective_at_us", "subject_ref", "source"} <= columns else "NULL"
        rows = conn.execute(
            f"SELECT resource_pool_ref, state, payload_json, observed_at, {refill} FROM observations o "
            "WHERE kind = 'quota' AND resource_pool_ref IS NOT NULL ORDER BY capture_seq"
        ).fetchall()
    samples: list[dict[str, Any]] = []
    for pool, state, raw, observed, refill_json in rows:
        try:
            payload = json.loads(raw)
            measured = datetime.fromisoformat(observed.replace("Z", "+00:00"))
            if not isinstance(payload, dict) or measured.tzinfo is None:
                continue
            payload = quota_refill_payload(payload, refill_json)
            remaining = _number(payload.get("remaining_fraction"))
            samples.append(dict(pool=pool, state=state, measured_at=measured.timestamp(),
                                account_scope=payload.get("account_scope"),
                                capture_complete=payload.get("capture_complete"),
                                remaining_fraction=remaining,
                                used_fraction=quota_used_fraction(remaining),
                                window_start=payload.get("window_started_at"),
                                resets_at=payload.get("resets_at"), anchor_basis=payload.get("anchor_basis"),
                                pace_since=payload.get("pace_since")))
        except (ValueError, TypeError, OverflowError):
            continue
    return samples


def _account_pool(sample: dict[str, Any]) -> tuple[str, str]:
    scope = sample.get("account_scope")
    return str(sample["pool"]), scope if isinstance(scope, str) else ""


def _account_pools(samples: list[dict[str, Any]]) -> Iterator[tuple[tuple[str, str], dict[str, Any]]]:
    scopes: dict[str, set[str]] = defaultdict(set)
    for sample in samples:
        pool, scope = _account_pool(sample)
        if scope:
            scopes[pool].add(scope)
    for sample in samples:
        pool, scope = _account_pool(sample)
        if not scope and len(scopes[pool]) == 1:
            scope = next(iter(scopes[pool]))
        yield (pool, scope), sample


def _pool_label(pool: str, scope: str) -> str:
    return f"{pool} [{scope[:8]}]" if scope else pool


def backtest(samples: list[dict[str, Any]], *, now: float) -> dict[str, Any]:
    """Score observed outcomes, not unobserved consumption between samples.

    A threat means at least one pre-exhaustion sample forecast a threat. An
    already exhausted sample is outcome evidence, never a successful prediction.
    Each exact pool/reset group is a window; moving idle anchors are not merged.
    """
    groups: dict[tuple[tuple[str, str], float], dict[float, dict[str, Any]]] = {}
    valid: list[dict[str, Any]] = []
    for sample in samples:
        reset = _number(sample.get("resets_at"))
        measured = _number(sample.get("measured_at"))
        used = _number(sample.get("used_fraction"))
        remaining = _number(sample.get("remaining_fraction"))
        if (reset is None or measured is None or used is None or not 0 <= used <= 1
                or remaining is None or not 0 <= remaining <= 1
                or measured >= reset or measured > now or sample.get("state") != "MEASURED"
                or sample.get("capture_complete") is False):
            continue
        valid.append(sample)
    for account_pool, sample in _account_pools(valid):
        groups.setdefault((account_pool, float(sample["resets_at"])), {})[float(sample["measured_at"])] = sample
    counts: Counter[str] = Counter({label: 0 for label in CLASSES})
    windows: list[dict[str, Any]] = []
    skipped = 0
    for ((pool, scope), reset), unique in sorted(groups.items()):
        series = [unique[t] for t in sorted(unique)]
        maximum = max(s["used_fraction"] for s in series)
        if len(series) < 5 or maximum < 0.05:
            skipped += 1
            continue
        replay = [project_exhaustion(s["used_fraction"], s.get("window_start"),
                                    s["measured_at"], reset, s["measured_at"],
                                    evidence_state=s["state"], anchor_basis=s.get("anchor_basis"),
                                    remaining_fraction=s["remaining_fraction"], pace_since=s.get("pace_since"))
                  for s in series]
        exhausted_at = next((s["measured_at"] for s in series if s["remaining_fraction"] == 0), None)
        threat = any(p["state"] == "threat" and (exhausted_at is None or s["measured_at"] < exhausted_at)
                     for s, p in zip(series, replay))
        completed = now >= reset
        label = "open (outcome unknown)"
        if completed:
            label = CLASSES[(0 if threat else 2) + (0 if exhausted_at is not None else 1)]
            counts[label] += 1
        # A used value of 1.0 beside a positive stored reserve is the complement losing that reserve: report the
        # reserve instead (the diag_quota `_derived` rule).
        lost = any(s["used_fraction"] == 1 and s["remaining_fraction"] != 0 for s in series)
        usage = ({"min_remaining_fraction": min(s["remaining_fraction"] for s in series)} if lost
                 else {"max_used_fraction": maximum})
        windows.append(dict(pool=pool, account_scope=scope or None, resets_at=reset, samples=len(series), **usage,
                            threat=threat, exhausted=exhausted_at is not None if completed else None,
                            scored=completed, classification=label,
                            projection_states=dict(Counter(p["state"] for p in replay))))
    exhausted_count = counts[CLASSES[0]] + counts[CLASSES[2]]
    notices = [OPEN_NOTICE, "Outcomes reflect sampled evidence only; unobserved exhaustion may be missed.",
               "Forecasts use conditional window averages; inferred anchors remain unvalidated."]
    if not exhausted_count:
        notices.append(ACCURACY_NOTICE)
    return dict(windows=windows, summary=dict(counts), open_windows=sum(not w["scored"] for w in windows),
                skipped_windows=skipped, invalid_samples=len(samples) - len(valid), completed_exhausted_windows=exhausted_count,
                notices=notices)


def _window_seconds(pool: str) -> float:
    return 7 * 24 * H if pool.endswith("7D") else 5 * H


def _valid(sample: dict[str, Any], now: float) -> bool:
    used, t, reset = sample.get("used_fraction"), sample.get("measured_at"), sample.get("resets_at")
    remaining = _number(sample.get("remaining_fraction"))
    return (sample.get("state") == "MEASURED" and sample.get("capture_complete") is not False
            and isinstance(used, (int, float)) and 0 <= used <= 1
            and remaining is not None and 0 <= remaining <= 1
            and isinstance(t, (int, float)) and isinstance(reset, (int, float)) and t <= now and t < reset)


def _windows(samples: list[dict[str, Any]]) -> dict[tuple[str, str], list[list[dict[str, Any]]]]:
    """Cluster samples per pool by reset time: a reset within 10% of the window of the cluster's FIRST reset
    joins it (bounded, so slowly drifting idle anchors cannot chain distinct windows together)."""
    by_pool: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for account_pool, sample in _account_pools(samples):
        by_pool.setdefault(account_pool, []).append(sample)
    out: dict[tuple[str, str], list[list[dict[str, Any]]]] = {}
    for (pool, scope), items in by_pool.items():
        tolerance = 0.1 * _window_seconds(pool)
        clusters: list[list[dict[str, Any]]] = []
        for sample in sorted(items, key=lambda x: (x["resets_at"], x["measured_at"])):
            if clusters and sample["resets_at"] - clusters[-1][0]["resets_at"] <= tolerance:
                clusters[-1].append(sample)
            else:
                clusters.append([sample])
        out[pool, scope] = [sorted(c, key=lambda x: x["measured_at"]) for c in clusters]
    return out


def _closed(pool: str, series: list[dict[str, Any]], since: float | None) -> dict[str, Any]:
    reset = max(x["resets_at"] for x in series)
    start = reset - _window_seconds(pool)
    zeros = [x for x in series if x["remaining_fraction"] == 0]
    last = series[-1]
    row: dict[str, Any] = dict(pool=pool, resets_at=reset, samples=len(series),
                               incomplete=since is not None and since > start)
    first_zero = zeros[0] if zeros else None
    if first_zero and reset - first_zero["measured_at"] > EARLY_HOURS * H:
        before = [x for x in series if x["measured_at"] < first_zero["measured_at"]]
        row.update(verdict="EXHAUSTED_EARLY",
                   first_zero_between=[before[-1]["measured_at"] if before else None, first_zero["measured_at"]],
                   observed_exhausted_hours=(zeros[-1]["measured_at"] - first_zero["measured_at"]) / H)
    elif reset - last["measured_at"] <= NEAR_RESET_HOURS * H:
        left = last["remaining_fraction"]
        row.update(verdict="POSSIBLY_UNUSED" if left > UNUSED_LEFT else "USED", left_at_last_sample=left,
                   hours_before_reset=(reset - last["measured_at"]) / H)
    else:
        row.update(verdict="UNKNOWN", reason=f"no sample within {NEAR_RESET_HOURS:g}h of reset")
    return row


def _open(pool: str, series: list[dict[str, Any]], now: float) -> dict[str, Any]:
    last = series[-1]
    reset = last["resets_at"]
    row: dict[str, Any] = dict(pool=pool, resets_at=reset, left=last["remaining_fraction"],
                               age_hours=(now - last["measured_at"]) / H)
    start = last.get("window_start")
    if now - last["measured_at"] > FRESH_HOURS * H:
        return {**row, "pace_state": "UNKNOWN", "reason": f"stale: last sample older than {FRESH_HOURS:g}h"}
    if last["remaining_fraction"] == 0:
        zero = next(x for x in series if x["remaining_fraction"] == 0)
        seconds = reset - zero["measured_at"]
        return {**row, "pace_state": "EXHAUSTED_EARLY" if seconds > EARLY_HOURS * H else "USED",
                "reason": f"first sampled exhausted {_ts(zero['measured_at'])}, {seconds / H:.1f}h before reset"}
    if not isinstance(start, (int, float)) or not start < last["measured_at"] < reset:
        return {**row, "pace_state": "UNKNOWN", "reason": "no valid window anchor"}
    measured = last["measured_at"]
    baseline = projection_baseline(last.get("pace_since"), start, measured, reset)
    pace = project_exhaustion(last["used_fraction"], start, measured, reset, now, evidence_state="MEASURED",
                              remaining_fraction=last["remaining_fraction"], pace_since=baseline)["pace_pt"]
    if pace is None:
        return {**row, "pace_state": "UNKNOWN", "reason": "no valid window anchor"}
    state = "fast" if pace > PACE_PP else "slow" if pace < -PACE_PP else "on-pace"
    return {**row, "pace_pp": pace, "pace_state": state, **({"pace_since": baseline} if baseline else {})}


def build_report(samples: list[dict[str, Any]], *, now: float, since: float | None = None) -> dict[str, Any]:
    valid = [x for x in samples if _valid(x, now) and (since is None or x["measured_at"] >= since)]
    invalid = sum(1 for x in samples if not _valid(x, now))
    closed: list[dict[str, Any]] = []
    opened: list[dict[str, Any]] = []
    five: dict[str, dict[str, int]] = {}
    for (pool, scope), windows in sorted(_windows(valid).items()):
        if pool.endswith("5H"):
            key = _pool_label(pool, scope)
            five[key] = {"observed_windows": len(windows),
                         "observed_exhausted_windows": sum(any(x["remaining_fraction"] == 0 for x in w) for w in windows)}
            continue
        for series in windows:
            if max(x["resets_at"] for x in series) <= now:
                closed.append({**_closed(pool, series, since), "account_scope": scope or None})
            else:
                opened.append({**_open(pool, series, now), "account_scope": scope or None})
    return dict(generated_at=now, since=since, invalid_samples=invalid, closed_7d=closed, open_7d=opened, five_hour=five,
                thresholds=dict(exhausted_used=EXHAUSTED, early_hours=EARLY_HOURS, near_reset_hours=NEAR_RESET_HOURS,
                                unused_left=UNUSED_LEFT, fresh_hours=FRESH_HOURS, pace_pp=PACE_PP))


def _ts(value: float | None) -> str:
    return "-" if value is None else datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%MZ")


def render_markdown(report: dict[str, Any]) -> str:
    lines = [f"Generated {_ts(report['generated_at'])}; since {_ts(report['since'])}; invalid samples ignored: {report['invalid_samples']}.",
             f"Thresholds: exhausted = a measured 0% left; EXHAUSTED_EARLY = sampled exhaustion with > {EARLY_HOURS:g}h to reset; "
             f"POSSIBLY_UNUSED / USED = last sample within {NEAR_RESET_HOURS:g}h of reset shows > / <= {UNUSED_LEFT:.0%} left; "
             f"otherwise UNKNOWN. Open-window PACE = used% - elapsed% (fast > +{PACE_PP:g}, slow < -{PACE_PP:g}; "
             f"needs a sample <= {FRESH_HOURS:g}h old). Sampled evidence only; pools are shared by all sessions on the account.",
             "", "## Closed 7D windows", "", "| Pool | Reset | Samples | Verdict | Evidence |", "|---|---|---|---|---|"]
    for w in report["closed_7d"]:
        if w["verdict"] == "EXHAUSTED_EARLY":
            ev = (f"first sampled exhaustion between {_ts(w['first_zero_between'][0])} and {_ts(w['first_zero_between'][1])}, "
                  f"{(w['resets_at'] - w['first_zero_between'][1]) / H:.1f}h before reset; sampled exhausted span {w['observed_exhausted_hours']:.1f}h")
        elif w["verdict"] == "UNKNOWN":
            ev = w["reason"]
        else:
            ev = f"{w['left_at_last_sample']:.0%} left {w['hours_before_reset']:.1f}h before reset"
        ev += " (window cut by --since)" if w["incomplete"] else ""
        lines.append(f"| {_pool_label(*_account_pool(w))} | {_ts(w['resets_at'])} | {w['samples']} | {w['verdict']} | {ev} |")
    lines += ["", "## Open 7D windows", "", "| Pool | Resets | Left | PACE pp | State | Note |", "|---|---|---|---|---|---|"]
    for w in report["open_7d"]:
        note = w.get("reason") or f"sample age {w['age_hours']:.1f}h"
        if baseline := w.get("pace_since"):
            note += f", paced from {_ts(baseline['at'])} refill ({baseline['remaining_fraction']:.1%} left)"
        pace = f"{w['pace_pp']:.1f}" if "pace_pp" in w else "-"
        lines.append(f"| {_pool_label(*_account_pool(w))} | {_ts(w['resets_at'])} | {w['left']:.1%} | {pace} | {w['pace_state']} | {note} |")
    lines += ["", "## 5H windows", "", "| Pool | Observed windows | Observed exhausted windows |", "|---|---|---|"]
    for pool, c in report["five_hour"].items():
        lines.append(f"| {pool} | {c['observed_windows']} | {c['observed_exhausted_windows']} |")
    return "\n".join(lines) + "\n"


def _backtest_main(db: Path, as_json: bool) -> int:
    try:
        report = backtest(read_samples(db), now=time.time())
    except (sqlite3.Error, OSError) as exc:
        print(f"Cannot read quota store: {exc}", file=sys.stderr)
        return 5 if not db.is_file() else 4
    if as_json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        for window in report["windows"]:
            print(f"{_pool_label(*_account_pool(window))} reset={window['resets_at']:g} samples={window['samples']}: {window['classification']}")
        for label, count in report["summary"].items():
            print(f"{label}: {count}")
        print(f"Open: {report['open_windows']}; skipped: {report['skipped_windows']}; invalid samples: {report['invalid_samples']}")
        print("\n".join(report["notices"]))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--since", help="ISO date/time (UTC unless an offset is given); earlier samples are ignored and cut windows are marked")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--backtest", action="store_true",
                        help="score forecast classes against completed windows instead of the utilization report")
    args = parser.parse_args(argv)
    if args.backtest:
        return _backtest_main(args.db, args.json)
    since = None
    if args.since:
        parsed = datetime.fromisoformat(args.since)
        since = (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
    try:
        report = build_report(read_samples(args.db), now=time.time(), since=since)
    except (sqlite3.Error, OSError) as exc:
        print(f"Cannot read quota store: {exc}", file=sys.stderr)
        return 5 if not args.db.is_file() else 4
    print(json.dumps(report, sort_keys=True) if args.json else render_markdown(report), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
