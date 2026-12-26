"""Flat `peerhub ask` batches: one OS subprocess per task through the public CLI.

Identity, claims and idempotency stay in `ask`; this module validates and describes a manifest, derives stable stream/request ids,
runs at most N workers, classifies each worker's outcome (default UNCERTAIN) and cancels process trees.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, cast

from peerhub._model_config import (BATCH_CHAIN_ENV, BATCH_TIMEOUT_ENV, UNSET, AskTimeouts, SilenceInput, TotalInput,
                                   batch_timeout_scope, batch_worker_seconds, encode_batch_timeouts, format_timeout_event, format_timeout_policy,
                                   packaged_total_seconds, positive_seconds, resolve_ask_timeouts, silence_seconds,
                                   timeout_policy_payload, without_batch_timeout)
from peerhub.core import load_limits
from peerhub.core.helper_python import MAIN_MODULE_CODE, helper_python
from peerhub.core.load_limits import LOAD_WARNING_MESSAGES, ResourceSample
from peerhub.core.peer_kinds import BUILTIN_PEER_CHOICES, TASK_CLASSES, ProviderTraits, peer_kind
from peerhub.core.shell import format_shell_command
from peerhub.core.text import CAUSE_CHARS as CAUSE_CHARS, one_line_cause
from peerhub.core.workspace import store_scratch_dir
from peerhub.extensions.chain_storage import ChainAlreadyUsed as ChainAlreadyUsed, claim_chain
from peerhub.extensions.process_tree import creation_ticks, descendants_stopped, kill_process_tree, snapshot_descendants
from peerhub.extensions.runtime_contract import reply_verification, unique_json_object
from peerhub._reply_completeness import unresolved_reply_lifecycle

DEFAULT_TIMEOUT_S = packaged_total_seconds()
_creation_time = creation_ticks  # Compatibility for callers of the former local helper.
RESOURCE_POLL_SECONDS = load_limits.RESOURCE_POLL_SECONDS
RESOURCE_SAMPLE_MAX_AGE_SECONDS = 1.0
STDOUT_CAP = 4 * 1024 * 1024
STDERR_CAP = 64 * 1024
PROMPT_FILE_CAP = 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_PROMPT_KEY = "prompt"
_PROMPT_FILE_KEY = "prompt_file"
_ROLE_FILE_KEY = "role_file"
OVERLAP_READ = "read"
_TASK_FIELDS = {
    "task_id": "review",
    "peer": "<peer>",
    _PROMPT_KEY: "Review the code",
    _PROMPT_FILE_KEY: "prompt.txt",
    "workspace": ".",
    "profile": "<profile>",
    "writable": False,
    "web": False,
    "timeout_s": packaged_total_seconds("review"),
    "silence_timeout_s": "off",
    "class": "review",
    "overlap": OVERLAP_READ,
}
_KEYS = {*_TASK_FIELDS, _ROLE_FILE_KEY}
_PROMPT_CHOICE = f"exactly one of {_PROMPT_KEY} or {_PROMPT_FILE_KEY}"
_WARNING_MESSAGES = {
    **LOAD_WARNING_MESSAGES,
    "workspace_overlap": "writable tasks {first} and {second} have {relationship} workspaces",
    # #1226: on 2026-12-19 three parallel ag.opus reviews emptied 3P-5H in about four minutes (docs/adapters/ag.md#quota-pools)
    "third_party_parallel": ("tasks {tasks} can run in parallel on the ag third-party pool {pool}: one ag.opus review of "
                             "300-450k input tokens used about 30 pp of 3P-5H; use --max-parallel 1 or a G profile for some"),
}


def third_party_parallel_warning(pools_by_task: Mapping[str, Sequence[str]], max_parallel: int) -> str | None:
    """The `third_party_parallel` dry-run warning when two or more tasks spend an ag `3P-5H` pool and may overlap."""
    pool = "quota:ag:3P-5H"
    tasks = [task_id for task_id, pools in pools_by_task.items() if pool in pools]
    if max_parallel < 2 or len(tasks) < 2:
        return None
    return _WARNING_MESSAGES["third_party_parallel"].format(tasks=", ".join(tasks), pool="3P-5H")
DEFAULT_PROFILE_DISPLAY = "(peer default)"
RESOLVED_DEFAULT_PROFILE_DISPLAY = "(default: {profile})"
REPLAY_LINE = "replay: {settled} settled, {uncertain} uncertain"
_NOT_EXECUTED = "not_executed"
_QUOTA_REFUSAL_REASONS = {f"{_NOT_EXECUTED}:{reason}" for reason in ("quota_exhausted", "usage_limit")}
_QUOTA_REFUSED = "quota_refused"
_OUTCOME_BY_STATUS = {
    "COMPLETED": "ok",
    "FAILED": "failed",
    "BLOCKED": "failed",
    "UNCERTAIN": "uncertain",
    "UNVERIFIED": "uncertain",
}


class ManifestError(ValueError):
    """The manifest or batch options are invalid; nothing was launched."""


@dataclass(frozen=True)
class Task:
    task_id: str
    peer: str
    prompt: str
    workspace: Path | None
    profile: str | None
    writable: bool
    timeout_s: TotalInput = UNSET
    task_class: str | None = None
    overlap: str | None = None  # "read": a read-only task whose provider has no OS sandbox counts as a reader (#544)
    silence_timeout_s: SilenceInput = UNSET
    timeout_policy: AskTimeouts | None = None
    silence_mode: str | None = None
    role: str | None = None
    after: str | None = None
    chain_binding: tuple[str, str, str | None, str, str, str] | None = None
    chain_attempt: str | None = None
    web: bool = False


ArgvBuilder = Callable[..., Sequence[str]]


def _check_id(label: str, value: object) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None or not value.isascii():
        raise ManifestError(f"{label} must match [A-Za-z0-9._-]{{1,64}}")
    return value


def derive_ids(batch_id: str, task_id: str, *, chain: bool = False) -> tuple[str, str]:
    """(stream, request_id): pure functions of (batch_id, task_id); NUL-separated so tuples cannot collide."""
    _check_id("batch_id", batch_id)
    _check_id("task_id", task_id)
    if chain:
        identity = f"{batch_id}\0{task_id}".encode("ascii")
        stream = hashlib.sha256(b"peerhub:chain:stream:v1\0" + identity).hexdigest()[:20]
        request = hashlib.sha256(b"peerhub:chain:request:v1\0" + identity).hexdigest()[:20]
        return f"chain-{stream}", f"c-{request}"
    stream = hashlib.sha256(f"s\0{batch_id}\0{task_id}".encode()).hexdigest()[:20]
    request = hashlib.sha256(f"r\0{batch_id}\0{task_id}".encode()).hexdigest()[:20]
    return f"batch-{stream}", f"b-{request}"


def check_max_parallel(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ManifestError("--max-parallel must be an integer >= 1")
    return value


def manifest_help() -> str:
    example = {key: value for key, value in _TASK_FIELDS.items() if key != _PROMPT_FILE_KEY}
    return "\n".join((
        "Manifest example (task_id and peer required):",
        json.dumps({"tasks": [example]}, indent=2),
        f"or {_PROMPT_FILE_KEY} instead of {_PROMPT_KEY}",
        f"Dry-run warning kinds: {', '.join(_WARNING_MESSAGES)}",
        "--responses prints each completed task's reply in full (can be large).",
        "Reusing a --batch-id replays settled tasks. Reconcile uncertain rows first.",
    ))


def _os_reason(exc: BaseException) -> str:
    return str(exc.strerror or type(exc).__name__).lower() if isinstance(exc, OSError) else str(exc)


def targets_manifest(prompt_file: str | Path, targets: Sequence[str], *, batch_id: str, store_dir: str | Path,
                     task_class: str = "review", timeout_s: TotalInput = UNSET,
                     silence_timeout_s: SilenceInput = UNSET, create_workspaces: bool = True) -> list[Task]:
    """The one-command consultation (#523): one fresh read-only task per `PEER[:PROFILE]`, each in its own empty
    directory `<store dir>/work/batch/<batch-id>/<task-id>` (created when missing), through the manifest validator."""
    _check_id("batch_id", batch_id)
    store = Path(store_dir).resolve()
    root = store / "work" / "batch"
    rows: list[dict[str, Any]] = []
    for target in targets:
        peer, _, profile = target.partition(":")
        if not peer.strip() or (":" in target and not profile.strip()):
            raise ManifestError(f"--to needs PEER or PEER:PROFILE, got {target!r}")
        task_id = _check_id("task_id", profile or peer)
        workspace = root / batch_id / task_id
        # the ID pattern admits `.` and `..`, and a link anywhere on the path could lead elsewhere: the real path must
        # be exactly the expected one, inside the store
        if batch_id in (".", "..") or task_id in (".", "..") or os.path.normcase(workspace.resolve()) != os.path.normcase(workspace):
            raise ManifestError(f"task {task_id}: its directory {workspace.resolve()} is outside {root}")
        if workspace.is_dir() and any(workspace.iterdir()):
            raise ManifestError(f"task {task_id}: its directory {workspace} is not empty")
        row: dict[str, Any] = {"task_id": task_id, "peer": peer, _PROMPT_FILE_KEY: str(Path(prompt_file).resolve()),
                               "workspace": str(workspace)}
        if profile:
            row["profile"] = profile
        row["class"] = task_class
        if timeout_s is not UNSET:
            row["timeout_s"] = timeout_s
        if silence_timeout_s is not UNSET:
            row["silence_timeout_s"] = "off" if silence_timeout_s is None else silence_timeout_s
        rows.append(row)
    tasks = parse_manifest({"tasks": rows}, base=Path.cwd(), batch_id=batch_id)
    if create_workspaces:
        for task in tasks:
            task_timeouts(task, peer_kind(None, task.peer))
        for task in tasks:
            cast(Path, task.workspace).mkdir(parents=True, exist_ok=True)
    return tasks


def load_manifest(path: str | Path, *, batch_id: str, chain: bool = False) -> list[Task]:
    path = Path(path)
    try:
        doc: Any = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_json_object if chain else None)
    except (OSError, ValueError) as exc:
        raise ManifestError(f"cannot read manifest {path}: {_os_reason(exc)}") from exc
    return parse_manifest(doc, base=path.parent, batch_id=batch_id, chain=chain)


def _read_brief_file(value: object, *, base: Path, task: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"task {task}: {field} must be a non-empty path")
    path = base / value
    try:
        if path.stat().st_size > PROMPT_FILE_CAP:
            raise ManifestError(f"task {task}: {field} exceeds {PROMPT_FILE_CAP} bytes")
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ManifestError(f"task {task}: cannot read {field}: {_os_reason(exc)}") from exc


def parse_manifest(doc: Any, *, base: Path, batch_id: str, chain: bool = False) -> list[Task]:
    """Validate a manifest document; relative prompt files resolve against `base`."""
    if not isinstance(doc, dict) or set(cast(dict[str, Any], doc)) != {"tasks"} or not isinstance(doc["tasks"], list):
        raise ManifestError('manifest must be {"tasks": [...]}')
    rows = cast(list[Any], doc["tasks"])
    if not rows:
        raise ManifestError("manifest needs at least one task")
    tasks: list[Task] = []
    seen: set[str] = set()
    keys = _KEYS | {"after"} if chain else _KEYS
    for row in rows:
        if not isinstance(row, dict) or not set(cast(dict[str, Any], row)) <= keys:
            raise ManifestError(f"task has unknown keys: {sorted(set(cast(dict[str, Any], row)) - keys) if isinstance(row, dict) else row!r}")
        row = cast(dict[str, Any], row)
        tid = _check_id("task_id", row.get("task_id"))
        derive_ids(batch_id, tid)
        if tid in seen:
            raise ManifestError(f"duplicate task_id {tid!r}")
        seen.add(tid)
        peer = row.get("peer")
        if not isinstance(peer, str) or not peer.strip():
            raise ManifestError(f"task {tid}: peer is required")
        if (_PROMPT_KEY in row) == (_PROMPT_FILE_KEY in row):
            raise ManifestError(f"task {tid}: give {_PROMPT_CHOICE}")
        if _ROLE_FILE_KEY in row and _PROMPT_FILE_KEY not in row:
            raise ManifestError(f"task {tid}: {_ROLE_FILE_KEY} requires {_PROMPT_FILE_KEY}")
        role = _read_brief_file(row[_ROLE_FILE_KEY], base=base, task=tid, field=_ROLE_FILE_KEY) if _ROLE_FILE_KEY in row else None
        if _PROMPT_KEY in row:
            prompt = row[_PROMPT_KEY]
        else:
            prompt = _read_brief_file(row[_PROMPT_FILE_KEY], base=base, task=tid, field=_PROMPT_FILE_KEY)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ManifestError(f"task {tid}: {_PROMPT_KEY} must be non-empty text")
        try:
            timeout = positive_seconds(row["timeout_s"], "timeout_s") if "timeout_s" in row else UNSET
            silence = silence_seconds(row["silence_timeout_s"], "silence_timeout_s") if "silence_timeout_s" in row else UNSET
        except ValueError as exc:
            raise ManifestError(f"task {tid}: {exc}") from exc
        writable = row.get("writable", False)
        if not isinstance(writable, bool):
            raise ManifestError(f"task {tid}: writable must be true or false")
        web = row.get("web", False)
        if not isinstance(web, bool):
            raise ManifestError(f"task {tid}: web must be true or false")
        profile = row.get("profile")
        if profile is not None and (not isinstance(profile, str) or not profile.strip()):
            raise ManifestError(f"task {tid}: profile must be a non-empty string")
        ws = row.get("workspace")
        if ws is not None and (not isinstance(ws, str) or not ws.strip()):
            raise ManifestError(f"task {tid}: workspace must be a non-empty string")
        task_class = row.get("class")
        if "class" in row and task_class not in TASK_CLASSES:
            raise ManifestError(f"task {tid}: class must be one of {', '.join(TASK_CLASSES)}")
        overlap = row.get("overlap")
        if "overlap" in row and (overlap != OVERLAP_READ or writable):
            raise ManifestError(f'task {tid}: overlap must be "{OVERLAP_READ}", and only for a task that is not writable')
        after = _check_id("after", row["after"]) if "after" in row else None
        tasks.append(Task(tid, peer, prompt, Path(ws) if ws else None, profile, writable, timeout, task_class, overlap,
                          silence, role=role, after=after, web=web))
    if chain:
        validate_chain(tasks)
    return tasks


def _real(path: Path | None) -> str:
    return os.path.normcase(os.path.realpath(path if path is not None else Path.cwd()))


def task_timeouts(task: Task, adapter_kind: str | None) -> AskTimeouts:
    return resolve_ask_timeouts(task.task_class, adapter_kind, task.workspace or Path.cwd(),
                                total=task.timeout_s, silence=task.silence_timeout_s, writable=task.writable, profile=task.profile)


def _related(a: str, b: str) -> bool:
    return a == b or a.startswith(b.rstrip("\\/") + os.sep) or b.startswith(a.rstrip("\\/") + os.sep)


def validate_tasks(tasks: Sequence[Task], *, kind_of: Callable[[str], str | None],
                   traits_of: Callable[[str | None], ProviderTraits | None],
                   warnings: list[str] | None = None, create_workspaces: bool = False,
                   chain: bool = False) -> dict[str, str]:
    """Validate the entire manifest and return the workspace paths used for overlap checks.
    `traits_of(kind)` gives a provider's workspace facts (composed by the CLI, which knows the adapters)."""
    spaces: list[tuple[Task, str, bool]] = []
    workspaces: dict[str, str] = {}
    if chain:
        validate_chain(tasks)
    for t in tasks:
        kind = kind_of(t.peer)
        traits = traits_of(kind)
        if kind is None or traits is None:
            raise ManifestError(f"task {t.task_id}: unknown peer {t.peer!r} (register it with --adapter {BUILTIN_PEER_CHOICES})")
        if chain and (traits.workspace_access == "none" or traits.read_only_isolation != "os_sandbox"):
            raise ManifestError(f"task {t.task_id}: a chain requires an OS-enforced read-only seat")
        if t.writable and traits.workspace_access == "none":
            raise ManifestError(f"task {t.task_id}: {kind} has no workspace access; remove writable")
        if t.workspace is not None and not t.workspace.is_dir() and (not create_workspaces or t.workspace.exists()):
            raise ManifestError(f"task {t.task_id}: workspace {t.workspace} is not an existing directory")
        # A read-only task is a reader only when the OS enforces it (a sandbox) or the task opts in with `"overlap": "read"`.
        # A provider whose read-only mode is its own policy (plan mode, headless permission rules) counts as a writer:
        # a tool the policy misses could still write (#544).
        path = _real(t.workspace)
        workspaces[t.task_id] = path
        if traits.workspace_access == "none":
            continue  # an API task touches no workspace: it takes no part in the overlap comparisons
        policy_only = traits.read_only_isolation != "os_sandbox"
        spaces.append((t, path, t.writable or (policy_only and t.overlap != OVERLAP_READ)))
    if not any(writable for _, _, writable in spaces):
        return workspaces
    first_overlap = None
    for i, (ta, pa, wa) in enumerate(spaces):
        for tb, pb, wb in spaces[i + 1:]:
            if not (wa or wb) or not _related(pa, pb):
                continue
            if first_overlap is None:
                first_overlap = (f"workspace overlap between tasks {ta.task_id} and {tb.task_id}: "
                                 "a writer may not share or nest with another task "
                                 f'(a read-only task without an OS sandbox counts as a writer unless it sets "overlap": "{OVERLAP_READ}")')
                if warnings is None:
                    raise ManifestError(first_overlap)
            if warnings is not None and wa and wb:
                relationship = "equal" if pa == pb else "nested"
                warnings.append(_WARNING_MESSAGES["workspace_overlap"].format(
                    first=ta.task_id, second=tb.task_id, relationship=relationship))
    if first_overlap is not None:
        raise ManifestError(first_overlap)
    return workspaces


def validate_chain(tasks: Sequence[Task]) -> None:
    if not 2 <= len(tasks) <= RECEIPT_MAX_TASKS:
        raise ManifestError("a chain requires two to eight tasks")
    if len({task.task_id for task in tasks}) != len(tasks):
        raise ManifestError("a chain requires unique task IDs")
    previous = None
    for task in tasks:
        if task.writable or task.task_class not in ("lookup", "review", "vote"):
            raise ManifestError(f"task {task.task_id}: a chain requires a read-only lookup, review or vote")
        if task.after != previous:
            raise ManifestError(f"task {task.task_id}: after must name the immediately preceding task")
        previous = task.task_id


def _parse_result(stdout: str | bytes) -> dict[str, Any] | None:
    try:
        text = (stdout.decode("utf-8") if isinstance(stdout, bytes) else stdout).strip()
    except UnicodeDecodeError:
        return None
    starts = [0] + [m.end() for m in re.finditer(r"\n(?=\{)", text)]
    decoder = json.JSONDecoder(object_pairs_hook=unique_json_object)
    for start in starts:
        try:
            obj, end = decoder.raw_decode(text[start:])
        except ValueError:
            continue
        if isinstance(obj, dict) and not text[start + end:].strip():
            return cast(dict[str, Any], obj)
    return None


def classify_worker(returncode: int | None, stdout: str | bytes, *, overflow: bool = False, killed: bool = False,
                    timed_out: bool = False) -> tuple[str, str | None]:
    """Default UNCERTAIN: only explicit positive fields in the ask JSON prove another outcome (spec B5)."""
    if overflow:
        return "UNCERTAIN", "output_overflow"
    if timed_out:
        return "UNCERTAIN", "timeout"
    if killed:
        return "UNCERTAIN", "killed"
    result = _parse_result(stdout)
    if result is None:
        return "UNCERTAIN", "no_result"
    guidance = result.get("guidance")
    status = result.get("status")
    if reason := unresolved_reply_lifecycle(result):
        return "UNCERTAIN", reason
    if (isinstance(guidance, dict) and cast(dict[str, Any], guidance).get("code") == "ask_claim_held") or status == "pending_earlier_record":
        return "BLOCKED", "ask_claim_held" if status != "pending_earlier_record" else "pending_earlier_record"
    if status in ("delivered", "recovered_terminal"):
        if result.get("partial_response") is not None or (result.get("empty_response") is True and bool(result.get("response"))):
            return "UNVERIFIED", "reply_inconsistent"
        verification = reply_verification(result)
        if result.get("certainty") == "TERMINAL" and result.get("error") is None and verification != "complete":
            return "UNVERIFIED", f"reply_{verification}"
        if returncode != 0:
            return "UNCERTAIN", f"exit_{returncode}"
        if result.get("error") is not None:
            return "UNCERTAIN", "error_present"
        if result.get("certainty") != "TERMINAL":
            return "UNCERTAIN", f"certainty_{result.get('certainty')}"
        response = result.get("response")
        return ("COMPLETED", None) if isinstance(response, str) and response.strip() else ("UNVERIFIED", "empty_response")
    if status in ("denied_empty", "denied_partial"):
        return "UNVERIFIED", status
    if result.get("certainty") == "NOT_STARTED":
        return "FAILED", "cancelled_before_invoke" if status == "cancelled" else "not_started"
    if status == _NOT_EXECUTED or result.get("task_outcome") == "NOT_EXECUTED":
        reason = result.get("reason")
        return "FAILED", f"{_NOT_EXECUTED}:{reason}" if isinstance(reason, str) and reason else _NOT_EXECUTED
    error = result.get("error")
    code = cast(dict[str, Any], error).get("code") if isinstance(error, dict) else None
    if status in ("truncated", "incomplete"):  # API peers (#378): the reply ended and is not usable
        # #1226: an ag turn a provider limit ended after tool steps spent quota, so it is not `quota_refused`
        limit = result.get("refusal_reason")
        return "FAILED", f"incomplete:{limit}" if status == "incomplete" and limit in ("quota_exhausted", "usage_limit") else str(status)
    if code == "request_rejected":  # refused before anything was started
        return "FAILED", "request_rejected"
    return "UNCERTAIN", code if isinstance(code, str) and code else f"exit_{returncode}"


def _matches_task_reply(result: Mapping[str, Any], peer: str, stream: str, request: str) -> bool:
    record = result.get("record_id")
    return (isinstance(record, str) and bool(record) and record == result.get("requested_record_id")
            and (result.get("peer_id"), result.get("stream_id"), result.get("request_id")) == (peer, stream, request))


def exit_code(report: Mapping[str, Any]) -> int:
    return 0 if all(r["status"] == "COMPLETED" for r in report["tasks"]) else 1


def _denied_action_names(denied: object) -> list[str]:
    """Return unique tool names in first-seen order without detail suffixes (e.g. cc `Edit: a.py` -> `Edit`)."""
    if not isinstance(denied, list):
        return []
    names: list[str] = []
    for item in cast(list[Any], denied):
        if not isinstance(item, str):
            continue
        name = item.split(":", 1)[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def _cause(result: Mapping[str, Any] | None) -> str | None:
    """The ask's error message as one bounded line (#544): the pre-spawn cause a FAILED or UNCERTAIN row would otherwise lack."""
    if result is None:
        return None
    record, requested = result.get("record_id"), result.get("requested_record_id")
    if result.get("status") == "pending_earlier_record":  # the error is the earlier record's, not this task's: name the record
        return f"waiting on earlier record {record} of this stream" if isinstance(record, str) and record else None
    if isinstance(record, str) and isinstance(requested, str) and record != requested:
        return None  # the delivered record is another ask's: its error is not this task's cause
    error = result.get("error")
    message = cast(dict[str, Any], error).get("message") if isinstance(error, dict) else None
    if not isinstance(message, str) or message.startswith("Execution ended as "):  # the generic fallback names no cause
        return None
    return one_line_cause(message) or None


def _outcome_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys((*_OUTCOME_BY_STATUS.values(), _QUOTA_REFUSED), 0)
    for row in rows:
        status = row["status"]
        outcome = _OUTCOME_BY_STATUS[status]
        if status == "FAILED" and row.get("reason") in _QUOTA_REFUSAL_REASONS:
            outcome = _QUOTA_REFUSED
        counts[outcome] += 1
    return counts


def default_argv_builder(t: Task, *, stream: str, request_id: str, db: str, query_file: Path) -> list[str]:
    # #1131: a `peerhub/` package in the batch's cwd (the ask's default workspace) or PYTHONPATH never runs as a worker.
    argv = [*helper_python(MAIN_MODULE_CODE), "--db", os.path.abspath(db), "ask", t.peer, "--query-file", str(query_file),
            "--stream", stream, "--request-id", request_id, "--json"]
    if t.timeout_policy is None:
        if t.timeout_s is not UNSET:
            argv += ["--timeout-seconds", str(t.timeout_s)]
        if t.silence_timeout_s is not UNSET:
            argv += ["--silence-timeout-seconds", "off" if t.silence_timeout_s is None else str(t.silence_timeout_s)]
    if t.profile:
        argv += [f"--profile={t.profile}"] if t.profile.startswith("-") else ["--profile", t.profile]
    if t.workspace is not None:
        argv += ["-w", str(t.workspace)]
    if t.writable:
        argv.append("--writable")
    if t.web:
        argv.append("--web")
    if t.task_class:
        argv += ["--class", t.task_class]
    return argv


# ---- process-tree containment ----------------------------------------------------------------------------------------
def kill_tree_confirmed(proc: subprocess.Popen[Any], *, wait_s: float = 5.0) -> bool:
    victims = snapshot_descendants(proc.pid) if proc.poll() is None else None
    signalled = kill_process_tree(proc)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            if not signalled or victims is None:
                return False
            if descendants_stopped(proc.pid, victims):
                return True
        time.sleep(0.05)
    return False


def _drain(stream: Any, cap: int, sink: bytearray, flag: threading.Event | None,
           eof: threading.Event | None = None) -> None:
    try:
        while chunk := stream.read(65536):
            room = cap - len(sink)
            if room > 0:
                sink.extend(chunk[:room])
            if len(chunk) > room and flag is not None:
                flag.set()
        if eof is not None:
            eof.set()
    except (OSError, ValueError):
        pass


def _launch_flags() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def run_batch(tasks: Sequence[Task], *, batch_id: str, max_parallel: int, db: str, argv_builder: ArgvBuilder = default_argv_builder,
              cancel: threading.Event | None = None, grace_s: float = 30.0, responses: bool = False,
              receipt_only: bool = False, summary_only: bool = False, chain: bool = False,
              resource_reader: Callable[[], ResourceSample] | None = None,
              read_terminal: Callable[[Task, str, str], dict[str, Any] | None] | None = None) -> dict[str, Any]:
    check_max_parallel(max_parallel)
    tasks = [t if t.timeout_policy is not None else replace(t, timeout_policy=task_timeouts(t, peer_kind(None, t.peer)))
             for t in tasks]
    payloads: dict[str, str] = {}
    for t in tasks:
        stream, request = derive_ids(batch_id, t.task_id, chain=chain)
        assert t.timeout_policy is not None
        scope = batch_timeout_scope(batch_id, t.task_id, db, stream, request, t.peer, t.workspace)
        payloads[t.task_id] = encode_batch_timeouts(scope, t.timeout_policy)
    cancel = cancel or threading.Event()
    resource_reader = resource_reader or load_limits.read_resources
    rows: dict[str, dict[str, Any]] = {}

    def blocked(t: Task, reason: str) -> dict[str, Any]:
        stream, request = derive_ids(batch_id, t.task_id, chain=chain)
        assert t.timeout_policy is not None
        return {"task_id": t.task_id, "peer": t.peer, "web": t.web, "stream": stream, "status": "BLOCKED", "request_id": request,
                "elapsed_s": 0.0, "reason": reason, "timeout_event": None,
                "timeout_policy": timeout_policy_payload(t.timeout_policy, t.silence_mode)}

    def work(t: Task, tmp: Path, launched: list[subprocess.Popen[Any]]) -> dict[str, Any]:
        stream, request = derive_ids(batch_id, t.task_id, chain=chain)
        assert t.timeout_policy is not None
        row = {"task_id": t.task_id, "peer": t.peer, "web": t.web, "stream": stream, "request_id": request,
               "timeout_policy": timeout_policy_payload(t.timeout_policy, t.silence_mode), "timeout_event": None}
        # Task IDs are case-sensitive and can be Windows device names.
        query = tmp / f"{request}.txt"
        try:
            query.write_bytes(t.prompt.encode("utf-8"))
        except OSError as exc:
            return {**row, "status": "FAILED", "reason": f"query_write_failed:{type(exc).__name__}", "elapsed_s": 0.0}
        out, err = bytearray(), bytearray()
        overflow, stdout_eof, stderr_eof = threading.Event(), threading.Event(), threading.Event()
        argv = list(argv_builder(t, stream=stream, request_id=request, db=db, query_file=query))
        try:
            # #374: the child ask records which batch task started it (caller evidence); raw ids as the user gave them.
            env = {**without_batch_timeout(os.environ), "PEERHUB_BATCH_ID": batch_id, "PEERHUB_BATCH_TASK": t.task_id,
                   BATCH_TIMEOUT_ENV: payloads[t.task_id]}
            if chain:
                env[BATCH_CHAIN_ENV] = _compact_json(
                    [t.chain_binding, hashlib.sha256(t.prompt.encode("utf-8")).hexdigest(), t.chain_attempt])
                argv.append("--fresh")
                if cancel.is_set():
                    return blocked(t, "cancelled")
            started = time.monotonic()
            proc = subprocess.Popen(argv, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_launch_flags())
        except OSError as exc:
            return {**row, "status": "FAILED", "reason": f"spawn_failed:{type(exc).__name__}", "elapsed_s": 0.0}
        launched.append(proc)
        readers = [threading.Thread(target=_drain, args=(proc.stdout, STDOUT_CAP, out, overflow, stdout_eof), daemon=True),
                   threading.Thread(target=_drain, args=(proc.stderr, STDERR_CAP, err, None, stderr_eof), daemon=True)]
        for r in readers:
            r.start()
        worker_limit = batch_worker_seconds(t.timeout_policy.total_seconds, grace_s)
        deadline = started + worker_limit
        killed = timed_out = unconfirmed = False
        while proc.poll() is None:
            if cancel.is_set() or overflow.is_set() or time.monotonic() >= deadline:
                timed_out = not cancel.is_set() and not overflow.is_set()
                killed = cancel.is_set()
                unconfirmed = not kill_tree_confirmed(proc)
                break
            time.sleep(0.05)
        drain_deadline = time.monotonic() + 5
        for r in readers:
            r.join(max(0, drain_deadline - time.monotonic()))
        # A descended process may retain either inherited pipe after its parent exits.
        open_pipe = next((name for name, reader in zip(("stdout", "stderr"), readers) if reader.is_alive()), None)
        read_failed = next((name for name, eof in (("stdout", stdout_eof), ("stderr", stderr_eof)) if not eof.is_set()), None)
        worker_stdout = bytes(out) if not (open_pipe or read_failed or overflow.is_set()) else b""
        status, reason = classify_worker(proc.returncode, worker_stdout, overflow=overflow.is_set(),
                                         killed=killed, timed_out=timed_out)
        if unconfirmed:
            status, reason = "UNCERTAIN", "kill_unconfirmed"
        elif killed:
            reason = "cancelled"
        elif open_pipe:
            status, reason = "UNCERTAIN", f"{open_pipe}_open"
        elif read_failed:
            status, reason = "UNCERTAIN", f"{read_failed}_read_failed"
        result = _parse_result(worker_stdout)
        identity_failed = False
        if result is not None and result.get("status") in ("delivered", "recovered_terminal"):
            identity_failed = not _matches_task_reply(result, t.peer, stream, request)
            if identity_failed:
                result = None
                if not (killed or unconfirmed or timed_out or overflow.is_set()):
                    status, reason = "UNVERIFIED", "reply_identity_mismatch"
        if (not (unconfirmed or killed or open_pipe or read_failed or identity_failed)
                and (not chain or not (timed_out or overflow.is_set() or cancel.is_set()))
                and (timed_out or result is None) and read_terminal is not None):
            try:
                settled = read_terminal(t, stream, request)
            except Exception:  # unavailable durable proof leaves the watchdog outcome uncertain
                settled = None
            if settled is not None and (settled.get("status") not in ("delivered", "recovered_terminal")
                                        or _matches_task_reply(settled, t.peer, stream, request)):
                result = settled
                status, reason = classify_worker(0, json.dumps(result))
        session = result.get("session") if isinstance(result, dict) else None
        out_row: dict[str, Any] = {**row, "status": status, "elapsed_s": round(time.monotonic() - started, 3)}
        if result is not None:
            out_row.update({key: result[key] for key in ("timeout_policy", "timeout_event", "blocked_by", "background_cause",
                                                        "cc_local_settings", "next_action", "test_scratch")
                            if key in result})
        if timed_out:
            out_row["timeout_event"] = dict(kind="batch_watchdog", limit_seconds=worker_limit,
                                            termination_confirmed=not unconfirmed)
        if reason:
            out_row["reason"] = reason
        if isinstance(session, dict) and isinstance(cast(dict[str, Any], session).get("handle"), str):
            out_row["session"] = session["handle"]
        guidance = result.get("guidance") if result is not None else None
        explain = cast(dict[str, Any], guidance).get("explain_cmd") if isinstance(guidance, dict) else None
        denied = _denied_action_names(result.get("denied_actions") if result is not None else None)
        if denied:  # tool names only, no paths or command details (#371, #391, #493)
            out_row["denied_actions"] = denied
        cause = _cause(result) if status != "COMPLETED" and not denied else None  # denied tool names already say why
        if cause:
            out_row["cause"] = cause
        changes: object = result.get("workspace_changes") if result is not None else None
        if isinstance(changes, dict) and cast(dict[str, Any], changes).get("status") == "observed":
            out_row["workspace_changes"] = changes  # #515
        if status != "COMPLETED" and isinstance(explain, str) and explain:
            out_row["next"] = [explain]
        if responses and status == "COMPLETED" and result is not None:
            out_row["response"] = result["response"]  # the stored reply, as printed by `ask --json`
        if summary_only and status == "COMPLETED" and result is not None and _matches_task_reply(result, t.peer, stream, request):
            out_row["response_position"] = result.get("response_position")
        if receipt_only and result is not None and not (killed or unconfirmed or timed_out and status == "UNCERTAIN"):
            located = reason != "reply_inconsistent" and _matches_task_reply(result, t.peer, stream, request)
            out_row.update({key: result[key] for key in (
                "certainty", "error", "output_truncated", "reply_complete", "reply_completeness_version", "empty_response",
                "scope_breach", "read_only_check"
            ) if key in result})
            if status == "COMPLETED":
                out_row["response"] = result["response"]
            if located:
                out_row.update({key: result[key] for key in ("record_id", "requested_record_id", "response_record_id", "response_position", "stream_id")
                                if key in result})
            elif result.get("status") == "pending_earlier_record" and (
                    result.get("peer_id"), result.get("stream_id"), result.get("request_id")) == (t.peer, stream, request):
                out_row["record_id"] = result.get("record_id")
            out_row["class"] = t.task_class
            if status == "COMPLETED" or result.get("status") not in ("delivered", "recovered_terminal"):
                out_row["ask_status"] = result.get("status") or status
        return out_row

    def supervise(t: Task, tmp: Path) -> None:
        launched: list[subprocess.Popen[Any]] = []
        started = time.monotonic()
        try:
            row = blocked(t, "cancelled") if cancel.is_set() else work(t, tmp, launched)
        except Exception as exc:
            reason = f"worker_error:{type(exc).__name__}" if launched else f"worker_setup_error:{type(exc).__name__}"
            if launched:
                proc = launched[0]
                try:
                    if kill_tree_confirmed(proc):
                        proc.wait(timeout=5)
                        for pipe in (proc.stdout, proc.stderr):
                            if pipe is not None:
                                pipe.close()
                    else:
                        reason += ":kill_unconfirmed"
                except Exception as cleanup_exc:
                    reason += f":cleanup_error:{type(cleanup_exc).__name__}"
            row = {**blocked(t, ""), "status": "UNCERTAIN" if launched else "FAILED", "reason": reason,
                   "elapsed_s": round(time.monotonic() - started, 3)}
        rows[t.task_id] = row

    scratch = store_scratch_dir(db)
    scratch.mkdir(parents=True, exist_ok=True)
    workers = max(1, min(max_parallel, len(tasks)))
    waiting_reported = False
    sample_expires = -math.inf
    warnings: list[str] = []
    with (tempfile.TemporaryDirectory(prefix="peerhub-batch-", dir=scratch) as d,
          ThreadPoolExecutor(max_workers=workers) as executor):
        tmp = Path(d)
        in_flight: set[Future[None]] = set()
        for task in tasks:
            if len(in_flight) >= workers:
                _, in_flight = wait(in_flight, return_when=FIRST_COMPLETED)
            # Low resources hold further launches while asks run; with none running the task starts (with the
            # warning), so a machine that never recovers cannot stall the batch forever.
            while not cancel.is_set():
                if time.monotonic() >= sample_expires:
                    warnings = load_limits.load_warnings(resource_reader().facts())
                    sample_expires = time.monotonic() + RESOURCE_SAMPLE_MAX_AGE_SECONDS
                in_flight = {future for future in in_flight if not future.done()}
                if not warnings or not in_flight:
                    if warnings and not summary_only:
                        print(f"batch: starting with no ask running ({'; '.join(warnings)})", file=sys.stderr, flush=True)
                    break
                if not waiting_reported and not summary_only:
                    print(f"batch: waiting for machine resources ({'; '.join(warnings)})", file=sys.stderr, flush=True)
                    waiting_reported = True
                _, in_flight = wait(in_flight, timeout=RESOURCE_POLL_SECONDS, return_when=FIRST_COMPLETED)
            if cancel.is_set():
                rows[task.task_id] = blocked(task, "cancelled")
            else:
                in_flight.add(executor.submit(supervise, task, tmp))
    results: list[dict[str, Any]] = []
    diag = ["peerhub", "--db", os.path.abspath(db), "diag"]
    for t in tasks:
        try:
            row = rows[t.task_id]
        except KeyError as exc:
            row = {**blocked(t, f"missing_worker_result:{type(exc).__name__}"), "status": "UNCERTAIN"}
        if row["status"] != "COMPLETED":
            row["next"] = [
                format_shell_command([*diag, "running", "--peer", t.peer]),
                format_shell_command([*diag, "health", "--stream", row["stream"]]),
                *row.get("next", ()),
            ]
        results.append(row)
    return {"batch_id": batch_id, "max_parallel": max_parallel, "tasks": results, "outcomes": _outcome_counts(results)}


RECEIPT_MAX_TASKS = 8
_REVIEW_SCORE = re.compile(r"SCORE: (0|[1-9][0-9]?|100)/100")
_REVIEW_MARKER = re.compile(r"\s*(?:VERDICT:|SCORE:|(?:END )?REPORT\s*$)", re.IGNORECASE)
_REVIEW_PREFIX = re.compile(r"^\s*(?:(?:[-*+]|[0-9]+[.)])\s+(?:\[[ xX]\]\s+)?|#{1,6}\s+|>\s*)*")
_REVIEW_BLOCKER = re.compile(r"(?:SAFETY|BLOCKERS?)\b", re.IGNORECASE)
_REVIEW_CLEAR = re.compile(r"(?:SAFETY|BLOCKERS?)\s*:\s*none\.?\s*", re.IGNORECASE)
_REVIEW_LINK = re.compile(r"\[([^\]]+)\](?:\([^)]*\)|\[[^\]]*\])?")


def _review_line(line: str) -> str:
    text = _REVIEW_PREFIX.sub("", line).translate(str.maketrans("", "", "*_`"))
    return _REVIEW_LINK.sub(r"\1", text).strip().rstrip("#").strip()


def _review_blocker(heading: str) -> bool:
    return _REVIEW_BLOCKER.match(heading) is not None and _REVIEW_CLEAR.fullmatch(heading) is None


class ReviewFormatError(ValueError):
    def __init__(self, index: int, expected: str):
        super().__init__(expected)
        self.index = index


def parse_review_lines(lines: list[str]) -> tuple[str, int, str, bool]:
    if not lines or lines[0] not in ("VERDICT: AGREE", "VERDICT: OBJECT"):
        raise ReviewFormatError(0, "VERDICT: AGREE or VERDICT: OBJECT")
    score = _REVIEW_SCORE.fullmatch(lines[1]) if len(lines) > 1 else None
    if score is None:
        raise ReviewFormatError(1, "SCORE: N/100 (integer N from 0 to 100)")
    if len(lines) < 3 or lines[2] != "REPORT":
        raise ReviewFormatError(2, "REPORT")

    blocked = False
    for index in range(3, len(lines)):
        if lines[index] == "END REPORT":
            report = "\n".join(lines[3:index])
            if not report.strip():
                raise ReviewFormatError(3, "a nonempty report")
            if index + 1 != len(lines):
                raise ReviewFormatError(index + 1, "end of file after END REPORT")
            return lines[0].removeprefix("VERDICT: "), int(score[1]), report, blocked
        for part in lines[index].splitlines():
            heading = _review_line(part)
            if _REVIEW_MARKER.match(heading):
                raise ReviewFormatError(index, "a finding without a nested review marker")
            blocked |= _review_blocker(heading)
    raise ReviewFormatError(len(lines), "END REPORT")


def parse_review_receipt(response: str) -> tuple[str, int, str, bool] | None:
    text = response.replace("\r\n", "\n").replace("\r", "\n")
    try:
        return parse_review_lines(text.removesuffix("\n").split("\n"))
    except ReviewFormatError:
        return None


def receipt_scope(result: Mapping[str, Any], *, expected: bool = False) -> str:
    breach = result.get("scope_breach")
    if isinstance(breach, dict):
        facts = cast(dict[str, Any], breach)
        if type(facts.get("count")) is int and facts["count"] > 0:
            return "breach"
        if facts.get("status") == "observed" and facts.get("count") == 0 and not facts.get("partial"):
            return "observed_clean"
        return "unknown"
    return "unknown" if expected else "not_requested"


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _bounded_receipt_field(value: object, limit: int = 256) -> str | None:
    return value if isinstance(value, str) and value and len(_compact_json(value)) <= limit else None


def format_receipt(results: Sequence[Mapping[str, Any]], *, batch_id: str | None = None) -> str:
    """Expose bounded evidence attributed to this request, plus the exact stored record locator."""
    rows: list[dict[str, Any]] = []
    for result in results:
        record_id = result.get("record_id")
        attributed = isinstance(record_id, str) and bool(record_id) and record_id == result.get("requested_record_id")
        lifecycle_failure = unresolved_reply_lifecycle(result)
        status = result.get("status") if lifecycle_failure else result.get("ask_status", result.get("status"))
        if lifecycle_failure and status in ("delivered", "recovered_terminal", "COMPLETED"):
            status = "uncertain"
        if status not in ("delivered", "recovered_terminal", "not_executed", "failed_not_started", "cancelled",
                          "uncertain", "blocked_uncertain", "pending_earlier_record", "denied_empty", "denied_partial",
                          "incomplete", "truncated", "COMPLETED", "FAILED", "BLOCKED", "UNCERTAIN", "UNVERIFIED", "error"):
            status = "error"
        stream, response_id, position = (result.get(key) for key in ("stream_id", "response_record_id", "response_position"))
        locator = (attributed and all(_bounded_receipt_field(item) for item in (stream, response_id))
                   and type(position) is int and 0 < position <= 2**63 - 1)
        scope = result.get("scope") or receipt_scope(result)
        if scope not in ("not_requested", "observed_clean", "breach", "unknown"):
            scope = "unknown"
        response = result.get("response")
        verification = reply_verification(result)
        complete = (not lifecycle_failure and attributed and status in ("delivered", "recovered_terminal", "COMPLETED")
                    and result.get("certainty") == "TERMINAL" and result.get("error") is None
                    and isinstance(response, str) and bool(response.strip())
                    and verification == "complete" and not result.get("empty_response"))
        review = result.get("class") in ("review", "vote")
        parsed = parse_review_receipt(response) if complete and review and isinstance(response, str) else None
        verdict, score, report, blocker = parsed if parsed is not None else (None, None, None, False)
        inspect = (not locator or not complete or bool(result.get("denied_actions"))
                   or scope in ("breach", "unknown") or blocker or (review and parsed is None)
                   or (report is not None and len(_compact_json(report)) > 768))
        rows.append(dict(task_id=result.get("task_id"), status=status, scope=scope,
                         verdict=verdict if not inspect or verdict == "OBJECT" else None,
                         score=None if inspect else score, report=None if inspect else report, inspect=inspect,
                         stream=stream if locator else None, response_record_id=response_id if locator else None,
                         response_position=position if locator else None))
        if isinstance(result.get("web"), bool):
            rows[-1]["web"] = result["web"]
        check = result.get("read_only_check")
        if isinstance(check, dict) and cast(dict[str, object], check).get("status") == "unconfirmed":
            rows[-1]["read_only_check"] = "unconfirmed"
        if attributed and result.get("certainty") == "TERMINAL" and verification != "complete":
            rows[-1]["reply_verification"] = verification
        if isinstance(timeout := result.get("timeout_event"), dict):
            event = cast(dict[str, Any], timeout)
            kind = _bounded_receipt_field(event.get("kind"), limit=80)
            limit = event.get("limit_seconds")
            confirmed = event.get("termination_confirmed")
            if kind and isinstance(limit, (int, float)) and not isinstance(limit, bool) and 0 <= limit < 1e9:
                rows[-1]["timeout_event"] = dict(kind=kind, limit_seconds=limit,
                                                  termination_confirmed=confirmed if type(confirmed) is bool else None)
                if event.get("signal_attribution") in ("confirmed", "unknown"):
                    rows[-1]["timeout_event"]["signal_attribution"] = event["signal_attribution"]
        if batch_id is None:
            reason = _bounded_receipt_field(lifecycle_failure or result.get("reason"), limit=160)
            if reason:
                rows[-1]["reason"] = reason
            elif "timeout_event" in rows[-1]:
                rows[-1]["reason"] = f"timeout_{rows[-1]['timeout_event']['kind']}"
        if batch_id is not None and (not complete or not locator):
            reason = lifecycle_failure or result.get("reason")
            recovery = {
                "task_stream": _bounded_receipt_field(result.get("stream", stream)),
                "request_id": _bounded_receipt_field(result.get("request_id")),
                "reason": (_bounded_receipt_field(reason, limit=160) or "worker_failure")
                if isinstance(reason, str) and reason else None,
                "blocking_record_id": _bounded_receipt_field(record_id) if status == "pending_earlier_record" else None,
            }
            rows[-1].update({key: value for key, value in recovery.items() if value is not None})
    return _compact_json(dict(batch_id=_bounded_receipt_field(batch_id), rows=rows))


CHAIN_REVIEW_FRAME = ("\n\nReturn exactly this report frame, with your verdict, score and review in place of the placeholders.\n"
                      "VERDICT: AGREE or OBJECT\nSCORE: N/100\nREPORT\n<review>\nEND REPORT")


def run_chain(tasks: Sequence[Task], *, batch_id: str, db: str, cancel: threading.Event,
              read_terminal: Callable[[Task, str, str], dict[str, Any] | None] | None = None,
              raw_db: str | None = None) -> bytes:
    """Claim once, commit each serial gate before starting its successor, then commit the final receipt."""
    validate_chain(tasks)
    _check_id("batch_id", batch_id)
    frozen: list[dict[str, Any]] = []
    prepared: list[Task] = []
    for task in tasks:
        derive_ids(batch_id, task.task_id, chain=True)
        if task.chain_binding is None:
            raise ManifestError(f"task {task.task_id}: missing preflight chain binding")
        policy = task.timeout_policy or task_timeouts(task, task.chain_binding[0])
        prepared.append(replace(task, timeout_policy=policy, chain_attempt=uuid.uuid4().hex))
        frozen.append({"task_id": task.task_id, "peer": task.peer, "binding": task.chain_binding,
                       "class": task.task_class, "prompt": task.prompt, "after": task.after,
                       "timeouts": timeout_policy_payload(policy, task.silence_mode)})
    digest = hashlib.sha256(b"peerhub:chain:claim:v1\0" + batch_id.encode("ascii")).hexdigest()
    task_digest = hashlib.sha256(_compact_json(frozen).encode("ascii")).hexdigest()
    rows: list[dict[str, Any]] = []
    completed = False
    if raw_db is not None and os.path.normcase(os.path.abspath(raw_db)) != os.path.normcase(db):
        raise ManifestError("chain store path resolves through an alias")
    with claim_chain(raw_db or db, digest) as evidence:
        def publish_final(*, completed: bool) -> bytes:
            final = _compact_json(dict(batch_id=batch_id, rows=rows, event="chain_completed",
                                       status="completed" if completed else "blocked"))
            raw = (final + "\n").encode("ascii")
            evidence.publish("final.json", raw)
            return raw

        try:
            claim = dict(schema_version=1, batch_id=batch_id, tasks_sha256=task_digest)
            evidence.publish("claim.json", (_compact_json(claim) + "\n").encode("ascii"))
            for step, task in enumerate(prepared, 1):
                if cancel.is_set():
                    break
                result: dict[str, Any]
                try:
                    report = run_batch([task], batch_id=batch_id, max_parallel=1, db=db, cancel=cancel,
                                       receipt_only=True, chain=True, read_terminal=read_terminal)
                    result, = report["tasks"]
                except OSError as exc:
                    stream, request = derive_ids(batch_id, task.task_id, chain=True)
                    result = dict(task_id=task.task_id, stream=stream, request_id=request, status="UNCERTAIN",
                                  reason=f"worker_error:{type(exc).__name__}")
                if cancel.is_set() or result["status"] != "COMPLETED":
                    result = {**result, "certainty": "UNCERTAIN"}
                    if cancel.is_set():
                        result.update(ask_status="uncertain", reason="cancelled")
                result["class"] = task.task_class
                row, = json.loads(format_receipt([result], batch_id=batch_id))["rows"]
                advance = (not cancel.is_set() and result["status"] == "COMPLETED" and not row["inspect"]
                           and (task.task_class == "lookup" or row["verdict"] == "AGREE"))
                evidence.publish(f"step-{step}.json", (_compact_json({**row, "decision": "advance" if advance else "block"})
                                                      + "\n").encode("ascii"))
                rows.append(row)
                if not advance:
                    break
            else:
                completed = not cancel.is_set()
        except BaseException:
            # Keep the original error if the evidence store also fails.
            with suppress(BaseException):
                publish_final(completed=False)
            raise
        return publish_final(completed=completed)


def render_summary(report: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for row in report["tasks"]:
        if row["status"] == "COMPLETED":
            position = row.get("response_position")
            detail = f"reply={row['stream']}@{position}" if type(position) is int and position > 0 else f"stream={row['stream']}"
        else:
            failure = one_line_cause(row.get("reason") or "worker_failure")
            detail = f"class={failure}"
        lines.append(f"{row['task_id']} {row['status']} {detail}")
    return "\n".join(lines)


def render_text(report: Mapping[str, Any]) -> str:
    lines = [f"batch {report['batch_id']} max-parallel {report['max_parallel']}"]
    for r in report["tasks"]:
        lines.append(f"{r['task_id']:<24} {r['peer']:<8} {r['status']:<10} {r.get('reason') or ''}".rstrip())
        if isinstance(r.get("cause"), str):
            lines.append(f"    cause: {r['cause']}")
        denied = _denied_action_names(r.get("denied_actions"))
        if denied:
            lines.append(f"    denied: {', '.join(denied)}")
        changes = r.get("workspace_changes")
        if isinstance(changes, dict) and isinstance(changed := cast(dict[str, Any], changes).get("summary"), str):
            lines.append(f"    {changed}")
        if r.get("next"):
            lines.append(f"    next: {', '.join(r['next'])} (request_id={r['request_id']})")
        if "timeout_policy" in r:
            lines.append(f"    {format_timeout_policy(r['timeout_policy'])}")
        if event_line := format_timeout_event(r):
            lines.append(f"    {event_line}")
    outcomes = report.get("outcomes")
    if outcomes is None:
        outcomes = _outcome_counts(report["tasks"])
    summary = ", ".join(f"{outcome} {count}" for outcome, count in outcomes.items() if count)
    lines.append(f"outcomes: {summary}".rstrip())
    for r in report["tasks"]:
        if "response" in r:
            lines += [f"--- {r['task_id']} reply ---", r["response"]]
    return "\n".join(lines)
