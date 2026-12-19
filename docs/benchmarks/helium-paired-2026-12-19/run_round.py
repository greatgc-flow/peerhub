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

WT = Path(__file__).resolve().parents[3]
BENCH = WT / "docs" / "benchmarks"
OUT = Path(sys.argv[1]).resolve()
ROUND = sys.argv[2]
WORKERS = int(sys.argv[3])
JOBS = [j.split(":") for j in sys.argv[4].split(",")]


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


def run_one(setting: str, task: str) -> dict:
    tag = f"r{ROUND}.{setting}.{task}"
    folder = OUT / "ws" / tag
    folder.mkdir(parents=True, exist_ok=True)
    prompt = OUT / f"{tag}.prompt.txt"
    prompt.write_text(prompt_for(task), encoding="utf-8", newline="\n")
    cmd = [sys.executable, "-m", "peerhub", "--db", str(OUT / "bench.db"), "ask", "ag", "--model", slug(setting),
           "-w", str(folder), "--stream", f"helium-paired-{tag}", "--fresh", "--timeout-seconds", "1800", "--json",
           "--query-file", str(prompt)]
    env = dict(os.environ, PYTHONPATH=str(WT), PEERHUB_NO_RECEIPT="1")
    if os.environ.get("BENCH_CONFIG_HOME"):
        env["PEERHUB_CONFIG_HOME"] = os.environ["BENCH_CONFIG_HOME"]
    started = datetime.now(timezone.utc).strftime("%H:%M:%SZ")
    start = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                          cwd=str(OUT))
    elapsed = time.monotonic() - start
    (OUT / f"{tag}.raw.json").write_text(proc.stdout, encoding="utf-8", newline="\n")
    (OUT / f"{tag}.stderr.txt").write_text(proc.stderr, encoding="utf-8", newline="\n")
    try:
        res = json.loads(proc.stdout)
    except ValueError:
        res = {}
    (OUT / f"{tag}.reply.txt").write_text(res.get("response") or "", encoding="utf-8", newline="\n")
    keep = {k: res.get(k) for k in ("status", "answering_model", "usage", "ag_cli_version")}
    return {"round": ROUND, "setting": setting, "task": task, "tag": tag, "model": slug(setting), "start": started,
            "rc": proc.returncode, "elapsed_s": round(elapsed, 1), **keep}


OUT.mkdir(parents=True, exist_ok=True)
with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
    for res in pool.map(lambda j: run_one(*j), JOBS):
        with (OUT / "timings.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(res) + "\n")
        print(json.dumps(res), flush=True)
