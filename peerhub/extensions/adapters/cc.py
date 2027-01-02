"""Claude Code CLI arguments and terminal output."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from string import ascii_letters, digits
from typing import Any, Mapping, cast

from peerhub.core.quota_policy import CLAUDE_QUOTA_MAX_AGE_SECONDS, CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS
from peerhub.extensions.adapters.cc_instructions import prepare_capture
from peerhub.extensions.adapters.common import (
    InstructionCapture, ProviderSpec, SettingsRefusal, git_display_env, json_lines,
)
from peerhub.extensions.adapters.event_parser import parse_event_reply, parse_provider_events
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.instruction_evidence import user_home
from peerhub.extensions.adapters.gate_snapshot import gate_script
from peerhub.extensions.adapters.python_grant import workspace_packages
from peerhub.extensions.adapters.structured import STRUCTURED_OPTION, VERDICT_SCHEMA_JSON
from peerhub.extensions.adapters.telemetry import cc_main_event
from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY
from peerhub.extensions.quota_types import normalize_probe_failure


_QUOTA_FAILURE_REASONS = frozenset({
    "timeout", "quota_probe_timeout", QUOTA_PROBE_LOAD_DELAY, "claude_usage_timeout", "claude_usage_tree_exit_unconfirmed",
    "claude_usage_spawn_failed", "claude_usage_settings_unsupported", "claude_usage_unparseable",
    "timezone_database_missing", "unsupported_timezone",
})
_QUOTA_ERROR_TYPES = frozenset({
    OSError, PermissionError, FileNotFoundError, RuntimeError, ValueError, TimeoutError, subprocess.TimeoutExpired,
})


# #545: CLAUDE_CODE_DISABLE_BACKGROUND_TASKS removes run_in_background from Bash (Claude Code 2.1.334).
# Keep the foreground reminder and background-request detection as backstops because nothing wakes an ended headless turn.
HEADLESS_NOTE = ("This is a headless run: nothing wakes you after your turn ends. Run every command in the foreground, "
                 "never use run_in_background or wait for a background-task notification, and finish the work in this turn. "
                 "The working directory is already the workspace. Use one plain command per call, "
                 "without `cd`, chaining, pipes or redirection. Pass plain unquoted arguments without quotes, "
                 "backslashes, braces, tildes, dollar or percent signs or backticks, "
                 "and write short options separately (-q -x, not -qx). "
                 "No approval is possible: when a command is denied, do not ask for approval, continue with other tools "
                 "and report what was denied.")
BACKGROUND_CAUSE = "the run requested a background task (it may have been denied), and a headless turn cannot wait for one"
_BACKGROUND_TOOLS = ("Monitor",)  # tools that only wait for a background task

# Claude Code checks each segment of a compound Bash command independently.
# #831: rg, grep and findstr follow a path operand that names a symlink or junction out of the workspace. A Bash glob
# cannot tell a pattern from a path, so the gate checks each rg operand on the filesystem. grep and findstr stay
# denied: Windows grep is an MSYS program that can follow emulated links the gate's Win32 lstat sees as files. #832: diff, show and log patches and pickaxe searches run a configured diff.external, diff driver or
# textconv program unless the guard flags come first, so only guarded commands are granted (option clusters such as
# -wp and --diff-merges make a deny list of patch options leaky). A deny glob cannot require the flags, so Claude Code's
# own read-only approval of a plain `git diff` (if it gives one) is outside this grant's control.
_GIT_PATCH_GUARD = "--no-ext-diff --no-textconv"
# #676: the granted commands (pytest, Pyright, guarded Git display, git grep, gh read, and for writable asks git mv
# (#980) and workspace Python) are defined once, by the shared token classifier (`grant_classifier`), and allowed
# only by the PreToolUse gate; the settings carry no Bash allow rule. The denies below are a coarse backstop.
_GH_DENIED_PREFIXES = (
    "gh actions-cache", "gh alias", "gh api", "gh attestation", "gh auth", "gh browse", "gh cache",
    "gh codespace", "gh completion", "gh config", "gh extension", "gh gist", "gh gpg-key",
    "gh label", "gh org", "gh project", "gh release", "gh repo", "gh ruleset", "gh search",
    "gh secret", "gh ssh-key", "gh status", "gh variable", "gh workflow",
    "gh issue close", "gh issue comment", "gh issue create", "gh issue delete",
    "gh issue edit", "gh issue lock", "gh issue pin", "gh issue reopen", "gh issue transfer",
    "gh issue unlock", "gh issue unpin",
    "gh pr checkout", "gh pr close", "gh pr comment", "gh pr create", "gh pr edit", "gh pr lock",
    "gh pr merge", "gh pr ready", "gh pr reopen", "gh pr review", "gh pr unlock", "gh pr update-branch",
    "gh run cancel", "gh run delete", "gh run download", "gh run rerun", "gh run watch",
)
_SHELL_CHARS = ("{", "}", "~", "$", "%", "`", '"', "'", "\\")


def _short_clusters(command: str, letters: str) -> tuple[str, ...]:
    """Deny short-option clusters such as `-qo`. A cluster can carry a denied letter only after
    boolean options, so denying any two-letter start drawn from those letters covers every length."""
    return tuple(f"{command} * -{first}{second}*" for first in letters for second in letters)


_LINK_READERS = ("grep", "findstr")  # rg: the gate checks each path operand for links (#787)
_LS_FILES_SHORT = "cdmiskutvfz"  # boolean short options of git ls-files; a cluster may end in -o
_GREP_SHORT = "aIiwvhHEGPFnlLczopWqr"  # boolean short options of git grep; a cluster may end in -O, also after -NUM
_STATUS_SHORT = "sbvz"  # boolean short options of git status; a cluster may end in -u
_BASH_DENIES = (
    *(f"{command}:*" for command in _LINK_READERS),
    "git -c*", "git --config-env*", "git *--output*", "git *--ext-diff*", "git *--textconv*",
    # #1342: `-*O*` also refused `git grep -n TODO`. Longer clusters than two letters are left to the gate, which refuses all.
    "git grep* -O*", *(f"git grep* -{first}O*" for first in _GREP_SHORT + digits), "git grep* --op*",
    # #831: Git for Windows walks junctions as directories, so listing or searching untracked files reads outside the
    # workspace. Status, ls-files and grep accept unique long-option prefixes (--unt, --oth, --no-ind); log and diff
    # options do not. A config gpg.program runs on --show-signature.
    # --no-index compares any two files, including one behind a junction; --ignored lists ignored names behind one.
    "git grep *--u*", "git grep *--no-i*", "git *--no-index*", "git *--show-signature*", "git status* --ig*",
    "git ls-files* -o*", "git ls-files* --o*",
    *(f"git ls-files* -{first}{second}*" for first in _LS_FILES_SHORT for second in _LS_FILES_SHORT + "o"),
    "git status* -u*", "git status* --u*",
    *(f"git status* -{first}{second}*" for first in _STATUS_SHORT for second in _STATUS_SHORT + "u"
      if first + second != "sb"),
    *(f"git status* -sb{third}*" for third in _STATUS_SHORT + "u"),
    *(f"{command}:*" for command in _GH_DENIED_PREFIXES),
    "gh -*", "gh *--web*", "gh * -w", "gh * -w *",
    # Bundled -w: deny every cluster of gh's boolean short options (-a -c -d -h -v -w).
    *_short_clusters("gh", "acdhvw"),
    # #786: one rule for every granted command. Bash quoting, escaping and expansion can rebuild
    # a denied flag or path from plain pieces, so deny those characters in any argument.
    *(f"*{char}*" for char in _SHELL_CHARS),
    # Match the remaining literal path spellings. Claude globs do not parse paths.
    *(f"{command} *:/*" for command in ("python", "git")),
    "*/../*", "*/..", "*/.. *",
    *(f"*{separator}{path}" for separator in (" ", "=") for path in ("/*", "..", ".. *", "../*")),
    # Only pytest and Pyright are granted under the python prefix.
    # A terminal :* is Claude's command-prefix operator, so use a glob after the colon.
    *(f"python *{separator}{letter}:**" for separator in (" ", "=") for letter in ascii_letters),
)
# #676 review: read-only pytest takes a closed option set, common to cc and ag (ag.py _PYTEST_READ_ONLY_ARG):
# -q -v -x -s, -k WORD, -m WORD, -p no:NAME, --maxfail=N, --tb=STYLE, --version, --collect-only and test paths.
# A deny glob has only `*`, so the set is closed by a prefix tree: at each prefix of an allowed option every next
# character that leaves the set is denied. Short options and option values range over printable ASCII; long option
# names over the characters an option name (or an argparse abbreviation of one) can hold. Words ending in `=` or `:`
# take any value: pytest validates --maxfail and --tb, and `no:NAME` only blocks a plugin. This shuts out -p MODULE,
# -c, --rootdir, --confcutdir, -o/--override-ini, @argfile and the writing options (--basetemp, --junitxml, --log-file,
# cache_dir). Writable asks keep the open pytest grant.
# No glob here relies on exact whitespace: Claude Code matched the former `-p  *` (two spaces) as `-p *` and denied
# the granted `-p no:NAME` (live probe, #1137), so it collapses whitespace in a rule; a tab may fold the same way.
# A tab or doubled space between words therefore has no backstop glob; the gate splits such a command into the same
# words and decides (R-cc-ro-pytest-backstop).
_PYTEST_READ_ONLY_OPTIONS = ("-q", "-v", "-x", "-s", "-k", "-m", "-p no:", "--version", "--collect-only",
                             "--maxfail=", "--tb=")
_PRINTABLE = tuple(chr(code) for code in range(0x21, 0x7f) if chr(code) not in (*_SHELL_CHARS, "*"))
_OPTION_NAME_CHARS = (*ascii_letters, *"0123456789", "-", "_", "=")


def _closed_option_denies(command: str, allowed: tuple[str, ...]) -> tuple[str, ...]:
    """Deny every option word after `command` that leaves `allowed` (see _PYTEST_READ_ONLY_OPTIONS)."""
    prefixes = sorted({word[:end] for word in allowed for end in range(1, len(word) + 1)})
    denies: list[str] = []
    for prefix in prefixes:
        if prefix in allowed and prefix[-1] in "=:":
            continue
        following = {word[len(prefix)] for word in allowed if word.startswith(prefix) and len(word) > len(prefix)}
        chars = _OPTION_NAME_CHARS if prefix.startswith("--") else _PRINTABLE
        denies += [f"{command}* {prefix}{char}*" for char in chars if char not in following]
        if " " in prefix[:-1] and prefix not in allowed:  # a value cut short: `-p no` names the module `no`
            denies += [f"{command}* {prefix}", f"{command}* {prefix} *"]
    # Round 2: Bash quoting and escaping rebuild an option from pieces the prefix tree never sees ("-p" x, -q"o"),
    # so any quote, backslash, `$` or backtick denies the command; -k and -m take bare-word expressions only.
    # The global `*"*`-style denies already cover these; this keeps the closed set self-contained.
    quoting = tuple(f"{command}*{char}*" for char in ('"', "'", "\\", "$", "`"))
    return (*denies, f"{command}* @*", *quoting)


# `python *-m` also matches interpreter flags before the check (`python -B -m pytest`); the gate enforces the options
# on the normalized command. The closed tree already denies -o and every short cluster after `-m pytest`, so no
# global glob denies script or workspace-module arguments such as `-o`.
_BASH_READ_ONLY_DENIES = (
    *_closed_option_denies("python *-m pytest", _PYTEST_READ_ONLY_OPTIONS),
    "python *-m pyright *--outputjson*", "python *-m pyright *--createstub*",
)


# #676: both modes run `python -m <workspace package>` and `python <relative script>.py` (read-only since the owner
# decision of 2026-12-16), allowed by the gate only, after the interpreter flags -B, -u, -I and -X utf8.
_PYTHON_OPTION_LETTERS = tuple(letter for letter in ascii_letters + "0123456789" if letter not in "mBuIX")
_MODULE_CHARS = ascii_letters + "0123456789_."
# These globs are a coarse backstop only: `*` crosses spaces and a glob cannot say "not a device name", so the
# PreToolUse gate (`cc_bash_gate`, the shared token classifier) decides. Do not add spelling-specific denies here.
_BASH_PYTHON_DENIES = (
    "python --*", "python -",
    # Claude splits compound commands itself; these keep a script's line a single plain command regardless.
    *(f"python *{char}*" for char in ("|", ";", "&", "<", ">", "\n", "\r", "(", ")")),
    *(f"python -{letter}*" for letter in _PYTHON_OPTION_LETTERS),
    *(f"python -m{char}*" for char in _MODULE_CHARS),
    # A drive-relative script path (`python C:x.py`) has only one space, which the ` C:**` denies above need two for.
    # `**`, not `*`: a terminal `:*` is the legacy prefix form and would read as the command `python C`.
    *(f"python {letter}:**" for letter in ascii_letters),
)
_GATE_TIMEOUT_SECONDS = 15


class GateUnavailable(ValueError):
    """#676: the Bash gate cannot be placed safely, so the ask must not launch."""


def _gate_hook(*, writable: bool, workspace: Path, packages: tuple[str, ...],
               roots: tuple[Path, ...] = ()) -> dict[str, Any]:
    """#676: the PreToolUse hook that runs the shared token classifier on every Bash command (exec form, no shell),
    from the trusted snapshot (`gate_snapshot`) under `python -I -S`. Raises GateUnavailable when the snapshot would
    sit inside the workspace or another root the ask can reach (for example TEMP inside the checkout), where the
    peer could edit it."""
    script = gate_script()
    if any(script.is_relative_to(root) for root in (workspace, *roots)):
        raise GateUnavailable(f"the cc Bash gate snapshot {script.parent} would be inside the ask's workspace or an "
                              "added directory; set TEMP outside them")
    args = ["-I", "-S", str(script), "--workspace", str(workspace), "--packages", ",".join(packages)]
    # `onFailure: block`: a timeout, failed start, other exit code or malformed output blocks the call instead of
    # continuing through the permission flow (Claude Code hooks docs, v2.1.295+; see GATE_MIN_CLI_VERSION).
    args += ["--writable"] if writable else []
    args += [arg for root in roots for arg in ("--root", str(root))]  # S3c: rg must resolve outside every root
    command = {"type": "command", "command": sys.executable, "args": args,
               "timeout": _GATE_TIMEOUT_SECONDS, "onFailure": "block"}
    return {"PreToolUse": [{"matcher": "Bash", "hooks": [command]}]}


GATE_MIN_CLI_VERSION = (2, 1, 295)  # the first Claude Code with the hook `onFailure` field


def gate_version_error(version: str | None) -> str | None:
    """#676: the gate is only safe where a failed hook blocks; refuse an older or unknown Claude Code."""
    minimum = ".".join(map(str, GATE_MIN_CLI_VERSION))
    parts = re.match(r"(\d+)\.(\d+)\.(\d+)", version or "")
    if parts is None:
        return f"cannot confirm Claude Code {minimum}+ for the Bash gate (hook onFailure): installed version unknown"
    if tuple(int(part) for part in parts.groups()) < GATE_MIN_CLI_VERSION:
        return f"Claude Code {version} is older than {minimum}, which the Bash gate needs (hook onFailure); update it"
    return None


READ_DIR_MIN_CLI_VERSION = (2, 1, 357)  # #997: the version the two --read-dir rules were measured on


def read_dir_version_error(version: str | None) -> str | None:
    """#997: the two rules of --read-dir are measured from one Claude Code version; refuse an older or unknown one.
    A prerelease of that version is older than it."""
    minimum = ".".join(map(str, READ_DIR_MIN_CLI_VERSION))
    parts = re.match(r"(\d+)\.(\d+)\.(\d+)(-)?", version or "")
    if parts is None:
        return f"cannot confirm Claude Code {minimum}+, which --read-dir needs: installed version unknown; update it"
    found = tuple(int(part) for part in parts.groups()[:3])
    if (found, parts[4] is None) < (READ_DIR_MIN_CLI_VERSION, True):
        return f"Claude Code {version} is older than {minimum}, which --read-dir needs; update it"
    return None


def _rule_path(folder: str) -> str:
    """A folder as a Claude Code permission rule spells it: `//d/in put/**` for `D:\\in put`."""
    path = Path(folder)
    return f"//{path.drive[0].lower()}{path.as_posix()[2:]}/**"


def permission_settings(*, writable: bool, packages: tuple[str, ...] = (),
                        workspace: str | Path | None = None, roots: tuple[str, ...] = (),
                        read_dirs: tuple[str, ...] = ()) -> dict[str, Any]:
    """The per-ask Bash gate and its backstop denies as Claude Code settings. #786: they travel in a `--settings`
    file because the rules hold characters a .cmd launcher rejects and would overflow the cmd.exe line limit.
    `packages` are the workspace's top-level packages (`python_grant.workspace_packages`), granted to both modes.

    #676: there is no Bash allow rule. A Bash call runs only when the gate prints `allow`; a skipped, disabled,
    timed-out or crashed hook leaves Claude Code's headless default, which denies. Without a workspace there is no
    gate, so no Bash command is granted. `roots` are the ask's added directories; GateUnavailable when the gate
    snapshot would sit inside the workspace or one of them.

    #997: each of `read_dirs` gets an allow rule for reading and a deny rule for editing, always both."""
    deny = [f"Bash({pattern})" for pattern in _BASH_DENIES]
    if not writable:
        deny += [f"Bash({pattern})" for pattern in _BASH_READ_ONLY_DENIES]
    deny += [f"Bash({pattern})" for pattern in _BASH_PYTHON_DENIES]
    # --settings outranks project and local settings, so this pins hooks on against a workspace `disableAllHooks`.
    allow = [f"Read({_rule_path(folder)})" for folder in read_dirs]
    deny += [f"Edit({_rule_path(folder)})" for folder in read_dirs]
    settings: dict[str, Any] = {"permissions": {"allow": allow, "deny": deny}, "disableAllHooks": False}
    if workspace is not None:
        settings["hooks"] = _gate_hook(writable=writable, workspace=Path(workspace).resolve(), packages=packages,
                                       roots=tuple(Path(root).resolve() for root in roots))
    return settings


def requests_background_task(event: dict[str, Any]) -> bool:
    """True when an assistant message of the stream requests a tool in the background (`run_in_background: true`).
    The request is the evidence: the stream does not say whether the tool was allowed to start it."""
    message = event.get("message")
    content: Any = cast("dict[str, Any]", message).get("content") if event.get("type") == "assistant" and isinstance(message, dict) else None
    for block in cast("list[Any]", content) if isinstance(content, list) else []:
        if isinstance(block, dict) and cast("dict[str, Any]", block).get("type") == "tool_use":
            tool_input: Any = cast("dict[str, Any]", block).get("input")
            if cast("dict[str, Any]", block).get("name") in _BACKGROUND_TOOLS or (
                    isinstance(tool_input, dict) and cast("dict[str, Any]", tool_input).get("run_in_background") is True):
                return True
    return False


class CcSpec(ProviderSpec):
    structured_limit_errors = True
    quota_usage_timeout_seconds = CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS
    quota_refresh_age_seconds = CLAUDE_QUOTA_MAX_AGE_SECONDS
    quota_failure_states = frozenset({"ERROR", "UNAVAILABLE"})
    quota_missing_reasons = {"ABSENT": "not reported by provider; plan=unknown", "UNKNOWN": "claude_usage_partial"}
    reports_quota_warnings = False
    has_prompt_cache_estimate = True

    supports_web = True
    contains_read_only_checks = True
    brief_tools = ("Grep, Glob and Read tools for search and reads, and Grep for quoted or regex patterns. Bash rg "
                   "takes a path (. for the workspace, or existing workspace-relative files or directories that are not "
                   "links); Bash grep, findstr, cat, ls and other readers are denied. Read-only gh, pytest (relative "
                   "paths only), Pyright. Git commands run from the working directory (no -C or cd): git status, "
                   "git ls-files, git grep PATTERN, git log; "
                   f"git diff {_GIT_PATCH_GUARD} ARGS; git show {_GIT_PATCH_GUARD} ARGS; git log with "
                   f"-p, -G WORD or -S WORD needs the same two flags first: git log {_GIT_PATCH_GUARD} ARGS. ARGS and git log take "
                   "common flags only (such as --oneline, --stat or -3). Other Git reads are not granted. Name a commit by hash, branch or tag: HEAD^ and HEAD~1 are not granted. Full HEAD "
                   f"hash: git log -1 --format=raw. A file or folder at a commit: git show {_GIT_PATCH_GUARD} SHA:PATH, "
                   "with PATH from the repository root. Grep and Glob may skip directory junctions (#854): a miss "
                   "there proves nothing; pass the junction or its target as the search path, or Read by path.")
    kind, binary, resume_flag, stdin_prompt = "cc", "claude", "--resume", True
    probe_session_paths = ("CLAUDE_CONFIG_DIR", ".claude", ("projects",))
    can_resume = True
    include_tools_in_prompt = True  # #676: the peer sees its grant, so it stops trying denied commands
    needs_rules_preflight = True
    read_dir_support = ("win32", READ_DIR_MIN_CLI_VERSION)
    workspace_access, read_only_isolation = "write", "provider_policy"  # headless deny-by-default permissions: a policy, not a sandbox
    win_names, session_source = ("claude.cmd", "claude.exe"), "cc.result.session_id"
    launch_env = {"DISABLE_AUTOUPDATER": "1", **git_display_env({})}  # R-cli-no-self-update (Claude Code env docs)
    turn_env = {
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "RIPGREP_CONFIG_PATH": "",  # rg ignores an empty path.
    }
    turn_args = ("--strict-mcp-config", "--disable-slash-commands")
    nonpersistent_option = "no_session_persistence"
    option_turn_args = {
        "no_chrome": ("--no-chrome",),
        "setting_sources": ("--setting-sources", "project,local"),
        "restricted": ("--restricted",),
        nonpersistent_option: ("--no-session-persistence",),
        # #981: read-only asks also drop the file-writing tools (defense in depth behind the permission mode).
        # Removed tools are never offered, so they add no denied_actions. Keep this variadic flag last.
        "no_write_tools": ("--disallowedTools", "Write", "Edit", "NotebookEdit"),
    }
    option_turn_env = {"disable_claude_mds": {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}}
    ping_option_names = frozenset({"no_chrome"})

    background_cause = BACKGROUND_CAUSE

    def quota_error_type(self, error: type[Exception]) -> str:
        return error.__name__ if error in _QUOTA_ERROR_TYPES else "Exception"

    def quota_failure_payload(self, extra: Mapping[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        reason = extra.get("reason")
        if isinstance(reason, str) and reason in _QUOTA_FAILURE_REASONS:
            payload["reason"] = reason
        if probe_failure := normalize_probe_failure(extra.get("probe_failure")):
            payload["probe_failure"] = probe_failure
        return payload

    def launch_env_for(self, env: Mapping[str, str]) -> Mapping[str, str]:
        """#832: Bash commands inherit the Git display pins, merged after the parent's GIT_CONFIG_* pairs."""
        static = {name: value for name, value in self.launch_env.items() if not name.startswith("GIT_")}
        return {**static, **git_display_env(env)}

    def brief_tools_for(self, *, writable: bool) -> str | None:
        if not writable:
            return (f"{self.brief_tools} Read-only pytest takes only -q, -v, -x, -s, -k WORD, -m WORD, -p no:NAME, "
                    "--maxfail=N, --tb=STYLE, --version, --collect-only and relative test paths.")
        return (f"{self.brief_tools} Workspace edits allowed. Move or rename tracked files with git mv and "
                "workspace-relative paths; Bash mv is denied.")

    def prepare_instruction_capture(self, base: list[str], cwd: Path, env: Mapping[str, str],
                                    options: frozenset[str], add_dirs: tuple[str, ...],
                                    *, resumed: bool, settings: Mapping[str, Any] | None = None,
                                    writable: bool = False, parent: Path | None = None) -> InstructionCapture | None:
        checked: dict[str, Any] = {} if parent is None else {"parent": parent}  # #997: else the call as before
        return prepare_capture(base, cwd, env, options, add_dirs, resumed=resumed, settings=settings, writable=writable,
                               **checked)

    def launch_settings(self, *, writable: bool, workspace: str | Path | None = None,
                        roots: tuple[str, ...] = (), read_dirs: tuple[str, ...] = ()) -> dict[str, Any] | None:
        return permission_settings(writable=writable, packages=workspace_packages(workspace),
                                   workspace=workspace, roots=roots, read_dirs=read_dirs)

    def launch_settings_need_version(self, settings: Mapping[str, Any]) -> bool:
        return bool(settings.get("hooks") or settings.get("permissions", {}).get("allow"))

    def launch_settings_error(self, settings: Mapping[str, Any], version: str | None) -> str | None:
        # Only --read-dir adds an allow rule. Its floor is above the gate's, so it is named first.
        if settings.get("permissions", {}).get("allow") and (problem := read_dir_version_error(version)):
            return SettingsRefusal(f"read_dir_refused version: {problem}", "version")
        return gate_version_error(version) if settings.get("hooks") else None

    def read_dir_note(self, folders: Sequence[Path]) -> str:
        listed = json.dumps([folder.as_posix() for folder in folders], ensure_ascii=False)
        return (f"Input directories to read and never change: {listed}. Pass these paths to Read, Grep or Glob. Claude "
                "Code has a rule that allows this and one that refuses edits there; other rules can block the reads or "
                "switch both off, so report a refused read and change nothing there, also not with a script, a test or "
                "Git.\n\n")

    def read_dir_settings_home(self, env: Mapping[str, str]) -> Path | None:
        return Path(env.get("CLAUDE_CONFIG_DIR") or user_home(env) / ".claude")

    def applicable_options(self, options: frozenset[str], *, writable: bool, task_class: str | None,
                           file_only: bool = False) -> frozenset[str]:
        options = super().applicable_options(options, writable=writable, task_class=task_class, file_only=file_only)
        # The project/local source option is exclusive to the standalone probe.
        options -= {"setting_sources"}
        if writable:
            options -= {"no_write_tools"}
        if writable or not (task_class == "vote" or (task_class == "review" and file_only)):
            return options - {"restricted"}
        return options

    def supported_profile_efforts(self, model: str) -> frozenset[str] | None:
        # The 2026-12-01 and 2026-12-22 live checks record flag acceptance on these models. The CLI does
        # not attest to the actual budget used by a turn.
        if model in {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-opus-5-5", "claude-opus-5-6",
                     "claude-fable-5-2"}:
            return frozenset({"low", "medium", "high", "xhigh", "max"})
        return None

    def requests_background_task(self, event: dict[str, Any]) -> bool:
        return requests_background_task(event)

    def exit_excerpt_source(self, res: ProcessResult) -> bytes:
        source = super().exit_excerpt_source(res)
        first, _, rest = source.lstrip().partition(b"\n")
        events = json_lines(first.decode("utf-8", "replace"))
        if events and events[0].get("type") == "system" and events[0].get("subtype") == "init":
            return rest.lstrip()
        return source

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = (), web: bool = False) -> list[str]:
        # Restricted mode already excludes user/project/local settings. The standalone settings probe explicitly
        # requests project/local sources. Other read-only turns load only the per-ask settings and managed policy.
        turn = self.model_turn_args(options - {"setting_sources"} if writable else options)
        a = ["-p", "-", "--output-format", "stream-json", "--verbose"]
        if writable:
            a += ["--setting-sources", "user"]
        elif not options & {"setting_sources", "restricted"}:
            a.append("--setting-sources=")  # Keep the empty value in the same argv entry.
        a += turn
        if vendor_session_id is not None:
            a += ["--resume", vendor_session_id]
        if model:
            a += ["--model", model]
        if effort:
            a += ["--effort", effort]
        if writable:
            a += ["--permission-mode", "acceptEdits"]
        # The Bash grant and its denies go in the per-ask settings file (`launch_settings`).
        if web:
            a += ["--allowedTools", "WebSearch", "WebFetch"]
        for directory in add_dirs:
            a += ["--add-dir", directory]
        return [*a, "--append-system-prompt", HEADLESS_NOTE]

    structured_option = STRUCTURED_OPTION

    def structured_turn(self, turn: list[str], schema_path: Path) -> list[str]:
        # `--json-schema` takes the schema itself; the help documents no file form.
        return [*turn, "--json-schema", VERDICT_SCHEMA_JSON]

    def structured_reply(self, stdout: str, text: str) -> object | None:
        results = [e for e in json_lines(stdout) if e.get("type") == "result" and cc_main_event(e)]
        return results[-1].get("structured_output") if results else None

    def parse(self, stdout: str) -> str:
        return parse_event_reply(self, stdout)

    def parse_session_id(self, stdout: str) -> str | None:
        return parse_provider_events(self, stdout).parse_session_id()

    def parse_usage(self, stdout: str) -> dict[str, int] | None:
        return parse_provider_events(self, stdout).parse_usage()


_CC_DENIAL_DETAIL_KEYS = ("command", "file_path", "notebook_path", "path", "pattern", "url")
_CC_DENIAL_PATH_KEYS = ("file_path", "notebook_path", "path")
# Only these tools' `path` is known to name a file or folder; another tool's `path` may mean anything.
_CC_FILE_TOOLS = frozenset({"Read", "Edit", "MultiEdit", "Write", "NotebookRead", "NotebookEdit", "Glob", "Grep", "LS"})
MAX_CC_DENIALS = 20
CC_DENIAL_CHARS = 120


def cc_permission_denials(stdout: str) -> list[str]:
    """`cc_result_denials` of the final result event in `stdout`."""
    results = [e for e in json_lines(stdout) if e.get("type") == "result" and cc_main_event(e)]
    return cc_result_denials(results[-1] if results else None)


def cc_result_denials(result: dict[str, Any] | None) -> list[str]:
    """`Tool: detail` strings for the tool calls cc auto-denied (`result.permission_denials`), order-preserving, de-duplicated (#303).

    Strings are raw: the caller must redact (Sanitizer.clean) BEFORE truncating to CC_DENIAL_CHARS.
    """
    out: list[str] = []
    for text, _path in _cc_denial_entries(result):
        if text not in out:
            out.append(text)
        if len(out) >= MAX_CC_DENIALS:
            break
    return out


def _cc_denial_entries(result: dict[str, Any] | None) -> Iterator[tuple[str, str | None]]:
    """Every denial as its raw `Tool: detail` text and, when the detail is a file tool's path, that path."""
    denials: Any = result.get("permission_denials") if result else None
    for item in cast("list[Any]", denials) if isinstance(denials, list) else []:
        if not isinstance(item, dict):
            continue
        entry = cast("dict[str, Any]", item)
        tool: Any = entry.get("tool_name")
        if not isinstance(tool, str) or not tool:
            continue
        tool_input: Any = entry.get("tool_input")
        detail, path = "", None
        if isinstance(tool_input, dict):
            for key in _CC_DENIAL_DETAIL_KEYS:
                value: Any = cast("dict[str, Any]", tool_input).get(key)
                if isinstance(value, str) and value:
                    detail = value
                    if key in _CC_DENIAL_PATH_KEYS and tool in _CC_FILE_TOOLS:
                        path = value
                    break
        yield (f"{tool}: {detail}" if detail else tool), path


def cc_denials_outside_roots(result: dict[str, Any] | None, listed: Callable[[str], str], workspace: str,
                             roots: Sequence[str]) -> list[str]:
    """The `denied_actions` entries (`listed` makes one from the raw text) whose path lies outside the workspace and
    every granted root (#997). It says where the path is, not why cc refused it. An entry is left out on any doubt,
    and when another denial with the same listed text is not outside."""
    if not workspace:
        return []
    try:
        known = [_folded(Path(workspace, root)) for root in (workspace, *roots)]
    except (OSError, ValueError):
        return []
    outside = {listed(text): True for text in cc_result_denials(result)}
    for text, path in _cc_denial_entries(result):
        shown = listed(text)
        if outside.get(shown):  # only listed entries reach the file system
            outside[shown] = path is not None and _lies_outside(path, known)
    return [shown for shown, is_outside in outside.items() if is_outside]


def _folded(path: Path) -> Path:
    """`path` with its links resolved, in one letter case: a path that differs only in case may be the same file."""
    return Path(str(path.resolve()).casefold())


def _lies_outside(path: str, roots: Sequence[Path]) -> bool:
    """Whether an absolute local path resolves outside every root. A relative or literal network path is doubt."""
    if path.startswith(("\\\\", "//")) or not os.path.isabs(path):
        return False
    try:
        real = _folded(Path(path))
    except (OSError, ValueError):
        return False
    return not any(real.is_relative_to(root) for root in roots)
