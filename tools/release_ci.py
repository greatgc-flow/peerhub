"""Select the exact candidate's successful CI matrix for publishing."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

CELLS = [("windows-latest", version) for version in ("3.14", "3.15")]
REQUIRED_JOBS = {"ci-pass", *(f"full-matrix ({os_name}, {version})" for os_name, version in CELLS)}
REPORT_NAMES = [f"g2-rc-matrix-{os_name}-py{version}" for os_name, version in CELLS]
REPORT_PATTERN = "junit-g2-rc-matrix-*"
WORKFLOW = "ci.yml"
BRANCH = "main"
DISPATCH = "workflow_dispatch"


def matrix_junit_paths(root: Path) -> list[Path]:
    return [root / f"junit-{name}" / f"{name}.xml" for name in REPORT_NAMES]


def github_rows(endpoint: str, key: str) -> list[dict[str, Any]]:
    result = subprocess.run(["gh", "api", "--paginate", "--slurp", endpoint],
                            check=True, stdout=subprocess.PIPE, encoding="utf-8")
    return [row for page in json.loads(result.stdout) for row in page[key]]


def candidate_runs_endpoint(commit: str) -> str:
    return f"actions/workflows/{WORKFLOW}/runs?head_sha={commit}"


def is_candidate_run(run: dict[str, Any], repo: str, commit: str) -> bool:
    return (run.get("head_sha") == commit
            and run.get("event") in (DISPATCH, "push")
            and run.get("head_branch") == BRANCH
            and all((run.get(key) or {}).get("full_name", "").casefold() == repo.casefold()
                    for key in ("repository", "head_repository")))


def require_on_main(root: Path, head: str) -> None:
    history_error = "Cannot verify origin/main history. Run git fetch to fetch full history for origin/main."
    try:
        shallow = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=root, check=True, capture_output=True, encoding="utf-8", timeout=30,
        )
        if shallow.stdout.strip() != "false":
            raise ValueError(history_error)
        history = subprocess.run(
            ["git", "rev-list", "--first-parent", f"refs/remotes/origin/{BRANCH}", "--"],
            cwd=root, check=True, capture_output=True, encoding="utf-8", timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(history_error) from exc
    if head not in history.stdout.splitlines():
        raise ValueError(f"Candidate {head} is not on the first-parent history of origin/main")


def find_candidate_run(repo: str, commit: str) -> int:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("The candidate commit must be a full Git SHA")
    actions = f"repos/{repo}/actions"
    runs = github_rows(f"repos/{repo}/{candidate_runs_endpoint(commit)}", "workflow_runs")
    for run in runs:
        if not is_candidate_run(run, repo, commit) or run["status"] != "completed" or run["conclusion"] != "success":
            continue
        run_id = run["id"]
        latest = {}
        # A failed-only rerun leaves successful jobs in earlier attempts.
        for attempt in range(run["run_attempt"], 0, -1):
            seen = set()
            for job in github_rows(f"{actions}/runs/{run_id}/attempts/{attempt}/jobs", "jobs"):
                name = job["name"]
                if name in REQUIRED_JOBS:
                    if name in seen:
                        raise ValueError(f"CI run {run_id} has duplicate job {name} in attempt {attempt}")
                    seen.add(name)
                    latest.setdefault(name, job)
            if latest.keys() == REQUIRED_JOBS:
                break
        if latest.keys() == REQUIRED_JOBS and all(
            job["head_sha"] == commit and job["run_id"] == run_id
            and job["status"] == "completed" and job["conclusion"] == "success"
            for job in latest.values()
        ):
            return run_id
    raise ValueError(f"No successful {WORKFLOW} candidate run for {commit} with ci-pass and all {len(CELLS)} full-matrix cells; "
                     "dispatch with full_matrix=true on the candidate ref")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--require-on-main", action="store_true",
                        help="Require the commit on the first-parent history of origin/main before selecting CI")
    args = parser.parse_args()
    try:
        if args.require_on_main:
            require_on_main(Path.cwd(), args.commit)
        run_id = find_candidate_run(args.repo, args.commit)
    except (ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"run-id={run_id}")
    print(f"run-url=https://github.com/{args.repo}/actions/runs/{run_id}")


if __name__ == "__main__":
    main()
