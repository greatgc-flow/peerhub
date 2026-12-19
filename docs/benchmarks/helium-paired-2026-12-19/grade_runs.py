"""Grade a run_round.py output folder. Usage: python grade_runs.py RUNS_DIR

Writes RUNS_DIR/grades.jsonl: score, failed case numbers (top, hard) or matched defect IDs (review)."""
from __future__ import annotations

import importlib.util
import json
import re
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


def grade(run: dict[str, Any], reply: Path, review: Any, key: dict[str, Any]) -> dict[str, Any]:
    text = reply.read_text(encoding="utf-8") if reply.exists() else ""
    task = str(run["task"])
    if task in CASES:
        folder, total = CASES[task]
        if not text.strip():
            return {"score": 0, "of": total, "empty": True}
        proc = subprocess.run([sys.executable, str(BENCH / folder / "grade.py"), str(reply), "-v"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=900, check=False)
        match = re.search(r"SCORE (\d+)/(\d+)", proc.stdout)
        return {"score": int(match.group(1)) if match else 0, "of": total,
                "failed": [int(n) for n in re.findall(r"^FAIL #(\d+)", proc.stdout, re.M)]}
    result = review.grade_reply(key[task], text)
    return {"matched": sorted(result.matched), "found": len(result.matched), "false": result.false,
            "score": result.score}


def main() -> None:
    runs = Path(sys.argv[1]).resolve()
    review = _review_grader()
    key: dict[str, Any] = review.load_key()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in (runs / "timings.jsonl").read_text(encoding="utf-8").splitlines():
        run: dict[str, Any] = json.loads(line)
        tag = str(run["tag"])
        if tag in seen:
            continue
        seen.add(tag)
        usage: dict[str, Any] = run.get("usage") or {}
        record = {**{k: run[k] for k in ("round", "setting", "task", "model", "start", "elapsed_s", "status")},
                  "cli": run.get("ag_cli_version"), "out_tokens": usage.get("output_tokens"),
                  **grade(run, runs / f"{tag}.reply.txt", review, key)}
        out.append(record)
        print(json.dumps(record))
    (runs / "grades.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
