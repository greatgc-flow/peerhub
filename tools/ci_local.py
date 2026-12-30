"""Run local review checks and CI tests, and report lead-session cleanup candidates."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from tools.ci_platform import git_output, prose_suite

ROOT = Path(__file__).resolve().parents[1]
PYTEST = ["python", "-u", "-m", "pytest"]
RECEIPT = "completed.json"
CHECKED_DOCS = {
    "readme.md", "contributing.md", "changelog.md", "now.md", "docs/collaboration.md", "docs/commands.md",
    "docs/guidance-reference.md", "docs/permissions.md", "docs/release-workflow.md",
}
CHECKED_PREFIXES = ("docs/m2/", "docs/m3/", "docs/roles/", "docs/design/release-path-")
RECOVERY = "tests/communication/e2e/test_cli_recovery.py"
LESSONS = "tests/communication/e2e/test_cli_lessons.py"
PACKAGE_TESTS = "tests/communication/package"
M1 = "docs/m1_spec"
M1_VIEWS = (f"{M1}/03_STANDARDS/STANDARDS_DECISION_TABLE.md", f"{M1}/03_STANDARDS/ORIGINAL_LINKS.md")
MONITOR_FIXTURES = "tests/communication/fixtures/monitor"
MONITOR_SOURCES = ("peerhub/cli/monitor", "peerhub/extensions/monitor", "tests/communication/diag/test_monitor",
                   f"{MONITOR_FIXTURES}/")
REFERENCES = ("docs/guidance-reference.md", "docs/lessons.md")
REFERENCE_RENDER = """\
from pathlib import Path
from peerhub.cli.explain_cmd import render_guidance_reference
from peerhub.cli.lessons import render_lessons_reference

for name, render in (("docs/guidance-reference.md", render_guidance_reference),
                     ("docs/lessons.md", render_lessons_reference)):
    path = Path(name)
    text = render()
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8", newline="\\n")
"""


def changed_paths(root: Path, base: str) -> dict[str, set[str]]:
    commit = git_output(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
    diff = ("diff", "--no-renames", "--name-only", "-z")
    return {
        label: set(git_output(root, *args).split("\0")) - {""}
        for label, args in (
            ("committed", (*diff, commit, "HEAD", "--")),
            ("staged", (*diff, "--cached", "HEAD", "--")),
            ("unstaged", (*diff, "--")),
            ("untracked", ("ls-files", "--others", "--exclude-standard", "-z")),
        )
    }


def verification_suite(root: Path, paths: set[str]) -> str:
    if any(path.lower() in CHECKED_DOCS or path.lower().startswith(CHECKED_PREFIXES)
           or (root / path).is_symlink() for path in paths):
        return "full"
    return prose_suite(paths)


def local_suite(root: Path, base: str) -> str:
    try:
        return verification_suite(root, set().union(*changed_paths(root, base).values()))
    except (OSError, subprocess.SubprocessError, ValueError):
        return "full"


@dataclass(frozen=True)
class PrePRCheck:
    name: str
    args: tuple[str, ...]
    outputs: tuple[str, ...] = ()


def pytest_check(name: str, *nodes: str) -> PrePRCheck:
    return PrePRCheck(name, ("-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "--", *nodes))


def pre_pr_checks(root: Path, paths: set[str], tests: list[str]) -> list[PrePRCheck]:
    tracked_text = PrePRCheck("tracked-text-lf", ("-m", "tools.ci_check_tracked_text"))
    marker_inventory = PrePRCheck("platform-marker-inventory", (
        "-m", "tools.ci_platform", "verify-marker-inventory", "--inventory", "ci/platform_sensitive_tests.txt",
    ))
    focused = [pytest_check("focused-tests", *tests)] if tests else []
    # #751 E: a hand-edited CHANGELOG.md instead of a changelog.d fragment failed only in CI.
    changelog = [pytest_check("changelog-fragments", "tests/communication/meta/test_changelog_tags.py")]
    if verification_suite(root, paths) == "docs":
        return [tracked_text, marker_inventory, PrePRCheck("prose-links", ("-m", "tools.check_doc_links")),
                *changelog, *focused]

    checks = [
        tracked_text,
        marker_inventory,
        pytest_check("recovery-registry", f"{RECOVERY}::test_registry_well_formedness",
                     f"{RECOVERY}::test_inventory_driven_ask_path_outcomes_cover_entire_registry",
                     f"{RECOVERY}::test_recovery_actions_parse_with_real_parser"),
        pytest_check("extension-registration", "tests/continuity/test_m2_m3_exit_gates.py"
                     "::test_the_gate_module_lists_name_only_real_extension_modules_and_never_the_m1_modules",
                     "tests/continuity/test_library_freeze_docs.py"),
        *changelog,
        pytest_check("architecture", "tests/communication/architecture"),
        pytest_check("provider-branch-ratchet", f"{PACKAGE_TESTS}/test_provider_branch_ratchet.py"),
        PrePRCheck("generate-cli-snapshots", ("-m", "tools.cli_snapshot", "--update"), ("tests/golden/cli/**/*.txt",)),
        PrePRCheck("generate-command-inventory", ("-m", "tools.command_inventory", "--write"),
                   ("docs/implementation/command_inventory.json",)),
        PrePRCheck("generate-references", ("-c", REFERENCE_RENDER), REFERENCES),
        PrePRCheck("generate-model-profiles", ("-m", "tools.render_model_profiles"), ("docs/model-profiles/*.md",)),
    ]
    if paths.intersection({"peerhub/cli/app.py", "peerhub/cli/diag_cmd.py", "peerhub/_console.py"}) or any(
        path.startswith(MONITOR_SOURCES) for path in paths
    ):
        checks.extend((
            PrePRCheck("generate-monitor-snapshots",
                       ("-m", "tests.communication.fixtures.monitor.regenerate_plain_sections", "--all"),
                       (f"{MONITOR_FIXTURES}/*.json",)),
            pytest_check("monitor-goldens", "tests/communication/diag/test_monitor_frame_golden.py",
                         "tests/communication/diag/test_monitor_plain_golden.py",
                         "tests/communication/diag/test_monitor_expand_rich.py"),
        ))
    if any(path.startswith(f"{M1}/") for path in paths):
        if paths.intersection((*M1_VIEWS, f"{M1}/03_STANDARDS/standards_registry.json",
                               f"{M1}/tools/generate_docs.py")):
            checks.append(PrePRCheck("generate-m1-standards", (f"{M1}/tools/generate_docs.py",), M1_VIEWS))
        checks.append(PrePRCheck("seal-m1", (f"{M1}/tools/seal_package.py",),
                                 tuple(f"{M1}/{name}" for name in
                                       ("MANIFEST.json", "SHA256SUMS.txt", "PACKAGE_VALIDATION.txt"))))
    checks.extend((
        PrePRCheck("help-golden", ("-m", "tools.cli_snapshot", "--check")),
        PrePRCheck("command-inventory", ("-m", "tools.command_inventory", "--check")),
        PrePRCheck("model-profile-freshness", ("-m", "tools.render_model_profiles", "--check")),
        pytest_check("generated-doc-freshness", f"{RECOVERY}::test_guidance_reference_doc_parity",
                     f"{LESSONS}::test_lessons_generation_drift"),
        pytest_check("integration-manifest", f"{PACKAGE_TESTS}/test_integration_manifest.py"
                     "::test_public_integration_manifest"),
    ))
    code = {path for path in paths if path.lower().endswith((".py", ".pyi"))}
    if code or paths.intersection({"pyrightconfig.json", "pyproject.toml"}):
        extra = sorted(path for path in code if not path.startswith("peerhub/") and (root / path).is_file())
        checks.append(PrePRCheck("pyright", ("-m", "pyright", *(("peerhub", *extra) if extra else ()))))
    return checks + focused


def output_bytes(root: Path, patterns: tuple[str, ...]) -> dict[Path, bytes]:
    return {path: path.read_bytes() for pattern in patterns for path in root.glob(pattern) if path.is_file()}


def run_pre_pr_check(root: Path, check: PrePRCheck) -> int:
    before = output_bytes(root, check.outputs)
    try:
        return subprocess.run([sys.executable, *check.args], cwd=root, check=False, timeout=600).returncode
    finally:
        after = output_bytes(root, check.outputs)
        if check.name in {"generate-m1-standards", "generate-monitor-snapshots"}:
            for path, data in after.items():
                if data != before.get(path) and b"\r\n" in data:
                    after[path] = data.replace(b"\r\n", b"\n")
                    path.write_bytes(after[path])
        for path in sorted(before.keys() | after.keys()):
            if before.get(path) != after.get(path):
                print(f"Regenerated {path.relative_to(root).as_posix()}", flush=True)


def pre_pr(root: Path, base: str, tests: list[str], not_run: list[str]) -> int:
    changes = changed_paths(root, base)
    paths = set().union(*changes.values())
    for scope, names in changes.items():
        print(f"{scope}: {', '.join(sorted(names)) or '(none)'}")
    checks = pre_pr_checks(root, paths, tests)
    skips = set(not_run)
    if unknown := skips - {check.name for check in checks}:
        raise ValueError(f"unknown or inapplicable checks: {', '.join(sorted(unknown))}")
    if verification_suite(root, paths) == "docs":
        print("docs: check changed claims against source and get one fresh reader")
    incomplete = False
    failed = False
    generator_s = 0.0
    gate_s = 0.0
    for check in checks:
        if check.name in skips:
            print(f"NOT RUN {check.name}: unavailable in this environment")
            incomplete = True
        elif failed:
            print(f"NOT RUN {check.name}: pending after failure")
        else:
            print(f"Running {check.name}", flush=True)
            started = time.monotonic()
            try:
                status = run_pre_pr_check(root, check)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"NOT RUN {check.name}: {exc}")
                incomplete = True
                continue
            finally:
                elapsed = max(0.0, time.monotonic() - started)
                if check.outputs:
                    generator_s += elapsed
                else:
                    gate_s += elapsed
            if status:
                hint = ("; review CLI/API and hash changes against their sources"
                        if check.name == "integration-manifest" else "")
                print(f"FAIL {check.name} (exit {status}){hint}")
                failed = True
            else:
                print(f"PASS {check.name}")
    print(f"Durations: generators {generator_s:.2f}s, host-gates {gate_s:.2f}s")
    if incomplete:
        print("Host completion required: rerun without --not-run on the lead's host before opening the PR.")
    return 1 if failed else 2 if incomplete else 0


def run_tests(root: Path, args: list[str], *, temp_parent: Path | None = None) -> int:
    if any(arg.startswith("--basetemp") for arg in args):
        raise ValueError("the launcher supplies --basetemp")
    parent = (temp_parent or Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())).resolve()
    if parent.is_relative_to(root.resolve()):
        raise ValueError("test temp parent must be outside the checkout")
    temp = Path(tempfile.mkdtemp(prefix="ph-", dir=parent))
    print(f"Test temp root: {temp}", flush=True)
    env = {**os.environ, **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(temp))}
    result = subprocess.run(
        [sys.executable, "-u", "-m", "pytest", "--basetemp", str(temp / "p"), *args],
        cwd=root, env=env, check=False,
    )
    (temp / RECEIPT).write_text(json.dumps({"temp": str(temp), "checkout": str(root.resolve()),
                                            "exit_code": result.returncode}) + "\n", encoding="utf-8", newline="\n")
    return result.returncode


def temp_finished(path: Path, root: Path) -> bool:
    try:
        if (path.is_symlink() or path.is_junction() or path.resolve().is_relative_to(root.resolve())
                or not re.fullmatch(r"ph-[a-z0-9_]+", path.name)):
            return False
        receipt = json.loads((path / RECEIPT).read_text(encoding="utf-8"))
        return receipt["temp"] == str(path.resolve()) and receipt["checkout"] == str(root.resolve())
    except (OSError, ValueError, TypeError, KeyError):
        return False


def worker_state(pids: list[int]) -> str:
    if not pids:
        return "unknown"
    for pid in pids:
        try:
            if psutil.Process(pid).is_running():
                return "active"
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            return "unknown"
    return "stopped"


def is_merged(root: Path, head: str, target: str) -> bool | None:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", head, target], cwd=root,
        capture_output=True, check=False, timeout=30,
    )
    return {0: True, 1: False}.get(result.returncode)


def inventory(
    root: Path, paths: list[Path], branches: list[str], temps: list[Path], pids: list[int], target: str,
) -> list[dict[str, object]]:
    output = git_output(root, "worktree", "list", "--porcelain", "-z")
    records = [dict(tuple(field.split(" ", 1)) if " " in field else (field, "")
                    for field in record.split("\0")) for record in output.split("\0\0") if record]
    worktrees = {Path(row["worktree"]).resolve(): row for row in records if "worktree" in row}
    primary = next(iter(worktrees), None)
    checked_out = {row.get("branch") for row in records}
    merged_refs = set(git_output(root, "for-each-ref", f"--merged={target}",
                                 "--format=%(refname)", "refs/heads/").splitlines())
    live = worker_state(pids)
    rows: list[dict[str, object]] = []
    for path in paths:
        path = path.resolve()
        row = worktrees.get(path, {})
        available = bool(row.get("HEAD")) and not {"bare", "prunable"} & row.keys()
        merged = is_merged(root, row["HEAD"], target) if available else None
        dirty = None
        if available:
            try:
                dirty = bool(git_output(path, "--no-optional-locks", "status", "--porcelain=v1",
                                        "-z", "--untracked-files=all", "--ignore-submodules=none"))
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        locked = "locked" in row
        rows.append({"kind": "worktree", "path": str(path), "head": row.get("HEAD"), "branch": row.get("branch"),
                     "merged": merged, "dirty": dirty, "locked": locked, "liveness": live,
                     "cleanup_candidate": path not in {primary, root.resolve()} and merged is True and dirty is False
                     and not locked and live == "stopped"})
    for branch in branches:
        ref = f"refs/heads/{branch}"
        merged = ref in merged_refs
        occupied = ref in checked_out
        rows.append({"kind": "branch", "ref": ref, "merged": merged, "checked_out": occupied,
                     "liveness": live, "cleanup_candidate": merged and not occupied and branch != "main"
                     and live == "stopped"})
    for path in temps:
        finished = temp_finished(path, root)
        rows.append({"kind": "temp", "path": str(path), "liveness": "completed" if finished else "unknown",
                     "cleanup_candidate": finished})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prose = commands.add_parser("prose")
    prose.add_argument("--base", required=True)
    pre = commands.add_parser("pre-pr", help="regenerate outputs and run local PR gates")
    pre.add_argument("--base", required=True)
    pre.add_argument("--test", action="append", default=[], metavar="NODE", help="brief's focused pytest node")
    pre.add_argument("--not-run", action="append", default=[], metavar="CHECK",
                     help="record a check unavailable in the current environment")
    test = commands.add_parser("test")
    test.add_argument("--temp-parent", type=Path)
    test.add_argument("pytest_command", nargs=argparse.REMAINDER)
    cleanup = commands.add_parser("inventory")
    cleanup.add_argument("--target", default="refs/remotes/origin/main")
    cleanup.add_argument("--worktree", action="append", type=Path, default=[])
    cleanup.add_argument("--branch", action="append", default=[])
    cleanup.add_argument("--temp", action="append", type=Path, default=[])
    cleanup.add_argument("--worker-pid", action="append", type=int, default=[])
    args = parser.parse_args(argv)
    try:
        if args.command == "pre-pr":
            if any(not node.strip() or node.startswith("-") for node in args.test):
                pre.error("--test requires a pytest node")
            return pre_pr(ROOT, args.base, args.test, args.not_run)
        if args.command == "prose":
            if local_suite(ROOT, args.base) == "full":
                print("full: follow the normal gates for the changed paths")
                return 1
            print("docs: check changed claims against source and get one fresh reader")
            from tools.check_doc_links import main as check_links

            return check_links()
        if args.command == "test":
            command = args.pytest_command
            if command[:5] != ["--", *PYTEST]:
                test.error("expected -- python -u -m pytest followed by pytest arguments")
            return run_tests(ROOT, command[5:], temp_parent=args.temp_parent)
        if any(pid < 1 for pid in args.worker_pid):
            cleanup.error("--worker-pid must be positive")
        print(json.dumps(inventory(ROOT, args.worktree, args.branch, args.temp, args.worker_pid, args.target), indent=2))
        return 0
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"ci_local: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
