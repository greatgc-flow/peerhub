"""Contracts and helpers shared by the provider adapters."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, BinaryIO, Callable, Generator, Literal, Mapping, Protocol, Sequence, cast

from peerhub.core.git_program import git_program, list_filter_drivers, run_trusted_git
from peerhub.core.peer_kinds import ReadOnlyIsolation, WorkspaceAccess
from peerhub.core.quota_policy import MONITOR_QUOTA_MAX_AGE_SECONDS, QUOTA_PROBE_DEFAULT_TIMEOUT_SECONDS
from peerhub.core.text import strip_terminal_controls
from peerhub.extensions.adapters.process import FirstLineGate, ProcessResult, decode_stderr, run_bounded
from peerhub.extensions.adapters.sanitize import Sanitizer, env_secrets
from peerhub.extensions.adapters.structured import STRUCTURED_CLASSES
from peerhub.extensions.runtime_contract import PrespawnError
from peerhub._reply_completeness import projected_reply_omission

MAX_PROMPT_BYTES = 1_000_000
EXCERPT_CHARS = 300
TERMINAL_SUMMARY_CHARS = 200  # a provider's decoded terminal-error summary, before it joins an excerpt or a parse error
WORKSPACE_NOT_A_DIRECTORY = "workspace is not a directory (the workspace path was removed, moved or names a file)"
SETUP_HINT = "(peerhub explain setup)"  # the lesson `setup`: what each peer needs, the official page and the check (#385)
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,200}")
VERSION_RE = re.compile(r"\b\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._+-]+)?\b")
# A bare version, or a program or product name ("codex-cli", "Claude Code", "NAME version") and a version;
# "(...)" may follow.
_VERSION_LINE = re.compile(
    rf"(?:[A-Za-z][\w.-]*(?: (?:CLI|Code|version))?[ /])?{VERSION_RE.pattern}(?: \([^()]*\))?")
VERSION_LINE_CHARS = 120
# #788/#832: granted Git display commands must not write .git/index, run configured programs or list files behind a
# link. Optional locks off stops the status refresh write; diff refreshes the index without that check unless
# diff.autoRefreshIndex is off. log.showSignature=false keeps config from running gpg on display. Git for Windows walks
# junctions as directories, so all-untracked status mode would list names outside the workspace. GIT_PAGER=cat beats
# core.pager and pager.<cmd> should a runner give Git a terminal. An empty diff.external is no remedy (Git spawns ""
# and diff fails), so grants require --no-ext-diff --no-textconv where they can.
# #838: no pin here covers diff drivers, textconv or clean filters without their names. attr.tree or GIT_ATTR_SOURCE
# at the empty tree, or GIT_LITERAL_PATHSPECS, would reach every Git call of the child, tests included, and drop
# tracked eol and LFS attributes and pathspec globs, so those residuals are documented in docs/permissions.md.
# Read-only asks pin each configured filter driver off by name (#1025, `read_only_check_env`).
# Environment config outranks repository config. The pairs follow any parent GIT_CONFIG_* entries, so later ones win;
# a stray GIT_CONFIG_PARAMETERS, which Git reads after them, is cleared.
_GIT_PINNED_CONFIG = (("core.fsmonitor", "false"), ("diff.autoRefreshIndex", "false"), ("log.showSignature", "false"),
                      ("status.showUntrackedFiles", "normal"))
_MAX_PARENT_GIT_CONFIG = 64


def git_display_env(parent: Mapping[str, str]) -> dict[str, str]:
    """GIT_OPTIONAL_LOCKS, GIT_PAGER and the pinned GIT_CONFIG_* pairs, appended after valid parent pairs."""
    upper = {name.upper(): value for name, value in parent.items()}
    count = upper.get("GIT_CONFIG_COUNT", "0").strip()
    start = int(count) if re.fullmatch("[0-9]+", count) and int(count) <= _MAX_PARENT_GIT_CONFIG else 0  # malformed: drop parent pairs
    env = {"GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "GIT_CONFIG_PARAMETERS": "",
           "GIT_CONFIG_COUNT": str(start + len(_GIT_PINNED_CONFIG))}
    for offset, (key, value) in enumerate(_GIT_PINNED_CONFIG):
        env[f"GIT_CONFIG_KEY_{start + offset}"] = key
        env[f"GIT_CONFIG_VALUE_{start + offset}"] = value
    return env


def git_filter_drivers(workspace: str, env: Mapping[str, str],
                       exclude: tuple[str, ...] = ()) -> tuple[str, ...] | None:
    """#1025: names of the Git filter drivers configured for `workspace`; None on failure. #1233: Git is started by
    absolute path from outside `workspace` and the `exclude` roots, and a missing trusted Git is a failure. #1236: the
    listing is a hardened read of the config a peer launched with `env` sees."""
    try:
        program = git_program((workspace, *exclude))
    except OSError:
        return None
    return list_filter_drivers(program, ("-C", os.path.abspath(workspace)), env, peer_view=True)


_SUBMODULE_KEYS = re.compile(r"^submodule\.(.+)\.(path|url|ignore)$", re.IGNORECASE)


def git_submodule_names(workspace: str, env: Mapping[str, str],
                        exclude: tuple[str, ...] = ()) -> tuple[str, ...] | None:
    """#1038/#1084: submodule names from the repository config and `.gitmodules`, whose per-submodule `ignore` setting
    would override the global suppression; None on failure. #1233/#1236: Git as in `git_filter_drivers`."""
    location = ("-C", os.path.abspath(workspace))

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return run_trusted_git(location, *args, timeout=30, parent=env, peer_view=True, program=program)

    try:
        program = git_program((workspace, *exclude))
        top = run_trusted_git(location, "rev-parse", "--show-toplevel", timeout=30, parent={**env, "LC_ALL": "C"},
                              peer_view=True, program=program)  # its message is compared below, so untranslated
    except (OSError, subprocess.SubprocessError):
        return None
    sources: list[list[str]] = [[]]
    if top.returncode == 0:
        raw_root = top.stdout.decode("utf-8", "surrogateescape")
        if sys.platform == "win32":
            root = raw_root[:-2] if raw_root.endswith("\r\n") else (raw_root[:-1] if raw_root.endswith("\n") else raw_root)
        else:
            root = raw_root[:-1] if raw_root.endswith("\n") else raw_root
        if not root:
            return None
        gitmodules = Path(root) / ".gitmodules"
        try:
            st = gitmodules.lstat()
        except FileNotFoundError:
            st = None
        except OSError:
            return None
        if st is not None:
            is_reparse = bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
            if stat.S_ISLNK(st.st_mode) or is_reparse or not stat.S_ISREG(st.st_mode):
                return None
            sources.append(["-f", str(gitmodules)])
    elif top.returncode == 128 and b"not a git repository" in top.stderr.lower():
        return ()
    else:
        return None
    sources.extend((["--blob", "HEAD:.gitmodules"], ["--blob", ":.gitmodules"]))
    names: dict[str, None] = {}
    for source in sources:
        if source[:1] == ["--blob"]:  # tracked copies Git reads when the working-tree file is absent
            try:
                present = git("cat-file", "-e", source[1]).returncode == 0
            except (OSError, subprocess.SubprocessError):
                return None
            if not present:
                continue
        try:
            done = git("config", *source, "-z", "--name-only", "--get-regexp", r"^submodule\.")
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode == 1 and not done.stdout:
            continue
        if done.returncode != 0 or not done.stdout.endswith(b"\0"):
            return None
        for key in done.stdout[:-1].decode("utf-8", "surrogateescape").split("\0"):
            match = _SUBMODULE_KEYS.fullmatch(key)
            if match is not None:
                names[match.group(1)] = None
    return tuple(names)


def read_only_check_env(env: Mapping[str, str], basetemp: str, drivers: tuple[str, ...],
                        submodules: tuple[str, ...] = (), temp: str | None = None,
                        pycache: str | None = None) -> dict[str, str]:
    """Keep pytest writes outside the checkout, pin launch-repo filters off, and suppress submodule inspection.
    `temp` replaces the default temp directories and `pycache` is a fresh, private bytecode cache prefix, so no
    cached code replaces a workspace source."""
    count = env.get("GIT_CONFIG_COUNT", "0")
    start = int(count) if count.isdigit() else 0
    pins = [("diff.ignoreSubmodules", "all"), ("status.submoduleSummary", "false"), ("submodule.recurse", "false")]
    pins.extend((f"submodule.{name}.ignore", "all") for name in submodules)
    pins.extend((f"filter.{name}.{key}", "") for name in drivers for key in ("clean", "smudge", "process"))
    pins.extend((f"filter.{name}.required", "false") for name in drivers)
    out = {"PYTEST_ADDOPTS": f"-p no:cacheprovider {shlex.quote('--basetemp=' + basetemp)}",
           "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_COUNT": str(start + len(pins)),
           **({"TMPDIR": temp, "TEMP": temp, "TMP": temp} if temp else {}),
           **({"PYTHONPYCACHEPREFIX": pycache} if pycache else {})}
    for offset, (key, value) in enumerate(pins):
        out[f"GIT_CONFIG_KEY_{start + offset}"] = key
        out[f"GIT_CONFIG_VALUE_{start + offset}"] = value
    return out


VERSION_CACHE_MAX_AGE_SECONDS = 900.0
VERSION_PROBE_BACKOFF_SECONDS = 300.0
PROBE_TIMEOUT_FLAGS = ("timed_out", "silence_timed_out", "drain_timed_out")
_FileIdentity = tuple[str, str, int, int, int, int]  # path, real path, size, mtime, device, file ID
CommandIdentity = tuple[_FileIdentity, ...]
_LAUNCHER_EXE = re.compile(r'^[ \t]*@?(?:call[ \t]+)?(?:"([^"\r\n]+\.exe)"|([^\s"]+\.exe))[ \t]+%\*[ \t]*\r?$',
                           re.IGNORECASE | re.MULTILINE)
_LAUNCHER_ENV = re.compile(r"%([^%]+)%")


def reply_phase(phase: object) -> Literal["final", "fallback", "progress", "unknown"]:
    if phase is None:
        return "fallback"
    if phase in ("final", "final_answer"):  # Codex 0.177.0 labels the final message final_answer
        return "final"
    if phase in ("commentary", "analysis"):
        return "progress"
    return "unknown"


def join_reply_fragments(final: list[str], fallback: list[str]) -> str:
    return "\n".join(final or fallback)


def render_prompt(record: Any, catch_up: list[Any], *, limit: int | None = None, tools: str | None = None,
                  scratch: Path | None = None) -> str:
    def txt(r: Any) -> str:
        b = projected_reply_omission(r).get("body", getattr(r, "body", None))
        return b if isinstance(b, str) else json.dumps(b, ensure_ascii=False, sort_keys=True)
    parts: list[str] = []
    boundary: object = getattr(catch_up, "boundary", None)
    if isinstance(boundary, dict):
        info = cast("dict[str, Any]", boundary)
        if info.get("truncated") or info.get("omitted_count"):
            parts.append(f"[context truncated: {info.get('omitted_count', '?')} earlier records omitted "
                         f"through position {info.get('omitted_through_position', '?')}]")
    # Bridge projections arrive oldest first; never truncate here: the injected budget decides.
    for r in catch_up:
        parts.append(f"[{getattr(r, 'position', '?')} {getattr(r, 'kind', '?')}] {txt(r)}")
    has_context = bool(parts)
    task = txt(record)
    if tools is not None:
        tools_line = f"TOOLS: {tools}\n\n"
        if not task.startswith(tools_line) and f"\n\n{tools_line}" not in task:
            task = tools_line + task
        if scratch is not None:
            task = task.replace(tools_line, f"TOOLS: Writable scratch directory: {scratch}. {tools}\n\n", 1)
    elif scratch is not None:
        task = f"TOOLS: Writable scratch directory: {scratch}\n\n{task}"
    parts.append(task)
    prompt = "\n\n".join(parts)
    if has_context:
        preamble = "Use the stream context below for the final request.\n\n"
        if limit is not None and limit - len(preamble) < len(prompt.encode("utf-8")) <= limit:
            return prompt
        return preamble + prompt
    return prompt


def assemble_brief(role: str, task: str, tools: str | None, *, writable: bool = False) -> str:
    """Assemble the caller's grant and task with the resolved adapter's tools line."""
    if tools is None:
        raise ValueError("this adapter does not support role-file briefs")
    role, task = (text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
                  for text in (role, task))
    for text in (role, task):
        if not text.strip():
            raise ValueError("role and task files must contain nonempty text")
        if re.search(r"^\s*TOOLS:", text, re.IGNORECASE | re.MULTILINE):
            raise ValueError("role and task files must leave the TOOLS line to the adapter")
    writer_rule = ("Write LF line endings only. Include this rule in every writable subagent prompt.\n\n"
                   if writable else "")
    brief = f"{role}\n\nTOOLS: {tools}\n\n{writer_rule}{task}"
    if len(brief.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise ValueError(f"assembled brief exceeds {MAX_PROMPT_BYTES} bytes")
    return brief


def executable_not_found(binary: str) -> str:
    """The message for a tool that is not on PATH. It names the next step and keeps the text `executable not found`:
    `peerhub.extensions.recovery_classification` classifies a launch failure by it."""
    return f"{binary} executable not found: install it and sign in {SETUP_HINT}"


class InstructionCapture(Protocol):
    @property
    def args(self) -> list[str]: ...
    def close(self) -> None: ...
    def finish(self, session: str | None) -> None: ...


class SettingsRefusal(str):
    """Why a launch cannot honour its settings, when the refusal has a stable `reason` code of its own."""

    reason: str

    def __new__(cls, message: str, reason: str) -> SettingsRefusal:
        refusal = super().__new__(cls, message)
        refusal.reason = reason
        return refusal


@dataclass(frozen=True)
class ReadOnlyCheck:
    status: Literal["passed", "unconfirmed", "refused"]
    reason: str
    refusal: str | None = None
    command: str | None = None
    file: Path | None = None


@dataclass(frozen=True)
class ProbeTurn:
    argv: list[str]
    payload: bytes | None
    stdin_gate: FirstLineGate | None = None


class ProviderSpec:
    """The one adapter interface (R-adapter-boundary): shared code asks these facts and never names a provider.
    `workspace_access` and `read_only_isolation` are defined by `peerhub.core.peer_kinds.ProviderTraits`."""
    kind: str
    workspace_access: WorkspaceAccess
    read_only_isolation: ReadOnlyIsolation
    silence_mode: Literal["pipe_activity"] = "pipe_activity"
    brief_tools: str | None = None
    include_tools_in_prompt: bool = False
    continues_after_empty_denial = False
    needs_rules_preflight: bool = False
    reply_proof_uses_item_lifecycle: bool = False
    structured_limit_errors: bool = False
    quota_usage_timeout_seconds = QUOTA_PROBE_DEFAULT_TIMEOUT_SECONDS
    quota_refresh_age_seconds = MONITOR_QUOTA_MAX_AGE_SECONDS
    quota_failure_states = frozenset({"ERROR"})
    quota_exit_grace = False
    quota_pool_check: str | None = None
    quota_missing_reasons: Mapping[str, str] = {}
    reports_quota_warnings = True
    has_prompt_cache_estimate = False
    binary: str
    win_names: tuple[str, ...]  # the executable names to look for on Windows, in order
    session_source: str  # where the vendor session id is read from, as recorded in `vendor_session.source`
    resume_flag: str  # token looked up in `--help` output to report CLI-level resume support
    stdin_prompt: bool
    can_resume: bool = False
    reports_last_call_context: bool = False  # context input telemetry with an optional window
    has_rollout_context: bool = False  # local indexed evidence for an exact native session
    reset_credit_rule: str | None = None  # optional quota capability and its observed rule
    max_prompt_bytes: int = MAX_PROMPT_BYTES  # provider-specific inline limit (argv-borne prompts are far smaller)
    background_cause: str | None = None  # failure-text cause when a stream event requests a background task (#545)

    # R-cli-no-self-update: how this CLI's own self-update is turned off on every launch PeerHub makes (ask, probe,
    # catalog read, quota read), never `peerhub update`. `launch_env` names set over the inherited environment;
    # `launch_args` are global arguments placed right after the binary. Nothing is written to the user's own config, except agy's update-check stamp mtime (hold_self_update, #1201).
    launch_env: Mapping[str, str] = {}
    launch_args: tuple[str, ...] = ()

    def launch_env_for(self, env: Mapping[str, str]) -> Mapping[str, str]:
        """`launch_env` adapted to the inherited environment (an adapter may merge with parent values)."""
        del env
        return self.launch_env

    def hold_self_update(self, env: Mapping[str, str]) -> None:
        """Extra self-update guard for a CLI whose switch is not enough; `env` is the launch environment. No-op here."""
    # Model-turn switches apply to asks and model pings. Each adapter places its turn arguments.
    turn_env: Mapping[str, str] = {}
    turn_args: tuple[str, ...] = ()
    option_launch_args: Mapping[str, tuple[str, ...]] = {}
    option_turn_args: Mapping[str, tuple[str, ...]] = {}
    option_turn_env: Mapping[str, Mapping[str, str]] = {}
    ping_option_names: frozenset[str] = frozenset()
    nonpersistent_option: str | None = None
    probe_session_paths: tuple[str, str, tuple[str, ...]] | None = None  # home variable, default folder, session folders
    probe_workspace_scratch = False  # probe workspaces must be created under the operator's trusted parent
    read_only_probe_option: str | None = None  # the supervised permission check which inherits launch options
    tool_item_types: frozenset[str] = frozenset()  # item types whose discarded record cannot hold reply text (#642)
    checks_venv_base = False  # #1044: warn before dispatch when the project venv base interpreter is unreadable
    supports_web = False
    has_page_reader = True  # whether a --web turn can open a page; its `WEB:` line says so
    contains_read_only_checks = False  # #1025: read-only asks get `read_only_check_env` (granted pytest and Git)
    supports_host_check = False  # #1213: writable asks may take `--host-check` and register with the host-wide lock

    # #1301: where `--exclusive-writable-root` is enforced, and the facts its refusals and launch proof ask.
    exclusive_root_platforms: tuple[str, ...] = ()
    exclusive_root_settings: tuple[str, ...] = ()  # settings folders that must not exist in that folder

    # #997: the platform and lowest CLI version on which `--read-dir` is measured; None: the peer has no such option.
    read_dir_support: tuple[str, tuple[int, ...]] | None = None

    def quota_error_type(self, error: type[Exception]) -> str:
        return error.__name__

    def quota_failure_payload(self, extra: Mapping[str, Any]) -> dict[str, Any]:
        return {key: extra[key] for key in ("reason", "consumed_tokens", "num_turns") if key in extra}

    def read_dir_note(self, folders: Sequence[Path]) -> str:
        """What a turn with read-only input folders is told, before its prompt."""
        return ""

    def read_dir_settings_home(self, env: Mapping[str, str]) -> Path | None:
        """The settings folder of a launch with `env`, which no input folder may contain or lie in."""
        return None

    def exclusive_root_rules_kept(self, env: Mapping[str, str]) -> bool:
        return False

    def exclusive_root_homes(self, env: Mapping[str, str], folder: Path) -> tuple[Path, ...]:
        return ()

    def exclusive_root_system_config(self, env: Mapping[str, str]) -> tuple[Path, ...]:
        return ()

    def prove_exclusive_root(self, *, base: list[str], root: str, env: dict[str, str],
                             probe: Callable[..., ProcessResult] | None = None) -> None:
        """Refuse the ask unless a run under its own sandbox settings writes in `root` and not outside it."""
        raise PrespawnError(f"{self.kind} has no launch proof for an exclusive writable folder", reason="proof_failed")

    def brief_tools_for(self, *, writable: bool) -> str | None:
        return self.brief_tools

    def execpolicy_options(self, workspace: str, env: Mapping[str, str], *,
                           writable: bool = True, chain: bool = False) -> tuple[frozenset[str], dict[str, str]]:
        """Options and receipt evidence from a provider's command rules check, when it needs one."""
        return frozenset(), {}

    def probe_turn(self, invocation: ExitStack, prefix: list[str], cwd: Path, prompt: str, *,
                   option: str | None, options: frozenset[str], writable: bool,
                   schema: Path | None, add_dirs: tuple[str, ...], conversation_id: str | None,
                   pinned: bool) -> ProbeTurn:
        """Build the launch probe's child inputs and keep any settings file alive in `invocation`."""
        if option is None and (settings := self.launch_settings(writable=writable)) is not None:
            folder = Path(invocation.enter_context(tempfile.TemporaryDirectory(prefix="peerhub-grant-")))
            path = folder / "settings.json"
            path.write_text(json.dumps(settings), encoding="ascii")
            prefix = [*prefix, "--settings", str(path)]
        turn = self.argv(None, None, prompt, writable, options=options, add_dirs=add_dirs)
        if schema is not None:
            turn = self.structured_turn(turn, schema)
        payload = prompt.encode("utf-8") if self.stdin_prompt else None
        return ProbeTurn([*prefix, *turn], payload)

    def probe_reply(self, output: bytes) -> tuple[str, str] | str:
        """Return the decoded transcript and reply, or the probe's failure evidence."""
        stdout = output.decode("utf-8")
        if len(json_lines(stdout)) != sum(bool(line.strip()) for line in stdout.splitlines()):
            return "CLI stdout contains invalid JSON events"
        return stdout, self.parse(stdout).strip()

    def launch_prefix(self, workspace: str | Path | None = None, *, options: frozenset[str] | None = None) -> list[str]:
        """Arguments between the executable and its subcommand, including probe-wide options."""
        if not self.option_launch_args:
            return list(self.launch_args)
        if options is None:
            from peerhub.extensions.adapters.profiles import enabled_launch_options
            options = enabled_launch_options(self.kind, workspace)
        return [*self.launch_args, *self._option_args(self.option_launch_args, options)]

    @staticmethod
    def _option_args(flags: Mapping[str, tuple[str, ...]], options: frozenset[str]) -> list[str]:
        return [arg for name, args in flags.items() if name in options for arg in args]

    @classmethod
    def model_turn_args(cls, options: frozenset[str]) -> list[str]:
        return [*cls.turn_args, *cls._option_args(cls.option_turn_args, options)]

    def applicable_options(self, options: frozenset[str], *, writable: bool, task_class: str | None,
                           file_only: bool = False) -> frozenset[str]:
        if self.structured_option is not None and task_class not in STRUCTURED_CLASSES:
            options = options - {self.structured_option}
        if self.nonpersistent_option is not None and task_class != "vote":
            return options - {self.nonpersistent_option}
        return options

    # Part of a read-only session binding: a new value keeps native sessions begun under an older read-only launch
    # contract from being resumed.
    read_only_binding_revision: str | None = None
    # Terminal result fields the Bridge hands back to a resumed native session, from each earlier terminal turn of it
    # (`CliRuntimeTarget.remember_session`, #1209).
    session_memory_keys: tuple[str, ...] = ()

    @property
    def has_read_only_gate(self) -> bool:
        return (type(self).read_only_check is not ProviderSpec.read_only_check
                or type(self).require_read_only_launch is not ProviderSpec.require_read_only_launch)

    def read_only_check(self, base: list[str] | None, env: Mapping[str, str],
                        results: Mapping[str, object]) -> ReadOnlyCheck | None:
        """Return the saved read-only tool policy state for providers that have a check."""
        return None

    def require_read_only_launch(self, base: list[str] | None, env: Mapping[str, str],
                                 results: Mapping[str, object]) -> ReadOnlyCheck | None:
        check = self.read_only_check(base, env, results)
        if check is not None and check.status == "refused":
            raise PrespawnError(check.refusal or check.reason)
        return check

    # #979: the launch option that asks the CLI for a schema-validated vote/review verdict, or None.
    structured_option: str | None = None

    def structured_turn(self, turn: list[str], schema_path: Path) -> list[str]:
        """The turn arguments with the verdict schema attached (`schema_path` holds the schema JSON)."""
        return turn

    def structured_reply(self, stdout: str, text: str) -> object | None:
        """The schema-validated result of a completed turn, or None when the CLI reported none."""
        return None

    catalog_args: tuple[str, ...] = ()
    optional_profile_pools: frozenset[str] = frozenset()

    def parse_model_catalog(self, stdout: str, stderr: str) -> dict[str, frozenset[str] | None]:
        """Map selectable models to advertised effort levels, or None for unreported levels."""
        return {}

    def profile_model_family(self, model: str) -> str:
        """Return a model identity suitable for comparing seats."""
        return model

    def profile_effort(self, model: str, effort: str | None) -> str | None:
        """Return the requested effort, including one encoded in the model ID."""
        return effort

    def supported_profile_efforts(self, model: str) -> frozenset[str] | None:
        """Return model-specific effort evidence known without an installed catalog."""
        return None

    def requests_background_task(self, event: dict[str, Any]) -> bool:
        """True when one decoded stream event requests a background task the headless run cannot wait for."""
        return False

    def normalize_denied_actions(self, items: list[Any]) -> list[Any]:
        """Prepare stored tool denials for a public receipt."""
        return items

    def sandbox_bypass_check_state(self, version: str | None) -> dict[str, Any] | None:
        """Whether this host's CLI version and files allow an after-ask sandbox-bypass check (None: no such check)."""
        del version
        return None

    def refusal_before_work(self, res: ProcessResult, model: str | None) -> dict[str, Any] | None:
        """A provider refusal of the launch itself that proves no work began (`reason`, `reset_time`, `message`),
        decided from the exited process alone; None when the output does not prove it (#536)."""
        return None

    def retry_notice(self, message: str) -> str | None:
        """The provider's own text inside a retry notice (an error event that says the run goes on and may still
        complete), else None. Such a notice is neither a failure nor a completed run."""
        return None

    def tool_denial(self, item: Mapping[str, Any]) -> str | None:
        """Return a denial from a completed tool item when the provider identifies one."""
        return None

    command_start_failure_platform: str | None = None
    preferred_command_start_failure: str | None = None

    def command_start_failure(self, item: Mapping[str, Any]) -> str | None:
        """Return a sandbox failure cause, 'neutral' for a command-specific failure, or None."""
        return None

    def sandbox_start_advice(self, message: str | None) -> str | None:
        """Return recovery advice for a recognized sandbox startup diagnostic."""
        return None

    def stop_cause(self, text: str) -> str | None:
        """A short, precise cause when provider-reported error text says the reply stopped: a transport break or a
        content stop (no `: ` inside, the caller puts it before the provider's own text). None when it says neither."""
        return None

    def exit_excerpt_source(self, res: ProcessResult) -> bytes:
        """Raw output for a nonzero exit. The caller redacts and bounds the excerpt."""
        return res.stderr or res.stdout

    def prepare_instruction_capture(self, base: list[str], cwd: Path, env: Mapping[str, str],
                                    options: frozenset[str], add_dirs: tuple[str, ...],
                                    *, resumed: bool, settings: Mapping[str, Any] | None = None,
                                    writable: bool = False, parent: Path | None = None) -> InstructionCapture | None:
        """A per-ask capture whose `args` pass a settings file. When `settings` is given, the file must carry it.
        `parent` is the folder the file must lie in, when the ask has checked one."""
        return None

    def launch_settings(self, *, writable: bool, workspace: str | Path | None = None,
                        roots: tuple[str, ...] = (), read_dirs: tuple[str, ...] = ()) -> dict[str, Any] | None:
        """Settings every launch must carry through a per-ask file (`prepare_instruction_capture`), or None.
        `roots` are the ask's added directories and `read_dirs` its read-only input
        folders. Raises ValueError when the settings cannot be made safe."""
        return None

    def launch_settings_error(self, settings: Mapping[str, Any], version: str | None) -> str | None:
        """Why the installed CLI (`version`, None when unknown) cannot honour `settings`, or None when it can. A
        `SettingsRefusal` also gives the reason code of the refusal."""
        return None

    def launch_settings_need_version(self, settings: Mapping[str, Any]) -> bool:
        """True when `launch_settings_error` needs the installed CLI version for these settings."""
        return False

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = (), web: bool = False) -> list[str]:
        raise NotImplementedError

    def enforces_read_only(self, argv: list[str]) -> bool:
        """Recognize this adapter's OS-enforced read-only invocation."""
        return False

    def parse(self, stdout: str) -> str:
        """Return canonical response text or raise ValueError (garbage / vendor error)."""
        raise NotImplementedError

    def parse_session_id(self, stdout: str) -> str | None:
        """Return a bounded, unambiguous vendor session candidate, when available."""
        return None

    def parse_usage(self, stdout: str) -> dict[str, int] | None:
        """Return reported request usage; absent counters stay unknown, never synthesized as zero."""
        return None


def catalog_slug(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    slug = strip_terminal_controls(value).strip()
    if re.fullmatch(r"[a-z0-9][a-z0-9._:-]*", slug) and slug not in {"model", "slug", "id"}:
        return slug
    return None


def session_id(value: object) -> str | None:
    return value if isinstance(value, str) and _SESSION_ID_RE.fullmatch(value) else None


def usage_fields(usage: object, fields: Mapping[str, str]) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    source = cast("dict[str, Any]", usage)
    out: dict[str, int] = {}
    for key, vendor_key in fields.items():
        value = source.get(vendor_key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[key] = value
    return out or None


def json_lines(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    # LF only (#373): str.splitlines also cuts at U+0085, U+2028 and U+2029, which JSON allows raw inside a string.
    for line in text.split("\n"):
        line = line.removesuffix("\r").strip()
        if line.startswith("{"):
            try:
                v: object = json.loads(line)
            except ValueError:
                continue
            if isinstance(v, dict):
                out.append(cast("dict[str, Any]", v))  # json.loads objects always have str keys
    return out


_RESET_IN_RE = re.compile(r"(?:resets?\s+in|try\s+again\s+in)\s+([0-9]+[hdwms][0-9hdwms]*(?:[ \t]+(?:[0-9]+[hdwms])+(?![A-Za-z0-9]))*)", re.IGNORECASE)
_RESET_AT_TIME_RE = re.compile(r"(?:try\s+again\s+at|resets?(?:\s+at)?)\s+([0-9]{1,2}(?::[0-9]{2}(?::[0-9]{2})?\s*(?:AM|PM)?|\s*(?:AM|PM)))\b", re.IGNORECASE)
_RESET_AT_ISO_RE = re.compile(
    r"(?:resets?\s+at|try\s+again\s+at)\s+"
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]+)?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)"
    r"(?=$|\s|[,;!?)\]}]|\.(?=$|\s|[)\]}]))", re.IGNORECASE,
)


def reset_match(text: str) -> re.Match[str] | None:
    """The first reset match in priority order (in, at time, at ISO); group(1) is the reset, group(0) its phrase."""
    return _RESET_IN_RE.search(text) or _RESET_AT_TIME_RE.search(text) or _RESET_AT_ISO_RE.search(text)


def extract_reset_time(text: str) -> str | None:
    """Return provider reset text verbatim, without timezone or rollover inference."""
    m = reset_match(text)
    return m.group(1).strip() if m else None


def classify_refusal_text(text: str) -> dict[str, Any] | None:
    """Classify an explicit provider error field, never response or arbitrary log text."""
    text = re.sub(r"^(?:(?:api\s+)?error:\s*)+", "", text.strip(), flags=re.IGNORECASE)
    # 1. Quota / resource exhausted
    if re.match(r"(?:(?:Individual|Third-party)\s+quota\s+reached|RESOURCE_EXHAUSTED)\b", text, re.IGNORECASE):
        reset = extract_reset_time(text)
        return {
            "reason": "quota_exhausted",
            "reset_time": reset,
            "message": "Individual quota reached / resource exhausted",
        }
    # 2. Usage limit / rate limit (handles both ASCII and curly apostrophes)
    if re.match(r"(?:You['\u2019]ve\s+hit\s+your\s+usage\s+limit|(?:claude(?:\s+ai)?\s+)?usage\s+limit\s+reached|you['’]ve\s+(?:hit|reached)\s+your\s+(?:[\w-]+\s+){0,2}limit|(?:\d+-hour|\d+-day|weekly|session)\s+(?:third-party\s+)?(?:usage\s+)?limit\s+reached|rate_limit_error|rate\s+limit\s+exceeded|this\s+request\s+would\s+exceed\s+your\s+(?:account['’]s\s+)?rate\s+limit|exceeded\s+your\s+current\s+quota)\b", text, re.IGNORECASE):
        reset = extract_reset_time(text)
        return {
            "reason": "usage_limit",
            "reset_time": reset,
            "message": "usage limit reached",
        }
    # 3. Invalid model selection
    if re.match(r"(?:invalid\s+model\s+selection|model\s+.*?\s+is\s+not\s+recognized|model_not_found|model\s+.*?\s+does\s+not\s+exist"
                r"|the\s+['\"`][^'\"`]+['\"`]\s+model\s+is\s+not\s+supported)\b", text, re.IGNORECASE):
        return {
            "reason": "invalid_model",
            "reset_time": None,
            "message": "invalid model selection",
        }
    # 3b. The chosen model is at capacity: nothing about the account or the model id is wrong; retry later or pick another
    if re.match(r"selected\s+model\s+is\s+at\s+capacity\b", text, re.IGNORECASE):
        return {
            "reason": "model_capacity",
            "reset_time": None,
            "message": "model at capacity",
        }
    # 4. Auth failure
    if re.match(r"authentication_error\b|UNAUTHENTICATED\b|auth\s+failure\b|authentication\s+required\b|Please\s+run\s+`agy\s+login`|login\s+required\b|invalid\s+api\s+key\b|API\s+key\s+not\s+found\b", text, re.IGNORECASE):
        return {
            "reason": "auth_failure",
            "reset_time": None,
            "message": "authentication failure",
        }
    return None


def launch_environment(spec: ProviderSpec, env: Mapping[str, str], *, model_turn: bool = False,
                       options: frozenset[str] = frozenset()) -> dict[str, str]:
    """`env` with the spec's launch switches set. A name is replaced whatever its case (Windows names are case-blind)."""
    overrides = dict(spec.launch_env_for(env))
    managed: set[str] = set()
    if model_turn:
        overrides.update(spec.turn_env)
        for option, values in spec.option_turn_env.items():
            managed.update(values)
            if option in options:
                overrides.update(values)
    names = {name.upper() for name in (*managed, *overrides)}
    launch = {**{k: v for k, v in env.items() if k.upper() not in names}, **overrides}
    spec.hold_self_update(launch)
    return launch


def probe_cli(base: list[str], args: list[str], *, env: Mapping[str, str], cwd: str, timeout_s: float,
              max_bytes: int) -> ProcessResult:
    """Run a bounded, zero-token CLI probe."""
    return run_bounded([*base, *args], stdin=None, cwd=cwd, env=env, timeout_s=timeout_s, max_bytes=max_bytes)


def _fingerprint(path: Path) -> _FileIdentity:
    real = path.resolve(strict=True)
    info = real.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("command component is not a regular file")
    # normcase folds case, so in a case-sensitive directory two executables named alike up to case could match on
    # path, size and mtime alone; the device and file ID tell them apart (#1204).
    return (os.path.normcase(str(path)), os.path.normcase(str(real)), *_file_stat_key(info))


def _file_stat_key(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def launcher_target(launcher: Path, env: Mapping[str, str]) -> Path | None:
    with launcher.open("rb") as script:
        content = script.read(8193)
    if len(content) > 8192:
        return None
    variables = {name.casefold(): value for name, value in env.items()}
    candidates: set[Path] = set()
    for match in _LAUNCHER_EXE.finditer(content.decode("utf-8-sig", errors="replace")):
        raw = re.sub(r"%~dp0|%dp0%", lambda _: str(launcher.parent) + os.sep, match[1] or match[2], flags=re.IGNORECASE)
        raw = _LAUNCHER_ENV.sub(lambda m: variables.get(m[1].casefold(), m[0]), raw)
        exe = Path(raw)
        if "%" not in raw and exe.is_absolute() and exe.is_file():
            candidates.add(exe.resolve())
    return candidates.pop() if len(candidates) == 1 else None


def _command_paths(base: list[str], env: Mapping[str, str], *, require_launcher_target: bool) -> tuple[Path, ...]:
    paths = [Path(arg) for arg in base]
    if not paths or any(not p.is_absolute() for p in paths):
        return ()  # PATH, cwd or non-file arguments can change the command's meaning.
    launcher = paths[0]
    if launcher.suffix.lower() in (".cmd", ".bat"):
        target = launcher_target(launcher, env)
        if target is not None:
            paths.append(target)
        elif require_launcher_target:
            return ()
    return tuple(paths)


def command_identity(base: list[str], env: Mapping[str, str], *, require_launcher_target: bool = False) -> CommandIdentity | None:
    """Fingerprint resolved commands, including explicit script arguments and recognizable batch targets."""
    try:
        paths = _command_paths(base, env, require_launcher_target=require_launcher_target)
        return tuple(_fingerprint(p) for p in paths) or None
    except (OSError, RuntimeError, ValueError):
        return None


# #1212: version 2 of the executable fingerprint. Version 1 (a bare hex digest) left out the device and file ID, so two
# executables whose paths differ only in case, with equal size and mtime, shared one fingerprint. Evidence saved under
# a version 1 fingerprint cannot prove which executable it was made for, so it is refused, never migrated.
FINGERPRINT_PREFIX = "v2:"


def _fingerprint_key(identity: CommandIdentity) -> str:
    return FINGERPRINT_PREFIX + hashlib.sha256(json.dumps(identity).encode("ascii")).hexdigest()


def executable_fingerprint(base: list[str], env: Mapping[str, str]) -> str | None:
    """Identify the executable without retaining its machine-specific path in evidence: the read-only probe PASS,
    instruction evidence and profile verification are keyed by it. None when a file has no file ID."""
    identity = cache_identity(base, env, require_launcher_target=True)
    return _fingerprint_key(identity) if identity else None


@dataclass(frozen=True)
class ExecutableIdentity:
    paths: tuple[Path, ...]
    files: CommandIdentity

    @property
    def fingerprint(self) -> str:
        return _fingerprint_key(self.files)

    @property
    def size(self) -> int:
        return sum(file[2] for file in self.files)


def executable_identity(base: list[str], env: Mapping[str, str]) -> ExecutableIdentity | None:
    """Get the v2 identity, retaining the original path spellings for opening the files."""
    try:
        paths = _command_paths(base, env, require_launcher_target=True)
        files = tuple(_fingerprint(path) for path in paths)
        return ExecutableIdentity(paths, files) if files and all(file[5] for file in files) else None
    except (OSError, RuntimeError, ValueError):
        return None


@cache
def executable_content(identity: ExecutableIdentity) -> str:
    """Hash an executable, or the ordered file digests of a launcher and its target."""
    digests: list[bytes] = []
    for path, file in zip(identity.paths, identity.files, strict=True):
        with path.open("rb") as source:
            expected = file[2:]
            if _file_stat_key(os.fstat(source.fileno())) != expected:
                raise OSError("executable changed before hashing")
            digests.append(hashlib.file_digest(source, "sha256").digest())
            if _file_stat_key(os.fstat(source.fileno())) != expected:
                raise OSError("executable changed while hashing")
    return digests[0].hex() if len(digests) == 1 else hashlib.sha256(b"".join(digests)).hexdigest()


def legacy_fingerprint(value: object) -> bool:
    """A fingerprint saved by a PeerHub before version 2: it proves no single executable (#1212)."""
    return isinstance(value, str) and bool(value) and not value.startswith(FINGERPRINT_PREFIX)


def cache_identity(base: list[str], env: Mapping[str, str], *,
                   require_launcher_target: bool = False) -> CommandIdentity | None:
    """`command_identity` as a disk cache key, or None when a file has no file ID: path, size and mtime alone can
    merge two executables (#1204), so such a command is probed every time instead."""
    identity = (command_identity(base, env, require_launcher_target=True) if require_launcher_target
                else command_identity(base, env))
    return identity if identity is not None and all(file[5] for file in identity) else None


def probe_cache_path(namespace: str, identity: CommandIdentity, env: Mapping[str, str]) -> Path:
    configured = env.get("PEERHUB_CONFIG_HOME", "").strip()
    root = Path(configured).expanduser() if configured else Path.home() / ".peerhub" / "cache"
    digest = hashlib.sha256(json.dumps(identity).encode("ascii")).hexdigest()
    return root / namespace / f"{digest}.json"


def _try_cache_lock(file: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as exc:
        if os.name == "nt" and exc.errno in (errno.EACCES, errno.EDEADLK):
            return False
        raise
    return True


@contextmanager
def probe_cache_lock(path: Path, wait_s: float, *, renew: Callable[[], None] | None = None,
                     cancelled: Callable[[], bool] | None = None, raise_unavailable: bool = False,
                     ) -> Generator[Literal["acquired", "busy", "unavailable"], None, None]:
    """Pin one lock file per identity. Closing it releases the lock, including on process exit.

    Callers that report acquisition errors can request the original OSError.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = path.with_suffix(".lock").open("a+b")
    except OSError:
        if raise_unavailable:
            raise
        yield "unavailable"
        return
    with lock:
        deadline = time.monotonic() + wait_s
        next_renewal = time.monotonic()
        while cancelled is None or not cancelled():
            try:
                acquired = _try_cache_lock(lock)
            except OSError:
                if raise_unavailable:
                    raise
                yield "unavailable"
                return
            if acquired:
                yield "acquired"
                return
            now = time.monotonic()
            if now >= deadline:
                break
            if renew is not None and now >= next_renewal:
                renew()
                next_renewal = now + 5.0
            time.sleep(min(.1, deadline - now))
        yield "busy"


def read_probe_cache(path: Path) -> tuple[float, dict[str, object]] | None:
    try:
        with path.open(encoding="utf-8") as stream:
            age = time.time() - os.fstat(stream.fileno()).st_mtime
            data: object = json.loads(stream.read(512))
    except (OSError, ValueError, RecursionError):
        return None
    if age >= 0 and isinstance(data, dict):
        return age, cast(dict[str, object], data)
    return None


def write_probe_cache(path: Path, data: dict[str, object]) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream)
        temporary.replace(path)
    except OSError:
        pass  # A cache is optional on read-only hosts.
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


@dataclass(frozen=True)
class CliVersion:
    version: str | None = None
    line: str | None = None
    failure: str | None = None
    timeout_s: float | None = None
    cached_at: float | None = None


def parse_cli_version(text: str) -> CliVersion:
    """The version and the line it came from. Lines that start like a version line are read, a whole version line
    before one with more text; if they name different versions, a notice cannot be told from the answer and there is
    no version. Without such a line, the version of the only line that has one. A notice that starts like a version
    line is still read when the CLI's own line does not. The cap applies to the chosen line, so pass the text
    uncapped."""
    lines = text.strip().splitlines()
    shaped = [found for found in lines if _VERSION_LINE.match(found.strip())]
    named = shaped or [found for found in lines if VERSION_RE.search(found)]
    versions = {cast("re.Match[str]", VERSION_RE.search(found))[0] for found in named}
    agreed = len(versions) == 1 if shaped else len(named) == 1
    line = next((found for found in named if _VERSION_LINE.fullmatch(found.strip())),
                named[0] if named else lines[0] if lines else "")
    match = VERSION_RE.search(line) if agreed else None
    if len(line) > VERSION_LINE_CHARS:
        line = line[:VERSION_LINE_CHARS] + "...[truncated]"
    return CliVersion(match[0] if match else None, line or None)


def run_version_probe(base: list[str], *, env: Mapping[str, str], cwd: str, timeout_s: float,
                      max_bytes: int, san: Sanitizer | None = None,
                      probe: Callable[..., ProcessResult] | None = None) -> CliVersion:
    result = (probe or probe_cli)(base, ["--version"], env=env, cwd=cwd, timeout_s=timeout_s, max_bytes=max_bytes)
    for flag in (*PROBE_TIMEOUT_FLAGS, "aborted", "stdout_truncated", "output_truncated"):
        if getattr(result, flag):
            return CliVersion(failure=flag, timeout_s=timeout_s if flag in PROBE_TIMEOUT_FLAGS else None)
    if result.returncode != 0:
        return CliVersion(failure=f"exit {result.returncode}")
    return parse_cli_version(provider_excerpt(result.stdout or result.stderr, san or Sanitizer(env_secrets(env)), None))


def _read_cli_version(path: Path) -> CliVersion | None:
    cached = read_probe_cache(path)
    if cached is None:
        return None
    age, data = cached
    version, failure, timeout_s = data.get("version"), data.get("failure"), data.get("timeout_s")
    if age < VERSION_CACHE_MAX_AGE_SECONDS and failure is None and isinstance(version, str) and VERSION_RE.fullmatch(version):
        return CliVersion(version, version, cached_at=time.time() - age)
    if age < VERSION_PROBE_BACKOFF_SECONDS and isinstance(failure, str) and failure in PROBE_TIMEOUT_FLAGS:
        duration = float(timeout_s) if isinstance(timeout_s, (int, float)) else None
        return CliVersion(failure=failure, timeout_s=duration)
    return None


def read_cached_cli_version(base: list[str], env: Mapping[str, str]) -> CliVersion | None:
    """Read evidence for the current executable without acquiring a lock or starting a probe."""
    identity = cache_identity(base, env)
    if identity is None:
        return None
    try:
        return _read_cli_version(probe_cache_path("cli-version-v2", identity, env))
    except (OSError, RuntimeError, ValueError):
        return None


def cached_cli_version(base: list[str], env: Mapping[str, str], probe: Callable[[], CliVersion], *,
                       wait_s: float, renew: Callable[[], None] | None = None,
                       cancelled: Callable[[], bool] | None = None) -> CliVersion:
    """Read or probe a binary version under a cross-process lock. Timeout markers carry no output."""
    identity = cache_identity(base, env)
    if identity is None:
        return probe()
    try:
        path = probe_cache_path("cli-version-v2", identity, env)
    except (OSError, RuntimeError, ValueError):
        return probe()
    with probe_cache_lock(path, wait_s, renew=renew, cancelled=cancelled) as lock:
        if lock == "busy":
            return CliVersion(failure="probe already in progress")
        if lock == "unavailable":
            return probe()
        if identity != cache_identity(base, env):
            return CliVersion(failure="executable changed before probe")
        cached = _read_cli_version(path)
        if cached is not None:
            return cached
        result = probe()
        if identity == cache_identity(base, env) and (cancelled is None or not cancelled()):
            if result.version is not None and result.failure is None:
                write_probe_cache(path, {"version": result.version})
            elif result.failure in PROBE_TIMEOUT_FLAGS:
                write_probe_cache(path, {"failure": result.failure, "timeout_s": result.timeout_s})
        return result


def provider_text(text: str, san: Sanitizer, limit: int | None = EXCERPT_CHARS) -> str:
    """Provider-supplied text as a bounded, redacted, control-free string. Redact the original text first (a registered
    literal that carries a control sequence is only found there), strip the controls, redact again (a literal the
    controls had split is whole now), and truncate last."""
    return san.clean(strip_terminal_controls(san.clean(text)), limit)


def provider_excerpt(b: bytes, san: Sanitizer, limit: int | None = EXCERPT_CHARS) -> str:
    """Provider output (bytes) as a bounded, redacted, control-free excerpt; see `provider_text`."""
    return provider_text(decode_stderr(b), san, limit)


def limit_reason(text: str) -> str | None:
    """The refusal reason in a stored runtime error (`ag exited 1: ...`, `...; stderr: ...`), or None."""
    for line in text.splitlines():
        body = line.split(": ", 1)[1] if re.match(r"^(?:ag|cc|cx) exited", line) and ": " in line else line
        for part in (body, body.rsplit("stderr: ", 1)[-1]):
            found = classify_refusal_text(part) if part.strip() else None
            if found is not None:
                return str(found["reason"])
    return None
