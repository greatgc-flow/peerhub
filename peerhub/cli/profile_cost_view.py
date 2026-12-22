"""Format the published model rates and the optional measured profile card."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timezone
from typing import Any

from peerhub.core.text import clean_text

RATE_MAX_AGE_DAYS = 45
DEFAULT_MIN_SCORE = 100.0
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


def cost_label(name: str, effort: str | None) -> str:
    return f"{clean_text(name)}@{clean_text(effort or 'default')}"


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
