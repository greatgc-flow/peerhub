"""Grade a run_matrix.py output folder. Usage: python grade_matrix.py RUNS_DIR

Writes RUNS_DIR/grades.jsonl: score with failed case numbers (code tasks) or matched defect IDs (review tasks).
`peer_s` is the turn latency from the bench store; it leaves out PeerHub's host-load wait, which `elapsed_s` includes.
The suite-v1 time limits are raised (10 s per case) so a loaded grading host does not turn a right answer into a miss.
Grades of earlier calls are reused. The last delivered run of a tag counts, else its last run."""
from __future__ import annotations

import concurrent.futures as cf
import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

WT = Path(__file__).resolve().parents[3]
BENCH = WT / "docs" / "benchmarks"
CASES = {"top": ("profiles-top-2026-11-10", 115), "hard": ("profiles-hard-2026-11-10", 100)}


def _review_grader() -> Any:
    spec = importlib.util.spec_from_file_location("review_grade", BENCH / "effort-review-2026-12-02" / "grade.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(WT))
from tools import suite_runner  # noqa: E402

suite_runner.CASE_TIMEOUT, suite_runner.GRADE_BUDGET = 10.0, 100.0
REVIEW = _review_grader()


def _source(text: str) -> str | None:
    block = suite_runner.PYTHON_BLOCK.search(text)
    return block[1] if block else None

KEY: dict[str, Any] = REVIEW.load_key()


def grade(run: dict[str, Any], reply: Path) -> dict[str, Any]:
    text = reply.read_text(encoding="utf-8")
    task = str(run["task"])
    if task.startswith("fix_"):
        return {"score": None, "of": None}  # a person reads these replies; export_results.py holds the verdicts
    if task in KEY:
        result = REVIEW.grade_reply(KEY[task], text)
        return {"matched": sorted(result.matched), "false": result.false, "score": result.score, "of": 100}
    if not text.strip():
        return {"score": 0, "of": CASES[task][1] if task in CASES else 10, "empty": True}
    if task not in CASES:
        results = suite_runner.grade(BENCH / "suite-v1", task, _source(text))
        return {"score": results.count(None), "of": len(results),
                "failed": {i: r for i, r in enumerate(results, 1) if r is not None}}
    proc = subprocess.run([sys.executable, str(BENCH / CASES[task][0] / "grade.py"), str(reply), "-v"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, check=False)
    match = re.search(r"SCORE (\d+)/(\d+)", proc.stdout)
    if match is None:
        return {"score": 0, "of": CASES[task][1], "grader": (proc.stdout + proc.stderr)[-200:]}
    return {"score": int(match.group(1)), "of": int(match.group(2)),
            "failed": [int(n) for n in re.findall(r"^FAIL #(\d+)", proc.stdout, re.M)]}


def main() -> None:
    runs = Path(sys.argv[1]).resolve()
    latest: dict[str, dict[str, Any]] = {}
    for line in (runs / "timings.jsonl").read_text(encoding="utf-8").splitlines():
        run: dict[str, Any] = json.loads(line)
        if run["status"] == "delivered" or latest.get(run["tag"], {}).get("status") != "delivered":
            latest[run["tag"]] = run
    path = runs / "grades.jsonl"
    old = {(r["tag"], r["start"]): r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())} \
        if path.exists() else {}

    with sqlite3.connect(f"file:{(runs / 'bench.db').as_posix()}?mode=ro", uri=True) as db:
        latency = {str(stream): round(ns / 1e9, 1) for stream, ns in
                   db.execute("SELECT stream_id, latency_sum_ns FROM bridge_session_latency_daily WHERE latency_count = 1")}

    def one(run: dict[str, Any]) -> dict[str, Any]:
        known = old.get((run["tag"], run["start"]))
        if known is not None and "grader" not in known:  # a grader that gave no score is tried again
            return known
        base = {k: run[k] for k in ("tag", "round", "peer", "model", "effort", "task", "start", "elapsed_s", "status")}
        usage: dict[str, Any] = run.get("usage") or {}
        return {**base, "peer_s": latency.get(f"matrix-{run['tag']}"), "out_tokens": usage.get("output_tokens"), "in_tokens": usage.get("input_tokens"),
                **grade(run, runs / f"{run['tag']}.reply.txt")}

    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        out = list(pool.map(one, latest.values()))
    path.write_text("".join(json.dumps(r) + "\n" for r in out), encoding="utf-8", newline="\n")
    for r in out:
        print(f"{str(r['score']):>4}/{r['of']} {r['peer_s'] or '-':>7}s {r['out_tokens'] or '-':>7} {r['status']} {r['tag']}"
              f" {r.get('failed') or r.get('grader') or ''}")


if __name__ == "__main__":
    main()
