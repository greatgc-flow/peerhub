"""Codex CLI arguments and terminal output."""
from __future__ import annotations

import ctypes
import json
import ntpath
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from peerhub.extensions.adapters.common import ProviderSpec, catalog_slug, json_lines
from peerhub.extensions.adapters.cx_rules import (
    KEEP_RULES_CHAIN_REFUSAL, KEEP_RULES_ENV, KEEP_RULES_OPTION, execpolicy_guard, keep_rules,
)
from peerhub.extensions.adapters.event_parser import CX_TOOL_ITEMS, parse_event_reply, parse_provider_events
from peerhub.extensions.adapters.process import BoundedProcess, ProcessResult, WorkerStartFailure, decode_stderr
from peerhub.extensions.adapters.structured import STRUCTURED_OPTION, json_object
from peerhub.extensions.win_job import Job, open_ask_job

# codex retries a broken stream and says so in an `error` event: `Reconnecting... 2/5 (<the failure>)`. That is a progress
# notice, not the end: the turn may still complete, and when it does not the failure inside is the cause.
_RECONNECT = re.compile(r"Reconnecting\.\.\.\s+(\d+)\s*/\s*(\d+)(?:\s+\((.*?)\)?)?\s*$", re.DOTALL)
_CONNECTION_BREAK = re.compile(r"stream\s+disconnected|connection\s+(?:reset|closed|lost)|error\s+sending\s+request", re.IGNORECASE)
_CONTENT_FILTER_PREFIX = "This content was flagged for possible cybersecurity risk."
_CONTENT_FILTER_CAUSE = "the provider's content filter blocked the request"
_SCRATCH_PARENT = "PEERHUB_TEST_SCRATCH_PARENT"
_SCRATCH_ENV = "PEERHUB_TEST_SCRATCH"
_SCRATCH_PROBE = (
    "from pathlib import Path; import sys; "
    "directory = Path(sys.argv[1]) / 'restricted-token-probe'; directory.mkdir(); "
    "file = directory / 'nonce'; nonce = bytes.fromhex(sys.argv[2]); "
    "file.write_bytes(nonce); print(file.read_bytes().hex()); file.unlink(); directory.rmdir()"
)


def _literal_path(path: Path) -> Path:
    # Names created by Windows native APIs can contain trailing dots/spaces.
    # Preserve the directory entry's spelling when opening it for deletion.
    name = str(path)
    if name.startswith("\\\\?\\"):
        return path
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


@contextmanager
def _pin_entry(path: Path, *, delete: bool = False) -> Generator[tuple[ctypes.CDLL, int]]:
    """Open the entry itself and deny rename/replacement while inspecting its name."""
    kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    open_entry = kernel.CreateFileW
    open_entry.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_entry.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # Metadata-only opens do not participate in Windows share checks.
    access = 0x80 | (0x10000 if delete else 1)  # READ_ATTRIBUTES | DELETE or LIST_DIRECTORY
    # FILE_SHARE_READ, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT.
    handle = open_entry(str(path), access, 1, None, 3, 0x02200000, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise OSError("cannot pin scratch entry")
    try:
        yield kernel, handle
    finally:
        close(handle)


def _entry_attributes(kernel: ctypes.CDLL, handle: int) -> int:
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    query.restype = wintypes.BOOL
    attributes_and_tag = (wintypes.DWORD * 2)()
    if not query(handle, 9, ctypes.byref(attributes_and_tag), ctypes.sizeof(attributes_and_tag)):
        raise OSError("cannot query scratch attributes")  # FileAttributeTagInfo
    return attributes_and_tag[0]


def _real_directory(attributes: int) -> bool:
    return bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY) and not bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _directory_info(path: Path, pin: tuple[ctypes.CDLL, int]) -> os.stat_result:
    if not _real_directory(_entry_attributes(*pin)):
        raise ValueError("scratch path contains a reparse point or non-directory")
    return path.lstat()


def _checkout_roots(workspace: Path) -> set[Path]:
    workspace = workspace.resolve(strict=True)
    roots = {workspace}
    checked: set[Path] = set()
    git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    for start in (workspace, Path(__file__).resolve().parent):
        for directory in (start, *start.parents):
            try:
                (directory / ".git").lstat()
            except FileNotFoundError:
                continue
            if directory in checked:
                continue
            checked.add(directory)
            result = subprocess.run(
                ["git", "-C", str(directory), "worktree", "list", "--porcelain", "-z"],
                env=git_env, capture_output=True, check=True, timeout=5,
            )
            worktrees = [Path(entry.removeprefix("worktree ")) for entry in
                         result.stdout.decode("utf-8").split("\0") if entry.startswith("worktree ")]
            if not worktrees or any(not tree.is_absolute() for tree in worktrees):
                raise ValueError("cannot verify Git worktree paths")
            roots.add(directory)
            roots.update(tree.resolve() for tree in worktrees)
    return roots


def _identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", info.st_ctime_ns)


def _remove_scratch_entry(path: Path, expected: tuple[int, int, int] | None = None) -> None:
    # Keep the parent pinned during recursion and dispose of each entry by handle.
    # A junction or symlink is opened and deleted as a leaf.
    path = _literal_path(path)
    with _pin_entry(path, delete=True) as (kernel, handle):
        directory = _real_directory(_entry_attributes(kernel, handle))
        if expected is not None and (not directory or _identity(path.lstat()) != expected):
            raise ValueError("scratch allocation was replaced")
        if directory:
            for entry in path.iterdir():
                _remove_scratch_entry(entry)
        dispose = kernel.SetFileInformationByHandle
        dispose.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        dispose.restype = wintypes.BOOL
        # FileDispositionInfoEx: DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE.
        flags = wintypes.DWORD(0x13)
        if not dispose(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)):
            raise OSError("cannot dispose of scratch entry")


class _AskScratch:
    def __init__(self, path: Path, identity: tuple[int, int, int]) -> None:
        self.path = path
        self._identity = identity
        self._jobs: list[Job] = []
        self._uncertain = False

    def track_worker(self, job_name: str | None) -> None:
        # Called before release_launch. Keep a queryable handle even after wait()
        # closes the runtime's handle.
        self._uncertain = True
        job = open_ask_job(job_name) if job_name else None
        if job is None:
            raise OSError("cannot verify scratch worker job")
        self._jobs.append(job)
        self._uncertain = False

    def cleanup(self, note: Callable[..., None]) -> None:
        try:
            try:
                worker_may_be_live = self._uncertain or any(job.active() for job in self._jobs)
            except OSError:
                worker_may_be_live = True
            if worker_may_be_live:
                note("scratch_retained", allocation=self.path.name, reason="worker_liveness")
                return
            _remove_scratch_entry(self.path, self._identity)
        except (OSError, ValueError, RecursionError):
            note("scratch_retained", allocation=self.path.name, reason="identity_or_cleanup")
        else:
            note("scratch_removed", allocation=self.path.name)
        finally:
            for job in self._jobs:
                job.close()

    def verify(self, base: list[str], workspace: str, env: dict[str, str], roots: tuple[str, ...]) -> bool:
        nonce = uuid4().bytes
        interpreter = getattr(sys, "_base_executable", sys.executable) or sys.executable
        proc = BoundedProcess(
            [*base, "-c", 'sandbox_mode="workspace-write"',
             "-c", "sandbox_workspace_write.writable_roots=" + json.dumps(list(roots)),
             "sandbox", "--",
             interpreter, "-B", "-I", "-S", "-c", _SCRATCH_PROBE, str(self.path), nonce.hex()],
            stdin=None, cwd=workspace, env=env, timeout_s=15, max_bytes=8192,
        )
        proc.start(suspended=True)
        try:
            self.track_worker(proc.job_name)
            proc.release_launch()
            result = proc.wait()
        except BaseException:
            proc.abort()
            raise
        return (result.returncode == 0 and not result.timed_out and not result.drain_timed_out
                and nonce.hex().encode("ascii") in result.stdout.splitlines())


class CxSpec(ProviderSpec):
    supports_web = True
    brief_tools = (
        "Read workspace files and run the read/test commands authorized for this ask. "
        "Use git status and the named python -m pytest node within the workspace. "
        "Run python -m pyright only when granted. "
        "On Windows, pipe no native-command output in PowerShell; run the command alone, via cmd /c, or redirect it to a file. "
        "Use web tools when the ask grants them. Report any unavailable operation. "
        "No approval is possible: when an operation is denied, continue with other tools and report what was denied."
    )
    kind, binary, resume_flag, stdin_prompt = "cx", "codex", "resume", True
    can_resume = True
    include_tools_in_prompt = True  # #676: the peer sees its grant in every prompt
    workspace_access, read_only_isolation = "write", "os_sandbox"  # `-s read-only` is a Codex OS sandbox
    win_names, session_source = ("codex.cmd", "codex.exe"), "cx.thread.started"
    has_rollout_context = True
    catalog_args = ("debug", "models")
    # R-cli-no-self-update: the startup update check is a config key; `-c` overrides it for this launch only.
    launch_args = ("-c", "check_for_update_on_startup=false")
    option_launch_args = {"disable_analytics": ("-c", "analytics.enabled=false")}
    chain_launch_args = ("-c", 'approval_policy="never"')
    nonpersistent_option = "ephemeral"
    tool_item_types = CX_TOOL_ITEMS
    option_turn_args = {
        "disable_workspace_network": ("-c", "sandbox_workspace_write.network_access=false"),
        nonpersistent_option: ("--ephemeral",),
        "bounded_retries": ("--disable", "unbounded_connection_retries"),
    }
    add_dir_needs_write = True
    turn_args = (
        "--disable", "apps",
        "--disable", "plugins",
        "--disable", "browser_use",
        "--disable", "computer_use",
        "--disable", "image_generation",
        "--disable", "tool_suggest",
    )
    reset_credit_rule = ("Codex reset credit: a used credit restarts the window at use; "
                         "next reset = use time + window length (X-7D, 2026-12-01 capture, #546).")

    def parse_model_catalog(self, stdout: str, stderr: str) -> dict[str, frozenset[str] | None]:
        payload: object = json.JSONDecoder().raw_decode(stdout.lstrip())[0] if stdout.strip() else {}
        entries = cast(dict[str, object], payload).get("models") if isinstance(payload, dict) else None
        models: dict[str, frozenset[str] | None] = {}
        for entry in cast(list[object], entries) if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            row = cast(dict[str, object], entry)
            slug = catalog_slug(row.get("slug"))
            if slug is None or row.get("visibility") == "hide":
                continue
            levels = row.get("supported_reasoning_levels")
            efforts: set[str] = set()
            for level in cast(list[object], levels) if isinstance(levels, list) else []:
                if isinstance(level, dict) and isinstance(effort := cast(dict[str, object], level).get("effort"), str):
                    efforts.add(effort)
            models[slug] = frozenset(efforts) if efforts else None
        return models

    def applicable_options(self, options: frozenset[str], *, writable: bool, task_class: str | None,
                           file_only: bool = False) -> frozenset[str]:
        options = super().applicable_options(options, writable=writable, task_class=task_class, file_only=file_only)
        return options if writable else options - {"disable_workspace_network"}

    def prepare_test_scratch(
        self, stack: ExitStack, *, base: list[str], workspace: str, env: dict[str, str],
        roots: tuple[str, ...], writable: bool, allow_add_dir: bool, note: Callable[..., None],
    ) -> tuple[tuple[str, ...], _AskScratch | None, str | None, str | None]:
        if sys.platform != "win32":
            return roots, None, None, None
        settings = {name.upper(): env.pop(name) for name in tuple(env)
                    if name.upper() in {_SCRATCH_ENV, _SCRATCH_PARENT}}
        stale = settings.get(_SCRATCH_ENV)
        if stale and Path(stale).is_absolute():
            try:
                previous = Path(stale).resolve()
                roots = tuple(root for root in roots if not Path(root).is_relative_to(previous))
            except (OSError, ValueError):
                pass
        if not writable:
            return roots, None, None, None
        value = settings.get(_SCRATCH_PARENT)
        if not value or not allow_add_dir:
            return roots, None, "parent_unset" if not value else "grant_disabled", None
        scratch = None
        allocation = None
        try:
            parent = Path(value)
            if (not parent.is_absolute() or parent.anchor.startswith(("\\\\?\\", "\\\\.\\"))
                    or any(part == ".." or ntpath.isreserved(part) for part in parent.parts[1:])):
                raise ValueError("scratch parent must be absolute")
            with ExitStack() as pins:
                ancestors: set[tuple[int, int, int]] = set()
                for component in (*reversed(parent.parents), parent):
                    pin = pins.enter_context(_pin_entry(component))
                    info = _directory_info(component, pin)
                    if info.st_ino:
                        ancestors.add(_identity(info))
                parent = parent.resolve(strict=True)
                for tree in _checkout_roots(Path(workspace)):
                    if parent.is_relative_to(tree):
                        raise ValueError("scratch parent is inside a checkout")
                    try:
                        tree_identity = _identity(tree.stat())
                    except FileNotFoundError:  # A prunable worktree has no filesystem identity.
                        continue
                    if tree_identity in ancestors:
                        raise ValueError("scratch parent aliases a checkout")
                stack.enter_context(pins.pop_all())
            child = parent / f"peerhub-cx-ask-{uuid4().hex}"
            child.mkdir()  # Inherit the approved parent's ACL.
            allocation = child.name
            note("scratch_allocated", allocation=allocation)
            with ExitStack() as child_pin:
                pin = child_pin.enter_context(_pin_entry(child))
                identity = _identity(_directory_info(child, pin))
                if not identity[1]:
                    raise OSError("scratch filesystem did not supply a stable file ID")
                scratch = _AskScratch(child, identity)
                stack.callback(scratch.cleanup, note)
                # Release the child pin before reopening it for deletion.
                stack.enter_context(child_pin.pop_all())
            granted = (*roots, str(child))
            if not scratch.verify(base, workspace, env, granted):
                return roots, None, "restricted_token_access", allocation
            # Windows treats environment names case-insensitively, including caller overrides.
            scratch_env: dict[str, str] = dict.fromkeys((_SCRATCH_ENV, "TEMP", "TMP", "TMPDIR"), str(child))
            for name in tuple(env):
                if name.upper() in scratch_env:
                    del env[name]
            env.update(scratch_env)
            return granted, scratch, None, allocation
        except (OSError, ValueError, subprocess.SubprocessError, WorkerStartFailure):
            reason = "allocation_failed" if scratch is None else "restricted_token_access"
            return roots, None, reason, allocation

    def execpolicy_options(self, workspace: str, env: Mapping[str, str], *,
                           chain: bool = False) -> tuple[frozenset[str], dict[str, str]]:
        """Per-ask options and receipt evidence for rule handling (#978).

        Raises RulesRefusal (a ValueError) when `--ignore-rules` would drop a non-allow rule, or when the keep-rules
        opt-out is set for a chain (keep-rules is single-ask only, so a chain's preflight and delivered argv match).
        """
        if execpolicy_guard(Path(workspace), env, chain=chain):
            return frozenset({KEEP_RULES_OPTION}), {"status": "kept", "reason": f"{KEEP_RULES_ENV}=1"}
        return frozenset(), {}

    def chain_execpolicy_refusal(self, env: Mapping[str, str]) -> str | None:
        """Why a chain cannot be bound under this environment's rule handling, if it cannot (#978)."""
        return KEEP_RULES_CHAIN_REFUSAL if keep_rules(env) else None

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = (), web: bool = False) -> list[str]:
        if vendor_session_id is not None:
            # exec resume does not accept -s; sandbox is configured via -c sandbox_mode=...
            sandbox = "workspace-write" if writable else "read-only"
            a = ["exec", "resume", vendor_session_id, "--skip-git-repo-check", "-c", f'sandbox_mode="{sandbox}"']
        else:
            a = ["exec", "--skip-git-repo-check", "-s", "workspace-write" if writable else "read-only"]
        # #978: execpolicy `.rules` allow entries run matching commands outside the sandbox; never load them unless
        # the owner opted out (execpolicy_options refuses the ask when ignoring them would drop a deny rule).
        if KEEP_RULES_OPTION not in options:
            a.append("--ignore-rules")
        if model:
            a += ["-m", model]
        if effort:
            a += ["-c", f"model_reasoning_effort={effort}"]
        if add_dirs:
            if vendor_session_id is not None:
                a += ["-c", "sandbox_workspace_write.writable_roots=" + json.dumps(list(add_dirs))]
            else:
                for directory in add_dirs:
                    a += ["--add-dir", directory]
        # Codex defaults web_search to "cached"; without a web grant the search tool must be off (#978).
        a += ["-c", 'web_search="live"' if web else 'web_search="disabled"']
        return [*a, *self.model_turn_args(options), "--json", "-"]

    def enforces_read_only(self, argv: list[str]) -> bool:
        return (argv[:4] == ["exec", "--skip-git-repo-check", "-s", "read-only"]
                and argv.count("-s") == 1
                and not any(arg.startswith(("--sandbox", "--add-dir", "--yolo", "--full-auto", "--dangerously",
                                            "--ask-for-approval", "-a", "approval_policy=", "sandbox_mode=",
                                            "sandbox_workspace_write.")) for arg in argv))

    def refusal_before_work(self, res: ProcessResult, model: str | None) -> dict[str, Any] | None:
        if res.returncode is None or res.returncode <= 0 or res.output_truncated or res.stdout_truncated:
            return None
        if not decode_stderr(res.stderr).lstrip().startswith(_CONTENT_FILTER_PREFIX):
            return None
        try:
            stdout = res.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None
        events = json_lines(stdout)
        # A thread announcement only sets up the session. Any other or unreadable output leaves work uncertain.
        if len(events) != sum(bool(line.strip()) for line in stdout.split("\n")) or any(
                event.get("type") != "thread.started" for event in events):
            return None
        return {"reason": "content_filter", "reset_time": None, "message": _CONTENT_FILTER_CAUSE}

    def retry_notice(self, message: str) -> str | None:
        found = _RECONNECT.match(message.strip())
        return None if found is None else (found.group(3) or "").strip()

    def tool_denial(self, item: Mapping[str, Any]) -> str | None:
        if item.get("type") != "command_execution" or item.get("status") != "failed":
            return None
        output = item.get("aggregated_output")
        if not isinstance(output, str) or not output.lstrip().startswith("exec command rejected:"):
            return None
        command = item.get("command")
        return f"command_execution: {command.strip()}" if isinstance(command, str) and command.strip() else "command_execution"

    def stop_cause(self, text: str) -> str | None:
        if text.lstrip().startswith(_CONTENT_FILTER_PREFIX):
            return _CONTENT_FILTER_CAUSE
        found = _RECONNECT.match(text.strip())
        if found is not None:
            return f"the provider connection broke and cx was still reconnecting at attempt {found.group(1)} of {found.group(2)}"
        return "the provider connection broke before the reply completed" if _CONNECTION_BREAK.search(text) else None

    structured_option = STRUCTURED_OPTION

    def structured_turn(self, turn: list[str], schema_path: Path) -> list[str]:
        # `exec` and `exec resume` take the schema file before the trailing `--json -` (not `codex review`).
        return [*turn[:-2], "--output-schema", str(schema_path), *turn[-2:]]

    def structured_reply(self, stdout: str, text: str) -> object | None:
        return json_object(text)

    def parse(self, stdout: str) -> str:
        return parse_event_reply(self, stdout)

    def parse_session_id(self, stdout: str) -> str | None:
        return parse_provider_events(self, stdout).parse_session_id()

    def parse_usage(self, stdout: str) -> dict[str, int] | None:
        # On resumed threads these are raw cumulative counters; the Bridge will store baselines.
        return parse_provider_events(self, stdout).parse_usage()
