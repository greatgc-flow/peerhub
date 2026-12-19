"""Grade the paired-round runs. Usage: python grade_runs.py RUNS_DIR  -> writes grades.jsonl and prints a table."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

WT = Path(__file__).resolve().parents[3]
BENCH = WT / "docs" / "benchmarks"
RUNS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(BENCH / "effort-review-2026-12-02"))
from grade import grade_reply, load_key  # noqa: E402

KEY = load_key()
out = []
seen = set()
for line in (RUNS / "timings.jsonl").read_text(encoding="utf-8").splitlines():
    t = json.loads(line)
    if t["tag"] in seen:
        continue
    seen.add(t["tag"])
    reply = RUNS / f"{t['tag']}.reply.txt"
    text = reply.read_text(encoding="utf-8") if reply.exists() else ""
    g: dict = {}
    if t["task"] in ("top", "hard"):
        d = "profiles-top-2026-11-10" if t["task"] == "top" else "profiles-hard-2026-11-10"
        if text.strip():
            p = subprocess.run([sys.executable, str(BENCH / d / "grade.py"), str(reply), "-v"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=900)
            m = re.search(r"SCORE (\d+)/(\d+)", p.stdout)
            g = {"score": int(m.group(1)) if m else 0, "of": int(m.group(2)) if m else (115 if t["task"] == "top" else 100),
                 "failed": [int(x) for x in re.findall(r"^FAIL #(\d+)", p.stdout, re.M)]}
        else:
            g = {"score": 0, "of": 115 if t["task"] == "top" else 100, "empty": True}
    else:
        r = grade_reply(KEY[t["task"]], text)
        g = {"matched": sorted(r.matched), "found": len(r.matched), "false": r.false, "score": r.score}
    usage = t.get("usage") or {}
    rec = {**{k: t[k] for k in ("round", "setting", "task", "model", "start", "elapsed_s", "status")},
           "answering_model": t.get("answering_model"), "cli": t.get("ag_cli_version"),
           "out_tokens": usage.get("output_tokens"), **g}
    out.append(rec)
    print(json.dumps(rec))
(RUNS / "grades.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out), encoding="utf-8", newline="\n")
