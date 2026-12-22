"""Format the published model rates and the optional measured profile card."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timezone
from typing import Any

from peerhub.core.peer_kinds import DISPATCH_PEER_ORDER, MODEL_EFFORT_ORDER
from peerhub.core.text import clean_text

RATE_MAX_AGE_DAYS = 45
DEFAULT_MIN_SCORE = 100.0
VALUE_MARK_NOTE = f"* value at >={DEFAULT_MIN_SCORE:g}%"
RATE_NOTE = "Published rates are relative weights (subscription draw unmeasured)"


def cost_fields(profile: Mapping[str, Any], read_at: float | None = None) -> dict[str, Any]:
    """Project cost facts at the view's timestamp, including for cached profiles."""
    if "rate" not in profile:
        return {}
    rate = profile["rate"]
    if rate is not None:
        now = datetime.now(timezone.utc) if read_at is None else datetime.fromtimestamp(read_at, timezone.utc)
        old = (now.date() - date.fromisoformat(rate["checked"])).days > RATE_MAX_AGE_DAYS
        rate = {**rate, "old": old}
    return {"rate": rate, "bench": profile.get("bench"), "cost_effort": profile.get("cost_effort")}


def _rate_age(rate: Mapping[str, Any]) -> str:
    return " old" if rate.get("old") else ""


def cost_label(name: str, effort: str | None, *, winner: bool = False) -> str:
    return f"{clean_text(name)}@{clean_text(effort or 'default')}" + ("*" if winner else "")


def cost_order(facts: Mapping[str, Any]) -> tuple[int, str, float, int]:
    rate, bench, effort = facts["rate"], facts.get("bench"), facts.get("cost_effort")
    if rate is None:
        return 2, "", 0, 0
    if bench is not None:
        return 0, rate["unit"], bench["cost"], 0
    rank = MODEL_EFFORT_ORDER.index(effort) if effort in MODEL_EFFORT_ORDER else len(MODEL_EFFORT_ORDER)
    return 1, rate["unit"], rate["output"], rank


def plan_cost_lines(profiles: Mapping[str, dict[str, Any]], *, winners: frozenset[str] = frozenset()) -> list[str]:
    lines: list[str] = []
    for peer in DISPATCH_PEER_ORDER:
        groups: dict[tuple[int, str], list[tuple[float, int, str, str]]] = {}
        unknown: list[str] = []
        for name, facts in profiles.items():
            family, _, label = name.partition(".")
            if family != peer or "rate" not in facts:
                continue
            effort = facts.get("cost_effort")
            label = cost_label(label, effort, winner=name in winners)
            rate, bench = facts["rate"], facts.get("bench")
            if rate is None:
                measured = f" (bench {bench['cost']:g}/task, unit unknown, score {clean_text(bench['score'])})" if bench else ""
                unknown.append(f"{label} -{measured}")
                continue
            metric, unit, value, effort_rank = cost_order(facts)
            suffix = _rate_age(rate)
            if bench is not None:
                suffix = f" {clean_text(bench['score'])}" + (" (rate old)" if suffix else "")
            groups.setdefault((metric, unit), []).append((value, effort_rank, label, suffix))
        parts: list[str] = []
        for (metric, unit), entries in sorted(groups.items()):
            values = " | ".join(f"{label} {value:g}{suffix}" for value, _, label, suffix in sorted(entries))
            measure = f"{unit}/task" if metric == 0 else f"{unit}/M output rate"
            parts.append(f"({measure}) {values}")
        parts.extend(sorted(unknown))
        if parts:
            lines.append(f"COST {peer} " + " | ".join(parts))
    if lines:
        # Keep the note on the same line budget as the rates it describes.
        lines[-1] += " | " + RATE_NOTE + (f" | {VALUE_MARK_NOTE}" if winners else "")
    return lines


def compact_cost(facts: Mapping[str, Any]) -> str:
    rate, bench = facts["rate"], facts.get("bench")
    output = f"{rate['output']:g} {rate['unit']}/M output rate{_rate_age(rate)}" if rate else "rate -"
    if bench is None:
        return output
    unit = rate["unit"] if rate else "unit unknown"
    return f"{bench['cost']:g} {unit}/task | score {clean_text(bench['score'])} | {output}"


def cost_details(facts: Mapping[str, Any], *, unknown: str = "-") -> list[str]:
    rate, bench = facts["rate"], facts.get("bench")
    lines = [f"Rate {unknown}"]
    if rate is not None:
        sources = rate["source"]
        source = sources if isinstance(sources, str) else " ".join(sources)
        lines = [f"Rate {rate['unit']}/M tokens | input {rate['input']:g} | cached {rate['cached']:g} | "
                 f"output {rate['output']:g} | checked {rate['checked']}{_rate_age(rate)}",
                 f"Source {clean_text(source)}"]
    if bench is not None:
        unit = rate["unit"] if rate else "unit unknown"
        lines.extend((f"Bench {clean_text(bench['task'])} | score {clean_text(bench['score'])} | "
                      f"{bench['seconds']:g}s | {bench['cost']:g} {unit}/task | checked {bench['checked']}",
                      f"Evidence {clean_text(bench['evidence'])}"))
    return lines
