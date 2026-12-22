"""R-measurement-docs: measured results, the pages that report them and the packaged bench cards say the same thing."""
from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from pathlib import Path
from statistics import mean, median
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
BENCH = ROOT / "docs/benchmarks"
MATRIX = BENCH / "profile-matrix"
DATES = sorted(path.stem.removeprefix("results-") for path in MATRIX.glob("results-*.jsonl"))
Row = dict[str, Any]


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"profile_matrix_{name}", MATRIX / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rows(kind: str, date: str) -> list[Row]:
    return [json.loads(line) for line in (MATRIX / f"{kind}-{date}.jsonl").read_text(encoding="utf-8").splitlines()]


def _delivered(date: str) -> dict[str, dict[str, list[Row]]]:
    """Delivered runs by `MODEL EFFORT` (an agy slug already names its effort) and task, in round order."""
    found: dict[str, dict[str, list[Row]]] = {}
    for row in sorted(_rows("results", date), key=lambda r: (r["round"], r["start"])):
        if row["status"] == "delivered":
            setting = row["model"] if row["effort"] == "-" else f"{row['model']} {row['effort']}"
            found.setdefault(setting, {}).setdefault(row["task"], []).append(row)
    return found


def _tables(date: str) -> list[tuple[list[str], list[list[str]]]]:
    tables: list[list[list[str]]] = [[]]
    for line in (BENCH / f"profile-matrix-{date}.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("|"):
            tables[-1].append([cell.strip().replace("*", "").strip("`") for cell in line.strip().strip("|").split("|")])
        elif tables[-1]:
            tables.append([])
    return [(table[0], table[2:]) for table in tables if table]


def _same(cell: str, value: float) -> bool:
    """CELL equals VALUE at the precision the page prints."""
    text = cell.removesuffix(" s").removesuffix("x").strip()
    digits = len(text.replace(".", "").lstrip("0")) or 1
    return float(text) == float(f"{value:.{digits}g}") or abs(float(text) - value) <= 0.5 * 10 ** -len(text.partition(".")[2])


def _expected(column: str, tasks: dict[str, list[Row]]) -> tuple[str, list[Row]]:
    task = {"Code task /115": "top", "Time": "top", "Cost": "top", "Hard /100": "hard", "H2 /10": "H2"}.get(column)
    rows = tasks.get(task, []) if task else [row for name, found in tasks.items() if name.startswith("fix_")
                                             for row in found if row["round"] == "1"]
    return "scores" if "/" in column else "seconds" if column == "Time" else "cost", rows


@pytest.mark.parametrize("date", DATES)
def test_full_page_is_generated_from_the_stored_rows(date: str) -> None:
    page = _script("export_results").page(date, *(_rows(kind, date) for kind in ("results", "findings", "pings")))
    assert (BENCH / f"profile-matrix-{date}-full.md").read_text(encoding="utf-8") == page, "run export_results.py again"


@pytest.mark.parametrize("date", DATES)
def test_result_tables_match_the_stored_rows(date: str) -> None:
    runs, wrong, checked = _delivered(date), list[str](), 0
    for header, rows in _tables(date):
        if header[:2] != ["Setting", "Code task /115"]:
            continue
        for name, *cells in rows:
            assert name in runs, f"{name} has no delivered run"
            for column, cell in zip(header[1:], cells, strict=True):
                kind, found = _expected(column, runs[name])
                if cell in ("-", "no reply"):
                    ok = not found
                elif kind == "scores":
                    ok = cell == "/".join(str(row["score"]) for row in found)
                else:
                    ok = bool(found) and _same(cell, mean(row[kind] for row in found))
                checked += 1
                if not ok:
                    wrong.append(f"{name} | {column}: page {cell}, rows {[row['score' if kind == 'scores' else kind] for row in found]}")
    assert checked and not wrong, "\n".join(wrong)


@pytest.mark.parametrize("date", DATES)
def test_effort_steps_and_defect_counts_match_the_stored_rows(date: str) -> None:
    runs, order = _delivered(date), _script("summarize").EFFORTS
    cost: dict[str, dict[str, float]] = {}
    for tasks in runs.values():
        if top := tasks.get("top"):
            model, effort = top[0]["model"], top[0]["effort"]
            if effort == "-":
                model, _, effort = model.rpartition("-")
            cost.setdefault(model, {})[effort] = mean(row["cost"] for row in top)
    seen = 0
    for header, rows in _tables(date):
        if header[0] == "Step":
            for step, models, middle, highest in rows:
                low, high = step.split(" to ")
                assert low in order and high in order
                ratios = [found[high] / found[low] for found in cost.values() if low in found and high in found]
                assert int(models) == len(ratios), step
                assert _same(middle, median(ratios)) and _same(highest.partition(" (")[0], max(ratios)), step
                seen += 1
        elif header[0] == "Setting" and all(column.endswith(" found") for column in header[1:]):
            for name, *cells in rows:
                for column, cell in zip(header[1:], cells, strict=True):
                    if name in runs:  # a row that sums up several settings is prose
                        found = runs[name][column.removesuffix(" found").strip("`")]
                        assert cell == f"{sum(row['defect_found'] for row in found)} of {len(found)}", f"{name} | {column}"
                        seen += 1
    assert seen


def test_bench_cards_match_the_stored_rows() -> None:
    profiles = tomllib.loads((ROOT / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))["profiles"]
    cards = {date: _script("bench_cards").cards(date) for date in DATES}
    checked = 0
    for name, profile in profiles.items():
        if (bench := profile.get("bench")) and (date := bench["checked"]) in cards:
            assert name in cards[date], f"{name}: no code run on {date} for its current model and effort; measure it or drop the card"
            assert bench == tomllib.loads(f"bench = {cards[date][name]}")["bench"], f"{name}: paste the card bench_cards.py prints"
            checked += 1
    assert checked


def test_benchmark_index_lists_every_page() -> None:
    index = (BENCH / "README.md").read_text(encoding="utf-8")
    linked = set(re.findall(r"\]\(([^)#]+)", index))
    pages = {path.name for path in BENCH.glob("*.md")} - {"README.md"}
    folders = {f"{path.name}/README.md" for path in BENCH.iterdir() if (path / "README.md").is_file()}
    assert pages | folders <= linked, sorted((pages | folders) - linked)
