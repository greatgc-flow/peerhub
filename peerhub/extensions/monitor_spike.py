"""Per-family `reply_complete=false` spike facts (#1154 d): one bounded read of stored terminal deliveries.

The thresholds below are the ONE source of the spike rule (CONTRIBUTING rule 13: facts, not decisions); tests import them."""
from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from peerhub._reply_completeness import reply_proof_sql
from peerhub.core.peer_kinds import CLI_PEER_ALIASES, peer_kind
from peerhub.extensions.monitor_queries import ALERT_WINDOW_S, no_bridge_monitor_tables

SPIKE_FAMILIES = tuple(CLI_PEER_ALIASES)  # the CLI peer kinds; API peers have no event stream to drift
SPIKE_CONSECUTIVE = 3  # N: the newest N terminal asks of a family were all reply_complete=false (within ALERT_WINDOW_S)
SPIKE_WINDOW_S = 900  # W: the ratio rule looks at the last 15 minutes
SPIKE_MIN_ASKS = 3  # M: the ratio rule needs at least this many terminal asks in W
SPIKE_RATIO_PCT = 30  # P: and strictly more than this percentage of them reply_complete=false
SPIKE_ROW_CAP = 200  # newest terminal deliveries read; bounds the read on a large store
SPIKE_UNKNOWN_REASON = "unknown"
SPIKE_RULE_TEXT = (f"the newest {SPIKE_CONSECUTIVE} asks of a family within {ALERT_WINDOW_S // 60} minutes, or more than "
                   f"{SPIKE_RATIO_PCT}% of at least {SPIKE_MIN_ASKS} asks in {SPIKE_WINDOW_S // 60} minutes")
_REASON_CHARS = 64

_SQL = (
    "WITH recent AS (SELECT d.seq,d.peer_id,d.terminal_at,d.result_json FROM bridge_deliveries d "
    "WHERE d.certainty='TERMINAL' AND d.result_json IS NOT NULL ORDER BY d.seq DESC LIMIT :cap) "
    "SELECT recent.peer_id,p.adapter_ref,CAST(strftime('%s',recent.terminal_at) AS REAL) AS ended,"
    f"({reply_proof_sql('recent.result_json')}) AS proof,"
    "CASE WHEN json_valid(recent.result_json) AND json_type(recent.result_json,'$.reason')='text' "
    f"THEN substr(json_extract(recent.result_json,'$.reason'),1,{_REASON_CHARS}) END AS reason "
    "FROM recent LEFT JOIN peers p ON p.peer_id=recent.peer_id "
    "ORDER BY (ended IS NULL),ended DESC,recent.seq DESC"  # newest = latest terminal_at, then seq
)


def read_reply_spikes(conn: sqlite3.Connection, now: float) -> tuple[list[dict[str, Any]] | None, str]:
    """(the spiking families, the source state) from the newest stored terminal deliveries. The state is `read`, `error`
    (the SQL failed: no spikes, not "no spike") or `truncated` (the cap was reached and the oldest row is still inside the
    alert window, so a family may be cut out). A store without the deliveries table has none: `read`."""
    try:
        rows = conn.execute(_SQL, {"cap": SPIKE_ROW_CAP}).fetchall()
    except sqlite3.Error as exc:
        return ([], "read") if no_bridge_monitor_tables(conn, exc) else (None, "error")
    ended = [row["ended"] for row in rows if isinstance(row["ended"], (int, float))]
    cut = len(rows) >= SPIKE_ROW_CAP and bool(ended) and now - min(ended) <= ALERT_WINDOW_S
    spikes = reply_spikes([(row["peer_id"], row["adapter_ref"], row["ended"], row["proof"], row["reason"]) for row in rows], now)
    return spikes, "truncated" if cut else "read"


def reply_spikes(rows: Iterable[tuple[Any, Any, Any, Any, Any]], now: float) -> list[dict[str, Any]]:
    """Rows are (peer_id, adapter_ref, ended_epoch, proof, reason); newest = latest ended time. One entry per spiking family, in
    SPIKE_FAMILIES order; `rule` is `ratio` when the window rule holds, else `consecutive`."""
    by_family: dict[str, list[tuple[float, bool, str]]] = {}
    ordered = sorted(rows, key=lambda r: -r[2] if isinstance(r[2], (int, float)) else float("inf"))  # stable: ties keep the given order
    for peer_id, adapter_ref, ended, proof, reason in ordered:
        family = peer_kind(adapter_ref if isinstance(adapter_ref, str) else None, str(peer_id))
        if family not in SPIKE_FAMILIES or not isinstance(ended, (int, float)) or now - ended > ALERT_WINDOW_S:
            continue
        by_family.setdefault(family, []).append(
            (float(ended), proof == "incomplete", reason if isinstance(reason, str) and reason else SPIKE_UNKNOWN_REASON))
    spikes: list[dict[str, Any]] = []
    for family in SPIKE_FAMILIES:
        asks = by_family.get(family, [])
        recent = [ask for ask in asks if now - ask[0] <= SPIKE_WINDOW_S]
        bad = [ask for ask in recent if ask[1]]
        ratio = len(recent) >= SPIKE_MIN_ASKS and len(bad) * 100 > SPIKE_RATIO_PCT * len(recent)
        newest = asks[:SPIKE_CONSECUTIVE]
        consecutive = len(newest) == SPIKE_CONSECUTIVE and all(ask[1] for ask in newest)
        if not (ratio or consecutive):
            continue
        counted = bad if ratio else newest
        reasons = Counter(ask[2] for ask in counted)
        top = sorted(reasons.items(), key=lambda item: (-item[1], item[0]))[0][0]
        spikes.append({"peer": family, "rule": "ratio" if ratio else "consecutive",
                       "incomplete": len(bad) if ratio else len(newest), "total": len(recent) if ratio else len(newest),
                       "window_s": SPIKE_WINDOW_S if ratio else None, "top_reason": top})
    return spikes


def spike_text(spike: Mapping[str, Any]) -> str:
    """`reply_incomplete 5/6 in 15m (top: REASON)` or `reply_incomplete 3/3 last asks (top: REASON)`."""
    scope = f"in {int(spike['window_s']) // 60}m" if spike["window_s"] else "last asks"
    return f"reply_incomplete {spike['incomplete']}/{spike['total']} {scope} (top: {spike['top_reason']})"
