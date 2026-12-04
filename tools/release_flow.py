"""Run candidate CI and local live validation, then prepare a GitHub release draft."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from shutil import rmtree
from tempfile import NamedTemporaryFile
from typing import Any, Literal, Protocol, cast
from urllib.parse import quote
from uuid import uuid4
from xml.etree.ElementTree import ParseError, parse

import psutil
from filelock import FileLock

from tools.ci_platform import verify_required_cases, version_changed
from tools.live_gate import (
    EVIDENCE_DIR, ROOT, STAGES, checkpoint_evidence, evidence_json_name, file_digest, quota_notice,
)
from tools import release_ci, release_classify, release_receipt
from tools.release_ci import BRANCH, DISPATCH, REPORT_PATTERN, REQUIRED_JOBS, WORKFLOW, candidate_runs_endpoint, is_candidate_run
from tools.release_evidence import RELEASE_POLICY_REL, candidate_ci_errors, live_quota_record, source_binding_errors, source_version
from tools.release_notes import release_notes

JUNIT_NAMES = tuple(name for _, _, name in STAGES)
POLL_SECONDS = 10
PUSH_DISCOVERY_POLLS = 3
PUSH_ROUTE_POLL_SECONDS = 60
PUSH_ROUTE_PROGRESS_SECONDS = 5 * 60
PUSH_ROUTE_WAIT_SECONDS = 30 * 60
ACTIVE_CI_STATUSES = {"queued", "in_progress", "requested", "waiting", "pending"}
LIVE_WAIT_SECONDS = 1
LIVE_STOP_SECONDS = 30
RETRY_POLLS = 18
DRAFT_READ_POLLS = 6
DRAFT_READ_SECONDS = 5
FREEZE_NAME = "PEERHUB_RELEASE_FREEZE"
PUBLISH_WORKFLOW = "publish.yml"
RELEASES_QUERY = """
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    releases(first: 100, after: $endCursor) {
      nodes { databaseId tagName }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


def retry_is_safe(jobs: dict[str, str], *, required: set[str] = REQUIRED_JOBS) -> bool:
    """Recognize the matrix cancellation eligible for a failed-only rerun."""
    cells = {jobs.get(name) for name in required - {"ci-pass"}}
    rerunnable = any(jobs.get(name) == "cancelled" and name.startswith("candidate-shard (")
                     for name in required)
    return (rerunnable and cells <= {"success", "cancelled", "skipped"}
            and jobs.get("ci-pass") in {"failure", "success", "skipped"}
            and all(conclusion in {"success", "skipped"}
                    for name, conclusion in jobs.items() if name not in required))


class FlowError(Exception):
    pass


class StaleRelease(FlowError):
    pass


class StalePreparationCI(FlowError):
    pass


class G3OptInRequired(FlowError):
    pass


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def preparation_checks(tier: int) -> tuple[str, str]:
    return ("full-local-suite" if tier == 3 else "focused-tests", "pyright")


def passed_local_check(proof: dict[str, Any], head: str, name: str) -> bool:
    result = proof.get("checks", {}).get(name, {})
    digest = result.get("sha256")
    return (result.get("head") == head and result.get("outcome") == "passed"
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None)


def verify_preparation(proof: dict[str, Any], head: str, *, tier: int, g3: bool = False,
                       ci_verified: bool = False) -> None:
    if proof.get("head") != head:
        raise FlowError("preparation head differs from the checked-out head")
    names = ("cli-snapshot",) if ci_verified else (*preparation_checks(tier), "cli-snapshot")
    for name in names:
        if not passed_local_check(proof, head, name):
            raise FlowError(f"missing successful head-bound preparation check {name}")
    if g3 and proof.get("g3_opt_in") is not True:
        raise G3OptInRequired("G3 requires explicit quota opt-in")


def timing_report(
    events: list[dict[str, Any]], *, classified: float, frozen: float, pypi: float,
) -> dict[str, Any]:
    return {
        "attempts": [dict(row, queue_seconds=row["started"] - row["queued"],
                          execution_seconds=row["finished"] - row["started"]) for row in events],
        "verify_wall_seconds": (max(row["finished"] for row in events) - min(row["queued"] for row in events)
                                if events else 0),
        "frozen_to_pypi_seconds": pypi - frozen,
        "classify_to_pypi_seconds": pypi - classified,
    }


def positive_id(value: object, label: str) -> int:
    if type(value) is not int or value < 1:
        raise FlowError(f"{label} has invalid ID {value!r}")
    return value


class LiveProcess(Protocol):
    @property
    def pid(self) -> int: ...
    def poll(self) -> int | None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def wait_for_live(live: LiveProcess) -> int:
    while True:
        try:
            return live.wait(timeout=LIVE_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            continue


CommandResult = subprocess.CompletedProcess[bytes] | LiveProcess


class Runner(Protocol):
    def __call__(self, cmd: list[str], *, cwd: Path, log: Path | None = None,
                 timeout: float | None = None) -> CommandResult: ...


def _live_gate_running() -> bool:
    """True when any process runs the live gate module; its PID may be missing from a lock (a kill before the record)."""
    for proc in psutil.process_iter(["cmdline"]):
        with suppress(psutil.Error):
            if "tools.live_gate" in (proc.info.get("cmdline") or []):
                return True
    return False


def is_windows() -> bool:
    return sys.platform == "win32"


def run(cmd: list[str], *, cwd: Path, log: Path | None = None, timeout: float | None = None) -> CommandResult:
    if log is None:
        return subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    windows = is_windows()
    # Keep the gate alive through a console Ctrl+C so the caller can stop its tree by PID.
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if windows else 0
    with log.open("wb") as stream:
        return subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stream,
                                stderr=subprocess.STDOUT, creationflags=flags, start_new_session=not windows)


@dataclass
class State:
    head: str
    ci_run_id: int
    live_status: str = "pending"
    evidence_sha256: dict[str, str] = field(default_factory=dict[str, str])
    retry_requested: bool = False
    initial_ci_attempt: int = 1
    release_id: int | None = None
    create_sent: bool = False
    candidate_branch: str = BRANCH
    candidate_path: Literal["pre_merge", "post_merge"] = "post_merge"
    report_sha256: dict[str, str] = field(default_factory=dict[str, str])
    staged_asset_id: int | None = None
    dry_run_id: int | None = None
    flip_sent: bool = False
    timings: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])


class ReleaseFlow:
    def __init__(self, version: str, root: Path, runner: Runner, sleep: Callable[[float], None],
                 clock: Callable[[], float] = time.monotonic, *, owner_ack_ag_exhausted: bool = False) -> None:
        self.version = version
        self.tag = f"v{version}"
        self.root = root
        self._sharded = (root / release_ci.SHARD_PLAN_REL).is_file() and source_version(root) == version
        self.live_json_dir = root / EVIDENCE_DIR.relative_to(ROOT)
        self.state_path = self.live_json_dir.with_name("release-flow") / f"state-{version}.json"
        self.evidence_dir = self.state_path.with_name(f"evidence-{version}") if self.sharded() else self.live_json_dir
        self.lock_path = self.state_path.with_name(f"lock-{version}")
        self.live_checkpoint = self.state_path.with_name(f"live-{version}.json")
        self.live_log = self.evidence_dir / "release-flow-live.log"
        self.intake_path = self.state_path.with_name(f"intake-{version}.json")
        self.freeze_path = self.state_path.with_name(f"freeze-{version}.json")
        self.run = runner
        self.sleep = sleep
        self.clock = clock
        self.owner_ack_ag_exhausted = owner_ack_ag_exhausted
        self.g3_opt_in = False
        self.keep_lock = False
        self.live_process: LiveProcess | None = None  # registered the moment the gate is launched
        self.repo: str
        self.head: str

    @staticmethod
    def checked(result: CommandResult) -> bytes:
        if not isinstance(result, subprocess.CompletedProcess):
            raise TypeError("expected a completed command")
        if result.returncode:
            detail = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace").strip()
            raise FlowError(f"{' '.join(result.args)} exited {result.returncode}" + (f": {detail}" if detail else ""))
        return result.stdout

    def git(self, *args: str) -> str:
        return self.checked(self.run(["git", *args], cwd=self.root)).decode("utf-8", errors="replace").strip()

    def gh(self, *args: str, cwd: Path | None = None) -> CommandResult:
        return self.run(["gh", *args, "--repo", f"github.com/{self.repo}"], cwd=cwd or self.root)

    def api_request(self, path: str, *flags: str) -> CommandResult:
        return self.run(["gh", "api", "--hostname", "github.com", *flags, path], cwd=self.root, timeout=60)

    def api_bytes(self, endpoint: str, *flags: str) -> bytes:
        return self.checked(self.api_request(f"repos/{self.repo}/{endpoint}", *flags))

    def api(self, endpoint: str, *flags: str) -> Any:
        return json.loads(self.api_bytes(endpoint, *flags))

    def write_atomic(self, path: Path, raw: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def read_variable(self, name: str) -> dict[str, Any]:
        endpoint = f"repos/{self.repo}/actions/variables/{name}"
        result = self.api_request(endpoint, "--include")
        if isinstance(result, subprocess.CompletedProcess) and re.match(rb"HTTP/\S+ 404(?:\s|$)", result.stdout):
            return {}
        _, separator, body = self.checked(result).replace(b"\r\n", b"\n").partition(b"\n\n")
        if not separator:
            raise FlowError(f"missing HTTP headers for {name}")
        value = json.loads(json.loads(body)["value"])
        if not isinstance(value, dict):
            raise FlowError(f"{name} must hold a JSON object")
        return value

    def write_variable(self, name: str, value: dict[str, Any]) -> None:
        result = self.gh("variable", "set", name, "--body", release_receipt.canonical_json(value).decode())
        if not isinstance(result, subprocess.CompletedProcess) or result.returncode:
            raise FlowError(f"could not write Actions variable {name}")

    def prepared_lock(self) -> FileLock:
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        return FileLock(str(common / "peerhub-release-prepared.lock"), timeout=30)

    def update_prepared(self, head: str, record: dict[str, Any], *, closed: set[str] | None = None) -> None:
        with self.prepared_lock():
            rows = self.read_variable(release_receipt.PREPARED_NAME)
            for old_head in closed or ():
                rows.pop(old_head, None)
            previous = rows.get(head)
            if previous and "prepared_at" in previous and "prepared_at" in record:
                record["prepared_at"] = previous["prepared_at"]
            if (previous and previous.get("pr") == record.get("pr")
                    and "pr_ci" in previous and "pr_ci" not in record):
                # A same-head merge or G3-only preparation must retain the open PR's binding.
                record["pr_ci"] = previous["pr_ci"]
            rows[head] = record
            self.write_variable(release_receipt.PREPARED_NAME, rows)
            actual = self.read_variable(release_receipt.PREPARED_NAME)
            if release_receipt.canonical_json(actual) != release_receipt.canonical_json(rows):
                raise FlowError("prepared record did not read back as written")

    def check_checkout(self) -> None:
        if self.git("status", "--porcelain", "--untracked-files=all"):
            raise FlowError("working tree is dirty")
        if (current := self.git("rev-parse", "HEAD")) != self.head:
            raise FlowError(f"checkout HEAD changed to {current}; expected {self.head}")

    def fetch_main(self) -> None:
        self.git("fetch", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}", "--tags")

    def check_main(self) -> None:
        # The full ref name: a local branch or tag called origin/main must not shadow the fetched remote-tracking ref.
        if (remote := self.main_sha()) != self.head:
            raise FlowError(f"origin/{BRANCH} is {remote}; expected HEAD {self.head}")

    def main_sha(self) -> str:
        return self.git("rev-parse", "--verify", f"refs/remotes/origin/{BRANCH}^{{commit}}")

    def read_release(self, endpoint: str) -> dict[str, Any] | None:
        result = self.api_request(f"repos/{self.repo}/{endpoint}", "--include")
        if isinstance(result, subprocess.CompletedProcess) and result.returncode:
            status, _, _ = result.stdout.partition(b"\n")
            if re.match(rb"HTTP/\S+ 404(?:\s|$)", status):
                return None
        _, separator, body = self.checked(result).replace(b"\r\n", b"\n").partition(b"\n\n")
        if not separator:
            raise FlowError(f"missing HTTP headers for {endpoint}")
        release = json.loads(body)
        if not isinstance(release, dict):
            raise FlowError(f"invalid release response for {endpoint}")
        return release

    def release_by_id(self, release_id: int) -> dict[str, Any]:
        # A new draft can take a few seconds to become readable (#486).
        for poll in range(DRAFT_READ_POLLS):
            release = self.read_release(f"releases/{release_id}")
            if release is not None:
                returned_id = positive_id(release.get("id"), "GitHub release")
                if returned_id != release_id or release.get("tag_name") != self.tag:
                    raise FlowError(f"draft verification failed: release ID {release_id} returned ID "
                                    f"{returned_id} and tag {release.get('tag_name')!r}; expected {self.tag}")
                return release
            if poll + 1 < DRAFT_READ_POLLS:
                self.sleep(DRAFT_READ_SECONDS)
        raise FlowError(f"draft verification failed: release ID {release_id} for {self.tag} is not readable")

    def release(self, release_id: int | None = None) -> dict[str, Any] | None:
        pages = self.api("releases", "--paginate", "--slurp")
        matches = [row for page in pages for row in page if row["tag_name"] == self.tag]
        tagged = self.read_release(f"releases/tags/{self.tag}")
        if tagged is not None:
            if tagged.get("tag_name") != self.tag:
                raise FlowError(f"GitHub tag lookup for {self.tag} returned {tagged.get('tag_name')!r}")
            matches.append(tagged)
        ids = {positive_id(row["id"], "GitHub release") for row in matches}

        # Older state files have no ID, and the REST list can omit drafts (#556).
        owner, name = self.repo.split("/")
        graph = json.loads(self.checked(self.api_request(
            "graphql", "--paginate", "--slurp", "-f", f"query={RELEASES_QUERY}",
            "-f", f"owner={owner}", "-f", f"name={name}")))
        ids.update(positive_id(row["databaseId"], "GitHub release") for page in graph
                   for row in page["data"]["repository"]["releases"]["nodes"] if row["tagName"] == self.tag)
        if release_id is not None:
            ids.add(release_id)
        if len(ids) > 1:
            raise FlowError(f"multiple GitHub releases match {self.tag}: {', '.join(map(str, sorted(ids)))}")
        recorded = self.release_by_id(release_id) if release_id is not None else None
        if published := next((row for row in matches if row.get("draft") is False), None):
            return published
        if recorded is not None:
            return recorded
        return self.release_by_id(next(iter(ids))) if ids else None

    def check_remote_tag(self) -> None:
        if self.git("ls-remote", "--tags", "origin", f"refs/tags/{self.tag}"):
            raise FlowError(f"remote tag {self.tag} already exists on origin")

    def check_existing(self, resume: bool, release_id: int | None, *, create_sent: bool) -> dict[str, Any] | None:
        if self.git("tag", "--list", self.tag):
            target = self.git("rev-parse", "--verify", f"refs/tags/{self.tag}^{{commit}}")
            if target != self.head:
                raise FlowError(f"tag {self.tag} resolves to {target}; expected HEAD {self.head}")
            raise FlowError(f"tag {self.tag} already exists")
        self.check_remote_tag()
        draft = self.release(release_id)
        if draft is not None:
            if draft.get("draft") is True and draft.get("target_commitish") != self.head:
                stale_id = positive_id(draft.get("id"), "stale draft")
                raise StaleRelease(
                    f"draft {self.tag} target {draft.get('target_commitish')!r} differs from HEAD {self.head}; "
                    f"verify and remove stale GitHub draft ID {stale_id}, then run without --resume"
                )
            if not resume or draft.get("draft") is not True:
                raise FlowError(f"release {self.tag} already exists")
        elif create_sent:
            raise FlowError(f"draft creation may have reached GitHub; check the GitHub releases page for {self.tag} "
                            f"(https://github.com/{self.repo}/releases). If no release exists, set \"create_sent\" "
                            f"to false in {self.state_path} and resume")
        return draft

    def checkout(self) -> None:
        self.fetch_main()
        self.head = self.git("rev-parse", "HEAD")
        if not release_receipt.is_commit_sha(self.head):
            raise FlowError(f"expected a full HEAD SHA, got {self.head!r}")
        self.check_checkout()
        if (actual := source_version(self.root)) != self.version:
            raise FlowError(f"peerhub/_version.py is {actual}. Expected {self.version}. "
                            "Include the version bump, STATUS heading, changelog and NOW.md Updated/Released fields "
                            "in the last feature PR for the release.")
        self.notes()
        remote = self.git("remote", "get-url", "origin")
        match = re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
                             r"([\w.-]+/[\w.-]+?)(?:\.git)?/?", remote)
        if not match:
            raise FlowError("origin must point to a GitHub repository")
        self.repo = match[1]

    def preflight(self, resume: bool, *, frozen: bool = False) -> dict[str, Any] | None:
        self.checkout()
        if not frozen:
            self.check_main()
        release_id = None
        create_sent = False
        if self.state_path.is_file():
            stored = json.loads(self.state_path.read_text(encoding="utf-8"))
            value = stored.get("release_id")
            if stored.get("head") != self.head:
                draft_id = f" (recorded ID {value})" if type(value) is int and value > 0 else ""
                raise StaleRelease(
                    f"state HEAD {stored.get('head')} differs from checkout HEAD {self.head}; "
                    f"verify and remove any stale {self.tag} draft by ID{draft_id}, archive {self.state_path}, "
                    "then run without --resume"
                )
            if value is not None:
                release_id = positive_id(value, "state release")
            create_sent = stored.get("create_sent", False)
        return self.check_existing(resume, release_id, create_sent=create_sent)

    def intake(self) -> dict[str, Any]:
        if self.intake_path.is_file():
            record = json.loads(self.intake_path.read_bytes())
            actual = self.git("rev-parse", "--verify", f"refs/tags/{record['base_tag']}^{{commit}}")
            if actual != record["base"]:
                raise FlowError("pinned classification tag moved")
            return record
        pages = self.api("releases", "--paginate", "--slurp")
        history = [
            release_classify.ReleaseRecord(
                row["tag_name"], self.git("rev-parse", "--verify", f"refs/tags/{row['tag_name']}^{{commit}}"),
                row["published_at"],
            )
            for page in pages for row in page if row.get("draft") is False and row.get("published_at")
        ]
        base = release_classify.classification_base(history, tag=self.tag)
        record = {"base_tag": base.tag, "base": base.sha, "classified_at": time.time()}
        self.write_atomic(self.intake_path, release_receipt.canonical_json(record))
        return record

    def classify_head(self, labels: list[str], promotion: str | None) -> dict[str, Any]:
        intake = self.intake()
        diff = release_classify.read_diff(self.root, intake["base"], self.head)
        health = self.main_pushes(self.main_sha())
        conclusion = health[0].get("conclusion") if health else None
        main_health = "green" if conclusion == "success" else ("red" if conclusion else "unknown")
        classification = release_classify.classify(diff, labels, main_health=main_health, promotion_approval=promotion)
        if classification.tier == 0:
            raise FlowError("Tier 0 changes integrate without a package release")
        if intake["base_tag"] == release_ci.BOOTSTRAP_BASE_TAG and self.version == release_ci.BOOTSTRAP_VERSION:
            tier = 3
        else:
            tier = classification.tier
        inputs = release_receipt.classification_inputs(
            intake["base"], self.head, release_receipt.diff_digest(diff), labels,
        )
        return {**intake, "classification": inputs, "tier": tier, "scope": asdict(classification)}

    def pr(self, number: int) -> dict[str, Any]:
        pr = self.api(f"pulls/{number}")
        if (pr.get("number") != number or pr["base"]["ref"] != BRANCH
                or any(pr[side]["repo"]["full_name"].casefold() != self.repo.casefold() for side in ("head", "base"))):
            raise FlowError("release PR must target main within the release repository")
        return pr

    def merged_pr(self) -> int:
        release_ci.require_on_main(self.root, self.head)
        pages = self.api(f"commits/{self.head}/pulls", "--paginate", "--slurp")
        numbers = {positive_id(pr.get("number"), "release PR") for page in pages for pr in page
                   if pr.get("merge_commit_sha") == self.head and pr["base"]["ref"] == BRANCH}
        if len(numbers) != 1:
            raise FlowError(f"expected one PR merged as {self.head}; specify its number with prepare --pr")
        return numbers.pop()

    def check_pr(self, pr: dict[str, Any], *, merged: bool, require_ci: bool = True) -> dict[str, Any] | None:
        if merged:
            if pr.get("merged") is not True or pr.get("merge_commit_sha") != self.head:
                raise FlowError("prepare must identify the PR that produced this merged head")
        else:
            if pr.get("state") != "open" or pr["head"]["sha"] != self.head:
                raise FlowError("release PR changed or closed")
        if not require_ci:
            return None
        tested = pr["head"]["sha"]
        endpoint = f"{candidate_runs_endpoint(tested)}&event=pull_request"
        pages = self.api(endpoint, "--paginate", "--slurp")
        candidates = [run for page in pages for run in page["workflow_runs"]
                      if run.get("event") == "pull_request" and run.get("head_sha") == tested
                      and run.get("path", "").partition("@")[0] == f".github/workflows/{WORKFLOW}"
                      and all((run.get(key) or {}).get("full_name", "").casefold() == self.repo.casefold()
                              for key in ("repository", "head_repository"))]

        binding = None
        if merged and any(not run.get("pull_requests") for run in candidates):
            record = self.read_variable(release_receipt.PREPARED_NAME).get(tested)
            if isinstance(record, dict):
                binding = record.get("pr_ci")

        def of_this_pr(run: dict[str, Any]) -> bool:
            pulls = run.get("pull_requests") or []
            if pulls:
                return any(pull["number"] == pr["number"] for pull in pulls)
            # GitHub can clear this association after merge. Use the proof recorded while open.
            return binding == {"pr": pr["number"], "head": tested,
                               "run_id": run.get("id"), "attempt": run.get("run_attempt")}

        runs = sorted(filter(of_this_pr, candidates), key=lambda run: run["id"], reverse=True)
        if merged and not runs:
            raise FlowError("release PR is missing a bound CI attempt; run prepare while the PR is open")
        if not runs or runs[0]["status"] != "completed" or runs[0]["conclusion"] != "success":
            raise FlowError("release PR is missing a green CI attempt")
        run = runs[0]
        run_id = positive_id(run.get("id"), "release PR CI run")
        attempt = positive_id(run.get("run_attempt"), "release PR CI attempt")
        pages = self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "--paginate", "--slurp")
        checks = [job for page in pages for job in page["jobs"] if job.get("name") == "ci-pass"]
        if len(checks) != 1:
            raise FlowError("release PR is missing green ci-pass")
        check = checks[0]
        if (check.get("run_id") != run_id or check.get("run_attempt", attempt) != attempt
                or check.get("head_sha") != tested or check.get("status") != "completed"
                or check.get("conclusion") != "success"):
            raise FlowError("release PR ci-pass is not green for its CI run and attempt")
        latest = self.api(f"actions/runs/{run_id}")
        fields = ("id", "head_sha", "event", "run_attempt", "status", "conclusion")
        if any(latest.get(field) != run[field] for field in fields):
            raise FlowError("release PR CI attempt changed while verifying ci-pass")
        if merged:
            return None
        return {"pr": pr["number"], "head": tested, "run_id": run_id, "attempt": attempt}

    def preparation_ci(self, *, recorded: dict[str, Any] | None = None) -> dict[str, Any]:
        if recorded is None:
            pages = self.api(candidate_runs_endpoint(self.head), "--paginate", "--slurp")
            candidates = sorted(
                (row for page in pages for row in page["workflow_runs"]
                 if is_candidate_run(row, self.repo, self.head, version=self.version)
                 and row.get("status") == "completed" and row.get("conclusion") == "success"),
                key=lambda row: row["id"], reverse=True,
            )
        else:
            if recorded.get("head") != self.head:
                raise FlowError("preparation CI head differs from the checked-out head")
            candidates = [{"id": recorded.get("run_id"), "run_attempt": recorded.get("attempt")}]
        for candidate in candidates:
            run_id = positive_id(candidate["id"], "preparation CI run")
            attempt = positive_id(candidate["run_attempt"], "preparation CI attempt")
            row = self.ci_run(run_id, branch=None)
            green = (attempt, "completed", "success")
            if (row["run_attempt"], row["status"], row["conclusion"]) == green:
                jobs = self.jobs(run_id, attempt)
                # Full ordinary pushes use the same shard union check under the windows-merge name.
                if all(jobs.get(name) == "success" or (
                    name.startswith("candidate-merge (")
                    and jobs.get(name.replace("candidate-merge", "windows-merge", 1)) == "success"
                ) for name in self.required_jobs()):
                    row = self.ci_run(run_id, branch=None)
                    if (row["run_attempt"], row["status"], row["conclusion"]) == green:
                        return {"head": self.head, "run_id": run_id, "attempt": attempt}
            if recorded is not None and row["run_attempt"] != attempt:
                raise StalePreparationCI(f"preparation CI run {run_id} changed from attempt {attempt} to {row['run_attempt']}")
        raise FlowError(f"need green full-suite and pyright CI on {self.head} "
                        "or head-bound local results supplied to prepare --evidence")

    def prepare(self, proof: dict[str, Any] | None = None, number: int | None = None, *,
                g3_only: bool = False, g3_opt_in: bool = False) -> dict[str, Any]:
        self.checkout()
        changelog = (self.root / "CHANGELOG.md").read_text(encoding="utf-8")
        try:
            unreleased = release_notes(changelog, "Unreleased")
        except ValueError:
            unreleased = ""
        if re.search(r"^[ \t]*(?:[-*+]|[0-9]+[.)])[ \t]+\S", unreleased, re.MULTILINE):
            raise FlowError(f"move Unreleased changelog entries into the {self.version} section before preparation")
        inferred = number is None
        if inferred:
            number = self.merged_pr()
        pr = self.pr(positive_id(number, "release PR"))
        merged = inferred or (pr.get("merged") is True and pr.get("merge_commit_sha") == self.head)
        if merged and not inferred:
            release_ci.require_on_main(self.root, self.head)
        if merged and self.freeze_path.is_file():
            freeze = json.loads(self.freeze_path.read_bytes())
            if freeze.get("head") != self.head and freeze.get("path") != "post_merge":
                self.invalidate_freeze(freeze, self.main_sha(), "UI merge")
        proof = {"head": self.head} if proof is None else dict(proof)
        proof.pop("ci", None)  # CI evidence comes from GitHub.
        if proof.get("head") != self.head:
            raise FlowError("preparation head differs from the checked-out head")
        if g3_opt_in:
            proof["g3_opt_in"] = True
        labels = [row["name"] for row in pr["labels"]]
        record = self.classify_head(labels, proof.get("promotion_approval"))
        if not all(passed_local_check(proof, self.head, name) for name in preparation_checks(record["tier"])):
            proof["ci"] = self.preparation_ci()
        # Post-merge preparation can verify the merged SHA even when GitHub clears the PR run association.
        pr_ci = self.check_pr(pr, merged=merged, require_ci=not (g3_only or merged and "ci" in proof))
        self.check_checkout()
        output = self.checked(self.run([sys.executable, "-m", "tools.cli_snapshot", "--check"], cwd=self.root))
        self.check_checkout()
        proof = {**proof, "checks": {**proof.get("checks", {}), "cli-snapshot": {
            "head": self.head, "outcome": "passed", "sha256": sha256(output),
        }}}
        verify_preparation(proof, self.head, tier=record["tier"], g3=g3_only, ci_verified="ci" in proof)
        record.update(version=self.version, head=self.head, integration_base=self.first_parent(),
                      pr=number, proof=proof, path="post_merge" if merged else "pre_merge",
                      prepared_at=datetime.now(timezone.utc).isoformat(), g3_only=g3_only)
        if pr_ci is not None:
            record["pr_ci"] = pr_ci
        self.update_prepared(self.head, record)
        return record

    def first_parent(self) -> str:
        parents = self.git("rev-list", "--parents", "-n", "1", self.head).split()
        if len(parents) != 2 or parents[0] != self.head or not release_receipt.is_commit_sha(parents[1]):
            raise FlowError("release head must have one parent")
        return parents[1]

    def prepared(self, *, allow_g3_only: bool = False, auto_g3: bool | None = None) -> dict[str, Any]:
        record = self.read_variable(release_receipt.PREPARED_NAME).get(self.head)
        if record is None and auto_g3 is not None:
            self.check_main()
            return self.prepare(g3_opt_in=auto_g3)
        if not record or record.get("head") != self.head or record.get("version") != self.version:
            raise FlowError(f"missing valid preparation for head {self.head}")
        preliminary = record.get("g3_only") is True
        if preliminary and not allow_g3_only:
            raise FlowError("finish PR CI, then rerun prepare for this head")
        proof = record["proof"]
        ci = proof.get("ci")
        if ci is not None:
            try:
                self.preparation_ci(recorded=ci)
            except StalePreparationCI as exc:
                if auto_g3 is not None:
                    return self.prepare(proof, record["pr"], g3_only=preliminary, g3_opt_in=auto_g3)
                raise StalePreparationCI(
                    f"{exc}\nNext: python -m tools.release_flow prepare --version {self.version} --pr {record['pr']}"
                ) from exc
        verify_preparation(proof, self.head, tier=record["tier"], g3=preliminary, ci_verified=ci is not None)
        pr = self.pr(record["pr"])
        if record["path"] == "post_merge":
            self.check_pr(pr, merged=True, require_ci=not preliminary and ci is None)
        elif pr.get("state") == "open":
            self.check_pr(pr, merged=False, require_ci=not preliminary)
        elif pr["head"]["sha"] != self.head or pr.get("merged") is not True:
            raise FlowError("prepared fast-forward PR changed or closed")
        inputs = record["classification"]
        diff = release_classify.read_diff(self.root, record["base"], self.head)
        labels = [row["name"] for row in pr["labels"]]
        actual = release_receipt.classification_inputs(record["base"], self.head, release_receipt.diff_digest(diff), labels)
        if inputs != actual or self.first_parent() != record["integration_base"]:
            raise FlowError("prepared classification or integration base changed")
        return record

    def freeze(self) -> dict[str, Any]:
        self.checkout()
        old = json.loads(self.freeze_path.read_bytes()) if self.freeze_path.is_file() else {}
        parent = self.first_parent()
        if old.get("path") == "post_merge":
            raise FlowError("fast-forward stopped for this cut; use the ordinary squash PR")
        if old.get("head") and (old["head"] != self.head or old["integration_base"] != self.main_sha()):
            old = self.invalidate_freeze(old, self.main_sha(), "head or base changed")
            if old["path"] == "post_merge":
                raise FlowError("two base moves recorded; use the ordinary squash PR")
        if (parent != self.main_sha() or not version_changed(parent, self.head, repo=self.root)
                or not release_ci.protected_equal(self.root, parent, self.head)):
            raise FlowError("fast-forward eligibility could not be established; use the ordinary squash PR")
        self.intake()
        record = {"head": self.head, "integration_base": parent, "version": self.version,
                  "written_at": old.get("written_at") or datetime.now(timezone.utc).isoformat()}
        number = old.get("number", 1)
        branch = f"rel/{self.version}-ff{number}"
        result = dict(record, branch=branch, path="pre_merge", number=number, base_moves=old.get("base_moves", []))
        result.update({key: old[key] for key in ("pr", "candidate_run") if key in old})
        self.write_atomic(self.freeze_path, release_receipt.canonical_json(result))
        with self.prepared_lock():
            existing = self.read_variable(FREEZE_NAME)
            if existing and any(existing.get(key) != record[key] for key in ("head", "integration_base", "version")):
                raise FlowError("another release freeze is active")
            self.write_variable(FREEZE_NAME, record)
            if self.read_variable(FREEZE_NAME) != record:
                raise FlowError("release freeze did not read back as written")
        self.git("push", "origin", f"{self.head}:refs/heads/{branch}")
        pulls = self.api(f"pulls?state=open&base={BRANCH}&head={quote(self.repo.split('/')[0] + ':' + branch)}")
        if len(pulls) > 1:
            raise FlowError("multiple open PRs match the release freeze")
        if not pulls:
            pulls = [self.api("pulls", "--method", "POST", "-f", f"head={branch}", "-f", f"base={BRANCH}",
                              "-f", f"title=Release {self.tag}")]
        result["pr"] = positive_id(pulls[0]["number"], "release PR")
        self.write_atomic(self.freeze_path, release_receipt.canonical_json(result))
        return result

    def invalidate_freeze(self, freeze: dict[str, Any], new_base: str, reason: str) -> dict[str, Any]:
        self.clear_freeze(freeze)
        run_ids = {freeze["candidate_run"]} if freeze.get("candidate_run") else set()
        if freeze.get("pr_run"):
            run_ids.add(freeze["pr_run"])
        if freeze.get("head"):
            pages = self.api(candidate_runs_endpoint(freeze["head"]), "--paginate", "--slurp")
            for page in pages:
                for row in page["workflow_runs"]:
                    if (row.get("status") != "completed" and row.get("head_branch") == freeze.get("branch")
                            and row.get("head_sha") == freeze["head"] and row.get("event") in (DISPATCH, "pull_request")
                            and (row.get("head_repository") or {}).get("full_name", "").casefold() == self.repo.casefold()):
                        run_ids.add(row["id"])
        for run_id in sorted(run_ids):
            if not freeze.get("head") or self.api(f"actions/runs/{run_id}")["status"] != "completed":
                self.checked(self.gh("run", "cancel", str(run_id)))
        if freeze.get("pr") and reason != "UI merge":
            self.checked(self.gh("pr", "close", str(freeze["pr"])))
        moves = list(freeze.get("base_moves", []))
        if new_base != freeze["integration_base"] and reason != "UI merge":
            moves.append({"old": freeze["integration_base"], "new": new_base, "reason": reason})
        number = freeze["number"] + 1
        replacement = {"number": number, "integration_base": new_base, "base_moves": moves,
                       "path": "post_merge" if len(moves) >= 2 or reason == "UI merge" else "pre_merge",
                       "branch": f"rel/{self.version}-ff{number}"}
        self.write_atomic(self.freeze_path, release_receipt.canonical_json(replacement))
        return replacement

    def clear_freeze(self, freeze: dict[str, Any]) -> None:
        with self.prepared_lock():
            current = self.read_variable(FREEZE_NAME)
            if current and current.get("head") == freeze.get("head"):
                self.write_variable(FREEZE_NAME, {})
                if self.read_variable(FREEZE_NAME):
                    raise FlowError("freeze clear did not read back")

    def notes(self) -> str:
        return release_notes((self.root / "CHANGELOG.md").read_text(encoding="utf-8"), self.version)

    @contextmanager
    def lock(self) -> Generator[None, None, None]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        # Serialize inspection and replacement so two contenders cannot both reclaim a stale PID.
        guard = FileLock(str(self.lock_path) + ".guard")
        with guard:
            while True:
                try:
                    lock = self.lock_path.open("x", encoding="ascii")  # compatible with existing exclusive-create writers
                except FileExistsError:
                    try:
                        fields = self.lock_path.read_text(encoding="ascii", errors="replace").split()
                    except FileNotFoundError:  # previous owner completed while we inspected
                        continue
                    owners = [owner for owner in fields if owner.isascii() and owner.isdecimal()
                              and len(owner) <= 10 and 0 < int(owner) < 2**32]
                    for owner in owners:
                        if psutil.pid_exists(int(owner)):
                            raise FlowError(f"release lock already exists at {self.lock_path} (PID {owner} is running)")
                    # Take over only a lock that names one dead release PID and no live gate: a recorded gate PID, an
                    # unreadable lock or a running live gate can leave descendants spending provider quota.
                    if len(owners) != 1 or len(fields) != 1 or _live_gate_running():
                        raise FlowError(f"release lock at {self.lock_path} names {' '.join(fields) or 'no PID'}; "
                                        "a live gate or its descendants may still run. Confirm that no tools.live_gate "
                                        "or provider process from that release is running, then delete the lock and retry.")
                    print(f"Taking over stale release lock at {self.lock_path} (previous PID: {owners[0]}).",
                          file=sys.stderr)
                    self.lock_path.unlink()
                    continue
                with lock:
                    lock.write(f"{os.getpid()}\n")
                break
        try:
            yield
        finally:
            if not self.keep_lock:
                with guard:
                    self.lock_path.unlink(missing_ok=True)

    def _record_gate_owner(self, gate_pid: int) -> None:
        # A live gate may outlive its release process. Replace the PID record atomically.
        with NamedTemporaryFile(dir=self.lock_path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(f"{os.getpid()}\n{gate_pid}\n".encode("ascii"))
        try:
            with FileLock(str(self.lock_path) + ".guard"):
                tmp.replace(self.lock_path)
        finally:
            tmp.unlink(missing_ok=True)

    def save_state(self, state: State) -> None:
        data = asdict(state)
        if not self.sharded():
            for name in ("candidate_branch", "candidate_path", "report_sha256",
                         "staged_asset_id", "dry_run_id", "flip_sent", "timings"):
                data.pop(name)
        self.write_atomic(self.state_path, release_receipt.canonical_json(data))

    def sharded(self) -> bool:
        return self._sharded

    def required_jobs(self) -> set[str]:
        if not self.sharded():
            return REQUIRED_JOBS
        return release_ci.required_jobs(self.root / release_ci.SHARD_PLAN_REL)

    def ci_run(self, run_id: int, *, event: str | None = None, branch: str | None = BRANCH) -> dict[str, Any]:
        row = self.api(f"actions/runs/{run_id}")
        if row["head_sha"] != self.head:
            raise FlowError(f"CI run {run_id} head SHA {row['head_sha']} differs from HEAD {self.head}")
        if event is not None and row["event"] != event:
            raise FlowError(f"CI run {run_id} event {row['event']!r}; expected {event}")
        if (row["id"] != run_id or (branch is not None and row["head_branch"] != branch)
                or row["path"].partition("@")[0] != f".github/workflows/{WORKFLOW}"
                or not is_candidate_run(row, self.repo, self.head, version=self.version)):
            raise FlowError(f"CI run {run_id} identity mismatch for {self.repo} {WORKFLOW} on {branch or row['head_branch']}")
        return row

    def dispatch_workflow(self, workflow: str, ref: str, *inputs: str) -> int:
        flags = [part for value in inputs for part in ("-f", value)]
        output = self.checked(self.gh("workflow", "run", workflow, "--ref", ref, *flags))
        lines = output.decode("utf-8", errors="replace").replace("\r", "")
        urls = re.findall(rf"^https://github\.com/{re.escape(self.repo)}/actions/runs/([1-9][0-9]*)[ \t]*$",
                          lines.strip(), re.IGNORECASE | re.MULTILINE)
        if len(urls) != 1:
            raise FlowError(f"gh workflow run did not return a single CI run URL for {self.repo}. "
                            "Check whether it dispatched and use a GitHub CLI that prints the run URL.")
        return int(urls[0])

    def dispatch(self) -> int:
        self.fetch_main()
        self.check_main()
        run_id = self.dispatch_workflow(WORKFLOW, BRANCH, "full_matrix=true")
        try:
            self.fetch_main()
            self.check_main()
            self.ci_run(run_id, event=DISPATCH)
        except FlowError as exc:
            raise FlowError(f"{exc}; dispatch run {run_id} needs a re-cut") from exc
        return run_id

    def main_pushes(self, head: str | None = None) -> list[dict[str, Any]]:
        sha = head or self.head
        pages = self.api(candidate_runs_endpoint(sha), "--paginate", "--slurp")
        return sorted((row for page in pages for row in page["workflow_runs"]
                       if row.get("event") == "push" and is_candidate_run(row, self.repo, sha)),
                      key=lambda row: row["id"], reverse=True)

    def adopt_reuse(self, run: dict[str, Any], jobs: dict[str, str], job_attempts: dict[str, int]) -> State:
        push_id = positive_id(run.get("id"), "main reuse push")
        attempt = positive_id(run.get("run_attempt"), "main reuse push attempt")
        if (run["conclusion"] != "success"
                or any(jobs.get(name) != "success" or job_attempts.get(name) != attempt
                       for name in ("candidate-reuse", "ci-pass"))):
            raise FlowError("main candidate reuse failed")
        base = self.first_parent()
        try:
            record = release_ci.fetch_push_record(self.repo, push_id, attempt, commit=self.head)
            release_ci.verify_push_record(record, repo=self.repo, commit=self.head,
                                          expected_before=base, run_id=push_id, attempt=attempt)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise FlowError(f"main candidate reuse push record is invalid: {exc}") from exc
        assert record is not None  # verify_push_record rejects missing records
        source_id = positive_id(record.get("reuse_run_id"), "candidate reuse source run")
        source_attempt = positive_id(record.get("reuse_run_attempt"), "candidate reuse source attempt")
        if source_id == push_id:
            raise FlowError("reuse selected the push as its own source")
        row = self.ci_run(source_id, event=DISPATCH, branch=None)
        if (row["run_attempt"] != source_attempt or row["status"] != "completed"
                or row["conclusion"] != "success"):
            raise FlowError("candidate reuse source attempt is no longer current and green")
        source: release_ci.CandidateRef = {"head": self.head, "run_id": source_id, "attempt": source_attempt,
                                          "path": "pre_merge", "reports": {}}
        release_ci.verify_frozen_candidate(self.root, source, integration_base=base)
        return State(self.head, source_id, initial_ci_attempt=source_attempt,
                     candidate_branch=row["head_branch"], candidate_path="pre_merge")

    def wait_for_push_route(self, run_id: int, run: dict[str, Any]) -> dict[str, Any]:
        attempt = positive_id(run.get("run_attempt"), "main push attempt")
        next_progress = self.clock()
        deadline = next_progress + PUSH_ROUTE_WAIT_SECONDS
        while run["status"] in ACTIVE_CI_STATUSES:
            now = self.clock()
            if now >= deadline:
                raise FlowError(f"timed out after {PUSH_ROUTE_WAIT_SECONDS // 60} minutes waiting for "
                                f"main push CI run {run_id} attempt {attempt} ({run['status']})")
            if now >= next_progress:
                print(f"Waiting for main push CI run {run_id} attempt {attempt} ({run['status']}).", flush=True)
                next_progress = now + PUSH_ROUTE_PROGRESS_SECONDS
            self.sleep(min(PUSH_ROUTE_POLL_SECONDS, deadline - now))
            run = self.ci_run(run_id, event="push")
            if run.get("run_attempt") != attempt:
                raise FlowError(f"main push CI run {run_id} changed attempt while waiting for CI selection")
        if run["status"] != "completed":
            raise FlowError(f"main push CI run {run_id} has unknown status {run['status']!r}")
        if run["conclusion"] != "success":
            raise FlowError(f"main push CI run {run_id} attempt {attempt} concluded {run['conclusion']}")
        return run

    def select_ci(self, explicit_run: int | None) -> State:
        if explicit_run is not None:
            return State(self.head, explicit_run, initial_ci_attempt=self.ci_run(explicit_run)["run_attempt"])
        changed = version_changed(f"{self.head}^", self.head, repo=self.root)
        if not changed and not self.sharded():
            return State(self.head, self.dispatch())
        for poll in range(PUSH_DISCOVERY_POLLS):
            pushes = self.main_pushes()
            for row in pushes:
                run_id = row["id"]
                run = self.ci_run(run_id, event="push")
                if not changed and self.sharded():
                    # An unchanged-version push can still be running the reuse verifier.
                    run = self.wait_for_push_route(run_id, run)
                attempt = run["run_attempt"]
                if run["status"] == "completed":
                    job_attempts: dict[str, int] = {}
                    jobs = self.jobs(run_id, attempt, attempts=job_attempts)
                    if jobs.get("candidate-reuse") not in (None, "skipped"):
                        return self.adopt_reuse(run, jobs, job_attempts)
                    if not changed or not any(
                        jobs.get(name) not in (None, "skipped") for name in self.required_jobs() - {"ci-pass"}
                    ):
                        # Only version-changing pushes run the candidate route.
                        continue
                return State(self.head, run_id, initial_ci_attempt=attempt)
            if pushes:
                break
            if poll + 1 < PUSH_DISCOVERY_POLLS:
                self.sleep(POLL_SECONDS)
        if changed and self.sharded():
            raise FlowError("no exact-SHA main candidate push was found")
        run_id = self.dispatch()
        attempt = self.ci_run(run_id)["run_attempt"] if self.sharded() else 1
        return State(self.head, run_id, initial_ci_attempt=attempt)

    def jobs(self, run_id: int, attempt: int, *, attempts: dict[str, int] | None = None) -> dict[str, str]:
        latest: dict[str, str] = {}
        # A failed-only rerun keeps successful jobs from previous attempts.
        for number in range(attempt, 0, -1):
            pages = self.api(f"actions/runs/{run_id}/attempts/{number}/jobs", "--paginate", "--slurp")
            seen: set[str] = set()
            for page in pages:
                for job in page["jobs"]:
                    name = job.get("name")
                    conclusion = job.get("conclusion")
                    if (not isinstance(name, str) or not isinstance(conclusion, str) or not conclusion
                            or name in seen or job.get("run_id") != run_id or job.get("head_sha") != self.head
                            or job.get("status") != "completed"):
                        raise FlowError(f"ambiguous result for CI job {name!r} in run {run_id} attempt {number}")
                    seen.add(name)
                    latest.setdefault(name, conclusion)
                    if attempts is not None:
                        attempts.setdefault(name, int(job.get("run_attempt") or number))
            if self.required_jobs() <= latest.keys():
                break
        return latest

    def wait_for_ci(self, state: State, check_live: Callable[[], None] | None = None) -> int:
        waiting_for_retry = 0
        while True:
            if check_live is not None:
                check_live()
            run_id = state.ci_run_id
            row = self.state_ci_run(state)
            attempt = row["run_attempt"]
            if type(attempt) is not int or attempt < 1:
                raise FlowError(f"CI run {run_id} has invalid attempt {attempt!r}")
            expected = state.initial_ci_attempt + int(state.retry_requested)
            if attempt != expected and not (state.retry_requested and attempt == state.initial_ci_attempt):
                raise FlowError(f"CI run {run_id} attempt {attempt} not started by this flow")
            if state.retry_requested and attempt == state.initial_ci_attempt:
                # The API can still show the earlier attempt just after accepting the rerun.
                waiting_for_retry += 1
                if waiting_for_retry > RETRY_POLLS:
                    raise FlowError(f"CI run {run_id} never started the requested retry")
            elif row["status"] == "completed":
                job_attempts: dict[str, int] = {}
                jobs = self.jobs(run_id, attempt, attempts=job_attempts)
                if row["event"] == "push" and jobs.get("candidate-reuse") not in (None, "skipped"):
                    source = self.adopt_reuse(row, jobs, job_attempts)
                    state.ci_run_id = source.ci_run_id
                    state.initial_ci_attempt = source.initial_ci_attempt
                    state.candidate_branch = source.candidate_branch
                    state.candidate_path = source.candidate_path
                    state.retry_requested = False
                    self.save_state(state)
                    continue
                required = self.required_jobs()
                missing = required - jobs.keys()
                green = not missing and all(jobs[name] == "success" for name in required)
                if self.sharded():
                    self.record_ci_timing(state, row, attempt)
                if row["conclusion"] == "success" and green:
                    reports = self.verify_ci_reports(run_id, attempts=job_attempts)
                    if self.sharded():
                        state.report_sha256 = reports
                        self.save_state(state)
                    print(f"CI run {run_id} is green on {self.head}.", flush=True)
                    return attempt
                problems = [f"{name}={conclusion}" for name, conclusion in sorted(jobs.items())
                            if conclusion != "success"]
                problems.extend(f"{name}=missing" for name in sorted(missing))
                detail = ", ".join(problems) or "all reported jobs succeeded"
                if (row["conclusion"] not in {"failure", "cancelled"} or state.retry_requested
                        or missing or not retry_is_safe(jobs, required=required)):
                    raise FlowError(f"CI run {run_id} attempt {attempt} concluded {row['conclusion']}: {detail}")
                latest = self.state_ci_run(state)
                if latest["run_attempt"] != attempt or latest["status"] != "completed":
                    raise FlowError(f"CI run {run_id} changed before retry: attempt {latest['run_attempt']}, "
                                    f"status {latest['status']}")
                print(f"WARNING: rerunning failed jobs ONCE for CI run {run_id}: {detail}", flush=True)
                self.checked(self.gh("run", "rerun", str(run_id), "--failed"))
                state.retry_requested = True
                self.save_state(state)
            elif row["status"] not in ACTIVE_CI_STATUSES:
                raise FlowError(f"CI run {run_id} has unknown status {row['status']!r}")
            self.sleep(POLL_SECONDS)

    def state_ci_run(self, state: State) -> dict[str, Any]:
        return self.ci_run(state.ci_run_id, branch=state.candidate_branch)

    def record_ci_timing(self, state: State, row: dict[str, Any], attempt: int) -> None:
        if any(event["stage"] == "candidate" and event["attempt"] == attempt for event in state.timings):
            return
        details = self.api(f"actions/runs/{state.ci_run_id}/attempts/{attempt}")
        times = {name: datetime.fromisoformat(details[key]).timestamp() for name, key in
                 (("queued", "created_at"), ("started", "run_started_at"), ("finished", "updated_at"))}
        state.timings.append(dict(times, stage="candidate", attempt=attempt, outcome=row["conclusion"],
                                  run_id=state.ci_run_id, head=self.head))
        self.save_state(state)

    def verify_ci_reports(self, run_id: int, *, attempts: dict[str, int] | None = None) -> dict[str, str]:
        parent = self.state_path.parent.resolve()
        directory = parent / f"candidate-ci-{run_id}-{uuid4().hex}"
        directory.mkdir(mode=0o750)
        try:
            self.checked(self.gh("run", "download", str(run_id), "--pattern", REPORT_PATTERN, "--dir", str(directory)))
            errors = candidate_ci_errors(directory, self.head, self.root / RELEASE_POLICY_REL, repo_root=self.root)
            if errors:
                raise FlowError(f"CI run {run_id} has invalid candidate evidence:\n" + "\n".join(errors))
            reports = release_ci.matrix_junit_paths(directory)
            if self.sharded():
                self.check_report_provenance(reports, run_id, attempts or {})
            return {path.name: file_digest(path) for path in reports}
        finally:
            if directory.resolve() == directory:
                rmtree(directory)

    def check_report_provenance(self, reports: list[Path], run_id: int, attempts: dict[str, int]) -> None:
        for path in reports:
            cell = path.stem.removeprefix("g2-rc-matrix-")
            os_name, _, version = cell.rpartition("-py")
            attempt = attempts.get(f"candidate-merge ({os_name}, {version})")
            root = parse(path).getroot()
            suites = list(root.iter("testsuite"))
            expected = {"shard.commit": self.head, "shard.run_id": str(run_id),
                        "shard.attempt": str(attempt), "shard.cell": cell}
            if attempt is None or not suites:
                raise FlowError(f"{path.name} is missing an effective candidate merge")
            for suite in suites:
                props = {prop.get("name"): prop.get("value") for prop in suite.findall("properties/property")}
                if any(props.get(key) != value for key, value in expected.items()):
                    raise FlowError(f"{path.name} report differs from its effective run, attempt or cell")
            try:
                verify_required_cases(root, self.root / release_ci.REQUIRED_CASES_REL)
            except ValueError as exc:
                raise FlowError(f"{path.name}: {exc}") from exc

    def digest(self, name: str) -> str:
        path = self.evidence_dir / name
        if not path.is_file():
            raise FlowError(f"evidence file missing: {name}")
        return file_digest(path)

    def start_live(self, resume: bool) -> LiveProcess:
        self.check_checkout()
        if self.sharded():
            record = self.prepared(allow_g3_only=True)
            if not self.g3_opt_in and record["proof"].get("g3_opt_in") is not True:
                raise G3OptInRequired("G3 requires explicit quota opt-in")
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        print(f"Running the live gate (spends provider quota). Log: {self.live_log}", flush=True)
        # Ctrl+C between Popen and the registration would leave the gate running with no owner: hold it until the
        # child is registered for cleanup, then raise it.
        interrupted: list[bool] = []
        main = threading.current_thread() is threading.main_thread()
        previous = signal.getsignal(signal.SIGINT) if main else None
        if main:
            def interrupt(_signum: int, _frame: object) -> None:
                interrupted.append(True)
            signal.signal(signal.SIGINT, interrupt)
        try:
            args = [sys.executable, "-m", "tools.live_gate", "--yes", "--checkpoint", str(self.live_checkpoint)]
            if self.owner_ack_ag_exhausted:
                args.append("--owner-ack-ag-exhausted")
            if self.sharded():
                args += ["--out", str(self.evidence_dir)]
            if resume:
                args.append("--resume")
            process = self.run(args, cwd=self.root, log=self.live_log)
            if isinstance(process, subprocess.CompletedProcess):
                raise TypeError("expected an asynchronous live-gate process")
            self.live_process = process
            self._record_gate_owner(process.pid)
        finally:
            if main:
                signal.signal(signal.SIGINT, previous)  # type: ignore[arg-type]
        if interrupted:
            raise KeyboardInterrupt
        return process

    def stop_live(self, live: LiveProcess) -> None:
        self.keep_lock = True
        terminate_failed = False
        try:
            if is_windows():
                if live.poll() is None:
                    # Unconfirmed tree termination (any error, a timeout, or "not found" after the parent exited) keeps
                    # the lock: descendants of the gate could still be spending provider quota.
                    terminate_failed = True
                    result = self.run(["taskkill", "/PID", str(live.pid), "/T", "/F"],
                                      cwd=self.root, timeout=LIVE_STOP_SECONDS)
                    if (isinstance(result, subprocess.CompletedProcess) and result.returncode == 128
                            and live.poll() is not None):
                        return
                    self.checked(result)
                    terminate_failed = False
            else:
                with suppress(ProcessLookupError):
                    os.killpg(live.pid, signal.SIGKILL)
        finally:
            deadline = self.clock() + LIVE_STOP_SECONDS
            while True:
                remaining = deadline - self.clock()
                if remaining <= 0:
                    if live.poll() is None:
                        raise FlowError(f"ERROR: Live gate PID {live.pid} is still running. Provider quota may still be spent. "
                                        f"The lock at {self.lock_path} stays in place until the live gate has stopped.")
                    break
                try:
                    live.wait(timeout=min(LIVE_WAIT_SECONDS, remaining))
                except subprocess.TimeoutExpired:
                    continue
                break
            self.keep_lock = terminate_failed

    def live_evidence(self, returncode: int) -> dict[str, str]:
        if returncode:
            raise FlowError(f"live gate exited {returncode}; see {self.live_log}")
        self.check_checkout()
        evidence = checkpoint_evidence(self.live_checkpoint, self.evidence_dir, self.live_json_dir,
                                       self.head, self.version, self.root / RELEASE_POLICY_REL, repo_root=self.root)
        if not set(JUNIT_NAMES) <= evidence.keys():
            raise FlowError("live gate did not complete all three stages")
        if record := live_quota_record(self.evidence_dir / "g3.xml", self.head, self.root):
            quota_notice(record)
        if self.evidence_dir != self.live_json_dir:
            for name in evidence:
                if evidence_json_name(name, self.version):
                    self.write_atomic(self.evidence_dir / name, (self.live_json_dir / name).read_bytes())
        return evidence

    def check_hashes(self, state: State) -> list[str]:
        hashes = state.evidence_sha256
        if not isinstance(cast(object, hashes), dict):  # state is loaded from JSON
            raise FlowError("state evidence_sha256 must map evidence names to their SHA-256")
        json_names = [name for name in hashes if evidence_json_name(name, self.version)]
        if missing := set(JUNIT_NAMES) - hashes.keys():
            raise FlowError(f"state SHA-256 missing for {', '.join(sorted(missing))}")
        if len(json_names) != 1 or len(hashes) != len(JUNIT_NAMES) + 1:
            raise FlowError(f"state must contain SHA-256 for exactly one <date>-{self.tag}.json alongside the JUnit files")
        names = [*JUNIT_NAMES, *json_names]
        for name in names:
            if (actual := self.digest(name)) != hashes[name]:
                raise FlowError(f"SHA-256 mismatch for {name}: expected {hashes[name]}, got {actual}")
        if errors := source_binding_errors([self.evidence_dir / name for name in JUNIT_NAMES],
                                           self.head, self.root / RELEASE_POLICY_REL, repo_root=self.root):
            raise FlowError("\n".join(errors))
        return names

    def resume_state(self) -> State:
        state = State(**json.loads(self.state_path.read_text(encoding="utf-8")))
        if state.head != self.head:
            raise FlowError(f"state HEAD {state.head} differs from checkout HEAD {self.head}")
        if type(state.ci_run_id) is not int or state.ci_run_id < 1:
            raise FlowError(f"state CI run ID is invalid: {state.ci_run_id!r}")
        if type(state.retry_requested) is not bool:
            raise FlowError("state retry_requested must be true or false")
        if type(state.initial_ci_attempt) is not int or state.initial_ci_attempt < 1:
            raise FlowError("state initial_ci_attempt must be a positive integer")
        self.state_ci_run(state)
        if state.live_status == "passed":
            self.check_hashes(state)
        elif state.live_status not in {"pending", "running", "failed"} or state.evidence_sha256:
            raise FlowError(f"state has invalid live gate status or evidence: {state.live_status!r}")
        elif self.live_checkpoint.exists():
            checkpoint_evidence(self.live_checkpoint, self.evidence_dir, self.live_json_dir,
                                self.head, self.version, self.root / RELEASE_POLICY_REL, repo_root=self.root)
        return state

    def validate(self, state: State, ci_first: bool, *, resume: bool = False) -> int:
        attempt = self.wait_for_ci(state) if ci_first else None
        live: LiveProcess | None = None
        started = time.time()

        def record_live_timing(outcome: str) -> None:
            if self.sharded():
                number = 1 + sum(event["stage"] == "g3" for event in state.timings)
                state.timings.append({"stage": "g3", "attempt": number, "queued": started, "started": started,
                                      "finished": time.time(), "outcome": outcome, "head": self.head})

        try:
            state.live_status = "running"
            self.save_state(state)
            process = self.start_live(resume)
            live = process

            def collect(returncode: int) -> None:
                state.evidence_sha256 = self.live_evidence(returncode)
                state.live_status = "passed"
                record_live_timing("success")
                self.save_state(state)

            def collect_if_done() -> None:
                if state.live_status == "running" and (code := process.poll()) is not None:
                    collect(code)

            if attempt is None:
                attempt = self.wait_for_ci(state, collect_if_done)
            if state.live_status == "running":
                collect(wait_for_live(process))
            return attempt
        except BaseException as exc:
            try:
                live = live or self.live_process
                if live is not None and state.live_status == "running":
                    self.stop_live(live)
            finally:
                if state.live_status == "running":
                    state.live_status = "failed"
                    state.evidence_sha256 = {}
                    record_live_timing("failure")
                    self.save_state(state)
            if not isinstance(exc, (Exception, KeyboardInterrupt)):
                raise FlowError(f"live validation interrupted ({type(exc).__name__})") from exc
            raise

    def asset_mismatch(self, asset: dict[str, Any], digest: str, *, size: int | None = None) -> str | None:
        name = asset["name"]
        if asset.get("state") != "uploaded":
            return f"{name} has upload state {asset.get('state')!r}"
        if size is None:
            size = (self.evidence_dir / name).stat().st_size
        remote_size = asset.get("size")
        if type(remote_size) is not int:
            raise FlowError(f"draft verification failed: {name} has invalid size {remote_size!r}")
        if remote_size != size:
            return f"{name} size mismatch (GitHub {remote_size}, local {size} bytes)"
        remote_digest = asset.get("digest")
        if remote_digest is not None and remote_digest != f"sha256:{digest}":
            return f"{name} SHA-256 digest mismatch"
        if remote_digest is None:
            asset_id = asset.get("id")
            if type(asset_id) is not int or asset_id < 1:
                raise FlowError(f"draft verification failed: {name} has invalid asset ID {asset_id!r}")
            data = self.api_bytes(f"releases/assets/{asset_id}", "-H", "Accept: application/octet-stream")
            if hashlib.sha256(data).hexdigest() != digest:
                return f"{name} downloaded SHA-256 mismatch"
        return None

    def check_draft(self, draft: dict[str, Any]) -> None:
        if draft.get("draft") is not True or draft.get("target_commitish") != self.head:
            raise FlowError(f"draft verification failed: {self.tag} must be a draft targeting HEAD {self.head}")

    def inspect_draft(self, draft: dict[str, Any], state: State, names: list[str],
                      *, repair: bool = False) -> tuple[list[str], list[str]]:
        self.check_draft(draft)
        assets = draft["assets"]
        asset_names = [asset["name"] for asset in assets]
        present = set(asset_names)
        missing = [name for name in names if name not in present]
        if len(present) != len(asset_names) or present - set(names) or (missing and not repair):
            raise FlowError(f"draft verification failed: expected assets {', '.join(names)}; found {', '.join(asset_names)}")
        corrupt: list[str] = []
        for asset in assets:
            name = asset["name"]
            if mismatch := self.asset_mismatch(asset, state.evidence_sha256[name]):
                if not repair:
                    raise FlowError(f"draft verification failed: {mismatch}")
                corrupt.append(name)
        return missing, corrupt

    def upload_asset(self, release_id: int, name: str) -> None:
        path = f"https://uploads.github.com/repos/{self.repo}/releases/{release_id}/assets?name={quote(name, safe='')}"
        self.checked(self.api_request(path, "--method", "POST", "--input", str(self.evidence_dir / name),
                                      "-H", "Content-Type: application/octet-stream"))

    def repair_draft(self, draft: dict[str, Any], release_id: int, state: State, names: list[str]) -> None:
        missing, corrupt = self.inspect_draft(draft, state, names, repair=True)
        if missing:
            self.check_hashes(state)
            for name in missing:
                self.upload_asset(release_id, name)
        assets = {asset["name"]: asset for asset in draft["assets"]}
        for name in corrupt:
            self.check_hashes(state)
            asset_id = positive_id(assets[name].get("id"), f"asset {name}")
            self.api_bytes(f"releases/assets/{asset_id}", "--method", "DELETE")
            self.upload_asset(release_id, name)
        if missing or corrupt:
            self.inspect_draft(self.release_by_id(release_id), state, names)

    def record_release_id(self, state: State, release_id: int) -> None:
        state.release_id = release_id
        state.create_sent = False
        self.save_state(state)

    def create_draft(self, state: State, notes_path: Path) -> int:
        state.create_sent = True
        self.save_state(state)
        result = self.api_request(f"repos/{self.repo}/releases", "--method", "POST",
                                  "-f", f"tag_name={self.tag}", "-f", f"target_commitish={self.head}",
                                  "-f", f"name={self.tag}", "-F", "draft=true", "-F", f"body=@{notes_path}",
                                  "--include")
        if self.definitive_rejection(result):
            state.create_sent = False
            self.save_state(state)
        _, separator, body = self.checked(result).replace(b"\r\n", b"\n").partition(b"\n\n")
        if not separator:
            raise FlowError("missing HTTP headers for draft creation")
        release_id = positive_id(json.loads(body).get("id"), "created release")
        self.record_release_id(state, release_id)
        return release_id

    @staticmethod
    def definitive_rejection(result: CommandResult) -> bool:
        return (isinstance(result, subprocess.CompletedProcess) and result.returncode != 0
                and re.match(rb"HTTP/\S+ (?:403|422)(?:\s|$)", result.stdout) is not None)

    def prepare_draft(self, state: State, resume: bool, attempt: int) -> None:
        self.fetch_main()
        self.check_checkout()
        if self.sharded():
            release_ci.require_on_main(self.root, self.head)
            self.prepared()
        else:
            self.check_main()
        current = self.state_ci_run(state)
        if current["run_attempt"] != attempt or current["status"] != "completed" or current["conclusion"] != "success":
            raise FlowError(f"CI run {state.ci_run_id} changed after verification of attempt {attempt}")
        draft = self.check_existing(resume, state.release_id, create_sent=state.create_sent)
        if draft is None:
            notes_path = self.evidence_dir / "notes.md"
            notes_path.write_bytes(self.notes().encode("utf-8"))
            names = self.check_hashes(state)
            release_id = self.create_draft(state, notes_path)
            self.check_draft(self.release_by_id(release_id))
            for name in names:
                self.upload_asset(release_id, name)
            verified = self.release(release_id)
            assert verified is not None  # a recorded release ID must resolve or raise
            self.inspect_draft(verified, state, names)
        else:
            release_id = positive_id(draft["id"], "GitHub release")
            if state.release_id is None:
                self.record_release_id(state, release_id)
            names = self.check_hashes(state)
            if self.sharded() and any(asset["name"] == release_receipt.RECEIPT_NAME for asset in draft["assets"]):
                self.inspect_draft({**draft, "assets": [asset for asset in draft["assets"]
                                                       if asset["name"] != release_receipt.RECEIPT_NAME]}, state, names)
            else:
                self.repair_draft(draft, release_id, state, names)
        self.check_remote_tag()
        if self.sharded():
            print(f"Stage the verified draft with python -m tools.release_flow publish --version {self.version} --stage-only")
        else:
            print(f"Publish the verified draft manually:\ngh release edit {self.tag} --draft=false --repo github.com/{self.repo}")
        print(f"After the publish workflow succeeds, verify PyPI with a clean install of peerhub=={self.version}.")

    def freeze_state(self, *, resume: bool) -> State | None:
        if not self.freeze_path.is_file():
            return None
        freeze = json.loads(self.freeze_path.read_bytes())
        if freeze.get("head") != self.head or freeze.get("path") != "pre_merge":
            return None
        main = self.main_sha()
        if main == self.head or self.on_main():
            if not resume:
                raise FlowError("fast-forward already integrated; resume its recorded run")
            return None
        if main != freeze["integration_base"]:
            self.invalidate_freeze(freeze, main, "base moved")
            raise FlowError("freeze invalidated; prepare a replacement cut")
        branch, base = freeze["branch"], freeze["integration_base"]
        if self.first_parent() != base or not release_ci.protected_equal(self.root, base, self.head):
            raise FlowError("candidate no longer satisfies protected fast-forward eligibility")
        if resume:
            if not self.state_path.is_file() and freeze.get("candidate_run"):
                run_id = freeze["candidate_run"]
                run = self.ci_run(run_id, event=DISPATCH, branch=branch)
                return State(self.head, run_id, initial_ci_attempt=run["run_attempt"],
                             candidate_branch=branch, candidate_path="pre_merge")
            return None
        run_id = freeze.get("candidate_run")
        if run_id is None:
            run_id = self.dispatch_workflow(WORKFLOW, branch, "full_matrix=true")
            freeze["candidate_run"] = run_id
            self.write_atomic(self.freeze_path, release_receipt.canonical_json(freeze))
        run = self.ci_run(run_id, event=DISPATCH, branch=branch)
        return State(self.head, run_id, initial_ci_attempt=run["run_attempt"],
                     candidate_branch=branch, candidate_path="pre_merge")

    def on_main(self) -> bool:
        try:
            release_ci.require_on_main(self.root, self.head)
        except ValueError:
            return False
        return True

    def integrate(self, state: State) -> None:
        freeze = json.loads(self.freeze_path.read_bytes())
        record = self.prepared()
        base = freeze["integration_base"]
        ref: release_ci.CandidateRef = {"head": self.head, "run_id": state.ci_run_id,
                                        "attempt": state.initial_ci_attempt + int(state.retry_requested),
                                        "path": "pre_merge", "reports": state.report_sha256}
        self.fetch_main()
        release_ci.verify_frozen_candidate(self.root, ref, integration_base=base)
        if record["pr"] != freeze["pr"] or record["path"] != "pre_merge" or not ref["reports"]:
            raise FlowError("fast-forward is missing prepared PR or candidate evidence")
        current = self.main_sha()
        if current == self.head or self.on_main():
            self.clear_freeze(freeze)
            return
        if current != base:
            self.invalidate_freeze(freeze, current, "base moved")
            raise FlowError("freeze invalidated; prepare a replacement cut")
        candidate = self.state_ci_run(state)
        if (candidate["run_attempt"] != ref["attempt"] or candidate["status"] != "completed"
                or candidate["conclusion"] != "success"):
            raise FlowError("candidate attempt changed before integration")
        try:
            self.git("push", "origin", f"{self.head}:refs/heads/{BRANCH}")
        except (FlowError, subprocess.SubprocessError) as exc:
            self.fetch_main()
            current = self.main_sha()
            if current != self.head and not self.on_main():
                if current != base:
                    self.invalidate_freeze(freeze, current, "lost push race")
                raise FlowError(f"fast-forward push failed: {exc}") from exc
        self.clear_freeze(freeze)

    def check_publish_ancestry(self) -> None:
        self.fetch_main()
        self.check_checkout()
        release_ci.require_on_main(self.root, self.head)

    def publication_receipt(self, state: State) -> bytes:
        record = self.prepared()
        run = self.state_ci_run(state)
        attempt = state.initial_ci_attempt + int(state.retry_requested)
        job_attempts: dict[str, int] = {}
        jobs = self.jobs(state.ci_run_id, attempt, attempts=job_attempts)
        if (run["status"] != "completed" or run["conclusion"] != "success" or run["run_attempt"] != attempt
                or any(jobs.get(name) != "success" for name in self.required_jobs())):
            raise FlowError("recorded candidate attempt is no longer green")
        reports = self.verify_ci_reports(state.ci_run_id, attempts=job_attempts)
        if reports != state.report_sha256:
            raise FlowError("candidate report bytes changed since verification")
        candidate: release_receipt.CandidateRef = {"head": self.head, "run_id": state.ci_run_id,
                                                  "attempt": attempt, "path": state.candidate_path, "reports": reports}
        base = record["integration_base"]
        if state.candidate_path == "pre_merge":
            release_ci.verify_frozen_candidate(self.root, candidate, integration_base=base)
        elif state.candidate_branch != BRANCH:
            raise FlowError("post-merge candidate must come from main")
        else:
            pushes = [run] if run["event"] == "push" else self.main_pushes()
            self.check_push_record(pushes, base)
        self.check_hashes(state)
        receipt: release_receipt.ReleaseReceipt = {
            "schema_version": 1, "version": self.version, "head": self.head, "integration_base": base,
            "tier": record["tier"], "classification": record["classification"],
            "classification_digest": release_receipt.classification_digest(record["classification"]),
            "preparation": {"name": release_receipt.PREPARED_NAME,
                            "sha256": sha256(release_receipt.canonical_json(record))},
            "candidate": candidate, "g3": {name: state.evidence_sha256[name] for name in JUNIT_NAMES},
        }
        draft = self.release_by_id(positive_id(state.release_id, "recorded release"))
        if draft.get("body") != self.notes():
            raise FlowError("release notes differ from the candidate changelog")
        assets = [asset for asset in draft["assets"] if asset["name"] in JUNIT_NAMES]
        if sorted(asset["name"] for asset in assets) != sorted(JUNIT_NAMES):
            raise FlowError("draft must contain exactly one of each G3 asset")
        for asset in assets:
            if self.asset_mismatch(asset, receipt["g3"][asset["name"]]):
                raise FlowError(f"draft G3 asset {asset['name']} does not match local evidence")
        return release_receipt.encode_receipt(receipt)

    def check_push_record(self, pushes: list[dict[str, Any]], base: str) -> None:
        for push in pushes:
            run_id = positive_id(push["id"], "main push")
            attempt = positive_id(push["run_attempt"], "main push attempt")
            artifact = f"{release_ci.PUSH_RECORD_ARTIFACT}-{self.head}-{run_id}-{attempt}"
            directory = self.state_path.parent / f"push-record-{uuid4().hex}"
            directory.mkdir()
            try:
                self.checked(self.gh("run", "download", str(run_id), "--name", artifact, "--dir", str(directory)))
                record = json.loads((directory / release_ci.PUSH_RECORD_FILE).read_bytes())
                release_ci.verify_push_record(record, repo=self.repo, commit=self.head, expected_before=base,
                                              run_id=run_id, attempt=attempt)
                return
            except (FlowError, ValueError, OSError):
                continue
            finally:
                rmtree(directory)
        raise FlowError("missing matching main push record for the candidate first parent")

    def persist_receipt(self, raw: bytes) -> None:
        path = self.evidence_dir / release_receipt.RECEIPT_NAME
        if path.exists() and path.read_bytes() != raw:
            raise FlowError("local staged receipt differs from current evidence")
        self.write_atomic(path, raw)

    def receipt_asset(self, draft: dict[str, Any], raw: bytes) -> int | None:
        assets = [asset for asset in draft["assets"] if asset["name"] == release_receipt.RECEIPT_NAME]
        if not assets:
            return None
        if len(assets) != 1 or assets[0].get("state") != "uploaded":
            raise FlowError("expected exactly one uploaded receipt asset")
        asset_id = positive_id(assets[0].get("id"), "receipt asset")
        if self.api_bytes(f"releases/assets/{asset_id}", "-H", "Accept: application/octet-stream") != raw:
            raise FlowError("staged receipt bytes differ from verified evidence")
        return asset_id

    def read_verified_draft(self, run_id: int, attempt: int, release_id: int) -> release_ci.DraftReleaseSnapshot:
        directory = self.state_path.parent / f"verified-draft-{uuid4().hex}"
        directory.mkdir()
        try:
            self.checked(self.gh("run", "download", str(run_id), "--name", f"verified-draft-{attempt}",
                                 "--dir", str(directory)))
            raw = (directory / "draft-release.tar").read_bytes()
            digest = (directory / "sha256").read_text(encoding="ascii").strip()
            updated_at = (directory / "updated-at").read_text(encoding="ascii").strip()
            return release_ci.decode_draft_snapshot(raw, expected_sha256=digest, release_id=release_id,
                                                    expected_tag=self.tag, run_id=str(run_id),
                                                    run_attempt=str(attempt), updated_at=updated_at)
        except (OSError, ValueError) as exc:
            raise FlowError(f"cannot read verified draft for run {run_id} attempt {attempt}: {exc}") from exc
        finally:
            rmtree(directory)

    def verify_dry_run(self, run_id: int, state: State) -> release_ci.DraftReleaseSnapshot:
        if run_id != state.dry_run_id:
            raise FlowError("dry run must be dispatched for this staged release by release_flow")
        run = self.api(f"actions/runs/{run_id}")
        if (run.get("id") != run_id or run.get("head_sha") != self.head or run.get("event") != DISPATCH
                or run.get("path", "").partition("@")[0] != f".github/workflows/{PUBLISH_WORKFLOW}"
                or run.get("status") != "completed" or run.get("conclusion") != "success"
                or any((run.get(key) or {}).get("full_name", "").casefold() != self.repo.casefold()
                       for key in ("repository", "head_repository"))):
            raise FlowError("hosted dry run is not green for the staged release head")
        attempt = positive_id(run.get("run_attempt"), "hosted dry run attempt")
        pages = self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "--paginate", "--slurp")
        jobs = [job for page in pages for job in page["jobs"]]
        current = {"draft-release", "candidate-ci", "live-validation", "release-evidence"}
        for name in ("verify", "draft-release", "candidate-ci", "live-validation", "build", "release-evidence"):
            matching = [job for job in jobs if job["name"] == name and job["head_sha"] == self.head
                        and job["run_id"] == run_id and job["status"] == "completed"]
            if len(matching) != 1 or matching[0]["conclusion"] != "success":
                raise FlowError(f"hosted dry run is missing green {name}")
            if name in current and matching[0].get("run_attempt") != attempt:
                raise FlowError(f"hosted dry run is missing current attempt evidence from {name}")
        snapshot = self.read_verified_draft(run_id, attempt, positive_id(state.release_id, "recorded release"))
        self.check_draft(snapshot.release)
        return snapshot

    def check_verified_draft(self, draft: dict[str, Any], snapshot: release_ci.DraftReleaseSnapshot) -> None:
        fields = ("id", "tag_name", "draft", "target_commitish", "updated_at", "name", "body", "prerelease")
        if any(draft.get(key) != snapshot.release.get(key) for key in fields):
            raise FlowError("verified draft metadata changed before publication")
        actual = sorted((asset["name"], asset["id"]) for asset in draft["assets"])
        expected = sorted((asset["name"], asset["id"]) for asset in snapshot.release["assets"])
        if actual != expected or snapshot.assets.keys() != set(release_ci.REQUIRED_RELEASE_ASSETS):
            raise FlowError("verified draft assets changed before publication")
        for asset in draft["assets"]:
            if (raw := snapshot.assets.get(asset["name"])) is not None:
                if self.asset_mismatch(asset, hashlib.sha256(raw).hexdigest(), size=len(raw)):
                    raise FlowError(f"verified draft asset {asset['name']} changed before publication")

    def check_main_health_for_publish(self) -> None:
        pushes = self.main_pushes()
        if not pushes or pushes[0].get("status") != "completed" or pushes[0].get("conclusion") != "success":
            raise FlowError("exact-SHA main push is absent, active or failed")

    def publish(self, state: State, *, stage_only: bool = False, dry_run_id: int | None = None,
                dispatch_dry_run: bool = False) -> None:
        self.check_publish_ancestry()
        release_id = positive_id(state.release_id, "recorded release")
        draft = self.release_by_id(release_id)
        raw = self.publication_receipt(state)
        self.persist_receipt(raw)
        asset_id = self.receipt_asset(draft, raw)
        if draft.get("draft") is False:
            if asset_id is None or asset_id != state.staged_asset_id or draft.get("target_commitish") != self.head:
                raise FlowError("published release does not match the staged release")
            return
        self.check_draft(draft)
        if stage_only:
            if asset_id is None:
                self.upload_asset(release_id, release_receipt.RECEIPT_NAME)
                draft = self.release_by_id(release_id)
                self.check_draft(draft)
                asset_id = self.receipt_asset(draft, raw)
            if asset_id is None:
                raise FlowError("receipt upload did not read back")
            if state.staged_asset_id != asset_id:
                state.staged_asset_id, state.dry_run_id = asset_id, None
                self.save_state(state)
            return
        if asset_id is None or asset_id != state.staged_asset_id:
            raise FlowError("run publish --stage-only to verify the staged receipt")
        if state.flip_sent:
            raise FlowError(f"release {release_id} still reads as draft after an uncertain flip; verify its status by ID")
        if dispatch_dry_run:
            ref = BRANCH
            if self.main_sha() != self.head:
                ref = f"rel/{self.version}-dry-run"
                self.git("push", "origin", f"{self.head}:refs/heads/{ref}")
            state.dry_run_id = self.dispatch_workflow(
                PUBLISH_WORKFLOW, ref, f"release_id={release_id}", f"release_tag={self.tag}",
            )
            self.save_state(state)
            print(f"Hosted dry run {state.dry_run_id} dispatched for {self.tag}.")
            return
        self.check_main_health_for_publish()
        snapshot = self.verify_dry_run(positive_id(dry_run_id or state.dry_run_id, "hosted dry run"), state)
        self.check_publish_ancestry()
        self.check_main_health_for_publish()
        self.check_remote_tag()
        latest = self.release_by_id(release_id)
        self.check_draft(latest)
        if self.receipt_asset(latest, raw) != asset_id:
            raise FlowError("staged receipt changed before publication")
        self.check_verified_draft(latest, snapshot)
        endpoint = f"releases/{release_id}"
        state.flip_sent = True
        self.save_state(state)
        try:
            result = self.api_request(f"repos/{self.repo}/{endpoint}", "--method", "PATCH", "-F", "draft=false",
                                      "--include")
            if self.definitive_rejection(result):
                state.flip_sent = False
                self.save_state(state)
            self.checked(result)
        except (FlowError, OSError, subprocess.SubprocessError):
            reread = self.release_by_id(release_id)
            if reread.get("draft") is True:
                raise
        observed = self.release_by_id(release_id)
        if observed.get("draft") is not False or observed.get("target_commitish") != self.head:
            raise FlowError("release flip did not read back by ID")
        if self.receipt_asset(observed, raw) != asset_id:
            raise FlowError("release receipt changed during the flip")
        state.flip_sent = False
        self.save_state(state)


def main(argv: list[str] | None = None, *, runner: Runner = run, root: Path = ROOT,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--version", required=True, metavar="X.Y.Z")
    command = commands.add_parser("run", parents=[common])
    command.add_argument("--dry-run", action="store_true", help="print the plan without executing it")
    command.add_argument("--owner-ack-ag-exhausted", action="store_true",
                         help="attest that the ag quota capture applies to the exhausted ag login used by G3")
    command.add_argument("--g3-opt-in", action="store_true", help="opt in to the live gate and its quota use")
    command.add_argument("--ci-run-id", type=int, help="use an exact-HEAD main CI run, such as a recovery dispatch")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true", help="reuse recorded CI and evidence and repair partial draft uploads")
    mode.add_argument("--ci-first", action="store_true", help=argparse.SUPPRESS)
    prepare = commands.add_parser("prepare", parents=[common])
    prepare.add_argument("--pr", type=int, help="release PR number (inferred for a merged head)")
    prepare.add_argument("--evidence", type=Path, help="optional head-bound local check results")
    prepare.add_argument("--g3-opt-in", action="store_true", help="record explicit opt-in to G3")
    prepare.add_argument("--g3-only", action="store_true", help="record prerequisites for opted-in G3 before PR CI")
    commands.add_parser("freeze", parents=[common])
    publish = commands.add_parser("publish", parents=[common])
    phase = publish.add_mutually_exclusive_group()
    phase.add_argument("--stage-only", action="store_true")
    phase.add_argument("--dispatch-dry-run", action="store_true")
    phase.add_argument("--dry-run-id", type=int)
    timing = commands.add_parser("timing", parents=[common])
    timing.add_argument("--pypi-at", required=True, type=datetime.fromisoformat, help="observed PyPI publication timestamp")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("--version must be X.Y.Z")
    if (args.command == "run" and args.ci_first
            and tuple(map(int, args.version.split("."))) >= tuple(map(int, release_ci.BOOTSTRAP_VERSION.split(".")))):
        command.error("unrecognized arguments: --ci-first")
    if args.command == "run" and args.ci_run_id is not None and (args.ci_run_id < 1 or args.resume):
        command.error("--ci-run-id must be positive and cannot be combined with --resume")
    if args.command == "run" and args.dry_run:
        print(f"1. Fetch origin and verify a clean checkout for v{args.version}.")
        print("2. For the fast-forward path, use freeze and prepare on the exact PR head. "
              "On the ordinary path, squash and prepare automatically on the merged SHA.")
        if args.resume:
            print("3. Validate the recorded SHA, candidate CI attempt and completed live evidence hashes. "
                  "Wait for CI and finish any remaining live stages.")
        else:
            print(f"3. Bind main CI run {args.ci_run_id} to HEAD." if args.ci_run_id is not None else
                  "3. Run candidate CI on the frozen branch or select exact-SHA evidence on main. "
                  "Dispatch on main only for the unchanged-version recovery path when needed.")
            print("   Wait for green CI, then run the opted-in live gate." if args.ci_first
                  else "   Wait for CI while the opted-in local live gate runs.")
        print("4. Fast-forward the verified frozen head when applicable, then prepare and verify the draft.")
        print("5. Use publish --stage-only to stage and verify the receipt. "
              "Use publish --dispatch-dry-run to start the hosted dry run.")
        print("6. After the hosted dry run and exact-SHA main push are green, use publish to flip the draft once by ID.")
        return 0
    flow = ReleaseFlow(args.version, root, runner, sleep, clock,
                       owner_ack_ag_exhausted=args.command == "run" and args.owner_ack_ag_exhausted)
    release_cmd = "python -m tools.release_flow"
    version_arg = f"--version {args.version}"
    run_cmd = f"{release_cmd} run {version_arg}"
    publish_cmd = f"{release_cmd} publish {version_arg}"
    g3_hint = "Add --g3-opt-in to spend live-gate quota."
    supplied = sys.argv[1:] if argv is None else argv
    next_cmd = f"{release_cmd} {subprocess.list2cmdline(supplied)}"
    if args.command == "run":
        flow.g3_opt_in = args.g3_opt_in or args.owner_ack_ag_exhausted
        if flow.g3_opt_in:
            run_cmd += " --owner-ack-ag-exhausted" if args.owner_ack_ag_exhausted else " --g3-opt-in"
    try:
        with flow.lock():
            if args.command == "freeze":
                freeze = flow.freeze()
                print(json.dumps(freeze, indent=2))
                print(f"Next: {release_cmd} prepare {version_arg} --pr {freeze['pr']} "
                      "--evidence evidence.json", file=sys.stderr)
                print(g3_hint, file=sys.stderr)
                return 0
            if args.command == "prepare":
                proof = json.loads(args.evidence.read_bytes()) if args.evidence else None
                record = flow.prepare(proof, args.pr, g3_only=args.g3_only, g3_opt_in=args.g3_opt_in)
                print(f"Next: {run_cmd}")
                if record["proof"].get("g3_opt_in") is not True:
                    print(g3_hint)
                return 0
            if args.command == "publish":
                flow.checkout()
                state = flow.resume_state()
                if not args.stage_only and state.staged_asset_id is None:
                    next_cmd = f"{publish_cmd} --stage-only"
                elif not (args.stage_only or args.dispatch_dry_run or args.dry_run_id or state.dry_run_id):
                    next_cmd = f"{publish_cmd} --dispatch-dry-run"
                flow.publish(state, stage_only=args.stage_only, dry_run_id=args.dry_run_id,
                             dispatch_dry_run=args.dispatch_dry_run)
                if args.stage_only:
                    print(f"Next: {publish_cmd} --dispatch-dry-run")
                elif args.dispatch_dry_run:
                    print(f"Next: gh run watch {state.dry_run_id} --exit-status --repo {flow.repo}")
                    print(f"After it passes: {publish_cmd}")
                else:
                    print(f"Next: gh run list --workflow {PUBLISH_WORKFLOW} --event release --repo {flow.repo}")
                return 0
            if args.command == "timing":
                flow.checkout()
                preparation = flow.prepared()
                state = flow.resume_state()
                freeze = json.loads(flow.freeze_path.read_bytes()) if flow.freeze_path.is_file() else {}
                frozen = freeze.get("written_at") or preparation["prepared_at"]
                if args.pypi_at.utcoffset() is None:
                    raise FlowError("--pypi-at must include a timezone")
                print(json.dumps(timing_report(state.timings, classified=preparation["classified_at"],
                                               frozen=datetime.fromisoformat(frozen).timestamp(),
                                               pypi=args.pypi_at.timestamp()), indent=2))
                return 0
            sharded = flow.sharded()
            draft = flow.preflight(args.resume, frozen=sharded)
            frozen_state = None
            if sharded:
                preparation = flow.prepared(allow_g3_only=True, auto_g3=flow.g3_opt_in)
                if not args.resume and not flow.g3_opt_in and preparation["proof"].get("g3_opt_in") is not True:
                    raise G3OptInRequired("G3 requires explicit quota opt-in")
                if preparation["path"] == "pre_merge":
                    if args.ci_run_id is not None:
                        raise FlowError("fast-forward uses the candidate dispatched on the frozen branch")
                    frozen_state = flow.freeze_state(resume=args.resume)
                    if frozen_state is None and not flow.on_main() and not args.resume:
                        raise FlowError("use the frozen fast-forward PR or prepare again after squash merge")
                else:
                    if args.resume:
                        release_ci.require_on_main(flow.root, flow.head)
                    else:
                        flow.check_main()
            if args.resume:
                state = frozen_state or flow.resume_state()
                if draft is not None and state.release_id is None:
                    flow.record_release_id(state, positive_id(draft["id"], "GitHub release"))
                attempt = (flow.wait_for_ci(state) if state.live_status == "passed"
                           else flow.validate(state, ci_first=True, resume=True))
            else:
                state = frozen_state or flow.select_ci(args.ci_run_id)
                flow.live_checkpoint.unlink(missing_ok=True)
                flow.save_state(state)
                next_cmd = f"{run_cmd} --resume"
                print(f"Bound CI run {state.ci_run_id} to {state.head}.", flush=True)
                attempt = flow.validate(state, args.ci_first)
            if sharded and state.candidate_path == "pre_merge" and flow.freeze_path.is_file():
                flow.integrate(state)
            flow.prepare_draft(state, args.resume, attempt)
    except (FlowError, OSError, ValueError, KeyError, TypeError, AttributeError, ParseError,
            subprocess.SubprocessError) as exc:
        print(f"Release flow stopped: {exc}", file=sys.stderr)
        if args.command == "run" and args.resume and isinstance(exc, StaleRelease):
            next_cmd = run_cmd
        if not isinstance(exc, StalePreparationCI):
            print(f"Next: {next_cmd}", file=sys.stderr)
        if isinstance(exc, G3OptInRequired):
            print(g3_hint, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Release flow interrupted.", file=sys.stderr)
        print(f"Next: {next_cmd}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
