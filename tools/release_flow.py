"""Prepare, verify and publish a GitHub release from merged main."""
from __future__ import annotations

import argparse
import hashlib
import inspect
import io
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from shutil import rmtree, which
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any, Literal, Protocol
from urllib.parse import quote
from uuid import uuid4
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

import psutil
from filelock import FileLock
from packaging.specifiers import Specifier
from packaging.version import InvalidVersion, Version

from peerhub.cli import update
from peerhub.core.shell import format_shell_command
from peerhub.extensions.liveness import ORPHAN_RUNNING, PROCESSES_DEAD
from tools.ci_platform import version_changed
from tools import prerelease_check, release_ci, release_classify, release_receipt
from tools.lint_changelog import FRAGMENT_DIR, fragment_bullets, is_fragment_path
from tools.release_ci import BRANCH, DISPATCH, REPORT_PATTERN, REQUIRED_JOBS, WORKFLOW, candidate_runs_endpoint, is_candidate_run
from tools.release_evidence import (
    RELEASE_POLICY_REL, VERSION_FILE, candidate_ci_errors, parse_source_version, source_version, verify_g3_capture,
)
from tools.release_notes import release_notes

ROOT = Path(__file__).resolve().parents[1]
POLL_SECONDS = 10
PUSH_DISCOVERY_POLLS = 3
PUSH_ROUTE_POLL_SECONDS = 60
PUSH_ROUTE_PROGRESS_SECONDS = 5 * 60
PUSH_ROUTE_WAIT_SECONDS = 30 * 60
DISPATCH_READ_POLLS = 6
ACTIVE_CI_STATUSES = {"queued", "in_progress", "requested", "waiting", "pending"}
RETRY_POLLS = 18
DRAFT_READ_POLLS = 6
DRAFT_READ_SECONDS = 5
FREEZE_NAME = "PEERHUB_RELEASE_FREEZE"
PREPARE_TITLE_PREFIX = "chore(release): prepare "
PUBLISH_WORKFLOW = "publish.yml"
PUBLISH_WAIT_SECONDS = 90 * 60
HOST_UPGRADE_PENDING_EXIT = 3
HOST_INSTALL_TIMEOUT_SECONDS = 300
HOST_INSTALL_LEASE_WAIT_SECONDS = 30
HOST_INSTALL_FIRST_ATTEMPT_HORIZON_SECONDS = HOST_INSTALL_LEASE_WAIT_SECONDS + HOST_INSTALL_TIMEOUT_SECONDS
HOST_INSTALL_RETRY_BUDGET_SECONDS = 180
HOST_INSTALL_RETRY_DELAYS = (5, 10, 20, 30)
HOST_INSTALL_OUTPUT_TAIL_LINES = 20
HOST_INSTALL_OUTPUT_TAIL_BYTES = 4096
HOST_UPGRADE_BLACKOUT = "08:35-09:30"

def _utcnow() -> datetime:
    return datetime.now(UTC)
CUT_PATHS = (VERSION_FILE, "docs/STATUS.md", "CHANGELOG.md")
LESSON_PATHS = ("peerhub/config_data/lessons.toml", "docs/lessons.md")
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

_PYRIGHT_SUMMARY = re.compile(r"([0-9]+) errors?, [0-9]+ warnings?, [0-9]+ informations?")
_PYTEST_COUNT = r"[0-9]+ (?:failed|passed|skipped|deselected|xfailed|xpassed|warnings?|errors?)"
_PYTEST_SUMMARY = re.compile(
    rf"({_PYTEST_COUNT}(?:, {_PYTEST_COUNT})*) in [0-9]+(?:\.[0-9]+)?s(?: \([0-9]+:[0-9]+:[0-9]+\))?"
)


def parse_tool_summary(tool: str, rc: int, text: str) -> Literal["passed", "failed", "unknown"]:
    """Classify captured output from an offline check using its final count lines."""
    if rc != 0:
        return "failed"
    if tool not in {"pytest", "pyright"}:
        return "unknown"

    pattern = _PYRIGHT_SUMMARY if tool == "pyright" else _PYTEST_SUMMARY
    summaries: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if tool == "pytest" and line.startswith("=") and line.endswith("="):
            line = line.strip("=").strip()
        if match := pattern.fullmatch(line):
            summaries.append(match[1])
    if len(summaries) != 1:
        return "unknown"

    if tool == "pyright":
        return "failed" if summaries[0].strip("0") else "passed"

    counts: dict[str, bool] = {}
    for item in summaries[0].split(", "):
        number, label = item.split()
        label = {"error": "errors", "warning": "warnings"}.get(label, label)
        if label in counts:
            return "unknown"
        counts[label] = bool(number.strip("0"))
    if counts.get("failed") or counts.get("errors"):
        return "failed"
    return "passed" if counts.get("passed") else "unknown"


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


class HostUpgradePending(FlowError):
    pass


class StaleRelease(FlowError):
    pass


class ReleaseNotFound(FlowError):
    pass


class StalePreparationCI(FlowError):
    pass


class UnpreparedCut(FlowError):
    pass


def lesson_content(source: str) -> dict[str, dict[str, Any]]:
    """Every catalog field except `updated`, by lesson ID."""
    return {row["id"]: {key: value for key, value in row.items() if key != "updated"}
            for row in tomllib.loads(source)["lessons"]}


def stamp_lessons(files: dict[str, str], version: str, ids: set[str]) -> dict[str, str]:
    """Write the release version into these lessons, in the catalog and in its generated reference."""
    # Per file: block boundary, lesson ID, the line to replace, where to add a missing one, and the new line.
    layouts = (
        (r"(?m)^(?=\[\[lessons\]\])", r'(?m)^id = "([^"]+)"', r"(?m)^updated = .*$",
         r'(?m)^id = "[^"]+"\n', f'updated = "{version}"'),
        (r"(?m)^(?=## )", r"\A## .*\(`([^`]+)`\)", r"(?m)^- Updated: .*$",
         r"(?m)^(?=- Keywords: )", f"- Updated: {version}"),
    )

    def stamp(block: str, line: str, anchor: str, new: str) -> str:
        text, found = re.subn(line, new, block, count=1)
        return text if found else re.sub(anchor, lambda match: f"{match[0]}{new}\n", block, count=1)

    stamped: dict[str, str] = {}
    for path, (boundary, ident, *rewrite) in zip(LESSON_PATHS, layouts):
        if path in files:
            stamped[path] = "".join(
                stamp(block, *rewrite) if (found := re.search(ident, block)) and found[1] in ids else block
                for block in re.split(boundary, files[path]))
    catalog = LESSON_PATHS[0]
    if catalog in files:
        # The text rewrite is proven by the parsed result: these lessons get the version and nothing else changes.
        expected = [{**row, "updated": version} if row["id"] in ids else row
                    for row in tomllib.loads(files[catalog])["lessons"]]
        try:
            actual = tomllib.loads(stamped[catalog])["lessons"]
        except tomllib.TOMLDecodeError:
            actual = []
        if actual != expected:
            bad = next((want["id"] for want, got in zip(expected, actual) if want != got), ", ".join(sorted(ids)))
            raise FlowError(f'cannot stamp lesson {bad}: write `updated = "..."` on its own line, and keep such a '
                            "line and [[lessons]] out of multi-line strings")
    return stamped


def preparation_files(files: dict[str, str], version: str, date: str,
                      lessons: set[str] | None = None) -> dict[str, str | None]:
    """The cut's changes. `lessons` names the lessons to stamp."""
    version_path, status_path, changelog_path = CUT_PATHS
    current = parse_source_version(files[version_path])
    if tuple(map(int, current.split("."))) > tuple(map(int, version.split("."))):
        raise FlowError(f"conflicting source version {current} for v{version}")
    status = files[status_path]
    headings = re.findall(r"^## Current source: v([0-9.]+)$", status, re.MULTILINE)
    if len(headings) != 1 or headings[0] not in {current, version}:
        raise FlowError(f"conflicting STATUS version for v{version}")
    changelog = files[changelog_path]
    sections = list(re.finditer(r"^## \[([^\]]+)\][^\n]*$", changelog, re.MULTILINE))
    versions = [match[1] for match in sections]
    if (not versions or versions[0] != "Unreleased" or versions.count("Unreleased") != 1
            or versions.count(version) > 1 or (version in versions and versions[1] != version)):
        raise FlowError(f"conflicting CHANGELOG sections for v{version}")
    unreleased = changelog[sections[0].end():sections[1].start() if len(sections) > 1 else len(changelog)].strip()
    fragments = []
    if version not in versions:
        fragments = sorted(path for path in files if is_fragment_path(path))
        try:
            bullets = "\n".join(fragment_bullets(path, files[path]) for path in fragments)
        except ValueError as exc:
            raise FlowError(str(exc)) from exc
        unreleased = "\n\n".join(part for part in (unreleased, bullets) if part)
    if version in versions:
        if unreleased:
            start = sections[1].end()
            end = sections[2].start() if len(sections) > 2 else len(changelog)
            existing = changelog[start:end].strip()
            body = "\n\n".join(part for part in (existing, unreleased) if part)
            changelog = changelog[:sections[0].end()] + "\n\n" + changelog[sections[1].start():start] + "\n\n" + body
            changelog += "\n\n" + files[changelog_path][end:] if end < len(files[changelog_path]) else "\n"
        elif not release_notes(changelog, version).strip():
            raise FlowError(f"empty release notes for v{version}")
    elif not unreleased:
        raise FlowError(f"no Unreleased changes to prepare for v{version}")
    else:
        tail = changelog[sections[1].start():] if len(sections) > 1 else ""
        changelog = changelog[:sections[0].end()] + f"\n\n## [{version}] - {date}\n\n{unreleased}\n"
        if tail:
            changelog += "\n" + tail
    version_text = re.sub(r"""^([ \t]*__version__\s*=\s*)(["'])([^"']+)(\2)""",
                          lambda match: f"{match[1]}{match[2]}{version}{match[2]}",
                          files[version_path], count=1, flags=re.MULTILINE)
    if parse_source_version(version_text) != version:
        raise FlowError("could not update the package version pin")
    status = re.sub(r"^## Current source: v[0-9.]+$", f"## Current source: v{version}",
                    status, count=1, flags=re.MULTILINE)
    updated = {version_path: version_text, status_path: status, changelog_path: changelog,
               **stamp_lessons(files, version, lessons or set())}
    return {path: data for path, data in updated.items() if data != files[path]} | dict.fromkeys(fragments)


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def passed_local_check(proof: dict[str, Any], head: str, name: str) -> bool:
    result = proof.get("checks", {}).get(name, {})
    digest = result.get("sha256")
    return (result.get("head") == head and result.get("outcome") == "passed"
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None)


def verify_preparation(proof: dict[str, Any], head: str) -> None:
    if proof.get("head") != head:
        raise FlowError("preparation head differs from the checked-out head")
    if not passed_local_check(proof, head, "cli-snapshot"):
        raise FlowError("missing successful head-bound preparation check cli-snapshot")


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


CommandResult = subprocess.CompletedProcess[bytes]


class Runner(Protocol):
    def __call__(self, cmd: list[str], *, cwd: Path, timeout: float | None = None) -> CommandResult: ...


PREPARED_KEEP = 4


def run(
    cmd: list[str], *, cwd: Path, timeout: float | None = None, env: Mapping[str, str] | None = None,
) -> CommandResult:
    return subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)


_PIP_VERBOSITY_ENV_VARS = frozenset({"PIP_QUIET", "PIP_VERBOSE"})


def _pip_install_env(environ: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in environ.items() if key.upper() not in _PIP_VERBOSITY_ENV_VARS}


def _run_with_env(runner: Runner, cmd: list[str], *, cwd: Path, timeout: float, env: dict[str, str]) -> CommandResult:
    params = inspect.signature(runner).parameters
    if "env" in params or any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()):
        return Any(runner)(cmd, cwd=cwd, timeout=timeout, env=env) if False else getattr(runner, "__call__")(
            cmd, cwd=cwd, timeout=timeout, env=env
        )
    return runner(cmd, cwd=cwd, timeout=timeout)


def _host_upgrade_blocked(command: str, processes: list[dict[str, Any]], resume: str) -> HostUpgradePending:
    blockers = ", ".join(f"PID {proc['pid']} {proc['command']}" for proc in processes)
    detail = f"blocking processes: {blockers}" if blockers else "Windows reported a sharing violation (WinError 32)"
    return HostUpgradePending(f"host upgrade pending ({detail}). After closing blockers from this installation, "
                              f"resume with:\n{resume}\nExact pip command:\n{command}")


_PEERHUB_ENTRY_POINT = re.compile(r"peerhub(?:\.exe|-script\.pyw?)?", re.IGNORECASE)
_PYTHON_IMAGE = re.compile(r"pythonw?(?:\d+(?:\.\d+)*)?(?:\.exe)?", re.IGNORECASE)


def _lease_python_script(argv: list[str]) -> str:
    args = iter(argv[1:])
    for arg in args:
        if arg.startswith(("-m", "-c")) or arg == "-":
            break
        if arg == "--":
            return next(args, "")
        if arg in ("-W", "-X", "--check-hash-based-pycs"):
            next(args, None)
        elif not arg.startswith("-"):
            return arg
    return ""


def _lease_process_blocker(pid: int, host_venv: Path) -> str | None:
    """Return a reason to defer, or None given evidence of a different installation."""
    try:
        proc = psutil.Process(pid)
        try:
            image = proc.exe()
        except psutil.AccessDenied:
            image = ""
        try:
            argv = proc.cmdline()
        except psutil.AccessDenied:
            argv = []

        paths = [image, *argv[:1]]
        # Only interpreter and entry-point paths identify the installation.
        if any(_PYTHON_IMAGE.fullmatch(Path(value).name) for value in paths):
            paths.append(_lease_python_script(argv))

        foreign = False
        for value in filter(None, paths):
            path = Path(value)
            if not path.is_absolute() and ("/" in value or "\\" in value):
                path = Path(proc.cwd()) / path
            if not path.is_absolute():
                continue
            # Keep the interpreter's containing venv even if it symlinks to base Python.
            directory = path.parent.resolve()
            resolved = path.resolve()
            if directory.is_relative_to(host_venv) or resolved.is_relative_to(host_venv):
                return "uses the host installation"
            if (_PEERHUB_ENTRY_POINT.fullmatch(resolved.name) or
                    (directory.name.lower() in ("scripts", "bin") and (directory.parent / "pyvenv.cfg").is_file())):
                foreign = True
        if not image or not argv:
            return "process paths are unreadable"
        if foreign:
            return None
    except psutil.NoSuchProcess:
        return "no longer exists"
    except (psutil.Error, OSError, RuntimeError, ValueError, OverflowError) as exc:
        return f"process lookup failed ({type(exc).__name__})"
    return "installation could not be determined"


def _lease_row_blocker(row: object, host_venv: Path, blocking_pids: set[int]) -> str | None:
    if not isinstance(row, dict):
        return "caller.ask_pid is missing or invalid"
    caller = row.get("caller")
    pid = caller.get("ask_pid") if isinstance(caller, dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return "caller.ask_pid is missing or invalid"
    if row.get("relation") == "other" and row.get("relation_basis") in ("host", "ns"):
        reason = "belongs to another host or PID namespace"
    elif row.get("state") in (PROCESSES_DEAD, ORPHAN_RUNNING):
        reason = "exited while the lease is active"
    elif pid in blocking_pids:
        reason = "uses the host installation"
    else:
        reason = _lease_process_blocker(pid, host_venv)
    return f"PID {pid} {reason}" if reason is not None else None


_PIP_INDEX_INFO = re.compile(
    r"Looking in indexes: .+|\[notice\] (?:A new release of pip is available: .+|To update, run: .+)"
)


_PIP_MUTATION_MARKER = "Installing collected packages"
_PIP_RETRYABLE_FAILURE = re.compile(
    r"No matching distribution found"
    r"|Could not find a version that satisfies"
    r"|NewConnectionError|MaxRetryError|ConnectTimeoutError|ReadTimeoutError"
    r"|Connection(?:Error|ResetError|RefusedError|AbortedError)"
    r"|RemoteDisconnected|IncompleteRead|ProtocolError|NameResolutionError"
    r"|Failed to establish a new connection|Temporary failure in name resolution"
    r"|Connection (?:aborted|reset|timed out)|Read timed out"
    r"|HTTP error 5[0-9]{2}\b|\bHTTP 5[0-9]{2}\b|\b5[0-9]{2} Server Error\b"
    r"|\b50[0234] (?:Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)\b"
)


def _stream_encoding(stream: Any) -> str:
    encoding = getattr(stream, "encoding", None)
    if isinstance(encoding, str) and encoding:
        try:
            "".encode(encoding)
            return encoding
        except LookupError:
            pass
    return "utf-8"


def _pip_output_tail(
    result: CommandResult,
    *,
    limit: int = HOST_INSTALL_OUTPUT_TAIL_LINES,
    max_bytes: int = HOST_INSTALL_OUTPUT_TAIL_BYTES,
    encoding: str | None = None,
) -> str:
    raw = b"\n".join(part for part in (result.stdout, result.stderr) if part)
    lines = [line.rstrip() for line in raw.decode("utf-8", errors="replace").splitlines() if line.strip()]
    text = "\n".join(lines[-limit:])
    if len(text) > max_bytes:
        text = text[-max_bytes:]
    target = encoding or "utf-8"
    if len(text.encode(target, errors="backslashreplace")) > max_bytes:
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi) // 2
            if len(text[mid:].encode(target, errors="backslashreplace")) <= max_bytes:
                hi = mid
            else:
                lo = mid + 1
        text = text[lo:]
    return text.lstrip("\n")


def _pip_mutated_venv(result: CommandResult) -> bool:
    raw = b"\n".join(part for part in (result.stdout, result.stderr) if part)
    return _PIP_MUTATION_MARKER in raw.decode("utf-8", errors="replace")


def _pip_failure_is_retryable(result: CommandResult, version: str) -> bool:
    if _pip_mutated_venv(result):
        return False
    if _pinned_distribution_missing(result, version):
        return True
    raw = b"\n".join(part for part in (result.stdout, result.stderr) if part)
    return _PIP_RETRYABLE_FAILURE.search(raw.decode("utf-8", errors="replace")) is not None


def _safe_print(text: object, *, file: Any = None, flush: bool = False) -> None:
    stream = sys.stdout if file is None else file
    rendered = str(text)
    encoding = _stream_encoding(stream) if getattr(stream, "encoding", None) else None
    if encoding:
        rendered = rendered.encode(encoding, errors="backslashreplace").decode(encoding)
    print(rendered, file=stream, flush=flush)


def _pinned_distribution_missing(result: CommandResult, version: str) -> bool:
    """Recognize pip's English resolution diagnostic for the requested pin alone."""
    output = b"\n".join((result.stderr or b"", result.stdout or b"")).decode("utf-8", errors="replace")
    lines = [line for line in output.splitlines() if line.strip() and not _PIP_INDEX_INFO.fullmatch(line)]
    pin = f"peerhub=={version}"
    missing = f"ERROR: No matching distribution found for {pin}"
    if lines == [missing]:
        return True
    if len(lines) != 2 or lines[1] != missing:
        return False
    summary = re.fullmatch(
        rf"ERROR: Could not find a version that satisfies the requirement {re.escape(pin)} \(from versions: ([^)]+)\)",
        lines[0],
    )
    if summary is None:
        return False
    if summary[1] == "none":
        return True
    target = Specifier(f"=={version}")
    try:
        candidates = [Version(candidate.strip()) for candidate in summary[1].split(",")]
    except InvalidVersion:
        return False
    return all(not target.contains(candidate, prereleases=True) for candidate in candidates)


@dataclass
class State:
    head: str
    ci_run_id: int
    retry_requested: bool = False
    initial_ci_attempt: int = 1
    release_id: int | None = None
    create_sent: bool = False
    candidate_branch: str = BRANCH
    candidate_path: Literal["pre_merge", "post_merge"] = "post_merge"
    report_sha256: dict[str, str] = field(default_factory=dict[str, str])
    staged_asset_id: int | None = None
    dry_run_id: int | None = None
    timings: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    tree_source: release_receipt.TreeSource | None = None


class ReleaseFlow:
    def __init__(self, version: str, root: Path, runner: Runner, sleep: Callable[[float], None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.version = version
        self.tag = f"v{version}"
        self.root = root
        self._sharded = (root / release_ci.SHARD_PLAN_REL).is_file() and source_version(root) == version
        self.state_path = root / ".peerhub" / "work" / "release-flow" / f"state-{version}.json"
        self.live_path = self.state_path.with_name(f"live-{version}.json")
        self.evidence_dir = self.state_path.with_name(f"evidence-{version}")
        self.lock_path = self.state_path.with_name(f"lock-{version}")
        self.intake_path = self.state_path.with_name(f"intake-{version}.json")
        self.freeze_path = self.state_path.with_name(f"freeze-{version}.json")
        self.run = runner
        self.sleep = sleep
        self.clock = clock
        self.utc_now = _utcnow
        self.host_python: Path | None = None
        self.g3_capture: Path | None = None
        self.g3_allowed_signers: Path | None = None
        self.checklist: Path | None = None
        self.repo: str
        self.head: str

    @staticmethod
    def checked(result: CommandResult) -> bytes:
        if result.returncode:
            detail = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace").strip()
            raise FlowError(f"{' '.join(result.args)} exited {result.returncode}" + (f": {detail}" if detail else ""))
        return result.stdout

    def git(self, *args: str) -> str:
        return self.checked(self.run(["git", *args], cwd=self.root)).decode("utf-8", errors="replace").strip()

    def gh(self, *args: str, cwd: Path | None = None) -> CommandResult:
        return self.run(["gh", *args, "--repo", f"github.com/{self.repo}"], cwd=cwd or self.root)

    def api_request(self, path: str, *flags: str) -> CommandResult:
        command = release_ci.github_api_command(path, *flags, hostname="github.com")
        if not release_ci.is_read_only_gh_api(path, flags):
            return self.run(command, cwd=self.root, timeout=60)  # never repeat a write
        return release_ci.retry_transient_gh(lambda: self.run(command, cwd=self.root, timeout=60), self.sleep)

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
        # Send the value as a request file: a large JSON body exceeds the Windows command-line limit.
        body = json.dumps({"name": name, "value": release_receipt.canonical_json(value).decode()}).encode()
        with TemporaryDirectory() as tmp:
            request = Path(tmp) / "variable.json"
            request.write_bytes(body)
            endpoint = f"repos/{self.repo}/actions/variables/{name}"
            result = self.api_request(endpoint, "-X", "PATCH", "--input", str(request))
            if isinstance(result, subprocess.CompletedProcess) and re.search(rb"HTTP 404|Not Found", result.stderr or b""):
                result = self.api_request(f"repos/{self.repo}/actions/variables", "-X", "POST", "--input", str(request))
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
                # A same-head merge must retain the open PR's binding.
                record["pr_ci"] = previous["pr_ci"]
            rows[head] = record
            # Keep the variable under the Actions size limit: retain the newest records only.
            keep = sorted(rows, key=lambda key: str(rows[key].get("prepared_at", "")), reverse=True)[:PREPARED_KEEP]
            rows = {key: rows[key] for key in rows if key in keep or key == head}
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
        raise ReleaseNotFound(f"draft verification failed: release ID {release_id} for {self.tag} is not readable")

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
        if recorded is not None:
            return recorded
        return self.release_by_id(next(iter(ids))) if ids else None

    def check_remote_tag(self) -> None:
        if self.git("ls-remote", "--tags", "origin", f"refs/tags/{self.tag}"):
            raise FlowError(f"remote tag {self.tag} already exists on origin")

    def checkout(self) -> None:
        self.fetch_main()
        self.head = self.git("rev-parse", "HEAD")
        if not release_receipt.is_commit_sha(self.head):
            raise FlowError(f"expected a full HEAD SHA, got {self.head!r}")
        self.check_checkout()
        self.repo = self.origin_repo()
        files = self.cut_files_at(self.head)
        if preparation_files(files, self.version, datetime.now(timezone.utc).date().isoformat()):
            raise UnpreparedCut(f"v{self.version} needs a release preparation PR")
        self._sharded = (self.root / release_ci.SHARD_PLAN_REL).is_file()

    def origin_repo(self) -> str:
        remote = self.git("remote", "get-url", "origin")
        match = re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
                             r"([\w.-]+/[\w.-]+?)(?:\.git)?/?", remote)
        if not match:
            raise FlowError("origin must point to a GitHub repository")
        return match[1]

    def cut_files_at(self, commit: str) -> dict[str, str]:
        names = self.git("ls-tree", "--name-only", "-z", "--end-of-options", f"{commit}^{{commit}}", "--",
                         f"{FRAGMENT_DIR}/", *LESSON_PATHS).split("\0")
        optional = [path for path in names if path in LESSON_PATHS or is_fragment_path(path)]
        return {path: self.checked(self.run(["git", *release_ci.git_show_args(commit, path)], cwd=self.root)).decode("utf-8")
                for path in (*CUT_PATHS, *optional)}

    def lessons_to_stamp(self, files: dict[str, str]) -> set[str]:
        """Lessons that are marked unreleased, new, or worded differently from the last release tag."""
        catalog = LESSON_PATHS[0]
        if catalog not in files:
            return set()
        intake = self.intake()
        try:
            raw = self.checked(self.run(["git", *release_ci.git_show_args(intake["base"], catalog)], cwd=self.root))
            released = lesson_content(raw.decode("utf-8"))
        except (FlowError, ValueError, KeyError, TypeError) as exc:
            raise FlowError(f"cannot read the lesson catalog of release {intake['base_tag']}: {exc}") from exc
        current = lesson_content(files[catalog])
        marked = {row["id"] for row in tomllib.loads(files[catalog])["lessons"] if row.get("updated") == "unreleased"}
        return marked | {ident for ident, content in current.items() if released.get(ident) != content}

    def post_json(self, endpoint: str, payload: dict[str, Any]) -> Any:
        path = self.state_path.parent / f"release-request-{uuid4().hex}.json"
        self.write_atomic(path, release_receipt.canonical_json(payload))
        try:
            return self.api(endpoint, "--method", "POST", "--input", str(path))
        finally:
            path.unlink(missing_ok=True)

    def verify_cut_commit(self, commit: str, *, source: str | None = None) -> None:
        source = source or commit
        tested = self.cut_files_at(source)
        match = re.search(rf"^## \[{re.escape(self.version)}\] - (\d{{4}}-\d{{2}}-\d{{2}})$",
                          tested["CHANGELOG.md"], re.MULTILINE)
        if not match:
            raise FlowError("preparation commit has no dated release section")

        def parent_of(head: str) -> str:
            parents = self.git("rev-list", "--parents", "-n", "1", head).split()
            if len(parents) != 2 or parents[0] != head:
                raise FlowError("preparation must contain a single release commit")
            release_ci.require_on_main(self.root, parents[1])
            return parents[1]

        base = parent_of(source)
        files = self.cut_files_at(base)
        fragments = {path: data for path, data in files.items() if is_fragment_path(path)}
        lessons = self.lessons_to_stamp(files)
        # Apply the original fragment and lesson sets to each parent so later edits and new ones carry forward.
        for head in dict.fromkeys((source, commit)):
            parent = base if head == source else parent_of(head)
            before = files if parent == base else self.cut_files_at(parent)
            after = tested if head == source else self.cut_files_at(head)
            cut = {path: before[path] for path in (*CUT_PATHS, *LESSON_PATHS) if path in before}
            expected = preparation_files(cut | fragments, self.version, match[1], lessons)
            changed = self.git("diff", "--no-renames", "--name-only", "-z", parent, head, "--").split("\0")
            updated = {path: data for path, data in (before | expected).items() if data is not None}
            if (not expected or set(changed) - {""} != expected.keys() or after != updated
                    or any(before.get(path) != data for path, data in fragments.items())):
                raise FlowError("preparation commit contains conflicting edits")

    def prepare_cut(self, *, abandon_stale: bool = False) -> None:
        state, release = self.release_state(abandon_stale=abandon_stale)
        if state is not None or release is not None:
            raise FlowError("release preparation conflicts with existing release state or a GitHub release")
        self.check_remote_tag()
        branch = f"rel/{self.version}-prepare"
        ref = f"refs/heads/{branch}"
        title = f"{PREPARE_TITLE_PREFIX}{self.tag}"
        owner = self.repo.split("/")[0]
        # The list endpoint reports merged PRs as closed without `merged`, so read each PR.
        pull_pages = self.api(
            f"pulls?state=all&base={BRANCH}&head={quote(f'{owner}:{branch}', safe='')}",
            "--paginate", "--slurp")
        pulls = [self.pr(row["number"]) for page in pull_pages for row in page]
        live = [row for row in pulls if row.get("merged") is True or row.get("state") == "open"]
        if len(live) > 1:
            raise FlowError("multiple preparation PRs for this version")
        pr = live[0] if live else None
        closed_pulls = len(pulls) > len(live)
        if pr is not None and pr.get("merged") is True:
            self.update_to_prepared_cut(pr)
            return
        rows = self.api(f"git/matching-refs/heads/{branch}")
        refs = [row for row in rows if row["ref"] == ref]
        if pr is None and closed_pulls:
            if not abandon_stale:
                raise FlowError("the preparation PR was closed before merge; use --abandon-stale to re-cut")
            # A closed PR without a readable head counts as matching, so an unknown branch is never reused.
            closed_heads = {(row.get("head") or {}).get("sha") for row in pulls if row not in live}
            if refs and (None in closed_heads or refs[0]["object"]["sha"] in closed_heads):
                raise FlowError("the closed preparation PR's branch still exists; refusing to re-cut")
        date = datetime.now(timezone.utc).date().isoformat()
        if refs:
            head = refs[0]["object"]["sha"]
            if not release_receipt.is_commit_sha(head) or (pr is not None and pr["head"]["sha"] != head):
                raise FlowError("preparation branch moved")
            self.git("fetch", "--no-tags", "origin", ref)
            self.verify_cut_commit(head)
        else:
            if pr is not None:
                raise FlowError("preparation PR has no source branch")
            self.check_main()
            base = self.head
            self.classify_head([], None)
            files = self.cut_files_at(base)
            changes = preparation_files(files, self.version, date, self.lessons_to_stamp(files))
            if not changes:
                raise FlowError("release preparation produced no changes")
            tree = self.post_json("git/trees", {
                "base_tree": self.git("rev-parse", f"{base}^{{tree}}"),
                "tree": [{"path": path, "type": "blob", "mode": "100644",
                          **({"sha": None} if data is None else {"content": data})}
                         for path, data in changes.items()],
            })
            commit = self.post_json("git/commits", {"message": title, "tree": tree["sha"], "parents": [base]})
            head = commit["sha"]
            self.post_json("git/refs", {"ref": ref, "sha": head})
        if pr is None:
            pr = self.post_json("pulls", {"title": title, "head": branch, "base": BRANCH,
                                         "body": f"Fold the release notes and set the source version for {self.tag}."})
        number = positive_id(pr["number"], "preparation PR")
        print(f"Waiting for preparation PR #{number} to merge.", flush=True)
        pr = self.pr(number)
        if pr["head"]["sha"] != head:
            raise FlowError("preparation PR changed before auto-merge")
        if not pr.get("merged") and not pr.get("auto_merge"):
            self.checked(self.gh("pr", "merge", str(number), "--auto", "--squash", "--match-head-commit", head))
        deadline = self.clock() + PUSH_ROUTE_WAIT_SECONDS
        while not pr.get("merged"):
            if pr["state"] != "open" or pr["head"]["sha"] != head:
                raise FlowError("preparation PR changed or closed")
            if self.clock() >= deadline:
                raise FlowError(f"preparation PR #{number} is waiting for merge")
            self.sleep(PUSH_ROUTE_POLL_SECONDS)
            pr = self.pr(number)
        self.update_to_prepared_cut(pr)

    def update_to_prepared_cut(self, pr: dict[str, Any]) -> None:
        merged = pr.get("merge_commit_sha")
        if not release_receipt.is_commit_sha(merged):
            raise FlowError("preparation PR has no merged commit")
        self.check_checkout()
        self.fetch_main()
        release_ci.require_on_main(self.root, merged)
        source = pr["head"]["sha"]
        if not release_receipt.is_commit_sha(source):
            raise FlowError("preparation PR has no source commit")
        if source != merged:
            number = positive_id(pr["number"], "preparation PR")
            self.git("fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
        self.verify_cut_commit(merged, source=source)
        self.git("merge", "--ff-only", merged)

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
        main_health = (
            "green" if conclusion == "success"
            else ("unknown" if not conclusion or conclusion == "cancelled" else "red")
        )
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
            raise FlowError(f"expected one PR merged as {self.head}; specify its number with --pr")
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

    def preparation_ci(self, *, recorded: dict[str, Any] | None = None,
                       main_only: bool = True) -> dict[str, Any]:
        if recorded is not None:
            if recorded.get("head") != self.head:
                raise FlowError("preparation CI head differs from the checked-out head")
            run_id = positive_id(recorded.get("run_id"), "preparation CI run")
            attempt = positive_id(recorded.get("attempt"), "preparation CI attempt")
        elif main_only:
            for poll in range(PUSH_DISCOVERY_POLLS):
                pushes = self.main_pushes()
                if pushes:
                    break
                if poll + 1 < PUSH_DISCOVERY_POLLS:
                    self.sleep(POLL_SECONDS)
            if not pushes:
                raise FlowError(f"no exact-SHA main push CI found for {self.head}")
            run_id = positive_id(pushes[0]["id"], "main push CI")
            attempt = positive_id(pushes[0]["run_attempt"], "main push attempt")
        else:
            pages = self.api(candidate_runs_endpoint(self.head), "--paginate", "--slurp")
            runs = [row for page in pages for row in page["workflow_runs"]
                    if is_candidate_run(row, self.repo, self.head, version=self.version)
                    and row["status"] == "completed" and row["conclusion"] == "success"]
            if not runs:
                raise FlowError(f"need green full-suite and pyright CI on {self.head}")
            run = max(runs, key=lambda row: row["id"])
            run_id = positive_id(run["id"], "preparation CI run")
            attempt = positive_id(run["run_attempt"], "preparation CI attempt")
        event = "push" if main_only else None
        branch = BRANCH if main_only else None
        run = self.ci_run(run_id, event=event, branch=branch)
        if run["run_attempt"] != attempt:
            raise StalePreparationCI(f"preparation CI run {run_id} changed from attempt {attempt} to {run['run_attempt']}")
        if main_only:
            run = self.wait_for_push_route(run_id, run)
        jobs = self.jobs(run_id, attempt)
        required = self.required_jobs() | release_ci.ORACLE_JOBS
        full = all(jobs.get(name) == "success" or (
            name.startswith("candidate-merge (")
            and jobs.get(name.replace("candidate-merge", "windows-merge", 1)) == "success"
        ) for name in required)
        reused = main_only and jobs.get("candidate-reuse") == jobs.get("ci-pass") == "success"
        tree_reused = (
            main_only and not (full or reused)
            and all(jobs.get(name) == "success" for name in release_ci.ORACLE_JOBS | {"ci-pass", "compatibility-smoke"})
            and release_ci.verify_push_tree_binding(self.repo, self.head, run_id, attempt, root=self.root)
        )
        latest = self.ci_run(run_id, event=event, branch=branch)
        if latest["run_attempt"] != attempt:
            raise StalePreparationCI(f"preparation CI run {run_id} changed from attempt {attempt} to {latest['run_attempt']}")
        if not (full or reused or tree_reused) or (latest["status"], latest["conclusion"]) != ("completed", "success"):
            raise FlowError(f"need green full-suite and pyright CI on {self.head}")
        return {"head": self.head, "run_id": run_id, "attempt": attempt}

    def prepare(self, proof: dict[str, Any] | None = None, number: int | None = None, *,
                merged_only: bool = False, checked_out: bool = False) -> dict[str, Any]:
        if not checked_out:
            self.checkout()
        changelog = self.cut_files_at(self.head)["CHANGELOG.md"]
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
        if merged_only and not merged:
            raise FlowError("run requires the merged release PR")
        if merged and not inferred:
            release_ci.require_on_main(self.root, self.head)
        if merged and self.freeze_path.is_file():
            freeze = json.loads(self.freeze_path.read_bytes())
            if freeze.get("head") != self.head and freeze.get("path") != "post_merge":
                self.invalidate_freeze(freeze, self.main_sha(), "UI merge")
        proof = {"head": self.head} if proof is None else dict(proof)
        # CI evidence comes from GitHub. Keep only supported preparation inputs.
        proof = {name: proof[name] for name in ("head", "promotion_approval") if name in proof}
        if proof.get("head") != self.head:
            raise FlowError("preparation head differs from the checked-out head")
        labels = [row["name"] for row in pr["labels"]]
        record = self.classify_head(labels, proof.get("promotion_approval"))
        if merged:
            proof["ci"] = self.preparation_ci()
        else:
            proof["ci"] = self.preparation_ci(main_only=False)
        # Post-merge preparation can verify the merged SHA even when GitHub clears the PR run association.
        pr_ci = self.check_pr(pr, merged=merged, require_ci=not merged)
        self.check_checkout()
        output = self.checked(self.run([sys.executable, "-m", "tools.cli_snapshot", "--check"], cwd=self.root))
        self.check_checkout()
        proof = {**proof, "checks": {"cli-snapshot": {
            "head": self.head, "outcome": "passed", "sha256": sha256(output),
        }}}
        verify_preparation(proof, self.head)
        record.update(version=self.version, head=self.head, integration_base=self.first_parent(),
                      pr=number, proof=proof, path="post_merge" if merged else "pre_merge",
                      prepared_at=datetime.now(timezone.utc).isoformat(), schema_version=1)
        if pr_ci is not None:
            record["pr_ci"] = pr_ci
        self.update_prepared(self.head, record)
        return record

    def first_parent(self) -> str:
        parents = self.git("rev-list", "--parents", "-n", "1", self.head).split()
        if len(parents) != 2 or parents[0] != self.head or not release_receipt.is_commit_sha(parents[1]):
            raise FlowError("release head must have one parent")
        return parents[1]

    def prepared(self, *, auto: bool = False, number: int | None = None) -> dict[str, Any]:
        record = self.read_variable(release_receipt.PREPARED_NAME).get(self.head)
        if auto and (not record or record.get("schema_version") != 1 or record["path"] != "post_merge"):
            return self.prepare(number=number, merged_only=True, checked_out=True)
        if not record or record.get("head") != self.head or record.get("version") != self.version:
            raise FlowError(f"missing valid preparation for head {self.head}")
        if number is not None and number != record["pr"]:
            raise FlowError("requested PR differs from the recorded release PR")
        proof = record["proof"]
        ci = proof.get("ci")
        if ci is None:
            if auto:
                return self.prepare(proof, record["pr"], merged_only=True, checked_out=True)
            raise FlowError("preparation requires hosted CI evidence")
        try:
            self.preparation_ci(recorded=ci, main_only=record["path"] == "post_merge")
        except StalePreparationCI:
            if not auto:
                raise
            return self.prepare(proof, record["pr"], merged_only=True, checked_out=True)
        verify_preparation(proof, self.head)
        pr = self.pr(record["pr"])
        if record["path"] == "post_merge":
            self.check_pr(pr, merged=True, require_ci=False)
        elif pr.get("state") == "open":
            self.check_pr(pr, merged=False)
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
                    if len(owners) != 1 or len(fields) != 1:
                        raise FlowError(f"release lock at {self.lock_path} has an unrecognized owner record")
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
            with guard:
                self.lock_path.unlink(missing_ok=True)

    def save_state(self, state: State) -> None:
        self.write_atomic(self.state_path, release_receipt.canonical_json(asdict(state)))

    def sharded(self) -> bool:
        return self._sharded

    def required_jobs(self) -> set[str]:
        return release_ci.required_jobs(self.candidate_topology().plan)

    def candidate_topology(self) -> release_ci.CandidateTopology:
        try:
            return release_ci.resolve_candidate_topology(candidate_root=self.root)
        except release_ci.CandidateVerificationError as exc:
            raise FlowError(str(exc)) from exc

    def workflow_run(self, run_id: int, *, retry_404: bool = False) -> dict[str, Any]:
        polls = DISPATCH_READ_POLLS if retry_404 else 1
        for poll in range(polls):
            try:
                return self.api(f"actions/runs/{run_id}")
            except FlowError as exc:
                if poll + 1 == polls or not str(exc).endswith("(HTTP 404)"):
                    raise
                self.sleep(POLL_SECONDS)
        raise AssertionError("run lookup exhausted without a response")

    def ci_run(self, run_id: int, *, event: str | None = None, branch: str | None = BRANCH) -> dict[str, Any]:
        row = self.workflow_run(run_id, retry_404=event != "push")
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
        release_ci.require_on_main(self.root, self.head)
        branch = release_ci.pinned_ci_branch(self.head)
        ref = f"refs/heads/{branch}"
        # Dispatch requires a named ref. Create it without allowing an existing ref to move.
        try:
            self.post_json("git/refs", {"ref": ref, "sha": self.head})
        except FlowError as exc:
            first_line = str(exc).split("\n", 1)[0].rstrip("\r")
            status = re.search(r"\(HTTP (\d{3})\)", first_line)
            if not status or status.group(1) != "422" or status.end() != len(first_line):
                raise
            try:
                existing = self.api(f"git/ref/heads/{branch}")
            except (json.JSONDecodeError, UnicodeDecodeError) as lookup_error:
                raise FlowError(f"Candidate ref {ref} returned malformed JSON") from lookup_error
            target = existing.get("object") if isinstance(existing, dict) else None
            sha = target.get("sha") if isinstance(target, dict) else None
            if (not isinstance(existing, dict) or existing.get("ref") != ref
                    or not isinstance(target, dict) or target.get("type") != "commit"
                    or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha)
                    or sha.lower() != self.head.lower()):
                raise FlowError(f"Candidate ref {ref} identity mismatch for {self.head}")
        return self.dispatch_workflow(WORKFLOW, branch, "full_matrix=true")

    def dispatched_candidate(self) -> State:
        # A dispatch can succeed before the run ID reaches the local state file.
        endpoint = f"{candidate_runs_endpoint(self.head)}&event={DISPATCH}"
        pages = self.api(endpoint, "--paginate", "--slurp")
        matches = [row for page in pages for row in page["workflow_runs"]
                   if row.get("display_title") == "Release candidate CI"
                   and row.get("event") == DISPATCH and release_ci.is_post_merge_branch(row.get("head_branch"), self.head)
                   and is_candidate_run(row, self.repo, self.head)]
        if matches:
            selected = max(matches, key=lambda row: row["id"])
            run_id = positive_id(selected["id"], "existing candidate CI")
            branch = selected["head_branch"]
        else:
            run_id = self.dispatch()
            branch = release_ci.pinned_ci_branch(self.head)
        run = self.ci_run(run_id, event=DISPATCH, branch=branch)
        return State(self.head, run_id, candidate_branch=branch,
                     initial_ci_attempt=positive_id(run["run_attempt"], "candidate CI attempt"))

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
        if release_ci.is_post_merge_branch(row["head_branch"], self.head):
            return State(self.head, source_id, initial_ci_attempt=source_attempt, candidate_branch=row["head_branch"])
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
        self.candidate_topology()
        if explicit_run is not None:
            run = self.ci_run(explicit_run, branch=None)
            branch = run["head_branch"]
            if not release_ci.is_post_merge_branch(branch, self.head):
                raise FlowError(f"CI run {explicit_run} must be a post-merge candidate")
            return State(self.head, explicit_run, initial_ci_attempt=run["run_attempt"], candidate_branch=branch)
        changed = version_changed(f"{self.head}^", self.head, repo=self.root)
        if not changed and not self.sharded():
            return self.dispatched_candidate()
        push_without_reports = False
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
                    if (run["conclusion"] == "success"
                            and all(jobs.get(name) == "success" for name in release_ci.TREE_TARGET_JOBS)
                            and jobs.get("candidate-inventory") in (None, "skipped")):
                        selected = release_ci.select_tree_candidate(self.repo, self.head, run_id, attempt, root=self.root)
                        if selected is not None:
                            source, binding = selected
                            return State(self.head, binding["source"]["run_id"],
                                         initial_ci_attempt=binding["source"]["attempt"], tree_source=source)
                        if changed:
                            push_without_reports = release_ci.verify_push_tree_binding(
                                self.repo, self.head, run_id, attempt, root=self.root,
                            ) is not None
                    if not any(jobs.get(name) not in (None, "skipped")
                               for name in self.required_jobs() if name.startswith("candidate-merge (")):
                        continue
                    if (run["conclusion"] == "success" and self.sharded()
                            and release_ci.matrix_report_artifacts(self.repo, run_id) is None):
                        push_without_reports = True
                        continue
                return State(self.head, run_id, initial_ci_attempt=attempt)
            if pushes:
                break
            if poll + 1 < PUSH_DISCOVERY_POLLS:
                self.sleep(POLL_SECONDS)
        if changed and self.sharded() and not push_without_reports:
            raise FlowError("no exact-SHA main candidate push was found")
        return self.dispatched_candidate()

    def jobs(self, run_id: int, attempt: int, *, attempts: dict[str, int] | None = None) -> dict[str, str]:
        required = self.required_jobs()
        latest: dict[str, str] = {}
        executions: dict[str, tuple[str, ...] | None] = {}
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
                        if (reported := job.get("run_attempt")) is not None:
                            positive_id(reported, "CI job attempt")
                        try:
                            release_ci.record_job_attempt(job, number, executions, attempts)
                        except (TypeError, ValueError) as exc:
                            raise FlowError(str(exc)) from exc
            if required <= latest.keys() and (
                attempts is None or not any(executions[name] and attempts[name] > 1 for name in required)
            ):
                break
        return latest

    def wait_for_ci(self, state: State) -> int:
        self.candidate_topology()
        if state.tree_source is not None:
            reports = self.verify_tree_reports(state)
            state.report_sha256 = reports
            self.save_state(state)
            return state.initial_ci_attempt
        waiting_for_retry = 0
        push_deadline = self.clock() + PUSH_ROUTE_WAIT_SECONDS
        while True:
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
                    reports = self.verify_ci_reports(run_id, attempts=job_attempts, expected_reports=state.report_sha256 or None)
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
            remaining = push_deadline - self.clock()
            if remaining <= 0:
                raise FlowError(f"timed out waiting for CI run {run_id} attempt {attempt} ({row['status']})")
            self.sleep(min(POLL_SECONDS, remaining))

    def state_ci_run(self, state: State) -> dict[str, Any]:
        if state.tree_source is not None:
            release_ci.revalidate_tree_candidate(self.repo, self.head, state.tree_source, state.ci_run_id,
                                                 state.initial_ci_attempt, root=self.root)
            return self.workflow_run(state.ci_run_id)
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

    def verify_ci_reports(
        self, run_id: int, *, attempts: dict[str, int] | None = None, expected_reports: dict[str, str] | None = None,
    ) -> dict[str, str]:
        topology = self.candidate_topology()
        parent = self.state_path.parent.resolve()
        directory = parent / f"candidate-ci-{run_id}-{uuid4().hex}"
        directory.mkdir(mode=0o750)
        try:
            self.checked(self.gh("run", "download", str(run_id), "--pattern", REPORT_PATTERN, "--dir", str(directory)))
            digests = self.check_report_provenance(
                release_ci.matrix_junit_paths(directory), run_id, attempts or {},
                topology=topology, expected_reports=expected_reports,
            )
            errors = candidate_ci_errors(directory, self.head, self.root / RELEASE_POLICY_REL, repo_root=self.root)
            if errors:
                raise FlowError(f"CI run {run_id} has invalid candidate evidence:\n" + "\n".join(errors))
            return digests
        finally:
            if directory.resolve() == directory:
                rmtree(directory)

    def local_report_attempts(self, run_id: int, required: set[str]) -> dict[str, int]:
        run = self.workflow_run(run_id)
        if run["head_sha"] != self.head:
            raise FlowError(f"CI run {run_id} head SHA {run['head_sha']} differs from HEAD {self.head}")
        if (run["id"] != run_id or run["repository"]["full_name"].casefold() != self.repo.casefold()
                or run["path"].partition("@")[0] != f".github/workflows/{WORKFLOW}" or run["status"] != "completed"):
            raise FlowError(f"CI run {run_id} must be a completed {self.repo} {WORKFLOW} run")
        latest: dict[str, int] = {}
        for attempt in range(positive_id(run["run_attempt"], "CI attempt"), 0, -1):
            pages = self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "--paginate", "--slurp")
            seen: set[str] = set()
            resolved: dict[str, int] = {}
            for page in pages:
                for job in page["jobs"]:
                    name = job["name"]
                    if name not in required or name in latest:
                        continue
                    if name in seen or job["run_id"] != run_id or job["head_sha"] != self.head:
                        raise FlowError(f"ambiguous result for CI job {name!r} in run {run_id} attempt {attempt}")
                    seen.add(name)
                    recorded = positive_id(job.get("run_attempt", attempt), "CI job attempt")
                    if recorded > attempt or job["status"] != "completed":
                        raise FlowError(f"invalid result for CI job {name!r} in run {run_id} attempt {attempt}")
                    if job["conclusion"] == "skipped":
                        continue
                    if job["conclusion"] != "success":
                        raise FlowError(f"CI job {name!r} did not succeed in run {run_id} attempt {attempt}")
                    # Actions may list a retained job under the later attempt.
                    resolved[name] = recorded
            latest.update(resolved)
            if latest.keys() == required:
                return latest
        raise FlowError(f"CI run {run_id} is missing effective jobs: {', '.join(sorted(required - latest.keys()))}")

    def verify_local(self, run_id: int) -> dict[str, str]:
        self.head = self.git("rev-parse", "--verify", "HEAD^{commit}")
        if not release_receipt.is_commit_sha(self.head):
            raise FlowError(f"expected a full HEAD SHA, got {self.head!r}")
        self.repo = self.origin_repo()
        if parse_source_version(self.git(*release_ci.git_show_args(self.head, VERSION_FILE))) != self.version:
            raise FlowError(f"checkout HEAD does not have version {self.version}")
        manifest = self.checked(self.run(
            ["git", *release_ci.git_show_args(self.head, release_ci.REQUIRED_CASES_REL)], cwd=self.root,
        ))
        workflow = self.git(*release_ci.git_show_args(self.head, f".github/workflows/{WORKFLOW}"))
        cells = release_ci.UNSHARDED_REPORT_JOBS
        names = release_ci.unsharded_report_artifact_names(workflow)
        attempts = self.local_report_attempts(run_id, set(cells.values()))
        pages = self.api(f"actions/runs/{run_id}/artifacts", "--paginate", "--slurp")
        artifacts = release_ci.report_artifacts([row for page in pages for row in page["artifacts"]], names)
        if artifacts is None:
            raise FlowError(f"CI run {run_id} is missing unsharded report artifacts")
        ids, archive_digests = artifacts
        with TemporaryDirectory(prefix="peerhub-verify-local-") as work:
            directory = Path(work)
            required_cases = directory / Path(release_ci.REQUIRED_CASES_REL).name
            required_cases.write_bytes(manifest)
            paths = [directory / name for name in names]
            for path in paths:
                artifact_id = ids[path.name]
                raw = self.api_bytes(f"actions/artifacts/{artifact_id}/zip")
                if sha256(raw) != archive_digests[path.name]:
                    raise FlowError(f"unsharded artifact {artifact_id} digest mismatch")
                with ZipFile(io.BytesIO(raw)) as archive:
                    if archive.namelist() != [path.name]:
                        raise FlowError(f"unexpected contents of unsharded artifact {artifact_id}")
                    path.write_bytes(archive.read(path.name))
            digests = release_ci.verify_candidate_reports(
                paths, tested=self.head, run_id=run_id, job_attempts=attempts,
                required_cases=required_cases, merge_cells=cells,
            )
        if self.git("rev-parse", "--verify", "HEAD^{commit}") != self.head:
            raise FlowError(f"checkout HEAD changed from {self.head} during verification")
        return digests

    def verify_tree_reports(self, state: State) -> dict[str, str]:
        topology = self.candidate_topology()
        source = state.tree_source
        if source is None or state.retry_requested:
            raise FlowError("tree candidate must name an original CI attempt")
        run_id, attempt = state.ci_run_id, state.initial_ci_attempt
        attempts = release_ci.revalidate_tree_candidate(self.repo, self.head, source, run_id, attempt, root=self.root)
        directory = self.state_path.parent.resolve() / f"tree-ci-{run_id}-{uuid4().hex}"
        directory.mkdir(mode=0o750)
        try:
            reports = release_ci.matrix_junit_paths(directory)
            for path in reports:
                artifact_id = source["artifacts"][path.name]
                raw = self.api_bytes(f"actions/artifacts/{artifact_id}/zip")
                if sha256(raw) != source["artifact_digests"][path.name]:
                    raise FlowError(f"tree candidate artifact {artifact_id} digest mismatch")
                with ZipFile(io.BytesIO(raw)) as archive:
                    if archive.namelist() != [path.name]:
                        raise FlowError(f"unexpected contents of tree artifact {artifact_id}")
                    path.parent.mkdir()
                    path.write_bytes(archive.read(path.name))
            digests = self.check_report_provenance(
                reports, run_id, attempts, tested=source["tested"],
                topology=topology, expected_reports=state.report_sha256 or None,
            )
            errors = candidate_ci_errors(directory, source["tested"], self.root / RELEASE_POLICY_REL, repo_root=self.root)
            if errors:
                raise FlowError(f"CI run {run_id} has invalid tree evidence:\n" + "\n".join(errors))
            release_ci.revalidate_tree_candidate(self.repo, self.head, source, run_id, attempt, root=self.root)
            return digests
        finally:
            rmtree(directory)

    def check_report_provenance(
        self, reports: list[Path], run_id: int, attempts: dict[str, int], *, tested: str | None = None,
        topology: release_ci.CandidateTopology, expected_reports: dict[str, str] | None = None,
    ) -> dict[str, str]:
        if not isinstance(topology, release_ci.CandidateTopology):
            raise TypeError("topology required")
        tested_sha = tested or self.head
        try:
            return release_ci.verify_candidate_reports(
                reports, tested=tested_sha, run_id=run_id, job_attempts=attempts,
                required_cases=self.root / release_ci.REQUIRED_CASES_REL, merge_cells=topology.merge_cells,
                expected_reports=expected_reports, shard_plan=topology.plan,
                shard_history=release_ci.candidate_shard_history(
                    self.repo, run_id, tested_sha, topology.plan, pr_tree=tested is not None,
                ),
            )
        except release_ci.CandidateVerificationError as exc:
            raise FlowError(str(exc)) from exc

    def resume_state(self, *, allow_stale: bool = False) -> State:
        stored = json.loads(self.state_path.read_bytes())
        state = State(**{name: stored[name] for name in State.__dataclass_fields__ if name in stored})
        if not release_receipt.is_commit_sha(state.head):
            raise FlowError(f"state HEAD is invalid: {state.head!r}")
        if state.head != self.head and not allow_stale:
            raise StaleRelease(f"state {self.state_path} binds {state.head}; checkout HEAD is {self.head}")
        if type(state.ci_run_id) is not int or state.ci_run_id < 1:
            raise FlowError(f"state CI run ID is invalid: {state.ci_run_id!r}")
        if type(state.retry_requested) is not bool:
            raise FlowError("state retry_requested must be true or false")
        if type(state.initial_ci_attempt) is not int or state.initial_ci_attempt < 1:
            raise FlowError("state initial_ci_attempt must be a positive integer")
        return state

    def release_state(self, *, abandon_stale: bool = False) -> tuple[State | None, dict[str, Any] | None]:
        state = self.resume_state(allow_stale=True) if self.state_path.is_file() else None
        if state is None:
            return None, self.release()
        if state.head == self.head:
            return state, self.release(state.release_id)
        if not abandon_stale:
            paths = ", ".join(map(str, (self.state_path, self.live_path, self.evidence_dir)))
            draft_id = "unrecorded" if state.release_id is None else state.release_id
            raise StaleRelease(f"state binds {state.head} (draft ID {draft_id}); checkout HEAD is {self.head}. "
                               f"Resume on {state.head}, or run `python -m tools.release_flow run "
                               f"--version {self.version} --abandon-stale` to archive {paths} "
                               "and remove any verified abandoned draft. "
                               f"If already published, run `git switch --detach {state.head}`, rerun "
                               f"`python -m tools.release_flow run --version {self.version} --publish` "
                               "with any needed `--host-python`, then return to your branch with `git switch -`.")
        self.abandon_stale_state(state)
        return None, None

    def abandon_stale_state(self, state: State) -> None:
        if state.create_sent is not False:
            raise FlowError(f"draft creation may be pending for {self.tag}; resolve it in {self.state_path} before retrying")
        self.check_checkout()
        release_ci.require_on_main(self.root, self.head)
        self.check_remote_tag()
        release_id = None if state.release_id is None else positive_id(state.release_id, "recorded release")
        try:
            draft = self.release(release_id)
        except ReleaseNotFound:
            if release_id is None:
                raise
            draft = self.release()
            if draft is not None:
                raise FlowError(f"recorded draft ID {release_id} is unreadable and discovery still finds a release for {self.tag}")
        draft_id = None
        if draft is not None:
            draft_id = positive_id(draft["id"], "GitHub release")
            if draft_id != release_id:
                raise FlowError(f"release ID {draft_id} for {self.tag} does not match a recorded draft ID in {self.state_path}")
            if (draft.get("draft") is not True or "published_at" not in draft or draft["published_at"] is not None
                    or draft.get("target_commitish") != state.head):
                raise FlowError(f"release ID {draft_id} for {self.tag} must be an unpublished draft "
                                f"targeting {state.head} to use --abandon-stale")

        archive = self.state_path.with_name(f"archive-{self.version}-{state.head}-{uuid4().hex}")
        archive.mkdir()
        # Keep the active state as the recovery marker until draft absence is verified.
        self.write_atomic(archive / self.state_path.name, self.state_path.read_bytes())
        for path in (self.live_path, self.evidence_dir):
            try:
                path.rename(archive / path.name)
            except FileNotFoundError:
                if path.exists() or path.is_symlink():
                    raise
        print(f"Archived stale release files at {archive}.", flush=True)
        if draft_id is not None:
            self.api_bytes(f"releases/{draft_id}", "--method", "DELETE")
            if self.release() is not None:
                raise FlowError(f"a release for {self.tag} is still visible after deleting draft ID {draft_id}; retry discovery")
        self.state_path.unlink()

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

    def upload_asset(self, release_id: int, name: str) -> None:
        path = f"https://uploads.github.com/repos/{self.repo}/releases/{release_id}/assets?name={quote(name, safe='')}"
        self.checked(self.api_request(path, "--method", "POST", "--input", str(self.evidence_dir / name),
                                      "-H", "Content-Type: application/octet-stream"))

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

    def prepare_draft(self, state: State, draft: dict[str, Any] | None, attempt: int) -> None:
        self.check_publish_ancestry()
        current = self.state_ci_run(state)
        if (current["run_attempt"], current["status"], current["conclusion"]) != (attempt, "completed", "success"):
            raise FlowError(f"CI run {state.ci_run_id} changed after verification of attempt {attempt}")
        if draft is None:
            self.check_remote_tag()
            if state.create_sent:
                raise FlowError(f"draft creation may have reached GitHub. Check releases for {self.tag}; "
                                f"if creation failed, set create_sent to false in {self.state_path} and rerun")
            notes_path = self.evidence_dir / "notes.md"
            self.write_atomic(notes_path, self.notes().encode("utf-8"))
            draft = self.release_by_id(self.create_draft(state, notes_path))
        self.check_draft(draft)
        if draft.get("body") != self.notes():
            raise FlowError("release notes differ from the candidate changelog")
        if state.release_id is None:
            self.record_release_id(state, positive_id(draft["id"], "GitHub release"))

    def check_publish_ancestry(self) -> None:
        self.fetch_main()
        self.check_checkout()
        release_ci.require_on_main(self.root, self.head)

    def publication_receipt(self, state: State) -> bytes:
        record = self.prepared()
        attempt = state.initial_ci_attempt + int(state.retry_requested)
        base = record["integration_base"]
        if state.tree_source is not None:
            reports = self.verify_tree_reports(state)
            self.check_push_record([{"id": state.tree_source["push_run_id"],
                                     "run_attempt": state.tree_source["push_attempt"]}], base)
        else:
            run = self.state_ci_run(state)
            job_attempts: dict[str, int] = {}
            jobs = self.jobs(state.ci_run_id, attempt, attempts=job_attempts)
            if (run["status"] != "completed" or run["conclusion"] != "success" or run["run_attempt"] != attempt
                    or any(jobs.get(name) != "success" for name in self.required_jobs())):
                raise FlowError("recorded candidate attempt is no longer green")
            reports = self.verify_ci_reports(state.ci_run_id, attempts=job_attempts, expected_reports=state.report_sha256 or None)
            if state.candidate_path == "post_merge" and release_ci.is_post_merge_branch(state.candidate_branch, self.head):
                pushes = [run] if run["event"] == "push" else self.main_pushes()
                self.check_push_record(pushes, base)
        if reports != state.report_sha256:
            raise FlowError("candidate report bytes changed since verification")
        candidate: release_receipt.CandidateRef = {"head": self.head, "run_id": state.ci_run_id,
                                                  "attempt": attempt, "path": state.candidate_path, "reports": reports}
        if state.tree_source is not None:
            candidate["tree_source"] = state.tree_source
        elif state.candidate_path == "pre_merge":
            release_ci.verify_frozen_candidate(self.root, candidate, integration_base=base)
        elif not release_ci.is_post_merge_branch(state.candidate_branch, self.head):
            raise FlowError("post-merge candidate must come from main or its pinned CI branch")
        receipt: release_receipt.ReleaseReceipt = {
            "schema_version": 1, "version": self.version, "head": self.head, "integration_base": base,
            "tier": record["tier"], "classification": record["classification"],
            "classification_digest": release_receipt.classification_digest(record["classification"]),
            "preparation": {"name": release_receipt.PREPARED_NAME,
                            "sha256": sha256(release_receipt.canonical_json(record))},
            "candidate": candidate,
        }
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
        run = self.workflow_run(run_id, retry_404=True)
        if (run.get("id") != run_id or not self.is_publish_run(run, DISPATCH)
                or run.get("status") != "completed" or run.get("conclusion") != "success"):
            raise FlowError("hosted dry run is not green for the staged release head")
        attempt = positive_id(run.get("run_attempt"), "hosted dry run attempt")
        pages = self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "--paginate", "--slurp")
        jobs = [job for page in pages for job in page["jobs"]]
        current = {"draft-release", "candidate-ci", "staged-verification", "release-evidence"}
        for name in ("verify", "draft-release", "candidate-ci", "staged-verification", "build", "release-evidence"):
            matching = [job for job in jobs if job["name"] == name and job["head_sha"] == run["head_sha"]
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

    def publish_runs(self, event: str, release_id: int) -> list[dict[str, Any]]:
        action = "Dry run" if event == DISPATCH else "Publish"
        title = f"{action} {self.tag} (release {release_id})"
        ref_filter = f"branch={BRANCH}" if event == DISPATCH else f"head_sha={self.head}"
        pages = self.api(f"actions/workflows/{PUBLISH_WORKFLOW}/runs?{ref_filter}&event={event}",
                         "--paginate", "--slurp")
        return sorted((row for page in pages for row in page["workflow_runs"] if row.get("display_title") == title
                       and self.is_publish_run(row, event)), key=lambda row: row["id"], reverse=True)

    def is_publish_run(self, row: dict[str, Any], event: str) -> bool:
        # Dry-run jobs report the workflow ref's SHA. The verified draft snapshot binds the release SHA.
        ref_matches = (row.get("head_branch") == BRANCH and release_receipt.is_commit_sha(row.get("head_sha"))
                       if event == DISPATCH else row.get("head_sha") == self.head)
        return (ref_matches and row.get("event") == event
                and row.get("path", "").partition("@")[0] == f".github/workflows/{PUBLISH_WORKFLOW}"
                and all((row.get(key) or {}).get("full_name", "").casefold() == self.repo.casefold()
                        for key in ("repository", "head_repository")))

    def wait_for_publish_run(self, run_id: int, event: str, *, rerun_failed: bool = False) -> None:
        deadline = self.clock() + PUBLISH_WAIT_SECONDS
        row = self.workflow_run(run_id, retry_404=True)
        initial = positive_id(row.get("run_attempt"), "publish workflow attempt")
        expected = initial
        if (row.get("id") == run_id and self.is_publish_run(row, event) and rerun_failed
                and row["status"] == "completed" and row["conclusion"] != "success"):
            self.checked(self.gh("run", "rerun", str(run_id)))
            expected += 1
        print(f"Waiting for hosted {event} run {run_id} attempt {expected}.", flush=True)
        while True:
            if row.get("id") != run_id or not self.is_publish_run(row, event):
                raise FlowError(f"publish workflow run {run_id} identity mismatch")
            if row["run_attempt"] == expected and row["status"] == "completed":
                if row["conclusion"] != "success":
                    raise FlowError(f"publish workflow run {run_id} concluded {row['conclusion']}")
                return
            if (row["run_attempt"] not in {initial, expected}
                    or row["status"] not in ACTIVE_CI_STATUSES | {"completed"}):
                raise FlowError(f"publish workflow run {run_id} changed attempt or reported an unknown status")
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise FlowError(f"timed out waiting for publish workflow run {run_id}")
            self.sleep(min(POLL_SECONDS, remaining))
            row = self.workflow_run(run_id)

    def wait_for_pypi(self, release_id: int, *, rerun_failed: bool) -> None:
        for poll in range(DISPATCH_READ_POLLS):
            runs = self.publish_runs("release", release_id)
            if runs:
                run_id = positive_id(runs[0]["id"], "PyPI publish run")
                self.wait_for_publish_run(run_id, "release", rerun_failed=rerun_failed)
                print(f"PyPI workflow {run_id} passed for {self.tag} (release ID {release_id}).")
                self.upgrade_host(released_head=self.head)
                return
            if poll + 1 < DISPATCH_READ_POLLS:
                self.sleep(POLL_SECONDS)
        raise FlowError(f"PyPI workflow for release ID {release_id} is not visible yet")

    def upgrade_host(self, *, released_head: str | None = None) -> None:
        windows = os.name == "nt"
        launcher = "peerhub.exe" if windows else "peerhub"
        if self.host_python is None:
            if not (found := which("peerhub")):
                raise FlowError("peerhub is missing from PATH; specify the host venv with --host-python")
            cli = Path(found).absolute()
            if not (cli.parent.parent / "pyvenv.cfg").is_file():
                cli = cli.resolve()  # e.g. the PATH symlink installed by pipx
            python = cli.with_name("python.exe" if windows else "python")
        else:
            # Resolving an interpreter symlink can turn a venv Python into the base interpreter.
            python = self.host_python.absolute()
            cli = python.with_name(launcher)
        if (not (python.parent.parent / "pyvenv.cfg").is_file()
                or not python.is_file() or not cli.is_file()):
            raise FlowError("could not locate the host PeerHub venv; pass its interpreter with --host-python")

        version_cmd = [str(cli), "--version"]
        expected = f"peerhub {self.version}".encode()
        initial = current = self.checked(self.run(version_cmd, cwd=cli.parent, timeout=30)).strip()
        pip = [str(python), "-m", "pip", "install", "-U", "--no-cache-dir", f"peerhub=={self.version}"]
        command = ("& " if windows else "") + format_shell_command(pip)
        resume = format_shell_command(["python", "-m", "tools.release_flow", "run", "--version", self.version,
                                       "--publish", "--host-python", str(python)])

        def pending_resume() -> str:
            if released_head and self.git("branch", "--show-current"):
                return f"git switch --detach {released_head}\n{resume}\ngit switch -"
            return resume

        def enforce_blackout(horizon: int) -> None:
            blackout = os.environ.get("PEERHUB_HOST_UPGRADE_BLACKOUT", HOST_UPGRADE_BLACKOUT)
            try:
                start_text, end_text = blackout.split("-") if blackout else (None, None)
                if blackout and (len(start_text) != 5 or len(end_text) != 5 or start_text[2] != ":"
                                 or end_text[2] != ":" or not start_text.replace(":", "").isdigit()
                                 or not end_text.replace(":", "").isdigit()):
                    raise ValueError
                start = datetime.strptime(start_text, "%H:%M").time() if blackout else None
                end = datetime.strptime(end_text, "%H:%M").time() if blackout else None
                if blackout and start >= end:
                    raise ValueError
            except ValueError:
                raise HostUpgradePending(f"host upgrade pending (invalid PEERHUB_HOST_UPGRADE_BLACKOUT={blackout!r}; "
                                         "expected HH:MM-HH:MM UTC). Resume with:\n" + pending_resume()) from None
            if not blackout:
                return
            now = self.utc_now()
            horizon_end = now + timedelta(seconds=horizon)
            window_start = now.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
            window_end = now.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
            if window_end <= now:
                window_start += timedelta(days=1)
                window_end += timedelta(days=1)
            if now < window_end and horizon_end >= window_start:
                raise HostUpgradePending(f"host upgrade pending (UTC blackout window {blackout}; resume after it "
                                         f"with:\n{pending_resume()}")

        retry_deadline: float | None = None
        last_result: CommandResult | None = None
        attempts = 0

        def install_timeout(cap: float = HOST_INSTALL_TIMEOUT_SECONDS, *, before_sleep: float = 0) -> float:
            if retry_deadline is None:
                return cap
            remaining = retry_deadline - self.clock()
            if remaining <= before_sleep:
                tail = (_pip_output_tail(last_result, encoding=_stream_encoding(sys.stderr))
                        if last_result is not None else "")
                detail = f"\n{tail}\n" if tail else " "
                if last_result is not None and not _pinned_distribution_missing(last_result, self.version):
                    raise FlowError(
                        f"host pip attempt {attempts} exited {last_result.returncode} "
                        f"({HOST_INSTALL_RETRY_BUDGET_SECONDS} s retry budget exhausted)."
                        f"{detail}Diagnose pip in the selected venv, then resume with:\n{resume}"
                    )
                raise HostUpgradePending(f"host upgrade pending ({HOST_INSTALL_RETRY_BUDGET_SECONDS} s retry budget "
                                         f"exhausted after {attempts} pip attempts).{detail}Resume with:\n{pending_resume()}")
            return min(cap, remaining)

        def probe_version(*, pip_succeeded: bool = False) -> bytes:
            if pip_succeeded and retry_deadline is not None:
                remaining = retry_deadline - self.clock()
                if remaining <= 0:
                    raise FlowError(
                        f"host pip attempt {attempts} succeeded, but host peerhub --version verification timed out "
                        f"({HOST_INSTALL_RETRY_BUDGET_SECONDS} s retry budget exhausted). "
                        f"Check the selected venv, then resume with:\n{resume}"
                    )
                probe_timeout = min(30.0, remaining)
            else:
                probe_timeout = install_timeout(30)
            try:
                probe = self.run(version_cmd, cwd=cli.parent, timeout=probe_timeout)
            except subprocess.TimeoutExpired:
                prefix = (
                    f"host pip attempt {attempts} succeeded, but host peerhub --version verification timed out"
                    if pip_succeeded else f"host peerhub --version timed out after pip attempt {attempts}"
                )
                raise FlowError(f"{prefix}. Check the selected venv, then resume with:\n{resume}") from None
            except OSError as exc:
                raise FlowError(
                    f"could not run host peerhub --version after pip attempt {attempts} (errno {exc.errno}). "
                    f"Check the selected venv, then resume with:\n{resume}"
                ) from None
            if probe.returncode:
                probe_tail = _pip_output_tail(probe, encoding=_stream_encoding(sys.stderr))
                probe_detail = f"\n{probe_tail}\n" if probe_tail else " "
                raise FlowError(
                    f"host peerhub --version exited {probe.returncode} after pip attempt {attempts}."
                    f"{probe_detail}Check the selected venv, then resume with:\n{resume}"
                )
            return probe.stdout.strip()

        while current != expected:
            enforce_blackout(HOST_INSTALL_FIRST_ATTEMPT_HORIZON_SECONDS if attempts == 0 else
                             max(0, int(retry_deadline - self.clock())))
            report = json.loads(self.checked(self.run([str(cli), "diag", "running", "--json"], cwd=self.root,
                                                      timeout=install_timeout(HOST_INSTALL_LEASE_WAIT_SECONDS))))
            if not isinstance(report, dict):
                raise FlowError("peerhub diag running returned a non-object report")
            if (report.get("status") != "OK" or report.get("basis") != "lease"
                    or not isinstance(report.get("rows"), list) or type(report.get("truncated")) is not bool):
                raise FlowError("could not verify lease-active asks with peerhub diag running")
            rows = report["rows"]
            lease_blockers = ["lease report is truncated"] if report["truncated"] else []
            processes = []
            try:
                processes = update.blocking_processes(cli) if windows or rows else []
                if rows:
                    host_venv = python.parent.parent.resolve()
                    blocking_pids = {proc["pid"] for proc in processes}
                    reasons = [_lease_row_blocker(row, host_venv, blocking_pids) for row in rows]
                    lease_blockers.extend(reason for reason in reasons if reason is not None)
                    if ignored := reasons.count(None):
                        print(f"{ignored} lease-active asks from other installations ignored")
            except (psutil.Error, OSError, RuntimeError, ValueError) as exc:
                lease_blockers.append(f"installation process scan failed ({type(exc).__name__})")
            if lease_blockers:
                detail = ", ".join(lease_blockers)
                if rows:
                    detail = f"lease-active asks: {detail}"
                raise HostUpgradePending(f"host upgrade pending ({detail}). Recheck leases and "
                                         f"resume with:\n{pending_resume()}\nExact pip command:\n{command}")
            if windows and processes:
                raise _host_upgrade_blocked(command, processes, pending_resume())
            timeout = install_timeout()
            attempts += 1
            pip_env = _pip_install_env(os.environ)
            try:
                result = _run_with_env(self.run, pip, cwd=python.parent, timeout=timeout, env=pip_env)
            except subprocess.TimeoutExpired:
                raise FlowError(f"host pip attempt {attempts} timed out. The host install may be partial. "
                                f"If the host CLI cannot report its version or leases, restore it in the selected venv. "
                                f"The pinned resume command checks version and leases before safely rerunning pip "
                                f"if an upgrade is still needed:\n{resume}") from None
            except OSError as exc:
                if getattr(exc, "winerror", None) == 32:
                    raise _host_upgrade_blocked(command, update.blocking_processes(cli), pending_resume()) from None
                raise FlowError(f"could not start host pip attempt {attempts} (errno {exc.errno}). "
                                f"Check the selected venv, then resume with:\n{resume}") from None
            if result.returncode and any(b"WinError 32" in output for output in (result.stderr, result.stdout) if output):
                raise _host_upgrade_blocked(command, update.blocking_processes(cli), pending_resume())
            if not result.returncode:
                actual = probe_version(pip_succeeded=True)
                if actual != expected:
                    tail = _pip_output_tail(result, encoding=_stream_encoding(sys.stderr))
                    detail = f"\n{tail}\n" if tail else " "
                    raise FlowError(
                        f"host peerhub --version returned {actual!r}; expected {expected!r}."
                        f"{detail}Diagnose pip in the selected venv, then resume with:\n{resume}"
                    )
                break
            err_tail = _pip_output_tail(result, encoding=_stream_encoding(sys.stderr))
            if not _pip_failure_is_retryable(result, self.version):
                detail = f"\n{err_tail}\n" if err_tail else " "
                suffix = " after mutating the host venv" if _pip_mutated_venv(result) else ""
                raise FlowError(
                    f"host pip attempt {attempts} exited {result.returncode}{suffix}."
                    f"{detail}Diagnose pip in the selected venv, then resume with:\n{resume}"
                )
            last_result = result
            if retry_deadline is None:
                retry_deadline = self.clock() + HOST_INSTALL_RETRY_BUDGET_SECONDS
            delay = HOST_INSTALL_RETRY_DELAYS[min(attempts, len(HOST_INSTALL_RETRY_DELAYS)) - 1]
            install_timeout(before_sleep=delay)
            out_tail = _pip_output_tail(result, encoding=_stream_encoding(sys.stdout))
            reason = (f"could not see peerhub=={self.version}" if _pinned_distribution_missing(result, self.version)
                      else f"exited {result.returncode}")
            _safe_print(
                f"Host pip attempt {attempts} {reason}. Retrying in {delay} s." + (f"\n{out_tail}" if out_tail else ""),
                flush=True,
            )
            self.sleep(delay)
            current = probe_version()
            if current not in {initial, expected}:
                detail = f"\n{err_tail}\n" if err_tail else " "
                raise FlowError(
                    f"host peerhub --version returned {current!r}; expected {expected!r} "
                    f"after pip attempt {attempts} exited {result.returncode}."
                    f"{detail}Diagnose pip in the selected venv, then resume with:\n{resume}"
                )
        print(f"Host {expected.decode()} verified ({cli}).")

    def retire_candidate_ref(self, head: str) -> None:
        ref = f"refs/heads/{release_ci.pinned_ci_branch(head)}"
        remote = f"https://github.com/{self.repo}.git"
        try:
            observed = self.checked(self.run(["git", "ls-remote", "--refs", remote, ref],
                                             cwd=self.root, timeout=60)).strip()
            if not observed:
                return
            if observed != f"{head}\t{ref}".encode():
                raise FlowError(f"ref changed from {head}")
            # The explicit lease compares the remote SHA as part of the deletion.
            self.checked(self.run(["git", "push", "--no-follow-tags", f"--force-with-lease={ref}:{head}", remote, f":{ref}"],
                                  cwd=self.root, timeout=60))
        except (FlowError, OSError, subprocess.SubprocessError) as exc:
            print(f"Warning: could not retire {ref}: {exc}", file=sys.stderr)

    def check_g3_capture(self, state: State, attempt: int) -> int | None:
        if self.g3_capture is None:
            return None
        if self.g3_allowed_signers is None:
            raise FlowError("G3 capture requires an operator-pinned PEERHUB_G3_ALLOWED_SIGNERS file")
        return verify_g3_capture(
            self.g3_capture, allowed_signers=self.g3_allowed_signers, repository=self.repo, commit=self.head,
            run_id=state.ci_run_id, attempt=attempt, release_policy=self.root / RELEASE_POLICY_REL,
            now=datetime.now(timezone.utc),
        )

    def publish(self, state: State, *, authorized: bool) -> None:
        attempt = state.initial_ci_attempt + int(state.retry_requested)
        self.check_g3_capture(state, attempt)
        self.check_publish_ancestry()
        release_id = positive_id(state.release_id, "recorded release")
        draft = self.release_by_id(release_id)
        self.check_draft(draft)
        raw = self.publication_receipt(state)
        receipts = [asset for asset in draft["assets"] if asset["name"] == release_receipt.RECEIPT_NAME]
        if len(receipts) == 1 and receipts[0].get("state") == "starter":
            # A failed GitHub upload can leave an empty asset that blocks another upload.
            starter_id = positive_id(receipts[0].get("id"), "incomplete receipt asset")
            self.api_bytes(f"releases/assets/{starter_id}", "--method", "DELETE")
            draft = self.release_by_id(release_id)
            self.check_draft(draft)
        asset_id = self.receipt_asset(draft, raw)
        if asset_id is None:
            self.persist_receipt(raw)
            self.upload_asset(release_id, release_receipt.RECEIPT_NAME)
            draft = self.release_by_id(release_id)
            self.check_draft(draft)
            asset_id = self.receipt_asset(draft, raw)
            if asset_id is None:
                raise FlowError("receipt upload did not read back")
        if state.staged_asset_id != asset_id:
            state.staged_asset_id, state.dry_run_id = asset_id, None
            self.save_state(state)

        existing = state.dry_run_id is not None
        if state.dry_run_id is None:
            runs = self.publish_runs(DISPATCH, release_id)
            if runs:
                state.dry_run_id = positive_id(runs[0]["id"], "existing hosted dry run")
                existing = True
            else:
                state.dry_run_id = self.dispatch_workflow(
                    PUBLISH_WORKFLOW, BRANCH, f"release_id={release_id}", f"release_tag={self.tag}",
                    f"release_sha={state.head}",
                )
            self.save_state(state)
        self.wait_for_publish_run(state.dry_run_id, DISPATCH, rerun_failed=existing)
        snapshot = self.verify_dry_run(state.dry_run_id, state)
        self.check_publish_ancestry()
        self.check_main_health_for_publish()
        self.check_remote_tag()
        latest = self.release_by_id(release_id)
        self.check_draft(latest)
        if self.receipt_asset(latest, raw) != asset_id:
            raise FlowError("staged receipt changed before publication")
        try:
            self.check_verified_draft(latest, snapshot)
        except FlowError:
            # Re-run all jobs on the same hosted run to capture a fresh draft snapshot.
            self.checked(self.gh("run", "rerun", str(state.dry_run_id)))
            raise
        receipt_sha256 = sha256(raw)
        if not authorized:
            print(f"Hosted dry run {state.dry_run_id} passed.\n"
                  f"Head: {self.head}\nReceipt SHA256: {receipt_sha256}\n"
                  f"Generate and sign the report with --receipt-sha256 {receipt_sha256}. To publish:\n"
                  f"python -m tools.release_flow run --version {self.version} --publish --checklist FILE")
            return
        self.check_g3_capture(state, attempt)
        require_checklist(self.checklist, self.version, head=self.head, receipt_sha256=receipt_sha256)
        try:
            self.checked(self.api_request(f"repos/{self.repo}/releases/{release_id}", "--method", "PATCH",
                                          "-F", "draft=false", "--include"))
        except (FlowError, OSError, subprocess.SubprocessError):
            if self.release_by_id(release_id).get("draft") is not False:
                raise
        observed = self.release_by_id(release_id)
        if observed.get("draft") is not False or observed.get("target_commitish") != self.head:
            raise FlowError("release flip did not read back by ID")
        if self.receipt_asset(observed, raw) != asset_id:
            raise FlowError("release receipt changed during the flip")
        self.retire_candidate_ref(state.head)
        self.wait_for_pypi(release_id, rerun_failed=False)

    def release_run(self, *, authorized: bool, number: int | None = None, explicit_ci: int | None = None,
                    abandon_stale: bool = False) -> None:
        try:
            self.checkout()
        except UnpreparedCut:
            if number is not None or explicit_ci is not None:
                raise FlowError("prepare the release before selecting recovery evidence")
            self.prepare_cut(abandon_stale=abandon_stale)
            self.checkout()
        release_ci.require_on_main(self.root, self.head)
        state, draft = self.release_state(abandon_stale=abandon_stale)
        if draft is not None:
            release_id = positive_id(draft["id"], "GitHub release")
            if draft.get("target_commitish") != self.head:
                raise StaleRelease(f"release ID {release_id} targets {draft.get('target_commitish')}; expected {self.head}")
            if draft.get("draft") is False:
                if self.g3_capture is not None:
                    if state is None:
                        raise FlowError("G3 capture requires the recorded candidate run and attempt")
                    self.check_g3_capture(state, state.initial_ci_attempt + int(state.retry_requested))
                release_ci.verify_remote_tag(self.root, self.tag, self.head)
                assets = [asset for asset in draft["assets"] if asset["name"] == release_receipt.RECEIPT_NAME]
                if len(assets) != 1 or (state and assets[0]["id"] != state.staged_asset_id):
                    raise FlowError("published release does not match the staged receipt")
                if authorized:
                    self.wait_for_pypi(release_id, rerun_failed=True)
                else:
                    print(f"{self.tag} was already published on GitHub (release ID {release_id}).")
                return
            self.check_draft(draft)
        self.prepared(auto=True, number=number)
        if state is None:
            state = self.select_ci(explicit_ci)
            self.save_state(state)
            print(f"Bound CI run {state.ci_run_id} to {state.head}.", flush=True)
        elif explicit_ci is not None and explicit_ci != state.ci_run_id:
            raise FlowError("requested CI run differs from the recorded candidate")
        attempt = self.wait_for_ci(state)
        g3_result = self.check_g3_capture(state, attempt)
        if g3_result is not None:
            print(f"Authenticated G3 observation (live gate exit {g3_result}).", flush=True)
        self.prepare_draft(state, draft, attempt)
        self.publish(state, authorized=authorized)


def require_checklist(path: Path | None, version: str, *, head: str, receipt_sha256: str) -> None:
    """Require the signed pre-release review for this candidate and staged receipt."""
    resume = (f"At candidate HEAD {head}, run python -m tools.prerelease_check --version {version} "
              f"--receipt-sha256 {receipt_sha256} --out FILE, tick every judgment box after review, "
              f"then rerun python -m tools.release_flow run --version {version} --publish --checklist FILE")
    if path is None:
        raise FlowError(f"publishing needs --checklist. {resume}")
    errors = prerelease_check.signoff_errors(path.read_text(encoding="utf-8"), version,
                                            head=head, receipt_sha256=receipt_sha256)
    if errors:
        raise FlowError(f"checklist {path} is not signed off: {'; '.join(errors)}. {resume}")


def main(argv: list[str] | None = None, *, runner: Runner = run, root: Path | None = None,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--version", required=True, metavar="X.Y.Z")
    command = commands.add_parser("run", parents=[common])
    command.add_argument("--publish", action="store_true", help="publish after the hosted dry run passes")
    command.add_argument("--abandon-stale", action="store_true", help="archive stale files and remove their verified draft")
    command.add_argument("--pr", type=int, help="select the PR when merge lookup is ambiguous")
    command.add_argument("--ci-run-id", type=int, help="select an exact-HEAD recovery CI run")
    verify_local = commands.add_parser("verify-local", parents=[common], help="diagnose unsharded CI report provenance")
    verify_local.add_argument("--ci-run-id", required=True, type=int)
    prepare = commands.add_parser("prepare", parents=[common])
    prepare.add_argument("--pr", type=int, help="release PR number (inferred for a merged head)")
    prepare.add_argument("--evidence", type=Path, help="head-bound profile promotion approval")
    publish = commands.add_parser("publish", parents=[common], help="continue the release from its current state")
    publish.add_argument("--publish", action="store_true", help="publish after the hosted dry run passes")
    for release_command in (command, publish):
        release_command.add_argument("--host-python", type=Path, help="interpreter in the host PeerHub venv")
        release_command.add_argument(
            "--g3-capture", type=Path,
            help="verify an optional G3 capture using the external PEERHUB_G3_ALLOWED_SIGNERS file "
                 "(OpenSSH allowed signers, principal peerhub-g3)",
        )
        release_command.add_argument("--checklist", type=Path, metavar="FILE",
                                     help="signed pre-release review report (python -m tools.prerelease_check); "
                                          "required to publish")
    commands.add_parser("freeze", parents=[common])
    timing = commands.add_parser("timing", parents=[common])
    timing.add_argument("--pypi-at", required=True, type=datetime.fromisoformat, help="observed PyPI publication timestamp")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("--version must be X.Y.Z")
    if args.command == "run" and args.ci_run_id is not None and args.ci_run_id < 1:
        command.error("--ci-run-id must be positive")
    if args.command == "verify-local" and args.ci_run_id < 1:
        verify_local.error("--ci-run-id must be positive")
    try:
        checkout = root or (Path.cwd() if args.command == "verify-local" else ROOT)
        flow = ReleaseFlow(args.version, checkout, runner, sleep, clock)
        if args.command == "verify-local":
            digests = flow.verify_local(args.ci_run_id)
            print(json.dumps({"head": flow.head, "ci_run_id": args.ci_run_id, "report_sha256": digests}, indent=2))
            return 0
        with flow.lock():
            if args.command == "freeze":
                print(json.dumps(flow.freeze(), indent=2))
            elif args.command == "prepare":
                proof = json.loads(args.evidence.read_bytes()) if args.evidence else None
                flow.prepare(proof, args.pr)
            elif args.command == "timing":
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
            else:
                flow.host_python = args.host_python
                flow.g3_capture = args.g3_capture
                flow.checklist = args.checklist
                if signers := os.environ.get("PEERHUB_G3_ALLOWED_SIGNERS"):
                    flow.g3_allowed_signers = Path(signers)
                flow.release_run(authorized=args.publish, number=getattr(args, "pr", None),
                                 explicit_ci=getattr(args, "ci_run_id", None),
                                 abandon_stale=getattr(args, "abandon_stale", False))
    except HostUpgradePending as exc:
        _safe_print(exc, file=sys.stderr)
        return HOST_UPGRADE_PENDING_EXIT
    except (KeyboardInterrupt, FlowError, OSError, ValueError, KeyError, TypeError, AttributeError, ParseError, BadZipFile,
            subprocess.SubprocessError) as exc:
        message = "Release flow interrupted." if isinstance(exc, KeyboardInterrupt) else f"Release flow stopped: {exc}"
        _safe_print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
