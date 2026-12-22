"""Print the `bench` card of every packaged profile measured on DATE. Usage: python bench_cards.py DATE

score = passed cases / all cases over every round of the code tasks (`top` and `hard`); seconds and cost = mean of one
`top` task. An undelivered run is not scored, but the card names it. Paste each line into its profile in peerhub/config_data/model-defaults.toml. A profile without a line has
no code run on that date."""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def cards(date: str) -> dict[str, str]:
    """The `bench` value of each packaged profile that has a code run on DATE, for its current model and effort."""
    found: dict[str, str] = {}
    lines = (HERE / f"results-{date}.jsonl").read_text(encoding="utf-8").splitlines()
    runs: list[dict[str, Any]] = [r for r in map(json.loads, lines) if r["task"] in ("top", "hard")]
    profiles = tomllib.loads((HERE.parents[2] / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))["profiles"]
    for name, profile in profiles.items():
        model = profiles[profile["alias_of"]]["model"] if "alias_of" in profile else profile["model"]
        effort = profile.get("effort_override") or profile.get("reasoning_effort") or "-"
        tried = [r for r in runs if (r["peer"], r["model"], r["effort"]) == (name.split(".")[0], model, effort)]
        rows = [r for r in tried if r["status"] == "delivered"]
        top = [r for r in rows if r["task"] == "top"]
        if not top:
            continue
        rounds = " + ".join(f"{t} x{n}" for t in ("top", "hard") if (n := sum(r["task"] == t for r in rows)))
        if len(tried) > len(rows):
            rounds += f", {len(tried) - len(rows)} undelivered"
        measured = effort if effort != "-" else model.rsplit("-", 1)[1]
        found[name] = (f'{{ checked = "{date}", model = "{model}", effort = "{measured}", task = "code: {rounds}", '
              f'score = "{sum(r["score"] for r in rows)}/{sum(r["of"] for r in rows)}", '
              f'seconds = {sum(r["seconds"] for r in top) / len(top):.0f}, cost = {sum(r["cost"] for r in top) / len(top):.3g}, '
              f'evidence = "docs/benchmarks/profile-matrix-{date}.md" }}')
    return found


def main() -> None:
    for name, card in cards(sys.argv[1]).items():
        print(f"{name}: bench = {card}")


if __name__ == "__main__":
    main()
