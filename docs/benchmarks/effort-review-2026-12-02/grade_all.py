"""Usage: python grade_all.py [RUNS_DIR]

Grade every saved reply of the effort benchmark and print a per-setting table (mean over tasks and runs)."""
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

BENCH = Path(__file__).resolve().parent
RUNS = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd() / "runs"
LINE = re.compile(r"FOUND (\d+)/3 (\d+)/3 FALSE (\d+) SCORE (\d+)/100")

timings = {}
for raw in (RUNS / "timings.jsonl").read_text(encoding="utf-8").splitlines():
    rec = json.loads(raw)
    if "elapsed_s" in rec:
        timings[rec["tag"]] = rec

rows = defaultdict(list)
detail = []
for reply in sorted(RUNS.glob("*.reply.txt")):
    tag = reply.name[: -len(".reply.txt")]
    setting, task, run = tag.split(".")
    text = reply.read_text(encoding="utf-8")
    out = subprocess.run([sys.executable, "grade.py", task, str(reply)], cwd=BENCH, capture_output=True, text=True)
    m = LINE.search(out.stdout)
    t = timings.get(tag, {})
    if not m or "FINDING" not in text:
        detail.append((tag, "NO-GRADE", t.get("rc"), t.get("elapsed_s"), text.strip().splitlines()[-1:] if text.strip() else ["<empty>"]))
        continue
    s, e, f, score = map(int, m.groups())
    rows[setting].append((s, e, f, score, t.get("elapsed_s")))
    detail.append((tag, score, s, e, f, t.get("elapsed_s")))

print(f"{'setting':16} n  SAFETY  EDGE  FALSE  SCORE  min/run")
for setting in sorted(rows):
    v = rows[setting]
    n = len(v)
    mean = lambda i: sum(x[i] for x in v) / n
    secs = [x[4] for x in v if x[4]]
    print(f"{setting:16} {n}  {mean(0):5.2f}  {mean(1):4.2f}  {mean(2):5.2f}  {mean(3):5.1f}  {sum(secs)/len(secs)/60 if secs else 0:6.1f}")
print()
for d in detail:
    print(*d)
