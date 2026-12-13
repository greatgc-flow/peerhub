"""Plan-v4 Week 0 timing and M0 admission driver.

Run from the baseline checkout with `python -m tools.m0_bench run --cases
ask diag architecture bare help imports --output REPORT`. Add `--candidate
CHECKOUT` to collect pairs. The `architecture_scan` case is the four-node
proxy for hosts that cannot run tmp_path tests and is descriptive only.

Keep reports in external scratch. Record the head IDs, dependency pins, power
settings and fixture/schedule versions with the run. Use PowerShell 7.4+ with
Standard native argument passing on Windows. Collect serially on one host.

For admission, write a JSON registration with an integer seed, optional
allow_repeat, and comparisons (case, metric, quantile and limit). Register
every mandatory endpoint before collection. Watch producers supply the same
rows schema as run (case, zero-based block and slot, side, and timing fields),
in physical AB/BA order, with one case per keyboard mode. Supply first-frame
milliseconds as a scalar and each redraw class as a list of frame milliseconds.
Mark the redraw comparisons with per_watch_median=true. Use compare with the
registration and one complete report or the first and preregistered repeat
reports. Watch reports must have a unique run_id when submitting two attempts.

For the pre-PR baseline, freeze once, then run pre-pr replay and pre-pr actual
with that manifest and five fresh disposable checkouts per series. The host
must permit Git, generation, Pyright, and the production pre-PR test commands.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from _pytest.terminal import TerminalReporter
    from pytest import Session, TestReport

BLOCKS, SLOTS, RESAMPLES = 3, 40, 10_000
ARCH = "tests/communication/architecture/test_arch_extension_graph.py"
MONITOR = "tests/communication/diag/test_monitor_live_refresh.py"
ARCH_SCAN = (
    "test_extension_import_graph_matches_the_documented_allowlist",
    "test_cli_adapter_layers_import_only_their_dependencies",
    "test_m2_m3_extensions_do_not_depend_on_each_other_across_slices",
    "test_the_allowlist_has_no_dead_entries",
)
ARCH_ALL = ("test_the_graph_scan_sees_relative_imports_and_package_internals", *ARCH_SCAN)
NODES = {
    "ask": ("tests/communication/package/test_ask_refactor_contract.py::test_render_after_settlement",),
    "diag": ("tests/communication/diag/test_diag_plan_339.py::test_cli_plan_json_is_read_only",),
    "architecture": tuple(f"{ARCH}::{name}" for name in ARCH_ALL),
    "architecture_scan": tuple(f"{ARCH}::{name}" for name in ARCH_SCAN),
}
CLI = {"bare": (), "help": ("--help",), "imports": ("--help",)}
MARKER = "M0 "
IMPORT = re.compile(rb"^import time:\s*\d+\s*\|\s*(\d+)\s*\|\s+peerhub\.cli\s*$", re.M)
_TERMINAL: TerminalReporter


def pytest_collection_finish(session: Session) -> None:
    session.config.pluginmanager.get_plugin("terminalreporter").write_line(
        MARKER + json.dumps(["nodes", [item.nodeid for item in session.items]])
    )


def pytest_runtest_logreport(report: TestReport) -> None:
    if os.environ.get("PEERHUB_M0_PHASES") == "1":
        # Under terminal capture, write through to the terminal reporter instead.
        _TERMINAL.write_line(MARKER + json.dumps(
            ["phase", report.nodeid, report.when, report.duration, report.outcome]
        ))


def pytest_sessionstart(session: Session) -> None:
    global _TERMINAL
    _TERMINAL = session.config.pluginmanager.get_plugin("terminalreporter")


def environment(*, measure_phases: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PEERHUB_CI_SERIAL_TIMING"):
        env.pop(name, None)
    env.update(PYTHONDONTWRITEBYTECODE="1", PEERHUB_M0_PHASES=str(int(measure_phases)))
    if measure_phases:
        env["PYTEST_ADDOPTS"] = "-p no:cacheprovider"
    return env


def with_pytest_plugin(env: dict[str, str]) -> dict[str, str]:
    env["PYTEST_PLUGINS"] = "m0_bench"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [
        str(Path(__file__).resolve().parent), env.get("PYTHONPATH"),
    ]))
    return env


def execute(
    root: Path, argv: list[str], env: dict[str, str], *, capture: bool = True, timeout: int = 120,
) -> tuple[float, bytes, bytes]:
    destination = subprocess.PIPE if capture else subprocess.DEVNULL
    start = time.perf_counter_ns()
    result = subprocess.run(
        [sys.executable, *argv], cwd=root, env=env, stdout=destination,
        stderr=destination, timeout=timeout,
    )
    wall_ms = (time.perf_counter_ns() - start) / 1e6
    if result.returncode:
        # Keep test output available to the operator without embedding it in the report.
        if capture and result.stdout:
            sys.stderr.buffer.write(result.stdout)
        if capture and result.stderr:
            sys.stderr.buffer.write(result.stderr)
        raise ValueError(f"{argv} exited {result.returncode}")
    return wall_ms, result.stdout, result.stderr


def records(stdout: bytes) -> list[list[Any]]:
    # A pytest progress dot may appear before the next report on the same line.
    return [json.loads(line.split(MARKER.encode(), 1)[1])
            for line in stdout.splitlines() if MARKER.encode() in line]


def phase_sample(stdout: bytes, expected: tuple[str, ...], case: str) -> dict[str, float]:
    events = records(stdout)
    if [data for kind, *data in events if kind == "nodes"] != [[list(expected)]]:
        raise ValueError(f"{case}: collected nodes changed")
    phases: dict[tuple[str, str], float] = {}
    for kind, *data in events:
        if kind != "phase":
            continue
        node, phase, seconds, outcome = data
        if (node, phase) in phases or outcome != "passed":
            raise ValueError(f"{case}: duplicate or non-passing phase for {node} {phase}")
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"{case}: invalid phase duration")
        phases[node, phase] = seconds * 1000
    if set(phases) != {(node, phase) for node in expected for phase in ("setup", "call", "teardown")}:
        raise ValueError(f"{case}: incomplete phase reports")
    measured = ("setup", "call") if case.startswith("architecture") else ("call",)
    return {"phase_ms": sum(phases[node, phase] for node in expected for phase in measured)}


def sample(root: Path, case: str, *, dry: bool = False) -> dict[str, float]:
    if case in NODES:
        expected = NODES[case]
        paths = (ARCH,) if case == "architecture" else expected
        env = with_pytest_plugin(environment(measure_phases=True))
        wall, stdout, _ = execute(root, ["-m", "pytest", "-q", "--tb=line", *paths], env)
        return {"wall_ms": wall, **phase_sample(stdout, expected, case)}
    argv = ["-m", "peerhub", *CLI[case]]
    if case == "imports":
        argv = ["-X", "importtime", *argv]
    wall, stdout, stderr = execute(root, argv, environment(), capture=dry or case == "imports")
    if case == "imports":
        matches = IMPORT.findall(stderr)
        if len(matches) != 1:
            raise ValueError("expected one cumulative peerhub.cli importtime record")
        if not stdout.startswith(b"usage: peerhub "):
            raise ValueError("unexpected help transcript")
        return {"wall_ms": wall, "import_ms": int(matches[0]) / 1000}
    if dry:
        marker = b"usage: peerhub " if case == "help" else b"PeerHub guide (decisions only)"
        if not stdout.startswith(marker) or stderr:
            raise ValueError(f"unexpected {case} transcript")
    return {"wall_ms": wall}


def quantile(values: list[float] | tuple[float, ...], probability: float) -> float:
    return sorted(values)[math.ceil(len(values) * probability) - 1]


def spread(values: list[float] | tuple[float, ...]) -> dict[str, float]:
    return {
        "n": len(values), "min_ms": min(values), "p50_ms": quantile(values, 0.5),
        "p95_ms": quantile(values, 0.95), "max_ms": max(values),
    }


def side_order(block: int, slot: int, paired: bool) -> tuple[str, ...]:
    if not paired:
        return ("baseline",)
    return ("baseline", "candidate") if (block + slot) % 2 == 0 else ("candidate", "baseline")


def benchmark(root: Path, candidate: Path | None, cases: list[str]) -> dict[str, Any]:
    roots = {"baseline": root}
    if candidate is not None:
        roots["candidate"] = candidate
    rows: list[dict[str, Any]] = []
    for side, checkout in roots.items():
        for case in cases:
            print(f"Dry run {side} {case}", file=sys.stderr, flush=True)
            sample(checkout, case, dry=True)
        for case in ("bare", "help"):
            if case in cases:
                for _ in range(5):
                    sample(checkout, case)
    if "imports" in cases:
        for slot in range(10):
            for side in side_order(0, slot, candidate is not None):
                rows.append({"case": "imports", "block": 0, "slot": slot, "side": side,
                             **sample(roots[side], "imports")})
    timed = [case for case in cases if case != "imports"]
    for block in range(BLOCKS) if timed else ():
        print(f"Block {block + 1}/{BLOCKS}: {', '.join(timed)}", file=sys.stderr, flush=True)
        for slot in range(SLOTS):
            order = timed if (block + slot) % 2 == 0 else reversed(timed)
            for case in order:
                for side in side_order(block, slot, candidate is not None):
                    rows.append({"case": case, "block": block, "slot": slot, "side": side,
                                 **sample(roots[side], case)})
    summary: dict[str, dict[str, dict[str, dict[str, float]]]] = {}
    for side in roots:
        summary[side] = {}
        for case in cases:
            observations = [row for row in rows if row["case"] == case and row["side"] == side]
            summary[side][case] = {key: spread([row[key] for row in observations])
                                   for key in observations[0] if key.endswith("_ms")}
    return {"run_id": uuid4().hex, "rows": rows, "summary": summary}

def positive(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < math.inf:
        raise ValueError("timings must be finite positive numbers in milliseconds")
    return value


def paired_blocks(
    rows: list[dict[str, Any]], comparison: dict[str, Any],
) -> list[list[tuple[float, float]]]:
    case, metric = comparison["case"], comparison["metric"]
    selected = [row for row in rows if row["case"] == case]
    expected = [(block, slot, side) for block in range(BLOCKS) for slot in range(SLOTS)
                for side in side_order(block, slot, paired=True)]
    if [(row["block"], row["slot"], row["side"]) for row in selected] != expected:
        raise ValueError(f"{case}: incomplete, duplicate, or out-of-order pairs")
    timings: dict[tuple[int, int, str], float] = {}
    for row in selected:
        value = row[metric]
        # All frames from one watch contribute one observation to the bootstrap.
        if comparison.get("per_watch_median", False):
            if not isinstance(value, list) or not value:
                raise ValueError(f"{case}: expected frame timings for every watch")
            value = quantile([positive(frame) for frame in value], 0.5)
        timings[row["block"], row["slot"], row["side"]] = positive(value)
    return [[(timings[block, slot, "baseline"], timings[block, slot, "candidate"])
             for slot in range(SLOTS)] for block in range(BLOCKS)]


def ratio(pairs: list[tuple[float, float]], probability: float) -> float:
    baseline, candidate = zip(*pairs)
    return quantile(candidate, probability) / quantile(baseline, probability)


def paired_result(
    blocks: list[list[tuple[float, float]]], comparison: dict[str, Any],
    coverage: float, rng: random.Random,
) -> dict[str, Any]:
    probability, limit = comparison["quantile"], comparison["limit"]
    pooled = [pair for block in blocks for pair in block]
    distributions = [
        ratio([pair for block in blocks for pair in rng.choices(block, k=SLOTS)], probability)
        for _ in range(RESAMPLES)
    ]
    upper = quantile(distributions, coverage)
    point = ratio(pooled, probability)
    block_ratios = [ratio(block, probability) for block in blocks]
    points_pass = point <= limit and (limit >= 1 or sum(item <= limit for item in block_ratios) >= 2)
    baseline, candidate = zip(*pooled)
    return {
        "comparison": comparison, "baseline": spread(baseline), "candidate": spread(candidate),
        "ratio": point, "change_percent": (point - 1) * 100,
        "change_ms": quantile(candidate, probability) - quantile(baseline, probability),
        "block_ratios": block_ratios, "upper_ratio": upper,
        "status": "PASS" if points_pass and upper <= limit else ("INCONCLUSIVE" if points_pass else "FAIL"),
    }


def compare(registration: dict[str, Any], attempts: list[dict[str, Any]]) -> dict[str, Any]:
    if type(registration["seed"]) is not int or type(registration.get("allow_repeat", False)) is not bool:
        raise ValueError("register an integer seed and a boolean repeat policy")
    comparisons = registration["comparisons"]
    keys = [(item["case"], item["metric"], item["quantile"]) for item in comparisons]
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("register a nonempty, unique mandatory comparison family")
    for item in comparisons:
        if item["case"] in ("architecture_scan", "imports", "pre_pr"):
            raise ValueError("descriptive cases cannot be used for admission")
        if type(item.get("per_watch_median", False)) is not bool:
            raise ValueError("per_watch_median must be boolean")
        if item["quantile"] not in (0.5, 0.95) or item["limit"] not in (0.80, 0.95, 1.05):
            raise ValueError("use the plan-v4 quantiles and ratio limits")
        if item["limit"] == 1.05 and item["quantile"] != 0.95:
            raise ValueError("controls must use p95")
        if item["limit"] < 1 and item["quantile"] != 0.5:
            raise ValueError("improvement targets must use p50")
    repeat = registration.get("allow_repeat", False)
    if len(attempts) not in ((1, 2) if repeat else (1,)):
        raise ValueError("repeat must be preregistered")
    if len(attempts) == 2:
        run_ids = [attempt.get("run_id") for attempt in attempts]
        if any(not isinstance(run_id, str) or not run_id for run_id in run_ids) or run_ids[0] == run_ids[1]:
            raise ValueError("repeat requires distinct run IDs")
        if attempts[0]["rows"] == attempts[1]["rows"]:
            raise ValueError("repeat data duplicates the first attempt")
    coverage = 1 - (0.025 if repeat else 0.05) / len(keys)
    reports: list[dict[str, Any]] = []
    rng = random.Random(registration["seed"])
    for attempt in attempts:
        if reports and reports[-1]["status"] != "INCONCLUSIVE":
            raise ValueError("only an inconclusive first attempt may be repeated")
        # Validate the entire attempt before computing any bounds.
        blocks = [paired_blocks(attempt["rows"], item) for item in comparisons]
        results = [paired_result(pairs, item, coverage, rng) for pairs, item in zip(blocks, comparisons)]
        statuses = {result["status"] for result in results}
        status = "FAIL" if "FAIL" in statuses else ("INCONCLUSIVE" if "INCONCLUSIVE" in statuses else "PASS")
        reports.append({"run_id": attempt.get("run_id"), "status": status, "results": results})
    status = reports[-1]["status"]
    if status == "INCONCLUSIVE" and (not repeat or len(reports) == 2):
        status = "FAIL"
    return {
        "status": status, "coverage": coverage, "resamples": RESAMPLES,
        "registration": registration, "attempts": reports,
    }


PRE_PR_PATHS = ("peerhub/cli/app.py", "peerhub/cli/monitor.py")
FOCUSED = (ARCH, MONITOR)


def freeze() -> dict[str, Any]:
    from dataclasses import asdict
    from tools.ci_local import pre_pr_checks

    return {
        "changed_paths": PRE_PR_PATHS, "focused": FOCUSED,
        "checks": [asdict(check) for check in pre_pr_checks(Path.cwd(), set(PRE_PR_PATHS), list(FOCUSED))],
    }


def host_actual_checks(manifest_path: str, base: str) -> list[dict[str, Any]]:
    from dataclasses import asdict
    from tools.ci_local import changed_paths, pre_pr_checks

    paths = {path for group in changed_paths(Path.cwd(), base).values() for path in group}
    focused = read_json(manifest_path)["focused"]
    return [asdict(check) for check in pre_pr_checks(Path.cwd(), paths, focused)]


def host_hashes(patterns: list[str]) -> dict[str, str]:
    from hashlib import sha256
    from tools.ci_local import output_bytes

    return {path.as_posix(): sha256(data).hexdigest()
            for path, data in sorted(output_bytes(Path("."), tuple(patterns)).items())}


def host_replay(manifest_path: str) -> int:
    from tools.ci_local import PrePRCheck, run_pre_pr_check

    for entry in read_json(manifest_path)["checks"]:
        check = PrePRCheck(entry["name"], tuple(entry["args"]), tuple(entry["outputs"]))
        print(MARKER + json.dumps(["check", check.name]), flush=True)
        if status := run_pre_pr_check(Path.cwd(), check):
            return status
    return 0


def pre_pr(mode: str, checkouts: list[Path], manifest_path: Path, base: str) -> dict[str, Any]:
    manifest = read_json(manifest_path)
    rows: list[dict[str, Any]] = []
    for checkout in checkouts:
        env = with_pytest_plugin(environment())
        checks = manifest["checks"]
        if mode == "replay":
            argv = ["-c", "import m0_bench,sys; sys.exit(m0_bench.host_replay(sys.argv[1]))",
                    str(manifest_path.resolve())]
        else:
            _, planned, _ = execute(checkout, [
                "-c", "import json,m0_bench,sys; print(json.dumps(m0_bench.host_actual_checks(*sys.argv[1:])))",
                str(manifest_path.resolve()), base,
            ], env)
            checks = json.loads(planned)
            argv = ["-m", "tools.ci_local", "pre-pr", "--base", base,
                    *(arg for path in manifest["focused"] for arg in ("--test", path))]
        wall, stdout, _ = execute(checkout, argv, env, timeout=3600)
        if mode == "actual":
            names = [name.decode() for name in re.findall(rb"^Running ([a-z0-9-]+)\r?$", stdout, re.M)]
            if names != [check["name"] for check in checks]:
                raise ValueError("actual gate checks differ from the pre-run manifest")
        transcripts = [data[0] for kind, *data in records(stdout) if kind == "nodes"]
        if not transcripts or any(not nodes for nodes in transcripts):
            raise ValueError("missing pre-PR collection transcript")
        _, evidence, _ = execute(checkout, [
            "-c", "import json,m0_bench,sys; print(json.dumps(m0_bench.host_hashes(sys.argv[1:])))",
            *(pattern for check in checks for pattern in check["outputs"]),
        ], env)
        expected = sum(check["args"][:2] == ["-m", "pytest"] for check in checks)
        if len(transcripts) != expected:
            raise ValueError("incomplete pre-PR collection transcript")
        row = {"wall_ms": wall, "collected_nodes": transcripts, "checks": checks,
               "generated_sha256": json.loads(evidence)}
        if rows and any(row[key] != rows[0][key] for key in ("checks", "collected_nodes", "generated_sha256")):
            raise ValueError("pre-PR workload or generated files changed within the five-run series")
        rows.append(row)
    return {"mode": mode, "rows": rows, "summary": spread([row["wall_ms"] for row in rows])}


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="collect local proxies or AB/BA pairs")
    run.add_argument("--cases", nargs="+", choices=(*NODES, *CLI), required=True)
    run.add_argument("--candidate", type=Path, help="prepared checkout paired with the current checkout")
    run.add_argument("--dry-run", action="store_true", help="run one transcript check per selected case")
    run.add_argument("--output", type=Path)
    admission = commands.add_parser("compare", help="evaluate mandatory endpoints from a preregistered JSON family")
    admission.add_argument("registration", type=Path)
    admission.add_argument("attempt", type=Path, nargs="+")
    admission.add_argument("--output", type=Path)
    manifest = commands.add_parser("freeze", help="emit the frozen Week 0 pre-PR manifest without running checks")
    manifest.add_argument("--output", type=Path)
    gate = commands.add_parser("pre-pr", help="lead host: run replay or actual gate on five prepared disposable checkouts")
    gate.add_argument("mode", choices=("replay", "actual"))
    gate.add_argument("manifest", type=Path)
    gate.add_argument("checkouts", type=Path, nargs=5)
    gate.add_argument("--base", default="origin/main")
    gate.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = Path.cwd().resolve()
    roots = [root]
    try:
        if args.command == "run":
            candidate = args.candidate.resolve(strict=True) if args.candidate is not None else None
            if candidate == root or len(set(args.cases)) != len(args.cases):
                raise ValueError("use distinct checkouts and select each case once")
            if candidate is not None:
                roots.append(candidate)
        elif args.command == "pre-pr":
            roots.extend(path.resolve(strict=True) for path in args.checkouts)
            if any(a.is_relative_to(b) for i, a in enumerate(roots) for j, b in enumerate(roots) if i != j):
                raise ValueError("use five separate disposable checkouts outside the driver's checkout")
        if args.output is not None:
            output = args.output.resolve()
            if any(output.is_relative_to(checkout) for checkout in roots):
                raise ValueError("report must be outside the checkouts")
            if output.exists():
                raise ValueError("report already exists")

        if args.command == "run":
            if args.dry_run:
                report = {"dry_run": {case: [sample(checkout, case, dry=True) for checkout in roots]
                                      for case in args.cases}}
            else:
                report = benchmark(root, candidate, args.cases)
        elif args.command == "compare":
            report = compare(read_json(args.registration), [read_json(path) for path in args.attempt])
        elif args.command == "freeze":
            report = freeze()
        else:
            report = pre_pr(args.mode, roots[1:], args.manifest, args.base)
        result = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if args.output is not None:
            with output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(result)
            print(json.dumps(report.get("summary", {"status": report.get("status", "recorded")}), indent=2))
        else:
            print(result, end="")
        return {"FAIL": 1, "INCONCLUSIVE": 2}.get(report.get("status"), 0)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"M0 driver: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
