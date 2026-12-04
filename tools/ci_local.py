"""Run local review checks and CI tests, and report lead-session cleanup candidates."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import psutil

from tools.ci_platform import git_output, prose_suite

ROOT = Path(__file__).resolve().parents[1]
PYTEST = ["python", "-u", "-m", "pytest"]
RECEIPT = "completed.json"
CHECKED_DOCS = {
    "readme.md", "contributing.md", "changelog.md", "now.md", "docs/collaboration.md", "docs/commands.md",
    "docs/permissions.md", "docs/release-workflow.md",
}
CHECKED_PREFIXES = ("docs/m2/", "docs/m3/", "docs/roles/", "docs/design/release-path-")


def local_suite(root: Path, base: str) -> str:
    try:
        commit = git_output(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
        diff = ("diff", "--no-renames", "--name-only", "-z")
        paths = set((
            git_output(root, *diff, "--cached", commit, "--")
            + git_output(root, *diff, "--")
            + git_output(root, "ls-files", "--others", "--exclude-standard", "-z")
        ).split("\0")) - {""}
        if any(path.lower() in CHECKED_DOCS or path.lower().startswith(CHECKED_PREFIXES)
               or (root / path).is_symlink() for path in paths):
            return "full"
        return prose_suite(paths)
    except (OSError, subprocess.SubprocessError, ValueError):
        return "full"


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
