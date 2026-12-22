"""Summarize graded runs. Usage: python summarize.py RUNS_DIR [EFFORT[,EFFORT...]]

One line per model and effort: all scores per task, mean turn time and mean cost per task from rates.json. Then one line
per model with the cost of each effort step on the `top` task as a multiple of the step below.
Cost = uncached input x input rate + cached x cached rate + output x output rate; a Claude cache write counts 1.25x."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

RATES: dict[str, list[float]] = json.loads((Path(__file__).parent / "rates.json").read_text(encoding="utf-8"))["rates"]

EFFORTS = ("low", "medium", "high", "xhigh", "max")


def cost(model: str, usage: dict[str, Any]) -> float:
    base = max((name for name in RATES if model.startswith(name)), key=len)
    rate_in, rate_cached, rate_out = RATES[base]
    cached, written = int(usage.get("cached_input_tokens") or 0), int(usage.get("cache_write_tokens") or 0)
    fresh = int(usage["input_tokens"]) - cached - written
    return (fresh * rate_in + written * rate_in * 1.25 + cached * rate_cached + usage["output_tokens"] * rate_out) / 1e6


def main() -> None:
    runs = Path(sys.argv[1])
    efforts = sys.argv[2].split(",") if len(sys.argv) > 2 else None
    usage = {(r["tag"], r["start"]): r["usage"] for r in map(json.loads, (runs / "timings.jsonl").open(encoding="utf-8"))}
    cells: dict[tuple[str, str], dict[str, list[tuple[Any, float, float]]]] = defaultdict(lambda: defaultdict(list))
    for r in map(json.loads, (runs / "grades.jsonl").open(encoding="utf-8")):
        if r["status"] != "delivered":
            continue
        effort = r["effort"] if r["effort"] != "-" else r["model"].rsplit("-", 1)[1]
        if efforts is None or effort in efforts:
            cells[r["model"], effort][r["task"]].append((r["score"], r["peer_s"] or 0.0, cost(r["model"], usage[r["tag"], r["start"]])))
    for (model, effort), tasks in sorted(cells.items()):
        parts = [f"{task} {'/'.join(str(x[0]) for x in rows)} {sum(x[1] for x in rows) / len(rows):.0f}s "
                 f"{sum(x[2] for x in rows) / len(rows):.4g}" for task, rows in sorted(tasks.items())]
        print(f"{model} {effort} | " + " | ".join(parts))
    steps: dict[str, dict[str, float]] = defaultdict(dict)
    for (model, effort), tasks in cells.items():
        if tasks.get("top"):
            base = model.removesuffix(f"-{effort}")
            steps[base][effort] = sum(x[2] for x in tasks["top"]) / len(tasks["top"])
    for model, costs in sorted(steps.items()):
        known = [e for e in EFFORTS if e in costs]
        if len(known) > 1:
            print(f"{model} effort cost: " + ", ".join(
                f"{low} to {high} {costs[high] / costs[low]:.1f}x" for low, high in zip(known, known[1:])))


if __name__ == "__main__":
    main()
