"""Semantic judge for stage 2: one ask per package to a seat of a family not under test; the replies are shuffled and
labelled R1..Rn so the judge is blind to the setting.

  python judge.py prompts TASKS_DIR OUT_DIR            writes OUT_DIR/judge/<pkg>.prompt.txt and <pkg>.map.json
  python judge.py run     OUT_DIR PEER PROFILE MODEL    one `peerhub ask` per package (sequential)
  python judge.py score   TASKS_DIR OUT_DIR             recall, decoy hits, unmatched per setting, from the verdicts

The judge answers one line per finding: `R<n>.<k> <defect id>|DECOY|NONE`. A defect counts as found by a run when at
least one of its findings is judged to describe that defect (many-to-many: duplicates count once and are not false).
"""
from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

FINDING = re.compile(r"^\s*FINDING\s+(\S+?):(\d+)\s+(.*)$")
VERDICT = re.compile(r"^\s*R(\d+)\.(\d+)\s+(\S+)")
HEAD = """You judge code-review findings against an answer key. For every finding below, decide which key defect it
describes: the same wrong behaviour at the same place (a finding that names the right place but a different problem
does not match). Answer `DECOY` when it reports one of the listed correct-by-design spots as a defect, `NONE` when it
matches nothing in the key. Output exactly one line per finding, nothing else:

R<n>.<k> <defect id>|DECOY|NONE

Key defects:
{defects}

Correct-by-design spots (decoys):
{decoys}

Findings:
{findings}
"""


def findings_of(reply: Path) -> list[str]:
    out = []
    for line in reply.read_text(encoding="utf-8").splitlines():
        m = FINDING.match(line)
        if m:
            out.append(f"{m.group(1)}:{m.group(2)} {m.group(3)}")
    return out


def prompts(tasks: Path, out: Path) -> None:
    jd = out / "judge"
    jd.mkdir(exist_ok=True)
    by_pkg = defaultdict(list)
    for reply in sorted(out.glob("*.reply.txt")):
        tag = reply.name[: -len(".reply.txt")]
        if findings_of(reply):
            by_pkg[tag.split(".")[1]].append(tag)
    rng = random.Random(20261202)
    for pkg, tags in by_pkg.items():
        rng.shuffle(tags)
        key = json.loads((tasks / pkg / "key/defects.json").read_text(encoding="utf-8"))
        decoys = json.loads((tasks / pkg / "key/decoys.json").read_text(encoding="utf-8"))
        dtext = "\n".join(f"{d['id']}: {d['summary']} (trigger: {d.get('trigger', '')}; at "
                          + ", ".join(f"{l['file']}:{l['start']}-{l['end']}" for l in d["locations"]) + ")" for d in key)
        xtext = "\n".join(f"{x['id']}: {x['file']}:{x['start']}-{x['end']} ({x.get('why_correct', '')})" for x in decoys)
        ftext = []
        for n, tag in enumerate(tags, 1):
            for k, f in enumerate(findings_of(out / f"{tag}.reply.txt"), 1):
                ftext.append(f"R{n}.{k} {f}")
        (jd / f"{pkg}.prompt.txt").write_text(HEAD.format(defects=dtext, decoys=xtext, findings="\n".join(ftext)),
                                              encoding="utf-8", newline="\n")
        (jd / f"{pkg}.map.json").write_text(json.dumps({str(n): t for n, t in enumerate(tags, 1)}), encoding="utf-8")
        print(pkg, len(tags), "replies", len(ftext), "findings")


def run(out: Path, peer: str, profile: str, model: str) -> None:
    jd = out / "judge"
    for p in sorted(jd.glob("*.prompt.txt")):
        pkg = p.name.split(".")[0]
        verdict = jd / f"{pkg}.verdict.txt"
        if verdict.exists() and VERDICT.search(verdict.read_text(encoding="utf-8")):
            continue
        ws = jd / "ws" / pkg
        ws.mkdir(parents=True, exist_ok=True)
        cmd = ["peerhub", "ask", peer, "-p", profile, "--model", model, "-w", str(ws), "--class", "review",
               "--stream", f"bench:s2-judge-{pkg}", "--fresh", "--timeout-seconds", "3600", "--query-file", str(p)]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        verdict.write_text(proc.stdout, encoding="utf-8", newline="\n")
        print(pkg, proc.returncode, len(VERDICT.findall(proc.stdout)) if hasattr(VERDICT, "findall") else "")


def score(tasks: Path, out: Path) -> None:
    jd = out / "judge"
    found = defaultdict(set)      # tag -> defect ids
    counts = defaultdict(lambda: defaultdict(int))  # tag -> DECOY/NONE/MATCH counts
    judged = defaultdict(int)
    for v in sorted(jd.glob("*.verdict.txt")):
        pkg = v.name.split(".")[0]
        mapping = json.loads((jd / f"{pkg}.map.json").read_text(encoding="utf-8"))
        ids = {d["id"] for d in json.loads((tasks / pkg / "key/defects.json").read_text(encoding="utf-8"))}
        for line in v.read_text(encoding="utf-8").splitlines():
            m = VERDICT.match(line)
            if not m or m.group(1) not in mapping:
                continue
            tag, label = mapping[m.group(1)], m.group(3).strip().upper()
            judged[tag] += 1
            if label in ids:
                found[tag].add(label)
                counts[tag]["match"] += 1
            elif label == "DECOY":
                counts[tag]["decoy"] += 1
            else:
                counts[tag]["none"] += 1
    rows = defaultdict(list)
    per_defect = defaultdict(lambda: defaultdict(list))
    for tag in sorted(set(judged)):
        setting, pkg, _ = tag.split(".")
        key = [d["id"] for d in json.loads((tasks / pkg / "key/defects.json").read_text(encoding="utf-8"))]
        total = len(findings_of(out / f"{tag}.reply.txt"))
        if judged[tag] < total:
            print(f"WARN {tag}: judged {judged[tag]} of {total} findings")
        rows[setting].append((len(found[tag]), len(key), counts[tag]["decoy"], counts[tag]["none"], total))
        for d in key:
            per_defect[f"{pkg}:{d}"][setting].append(int(d in found[tag]))
    print(f"{'setting':14} runs  recall  decoy/run  unmatched/run  findings/run")
    for s, v in sorted(rows.items()):
        f, d = sum(x[0] for x in v), sum(x[1] for x in v)
        n = len(v)
        print(f"{s:14} {n:4}  {f / d:6.1%}  {sum(x[2] for x in v) / n:9.2f}  {sum(x[3] for x in v) / n:13.2f}  {sum(x[4] for x in v) / n:12.1f}")
    settings = sorted(rows)
    split = [k for k, by in per_defect.items() if len({round(sum(by[s]) / len(by[s]), 2) for s in settings if by.get(s)}) > 1]
    print(f"\ndefects where settings differ: {len(split)} of {len(per_defect)}")
    for k in sorted(split):
        by = per_defect[k]
        print(f"  {k:24}" + "".join(f"  {s}={sum(by[s])}/{len(by[s])}" for s in settings if by.get(s)))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "prompts":
        prompts(Path(sys.argv[2]), Path(sys.argv[3]))
    elif cmd == "run":
        run(Path(sys.argv[2]), *sys.argv[3:6])
    else:
        score(Path(sys.argv[2]), Path(sys.argv[3]))
