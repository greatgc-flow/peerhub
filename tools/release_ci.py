"""Select and verify the exact candidate's CI matrix, controls, receipt, and PyPI upload plan."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict, cast

from tools.release_receipt import (
    PREPARED_NAME,
    PreparationRef,
    ReleaseReceipt,
    TreeSource,
    canonical_json,
    decode_receipt,
    diff_digest,
    is_commit_sha,
    verify_receipt,
)

REPORT_PATTERN = "junit-g2-rc-matrix-*"
WORKFLOW = "ci.yml"
ORACLE_JOBS = {f"pytest-oracle-compat ({version})" for version in ("8.4.2", "9.1.1")}
TREE_TARGET_JOBS = ORACLE_JOBS | {"plan", "ci-pass", "compatibility-smoke"}
BRANCH = "main"
DISPATCH = "workflow_dispatch"
PROTECTED_MANIFEST_REL = "ci/release-protected-paths.json"
SHARD_PLAN_REL = "ci/release-shard-plan.json"
GITHUB_MATRIX_JOB_LIMIT = 256
REQUIRED_CASES_REL = "ci/release-required-cases.txt"
PUSH_RECORD_ARTIFACT = "push-record"
PUSH_RECORD_FILE = "push-record.json"
TREE_RECEIPT_FILE = "tree-receipt.json"
BOOTSTRAP_VERSION = "0.30.5"
BOOTSTRAP_BASE_TAG = "v0.30.4"
RECEIPT_ASSET_NAME = "release-receipt.json"
REQUIRED_RELEASE_ASSETS = (RECEIPT_ASSET_NAME,)
GH_RETRY_DELAYS = (2.0, 5.0, 10.0)
_GH_TRANSIENT = re.compile(rb"HTTP 50[0234]\b|\AHTTP/\S+ 50[0234]\b")


class CandidateRef(TypedDict):
    head: str
    run_id: int
    attempt: int
    path: str
    reports: dict[str, str]


def matrix_junit_paths(root: Path) -> list[Path]:
    return [root / f"junit-{name}" / f"{name}.xml" for name in REPORT_NAMES]


def github_api_command(endpoint: str, *flags: str, hostname: str | None = None) -> list[str]:
    host = ["--hostname", hostname] if hostname is not None else []
    return ["gh", "api", *host, *flags, endpoint]


def is_transient_gh_failure(result: subprocess.CompletedProcess[Any]) -> bool:
    """Return whether a failed gh call reported a transient HTTP 500, 502, 503 or 504."""
    if not result.returncode:
        return False
    return any(_GH_TRANSIENT.search(out.encode() if isinstance(out, str) else out)
               for out in (result.stderr, result.stdout) if out)


def retry_transient_gh(call: Callable[[], subprocess.CompletedProcess[Any]],
                       sleep: Callable[[float], None] | None = None) -> subprocess.CompletedProcess[Any]:
    """Run a read-only gh call, retrying transient 5xx failures with bounded backoff; 4xx is never retried."""
    for delay in GH_RETRY_DELAYS:
        result = call()
        if not is_transient_gh_failure(result):
            return result
        (sleep or time.sleep)(delay)
    return call()


_GH_READ_SWITCHES = {"--paginate", "--slurp", "--include", "-i"}
_GH_READ_OPTIONS = {"-H", "--header", "-q", "--jq"}
_GH_FIELDS = {"-f", "--raw-field", "-F", "--field"}


def is_read_only_gh_api(path: str, flags: Sequence[str]) -> bool:
    """Allow only known read flags; GraphQL fields may carry a non-mutation query."""
    values = iter(flags)
    for flag in values:
        if flag in _GH_READ_SWITCHES:
            continue
        if flag in _GH_READ_OPTIONS or (path == "graphql" and flag in _GH_FIELDS):
            value = next(values, None)
            if value is None or (flag in _GH_FIELDS
                                 and value.startswith("query=") and value[6:].lstrip().startswith("mutation")):
                return False
            continue
        return False
    return True


def _github_json(endpoint: str, *flags: str, capture_stderr: bool = True) -> Any:
    # Always capture stderr: gh reports "HTTP 502" only there, not in the response body.
    proc = retry_transient_gh(lambda: subprocess.run(
        github_api_command(endpoint, *flags), check=False, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, encoding="utf-8", timeout=30,
    ))
    if not capture_stderr and proc.stderr:
        sys.stderr.write(proc.stderr)
    proc.check_returncode()
    return json.loads(proc.stdout)


def github_rows(endpoint: str, key: str, *, capture_stderr: bool = False) -> list[dict[str, Any]]:
    pages = _github_json(endpoint, "--paginate", "--slurp", capture_stderr=capture_stderr)
    return [row for page in pages for row in (page[key] if key else page)]


def github_object(endpoint: str) -> dict[str, Any]:
    return _github_json(endpoint)


def fetch_workflow_run(repo: str, run_id: int) -> dict[str, Any]:
    return github_object(f"repos/{repo}/actions/runs/{run_id}")


def fetch_releases(repo: str) -> list[dict[str, Any]]:
    return github_rows(f"repos/{repo}/releases", "", capture_stderr=True)


def candidate_runs_endpoint(commit: str) -> str:
    return f"actions/workflows/{WORKFLOW}/runs?head_sha={commit}"


def pinned_ci_branch(commit: str) -> str:
    return f"rel/ci-{commit}"


def is_post_merge_branch(branch: object, commit: str) -> bool:
    return branch in (BRANCH, pinned_ci_branch(commit))


def is_candidate_run(run: dict[str, Any], repo: str, commit: str, *, version: str | None = None) -> bool:
    if run.get("head_sha") != commit:
        return False
    if not all((run.get(key) or {}).get("full_name", "").casefold() == repo.casefold()
               for key in ("repository", "head_repository")):
        return False
    event = run.get("event")
    branch = run.get("head_branch")
    if event == "push":
        return branch == BRANCH
    if event == DISPATCH:
        if is_post_merge_branch(branch, commit):
            return True
        return (bool(version)
                and isinstance(branch, str)
                and re.fullmatch(rf"rel/{re.escape(str(version))}-ff[1-9][0-9]*", branch) is not None)
    return False


def git_output(root: Path, *args: str, stdin_text: str | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        input=stdin_text,
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    ).stdout


def git_show_args(commit: str, path: str) -> tuple[str, ...]:
    return "show", "--end-of-options", f"{commit}^{{commit}}:{path}"


def _is_shallow(root: Path) -> bool:
    return git_output(root, "rev-parse", "--is-shallow-repository").strip() != "false"


def require_on_main(root: Path, head: str) -> None:
    history_error = "Cannot verify origin/main history. Run git fetch to fetch full history for origin/main."
    try:
        if _is_shallow(root):
            raise ValueError(history_error)
        history = git_output(root, "rev-list", "--first-parent", f"refs/remotes/origin/{BRANCH}", "--")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(history_error) from exc
    if head not in history.splitlines():
        raise ValueError(f"Candidate {head} is not on the first-parent history of origin/main")


def _resolve_commit(root: Path, ref: str) -> str:
    sha = git_output(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
    if not is_commit_sha(sha):
        raise ValueError(f"Invalid commit {ref!r}")
    return sha


def _first_parent(root: Path, head: str) -> str:
    if not is_commit_sha(head):
        raise ValueError("Candidate commit must be a full Git SHA")
    parents_line = git_output(root, "rev-list", "--parents", "-n", "1", head).strip().split()
    parents = parents_line[1:]
    if len(parents) != 1 or not is_commit_sha(parents[0]) or parents[0] == "0" * 40:
        raise ValueError(f"Candidate {head} must have a single parent, got {parents}")
    return parents[0]


def _tree_entries(root: Path, commit: str) -> dict[str, tuple[str, str]]:
    out = git_output(root, "ls-tree", "-r", "-z", "--full-tree", commit)
    entries: dict[str, tuple[str, str]] = {}
    for record in out.split("\0"):
        if not record:
            continue
        meta, path = record.split("\t", 1)
        mode, kind, oid = meta.split(" ", 2)
        if kind == "blob":
            entries[path] = (mode.zfill(6), oid)
    return entries


def _verify_blobs_present(root: Path, oids: Iterable[str]) -> None:
    unique = sorted(set(oids))
    if not unique:
        return
    out = git_output(root, "cat-file", "--batch-check", stdin_text="\n".join(unique) + "\n")
    for line in out.splitlines():
        if line.endswith(" missing"):
            raise ValueError(f"Missing protected Git blob: {line}")


def _load_protected_patterns(root: Path, base: str) -> list[str]:
    raw = git_output(root, *git_show_args(base, PROTECTED_MANIFEST_REL))
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("protected"), list):
        raise ValueError(f"Invalid protected manifest at {base}:{PROTECTED_MANIFEST_REL}")
    return [str(p) for p in data["protected"]]


def _is_protected(path: str, patterns: Sequence[str]) -> bool:
    posix = PurePosixPath(path)
    # Windows runners resolve file names case-insensitively, so `Pytest.ini` is still pytest configuration.
    return any(posix.full_match(pat, case_sensitive=False) for pat in patterns)


def protected_paths(
    root: Path, base: str, paths: Iterable[str], *, extra_patterns: Sequence[str] = (),
) -> set[str]:
    """Match paths against the base revision's protected manifest and caller policy."""
    patterns = (*_load_protected_patterns(root, base), *extra_patterns)
    return {path for path in paths if _is_protected(path, patterns)}


def verify_protected_paths(root: Path, base: str, head: str) -> None:
    """Verify protected control inputs match in path, mode, and blob bytes between base and head."""
    try:
        if _is_shallow(root):
            raise ValueError("Cannot verify protected paths in a shallow clone")
        base_sha = _resolve_commit(root, base)
        head_sha = _resolve_commit(root, head)
        patterns = _load_protected_patterns(root, base_sha)
        base_tree = {p: v for p, v in _tree_entries(root, base_sha).items() if _is_protected(p, patterns)}
        head_tree = {p: v for p, v in _tree_entries(root, head_sha).items() if _is_protected(p, patterns)}
        _verify_blobs_present(root, [oid for _, oid in (*base_tree.values(), *head_tree.values())])
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot verify protected paths: {exc}") from exc
    if base_tree != head_tree:
        changed = sorted(set(base_tree) ^ set(head_tree) | {p for p in set(base_tree) & set(head_tree) if base_tree[p] != head_tree[p]})
        raise ValueError(f"Protected control paths differ between {base_sha[:8]} and {head_sha[:8]}: {changed}")


def protected_equal(root: Path, base: str, head: str) -> bool:
    """Return True only when protected control paths are provably identical in base and head."""
    try:
        verify_protected_paths(root, base, head)
    except ValueError:
        return False
    return True


def verify_frozen_candidate(root: Path, ref: CandidateRef, *, integration_base: str) -> None:
    """Verify pre-merge candidate ancestry and protected-control equality against integration_base."""
    if not is_commit_sha(integration_base) or not is_commit_sha(ref["head"]):
        raise ValueError("Candidate and integration_base must be full Git SHAs")
    require_on_main(root, integration_base)
    parents_line = git_output(root, "rev-list", "--parents", "-n", "1", ref["head"]).strip().split()
    parents = parents_line[1:]
    if len(parents) != 1:
        raise ValueError(f"Candidate {ref['head']} must have a single parent (no merge side parents), got {parents}")
    if parents[0] != integration_base:
        raise ValueError(f"Candidate {ref['head']} parent {parents[0]} does not match integration_base {integration_base}")
    verify_protected_paths(root, integration_base, ref["head"])


def shard_indices(plan: dict[str, Any]) -> range:
    count = plan.get("shard_count")
    if type(count) is not int or count < 1:
        raise ValueError("invalid shard_count")
    cells = plan.get("cells", [])
    if plan.get("schema_version") == 2 and (not isinstance(cells, list) or not cells):
        raise ValueError("shard plan: cells must be a non-empty list")
    cell_count = max(1, len(cells))
    if count * cell_count > GITHUB_MATRIX_JOB_LIMIT:
        raise ValueError(
            f"shard_count {count} across {cell_count} matrix cells exceeds "
            f"GitHub's {GITHUB_MATRIX_JOB_LIMIT}-job matrix limit"
        )
    return range(1, count + 1)


def shard_job_name(os_name: str, python: str, index: int | str) -> str:
    return f"candidate-shard ({os_name}, {python}, {index})"


def required_jobs(plan: dict[str, Any] | Path) -> set[str]:
    """Expand the CI job names required for candidate evidence."""
    data = json.loads(plan.read_text(encoding="utf-8")) if isinstance(plan, Path) else plan
    jobs: set[str] = {str(data["inventory"]), str(data["aggregate"])}
    schema = data.get("schema_version")
    if schema not in (1, 2):
        raise ValueError("shard plan: expected schema_version 1 or 2")
    indices = shard_indices(data) if schema == 2 else None
    for cell in data.get("cells", []):
        if indices is not None and "shards" in cell:
            raise ValueError("shard plan: schema 2 cells derive shards from shard_count")
        if indices is None:
            jobs.update(str(j) for j in cell.get("shards", []))
        else:
            jobs.update(shard_job_name(cell["os"], cell["python"], index) for index in indices)
        jobs.update(str(j) for j in cell.get("serial", []))
        if cell.get("merge"):
            jobs.add(str(cell["merge"]))
        if cell.get("verify"):
            jobs.add(str(cell["verify"]))
    return jobs


_CHECKOUT_PLAN = json.loads((Path(__file__).resolve().parents[1] / SHARD_PLAN_REL).read_text(encoding="utf-8"))
REQUIRED_JOBS = required_jobs(_CHECKOUT_PLAN)
CELLS = [(cell["os"], cell["python"]) for cell in _CHECKOUT_PLAN["cells"]]
if not CELLS or len(set(CELLS)) != len(CELLS):
    raise ValueError("shard plan: cells must be non-empty and unique")
REPORT_NAMES = [f"g2-rc-matrix-{os_name}-py{version}" for os_name, version in CELLS]
# The protected legacy CI matrix used these report-producing jobs.
UNSHARDED_REPORT_JOBS = {
    "windows-latest-py3.14": "full-matrix (windows-latest, 3.14)",
    "windows-latest-py3.15": "full-matrix (windows-latest, 3.15)",
}


def unsharded_report_artifact_names(workflow: str) -> dict[str, str]:
    """Read the legacy upload namespace from the protected full-matrix job."""
    job = re.search(r"^  full-matrix:\n(.*?)(?=^  \S|\Z)", workflow, re.MULTILINE | re.DOTALL)
    uploads = re.findall(
        r"^ +name: (junit-(?:legacy-)?g2-rc-matrix-)\$\{\{ matrix\.os \}\}-py"
        r"\$\{\{ matrix\.python-version \}\}$", job[1] if job else "", re.MULTILINE,
    )
    if len(uploads) != 1:
        raise CandidateVerificationError("candidate_topology_required", "Missing protected unsharded report upload.")
    return {f"g2-rc-matrix-{cell}.xml": f"{uploads[0]}{cell}" for cell in UNSHARDED_REPORT_JOBS}


class CandidateVerificationError(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(f"{reason}: {message}")


@dataclass(frozen=True)
class CandidateTopology:
    plan: dict[str, Any]
    merge_cells: dict[str, str]


def resolve_candidate_topology(
    *, candidate_root: Path | None = None, plan: Path | None = None, plan_sha256: str | None = None,
) -> CandidateTopology:
    """Load the protected plan from a verified checkout or a digest-bound file."""
    protected = candidate_root / SHARD_PLAN_REL if candidate_root is not None else None
    if plan is None:
        plan = protected
    if plan is None or (protected is None and plan_sha256 is None):
        raise CandidateVerificationError("candidate_topology_required",
                                         "Candidate report verification requires a bound shard plan.")
    try:
        raw = plan.read_bytes()
        protected_raw = protected.read_bytes() if protected is not None and plan != protected else raw
    except FileNotFoundError as exc:
        raise CandidateVerificationError("candidate_topology_required",
                                         "Candidate report verification requires a bound shard plan.") from exc
    if raw != protected_raw or (plan_sha256 is not None and hashlib.sha256(raw).hexdigest() != plan_sha256):
        raise CandidateVerificationError("candidate_topology_mismatch", "Shard plan differs from the protected candidate plan.")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema_version") != 2:
            raise ValueError("expected schema_version 2")
        required_jobs(data)
        cells = data["cells"]
        merge_cells = {f"{cell['os']}-py{cell['python']}": cell["merge"] for cell in cells}
        expected_cells = {f"{os_name}-py{version}" for os_name, version in CELLS}
        if (len(cells) != len(expected_cells) or merge_cells.keys() != expected_cells
                or len(set(merge_cells.values())) != len(expected_cells)
                or not all(isinstance(job, str) and job for job in merge_cells.values())):
            raise ValueError("unsupported report cells or merge jobs")
        return CandidateTopology(data, merge_cells)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise CandidateVerificationError("candidate_topology_mismatch", f"Unsupported candidate shard plan: {exc}") from exc


def _protected_candidate_digest(root: Path, head: str, path: str) -> str:
    try:
        raw = subprocess.run(
            ["git", *git_show_args(head, path)], cwd=root, check=True, capture_output=True, timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise CandidateVerificationError("candidate_topology_required", f"Missing protected candidate input {path}.") from exc
    return hashlib.sha256(raw).hexdigest()


def _resolve_commit_topology(root: Path, head: str, plan: Path | None) -> CandidateTopology:
    if plan is None:
        raise CandidateVerificationError("candidate_topology_required",
                                         "Candidate CI requires --shard-plan or --candidate-root.")
    digest = _protected_candidate_digest(root, head, SHARD_PLAN_REL)
    return resolve_candidate_topology(plan=plan, plan_sha256=digest)


def push_record_artifact_name(commit: str, run_id: int | str, attempt: int | str) -> str:
    """Return the run-bound artifact name for a main push record."""
    return f"{PUSH_RECORD_ARTIFACT}-{commit}-{run_id}-{attempt}"


def fetch_push_record(repo: str, run_id: int, attempt: int, *, commit: str = "") -> dict[str, Any] | None:
    """Download the run-bound main push record artifact for a push workflow run."""
    artifact_name = push_record_artifact_name(commit, run_id, attempt) if commit else PUSH_RECORD_ARTIFACT
    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp)
        proc = subprocess.run(
            ["gh", "run", "download", str(run_id), "--repo", repo, "--name", artifact_name, "--dir", str(out_dir)],
            check=False, capture_output=True, encoding="utf-8", timeout=30,
        )
        if proc.returncode != 0:
            return None
        record_path = out_dir / PUSH_RECORD_FILE
        if not record_path.is_file():
            return None
        return json.loads(record_path.read_text(encoding="utf-8"))


def verify_push_record(
    record: dict[str, Any] | None,
    *,
    repo: str,
    commit: str,
    expected_before: str,
    run_id: int,
    attempt: int,
    ref: str = f"refs/heads/{BRANCH}",
) -> None:
    if not isinstance(record, dict):
        raise ValueError("Missing R17 main push record")
    if str(record.get("repository", "")).casefold() != repo.casefold():
        raise ValueError(f"Push record repository mismatch: {record.get('repository')!r}")
    if record.get("ref") != ref:
        raise ValueError(f"Push record ref mismatch: {record.get('ref')!r}")
    if record.get("after") != commit:
        raise ValueError(f"Push record after mismatch: {record.get('after')!r}")
    if record.get("before") != expected_before:
        raise ValueError(f"Push record before {record.get('before')!r} != candidate first parent {expected_before!r}")
    if record.get("run_id") != run_id or record.get("attempt") != attempt:
        raise ValueError(f"Push record run/attempt mismatch: {record.get('run_id')}/{record.get('attempt')} != {run_id}/{attempt}")


def job_execution_key(job: Mapping[str, Any]) -> tuple[str, ...] | None:
    # GitHub can copy a completed job into a rerun with a new ID and unchanged timestamps.
    times = job.get("started_at"), job.get("completed_at")
    if not all(isinstance(value, str) and value for value in times):
        return None
    return tuple(str(job.get(field)) for field in (
        "name", "run_id", "head_sha", "status", "conclusion", "started_at", "completed_at",
    ))


def record_job_attempt(
    job: dict[str, Any], listing_attempt: int, executions: dict[str, tuple[str, ...] | None],
    attempts: dict[str, int],
) -> None:
    """Resolve the latest execution's attempt while reading job listings newest first."""
    name = job["name"]
    execution = job_execution_key(job)
    if name in executions and (execution is None or execution != executions[name]):
        return
    reported = job.get("run_attempt")
    producing = listing_attempt if reported is None else int(reported)
    if not 1 <= producing <= listing_attempt:
        raise ValueError(f"CI run {job.get('run_id')} job {name!r} has invalid producing attempt {producing}")
    executions[name] = execution
    attempts[name] = min(attempts.get(name, producing), producing)


def _effective_run_job_attempts(
    repo: str, run: dict[str, Any], commit: str, required: set[str], *, tested: str = "",
) -> tuple[dict[str, dict[str, Any]], dict[str, int]] | None:
    run_id = int(run["id"])
    actions = f"repos/{repo}/actions"
    latest: dict[str, dict[str, Any]] = {}
    job_attempts: dict[str, int] = {}
    executions: dict[str, tuple[str, ...] | None] = {}
    # A failed-only rerun leaves successful jobs in earlier attempts; reuse runs never qualify.
    for attempt in range(int(run["run_attempt"]), 0, -1):
        seen: set[str] = set()
        jobs = github_rows(f"{actions}/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
        if any(job.get("name") == "candidate-reuse" and job.get("conclusion") != "skipped" for job in jobs):
            return None
        for job in jobs:
            name = str(job["name"])
            if name in required:
                if name in seen:
                    raise ValueError(f"CI run {run_id} has duplicate job {name} in attempt {attempt}")
                seen.add(name)
                latest.setdefault(name, job)
                record_job_attempt(job, attempt, executions, job_attempts)
        if latest.keys() == required and not any(executions[name] and job_attempts[name] > 1 for name in required):
            break
    if latest.keys() != required:
        return None
    if not all(
        job["head_sha"] in {commit, tested or commit} and job["run_id"] == run_id
        and job["status"] == "completed" and job["conclusion"] == "success"
        for job in latest.values()
    ):
        return None
    return latest, job_attempts


def _effective_run_jobs(repo: str, run: dict[str, Any], commit: str, required: set[str]) -> dict[str, dict[str, Any]] | None:
    resolved = _effective_run_job_attempts(repo, run, commit, required)
    return None if resolved is None else resolved[0]


def pr_tree_jobs(plan: dict[str, Any] | Path) -> set[str]:
    return ({name.replace("candidate-merge (", "windows-merge (") for name in required_jobs(plan)}
            | ORACLE_JOBS | {"compatibility-smoke", "plan"})


def read_run_json_artifact(
    repo: str, run_id: int, name: str, filename: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    rows = github_rows(f"repos/{repo}/actions/runs/{run_id}/artifacts?name={name}", "artifacts")
    matches = [row for row in rows if row.get("name") == name and row.get("expired") is False]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError(f"ambiguous CI artifact {name}")
    row = matches[0]
    artifact_id, digest = row["id"], row.get("digest", "")
    if type(artifact_id) is not int or artifact_id < 1 or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError(f"invalid CI artifact identity for {name}")
    proc = retry_transient_gh(lambda: subprocess.run(
        github_api_command(f"repos/{repo}/actions/artifacts/{artifact_id}/zip"),
        check=False, capture_output=True, timeout=30))
    proc.check_returncode()
    if "sha256:" + hashlib.sha256(proc.stdout).hexdigest() != digest:
        raise ValueError(f"CI artifact digest mismatch for {name}")
    with zipfile.ZipFile(io.BytesIO(proc.stdout)) as archive:
        entries = archive.infolist()
        if len(entries) != 1 or entries[0].filename != filename or entries[0].file_size > 65536:
            raise ValueError(f"invalid CI artifact contents for {name}")
        record = json.loads(archive.read(entries[0]))
    if not isinstance(record, dict):
        raise ValueError(f"invalid CI record for {name}")
    return record, {"id": artifact_id, "digest": digest}


def fetch_tree_receipt(repo: str, run_id: int, attempt: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
    return read_run_json_artifact(repo, run_id, f"tree-receipt-{run_id}-{attempt}", TREE_RECEIPT_FILE)


def find_pr_tree_binding(repo: str, before: str, target: str, *, root: Path) -> dict[str, Any] | None:
    if not repo or not all(is_commit_sha(sha) for sha in (before, target)):
        return None
    if git_output(root, "rev-parse", f"{target}^1").strip() != before or not protected_equal(root, before, target):
        return None
    tree = git_output(root, "rev-parse", f"{target}^{{tree}}").strip()

    def same_repo(row: dict[str, Any] | None) -> bool:
        return (row or {}).get("full_name", "").casefold() == repo.casefold()

    prefix = f"repos/{repo}"
    pulls = github_rows(f"{prefix}/commits/{target}/pulls", "")
    integrated = [pr for pr in pulls if pr.get("merge_commit_sha") == target and pr.get("merged_at")
                  and pr["base"]["ref"] == BRANCH and same_repo(pr["base"]["repo"])
                  and same_repo(pr["head"]["repo"])]
    if len(integrated) != 1:
        return None
    pr = integrated[0]
    head = pr["head"]["sha"]
    if not is_commit_sha(head):
        return None
    rows = github_rows(f"{prefix}/{candidate_runs_endpoint(head)}&event=pull_request", "workflow_runs")
    runs = [run for run in rows if run.get("event") == "pull_request" and run.get("head_sha") == head
            and run.get("head_branch") == pr["head"]["ref"]
            and run.get("path", "").partition("@")[0] == f".github/workflows/{WORKFLOW}"
            and same_repo(run.get("repository")) and same_repo(run.get("head_repository"))
            and (not run.get("pull_requests") or
                 any(pull["number"] == pr["number"] and pull["base"]["ref"] == BRANCH
                     for pull in run["pull_requests"]))]
    if not runs:
        return None
    run = max(runs, key=lambda row: row["id"])
    if (run.get("status"), run.get("conclusion")) != ("completed", "success"):
        return None
    run_id, attempt = int(run["id"]), int(run["run_attempt"])
    result = fetch_tree_receipt(repo, run_id, attempt)
    if result is None:
        return None
    record, artifact = result
    base, tested = record.get("base", ""), record.get("tested", "")
    required = pr_tree_jobs(json.loads(git_output(root, *git_show_args(target, SHARD_PLAN_REL))))
    expected = {"schema_version": 1, "repository": repo, "pr": pr["number"], "run_id": run_id,
                "attempt": attempt, "head": head, "base": base, "tested": tested,
                "tree": tree, "lanes": sorted(required)}
    if record != expected or not all(is_commit_sha(sha) for sha in (base, tested)):
        return None
    checkout = github_object(f"{prefix}/git/commits/{tested}")
    if (checkout["sha"] != tested or checkout["tree"]["sha"] != tree
            or [parent["sha"] for parent in checkout["parents"]] != [base, head]
            or not protected_equal(root, base, target)):
        return None
    effective = _effective_run_job_attempts(repo, run, head, required, tested=tested)
    if effective is None:
        return None
    latest = fetch_workflow_run(repo, run_id)
    keys = ("id", "event", "head_sha", "run_attempt", "status", "conclusion")
    if any(latest.get(key) != run.get(key) for key in keys):
        return None
    return {"source": record, "artifact": artifact, "target": target, "before": before,
            "job_attempts": effective[1]}


def verify_push_tree_binding(
    repo: str, target: str, run_id: int, attempt: int, *, root: Path,
) -> dict[str, Any] | None:
    stored = read_run_json_artifact(repo, run_id, f"tree-binding-{run_id}-{attempt}", "tree-binding.json")
    if stored is None:
        return None
    binding, _ = stored
    before = _first_parent(root, target)
    current = find_pr_tree_binding(repo, before, target, root=root)
    if current is None or current != binding:
        raise ValueError("main push tree binding is stale or differs from current PR CI")
    return current


def matrix_report_artifacts(repo: str, run_id: int) -> tuple[dict[str, int], dict[str, str]] | None:
    rows = github_rows(f"repos/{repo}/actions/runs/{run_id}/artifacts", "artifacts")
    return report_artifacts(rows, {f"{name}.xml": f"junit-{name}" for name in REPORT_NAMES})


def report_artifacts(
    rows: list[dict[str, Any]], names: dict[str, str],
) -> tuple[dict[str, int], dict[str, str]] | None:
    artifacts: dict[str, int] = {}
    digests: dict[str, str] = {}
    for filename, name in names.items():
        matches = [row for row in rows if row.get("name") == name and row.get("expired") is False]
        if not matches:
            return None
        if (len(matches) != 1 or type(matches[0].get("id")) is not int or matches[0]["id"] < 1
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", matches[0].get("digest", ""))):
            raise ValueError(f"invalid candidate artifact for {name}")
        artifacts[filename] = matches[0]["id"]
        digests[filename] = matches[0]["digest"].removeprefix("sha256:")
    return artifacts, digests


def select_tree_candidate(
    repo: str, target: str, push_run_id: int, push_attempt: int, *, root: Path,
) -> tuple[TreeSource, dict[str, Any]] | None:
    binding = verify_push_tree_binding(repo, target, push_run_id, push_attempt, root=root)
    if binding is None:
        return None
    push = fetch_workflow_run(repo, push_run_id)
    if (push.get("id") != push_run_id or push.get("run_attempt") != push_attempt
            or push.get("event") != "push" or not is_candidate_run(push, repo, target)
            or push.get("path", "").partition("@")[0] != f".github/workflows/{WORKFLOW}"
            or (push.get("status"), push.get("conclusion")) != ("completed", "success")
            or _effective_run_jobs(repo, push, target, TREE_TARGET_JOBS) is None):
        raise ValueError("main push tree binding requires current green target checks")
    record = binding["source"]
    reports = matrix_report_artifacts(repo, record["run_id"])
    if reports is None:
        return None
    artifacts, digests = reports
    return ({"tested": record["tested"], "push_run_id": push_run_id, "push_attempt": push_attempt,
             "artifacts": artifacts, "artifact_digests": digests}, binding)


def revalidate_tree_candidate(
    repo: str, target: str, source: TreeSource, run_id: int, attempt: int, *, root: Path,
) -> dict[str, int]:
    selected = select_tree_candidate(repo, target, source["push_run_id"], source["push_attempt"], root=root)
    if (selected is None or selected[0] != source or selected[1]["source"]["run_id"] != run_id
            or selected[1]["source"]["attempt"] != attempt):
        raise ValueError("tree candidate source or artifacts changed after selection")
    return {name.replace("windows-merge (", "candidate-merge ("): value
            for name, value in selected[1]["job_attempts"].items()}


def _has_matching_push_record(repo: str, runs: list[dict[str, Any]], commit: str, expected_before: str) -> bool:
    for run in runs:
        if (run.get("event") == "push" and run.get("head_branch") == BRANCH and run.get("head_sha") == commit
                and all((run.get(k) or {}).get("full_name", "").casefold() == repo.casefold()
                        for k in ("repository", "head_repository"))):
            run_id = int(run["id"])
            attempt = int(run.get("run_attempt", 1))
            record = fetch_push_record(repo, run_id, attempt, commit=commit)
            try:
                verify_push_record(record, repo=repo, commit=commit, expected_before=expected_before, run_id=run_id, attempt=attempt)
                return True
            except ValueError:
                continue
    return False


def find_reusable_candidate(
    repo: str,
    head: str,
    *,
    root: Path,
    plan: dict[str, Any] | Path | None = None,
    topology: CandidateTopology | None = None,
    version: str | None = None,
    expected_before: str | None = None,
    main_push: bool = False,
) -> CandidateRef | None:
    if not is_commit_sha(head):
        raise ValueError("The candidate commit must be a full Git SHA")
    if plan is not None and not isinstance(plan, (dict, Path)):
        raise TypeError("plan must be a dict, Path or None")
    resolved = resolve_candidate_topology(candidate_root=root)
    if (isinstance(plan, dict) and plan != resolved.plan
            or isinstance(plan, Path) and resolve_candidate_topology(candidate_root=root, plan=plan) != resolved
            or topology is not None and topology != resolved):
        raise CandidateVerificationError("candidate_topology_mismatch", "Shard plan differs from the protected candidate plan.")
    required = required_jobs(resolved.plan)
    runs = github_rows(f"repos/{repo}/{candidate_runs_endpoint(head)}", "workflow_runs")
    for run in runs:
        if not is_candidate_run(run, repo, head, version=version) or run["status"] != "completed" or run["conclusion"] != "success":
            continue
        if _effective_run_jobs(repo, run, head, required) is None:
            continue
        if run.get("event") == DISPATCH:
            if expected_before is None:
                if not main_push:
                    continue
            elif not _has_matching_push_record(repo, runs, head, expected_before):
                continue
        path = "post_merge" if is_post_merge_branch(run.get("head_branch"), head) else "pre_merge"
        return {"head": head, "run_id": int(run["id"]), "attempt": int(run["run_attempt"]), "path": path, "reports": {}}
    return None


def find_candidate_run(
    repo: str,
    commit: str,
    *,
    root: Path | None = None,
    plan: dict[str, Any] | Path | None = None,
    topology: CandidateTopology | None = None,
    version: str | None = None,
    expected_before: str | None = None,
    main_push: bool = False,
) -> int:
    ref = find_reusable_candidate(repo, commit, root=root if root is not None else Path.cwd(),
                                  plan=plan, topology=topology,
                                  version=version, expected_before=expected_before, main_push=main_push)
    if ref is not None:
        return ref["run_id"]
    raise ValueError(f"No successful {WORKFLOW} candidate run for {commit} with ci-pass and all required shard jobs; "
                     "dispatch with full_matrix=true on the candidate ref")


def verify_classification_floor(
    root: Path,
    *,
    base_tag: str,
    head: str,
    candidate_version: str,
    tier: int,
    labels: Sequence[str],
) -> int:
    """Run the base-tag classifier from a detached worktree and enforce floor_tier <= tier."""
    base_sha = _resolve_commit(root, f"refs/tags/{base_tag}")
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "classifier"
        git_output(root, "worktree", "add", "--detach", str(wt), base_sha)
        try:
            classifier = wt / "tools/release_classify.py"
            if not classifier.is_file():
                if candidate_version == BOOTSTRAP_VERSION and base_tag == BOOTSTRAP_BASE_TAG:
                    floor = 3
                else:
                    raise ValueError(f"Missing base classifier tools/release_classify.py at {base_tag} ({base_sha[:8]})")
            else:
                code = (
                    "import json, sys; from pathlib import Path; "
                    "from tools.release_classify import floor_tier, read_diff; "
                    "diff = read_diff(Path(sys.argv[1]), sys.argv[2], sys.argv[3]); "
                    "print(floor_tier(diff, json.loads(sys.argv[4])))"
                )
                env = {"PYTHONPATH": str(wt)}
                proc = subprocess.run(
                    [sys.executable, "-c", code, str(root), base_sha, head, json.dumps(list(labels))],
                    cwd=wt, env=env, check=True, capture_output=True, encoding="utf-8", timeout=60,
                )
                floor = int(proc.stdout.strip().splitlines()[-1])
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=root, check=False, capture_output=True)
    if tier < floor:
        raise ValueError(f"Receipt tier {tier} is below required Tier {floor}")
    return floor


def classification_base_for_tag(
    root: Path, repo: str, *, tag: str, published_at: str | None = None,
) -> tuple[str, str]:
    """Resolve the immutable predecessor tag and commit SHA from published GitHub releases."""
    from tools.release_classify import ReleaseRecord, classification_base

    rows = fetch_releases(repo)
    history = [
        ReleaseRecord(
            str(row["tag_name"]),
            _resolve_commit(root, f"refs/tags/{row['tag_name']}"),
            row.get("published_at"),
            draft=bool(row.get("draft", False)),
        )
        for row in rows
        if row.get("draft") is False and row.get("published_at") and row.get("tag_name")
    ]
    base = classification_base(history, tag=tag, published_at=published_at)
    return base.tag, base.sha


def prepared_entry(prepared_raw: str, *, head: str, version: str | None = None) -> dict[str, Any]:
    """Parse PEERHUB_RELEASE_PREPARED JSON and return the validated entry for head."""
    if not prepared_raw or not prepared_raw.strip():
        raise ValueError(f"Missing {PREPARED_NAME} environment variable")
    try:
        rows = json.loads(prepared_raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid {PREPARED_NAME} JSON") from exc
    if not isinstance(rows, dict):
        raise ValueError(f"{PREPARED_NAME} must be a JSON object")
    entry = rows.get(head)
    if not isinstance(entry, dict):
        raise ValueError(f"{PREPARED_NAME} has no entry for head {head}")
    if entry.get("head") != head:
        raise ValueError(f"{PREPARED_NAME} entry head mismatch for {head}")
    if version is not None and entry.get("version") != version:
        raise ValueError(f"{PREPARED_NAME} entry version mismatch for {head}")
    return cast(dict[str, Any], entry)


def _prepared_labels(entry: dict[str, Any], *, head: str) -> list[str]:
    classification = entry.get("classification")
    if not isinstance(classification, dict) or not isinstance(classification.get("labels"), list):
        raise ValueError(f"{PREPARED_NAME} entry for {head} is missing classification.labels")
    return [str(label) for label in classification["labels"]]


def prepared_binding(prepared_raw: str, *, head: str, version: str | None = None) -> PreparationRef:
    """Parse PEERHUB_RELEASE_PREPARED JSON and return the canonical preparation binding for head."""
    entry = prepared_entry(prepared_raw, head=head, version=version)
    return {
        "name": PREPARED_NAME,
        "sha256": hashlib.sha256(canonical_json(entry)).hexdigest(),
    }


def verify_release_receipt(
    receipt_raw: bytes,
    *,
    root: Path,
    head: str,
    base_sha: str | None = None,
    expected_labels: Sequence[str] | None = None,
    expected_integration_base: str | None = None,
    expected_candidate: CandidateRef | dict[str, Any] | None = None,
    prepared_raw: str | None = None,
) -> dict[str, Any]:
    from tools.release_classify import read_diff

    receipt = decode_receipt(receipt_raw)
    if base_sha is None:
        raise ValueError("base_sha is required to verify release receipt")
    if expected_candidate is None:
        raise ValueError("expected_candidate is required to verify release receipt")
    if prepared_raw is None:
        raise ValueError("prepared_raw is required to verify release receipt")
    actual_integration_base = (
        expected_integration_base if expected_integration_base is not None else _first_parent(root, head)
    )
    entry = prepared_entry(prepared_raw, head=head, version=receipt["version"])
    actual_labels = expected_labels if expected_labels is not None else _prepared_labels(entry, head=head)
    actual_preparation = prepared_binding(prepared_raw, head=head, version=receipt["version"])
    actual_diff_digest = diff_digest(read_diff(root, base_sha, head))
    verify_receipt(
        receipt,
        version=receipt["version"],
        head=head,
        integration_base=actual_integration_base,
        base=base_sha,
        diff_digest=actual_diff_digest,
        labels=actual_labels,
        preparation=actual_preparation,
        candidate=cast(Any, expected_candidate),
    )
    return cast(dict[str, Any], receipt)


def fetch_pypi_files(package: str, version: str) -> list[dict[str, Any]]:
    url = f"https://pypi.org/pypi/{package}/{version}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    return list(payload.get("urls", []))


def plan_pypi_upload(
    dist_dir: Path,
    *,
    version: str,
    package: str = "peerhub",
    pypi_files: list[dict[str, Any]] | None = None,
) -> list[Path]:
    local_files = sorted(p for p in Path(dist_dir).glob("*") if p.suffix == ".whl" or p.name.endswith(".tar.gz"))
    if not local_files:
        raise ValueError(f"No distribution files found in {dist_dir}")
    remote = fetch_pypi_files(package, version) if pypi_files is None else pypi_files
    by_name = {str(entry["filename"]): str((entry.get("digests") or {}).get("sha256", "")) for entry in remote}
    to_upload: list[Path] = []
    for path in local_files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if path.name in by_name:
            if by_name[path.name] != digest:
                raise ValueError(f"Conflicting PyPI digest for {path.name}: local {digest} != PyPI {by_name[path.name]}")
        else:
            to_upload.append(path)
    return to_upload


def fetch_release_by_id(repo: str, release_id: int) -> dict[str, Any]:
    return github_object(f"repos/{repo}/releases/{release_id}")


def download_release_asset(repo: str, asset_id: int) -> bytes:
    proc = retry_transient_gh(lambda: subprocess.run(
        github_api_command(f"repos/{repo}/releases/assets/{asset_id}", "-H", "Accept: application/octet-stream"),
        check=False, capture_output=True, timeout=60,
    ))
    proc.check_returncode()
    return proc.stdout


def _release_assets(release: dict[str, Any], release_id: int) -> dict[str, int]:
    assets: dict[str, int] = {}
    for asset in release.get("assets", []):
        name = str(asset["name"])
        if name in assets:
            raise ValueError(f"Draft release {release_id} has duplicate asset {name!r}")
        assets[name] = int(asset["id"])
    return assets


@dataclass(frozen=True)
class DraftReleaseSnapshot:
    release: dict[str, Any]
    assets: dict[str, bytes]


def decode_draft_snapshot(
    raw: bytes, *, expected_sha256: str, release_id: int, expected_tag: str,
    run_id: str, run_attempt: str, updated_at: str,
) -> DraftReleaseSnapshot:
    """Verify the draft handoff before reading the release metadata or assets."""
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Draft snapshot SHA-256 differs from the draft-release job output")

    metadata_name = "release.json"
    expected_names = {metadata_name, *REQUIRED_RELEASE_ASSETS}
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for member in archive:
                if not member.isfile() or member.name not in expected_names or member.name in files:
                    raise ValueError(f"Unexpected draft snapshot member: {member.name!r}")
                stream = archive.extractfile(member)
                if stream is None or member.size == 0:
                    raise ValueError(f"Empty draft snapshot member: {member.name!r}")
                with stream:
                    files[member.name] = stream.read()
    except tarfile.TarError as exc:
        raise ValueError(f"Invalid draft snapshot archive: {exc}") from exc
    if missing := expected_names - files.keys():
        raise ValueError(f"Draft snapshot is missing required files: {sorted(missing)}")

    release = json.loads(files.pop(metadata_name))
    if not isinstance(release, dict) or type(release.get("id")) is not int or release["id"] != release_id:
        raise ValueError(f"Draft snapshot release ID does not match {release_id}")
    if release.get("tag_name") != expected_tag:
        raise ValueError(f"Draft snapshot tag_name {release.get('tag_name')!r} != {expected_tag!r}")
    if release.get("draft") is not True:
        raise ValueError(f"Release {release_id} in the snapshot is not a draft")
    for field, expected in (("run_id", run_id), ("run_attempt", run_attempt), ("updated_at", updated_at)):
        if not expected or release.get(field) != expected:
            raise ValueError(f"Draft snapshot {field} does not match the current workflow binding")
    if missing := set(REQUIRED_RELEASE_ASSETS) - _release_assets(release, release_id).keys():
        raise ValueError(f"Draft release {release_id} is missing required assets: {sorted(missing)}")
    return DraftReleaseSnapshot(release, files)


def _read_release_asset(
    repo: str, name: str, assets: dict[str, int], draft_snapshot: DraftReleaseSnapshot | None,
) -> bytes:
    if draft_snapshot is not None:
        return draft_snapshot.assets[name]
    return download_release_asset(repo, assets[name])


def _verify_receipt_run(repo: str, receipt: ReleaseReceipt) -> dict[str, Any]:
    candidate = receipt["candidate"]
    run_id, attempt, head = candidate["run_id"], candidate["attempt"], receipt["head"]
    if "tree_source" in candidate:
        revalidate_tree_candidate(repo, head, candidate["tree_source"], run_id, attempt, root=Path.cwd())
        run = fetch_workflow_run(repo, run_id)
        if (run.get("id"), run.get("event"), run.get("run_attempt"), run.get("status"), run.get("conclusion")) != (
            run_id, "pull_request", attempt, "completed", "success",
        ):
            raise ValueError("tree candidate attempt changed during receipt verification")
        return run
    run = fetch_workflow_run(repo, run_id)
    if (
        run.get("id") != run_id
        or run.get("path", "").partition("@")[0] != f".github/workflows/{WORKFLOW}"
        or not is_candidate_run(run, repo, head, version=receipt["version"])
    ):
        raise ValueError(f"Receipt candidate run {run_id} is not a green {WORKFLOW} run for {head}")
    if run.get("run_attempt") != attempt:
        raise ValueError(f"Receipt candidate attempt {attempt} superseded by run attempt {run.get('run_attempt')}")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise ValueError(f"Receipt candidate run {run_id} is not a green {WORKFLOW} run for {head}")
    return run


def select_receipt_candidate(
    *,
    repo: str,
    release_id: int,
    head: str,
    root: Path,
    plan: Path | None = None,
    topology: CandidateTopology | None = None,
    version: str | None = None,
    prepared_raw: str | None = None,
    base_sha: str | None = None,
    base_tag: str | None = None,
    draft_snapshot: DraftReleaseSnapshot | None = None,
) -> dict[str, Any]:
    """Select and verify the exact CI run named by the staged release receipt."""
    if topology is None:
        topology = _resolve_commit_topology(root, head, plan if plan is not None else root / SHARD_PLAN_REL)
    release = draft_snapshot.release if draft_snapshot is not None else fetch_release_by_id(repo, release_id)
    if release.get("target_commitish") != head:
        raise ValueError(f"Release {release_id} target_commitish {release.get('target_commitish')!r} != {head!r}")
    if version and release.get("tag_name") != f"v{version}":
        raise ValueError(f"Release {release_id} tag_name {release.get('tag_name')!r} != v{version!r}")
    assets = _release_assets(release, release_id)
    if RECEIPT_ASSET_NAME not in assets:
        raise ValueError(f"Release {release_id} is missing {RECEIPT_ASSET_NAME}")
    receipt_raw = _read_release_asset(repo, RECEIPT_ASSET_NAME, assets, draft_snapshot)
    receipt_sha256 = hashlib.sha256(receipt_raw).hexdigest()
    receipt = decode_receipt(receipt_raw)
    if receipt["head"] != head:
        raise ValueError(f"Receipt head {receipt['head']!r} != {head!r}")
    if version and receipt["version"] != version:
        raise ValueError(f"Receipt version {receipt['version']!r} != {version!r}")

    integration_base = _first_parent(root, head)
    prep_raw = os.environ.get(PREPARED_NAME, "") if prepared_raw is None else prepared_raw
    if base_sha is not None:
        resolved_base_sha = base_sha
    else:
        published_at = release.get("published_at") if release.get("draft") is False else None
        _, resolved_base_sha = classification_base_for_tag(
            root, repo, tag=f"v{receipt['version']}", published_at=published_at,
        )
    verify_release_receipt(
        receipt_raw,
        root=root,
        head=head,
        base_sha=resolved_base_sha,
        expected_integration_base=integration_base,
        expected_candidate=receipt["candidate"],
        prepared_raw=prep_raw,
    )

    cand = cast(CandidateRef, receipt["candidate"])
    run_id = int(cand["run_id"])
    attempt = int(cand["attempt"])
    if source := receipt["candidate"].get("tree_source"):
        job_attempts = revalidate_tree_candidate(repo, head, source, run_id, attempt, root=root)
        return {"run_id": run_id, "attempt": attempt, "receipt": receipt, "job_attempts": job_attempts,
                "receipt_sha256": receipt_sha256}
    run = _verify_receipt_run(repo, receipt)

    effective = _effective_run_job_attempts(repo, run, head, required_jobs(topology.plan))
    if effective is None:
        raise ValueError(f"Receipt candidate run {run_id} is missing effective green required jobs")
    _, job_attempts = effective

    event = run.get("event")
    branch = run.get("head_branch")
    if event == "push" and branch == BRANCH:
        if cand["path"] != "post_merge":
            raise ValueError(f"Push candidate run {run_id} cannot claim path {cand['path']!r}")
    elif event == DISPATCH and is_post_merge_branch(branch, head):
        if cand["path"] != "post_merge":
            raise ValueError(f"Post-merge dispatch candidate run {run_id} cannot claim path {cand['path']!r}")
        runs = github_rows(f"repos/{repo}/{candidate_runs_endpoint(head)}", "workflow_runs")
        if not _has_matching_push_record(repo, runs, head, integration_base):
            raise ValueError("Post-merge dispatch candidate is missing a matching R17 push record for the candidate first parent")
    elif event == DISPATCH:
        if cand["path"] != "pre_merge":
            raise ValueError(f"Frozen-branch dispatch candidate run {run_id} cannot claim path {cand['path']!r}")
        verify_frozen_candidate(root, cand, integration_base=integration_base)
    else:
        raise ValueError(f"Unsupported candidate run event/branch: {event!r} on {branch!r}")

    return {
        "run_id": run_id,
        "attempt": attempt,
        "receipt": receipt,
        "job_attempts": job_attempts,
        "receipt_sha256": receipt_sha256,
    }


@dataclass(frozen=True)
class Report:
    path: Path
    cell: str
    sha256: str
    root: ET.Element


def candidate_shard_history(
    repo: str, run_id: int, tested: str, plan: dict[str, Any], *, pr_tree: bool = False,
) -> Callable[[str, int], dict[str, frozenset[str]]]:
    from tools.ci_platform import candidate_shard_attempts

    job_head = ""

    def history(cell: str, attempt: int) -> dict[str, frozenset[str]]:
        nonlocal job_head
        if pr_tree and not job_head:
            # Tree selection already verified that the second parent is the PR head.
            checkout = github_object(f"repos/{repo}/git/commits/{tested}")
            parents = checkout.get("parents", [])
            if checkout.get("sha") != tested or len(parents) != 2 or not is_commit_sha(parents[1].get("sha")):
                raise ValueError(f"invalid PR merge commit {tested}")
            job_head = parents[1]["sha"]
        return candidate_shard_attempts(
            repo, run_id=run_id, attempt=attempt, tested=tested, cell=cell, plan=plan, job_head=job_head,
        )

    return history


def verify_candidate_reports(
    paths: list[Path],
    *,
    tested: str,
    run_id: int,
    job_attempts: dict[str, int],
    required_cases: Path,
    merge_cells: dict[str, str],
    expected_reports: dict[str, str] | None = None,
    shard_plan: dict[str, Any] | None = None,
    shard_history: Callable[[str, int], Mapping[str, frozenset[str]]] | None = None,
) -> dict[str, str]:
    """Verify the same report bytes that are hashed for the release receipt."""
    from tools.ci_platform import verify_candidate_report

    def read_history(cell: str, limit: int) -> Mapping[str, frozenset[str]]:
        assert shard_history is not None
        try:
            return shard_history(cell, limit)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CandidateVerificationError(
                "report_provenance_mismatch", f"{cell}: could not read CI shard history: {exc}",
            ) from exc

    if not is_commit_sha(tested) or type(run_id) is not int or run_id < 1:
        raise CandidateVerificationError("report_provenance_mismatch", "Invalid candidate tested SHA or run ID.")
    names = {path.name for path in paths}
    expected_names = {f"g2-rc-matrix-{cell}.xml" for cell in merge_cells}
    if not merge_cells or len(paths) != len(merge_cells) or names != expected_names:
        raise CandidateVerificationError("report_provenance_mismatch",
                                         "Candidate reports must cover every protected cell exactly once.")
    if not required_cases.is_file():
        raise CandidateVerificationError("candidate_topology_required", "Missing protected required release cases.")
    mismatch = "Candidate CI report digests differ from staged receipt"
    if expected_reports is not None and expected_reports.keys() != names:
        raise CandidateVerificationError("report_digest_mismatch", mismatch)
    digests: dict[str, str] = {}
    for path in paths:
        if not path.is_file():
            raise CandidateVerificationError("report_digest_mismatch", f"Missing candidate CI report: {path}")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if expected_reports is not None and digest != expected_reports[path.name]:
            raise CandidateVerificationError("report_digest_mismatch", f"{path.name}: {mismatch}")
        try:
            report = Report(path, path.stem.removeprefix("g2-rc-matrix-"), digest, ET.fromstring(raw))
            attempt = job_attempts.get(merge_cells.get(report.cell, ""))
            verify_candidate_report(
                report.root, report.path, tested=tested, run_id=run_id,
                attempt=attempt if type(attempt) is int and attempt > 0 else None,
                cell=report.cell, required_cases=required_cases, shard_plan=shard_plan,
                shard_history=None if shard_history is None else lambda limit: read_history(report.cell, limit),
            )
        except CandidateVerificationError:
            raise
        except (ET.ParseError, ValueError) as exc:
            # ci_platform chains the manifest error after all suite identities pass.
            reason = "required_case_missing" if isinstance(exc.__cause__, ValueError) else "report_provenance_mismatch"
            raise CandidateVerificationError(reason, str(exc)) from exc
        digests[path.name] = report.sha256
    return digests


def verify_ci_reports(
    ci_dir: Path,
    *,
    head: str,
    receipt: object,
    job_attempts: object,
    required_cases: Path,
    topology: CandidateTopology,
    shard_attempts: object = None,
) -> None:
    """Verify downloaded reports against the selected receipt and protected topology."""
    from tools.ci_platform import candidate_shard_filenames

    if not isinstance(receipt, dict) or receipt.get("head") != head:
        raise CandidateVerificationError("report_provenance_mismatch", "Selected receipt must name the candidate SHA.")
    raw_candidate = receipt.get("candidate")
    if not isinstance(raw_candidate, dict):
        raise CandidateVerificationError("report_provenance_mismatch", "Selected receipt must name a candidate.")
    if not isinstance(raw_candidate.get("reports"), dict):
        raise CandidateVerificationError("report_digest_mismatch", "Selected receipt must bind candidate report digests.")
    try:
        candidate = decode_receipt(canonical_json(receipt))["candidate"]
    except (KeyError, TypeError, ValueError) as exc:
        raise CandidateVerificationError("report_provenance_mismatch", f"Invalid selected receipt: {exc}") from exc
    if not isinstance(job_attempts, dict) or any(
        not isinstance(job, str) or type(attempt) is not int or attempt < 1 for job, attempt in job_attempts.items()
    ):
        raise CandidateVerificationError("report_provenance_mismatch", "Invalid selected candidate job attempts.")
    source = candidate.get("tree_source")
    histories: dict[str, dict[str, frozenset[str]]] = {}
    if shard_attempts is not None:
        if not isinstance(shard_attempts, dict):
            raise CandidateVerificationError("report_provenance_mismatch", "Invalid selected candidate shard attempts.")
        for cell, history in shard_attempts.items():
            if (cell not in topology.merge_cells or not isinstance(history, dict)
                or history.keys() - candidate_shard_filenames(topology.plan, cell)
                or any(not isinstance(attempts, list) or not all(isinstance(attempt, str) for attempt in attempts)
                       for attempts in history.values())
            ):
                raise CandidateVerificationError("report_provenance_mismatch", "Invalid selected candidate shard attempts.")
            histories[cell] = {name: frozenset(attempts) for name, attempts in history.items()}
    verify_candidate_reports(
        matrix_junit_paths(ci_dir), tested=source["tested"] if source is not None else head,
        run_id=candidate["run_id"], job_attempts=job_attempts, required_cases=required_cases,
        merge_cells=topology.merge_cells, expected_reports=candidate["reports"], shard_plan=topology.plan,
        shard_history=(lambda cell, _limit: histories.get(cell, {})) if histories else None,
    )


def _release_binding(release: dict[str, Any], assets: dict[str, int]) -> dict[str, Any]:
    binding = {key: release.get(key) for key in ("id", "tag_name", "target_commitish", "draft", "updated_at")}
    binding["assets"] = {name: assets.get(name) for name in REQUIRED_RELEASE_ASSETS}
    return binding


def verify_release_binding(repo: str, release_id: int, expected: dict[str, Any]) -> None:
    current = fetch_release_by_id(repo, release_id)
    if _release_binding(current, _release_assets(current, release_id)) != expected:
        raise ValueError(f"Published release {release_id} metadata or required assets changed during verification")


def verify_remote_tag(root: Path, tag: str, head: str) -> None:
    ref = f"refs/tags/{tag}"
    rows = git_output(root, "ls-remote", "--exit-code", "origin", ref, f"{ref}^{{}}").splitlines()
    refs = dict((name, sha) for sha, name in (row.split("\t", 1) for row in rows))
    if ref not in refs or refs.get(f"{ref}^{{}}", refs[ref]) != head:
        raise ValueError(f"Remote tag {tag} no longer points at {head}")


def verify_receipt_digest(
    *,
    repo: str,
    release_id: int,
    head: str,
    version: str,
    expected_receipt_sha256: str,
    receipt_out: Path | None = None,
    release_binding_out: Path | None = None,
    expected_binding: dict[str, Any] | None = None,
) -> str:
    """Revalidate the published release and its candidate before handing off the verified receipt."""
    if not re.fullmatch(r"[0-9a-f]{64}", expected_receipt_sha256):
        raise ValueError(f"Invalid expected receipt SHA-256: {expected_receipt_sha256!r}")
    release = fetch_release_by_id(repo, release_id)
    if release.get("id") != release_id:
        raise ValueError(f"Expected release ID {release_id}, got {release.get('id')!r}")
    if release.get("draft") is not False:
        raise ValueError(f"Release {release_id} must be published")
    if release.get("tag_name") != f"v{version}":
        raise ValueError(f"Release {release_id} tag does not match v{version}")
    if release.get("target_commitish") != head:
        raise ValueError(f"Release {release_id} target_commitish does not match {head}")
    updated_at = release.get("updated_at")
    if not isinstance(updated_at, str) or not updated_at:
        raise ValueError(f"Release {release_id} is missing its update timestamp")
    assets = _release_assets(release, release_id)
    if missing := sorted(set(REQUIRED_RELEASE_ASSETS) - assets.keys()):
        raise ValueError(f"Release {release_id} is missing required assets: {missing}")
    binding = _release_binding(release, assets)
    # Binding             Final authorization check
    # Release identity    Event ID, tag, SHA, published state and original updated_at.
    # Required assets     Original receipt asset ID.
    # Receipt bytes       Downloaded bytes match the candidate-ci digest and the G5 input.
    # Candidate CI        Receipt run ID, green status and current attempt.
    # Remote tag          Current peeled tag points at the head.
    # Snapshot boundary   Reread release metadata and IDs after checking byte and remote facts.
    if expected_binding is not None and binding != expected_binding:
        raise ValueError(f"Published release {release_id} metadata or required assets changed during verification")
    receipt_raw = download_release_asset(repo, assets[RECEIPT_ASSET_NAME])
    actual = hashlib.sha256(receipt_raw).hexdigest()
    if actual != expected_receipt_sha256:
        raise ValueError(f"Staged receipt SHA-256 {actual} != expected {expected_receipt_sha256}")
    receipt = decode_receipt(receipt_raw)
    if receipt["head"] != head or receipt["version"] != version:
        raise ValueError(f"Receipt does not match release v{version} at {head}")
    _verify_receipt_run(repo, receipt)
    if expected_binding is not None:
        verify_remote_tag(Path.cwd(), f"v{version}", head)
    verify_release_binding(repo, release_id, binding)
    if receipt_out is not None:
        receipt_out.write_bytes(receipt_raw)
    if release_binding_out is not None:
        release_binding_out.write_bytes(canonical_json(binding))
    return actual


def verify_staged_draft(
    *,
    repo: str,
    release_id: int,
    head: str,
    root: Path,
    out_dir: Path,
    base_sha: str | None = None,
    base_tag: str | None = None,
    expected_tag: str | None = None,
    prepared_raw: str | None = None,
    verify_floor: bool = False,
    expected_receipt_sha256: str | None = None,
    draft_snapshot: DraftReleaseSnapshot | None = None,
) -> dict[str, Any]:
    release = draft_snapshot.release if draft_snapshot is not None else fetch_release_by_id(repo, release_id)
    if release.get("target_commitish") != head:
        raise ValueError(f"Draft target_commitish {release.get('target_commitish')!r} != dispatched SHA {head!r}")
    if expected_tag and release.get("tag_name") != expected_tag:
        raise ValueError(f"Draft tag_name {release.get('tag_name')!r} != {expected_tag!r}")
    assets = _release_assets(release, release_id)
    missing = [name for name in REQUIRED_RELEASE_ASSETS if name not in assets]
    if missing:
        raise ValueError(f"Draft release {release_id} is missing required assets: {missing}")
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt_raw = _read_release_asset(repo, RECEIPT_ASSET_NAME, assets, draft_snapshot)
    actual_receipt_sha256 = hashlib.sha256(receipt_raw).hexdigest()
    if expected_receipt_sha256 is not None and actual_receipt_sha256 != expected_receipt_sha256:
        raise ValueError(
            f"Staged receipt SHA-256 {actual_receipt_sha256} != expected {expected_receipt_sha256}"
        )
    (out_dir / RECEIPT_ASSET_NAME).write_bytes(receipt_raw)
    receipt = decode_receipt(receipt_raw)
    prep_raw = os.environ.get(PREPARED_NAME, "") if prepared_raw is None else prepared_raw
    if base_sha is not None:
        resolved_base_tag = base_tag or f"v{receipt['version']}"
        resolved_base_sha = base_sha
    else:
        published_at = release.get("published_at") if release.get("draft") is False else None
        resolved_base_tag, resolved_base_sha = classification_base_for_tag(
            root, repo, tag=f"v{receipt['version']}", published_at=published_at,
        )
    verified = verify_release_receipt(
        receipt_raw,
        root=root,
        head=head,
        base_sha=resolved_base_sha,
        expected_candidate=receipt["candidate"],
        prepared_raw=prep_raw,
    )
    if verify_floor:
        verify_classification_floor(
            root,
            base_tag=resolved_base_tag,
            head=head,
            candidate_version=verified["version"],
            tier=verified["tier"],
            labels=verified["classification"]["labels"],
        )
    return verified


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo")
    parser.add_argument("--commit")
    parser.add_argument("--require-on-main", action="store_true",
                        help="Require the commit on the first-parent history of origin/main before selecting CI")
    plan_source = parser.add_mutually_exclusive_group()
    plan_source.add_argument("--shard-plan", type=Path, default=None)
    plan_source.add_argument("--candidate-root", type=Path, help="candidate checkout supplying the shard plan")
    parser.add_argument("--version", default=None)
    parser.add_argument("--expected-before", default=None)
    parser.add_argument("--plan-pypi-upload", type=Path, default=None)
    parser.add_argument("--upload-dir", type=Path, default=None)
    parser.add_argument("--verify-draft-id", type=int, default=None)
    parser.add_argument("--draft-out", type=Path, default=None)
    parser.add_argument("--draft-snapshot", type=Path, default=None)
    parser.add_argument("--draft-snapshot-sha256", default=None)
    parser.add_argument("--release-id", type=int, default=None)
    parser.add_argument("--candidate-out", type=Path, default=None)
    parser.add_argument("--verify-ci-reports", type=Path, default=None)
    parser.add_argument("--required-cases", type=Path, help="required release cases from the candidate checkout")
    parser.add_argument("--candidate-state", type=Path, default=None)
    parser.add_argument("--expected-receipt-sha256", default=None)
    parser.add_argument("--verify-receipt-digest", default=None)
    parser.add_argument("--receipt-out", type=Path, help="write the verified receipt bytes after checking their digest")
    parser.add_argument("--release-binding-out", type=Path, help="write the verified published release binding")
    parser.add_argument("--verify-release-binding", type=Path, help="recheck all bindings before exporting the upload decision")
    parser.add_argument("--verified-receipt", type=Path, help="receipt bytes used by G5, required for the final recheck")
    parser.add_argument("--verify-classification", action="store_true")
    parser.add_argument("--base-tag", default=None)
    parser.add_argument("--tier", type=int, default=None)
    args = parser.parse_args()
    shard_plan = args.candidate_root / SHARD_PLAN_REL if args.candidate_root is not None else args.shard_plan
    source: TreeSource | None = None
    try:
        if args.plan_pypi_upload is not None:
            if not args.version or args.upload_dir is None:
                raise ValueError("--plan-pypi-upload requires --version and --upload-dir")
            files = plan_pypi_upload(args.plan_pypi_upload, version=args.version)
            args.upload_dir.mkdir(parents=True, exist_ok=True)
            for path in files:
                shutil.copy2(path, args.upload_dir / path.name)
            print(f"has-files={'true' if files else 'false'}")
            return
        if args.verify_ci_reports is not None:
            if not args.commit or args.candidate_state is None or args.required_cases is None:
                raise ValueError("--verify-ci-reports requires --commit, --candidate-state and --required-cases")
            topology = _resolve_commit_topology(Path.cwd(), args.commit, shard_plan)
            cases_sha256 = _protected_candidate_digest(Path.cwd(), args.commit, REQUIRED_CASES_REL)
            if not args.required_cases.is_file():
                raise CandidateVerificationError("candidate_topology_required", "Missing protected required release cases.")
            if hashlib.sha256(args.required_cases.read_bytes()).hexdigest() != cases_sha256:
                raise CandidateVerificationError("candidate_topology_mismatch",
                                                 "Required release cases differ from the protected candidate manifest.")
            try:
                state = json.loads(args.candidate_state.read_bytes())
            except ValueError as exc:
                raise CandidateVerificationError("report_provenance_mismatch", "Invalid candidate state JSON.") from exc
            if not isinstance(state, dict):
                raise CandidateVerificationError("report_provenance_mismatch", "Candidate state must be a JSON object.")
            verify_ci_reports(
                args.verify_ci_reports,
                head=args.commit,
                receipt=state.get("receipt"),
                job_attempts=state.get("job_attempts"),
                shard_attempts=state.get("shard_attempts"),
                required_cases=args.required_cases,
                topology=topology,
            )
            return
        if args.verify_receipt_digest is not None:
            if not args.repo or args.release_id is None or not args.commit or not args.version:
                raise ValueError("--verify-receipt-digest requires --repo, --release-id, --commit and --version")
            verify_receipt_digest(
                repo=args.repo,
                release_id=args.release_id,
                head=args.commit,
                version=args.version,
                expected_receipt_sha256=args.verify_receipt_digest,
                receipt_out=args.receipt_out,
                release_binding_out=args.release_binding_out,
            )
            return
        if args.verify_release_binding is not None:
            if (not args.repo or args.release_id is None or not args.commit or not args.version
                    or args.verified_receipt is None or not args.expected_receipt_sha256):
                raise ValueError("--verify-release-binding requires repo, release ID, commit, version and the verified receipt")
            binding = json.loads(args.verify_release_binding.read_bytes())
            if hashlib.sha256(args.verified_receipt.read_bytes()).hexdigest() != args.expected_receipt_sha256:
                raise ValueError("G5 receipt bytes differ from the verified receipt digest")
            verify_receipt_digest(repo=args.repo, release_id=args.release_id, head=args.commit, version=args.version,
                                  expected_receipt_sha256=args.expected_receipt_sha256, expected_binding=binding)
            return
        draft_snapshot = None
        release_id = args.verify_draft_id if args.verify_draft_id is not None else args.release_id
        if release_id is not None and (
            os.environ.get("GITHUB_EVENT_NAME") == DISPATCH
            or args.draft_snapshot is not None
            or args.draft_snapshot_sha256 is not None
        ):
            if args.draft_snapshot is None or not args.draft_snapshot_sha256 or not args.version:
                raise ValueError("Draft verification requires --draft-snapshot and --draft-snapshot-sha256 with --version")
            draft_snapshot = decode_draft_snapshot(
                args.draft_snapshot.read_bytes(), expected_sha256=args.draft_snapshot_sha256,
                release_id=release_id, expected_tag=f"v{args.version}",
                run_id=os.environ.get("GITHUB_RUN_ID", ""),
                run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""),
                updated_at=os.environ.get("DRAFT_SNAPSHOT_UPDATED_AT", ""),
            )
        if args.verify_draft_id is not None:
            if not args.repo or not args.commit or args.draft_out is None:
                raise ValueError("--verify-draft-id requires --repo, --commit, and --draft-out")
            verify_staged_draft(repo=args.repo, release_id=args.verify_draft_id, head=args.commit,
                                root=Path.cwd(), out_dir=args.draft_out,
                                expected_tag=f"v{args.version}" if args.version else None,
                                prepared_raw=os.environ.get(PREPARED_NAME, ""),
                                verify_floor=args.verify_classification,
                                expected_receipt_sha256=args.expected_receipt_sha256,
                                draft_snapshot=draft_snapshot)
            return
        if args.verify_classification:
            if not args.base_tag or not args.commit or not args.version or args.tier is None:
                raise ValueError("--verify-classification requires --base-tag, --commit, --version, and --tier")
            verify_classification_floor(Path.cwd(), base_tag=args.base_tag, head=args.commit,
                                        candidate_version=args.version, tier=args.tier, labels=[])
            return
        if not args.repo or not args.commit:
            raise ValueError("--repo and --commit are required")
        if args.require_on_main:
            require_on_main(Path.cwd(), args.commit)
        topology = _resolve_commit_topology(Path.cwd(), args.commit, shard_plan)
        if args.release_id is not None:
            selected = select_receipt_candidate(
                repo=args.repo,
                release_id=args.release_id,
                head=args.commit,
                root=Path.cwd(),
                topology=topology,
                version=args.version,
                prepared_raw=os.environ.get(PREPARED_NAME, ""),
                draft_snapshot=draft_snapshot,
            )
            if args.candidate_out is not None:
                candidate = selected["receipt"]["candidate"]
                tree_source = candidate.get("tree_source")
                history = candidate_shard_history(
                    args.repo, candidate["run_id"], tree_source["tested"] if tree_source else args.commit,
                    topology.plan, pr_tree=tree_source is not None,
                )
                selected["shard_attempts"] = {
                    cell: {name: sorted(attempts) for name, attempts in history(cell, limit).items()}
                    for cell, merge_job in topology.merge_cells.items()
                    if (limit := selected["job_attempts"][merge_job]) > 1
                }
                args.candidate_out.parent.mkdir(parents=True, exist_ok=True)
                args.candidate_out.write_text(json.dumps(selected), encoding="utf-8")
            run_id = int(selected["run_id"])
            receipt_sha256 = str(selected["receipt_sha256"])
            source = selected["receipt"]["candidate"].get("tree_source")
        else:
            run_id = find_candidate_run(args.repo, args.commit, root=args.candidate_root or Path.cwd(),
                                        topology=topology, version=args.version, expected_before=args.expected_before)
            receipt_sha256 = None
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"run-id={run_id}")
    print(f"run-url=https://github.com/{args.repo}/actions/runs/{run_id}")
    if receipt_sha256 is not None:
        print(f"receipt-sha256={receipt_sha256}")
        print(f"tested-sha={source['tested'] if source else args.commit}")
    if source is not None:
        print("report-artifact-ids=" + ",".join(str(value) for value in source["artifacts"].values()))


if __name__ == "__main__":
    main()
