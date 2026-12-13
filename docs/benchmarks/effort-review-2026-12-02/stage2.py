"""Stage-2 runner and grader. Tasks and keys are kept in an offline private archive (never here).

  python stage2.py run   TASKS_DIR OUT_DIR SETTINGS RUNS WORKERS PACKAGES   (comma lists; SETTINGS ids below)
  python stage2.py grade TASKS_DIR OUT_DIR

Each run is one `peerhub ask` in its own empty folder under OUT_DIR, with the package README and sources inline (the
reviewer never sees the key or the tests). Grading is deterministic: a finding matches a defect when it names one of
the defect's files and a line within WINDOW lines of one of its spans; a defect matched by several findings counts once
and the extra findings are neither true nor false; a finding inside a decoy span counts as a decoy hit (false); any
other finding is out of key and listed for adjudication (not counted as false until adjudicated).
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

WINDOW = 3
SETTINGS = {  # id -> (peer, profile, model, effort or None)
    "sonnet-medium": ("cc", "cc.effort", "claude-sonnet-5-5", "medium"),
    "sonnet-high": ("cc", "cc.effort", "claude-sonnet-5-5", "high"),
    "opus-high": ("cc", "cc.deepthink", "claude-opus-5-5", "high"),
    "opus-xhigh": ("cc", "cc.deepthink", "claude-opus-5-5", "xhigh"),
    "sol-medium": ("cx", "cx.effort", "gpt-6.2-sol", "medium"),
    "sol-high": ("cx", "cx.effort", "gpt-6.2-sol", "high"),
    "sol-xhigh": ("cx", "cx.effort", "gpt-6.2-sol", "xhigh"),
    "hydrogen-medium": ("ag", "ag.standard", "gemini-4-hydrogen-medium", None),
    "hydrogen-high": ("ag", "ag.standard", "gemini-4-hydrogen-high", None),
}
PROMPT = """Review the Python package below for defects: places where the code does not do what README.md documents,
under documented use. Report only defects you can justify from the code and the README; style, missing features and
undocumented behaviour are not defects. Write at most 15 findings, one per line, exactly:

FINDING <file path as shown>:<line> <one sentence: the input or call sequence and the wrong outcome>

No other output. The package:

{body}
"""
FINDING = re.compile(r"^\s*FINDING\s+(\S+?):(\d+)\s+(.*)$")


def package_body(pkg: Path) -> str:
    parts = ["=== README.md ===", (pkg / "README.md").read_text(encoding="utf-8")]
    for f in sorted((pkg / "src").rglob("*.py")):
        rel = f.relative_to(pkg).as_posix()
        lines = f.read_text(encoding="utf-8").splitlines()
        parts.append(f"=== {rel} ===")
        parts.append("\n".join(f"{n:4} | {line}" for n, line in enumerate(lines, 1)))
    return "\n".join(parts)


def run_one(tasks: Path, out: Path, setting: str, pkg: str, run: int) -> dict:
    peer, profile, model, effort = SETTINGS[setting]
    tag = f"{setting}.{pkg}.r{run}"
    reply = out / f"{tag}.reply.txt"
    if reply.exists() and "FINDING" in reply.read_text(encoding="utf-8"):
        return {"tag": tag, "skipped": True}
    folder = out / "ws" / tag
    folder.mkdir(parents=True, exist_ok=True)
    prompt = out / f"{tag}.prompt.txt"
    prompt.write_text(PROMPT.format(body=package_body(tasks / pkg)), encoding="utf-8", newline="\n")
    cmd = ["peerhub", "ask", peer, "-p", profile, "--model", model, "-w", str(folder), "--class", "review",
           "--stream", f"bench:s2-{tag}" + os.environ.get("BENCH_STREAM_SUFFIX", ""), "--fresh", "--timeout-seconds", "3600", "--query-file", str(prompt)]
    if effort:
        cmd += ["--effort", effort]
    start = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    reply.write_text(proc.stdout, encoding="utf-8", newline="\n")
    (out / f"{tag}.stderr.txt").write_text(proc.stderr, encoding="utf-8", newline="\n")
    return {"tag": tag, "rc": proc.returncode, "elapsed_s": round(time.monotonic() - start, 1)}


def run(tasks: Path, out: Path, settings: list[str], runs: list[int], workers: int, pkgs: list[str]) -> None:
    if tasks in out.parents:
        sys.exit("OUT_DIR must lie outside the tasks repository")
    out.mkdir(parents=True, exist_ok=True)
    by_peer: dict[str, list] = defaultdict(list)
    for r in runs:
        for p in pkgs:
            for s in settings:
                by_peer[SETTINGS[s][0]].append((s, p, r))
    queues = list(by_peer.values())
    jobs = [q[i] for i in range(max(map(len, queues))) for q in queues if i < len(q)]
    with cf.ThreadPoolExecutor(max_workers=workers) as pool, (out / "timings.jsonl").open("a", encoding="utf-8") as log:
        for res in pool.map(lambda j: run_one(tasks, out, *j), jobs):
            log.write(json.dumps(res) + "\n")
            log.flush()
            print(json.dumps(res), flush=True)


def spans(item: dict) -> list[tuple[str, int, int]]:
    return [(loc["file"], loc["start"], loc["end"]) for loc in item.get("locations", [item])]


def hit(file: str, line: int, sp: list[tuple[str, int, int]]) -> bool:
    return any((file == f or file.endswith("/" + f) or f.endswith("/" + file)) and s - WINDOW <= line <= e + WINDOW
               for f, s, e in sp)


def grade(tasks: Path, out: Path) -> None:
    usage = load_usage()
    rows: dict[str, list] = defaultdict(list)
    per_defect: dict[tuple[str, str], dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    unkeyed = []
    for reply in sorted(out.glob("*.reply.txt")):
        tag = reply.name[: -len(".reply.txt")]
        setting, pkg, _ = tag.split(".")
        defects = json.loads((tasks / pkg / "key/defects.json").read_text(encoding="utf-8"))
        decoys = json.loads((tasks / pkg / "key/decoys.json").read_text(encoding="utf-8"))
        found, decoy_hits, extra, n = set(), 0, 0, 0
        for line in reply.read_text(encoding="utf-8").splitlines():
            m = FINDING.match(line)
            if not m:
                continue
            n += 1
            f, ln, text = m.group(1).replace("\\", "/"), int(m.group(2)), m.group(3)
            ids = [d["id"] for d in defects if hit(f, ln, spans(d))]
            if ids:
                new = [i for i in ids if i not in found]
                found.update(ids)
                extra += not new
            elif any(hit(f, ln, spans(x)) for x in decoys):
                decoy_hits += 1
            else:
                unkeyed.append(f"{tag}\t{f}:{ln}\t{text}")
        for d in defects:
            per_defect[(pkg, d["id"])][setting].append(int(d["id"] in found))
        if n == 0:  # failed or empty receipt: not a review, excluded (listed so it can be rerun)
            print(f"EXCLUDED {tag}: no FINDING lines (rerun it)")
            continue
        u = usage.get(f"bench:s2-{tag}")
        rows[setting].append((len(found), len(defects), decoy_hits, n, u["out"] if u else None, u["in"] if u else None))
    print(f"{'setting':16} runs  recall  decoy_hits/run  findings/run  out_tok/run  out_tok/found")
    for s in sorted(rows):
        v = rows[s]
        f, d = sum(x[0] for x in v), sum(x[1] for x in v)
        known = [x[4] for x in v if x[4] is not None]
        tok = f"{sum(known) / len(known):11.0f}" if len(known) == len(v) else f"{'unknown':>11}"
        per = f"{sum(known) / max(f, 1):13.0f}" if len(known) == len(v) else f"{'unknown':>13}"
        print(f"{s:16} {len(v):4}  {f / d:6.1%}  {sum(x[2] for x in v) / len(v):14.2f}  {sum(x[3] for x in v) / len(v):12.1f}"
              f"  {tok}  {per}")
    print("\nper defect (detection rate by setting):")
    settings = sorted(rows)
    print("defect".ljust(28) + "".join(s[:14].rjust(15) for s in settings))
    for key, by in sorted(per_defect.items()):
        print(f"{key[0]}:{key[1]}".ljust(28) + "".join(
            (f"{sum(by[s]) / len(by[s]):.2f}" if by.get(s) else "-").rjust(15) for s in settings))
    (out / "unkeyed.tsv").write_text("\n".join(unkeyed) + "\n", encoding="utf-8")
    print(f"\n{len(unkeyed)} out-of-key findings -> {out / 'unkeyed.tsv'} (adjudicate before counting them)")


def load_usage() -> dict:
    import sqlite3
    import os
    db = os.environ.get("PEERHUB_DB")
    if not db or not Path(db).is_file():
        return {}
    out = {}
    with sqlite3.connect(db) as con:
        for sid, rj in con.execute("select stream_id, result_json from bridge_deliveries where stream_id like 'bench:s2-%'"):
            u = (json.loads(rj or "null") or {}).get("usage") or {}
            if u.get("output_tokens") is None:
                continue  # unknown, never zero
            out[sid.split("~")[0]] = {"in": u.get("input_tokens"), "out": u["output_tokens"] + (u.get("reasoning_output_tokens") or 0)}
    return out


if __name__ == "__main__":
    cmd, tasks, out = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    if cmd == "run":
        run(tasks, out, sys.argv[4].split(","), [int(x) for x in sys.argv[5].split(",")], int(sys.argv[6]), sys.argv[7].split(","))
    else:
        grade(tasks, out)
