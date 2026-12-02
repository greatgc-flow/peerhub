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
from pathlib import Path
from shutil import rmtree
from tempfile import NamedTemporaryFile
from typing import Any, Protocol, cast
from urllib.parse import quote
from uuid import uuid4
from xml.etree.ElementTree import ParseError

import psutil
from filelock import FileLock

from tools.ci_platform import version_changed
from tools.live_gate import EVIDENCE_DIR, ROOT, STAGES, checkpoint_evidence, evidence_json_name, file_digest
from tools.release_ci import BRANCH, DISPATCH, REPORT_PATTERN, REQUIRED_JOBS, WORKFLOW, candidate_runs_endpoint, is_candidate_run
from tools.release_evidence import RELEASE_POLICY_REL, candidate_ci_errors, source_binding_errors, source_version
from tools.release_notes import release_notes

JUNIT_NAMES = tuple(name for _, _, name in STAGES)
POLL_SECONDS = 10
PUSH_DISCOVERY_POLLS = 3
LIVE_WAIT_SECONDS = 1
LIVE_STOP_SECONDS = 30
RETRY_POLLS = 18
DRAFT_READ_POLLS = 6
DRAFT_READ_SECONDS = 5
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


def retry_is_safe(jobs: dict[str, str]) -> bool:
    """Recognize the matrix cancellation eligible for a failed-only rerun."""
    cells = {jobs.get(name) for name in REQUIRED_JOBS - {"ci-pass"}}
    return ("cancelled" in cells and cells <= {"success", "cancelled", "skipped"}
            and jobs.get("ci-pass") in {"failure", "success", "skipped"}
            and all(conclusion in {"success", "skipped"}
                    for name, conclusion in jobs.items() if name not in REQUIRED_JOBS))


class FlowError(Exception):
    pass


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


class ReleaseFlow:
    def __init__(self, version: str, root: Path, runner: Runner, sleep: Callable[[float], None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.version = version
        self.tag = f"v{version}"
        self.root = root
        self.evidence_dir = root / EVIDENCE_DIR.relative_to(ROOT)
        self.state_path = self.evidence_dir.with_name("release-flow") / f"state-{version}.json"
        self.lock_path = self.state_path.with_name(f"lock-{version}")
        self.live_checkpoint = self.state_path.with_name(f"live-{version}.json")
        self.live_log = self.evidence_dir / "release-flow-live.log"
        self.run = runner
        self.sleep = sleep
        self.clock = clock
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
        return self.run(["gh", "api", "--hostname", "github.com", *flags, path], cwd=self.root)

    def api_bytes(self, endpoint: str, *flags: str) -> bytes:
        return self.checked(self.api_request(f"repos/{self.repo}/{endpoint}", *flags))

    def api(self, endpoint: str, *flags: str) -> Any:
        return json.loads(self.api_bytes(endpoint, *flags))

    def check_checkout(self) -> None:
        if self.git("status", "--porcelain", "--untracked-files=all"):
            raise FlowError("working tree is dirty")
        if (current := self.git("rev-parse", "HEAD")) != self.head:
            raise FlowError(f"checkout HEAD changed to {current}; expected {self.head}")

    def fetch_main(self) -> None:
        self.git("fetch", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}", "--tags")

    def check_main(self) -> None:
        # The full ref name: a local branch or tag called origin/main must not shadow the fetched remote-tracking ref.
        ref = f"refs/remotes/origin/{BRANCH}"
        if (remote := self.git("rev-parse", "--verify", f"{ref}^{{commit}}")) != self.head:
            raise FlowError(f"origin/{BRANCH} is {remote}; expected HEAD {self.head}")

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
        recorded = None
        if len(ids) <= 1 and release_id is not None:
            recorded = self.release_by_id(release_id)
            ids.add(release_id)
        if len(ids) > 1:
            raise FlowError(f"multiple GitHub releases match {self.tag}: {', '.join(map(str, sorted(ids)))}")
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
            if not resume or draft.get("draft") is not True:
                raise FlowError(f"release {self.tag} already exists")
            if draft.get("target_commitish") != self.head:
                raise FlowError(f"draft {self.tag} target {draft.get('target_commitish')!r} differs from HEAD {self.head}")
        elif create_sent:
            raise FlowError(f"draft creation may have reached GitHub; check the GitHub releases page for {self.tag} "
                            f"(https://github.com/{self.repo}/releases). If no release exists, set \"create_sent\" "
                            f"to false in {self.state_path} and resume")
        return draft

    def preflight(self, resume: bool) -> dict[str, Any] | None:
        self.fetch_main()
        self.head = self.git("rev-parse", "HEAD")
        if not re.fullmatch(r"[0-9a-f]{40}", self.head):
            raise FlowError(f"expected a full HEAD SHA, got {self.head!r}")
        self.check_checkout()
        self.check_main()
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
        release_id = None
        create_sent = False
        if self.state_path.is_file():
            stored = json.loads(self.state_path.read_text(encoding="utf-8"))
            value = stored.get("release_id")
            if value is not None:
                release_id = positive_id(value, "state release")
            create_sent = stored.get("create_sent", False)
        return self.check_existing(resume, release_id, create_sent=create_sent)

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
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.state_path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write((json.dumps(asdict(state), indent=2) + "\n").encode("utf-8"))
            temporary.replace(self.state_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def ci_run(self, run_id: int, *, event: str | None = None) -> dict[str, Any]:
        row = self.api(f"actions/runs/{run_id}")
        if row["head_sha"] != self.head:
            raise FlowError(f"CI run {run_id} head SHA {row['head_sha']} differs from HEAD {self.head}")
        if event is not None and row["event"] != event:
            raise FlowError(f"CI run {run_id} event {row['event']!r}; expected {event}")
        if (row["id"] != run_id or row["head_branch"] != BRANCH
                or row["path"].partition("@")[0] != f".github/workflows/{WORKFLOW}"
                or not is_candidate_run(row, self.repo, self.head)):
            raise FlowError(f"CI run {run_id} identity mismatch for {self.repo} {WORKFLOW} on {BRANCH}")
        return row

    def dispatch(self) -> int:
        self.fetch_main()
        self.check_main()
        output = self.checked(self.gh("workflow", "run", WORKFLOW, "--ref", BRANCH, "-f", "full_matrix=true"))
        lines = output.decode("utf-8", errors="replace").replace("\r", "")
        urls = re.findall(rf"^https://github\.com/{re.escape(self.repo)}/actions/runs/([1-9][0-9]*)[ \t]*$",
                          lines.strip(), re.IGNORECASE | re.MULTILINE)
        if len(urls) != 1:
            raise FlowError(f"gh workflow run did not return a single CI run URL for {self.repo}. "
                            "Check whether it dispatched and use a GitHub CLI that prints the run URL.")
        run_id = int(urls[0])
        self.fetch_main()
        self.check_main()
        self.ci_run(run_id, event=DISPATCH)
        return run_id

    def select_ci(self, explicit_run: int | None) -> State:
        if explicit_run is not None:
            return State(self.head, explicit_run, initial_ci_attempt=self.ci_run(explicit_run)["run_attempt"])
        if not version_changed(f"{self.head}^", self.head, repo=self.root):
            return State(self.head, self.dispatch())
        for poll in range(PUSH_DISCOVERY_POLLS):
            pages = self.api(candidate_runs_endpoint(self.head), "--paginate", "--slurp")
            pushes = [row for page in pages for row in page["workflow_runs"]
                      if row.get("event") == "push" and is_candidate_run(row, self.repo, self.head)]
            for row in pushes:
                run_id = row["id"]
                run = self.ci_run(run_id, event="push")
                attempt = run["run_attempt"]
                if run["status"] == "completed":
                    jobs = self.jobs(run_id, attempt)
                    if not (REQUIRED_JOBS - {"ci-pass"}) & jobs.keys():
                        # Ordinary push CI (including runs from before push routing).
                        continue
                return State(self.head, run_id, initial_ci_attempt=attempt)
            if pushes:
                break
            if poll + 1 < PUSH_DISCOVERY_POLLS:
                self.sleep(POLL_SECONDS)
        return State(self.head, self.dispatch())

    def jobs(self, run_id: int, attempt: int) -> dict[str, str]:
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
            if REQUIRED_JOBS <= latest.keys():
                break
        return latest

    def wait_for_ci(self, state: State, check_live: Callable[[], None] | None = None) -> int:
        run_id = state.ci_run_id
        waiting_for_retry = 0
        while True:
            if check_live is not None:
                check_live()
            row = self.ci_run(run_id)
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
                jobs = self.jobs(run_id, attempt)
                missing = REQUIRED_JOBS - jobs.keys()
                green = not missing and all(jobs[name] == "success" for name in REQUIRED_JOBS)
                if row["conclusion"] == "success" and green:
                    self.verify_ci_reports(run_id)
                    print(f"CI run {run_id} is green on {self.head}.", flush=True)
                    return attempt
                problems = [f"{name}={conclusion}" for name, conclusion in sorted(jobs.items())
                            if conclusion != "success"]
                problems.extend(f"{name}=missing" for name in sorted(missing))
                detail = ", ".join(problems) or "all reported jobs succeeded"
                if (row["conclusion"] not in {"failure", "cancelled"} or state.retry_requested
                        or missing or not retry_is_safe(jobs)):
                    raise FlowError(f"CI run {run_id} attempt {attempt} concluded {row['conclusion']}: {detail}")
                latest = self.ci_run(run_id)
                if latest["run_attempt"] != attempt or latest["status"] != "completed":
                    raise FlowError(f"CI run {run_id} changed before retry: attempt {latest['run_attempt']}, "
                                    f"status {latest['status']}")
                print(f"WARNING: rerunning failed jobs ONCE for CI run {run_id}: {detail}", flush=True)
                self.checked(self.gh("run", "rerun", str(run_id), "--failed"))
                state.retry_requested = True
                self.save_state(state)
            elif row["status"] not in {"queued", "in_progress", "requested", "waiting", "pending"}:
                raise FlowError(f"CI run {run_id} has unknown status {row['status']!r}")
            self.sleep(POLL_SECONDS)

    def verify_ci_reports(self, run_id: int) -> None:
        parent = self.state_path.parent.resolve()
        directory = parent / f"candidate-ci-{run_id}-{uuid4().hex}"
        directory.mkdir(mode=0o750)
        try:
            self.checked(self.gh("run", "download", str(run_id), "--pattern", REPORT_PATTERN, "--dir", str(directory)))
            errors = candidate_ci_errors(directory, self.head, self.root / RELEASE_POLICY_REL, repo_root=self.root)
            if errors:
                raise FlowError(f"CI run {run_id} has invalid candidate evidence:\n" + "\n".join(errors))
        finally:
            if directory.resolve() == directory:
                rmtree(directory)

    def digest(self, name: str) -> str:
        path = self.evidence_dir / name
        if not path.is_file():
            raise FlowError(f"evidence file missing: {name}")
        return file_digest(path)

    def start_live(self, resume: bool) -> LiveProcess:
        self.check_checkout()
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
        evidence = checkpoint_evidence(self.live_checkpoint, self.evidence_dir, self.evidence_dir,
                                       self.head, self.version, self.root / RELEASE_POLICY_REL)
        if not set(JUNIT_NAMES) <= evidence.keys():
            raise FlowError("live gate did not complete all three stages")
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
                                           self.head, self.root / RELEASE_POLICY_REL):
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
        self.ci_run(state.ci_run_id)
        if state.live_status == "passed":
            self.check_hashes(state)
        elif state.live_status not in {"pending", "running", "failed"} or state.evidence_sha256:
            raise FlowError(f"state has invalid live gate status or evidence: {state.live_status!r}")
        elif self.live_checkpoint.exists():
            checkpoint_evidence(self.live_checkpoint, self.evidence_dir, self.evidence_dir,
                                self.head, self.version, self.root / RELEASE_POLICY_REL)
        return state

    def validate(self, state: State, ci_first: bool, *, resume: bool = False) -> int:
        attempt = self.wait_for_ci(state) if ci_first else None
        live: LiveProcess | None = None
        try:
            state.live_status = "running"
            self.save_state(state)
            process = self.start_live(resume)
            live = process

            def collect(returncode: int) -> None:
                state.evidence_sha256 = self.live_evidence(returncode)
                state.live_status = "passed"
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
                    self.save_state(state)
            if not isinstance(exc, (Exception, KeyboardInterrupt)):
                raise FlowError(f"live validation interrupted ({type(exc).__name__})") from exc
            raise

    def asset_mismatch(self, asset: dict[str, Any], digest: str) -> str | None:
        name = asset["name"]
        if asset.get("state") != "uploaded":
            return f"{name} has upload state {asset.get('state')!r}"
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

    def prepare_draft(self, state: State, resume: bool, attempt: int) -> None:
        self.fetch_main()
        self.check_checkout()
        self.check_main()
        current = self.ci_run(state.ci_run_id)
        if current["run_attempt"] != attempt or current["status"] != "completed" or current["conclusion"] != "success":
            raise FlowError(f"CI run {state.ci_run_id} changed after verification of attempt {attempt}")
        draft = self.check_existing(resume, state.release_id, create_sent=state.create_sent)
        if draft is None:
            notes_path = self.evidence_dir / "notes.md"
            notes_path.write_bytes(self.notes().encode("utf-8"))
            names = self.check_hashes(state)
            # Record the intent before sending a request whose outcome may be unknown.
            state.create_sent = True
            self.save_state(state)
            created = self.api("releases", "--method", "POST", "-f", f"tag_name={self.tag}",
                               "-f", f"target_commitish={self.head}", "-f", f"name={self.tag}",
                               "-F", "draft=true", "-F", f"body=@{notes_path}")
            release_id = positive_id(created.get("id"), "created release")
            self.record_release_id(state, release_id)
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
            self.repair_draft(draft, release_id, state, self.check_hashes(state))
        self.check_remote_tag()
        print(f"Publish the verified draft manually:\ngh release edit {self.tag} --draft=false --repo github.com/{self.repo}")
        print(f"After the publish workflow succeeds, verify PyPI with a clean install of peerhub=={self.version}.")


def main(argv: list[str] | None = None, *, runner: Runner = run, root: Path = ROOT,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="command", required=True).add_parser("run")
    command.add_argument("--version", required=True, metavar="X.Y.Z")
    command.add_argument("--dry-run", action="store_true", help="print the plan without executing it")
    command.add_argument("--ci-run-id", type=int, help="use an exact-HEAD main CI run, such as a recovery dispatch")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true", help="reuse recorded CI and evidence and repair partial draft uploads")
    mode.add_argument("--ci-first", action="store_true", help="wait for green matrix CI before spending provider quota")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        command.error("--version must be X.Y.Z")
    if args.ci_run_id is not None and (args.ci_run_id < 1 or args.resume):
        command.error("--ci-run-id must be positive and cannot be combined with --resume")
    if args.dry_run:
        print(f"1. Fetch origin and preflight v{args.version} on clean origin/{BRANCH}.")
        if args.resume:
            print("2. Validate the recorded SHA, CI run, and completed live evidence hashes.")
            print("3. Wait for the recorded CI matrix and run any remaining live stages.")
        else:
            print(f"2. Bind CI run {args.ci_run_id} to HEAD." if args.ci_run_id is not None else
                  f"2. Reuse the main-push candidate matrix or dispatch {WORKFLOW} with full_matrix=true on HEAD.")
            print("3. Wait for green CI, then run the live gate."
                  if args.ci_first else "3. Wait for CI while the local live gate runs.")
        print("4. Prepare and verify the draft. Publishing is manual.")
        return 0
    flow = ReleaseFlow(args.version, root, runner, sleep, clock)
    try:
        with flow.lock():
            draft = flow.preflight(args.resume)
            if args.resume:
                state = flow.resume_state()
                if draft is not None and state.release_id is None:
                    flow.record_release_id(state, positive_id(draft["id"], "GitHub release"))
                attempt = (flow.wait_for_ci(state) if state.live_status == "passed"
                           else flow.validate(state, ci_first=True, resume=True))
            else:
                state = flow.select_ci(args.ci_run_id)
                flow.live_checkpoint.unlink(missing_ok=True)
                flow.save_state(state)
                print(f"Bound CI run {state.ci_run_id} to {state.head}.", flush=True)
                attempt = flow.validate(state, args.ci_first)
            flow.prepare_draft(state, args.resume, attempt)
    except (FlowError, OSError, ValueError, KeyError, TypeError, AttributeError, ParseError, subprocess.SubprocessError) as exc:
        print(f"Release flow stopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Release flow interrupted.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
