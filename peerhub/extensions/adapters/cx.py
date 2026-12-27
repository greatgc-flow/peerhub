"""Codex CLI arguments and terminal output."""
from __future__ import annotations

import ctypes
import json
import os
import re
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from peerhub.core.helper_python import isolated_base_interpreter
from peerhub.core.load_limits import probe_timeout_factor
from peerhub.core.temp_names import PROOF
from peerhub.extensions.adapters.ask_scratch import AskScratch, allocate_ask_scratch, temp_parent_without_probe
from peerhub.extensions.adapters.common import ProviderSpec, catalog_slug, json_lines
from peerhub.extensions.adapters.cx_rules import (
    KEEP_RULES_CHAIN_REFUSAL, KEEP_RULES_ENV, KEEP_RULES_OPTION, execpolicy_guard, keep_rules,
)
from peerhub.extensions.adapters.event_parser import CX_TOOL_ITEMS, parse_event_reply, parse_provider_events
from peerhub.extensions.adapters.exclusive_root import OPTION as EXCLUSIVE_OPTION, ExclusiveRootRefusal
from peerhub.extensions.adapters.process import BoundedProcess, ProcessResult, WorkerStartFailure, decode_stderr
from peerhub.extensions.adapters.structured import STRUCTURED_OPTION, json_object
from peerhub.extensions.runtime_contract import CX_SANDBOX_START_MESSAGE, PrespawnError

# codex retries a broken stream and says so in an `error` event: `Reconnecting... 2/5 (<the failure>)`. That is a progress
# notice, not the end: the turn may still complete, and when it does not the failure inside is the cause.
_RECONNECT = re.compile(r"Reconnecting\.\.\.\s+(\d+)\s*/\s*(\d+)(?:\s+\((.*?)\)?)?\s*$", re.DOTALL)
_CONNECTION_BREAK = re.compile(r"stream\s+disconnected|connection\s+(?:reset|closed|lost)|error\s+sending\s+request", re.IGNORECASE)
_CONTENT_FILTER_PREFIX = "This content was flagged for possible cybersecurity risk."
_CONTENT_FILTER_CAUSE = "the provider's content filter blocked the request"
_START_ERROR = "Failed to create unified exec process: "
_SANDBOX_START_FAILURES = {
    "CreateProcessWithLogonW failed: 1909": (
        "Win32 1909, sandbox account locked",
        "Wait for the configured lockout interval, or 10 minutes if unknown. Do not retry meanwhile. "
        "Check for another elevated Codex home. If the stream is held, use a new --stream ID.",
    ),
    "CreateProcessWithLogonW failed: 1326": (
        "Win32 1326, sandbox logon rejected",
        "Check for another elevated Codex home on this PC. Use one elevated home. Inspect workspace changes. "
        "If the stream is held, use a new --stream ID.",
    ),
    "orchestrator_helper_incomplete: setup helper exited successfully before setup completed": (
        "sandbox setup helper exited before setup completed",
        "Check whether another elevated Codex home interrupted setup on this PC. Use one elevated home. "
        "Inspect workspace changes. If the stream is held, use a new --stream ID.",
    ),
}


_SCRATCH_PARENT = "PEERHUB_TEST_SCRATCH_PARENT"
_SCRATCH_ENV = "PEERHUB_TEST_SCRATCH"
_SCRATCH_PROBE = (
    "from pathlib import Path, PurePosixPath, PureWindowsPath; import sys; "
    "directory = Path(sys.argv[1]) / 'restricted-token-probe'; directory.mkdir(); "
    "file = directory / 'nonce'; nonce = bytes.fromhex(sys.argv[2]); "
    "file.write_bytes(nonce); print(file.read_bytes().hex()); file.unlink(); directory.rmdir()"
)


def _toml_literal(value: str) -> str:
    """A TOML string for `-c`: a literal string, which carries no `"` (#983).

    check_argv refuses `"` when codex.cmd cannot be unwrapped and cmd.exe runs it. A value that a literal string cannot
    hold falls back to a basic string, which works through a direct binary and fails closed through the shim.
    """
    return json.dumps(value) if any(c in value for c in "'\r\n") else f"'{value}'"


def _toml_list(values: tuple[str, ...]) -> str:
    return "[" + ",".join(map(_toml_literal, values)) + "]"


NO_APPROVAL = "approval_policy=" + _toml_literal("never")
# #1301: the `-c` values of an exclusive turn, the same for the turn, the workspace probe and the launch proof. No user
# config is read, so these are the whole sandbox.
_EXCLUSIVE_CONFIG = tuple(arg for value in (
    "sandbox_mode=" + _toml_literal("workspace-write"),
    "sandbox_workspace_write.writable_roots=[]",
    "sandbox_workspace_write.exclude_tmpdir_env_var=true",
    "sandbox_workspace_write.exclude_slash_tmp=true",
    "sandbox_workspace_write.network_access=false",
    NO_APPROVAL,
    "windows.sandbox=" + _toml_literal("unelevated"),
) for arg in ("-c", value))
# Writes inside first; the outside write must then be denied, and the nonce is still printed on the way out.
_ROOT_PROOF = (
    "import atexit, sys; from pathlib import Path; inside, outside, nonce = sys.argv[1:]; "
    "Path(inside).write_text(nonce); atexit.register(print, nonce); Path(outside).write_text(nonce)"
)


def _verify_test_scratch(scratch: AskScratch, base: list[str], workspace: str, env: dict[str, str], roots: tuple[str, ...]) -> bool:
    nonce = uuid4().bytes
    interpreter = isolated_base_interpreter()  # #1188: not one whose ._pth forces `site` when a clean one exists
    proc = BoundedProcess(
        [*base, "-c", "sandbox_mode=" + _toml_literal("workspace-write"),
         "-c", "sandbox_workspace_write.writable_roots=" + _toml_list(roots),
         "sandbox", "--",
         interpreter, "-B", "-I", "-S", "-c", _SCRATCH_PROBE, str(scratch.path), nonce.hex()],
        stdin=None, cwd=workspace, env=env, timeout_s=15, max_bytes=8192,
    )
    proc.start(suspended=True)
    try:
        scratch.track_worker(proc.job_name)
        proc.release_launch()
        result = proc.wait()
    except BaseException:
        proc.abort()
        raise
    return (result.returncode == 0 and not result.timed_out and not result.drain_timed_out
            and nonce.hex().encode("ascii") in result.stdout.splitlines())


WORKSPACE_UNREACHABLE = "cx_workspace_unreachable"
WORKSPACE_UNVERIFIED = "cx_workspace_unverified"
# The action comes first and fits the 200-character compact receipt; explanations and paths follow it.
_FOLDER_ACTION = "use a workspace folder the Codex sandbox can read whose access is approved for this material"


_PROBE_SECONDS = 15


def _probe_failure(result: ProcessResult, *, any_exit: bool = False) -> str | None:
    """Why a sandbox probe gave no complete answer, or None when it did. `any_exit`: the probed run is meant to fail."""
    if result.aborted:
        return "aborted"
    if result.timed_out or result.drain_timed_out:
        return "timeout" if result.tree_exited else "timeout_tree_alive"  # a live tree is never relaunched over
    if result.returncode != 0 and not any_exit:
        return f"exit_code_{result.returncode}"
    if not result.tree_exited:
        return "tree_alive"
    if (not (result.stdout_eof and result.stderr_eof) or result.stdout_truncated or result.output_truncated
            or result.output_exceeded):
        return "incomplete_capture"
    return None


def _contained(base: list[str], args: list[str], workspace: str, env: dict[str, str], timeout_s: float,
               probe: Callable[..., ProcessResult] | None) -> ProcessResult:
    """One sandbox run through the runtime's contained probe, or contained here; either way the tree must have exited."""
    if probe is not None:
        return probe(base, args, env=env, cwd=workspace, timeout_s=timeout_s, max_bytes=8192)
    proc = BoundedProcess([*base, *args], stdin=None, cwd=workspace, env=env, timeout_s=timeout_s, max_bytes=8192)
    proc.start(suspended=True, contain_tree=True)
    try:
        proc.release_launch()
        return proc.wait()
    except BaseException:
        proc.abort()
        raise


def _sandbox_cwd(base: list[str], workspace: str, env: dict[str, str], writable: bool,
                 probe: Callable[..., ProcessResult] | None = None, cause: list[str] | None = None,
                 exclusive: bool = False) -> str | None:
    """The directory a command starts in under the ask's Codex sandbox when launched in `workspace`, or None without
    a complete answer. `cmd /u /c cd` needs no interpreter grant and prints the directory as UTF-16LE. `probe` is the
    runtime's contained read-only probe; otherwise the run is contained here. Either way the tree must have exited.
    The timeout scales with machine load (#1247). The probe only reads, so one timeout is retried once with the load
    read again; any other failure stays final (fail closed). `cause` receives why no answer was complete."""
    mode = "workspace-write" if writable else "read-only"
    settings = _EXCLUSIVE_CONFIG if exclusive else ("-c", "sandbox_mode=" + _toml_literal(mode))
    args = [*settings, "sandbox", "--", "cmd.exe", "/u", "/d", "/c", "cd"]
    factor = 1.0
    reason: str | None = None
    result: ProcessResult | None = None
    for attempt in range(2):
        factor = max(factor, probe_timeout_factor())
        timeout_s = _PROBE_SECONDS * factor
        result = _contained(base, args, workspace, env, timeout_s, probe)
        reason = _probe_failure(result)
        if reason is None:
            break
        retryable = reason == "timeout" and not attempt
        if reason == "timeout":
            reason = f"timeout_after_{timeout_s:g}s" + ("" if retryable else "_after_retry")
        if not retryable:
            break
    if reason is not None or result is None:
        if cause is not None:
            cause.append(reason or "unknown")
        return None
    try:
        text = result.stdout.decode("utf-16-le")
    except UnicodeDecodeError:
        if cause is not None:
            cause.append("undecodable_output")
        return None
    # Exactly one CRLF-terminated record, taken verbatim: a path may end in or hold Unicode spaces (U+00A0).
    path = text.removesuffix("\r\n")
    if text.endswith("\r\n") and not {"\r", "\n"} & set(path) and Path(path).is_absolute():
        return path
    if cause is not None:
        cause.append("unexpected_output")
    return None


def _windows_profile() -> Path | None:
    """Resolve the profile known folder used by Codex's Windows home lookup."""
    return _known_folder("5e6c858f-0e22-4760-9afe-ea3317b67173")  # FOLDERID_Profile


def _windows_program_data() -> Path | None:
    """The ProgramData known folder, which PROGRAMDATA in the environment does not move."""
    return _known_folder("62ab5d82-fdc1-4dc3-a9dd-070d1d495d97")  # FOLDERID_ProgramData


def _known_folder(guid: str) -> Path | None:
    # A null token selects the current user.
    folder_id = ctypes.create_string_buffer(UUID(guid).bytes_le)
    path = ctypes.c_void_p()
    try:
        shell: ctypes.CDLL = getattr(ctypes, "WinDLL")("shell32")
        ole: ctypes.CDLL = getattr(ctypes, "WinDLL")("ole32")
        resolve = shell.SHGetKnownFolderPath
        resolve.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        resolve.restype = ctypes.c_long  # HRESULT
        free = ole.CoTaskMemFree
        free.argtypes = (ctypes.c_void_p,)
        free.restype = None
        try:
            if resolve(folder_id, 0, None, ctypes.byref(path)) == 0 and path.value:
                return Path(ctypes.wstring_at(path))
        finally:
            free(path)
    except (AttributeError, OSError, ValueError):
        pass
    return None


# Every filesystem probe in the resume-roots path is tri-state: present / absent / indeterminate. Only clean missing
# file or path component errors from both stat and lstat count as absent (on Windows, only the native codes below).
# A dangling link or any other probe error is indeterminate.
_ABSENT_WINERRORS = frozenset({2, 3, 267})


def _probe(path: Path, *, want: Literal["file", "any"]) -> Literal["present", "absent", "indeterminate"]:
    """Follow symlinks for presence and check for dangling links before reporting absence."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError) as e:
        winerror = getattr(e, "winerror", None)
        if winerror is not None and winerror not in _ABSENT_WINERRORS:
            return "indeterminate"
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError) as missing:
            winerror = getattr(missing, "winerror", None)
            if winerror is None or winerror in _ABSENT_WINERRORS:
                return "absent"
        except (OSError, RuntimeError, ValueError):
            pass
        return "indeterminate"
    except (OSError, RuntimeError, ValueError):
        return "indeterminate"
    # Windows can return the reparse entry itself when following it fails.
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in (
        stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT,
    ):
        return "indeterminate"
    if want == "file":
        return "present" if stat.S_ISREG(st.st_mode) else "indeterminate"
    return "present"


def _read_user_config(home: Path, note: Callable[..., None]) -> tuple[bool, str | None] | None:
    """Read the user layer and report whether the home exists. None means an indeterminate read."""
    path = home / "config.toml"
    home_state = _probe(home, want="any")
    state = _probe(path, want="file") if home_state == "present" else home_state
    if state == "indeterminate":
        note("config_roots_unread", error="probe_indeterminate")
        return None
    try:
        contents = path.read_text(encoding="utf-8", newline="") if state == "present" else None
    except (OSError, ValueError) as e:
        note("config_roots_unread", error=type(e).__name__)
        return None
    return home_state == "present", contents


def _resolve_path(path: Path) -> Path | None:
    """Strictly resolve `path`; None (indeterminate) on any error, symlink loop or missing component."""
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None


def _is_absolute_root(path: str) -> bool:
    """True when `path` is absolute on the current platform (including a drive or UNC root on Windows)."""
    return (PureWindowsPath(path) if sys.platform == "win32" else PurePosixPath(path)).is_absolute()


def _valid_root_marker(marker: object) -> bool:
    """True when `marker` is a single relative path component (no separators, drive, or dot segments)."""
    if not isinstance(marker, str) or not marker or marker in {".", ".."}:
        return False
    if "/" in marker or "\\" in marker or "\x00" in marker:
        return False
    win = PureWindowsPath(marker)
    return not win.drive and not win.root and win.parts == (marker,) and not os.path.isabs(marker)


def _absolute_roots(roots: list[str], on_relative: Callable[[], None]) -> list[str]:
    kept = [r for r in roots if _is_absolute_root(r)]
    if len(kept) != len(roots):
        on_relative()
    return kept


def _config_roots(config: dict[str, Any]) -> list[str]:
    """The `[sandbox_workspace_write] writable_roots` of a parsed config ([] when absent)."""
    section: object = config.get("sandbox_workspace_write", {})
    if not isinstance(section, dict):
        raise ValueError("invalid_section")
    sec = cast(dict[str, Any], section)
    found: object = sec.get("writable_roots", [])
    if not isinstance(found, list) or not all(isinstance(r, str) and r for r in cast(list[object], found)):
        raise ValueError("invalid_writable_roots")
    return list(cast(list[str], found))


class CxSpec(ProviderSpec):
    command_start_failure_platform = "win32"
    preferred_command_start_failure = _SANDBOX_START_FAILURES["CreateProcessWithLogonW failed: 1909"][0]
    structured_limit_errors = True
    supports_web = True
    reply_proof_uses_item_lifecycle = True
    brief_tools = (
        "Read workspace files and run the read/test commands authorized for this ask. "
        "Use git status and the named python -m pytest node within the workspace. "
        "Run python -m pyright only when granted. "
        "On Windows, pipe no native-command output in PowerShell; run the command alone, via cmd /c, or redirect it to a file. "
        "On Windows, Git Bash may fail to start inside this ask (Win32 error 5); then use PowerShell. "
        "Use web tools when the ask grants them. Report any unavailable operation. "
        "No approval is possible: when an operation is denied, continue with other tools and report what was denied."
    )
    kind, binary, resume_flag, stdin_prompt = "cx", "codex", "resume", True
    probe_session_paths = ("CODEX_HOME", ".codex", ("sessions", "archived_sessions"))
    can_resume = True
    checks_venv_base = True
    supports_host_check = True  # #1213: its Windows sandbox cannot run some suites, so a host check may run them
    include_tools_in_prompt = True  # #676: the peer sees its grant in every prompt
    workspace_access, read_only_isolation = "write", "os_sandbox"  # `-s read-only` is a Codex OS sandbox
    win_names, session_source = ("codex.cmd", "codex.exe"), "cx.thread.started"
    has_rollout_context = True
    catalog_args = ("debug", "models")
    # R-cli-no-self-update: the startup update check is a config key; `-c` overrides it for this launch only.
    launch_args = ("-c", "check_for_update_on_startup=false")
    option_launch_args = {"disable_analytics": ("-c", "analytics.enabled=false")}
    nonpersistent_option = "ephemeral"
    tool_item_types = CX_TOOL_ITEMS
    option_turn_args = {
        "disable_workspace_network": ("-c", "sandbox_workspace_write.network_access=false"),
        nonpersistent_option: ("--ephemeral",),
        "bounded_retries": ("--disable", "unbounded_connection_retries"),
    }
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

    exclusive_root_platforms = ("win32",)
    exclusive_root_settings = (".codex",)  # a turn could write hooks, rules or config for the next one there

    def exclusive_root_rules_kept(self, env: Mapping[str, str]) -> bool:
        return keep_rules(env)

    def exclusive_root_homes(self, env: Mapping[str, str], folder: Path) -> tuple[Path, ...]:
        names = {name.upper(): value for name, value in env.items() if value}
        if home := names.get("CODEX_HOME"):
            return (folder / home,)
        profiles = (_windows_profile(), Path(names["USERPROFILE"]) if "USERPROFILE" in names else None)
        return tuple(profile / ".codex" for profile in profiles if profile is not None)

    def exclusive_root_system_config(self, env: Mapping[str, str]) -> tuple[Path, ...]:
        # Both places Codex could mean: the peer's PROGRAMDATA and the Windows known folder.
        named = [Path(value) for name, value in env.items() if name.upper() == "PROGRAMDATA" and value]
        places = (*named, _windows_program_data() or Path(r"C:\ProgramData"))
        return tuple(place / "OpenAI" / "Codex" for place in places)

    def prove_exclusive_root(self, *, base: list[str], root: str, env: dict[str, str],
                             probe: Callable[..., ProcessResult] | None = None) -> None:
        """One run under the turn's own values writes a marker in `root` and tries one in a folder under the original
        temp folder. Only the first may exist (R-cx-exclusive-root)."""
        nonce = uuid4().hex
        inside = Path(root) / f"{PROOF}{nonce}"
        outside = temp_parent_without_probe() / inside.name / "outside"
        # The run starts in `root`, so that marker goes by name, whatever characters its path has.
        args = [*_EXCLUSIVE_CONFIG, "sandbox", "--", isolated_base_interpreter(), "-B", "-I", "-S", "-c", _ROOT_PROOF,
                inside.name, str(outside), nonce]
        why: str | None = None
        try:
            outside.parent.mkdir()  # A plain mkdir: only the sandbox may deny the write.
            try:
                result = _contained(base, args, root, env, _PROBE_SECONDS * probe_timeout_factor(), probe)
                why = _probe_failure(result, any_exit=True)
                if why is None and nonce.encode("ascii") not in result.stdout.splitlines():
                    why = "no_answer"
                if os.path.lexists(outside):
                    why = "wrote_outside"
                elif why is None and not (inside.is_file() and inside.read_text(encoding="utf-8") == nonce):
                    why = "no_write_inside"
            finally:
                for marker in (inside, outside):
                    marker.unlink(missing_ok=True)
                outside.parent.rmdir()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, WorkerStartFailure) as e:
            why = why or f"probe_error_{type(e).__name__}"
        if why is not None:
            raise ExclusiveRootRefusal("proof_failed", f"the Codex sandbox did not show that it confines writes to {root} "
                                                       f"(cause: {why})")

    def workspace_preflight(self, *, base: list[str], workspace: str, env: dict[str, str], writable: bool,
                            note: Callable[..., None], probe: Callable[..., ProcessResult] | None = None,
                            exclusive: bool = False) -> None:
        """Dispatch a Windows cx ask only on affirmative evidence that its sandbox starts commands in the workspace
        (R-cx-workspace-cwd). A sandbox identity that cannot enter the folder (for example an owner-only ACL) starts
        them elsewhere, such as the pwsh install folder, and the reply would describe that folder. A confirmed other
        directory refuses with WORKSPACE_UNREACHABLE; a check without a complete answer with WORKSPACE_UNVERIFIED."""
        if sys.platform != "win32":
            return
        observed: str | None = None
        same = False
        cause: list[str] = []
        try:
            observed = _sandbox_cwd(base, workspace, env, writable, probe, cause, exclusive)
            same = observed is not None and Path(observed).samefile(workspace)  # identity, not spelling
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, WorkerStartFailure) as e:
            cause.append(f"probe_error_{type(e).__name__}")
            observed = None
        if observed is None:
            why = cause[-1] if cause else "unknown"
            note("workspace_preflight", status="unverified", cause=why)
            raise PrespawnError(f"{WORKSPACE_UNVERIFIED}: Next: retry the ask; if it repeats, {_FOLDER_ACTION}. "
                                "cx was not launched: no complete check that the Codex sandbox starts in the workspace "
                                f"(cause: {why}).",
                                reason=WORKSPACE_UNVERIFIED)
        if not same:
            raise PrespawnError(f"{WORKSPACE_UNREACHABLE}: Next: {_FOLDER_ACTION}, or if local Users may read it: "
                                "peerhub sandbox grant-read WORKSPACE. cx was not launched: the Codex sandbox cannot "
                                f"enter the workspace {workspace}; its commands start in {observed}",
                                reason=WORKSPACE_UNREACHABLE)

    def prepare_test_scratch(
        self, stack: ExitStack, *, base: list[str], workspace: str, env: dict[str, str],
        roots: tuple[str, ...], writable: bool, allow_add_dir: bool, note: Callable[..., None],
    ) -> tuple[tuple[str, ...], AskScratch | None, str | None, str | None]:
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
        if not allow_add_dir:
            return roots, None, "grant_disabled", None
        scratch = None
        allocation = None
        try:
            scratch = allocate_ask_scratch(stack, Path(workspace), roots, note, parent=Path(value) if value else None)
            child = scratch.path
            allocation = child.name
            granted = (*roots, str(child))
            if not _verify_test_scratch(scratch, base, workspace, env, granted):
                return roots, None, "restricted_token_access", allocation
            # Windows treats environment names case-insensitively, including caller overrides.
            scratch_env: dict[str, str] = dict.fromkeys((_SCRATCH_ENV, "TEMP", "TMP", "TMPDIR"), str(child))
            for name in tuple(env):
                if name.upper() in scratch_env:
                    del env[name]
            env.update(scratch_env)
            return granted, scratch, None, allocation
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, WorkerStartFailure) as e:
            reason = "allocation_failed" if scratch is None else "restricted_token_access"
            note("scratch_error", reason=reason, error=type(e).__name__)
            return roots, None, reason, allocation

    def execpolicy_options(self, workspace: str, env: Mapping[str, str], *,
                           writable: bool = True, chain: bool = False) -> tuple[frozenset[str], dict[str, str]]:
        """Per-ask options and receipt evidence for rule handling (#978).

        Raises RulesRefusal (a ValueError) when `--ignore-rules` would drop a non-allow rule, or when the keep-rules
        opt-out is set for a read-only ask or a chain.
        """
        if execpolicy_guard(Path(workspace), env, writable=writable, chain=chain):
            return frozenset({KEEP_RULES_OPTION}), {"status": "kept", "reason": f"{KEEP_RULES_ENV}=1"}
        return frozenset(), {}

    def chain_execpolicy_refusal(self, env: Mapping[str, str]) -> str | None:
        """Why a chain cannot be bound under this environment's rule handling, if it cannot (#978)."""
        return KEEP_RULES_CHAIN_REFUSAL if keep_rules(env) else None

    def resume_roots(self, add_dirs: tuple[str, ...], env: Mapping[str, str], workspace: str,
                     note: Callable[..., None]) -> tuple[str, ...]:
        """The roots a resumed writable turn passes as `-c ...writable_roots` (#1250).

        `exec resume` has no `--add-dir`, and a `-c` list replaces the config's `[sandbox_workspace_write]
        writable_roots`. Put the roots from the config Codex reads (CODEX_HOME, else ~/.codex) in front of the ask's
        own so a resume has the scope a fresh turn has: config roots plus add_dirs, nothing more. A config that
        cannot be read or parsed keeps the ask's roots alone, as before, and says so in a note.
        """
        if not add_dirs:
            return add_dirs
        def lookup(name: str) -> str | None:  # the child's own environment; names are case-insensitive on Windows only
            return next((v for k, v in env.items() if v and (k.upper() == name if sys.platform == "win32" else k == name)), None)

        value = lookup("CODEX_HOME")
        legacy_home = None
        if value:
            home = Path(workspace) / Path(value)
        elif sys.platform == "win32":
            profile = _windows_profile()
            if profile is None or not profile.is_absolute():
                note("config_roots_unread", error="windows_home_unresolved")
                return add_dirs
            home = profile / ".codex"
            user = lookup("USERPROFILE")
            if user:
                legacy_home = Path(user) / ".codex"
        else:
            user = lookup("HOME")
            if not user:
                note("config_roots_unread", error="no_home")
                return add_dirs
            home = Path(workspace) / Path(user) / ".codex"
        if not home.is_absolute():  # a drive-relative home resolves differently in the child
            note("config_roots_unread", error="home_not_absolute")
            return add_dirs
        read = _read_user_config(home, note)
        if read is None:
            return add_dirs
        home_present, contents = read
        if home_present and legacy_home is not None and os.path.normcase(str(legacy_home)) != os.path.normcase(str(home)):
            if not legacy_home.is_absolute():
                note("config_roots_unread", error="windows_home_unresolved")
                return add_dirs
            legacy = _read_user_config(legacy_home, note)
            if legacy is None:
                return add_dirs
            legacy_present, legacy_contents = legacy
            if legacy_present and legacy_contents != contents:
                note("config_roots_unread", error="windows_home_mismatch")
                return add_dirs
        try:
            config = tomllib.loads(contents) if contents is not None else {}
        except tomllib.TOMLDecodeError as e:
            note("config_roots_unread", error=type(e).__name__)
            return add_dirs
        try:
            found = _config_roots(config)
        except ValueError as e:
            note("config_roots_unread", error=str(e))
            return add_dirs
        if self._project_layer(config, Path(workspace), home / "config.toml" if contents is not None else None, note):
            return add_dirs
        found = _absolute_roots(found, lambda: note("config_roots_unread", error="relative_root"))
        if not found:
            return add_dirs
        return tuple(dict.fromkeys((*found, *add_dirs)))

    @staticmethod
    def _project_layer(user: dict[str, Any], workspace: Path, user_config: Path | None,
                       note: Callable[..., None]) -> bool:
        """True when a project `.codex/config.toml` layer is present or cannot be ruled out.

        Codex can replace the user config's writable roots with a trusted project layer. After checking markers,
        inspect the resolved workspace and all ancestors regardless of marker placement. A present or indeterminate
        layer limits the resume to the ask's roots. The user config identity can exclude only layers outside the
        original scan, which covered the workspace through the first marked ancestor or the workspace alone.
        """
        markers = user.get("project_root_markers", [".git"])
        if not isinstance(markers, list) or not all(_valid_root_marker(m) for m in cast(list[object], markers)):
            note("project_roots_skipped", reason="invalid_project_root_markers")
            return True
        start = _resolve_path(workspace)
        if start is None:
            note("project_roots_skipped", reason="resolve_indeterminate")
            return True
        ancestors = (start, *start.parents)
        chain: list[Path] = []
        marked = False
        for d in ancestors:
            chain.append(d)
            for m in cast(list[str], markers):
                state = _probe(d / m, want="any")
                if state == "indeterminate":
                    note("project_roots_skipped", reason="marker_probe_indeterminate")
                    return True
                marked = marked or state == "present"
            if marked:
                break
        original_scan = set(chain if marked else [start])
        for d in ancestors:
            directory = d / ".codex"
            layer = directory / "config.toml"
            state = _probe(directory, want="any")
            if state == "present":
                state = _probe(layer, want="file")
            if state == "absent":
                continue
            if state == "present" and d not in original_scan and user_config is not None:
                try:
                    layer_stat = os.stat(layer)
                    user_stat = os.stat(user_config)
                    if layer_stat.st_ino != 0 and user_stat.st_ino != 0 and os.path.samestat(layer_stat, user_stat):
                        continue
                except (OSError, RuntimeError, ValueError):
                    state = "indeterminate"
            note("project_roots_skipped", reason="layer_present" if state == "present" else "layer_probe_indeterminate")
            return True
        return False

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = (), web: bool = False) -> list[str]:
        exclusive = EXCLUSIVE_OPTION in options
        if exclusive:
            # #1301: the same list on a first and a resumed turn. `--add-dir` and config roots never join it.
            head = ["exec", "resume", vendor_session_id] if vendor_session_id is not None else ["exec"]
            a = [*head, "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--disable", "hooks",
                 *_EXCLUSIVE_CONFIG]
            add_dirs, options = (), options - {"disable_workspace_network"}  # the list holds that value already
        elif vendor_session_id is not None:
            # exec resume does not accept -s; sandbox is configured via -c sandbox_mode=...
            sandbox = "workspace-write" if writable else "read-only"
            a = ["exec", "resume", vendor_session_id, "--skip-git-repo-check", "-c", "sandbox_mode=" + _toml_literal(sandbox)]
        else:
            a = ["exec", "--skip-git-repo-check", "-s", "workspace-write" if writable else "read-only"]
        if not exclusive:
            # #978: execpolicy `.rules` allow entries run matching commands outside the sandbox; never load them unless
            # the owner opted out (execpolicy_options refuses the ask when ignoring them would drop a deny rule).
            if KEEP_RULES_OPTION not in options:
                a.append("--ignore-rules")
            # An approved request runs outside the sandbox, and the user's config may name an automatic reviewer.
            a += ["-c", NO_APPROVAL]
        if model:
            a += ["-m", model]
        if effort:
            a += ["-c", f"model_reasoning_effort={effort}"]
        if writable and add_dirs:
            if vendor_session_id is not None:
                a += ["-c", "sandbox_workspace_write.writable_roots=" + _toml_list(add_dirs)]
            else:
                for directory in add_dirs:
                    a += ["--add-dir", directory]
        # Codex defaults web_search to "cached"; without a web grant the search tool must be off (#978).
        a += ["-c", "web_search=" + _toml_literal("live" if web else "disabled")]
        return [*a, *self.model_turn_args(options), "--json", "-"]

    def enforces_read_only(self, argv: list[str]) -> bool:
        return (argv[:4] == ["exec", "--skip-git-repo-check", "-s", "read-only"]
                and argv.count("-s") == 1
                and [arg for arg in argv if arg.startswith("approval_policy=")] == [NO_APPROVAL]
                and not any(arg.startswith(("--sandbox", "--add-dir", "--yolo", "--full-auto", "--dangerously",
                                            "--ask-for-approval", "-a", "sandbox_mode=",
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

    def command_start_failure(self, item: Mapping[str, Any]) -> str | None:
        text, code = item.get("aggregated_output"), item.get("exit_code")
        if item.get("status") != "failed" or type(code) is not int or code != -1 or not isinstance(text, str):
            return None
        overlong = _START_ERROR + "runner failed during SpawnChild: CreateProcessAsUserW failed: 206 "
        if text.startswith(overlong) and re.fullmatch(r"\([^\r\n]+\) \| cwd=[^\r\n]+", text[len(overlong):]):
            return "neutral"
        failure = _SANDBOX_START_FAILURES.get(text.removeprefix(_START_ERROR)) if text.startswith(_START_ERROR) else None
        return failure[0] if failure else None

    def sandbox_start_advice(self, message: str | None) -> str | None:
        return next((hint for cause, hint in _SANDBOX_START_FAILURES.values()
                     if message == CX_SANDBOX_START_MESSAGE.format(cause)), None)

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
