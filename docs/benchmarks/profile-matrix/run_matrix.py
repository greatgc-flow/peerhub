"""Model and effort matrix. Usage: python run_matrix.py OUT_DIR JOBS_FILE WORKERS

JOBS_FILE holds one `ROUND PEER MODEL EFFORT TASK` row per line (EFFORT `-` when the model slug carries it).
TASK is top, hard, render_budget, settings_overlay, parcel_events, a suite-v1 task (E1 .. H2) or a fixes.json task
(a PeerHub module as it was before a real fix; the reviewer is not told what was fixed). Each run is one
fresh read-only `peerhub ask PEER --model MODEL` in its own empty folder outside the repository. A finished tag is
skipped, so the same command resumes an interrupted run."""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any

WT = Path(__file__).resolve().parents[3]
BENCH = WT / "docs" / "benchmarks"
LOCK = threading.Lock()


FIX_PROMPT = """Review one Python module of PeerHub, a CLI that runs AI coding CLIs as subprocesses on Windows and POSIX and
stores their replies. The module has at least one real defect that users hit in production. Do not use tools or read
files; the module below is all you need.

Report at most 6 defects, most likely production failure first. Report only behaviour that is wrong in a scenario you
can state. No style remarks. Reply with only these lines, one per defect:
FINDING <line> <one sentence: the input or state, and the wrong result>

{module}
"""


def prompt_for(task: str) -> str:
    fixes = json.loads((Path(__file__).parent / "fixes.json").read_text(encoding="utf-8"))
    if task in fixes:
        shown = subprocess.run(["git", "show", f"{fixes[task]['commit']}~1:{fixes[task]['path']}"], cwd=WT, check=True,
                               capture_output=True, encoding="utf-8").stdout
        return FIX_PROMPT.replace("{module}", "\n".join(f"{n:4} | {x}" for n, x in enumerate(shown.splitlines(), 1)))
    if task == "top":
        return (BENCH / "profiles-top-2026-11-10" / "task.md").read_text(encoding="utf-8")
    if task == "hard":
        return (BENCH / "profiles-hard-2026-11-10" / "task.md").read_text(encoding="utf-8")
    if (BENCH / "suite-v1" / task).is_dir():
        return (BENCH / "suite-v1" / task / "task.md").read_text(encoding="utf-8")
    er = BENCH / "effort-review-2026-12-02"
    src = (er / "tasks" / f"{task}.py").read_text(encoding="utf-8")
    numbered = "\n".join(f"{n:3} | {line}" for n, line in enumerate(src.splitlines(), 1))
    return (er / "prompt.md").read_text(encoding="utf-8").replace("{{MODULE}}", numbered)


def run_one(out: Path, job: tuple[str, ...]) -> None:
    round_id, peer, model, effort, task = job
    tag = f"r{round_id}.{peer}.{model}.{effort}.{task}"
    folder = out / "ws" / tag
    folder.mkdir(parents=True, exist_ok=True)
    prompt = out / f"{tag}.prompt.txt"
    prompt.write_text(prompt_for(task), encoding="utf-8", newline="\n")
    cmd = [sys.executable, "-m", "peerhub", "--db", str(out / "bench.db"), "ask", peer, "--model", model,
           "-w", str(folder), "--stream", f"matrix-{tag}", "--fresh", "--timeout-seconds", "1800", "--json",
           "--query-file", str(prompt)]
    if effort != "-":
        cmd += ["--effort", effort]
    env = dict(os.environ, PYTHONPATH=str(WT), PEERHUB_NO_RECEIPT="1")
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    record = {"tag": tag, "round": round_id, "peer": peer, "model": model, "effort": effort, "task": task,
              "start": started, "elapsed_s": round(elapsed, 1), "rc": proc.returncode,
              **{k: res.get(k) for k in ("status", "error", "answering_model", "usage")}}
    with LOCK, (out / "timings.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    log = out / "timings.jsonl"
    done = {json.loads(line)["tag"] for line in log.read_text(encoding="utf-8").splitlines()
            if json.loads(line)["status"] == "delivered"} if log.exists() else set[str]()
    rows = [tuple(line.split()) for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines() if line.strip()]
    todo = [row for row in rows if "r{}.{}.{}.{}.{}".format(*row) not in done]
    with cf.ThreadPoolExecutor(max_workers=int(sys.argv[3])) as pool:
        list(pool.map(partial(run_one, out), todo))


if __name__ == "__main__":
    main()
