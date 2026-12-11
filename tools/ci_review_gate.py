"""Check independent, head-bound GitHub review evidence for gated PRs."""
from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from tools.ci_platform import changed_paths
from tools.release_ci import git_output, github_rows, protected_paths

SAFETY_PATHS = (
    "peerhub/cli/core_cmd.py",
    "peerhub/cli/review.py",
    "peerhub/cli/run_scope.py",
    "peerhub/cli/store*.py",
    "peerhub/cli/update.py",
    "peerhub/core/connection.py",
    "peerhub/core/migrations.py",
    "peerhub/core/schema_version.py",
    "peerhub/core/store.py",
    "peerhub/core/workspace.py",
    "peerhub/extensions/adapters/cx.py",
    "peerhub/extensions/approval.py",
    "peerhub/extensions/backup.py",
    "peerhub/extensions/batch.py",
    "peerhub/extensions/boundary.py",
    "peerhub/extensions/bridge_recovery.py",
    "peerhub/extensions/caller.py",
    "peerhub/extensions/process_tree.py",
    "peerhub/extensions/schema_guard.py",
    "peerhub/extensions/sqlite_tx.py",
)
REVIEWER_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
SUBMITTED_STATES = {"APPROVED", "COMMENTED", "CHANGES_REQUESTED"}


def gated_paths(root: Path, base: str, head: str) -> set[str]:
    fork = git_output(root, "merge-base", base, head).strip()
    return protected_paths(root, base, changed_paths(root, fork, head), extra_patterns=SAFETY_PATHS)


def review_frames(reviews: Iterable[Mapping[str, Any]], head: str, author_id: int) -> list[str]:
    frames: list[str] = []
    approved = False
    for review in reviews:
        if review["commit_id"] != head or review["state"] not in SUBMITTED_STATES:
            continue
        if review["author_association"] not in REVIEWER_ASSOCIATIONS:
            continue
        user = review.get("user")
        if not user or user["id"] == author_id or user["type"] != "User":
            continue
        body = review.get("body")
        if isinstance(body, str) and body.startswith("VERDICT:"):
            frames.append(body)
            approved |= review["state"] == "APPROVED"
    if not approved:
        raise ValueError("Submit an independent GitHub approval with a framed review of the current PR head.")
    return frames


def verify_review_files(paths: Sequence[Path], head: str) -> None:
    # Path classification runs before the trusted checkout's dependencies are installed.
    from peerhub.cli.review import run_review_summary

    output = io.StringIO()
    with redirect_stdout(output):
        status = run_review_summary(paths, json_output=True, expect_sha=head)
    if status:
        raise ValueError(f"Review summary failed for PR head {head}.")
    if any(row["safety"] > 0 for row in json.loads(output.getvalue())):
        raise ValueError("Resolve the open SAFETY findings in the current PR reviews.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    paths = commands.add_parser("paths")
    paths.add_argument("base")
    paths.add_argument("head")
    verify = commands.add_parser("verify")
    verify.add_argument("repo")
    verify.add_argument("pr", type=int)
    verify.add_argument("head")
    verify.add_argument("author_id", type=int)
    args = parser.parse_args(argv)

    try:
        if args.command == "paths":
            print("true" if gated_paths(Path.cwd(), args.base, args.head) else "false")
        else:
            endpoint = f"repos/{args.repo}/pulls/{args.pr}/reviews"
            frames = review_frames(github_rows(endpoint, "", capture_stderr=True), args.head, args.author_id)
            with tempfile.TemporaryDirectory(prefix="peerhub-review-") as directory:
                files = [Path(directory) / f"review-{index}.txt" for index in range(len(frames))]
                for path, body in zip(files, frames, strict=True):
                    path.write_text(body, encoding="utf-8", newline="\n")
                verify_review_files(files, args.head)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"Review gate failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
