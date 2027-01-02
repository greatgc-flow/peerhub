"""Design 08 D4: the decision view of `diag --plan` (compact text, additive JSON keys and the --monitor summary)."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from math import ceil, floor
import time
from typing import Any, Literal, TypedDict, cast

from peerhub.cli.compact_units import format_compact
from peerhub.cli.decision_options import PaceCeiling
from peerhub.cli.host_format import cpu_ram_fields, gpu_fields, gpu_readings, run_line
from peerhub.cli.monitor_format import ordered_pools
from peerhub.cli.profile_cost_view import DEFAULT_MIN_SCORE, RATE_NOTE, cost_label
from peerhub.core.load_limits import CPU_BUSY_WARN_PCT, MIN_FREE_RAM_GB
from peerhub.core.peer_kinds import DISPATCH_PEER_ORDER
from peerhub.core.quota_policy import PLAN_REST_PACE_PT, PaceValue, format_left_percent, format_pace
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text, format_duration
from peerhub.extensions.cache_estimate import lead_cache_line
from peerhub.extensions.diag import REFRESH_OMITTED_KEY
from peerhub.extensions.diag_read_model import plan_action
from peerhub.extensions.dispatch_policy import StartDecision
from peerhub.extensions.monitor_alerts import FACT_ALERT_FIELDS
from peerhub.extensions.observation_model import NOT_REPORTED_REASON, QUOTA_PROBE_LOAD_DELAY, QUOTA_PROBE_LOAD_LABEL
from peerhub.extensions.quota_projection import THREAT_PROJECTED_PERCENT, exact_used_share, scoped_parent_ref
from peerhub.extensions.quota_windows import pool_family

PLAN_DO = {"spend": "use", "hold": "ok", "rest": "rest", "blocked": "wait"}
PLAN_DO_LEGEND = "(rest: PICK skips it, it blocks no ask; wait: empty, gated or unknown)"
SKIP_REASONS_SHOWN = 3
USABLE_SHOWN = 6
SUMMARY_POOLS_CAP = 12
SUMMARY_POOL_COLS = ["ref", "state", "left_pct", "pace_pp", "resets_in", "resets_at", "action"]
SUMMARY_MORE = ["--monitor capacity", "--monitor activity", "--monitor sessions", "--monitor system", "--monitor all"]
DECISION_GROUPS = ("activity", "capacity", "system")  # the monitor groups behind the alerts, leads and HOST
REFRESH_OMITTED_TEXT = " | not reported by the last refresh"  # #1201: no refresh hint, another would omit it again


def _peer_rank(peer: str) -> int:
    return DISPATCH_PEER_ORDER.index(peer) if peer in DISPATCH_PEER_ORDER else len(DISPATCH_PEER_ORDER)


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _not_before_times(at: float, wait: float) -> tuple[str, str]:
    exact = datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")
    minute = datetime.fromtimestamp(ceil(at / 60) * 60, timezone.utc)
    return exact, minute.strftime("%H:%MZ" if wait < 86400 else "%m-%d %H:%MZ")


def _reset_text(read_at: float, seconds: float | None) -> str:
    if seconds is None:
        return "?"
    at = datetime.fromtimestamp(read_at + seconds, timezone.utc)
    return f"in {format_duration(seconds)} ({at.strftime('%H:%MZ' if seconds < 86400 else '%m-%d %H:%MZ')})"


NO_PICK_REASON = "no profiles in scope"

_PICK_QUOTA_BLOCKERS = {"scope_mismatch": "account scope mismatch", "legacy_scope": "aged account scope",
                        "no_observation": "unmeasured pool", "probe_failed": "quota probe failed",
                        "probe_incomplete": "quota probe incomplete", "reset_elapsed": "quota reset elapsed"}
_PICK_POOL_BLOCKERS = {"stale": "aged quota", "rest": "quota pace calls for rest", "blocked": "blocked pool"}


def _pick_ready(row: Mapping[str, Any]) -> bool:
    """#808: aged quota degrades confidence, not eligibility (R-dispatch-stale-warning): a stale window that still
    shows a positive reserve qualifies, ranked after fresh ones. A stale zero or unknown reserve stays blocked."""
    if row["group"] == "eligible":
        return True
    left = finite_number(row.get("effective_left_pct", row.get("left_pct")))
    return row["group"] == "stale" and row.get("action") == "hold" and left is not None and left > 0


def _pick_pool_blocker(row: Mapping[str, Any]) -> str:
    return (_PICK_QUOTA_BLOCKERS.get(str(row.get("quota_reason") or ""))
            or _PICK_POOL_BLOCKERS.get(row["group"], "unmeasured pool"))


def _profile_blocker(facts: Mapping[str, Any], *, deferred: bool, include_top: bool) -> str | None:
    return ("deferred" if deferred else "excluded" if facts.get("excluded")
            else "compatibility alias" if facts.get("alias_of")
            else "no quota pool" if facts.get("mapping") == "n/a"
            else "unverified mapping" if facts.get("mapping") != "verified"
            else "top tier" if facts.get("tier") == "top" and not include_top else None)


def _profile_refs(peer: str, facts: Mapping[str, Any]) -> list[str]:
    return [pool if pool.startswith("quota:") else f"quota:{peer}:{pool}" for pool in facts["pools"]]


def _routing_pace(row: Mapping[str, Any]) -> float | None:
    return row.get("routing_pace_pt", row.get("pace_pt"))


def _pace_source(readings: Sequence[dict[str, Any]], by_ref: Mapping[str, list[dict[str, Any]]]
                 ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The reading whose PACE a profile is routed (and held to a ceiling) by, and the pool that PACE belongs to."""
    pace_row = max((row for row in readings if _routing_pace(row) is not None),
                   key=lambda row: cast(float, _routing_pace(row)), default=None)
    if pace_row is None:
        return None, None
    return pace_row, next(iter(by_ref.get(str(pace_row.get("_routing_pool_ref")), [])), pace_row)


def _above(pace: object, limit: float | None) -> bool:
    if pace is None or limit is None:
        return False
    return pace.exact > Decimal(str(limit)) if isinstance(pace, PaceValue) else cast(float, pace) > limit


def _pace_scan(data: Mapping[str, object], *, deferred_kinds: frozenset[str],
               include_top: bool, ceiling: PaceCeiling | None = None
               ) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, dict[str, Any]]]:
    """Rank eligible profiles by freshness, lowest limiting PACE, usable rate, reserve and profile ID."""
    profiles = cast(dict[str, dict[str, Any]], data["profiles"])
    by_ref: dict[str, list[dict[str, Any]]] = {}
    for pool in cast(list[dict[str, Any]], data["pools"]):
        by_ref.setdefault(pool["resource_pool_ref"], []).append(pool)
    ranked: list[tuple[tuple[bool, float, float, float, str], dict[str, Any]]] = []
    blocked: dict[str, str] = {}
    routes: dict[str, dict[str, Any]] = {}
    for name, facts in profiles.items():
        peer = name.partition(".")[0]
        refs = _profile_refs(peer, facts)
        readings = [row for ref in refs for row in by_ref.get(ref, []) if row["group"] != "n/a"]
        unready = [row for row in readings if not _pick_ready(row)]
        pace_row, pace_source = _pace_source(readings, by_ref)
        pace = None if pace_row is None else _routing_pace(pace_row)
        limit = None if ceiling is None else ceiling.limit(peer, cast(float, data["read_at"]))
        above_ceiling = _above(pace, limit)
        exhausted = next((row for row in unready
                          if row.get("effective_left_pct", row.get("left_pct")) == 0), None)
        profile_reason = _profile_blocker(facts, deferred=peer in deferred_kinds, include_top=include_top)
        pool_reason = (
            _pick_pool_blocker(exhausted) if exhausted is not None
            else "pace unknown (ceiling)" if limit is not None and pace is None
            else f"over ceiling {limit:g}pp" if above_ceiling
            else "unmeasured pool" if any(ref not in by_ref for ref in refs) or not readings
            else _pick_pool_blocker(unready[0]) if unready else None)
        reason = (pool_reason or profile_reason if profile_reason in ("top tier", "compatibility alias")
                  else profile_reason or pool_reason)
        aged = any(row["group"] == "stale" for row in readings)
        empty: dict[str, Any] = {}
        limiting = min(readings, key=lambda row: (
            row.get("effective_left_pct", row.get("left_pct")) is None,
            row.get("effective_left_pct", row.get("left_pct")) or 0, row["resource_pool_ref"]), default=empty)
        pace_health = cast(dict[str, Any], (pace_source or empty).get("health") or {})
        over_pace = pace_health.get("state") == "fast"
        pace_limits = above_ceiling or (pool_reason == "quota pace calls for rest" and over_pace)
        observed: dict[str, Any] = exhausted or (pace_source if pace_limits else None) or (
            unready[0] if unready else pace_source or limiting)
        health = cast(dict[str, Any], observed.get("health") or {})
        routes[name] = {"pool": observed.get("resource_pool_ref"),
                        "left_pct": observed.get("effective_left_pct", observed.get("left_pct")),
                        "pace_pp": health.get("effective_pace_pt", observed.get("pace_pt")),
                        "aged": aged or any(row.get("stale") for row in readings),
                        "resets_in_s": finite_number(health.get(
                            "effective_reset_in_seconds", observed.get("resets_in_seconds"))),
                        "pool_state": health.get("state"),
                        "over_pace": over_pace}
        if reason is not None:
            blocked[name] = reason
            continue
        left = limiting.get("effective_left_pct", limiting["left_pct"])
        rate = facts.get("usable_pct", 0)
        ranked.append(((aged, float("inf") if pace is None else pace, -rate, -left, name),
                       {"profile": name, "pool": limiting["resource_pool_ref"], "left_pct": left, "aged": aged,
                        "pace_pp": pace, "usable_pct": facts.get("usable_pct")}))
    return [entry for _, entry in sorted(ranked, key=lambda item: item[0])], blocked, routes


def plan_pick_scan(data: Mapping[str, object], *, deferred_kinds: frozenset[str] = frozenset(),
                   include_top: bool = False, ceiling: PaceCeiling | None = None) -> tuple[list[dict[str, Any]], dict[str, int]]:
    candidates, blocked, _ = _pace_scan(data, deferred_kinds=deferred_kinds, include_top=include_top, ceiling=ceiling)
    return candidates, dict(Counter(blocked.values()))


def plan_candidates(data: Mapping[str, object], *, deferred_kinds: frozenset[str] = frozenset(),
                    include_top: bool = False) -> list[dict[str, Any]]:
    """Eligible profiles in --pick order."""
    return plan_pick_scan(data, deferred_kinds=deferred_kinds, include_top=include_top)[0]


def no_pick_reason(skipped: Mapping[str, int]) -> str:
    """The empty PICK names why profiles were skipped, most frequent first."""
    counts = sorted(skipped.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{reason} {count}" for reason, count in counts) if counts else NO_PICK_REASON


class ValueProfile(TypedDict):
    state: Literal["blocked", "eligible", "winner"]
    block_reason: str | None


@dataclass(frozen=True)
class ValueDecision:
    candidates: list[dict[str, Any]]
    pace_blocked: Mapping[str, str]
    profiles: dict[str, ValueProfile]
    winners: list[dict[str, Any]]
    best_score_pct: float | None
    routes: Mapping[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])

    @property
    def pick(self) -> dict[str, Any] | None:
        return next(iter(self.winners), None)

    @property
    def recommendation(self) -> dict[str, Any] | None:
        first = next(iter(self.candidates), None)
        if first is None:
            return None
        peer = first["profile"].partition(".")[0]
        return next((row for row in self.winners if row["profile"].partition(".")[0] == peer), first)

    @property
    def skipped(self) -> dict[str, int]:
        return dict(Counter(reason for facts in self.profiles.values() if (reason := facts["block_reason"]) is not None))

    @property
    def winner_names(self) -> frozenset[str]:
        return frozenset(name for name, facts in self.profiles.items() if facts["state"] == "winner")


def value_choices(candidates: list[dict[str, Any]], profiles: Mapping[str, dict[str, Any]], *,
                  pace_blocked: Mapping[str, str] | None = None, min_score: float = DEFAULT_MIN_SCORE) -> ValueDecision:
    """Keep pace order between comparable pool groups, then rank cost and time within each group."""
    families: dict[tuple[str, str, str], dict[str, dict[str, Any] | None]] = {}
    pace_blocked = pace_blocked or {}
    facts_by_profile: dict[str, ValueProfile] = {name: {"state": "blocked", "block_reason": reason}
                                                 for name, reason in pace_blocked.items()}
    best_score: float | None = None
    reason = f"cheapest at >={min_score:g}%"
    for candidate in candidates:
        name = candidate["profile"]
        facts = profiles[name]
        bench, rate = facts.get("bench"), facts.get("rate")
        scope, _, pool = candidate["pool"].rpartition(":")
        family = pool_family(pool)
        units = families.setdefault((name.partition(".")[0], scope, family if family != "?" else pool), {})
        if rate is not None:
            units.setdefault(rate["unit"], None)
        score = bench.get("score_pct") if bench is not None else None
        if score is not None:
            best_score = score if best_score is None else max(best_score, score)
        why = "no bench" if bench is None else "no rate" if rate is None else None
        if why is None and (score is None or score < min_score):
            why = "below score bar"
        if why is not None:
            facts_by_profile[name] = {"state": "eligible", "block_reason": why}
            continue
        assert bench is not None and rate is not None
        facts_by_profile[name] = {"state": "eligible", "block_reason": None}
        unit = rate["unit"]
        previous = units[unit]
        if previous is None or (bench["cost"], bench["seconds"], name) < (previous["cost"], previous["seconds"], previous["profile"]):
            units[unit] = {**candidate, "by": "value", "cost": bench["cost"], "unit": unit,
                            "seconds": bench["seconds"], "score_pct": score, "model": bench["model"],
                            "effort": bench["effort"], "reason": reason}
    winners = [pick for units in families.values() if (pick := next((row for row in units.values() if row is not None), None))]
    for winner in winners:
        facts_by_profile[winner["profile"]]["state"] = "winner"
    return ValueDecision(candidates, pace_blocked, facts_by_profile, winners, best_score)


def plan_value_decision(data: Mapping[str, object], *, min_score: float = DEFAULT_MIN_SCORE,
                        deferred_kinds: frozenset[str] = frozenset(), include_top: bool = False,
                        ceiling: PaceCeiling | None = None) -> ValueDecision:
    """Compute cost eligibility and winners once from the plan's routing facts."""
    candidates, blocked, routes = _pace_scan(data, deferred_kinds=deferred_kinds, include_top=include_top, ceiling=ceiling)
    return replace(value_choices(candidates, cast(dict[str, dict[str, Any]], data["profiles"]),
                                 pace_blocked=blocked, min_score=min_score), routes=routes)


def decision_host(system: Mapping[str, Any]) -> dict[str, Any]:
    cpu = finite_number(system.get("cpu_busy_pct"))
    ram = finite_number(system.get("ram_free_gb"))
    hold = (cpu is not None and cpu >= CPU_BUSY_WARN_PCT) or (ram is not None and ram < MIN_FREE_RAM_GB)
    return {"cpu_pct": cpu, "ram_free_gib": ram,
            "hold_new_lanes": True if hold else None if cpu is None or ram is None else False}


def decision_board(data: Mapping[str, object], value: ValueDecision, frame: Mapping[str, Any] | None) -> dict[str, Any]:
    """The same stored values feed the family lines and the expanded monitor table."""
    families: dict[str, list[dict[str, Any]]] = {}
    profiles = cast(dict[str, dict[str, Any]], data["profiles"])
    winners: dict[str, dict[str, Any]] = {}
    for pick in value.winners:
        winners.setdefault(pick["profile"].partition(".")[0], pick)
    for name, facts in profiles.items():
        if facts.get("mapping") == "n/a":
            continue
        peer, _, _ = name.partition(".")
        profile = value.profiles[name]
        route = value.routes[name]
        rate = cast(dict[str, Any], facts.get("rate") or {})
        bench = cast(dict[str, Any], facts.get("bench") or {})
        score = bench.get("score_pct")
        chosen = winners.get(peer)
        winner = chosen is not None and chosen["profile"] == name
        reason = profile["block_reason"]
        if route["pool_state"] == "out" and reason == "blocked pool":
            reason = "pool out"
        elif reason == "quota pace calls for rest" or (name not in value.pace_blocked and route["over_pace"]):
            reason = "over pace"
        families.setdefault(peer, []).append({
            **route, "profile": name, "effort": facts.get("cost_effort", facts.get("effort")),
            "score": score, "cost": bench.get("cost"), "unit": rate.get("unit"), "seconds": bench.get("seconds"),
            "state": "winner" if winner else "eligible" if profile["state"] == "winner" else profile["state"],
            "reason": reason or ("stale reading" if route["aged"] else "ok"),
            "rate": facts.get("rate"), "bench": facts.get("bench"),
        })
    ranked: dict[str, int] = {}
    profile_rank: dict[str, int] = {}
    for index, entry in enumerate(value.candidates):
        ranked.setdefault(entry["profile"].partition(".")[0], index)
        profile_rank[entry["profile"]] = index
    rows: list[dict[str, Any]] = []
    for peer in sorted(families, key=lambda peer: (ranked.get(peer, len(value.candidates)), _peer_rank(peer), peer)):
        candidates = sorted(families[peer], key=lambda row: (
            row["state"] != "winner",
            bool(profiles[row["profile"]].get("tier") == "top" or profiles[row["profile"]].get("alias_of")),
            row["profile"] in value.pace_blocked, row["score"] is None, -(row["score"] or 0),
            profile_rank.get(row["profile"], len(profile_rank)),
            cast(dict[str, Any], row["rate"] or {}).get("output", float("inf")), row["profile"]))
        rows.append({"peer": peer, "candidates": candidates})
    host, lead = decision_environment(frame, cast(dict[str, Any], data.get("load") or {}))
    pick = value.recommendation
    return {"families": rows, "host": host, "lead": lead, "next": None if pick is None else pick["profile"]}


def decision_environment(frame: Mapping[str, Any] | None, load: Mapping[str, Any] | None = None
                         ) -> tuple[dict[str, Any], dict[str, Any]]:
    activity = _group_data(frame, "activity") or {}
    leads = cast(list[dict[str, Any]], activity.get("leads") or [])
    sessions = [cast(dict[str, Any], lead["session"]) for lead in leads if lead.get("session") is not None]
    readings = [(finite_number(evidence.get("at", session.get("context_at"))) or 0,
                 finite_number(evidence.get("tokens", session.get("context_tokens"))))
                for session in sessions
                for evidence in [cast(dict[str, Any], session.get("_context_evidence") or {})]]
    _, tokens = max(((at, tokens) for at, tokens in readings if tokens is not None and tokens >= 0),
                    key=lambda reading: reading[0], default=(0, None))
    lead: dict[str, Any] = {"context_tokens": tokens}
    view = frame or {}
    if (now := finite_number(view.get("read_at"))) is not None:
        elapsed = finite_number(view.get("display_elapsed_seconds")) or 0
        if line := lead_cache_line(sessions, now + max(0, elapsed)):
            lead["cache_line"] = line
    return decision_host(_group_data(frame, "system") or load or {}), lead


def decision_context(lead: Mapping[str, Any]) -> str:
    return format_compact(lead["context_tokens"])


def decision_cells(row: Mapping[str, Any]) -> tuple[str, str, str, str, str, str, str, str]:
    label = cost_label(row["profile"].partition(".")[2], row["effort"]) if row["effort"] else (
        clean_text(row["profile"].partition(".")[2]) + "@?")
    score = "?" if row["score"] is None else "100%" if row["score"] == 100 else f"{floor(row['score'] * 10) / 10:.1f}%"
    cost, unit = row["cost"], row["unit"]
    cost_text = ("?" if cost is None or unit is None else f"${cost:.2f}" if unit == "usd" and round(cost, 2) == cost
                 else f"${cost:g}" if unit == "usd"
                 else f"{cost:g} cr" if unit == "credits" else f"{cost:g} {clean_text(unit)}")
    seconds = row["seconds"]
    elapsed = ("?" if seconds is None else f"{int(seconds) // 60}m{int(seconds) % 60:02}s"
               if seconds >= 60 else f"{seconds:g}s")
    pool = "?" if row["pool"] is None else clean_text(row["pool"].rpartition(":")[2])
    left = "?" if row["left_pct"] is None else format_left_percent(row["left_pct"] / 100)
    pace = "?" if row["pace_pp"] is None else f"{format_pace(row['pace_pp'])}pp"
    reason = row["reason"]
    if row["aged"] and reason != "stale reading":
        reason += ", stale reading"
    reset = row["resets_in_s"]
    if reset is not None and reset > 0 and reason in {"ok", "pool out"}:
        reason += f", {'back' if reason == 'pool out' else 'resets'} {format_duration(reset)}"
    return label, score, cost_text, elapsed, pool, left, pace, reason


def _decision_lines(board: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for family in board["families"]:
        row = family["candidates"][0]
        label, score, cost, elapsed, pool, left, pace, reason = decision_cells(row)
        mark = "*" if row["state"] == "winner" else ""
        task_cost = "?" if cost == "?" else f"{cost}/task"
        lines.append(f"DECIDE {clean_text(family['peer'])} {label}{mark} {score} {task_cost} {elapsed}"
                     f" pool={pool} left={left} pace={pace} | {reason}")
    return lines


def value_pick(data: Mapping[str, object], *, min_score: float, deferred_kinds: frozenset[str],
               include_top: bool, ceiling: PaceCeiling | None = None) -> dict[str, Any]:
    decision = plan_value_decision(data, min_score=min_score, deferred_kinds=deferred_kinds,
                                   include_top=include_top, ceiling=ceiling)
    skipped = decision.skipped
    pick = decision.pick
    return {"by": "value", "pick": pick, "min_score_pct": min_score, "best_score_pct": decision.best_score_pct,
            "reason": pick["reason"] if pick else no_pick_reason(skipped), "skipped": skipped}


def render_value_pick(result: Mapping[str, Any]) -> str:
    pick = result["pick"]
    skipped = result["skipped"]
    if pick is None:
        score = result["best_score_pct"]
        best = "-" if score is None else f"{score:g}%"
        line = f"PICK none by=value reason={result['reason']} | best score={best} | bar={result['min_score_pct']:g}%"
        pact_reasons = result.get("pact_reasons")
        return line + (" | " + ", ".join(pact_reasons) if pact_reasons else "")
    line = (f"PICK {clean_text(pick['profile'])} by=value {pick['cost']:g} {pick['unit']}/task "
            f"score={pick['score_pct']:g}% ({pick['reason']}) pool={clean_text(pick['pool'])}")
    if pick["aged"]:
        line += " evidence=aged"
    return line + (f" | skipped {no_pick_reason(skipped)}" if skipped else "")


def _ordered(data: Mapping[str, object]) -> tuple[list[tuple[dict[str, Any], int]], int]:
    """Non-n/a plan pools once per ref, in the monitor's D1 order, and the count of n/a pools."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    na = 0
    for row in cast(list[dict[str, Any]], data["pools"]):
        ref = str(row["resource_pool_ref"])
        if row["action"] == "n/a":
            na += 1
            continue
        if ref in seen:
            continue
        seen.add(ref)
        health = row["health"]
        left = finite_number(row.get("effective_left_pct"))
        state = "aged" if row.get("quota_reason") == "legacy_scope" else str(health["state"])
        rows.append({"peer": row["peer"], "pool": row["pool"], "pool_ref": ref, "state": state,
                     "aged": bool(row["stale"]), "reason": "", "retired": False, "family": pool_family(str(row["pool"])),
                     "profiles": row.get("profiles") or [], "pace_pt": row.get("routing_pace_pt"),
                     "health": {"stale": bool(row["stale"]), "state": state,
                                "remaining_fraction": None if left is None else left / 100},
                     "_plan": row})
    return ordered_pools(rows), na


def _design_pool(row: Mapping[str, Any], read_at: float) -> dict[str, Any]:
    plan = cast(dict[str, Any], row["_plan"])
    reset = finite_number(plan.get("resets_in_seconds"))
    reset_at = None if reset is None else read_at + reset
    countdown = None if reset is None or reset <= 0 else int(reset)
    usable_reset = finite_number(cast(dict[str, Any], plan["health"]).get("effective_reset_in_seconds"))
    forecast = plan.get("forecast")
    own_action, _ = plan_action(plan["left_pct"], plan.get("pace_pt"), forecast if isinstance(forecast, str) else "")
    return {"ref": row["pool_ref"], "peer": row["peer"], "parent": plan.get("parent"), "state": row["state"],
            "left_pct": plan["left_pct"], "pace_pp": row["pace_pt"],
            **({"pace_since": plan["pace_since"]} if "pace_since" in plan else {}),
            "resets_at": None if reset_at is None else _utc(reset_at), "_reset_at": reset_at,
            "resets_in_s": countdown, "action": PLAN_DO.get(str(plan["action"]), "wait"), "group": plan["group"],
            # Shown only: `next` and the refresh choice read the window's own `left_pct` and `resets_*` above.
            "effective_left_pct": plan.get("effective_left_pct"), "own_left_pct": plan.get("own_left_pct"),
            "limited_by": plan.get("limited_by"), "stale": bool(plan.get("stale")),
            "effective_resets_at": None if usable_reset is None else _utc(read_at + usable_reset),
            "effective_resets_in_s": None if usable_reset is None or usable_reset <= 0 else int(usable_reset),
            "pick_ready": _pick_ready(plan), "age_seconds": plan.get("age_seconds"),
            "binding_ref": f"{row['pool_ref'].rpartition(':')[0]}:{plan['binding']}",
            "own_blocked": own_action in {"blocked", "rest"},
            **({"quota_reason": plan["quota_reason"], "last_observation": plan["last_observation"]}
               if plan.get("quota_reason") else {}),
            **({"probe_reason": plan["probe_reason"]} if plan.get("probe_reason") else {}),
            **({REFRESH_OMITTED_KEY: plan[REFRESH_OMITTED_KEY]} if plan.get(REFRESH_OMITTED_KEY) is not None else {})}


def _alert_action(alert: Mapping[str, Any]) -> str:
    ask = alert.get("ask")
    if isinstance(ask, str) and ask:
        if alert.get("code") == "a1" and alert.get("kind") == "empty":
            return f"peerhub result {clean_text(ask)}"
        return f"peerhub monitor open {clean_text(ask)}"
    return f"peerhub explain {clean_text(alert.get('code') or 'monitor-states')}"


PLAN_ALERT_WINDOW_S = 7 * 86400  # a plan change is shown for a week after it was first reported
_PLAN_ALERT_ACTION = "plan is display only; check the subscription (peerhub monitor accounts)"


def plan_alerts(items: Sequence[Mapping[str, Any]], history: Mapping[str, list[tuple[float, str]]],
                read_at: float) -> list[dict[str, Any]]:
    """#1114, display only (X5: planType is never branched on): ALERT rows for (1) a cc/cx plan that differs from the
    previously reported plan and (2) a complete quota response with every configured pool of a peer ABSENT."""
    alerts: list[dict[str, Any]] = []
    for peer, plans in history.items():  # newest first
        if not plans:
            continue
        current = plans[0][1]
        since = plans[0][0]
        for at, plan in plans[1:]:
            if plan != current:
                if read_at - since <= PLAN_ALERT_WINDOW_S:
                    alerts.append({"code": f"{peer}_plan_changed", "subject": peer, "severity": "high",
                                   "kind": f"plan {plan} -> {current} since {datetime.fromtimestamp(since, timezone.utc):%m-%d %H:%MZ}",
                                   "action": _PLAN_ALERT_ACTION})
                break
            since = at
    by_peer: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        if item.get("kind") == "quota":
            by_peer.setdefault(str(item["subject_ref"]), []).append(item)
    for peer, rows in sorted(by_peer.items(), key=lambda pair: (_peer_rank(pair[0]), pair[0])):
        pools = [row for row in rows if row.get("resource_pool_ref") is not None]
        if any(row.get("resource_pool_ref") is None and row.get("stored_state") != "MEASURED" for row in rows):
            continue  # a failed probe is not a complete response
        if pools and all(row.get("stored_state") == "ABSENT"
                         and str(row["payload"].get("reason") or "").startswith(NOT_REPORTED_REASON) for row in pools):
            names = ", ".join(clean_text(str(row["resource_pool_ref"]).rsplit(":", 1)[-1]) for row in pools)
            alerts.append({"code": f"{peer}_pools_absent", "subject": peer, "severity": "high",
                           "kind": f"{names} not reported (subscription lapsed?)", "action": _PLAN_ALERT_ACTION})
    return alerts


def _group_data(frame: Mapping[str, Any] | None, group: str) -> dict[str, Any] | None:
    groups = cast(dict[str, Any], (frame or {}).get("groups") or {})
    data = cast(dict[str, Any], groups.get(group) or {}).get("data")
    return cast(dict[str, Any], data) if isinstance(data, dict) else None


def _host(frame: Mapping[str, Any] | None, version: str) -> dict[str, Any]:
    data = _group_data(frame, "system") or {}
    gpus = gpu_readings(data)
    from peerhub.cli.update import read_latest_cache, update_available

    installed = data.get("version") or version or "unknown"
    cached = read_latest_cache()
    latest = None
    if cached is not None and update_available(installed, cached["latest"]):
        seconds = max(0, int(time.time() - cached["checked_at"]))
        age = f"{seconds // 86400}d" if seconds >= 86400 else f"{seconds // 3600}h" if seconds >= 3600 else f"{seconds // 60}m"
        latest = f"{cached['latest']} (checked {age} ago)"
    return {"version": installed, "latest": latest, "upgrade": "unknown",
            "cpu_pct": data.get("cpu_busy_pct"), "ram_free_gib": data.get("ram_free_gb"),
            "ram_total_gib": data.get("ram_total_gb"), "gpus": gpus}


def plan_decision(data: Mapping[str, object], *, frame: Mapping[str, Any] | None,
                  admission: Mapping[str, StartDecision], deferred_kinds: frozenset[str], version: str,
                  include_top: bool = False, caps: tuple[int, Mapping[str, int]] | None = None,
                  pool_filter: bool = False, plan_alert_rows: list[dict[str, Any]] | None = None,
                  ceiling: PaceCeiling | None = None,
                  later: Callable[[float], Mapping[str, object]] | None = None,
                  windows: Callable[[], Sequence[Mapping[str, Any]]] = tuple) -> dict[str, Any]:
    """The design 08 decision fields, with optional (total, per-peer kind) workspace pact caps. `later` builds the
    plan data of an instant; with it, a plan with nothing to pick names the earliest time that would have a pick.
    `windows` gives all the fresh readings whose resets and thresholds that search tries."""
    read_at = float(cast(float, data["read_at"]))
    load = cast(dict[str, Any], data.get("load") or {})
    peers = cast(dict[str, dict[str, Any]], load.get("peers") or {})
    ordered, na = _ordered(data)
    value = plan_value_decision(data, deferred_kinds=deferred_kinds, include_top=include_top, ceiling=ceiling)
    candidates, skipped = value.candidates, dict(Counter(value.pace_blocked.values()))
    profiles = cast(dict[str, dict[str, Any]], data["profiles"])
    usable = {entry["profile"] for entry in candidates}
    reset_profiles: list[list[str]] = []
    if not candidates:
        na_refs = {row["resource_pool_ref"] for row in cast(list[dict[str, Any]], data["pools"])
                   if row["group"] == "n/a"}
        for name, facts in profiles.items():
            peer = name.partition(".")[0]
            if _profile_blocker(facts, deferred=peer in deferred_kinds, include_top=include_top) is None:
                reset_profiles.append([ref for ref in _profile_refs(peer, facts) if ref not in na_refs])
    raw_alerts = (frame or {}).get("alerts")
    alerts = None if not isinstance(raw_alerts, list) else [
        {"code": alert.get("code"), "subject": alert.get("subject"), "kind": alert.get("kind"),
         "severity": alert.get("severity"), "action": _alert_action(alert),
         **{key: alert[key] for key in FACT_ALERT_FIELDS if key in alert}}  # #1154: structured per-family facts
        for alert in cast(list[dict[str, Any]], raw_alerts)]
    total: int | None = None if caps is None else caps[0]
    peer_caps: Mapping[str, int] = {} if caps is None else caps[1]
    rows: list[dict[str, Any]] = [{"peer": peer, "used": peers[peer].get("active"), "cap": peer_caps.get(peer)}
            for peer in sorted(peers, key=lambda peer: (_peer_rank(peer), peer))]
    if alerts is not None:
        alerts[:0] = _cap_alerts(rows, candidates)
    if plan_alert_rows:  # a local fact never hides an unread monitor alert source
        unread = [] if alerts is not None else [{"code": "alerts_unread", "subject": "alerts", "kind": "unread",
                                                 "severity": "high", "action": "peerhub monitor"}]
        alerts = [*(alerts or []), *unread, *plan_alert_rows]
    shared = (frame or {}).get("decision")
    leads = shared.get("leads") if shared else None
    pools = [{**_design_pool(row, read_at), "depth": depth} for row, depth in ordered]
    best = value.recommendation
    pick = None if best is None else {"profile": best["profile"], "pool": best["pool"],
                                     "reason": best.get("reason", "eligible"), "aged": best["aged"]}
    empty_reason = None if candidates else no_pick_reason(skipped)
    not_before = (_not_before(data, later, windows(), pools, deferred_kinds=deferred_kinds, include_top=include_top,
                              ceiling=ceiling)
                  if later is not None and reset_profiles else None)  # empty when something is pickable
    next_step = _plan_next(pools, reset_profiles, pick, read_at, empty_reason, not_before)
    for pool in pools:
        del pool["_reset_at"]
    return {
        "read_at": read_at,
        "host": _host(frame, version),
        "running": {"used": load.get("active"), "cap": total, "mine": load.get("active_mine")},
        "peers": rows,
        "leads": None if leads is None else [leads["verified_busy"], leads["verified_live"]],
        "monitor_decision": shared,
        "pool_filter": pool_filter,
        "start_admission": {peer: {"allowed": decision.allowed, "reason": decision.reason}
                            for peer, decision in admission.items()} or None,
        "alerts": alerts,
        "alert_sources": (frame or {}).get("alert_sources"),
        "pools": pools,
        "profiles": [{"name": name, "pools": facts["pools"], "eligible": name in usable,
                      "usable_pct": facts.get("usable_pct"), "tier": facts.get("tier", "standard")}
                     for name, facts in profiles.items()],
        "board": decision_board(data, value, frame),
        "show_board": any("rate" in facts for facts in profiles.values()),
        "value_picks": value.winners,
        "pick": pick,
        "no_pick_reason": empty_reason,
        "pick_blockers": skipped,
        "next": next_step,
        "candidates": candidates,
        "pick_candidate": best,
        "usable": [entry["profile"] for entry in candidates],
        "omitted": {"na_pools": na},
    }


def compact_plan_pool_inputs(pools: list[dict[str, Any]]) -> None:
    """Reference identical pace inputs already in the JSON pool rows."""
    counts = Counter(row["resource_pool_ref"] for row in pools)
    own_by_ref = {row["resource_pool_ref"]: row["pace_inputs"]["own"] for row in pools}
    for row in pools:
        row.pop("_routing_pool_ref", None)
        inputs = row["pace_inputs"]
        effective: dict[str, Any] | str | None = inputs["effective"]
        if isinstance(effective, dict):
            ref: str = effective["resource_pool_ref"]
            if effective == inputs["own"]:
                row["pace_inputs"] = {**inputs, "effective": "own"}
            elif counts[ref] == 1 and own_by_ref[ref] == effective:
                row["pace_inputs"] = {**inputs, "effective": ref}


def plan_json_fields(decision: Mapping[str, Any], *, streams: int | None = None) -> dict[str, Any]:
    """Additive top-level keys for `diag --plan --json`; the existing keys keep their shape."""
    fields = {key: decision[key] for key in ("host", "running", "peers", "alerts", "pick", "usable", "next")}
    fields["omitted"] = {**decision["omitted"], "streams": streams}
    fields["start_admission"] = decision["start_admission"]
    if decision.get("show_board"):
        fields["rate_note"] = RATE_NOTE
    if decision.get("value_picks"):
        fields["value_picks"] = decision["value_picks"]
    if decision.get("alert_sources") is not None:  # #1154: how completely each alert source (incl. spikes) was read
        fields["alert_sources"] = decision["alert_sources"]
    board = cast(dict[str, Any], decision["board"])
    families = [{"peer": family["peer"], "candidates": [
        {key: row[key] for key in ("profile", "pool", "state", "reason") if row[key] is not None}
        for row in family["candidates"]]} for family in board["families"]]
    fields["decision"] = {**(decision["monitor_decision"] or {}), **board, "families": families}
    return fields


def plan_summary(decision: Mapping[str, Any]) -> dict[str, Any]:
    """`diag --plan --json --monitor summary`: decision fields only, pools as rows under `pool_cols`."""
    pools = cast(list[dict[str, Any]], decision["pools"])
    admission = cast(dict[str, dict[str, Any]], decision["start_admission"] or {})
    pick = decision["pick"]

    def pool_row(pool: dict[str, Any]) -> list[Any]:
        reset = pool["effective_resets_in_s"]
        return [pool["ref"], pool["state"], pool["effective_left_pct"], pool["pace_pp"],
                None if reset is None else format_duration(reset), pool["effective_resets_at"], pool["action"]]

    shown = pools[:SUMMARY_POOLS_CAP]
    evidence = {pool["ref"]: {key: pool[key] for key in ("quota_reason", "last_observation", "probe_reason") if key in pool}
                for pool in shown if "quota_reason" in pool or "probe_reason" in pool}
    summary = {"v": "2.0", "at": _utc(decision["read_at"]),
            "run": [decision["running"]["used"], decision["running"]["cap"]],
            "run_mine": decision["running"].get("mine"),
            "peers": {row["peer"]: [row["used"], row["cap"]] for row in decision["peers"]},
            "leads": decision["leads"],
            "start_deferred": {peer: row["reason"] for peer, row in admission.items() if not row["allowed"]},
            "alerts": [[alert["code"], alert["subject"], alert["action"]]
                       for alert in cast(list[dict[str, Any]], decision["alerts"] or [])],
            "pool_cols": SUMMARY_POOL_COLS, "pools": [pool_row(pool) for pool in shown],
            **({"pool_evidence": evidence} if evidence else {}),
            "pools_omitted": max(0, len(pools) - SUMMARY_POOLS_CAP),
            "pick": None if pick is None else [pick["profile"], pick["pool"]],
            "usable": decision["usable"], "next": decision["next"], "more": SUMMARY_MORE}
    if (shared := decision.get("monitor_decision")) is not None and shared["coverage"]["capacity"] != "unknown":
        order = {row["ref"]: index for index, row in enumerate(pools)}
        shared_pools = [row for row in shared["pools"] if not decision["pool_filter"] or row["ref"] in order]
        shared_pools.sort(key=lambda row: order.get(row["ref"], len(order)))
        # One place decides the action: the plan row has the forecast and the gates PICK uses. An aged, unknown or
        # reset row keeps the monitor's `refresh`.
        actions = {row["ref"]: row["action"] for row in pools}
        rows: list[list[str | float | None]] = []
        for pool in shared_pools:
            reset = pool["resets_in_s"]
            rows.append([pool["ref"], pool["state"], pool["left_pct"], pool["pace_pp"],
                         None if reset is None else format_duration(reset),
                         None if pool["resets_at"] is None else _utc(pool["resets_at"]),
                         pool["action"] if pool["action"] == "refresh" else actions.get(pool["ref"], pool["action"]),
                         pool["parent"]])
        summary.update(pool_cols=[*SUMMARY_POOL_COLS, "parent"], pools=rows[:SUMMARY_POOLS_CAP],
                       pools_omitted=shared["pools_omitted"] + max(0, len(rows) - SUMMARY_POOLS_CAP),
                       lead_coverage=cast(Mapping[str, Any], shared["leads"] or {}).get("coverage", "unknown"),
                       run_open=shared["runs"]["open"], db_read=shared["db_read"]["state"],
                       capacity=shared["coverage"]["capacity"])
        if shared["separate_observation_store"]:
            summary["separate_observation_store"] = True
    return summary


def _count(value: object) -> str:
    return "?" if value is None else str(value)


def _used(row: Mapping[str, Any]) -> str:
    return _count(row["used"]) + ("" if row["cap"] is None else f"/{row['cap']}")


def _host_line(host: Mapping[str, Any]) -> str:
    host_label = f"HOST  peerhub {clean_text(host['version'])} (latest {host['latest'] or 'unknown'})"
    resources = cpu_ram_fields(host["cpu_pct"], host["ram_free_gib"], host["ram_total_gib"])
    return "  ".join([host_label, *resources, *gpu_fields(cast(list[dict[str, Any]], host["gpus"]))])


EMPTY_POOLS_LINE = "POOL  none in scope"


def _pool_lines(pools: list[dict[str, Any]], read_at: float) -> list[str]:
    if not pools:  # a header over no rows reads as a cut table
        return [EMPTY_POOLS_LINE]
    labels = [("  " * pool["depth"]) + f"{clean_text(pool['peer'])} {clean_text(pool['ref'].rsplit(':', 1)[-1])}"
              for pool in pools]
    width = max([len("POOL"), *map(len, labels)])
    states = [clean_text(pool["state"]) for pool in pools]
    state_width = max([len("STATE"), *map(len, states)])
    lines = [f"{'POOL':<{width}}  {'STATE':<{state_width}}  {'LEFT':>7}  {'PACE(pp)':>8}  {'RESET':<22}  DO"]
    by_ref = {pool["ref"]: pool for pool in pools}
    for label, state, pool in zip(labels, states, pools):
        left = finite_number(pool["effective_left_pct"])
        pace = "?" if finite_number(pool["pace_pp"]) is None else format_pace(pool["pace_pp"])
        reset = ("passed" if pool["effective_resets_in_s"] is None and pool["effective_resets_at"] is not None
                 else _reset_text(read_at, pool["effective_resets_in_s"]))
        action = pool["action"]
        if pool["group"] == "stale" and action == "ok":
            action = "hold"
        refresh = ("" if pool["group"] != "stale" else REFRESH_OMITTED_TEXT if pool.get(REFRESH_OMITTED_KEY) is not None
                   else f" | peerhub observation refresh --peers {clean_text(pool['peer'])}")
        lines.append(f"{label:<{width}}  {state:<{state_width}}  "
                     f"{'?' if left is None else format_left_percent(left / 100):>7}  "
                     f"{pace:>8}  {reset:<22}  {action}"
                     f"{_pool_evidence_text(pool)}{refresh}")
        if note := _parent_note(pool, by_ref):
            lines.append("  " * (pool["depth"] + 1) + note)
        if baseline := pool.get("pace_since"):
            lines.append("  " * (pool["depth"] + 2) + refill_note(baseline))
    if any(pool["action"] in ("rest", "wait") for pool in pools):
        lines.append(PLAN_DO_LEGEND)
    return lines


def refill_note(baseline: Mapping[str, Any]) -> str:
    at = datetime.fromtimestamp(baseline["at"], timezone.utc).strftime("%m-%d %H:%MZ")
    return f"paced from {at} refill ({format_left_percent(baseline['remaining_fraction'])} left)"


def _parent_note(pool: Mapping[str, Any], by_ref: Mapping[str, Mapping[str, Any]]) -> str | None:
    """What a scoped parent does to the row above, or that its aged reading is not applied."""
    if limited_by := pool["limited_by"]:
        name = clean_text(limited_by.rsplit(":", 1)[-1])
        note = f"{name} out" if pool["state"] == "blocked" else f"limited by {name}"
        own = pool["own_left_pct"]
        if own is None or own == pool["effective_left_pct"]:
            return note
        return f"{note} (own {format_left_percent(own / 100)})"
    ref = scoped_parent_ref(pool["ref"])
    parent = None if ref is None else by_ref.get(ref)
    if (parent is None or pool["parent"] != parent["ref"].rsplit(":", 1)[-1] or not parent["stale"]
            or parent["state"] in {"?", "reset", "n/a"}):
        return None
    last, own = parent["left_pct"], pool["left_pct"]
    if last is None or own is None or last >= own:
        return None
    return f"{clean_text(pool['parent'])} aged (last {format_left_percent(last / 100)}); not applied"


def _skip_line(skipped: Mapping[str, int]) -> str:
    """Why profiles were skipped beside a pick: whole reasons, most frequent first, while the line fits 80 columns."""
    counts = sorted(skipped.items(), key=lambda item: (-item[1], item[0]))
    line = ""
    for shown in range(min(SKIP_REASONS_SHOWN, len(counts)), 0, -1):
        more = sum(count for _, count in counts[shown:])
        line = f"SKIP  {no_pick_reason(dict(counts[:shown]))}" + (f" +{more} more" if more else "")
        if len(line) <= 80:
            break
    return line


def _pool_evidence_text(pool: Mapping[str, Any]) -> str:
    reason = pool.get("quota_reason")
    probe_reason = pool.get("probe_reason")
    last = pool.get("last_observation")
    detail = f"  {reason.replace('_', ' ')}" if reason else ""
    if probe_reason == QUOTA_PROBE_LOAD_DELAY:
        detail += f"  probe {QUOTA_PROBE_LOAD_LABEL}"
    elif probe_reason:
        detail += f" ({probe_reason})" if detail else f"  {probe_reason}"
    if last is not None:
        detail += f" (last {format_left_percent(last['left_pct'] / 100)} aged {format_duration(last['age_seconds'])}"
        reset = last["resets_at"]
        if reset is not None:
            detail += f", observed reset {_utc(reset)}"
        detail += ")"
    return detail


def _cap_alerts(rows: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One alert per capped peer, with a fallback from the same eligible routes as PICK."""
    full = [row for row in rows if row["cap"] is not None and (finite_number(row["used"]) or 0) >= row["cap"]]
    capped = {row["peer"] for row in full}
    peers = (candidate["profile"].partition(".")[0] for candidate in candidates)
    fallback = next((peer for peer in peers if peer not in capped), None)
    action = "queue" + (f" or use {clean_text(fallback)}" if fallback else "")
    return [{"code": f"{row['peer']}_at_cap", "subject": row["peer"], "kind": f"at cap {_count(row['used'])}/{row['cap']}",
             "severity": "high", "action": action} for row in full]


def _blockers_of(ref: str, pool: Mapping[str, Any]) -> set[str]:
    """What a pool that is not pick-ready waits for."""
    return {pool["binding_ref"], ref} if pool["own_blocked"] else {pool["binding_ref"]}


def _row_reset(row: Mapping[str, Any], read_at: float) -> float | None:
    """A pool row's reset; a window without PACE has no pace inputs and still has one."""
    own = row["pace_inputs"]["own"]
    if own is not None:
        return own["resets_at"]
    seconds = row["resets_in_seconds"]
    return None if seconds is None else read_at + seconds


def _ceilings_by_pool(data: Mapping[str, object], ceiling: PaceCeiling | None) -> dict[str, set[float]]:
    """The ceiling values that test each pool's PACE: those of the peers whose profiles route on it."""
    result: dict[str, set[float]] = {}
    if ceiling is None:
        return result
    read_at = float(cast(float, data["read_at"]))
    routed: dict[str, set[str]] = {}
    for row in cast(list[dict[str, Any]], data["pools"]):
        ref = row["resource_pool_ref"]
        routed.setdefault(ref, set()).add(str(row.get("_routing_pool_ref") or ref))
    for name, facts in cast(dict[str, dict[str, Any]], data["profiles"]).items():
        peer = name.partition(".")[0]
        if (limit := ceiling.limit(peer, read_at)) is not None:
            for ref in _profile_refs(peer, facts):
                for source in routed.get(ref, ()):
                    result.setdefault(source, set()).add(limit)
    return result


def _later_instants(data: Mapping[str, object], windows: Sequence[Mapping[str, Any]],
                    ceiling: PaceCeiling | None) -> list[tuple[float, set[str]]]:
    """The future instants at which a rule can change its answer with no more use, each with the pools it is from.

    `windows` are all the fresh readings, so a second reporter of an account is waited for too."""
    read_at = float(cast(float, data["read_at"]))
    rows = cast(list[dict[str, Any]], data["pools"])
    instants: dict[float, set[str]] = {}
    if ceiling is not None and ceiling.until is not None:
        instants[ceiling.until] = set()
    for row in rows:
        if not row["stale"] and (reset := _row_reset(row, read_at)) is not None:
            instants.setdefault(reset, set()).add(row["resource_pool_ref"])
    refs = {row["resource_pool_ref"] for row in rows}
    ceilings = _ceilings_by_pool(data, ceiling)
    for window in windows:
        ref, start, reset = window["resource_pool_ref"], window["window_started_at"], window["resets_at"]
        if ref not in refs:
            continue
        instants.setdefault(reset, set()).add(ref)
        if not window["moves"]:  # its PACE stays as it is until the reset
            continue
        used = Fraction(exact_used_share(0.0, window["remaining_fraction"]))
        budget = Fraction(1)
        if baseline := window["pace_since"]:
            start = baseline["at"]
            budget = Fraction(str(baseline["remaining_fraction"]))
            used = budget - Fraction(str(window["remaining_fraction"]))
        limits = (PLAN_REST_PACE_PT, *ceilings.get(ref, ()))
        shares = [((used - Fraction(str(limit)) / 100) / budget, False) for limit in limits]
        shares.append((used * 100 / (budget * Fraction(str(THREAT_PROJECTED_PERCENT))), True))
        start_at, reset_at = Fraction(str(start)), Fraction(str(reset))
        for share, strict in shares:
            crossing = (start_at + (reset_at - start_at) * share) * 1_000_000
            # JSON timestamps have microsecond resolution. Forecast rest includes its threshold.
            first = floor(crossing) + 1 if strict else ceil(crossing)
            at = first / 1_000_000
            if at < reset:
                instants.setdefault(at, set()).add(ref)
    return sorted((at, refs) for at, refs in instants.items() if at > read_at)


def _not_before(data: Mapping[str, object], later: Callable[[float], Mapping[str, object]],
                windows: Sequence[Mapping[str, Any]], pools: list[dict[str, Any]], *,
                deferred_kinds: frozenset[str], include_top: bool,
                ceiling: PaceCeiling | None) -> dict[str, Any] | None:
    """#1283: the `next` step at the earliest instant the PICK rules would choose a profile if a fresh reading then
    showed the same use. The rules are run again at each instant; none is written a second time here."""
    read_at = float(cast(float, data["read_at"]))
    rows = cast(list[dict[str, Any]], data["pools"])
    for at, instant_refs in _later_instants(data, windows, ceiling):
        replay = {**later(at), "read_at": at}
        candidates, _ = plan_pick_scan(replay, deferred_kinds=deferred_kinds,
                                       include_top=include_top, ceiling=ceiling)
        winner = next((entry for entry in candidates if not entry["aged"]), None)
        if winner is not None:
            break
    else:
        return None
    name = winner["profile"]
    peer = name.partition(".")[0]
    refs = _profile_refs(peer, cast(dict[str, dict[str, Any]], data["profiles"])[name])
    by_ref = {pool["ref"]: pool for pool in pools}
    blockers: set[str] = set()
    for ref in refs:
        if (pool := by_ref.get(ref)) is not None and not pool["pick_ready"]:
            blockers |= _blockers_of(ref, pool)
    raw: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        raw.setdefault(row["resource_pool_ref"], []).append(row)
    readings = [row for ref in refs for row in raw.get(ref, []) if row["group"] != "n/a"]
    limit = None if ceiling is None else ceiling.limit(peer, read_at)
    pace_row, source = _pace_source(readings, raw)
    if pace_row is not None and source is not None:
        if _above(_routing_pace(pace_row), limit):
            blockers.add(source["resource_pool_ref"])
    elif limit is not None:  # the ceiling refuses an unknown PACE: wait for the pools it is read from
        blockers |= {next(iter(raw.get(str(row.get("_routing_pool_ref")), [])), row)["resource_pool_ref"]
                     for row in readings}
    blockers &= by_ref.keys()

    def has_reset(ref: str) -> bool:
        reset = _row_reset(raw[ref][0], read_at)
        return reset is not None and reset <= at

    pending = {ref for ref in blockers if not has_reset(ref)}
    named = min(instant_refs & blockers or pending or blockers or {winner["pool"]})
    wait = at - read_at
    exact, clock = _not_before_times(at, wait)
    if _row_reset(raw[named][0], read_at) == at and all(map(has_reset, blockers - {named})):
        reason = f"resets in {format_duration(wait)} ({clock})"
    else:
        reason = f"not before {clock} (in {format_duration(wait)}) if nothing more is used"
    if ceiling is not None and ceiling.until is not None and at >= ceiling.until:
        renewed, _ = plan_pick_scan(replay, deferred_kinds=deferred_kinds, include_top=include_top,
                                    ceiling=replace(ceiling, until=None))
        if not any(entry["profile"] == name for entry in renewed):
            reason += (" if" if reason.startswith("resets ") else " and") + " the ceiling is not renewed"
    return {"action": "wait", "pool": named, "reason": reason, "not_before": exact}


def _profile_reset(refs: list[str], by_ref: Mapping[str, dict[str, Any]]) -> dict[str, Any] | None:
    blockers: set[str] = set()
    for ref in refs:
        pool = by_ref.get(ref)
        if pool is None:
            return None
        if pool["pick_ready"]:
            continue
        if pool["group"] not in {"blocked", "rest"}:
            return None
        blockers |= _blockers_of(ref, pool)
    timed = [by_ref[ref] for ref in blockers if ref in by_ref and by_ref[ref]["resets_in_s"] is not None
             and by_ref[ref]["group"] in {"blocked", "rest"}]
    if len(timed) != len(blockers):
        return None
    return min(timed, key=lambda pool: (-pool["_reset_at"], pool["ref"]), default=None)


_AGED_REASON = "all pool readings aged"


def _plan_next(pools: list[dict[str, Any]], reset_profiles: list[list[str]], pick: dict[str, Any] | None,
               read_at: float, empty_reason: str | None,
               not_before: dict[str, Any] | None = None) -> dict[str, Any]:
    if pick is not None:
        return {"action": "use", "pool": pick["pool"], "reason": pick["reason"]}
    if pools and all(pool["state"] == "aged" and pool["group"] == "stale" and pool["pick_ready"]
                     and pool["age_seconds"] is not None
                     and (pool["resets_at"] is None or pool["resets_in_s"] is not None) for pool in pools):
        best = min(pools, key=lambda pool: (pool["age_seconds"], -pool["left_pct"], pool["ref"]))
        return {"action": "refresh", "pool": best["ref"], "reason": _AGED_REASON}
    by_ref = {pool["ref"]: pool for pool in pools}
    timed = [pool for refs in reset_profiles if (pool := _profile_reset(refs, by_ref)) is not None]
    applicable = {ref for refs in reset_profiles for ref in refs}
    elapsed = [pool for pool in pools if (pool["state"] == "reset" or pool.get("quota_reason") == "reset_elapsed")
               and pool.get(REFRESH_OMITTED_KEY) is None]  # #1201: a refresh just left it out
    if elapsed:
        best = min(elapsed, key=lambda pool: (pool["ref"] not in applicable, pool["ref"]))
        if best["ref"] in applicable or not (timed or not_before):
            return {"action": "refresh", "pool": best["ref"], "reason": "quota reset elapsed"}
    if not_before is not None:
        return not_before
    if not timed:
        return {"action": "unknown", "pool": None, "reason": empty_reason}
    soon = min(timed, key=lambda pool: (pool["_reset_at"], pool["ref"]))
    wait = soon["_reset_at"] - read_at
    _, clock = _not_before_times(soon["_reset_at"], wait)
    return {"action": "wait", "pool": soon["ref"], "reason": f"resets in {format_duration(wait)} ({clock})"}


def _usable_line(decision: Mapping[str, Any], pools: list[dict[str, Any]]) -> str:
    names = cast(list[str], decision["usable"])
    count = f"USABLE {len(names)}/{len(decision['profiles'])} profiles"
    step = decision["next"]
    if step["action"] == "use":
        shown = " ".join(map(clean_text, names[:USABLE_SHOWN]))
        return f"{count}: {shown}" + (f" +{len(names) - USABLE_SHOWN}" if len(names) > USABLE_SHOWN else "")
    if step["action"] == "unknown":
        return f"{count}; next: none known ({step['reason']})"
    pool = next(pool for pool in pools if pool["ref"] == step["pool"])
    label = f"{clean_text(pool['peer'])} {clean_text(pool['ref'].rsplit(':', 1)[-1])}"
    reason = step["reason"]
    if step["action"] == "wait":  # diag reads stored readings, so a threshold time still needs a refresh then
        refresh = (f"; then peerhub observation refresh --peers {clean_text(pool['peer'])}"
                   if reason.startswith("not before ") else "")
        return f"{count}; next: {label} {reason}{refresh}"
    peers = sorted({clean_text(p["peer"]) for p in pools}) if reason == _AGED_REASON else [clean_text(pool["peer"])]
    return f"{count} confirmed; {reason}; next: refresh {label} | peerhub observation refresh --peers {' '.join(peers)}"


def render_plan_text(decision: Mapping[str, Any], *, admission_lines: list[str]) -> str:
    """Render HOST, RUN, START, ALERT, POOL, DECIDE, PICK and USABLE in order."""
    read_at = float(decision["read_at"])
    peers = ((row["peer"], _used(row)) for row in decision["peers"])
    running = decision["running"]
    total = _count(running["used"]) + (" (cap n/a)" if running["cap"] is None else f"/{running['cap']}")
    host = _host_line(decision["host"])
    lead_line = None
    if decision.get("show_board"):
        board = cast(dict[str, Any], decision["board"])
        if board["host"]["hold_new_lanes"]:
            host += " | hold new lanes"
        lead_line = board["lead"].get("cache_line")
        if lead_line is None:
            host += f" | lead {decision_context(board['lead'])} context"
    lines = [host, *([lead_line] if lead_line else []), run_line(total, peers, mine=running.get("mine")), *admission_lines]
    alerts = cast(list[dict[str, Any]] | None, decision["alerts"])
    if alerts is None:
        lines.append("ALERT alerts unread -> peerhub monitor")
    for alert in alerts or []:
        action = f" -> {alert['action']}" if alert["action"] else ""
        lines.append(f"ALERT {clean_text(alert['subject'])}: {clean_text(alert['kind'])}{action}")
    pools = cast(list[dict[str, Any]], decision["pools"])
    lines.extend(_pool_lines(pools, read_at))
    na = decision["omitted"]["na_pools"]
    if na:
        lines.append(f"({na} n/a pool{'s' if na != 1 else ''} omitted; --all lists them)")
    if decision.get("show_board"):
        lines.extend(_decision_lines(decision["board"]))
    candidates = cast(list[dict[str, Any]], decision["candidates"])
    if candidates:
        best = decision.get("pick_candidate") or candidates[0]
        pace = "" if finite_number(best["pace_pp"]) is None else f"  pace={format_pace(best['pace_pp'])}pp"
        lines.append(f"PICK  {clean_text(best['profile'])}  pool={clean_text(best['pool'])}  "
                     f"left={format_left_percent(best['left_pct'] / 100)}{pace}"
                     + (f"  {best['reason']}" if best.get("reason") else "")
                     + ("  aged; refresh" if best.get("aged") else ""))
        if decision["pick_blockers"]:
            lines.append(_skip_line(decision["pick_blockers"]))
    else:
        blockers = decision["pick_blockers"]
        hints: list[str] = []
        if "top tier" in blockers:
            hints.append("peerhub diag --plan --pick --tier top")
        if "unverified mapping" in blockers:
            hints.append("pool mappings: peerhub explain parallel-quota")
        suffix = " | " + " | ".join(hints) if hints else ""
        lines.append(f"PICK  -  {decision.get('no_pick_reason') or NO_PICK_REASON}{suffix}")
    lines.append(_usable_line(decision, pools))
    return "\n".join(lines)
