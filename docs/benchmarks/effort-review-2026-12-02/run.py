"""Usage: python run.py SETTINGS|all RUNS WORKERS [OUT_DIR]   (e.g. `all 1 6 ../../../../bench-out`).

Stage runner for the effort-review benchmark: one `peerhub ask` per (setting, task, run), each in its own empty
folder (the reviewer never sees the key), at most N in flight, replies and timings saved for grading."""
from __future__ import annotations

import concurrent.futures as cf
import json
import subprocess
import sys
import time
from pathlib import Path

BENCH = Path(__file__).resolve().parent
OUT = Path(sys.argv[4]).resolve() if len(sys.argv) > 4 else Path.cwd() / "runs"  # never inside this folder: the key is here
TASKS = ("render_budget", "settings_overlay", "parcel_events")
# setting id -> (peer, profile, model, effort or None)
SETTINGS = {
    "sonnet-low": ("cc", "cc.effort", "claude-sonnet-5-5", "low"),
    "sonnet-medium": ("cc", "cc.effort", "claude-sonnet-5-5", "medium"),
    "sonnet-high": ("cc", "cc.effort", "claude-sonnet-5-5", "high"),
    "opus-low": ("cc", "cc.deepthink", "claude-opus-5-5", "low"),
    "opus-medium": ("cc", "cc.deepthink", "claude-opus-5-5", "medium"),
    "opus-high": ("cc", "cc.deepthink", "claude-opus-5-5", "high"),
    "opus-xhigh": ("cc", "cc.deepthink", "claude-opus-5-5", "xhigh"),
    "sol-low": ("cx", "cx.effort", "gpt-6.2-sol", "low"),
    "sol-medium": ("cx", "cx.effort", "gpt-6.2-sol", "medium"),
    "sol-high": ("cx", "cx.effort", "gpt-6.2-sol", "high"),
    "sol-xhigh": ("cx", "cx.effort", "gpt-6.2-sol", "xhigh"),
    "neon-low": ("ag", "ag.standard", "gemini-4-neon-low", None),
    "neon-medium": ("ag", "ag.standard", "gemini-4-neon-medium", None),
    "neon-high": ("ag", "ag.standard", "gemini-4-neon-high", None),
    "hydrogen-medium": ("ag", "ag.standard", "gemini-4-hydrogen-medium", None),
    "hydrogen-high": ("ag", "ag.standard", "gemini-4-hydrogen-high", None),
}


def prompt_for(task: str) -> str:
    src = (BENCH / "tasks" / f"{task}.py").read_text(encoding="utf-8")
    numbered = "\n".join(f"{n:3} | {line}" for n, line in enumerate(src.splitlines(), 1))
    return (BENCH / "prompt.md").read_text(encoding="utf-8").replace("{{MODULE}}", numbered)


def run_one(setting: str, task: str, run: int) -> dict:
    peer, profile, model, effort = SETTINGS[setting]
    tag = f"{setting}.{task}.r{run}"
    folder = OUT / tag
    reply = OUT / f"{tag}.reply.txt"
    if reply.exists() and reply.stat().st_size > 0:
        return {"tag": tag, "skipped": True}
    folder.mkdir(parents=True, exist_ok=True)
    (OUT / f"{tag}.prompt.txt").write_text(prompt_for(task), encoding="utf-8", newline="\n")
    cmd = ["peerhub", "ask", peer, "-p", profile, "--model", model, "-w", str(folder), "--class", "review",
           "--stream", f"bench:effort-{tag}", "--fresh", "--timeout-seconds", "3600",
           "--query-file", str(OUT / f"{tag}.prompt.txt")]
    if effort:
        cmd[cmd.index("--model"):cmd.index("--model")] = ["--effort", effort]
    start = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    elapsed = time.monotonic() - start
    reply.write_text(proc.stdout, encoding="utf-8", newline="\n")
    (OUT / f"{tag}.stderr.txt").write_text(proc.stderr, encoding="utf-8", newline="\n")
    return {"tag": tag, "rc": proc.returncode, "elapsed_s": round(elapsed, 1)}


def main() -> None:
    settings = sys.argv[1].split(",") if len(sys.argv) > 1 and sys.argv[1] != "all" else list(SETTINGS)
    runs = [int(r) for r in (sys.argv[2].split(",") if len(sys.argv) > 2 else ["1"])]
    workers = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    if BENCH in OUT.parents or OUT == BENCH:
        sys.exit("OUT_DIR must lie outside the benchmark folder (reviewers must not see key/)")
    OUT.mkdir(parents=True, exist_ok=True)
    by_peer: dict[str, list] = {}
    for r in runs:
        for s in settings:
            for t in TASKS:
                by_peer.setdefault(SETTINGS[s][0], []).append((s, t, r))
    queues = list(by_peer.values())
    jobs = [q[i] for i in range(max(map(len, queues))) for q in queues if i < len(q)]  # round-robin over peers
    log = OUT / "timings.jsonl"
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(lambda j: run_one(*j), jobs):
            with log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(res) + "\n")
            print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()
