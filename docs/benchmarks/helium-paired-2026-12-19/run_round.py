"""Helium paired rounds. Usage: python run_round.py OUT_DIR ROUND WORKERS JOB[,JOB...]

JOB = setting:task (setting e.g. helium-medium, hydrogen-medium, neon-medium, hydrogen-high;
task in top, hard, render_budget, settings_overlay, parcel_events). Each run is one fresh read-only
`peerhub ask ag --model SLUG` in its own empty folder outside the repository.
Set BENCH_CONFIG_HOME to use an isolated PEERHUB_CONFIG_HOME."""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WT = Path(__file__).resolve().parents[3]
BENCH = WT / "docs" / "benchmarks"


def slug(setting: str) -> str:
    fam, eff = setting.split("-")
    return f"gemini-{fam}-{eff}" if fam == "helium" else f"gemini-4-{fam}-{eff}"


def prompt_for(task: str) -> str:
    if task == "top":
        return (BENCH / "profiles-top-2026-11-10" / "task.md").read_text(encoding="utf-8")
    if task == "hard":
        return (BENCH / "profiles-hard-2026-11-10" / "task.md").read_text(encoding="utf-8")
    er = BENCH / "effort-review-2026-12-02"
    src = (er / "tasks" / f"{task}.py").read_text(encoding="utf-8")
    numbered = "\n".join(f"{n:3} | {line}" for n, line in enumerate(src.splitlines(), 1))
    return (er / "prompt.md").read_text(encoding="utf-8").replace("{{MODULE}}", numbered)


def run_one(out: Path, round_id: str, setting: str, task: str) -> dict[str, Any]:
    tag = f"r{round_id}.{setting}.{task}"
    folder = out / "ws" / tag
    folder.mkdir(parents=True, exist_ok=True)
    prompt = out / f"{tag}.prompt.txt"
    prompt.write_text(prompt_for(task), encoding="utf-8", newline="\n")
    cmd = [sys.executable, "-m", "peerhub", "--db", str(out / "bench.db"), "ask", "ag", "--model", slug(setting),
           "-w", str(folder), "--stream", f"helium-paired-{tag}", "--fresh", "--timeout-seconds", "1800", "--json",
           "--query-file", str(prompt)]
    env = dict(os.environ, PYTHONPATH=str(WT), PEERHUB_NO_RECEIPT="1")
    config_home = os.environ.get("BENCH_CONFIG_HOME")
    if config_home:
        env["PEERHUB_CONFIG_HOME"] = config_home
    started = datetime.now(timezone.utc).strftime("%H:%M:%SZ")
    start = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                          cwd=str(out), check=False)
    elapsed = time.monotonic() - start
    (out / f"{tag}.raw.json").write_text(proc.stdout, encoding="utf-8", newline="\n")
    (out / f"{tag}.stderr.txt").write_text(proc.stderr, encoding="utf-8", newline="\n")
    try:
        res: dict[str, Any] = json.loads(proc.stdout)
    except ValueError:
        res = {}
    (out / f"{tag}.reply.txt").write_text(str(res.get("response") or ""), encoding="utf-8", newline="\n")
    keep = {k: res.get(k) for k in ("status", "answering_model", "usage", "ag_cli_version")}
    return {"round": round_id, "setting": setting, "task": task, "tag": tag, "model": slug(setting),
            "start": started, "rc": proc.returncode, "elapsed_s": round(elapsed, 1), **keep}


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    round_id, workers = sys.argv[2], int(sys.argv[3])
    jobs: list[list[str]] = [job.split(":", 1) for job in sys.argv[4].split(",")]

    def run_job(job: list[str]) -> dict[str, Any]:
        return run_one(out, round_id, job[0], job[1])

    out.mkdir(parents=True, exist_ok=True)
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(run_job, jobs):
            with (out / "timings.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(res) + "\n")
            print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()
