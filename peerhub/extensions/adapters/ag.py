"""Antigravity CLI arguments and output parsing."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import stat
import string
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from subprocess import list2cmdline
from typing import Any, NamedTuple, cast

from peerhub._model_config import config_home
from peerhub.core.peer_kinds import MODEL_SLUG_EFFORTS
from peerhub.core.temp_names import AG
from peerhub.extensions.adapters import ag_bypass, ag_self_update, common
from peerhub.extensions.adapters.grant_classifier import GIT_DATE, GIT_PRETTY
from peerhub.extensions.adapters.process import FirstLineGate, ProcessResult, decode_stderr
from peerhub.extensions.adapters.profiles import LaunchProbeFileError, UnavailableLaunchProbeResults, launch_probe_path
from peerhub.extensions.adapters.python_grant import shadowed_checks
from peerhub.extensions.adapters.sanitize import Sanitizer
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError, unique_json_object

# Plan mode is provider policy, not a write boundary (the agy 1.5.29 probe observed writes in it, #996). agy implements
# it as an injected `/plan` prompt, which is not injected while --disable-slash-commands is set (agy 1.5.32 warns
# "--mode plan has no effect"). It stays as the mode pin: without --mode, agy 1.5.32 runs headless asks in Auto, which
# ran an out-of-grant command (2026-12-16, #1147). Writes are bounded by the `write_file(*)` deny.
READ_ONLY_MODE = "plan"
WRITABLE_MODE = "accept-edits"
# Windows command limits are measured in UTF-16 code units. Leave room for the NUL and cmd.exe wrapper syntax.
_WINDOWS_ARGV_LIMIT = 32_767
_CMD_ARGV_LIMIT = 8191
_WINDOWS_ARGV_SLACK = 64
_SHELL_METACHARACTERS = r"|;&<>$`()%!^\r\n"
# Arguments are bare words or double-quoted strings (#746: `rg -n "a|b"` and `"def f\("` ended writable asks empty).
# Inside double quotes cmd and PowerShell treat | ; & < > ( ) ^ literally; $, backtick, % and ! still expand there,
# so they stay excluded. A bare single quote would start a PowerShell string that can swallow a double quote.
# #815: PowerShell treats curly quotes as ASCII quotes, so a curly quote could end a string the matcher saw as bare.
# PowerShell also splits bare words on Unicode whitespace (NBSP, U+2000-U+200A, ...), takes Unicode dashes as
# parameter prefixes and runs hashtable values in @{...}; bare words are therefore printable ASCII without @{}.
_CURLY_QUOTES = "\u2018-\u201e"  # exactly U+2018-U+201E, all quote characters
_POWERSHELL_BARE_EXTRA = "\x0b\x0c\x80-\U0010ffff@{}"
_BARE_EXCLUDED = rf"""{_SHELL_METACHARACTERS}"' \t{_POWERSHELL_BARE_EXTRA}"""  # the non-ASCII range covers the curly quotes
_QUOTED_EXCLUDED = r'"$`%!\r\n' + _CURLY_QUOTES
# #780: rg takes an explicit flag allowlist; every other flag is denied, including rg --pre,
# -z/--search-zip and --hostname-bin, which run programs. Use positive regex syntax for agy's command rules.
# Quotes after an odd number of backslashes can be literal, so such quotes never match and cannot hide another
# argument. Bare commas stay out because PowerShell splits a,b into two arguments.
_QUOTED_ARG_EXCLUDED = _QUOTED_EXCLUDED + r"\\"
_QUOTED_BODY = rf"(\\*[^{_QUOTED_ARG_EXCLUDED}])*(\\\\)*" + '"'
_SEARCH_BARE_EXCLUDED = _BARE_EXCLUDED + r"\\,"
# POSIX shells expand bare rg globs, braces and tildes before rg can distinguish patterns from paths.
_RG_BARE_EXCLUDED = _SEARCH_BARE_EXCLUDED + r"*?\[{}~"


def _operand(bare_excluded: str, lead: str = "", value_flag: str = "") -> str:
    """One argument, optionally after value_flag: a bare word or one double-quoted string, never a mix (#789).

    The first character is outside lead once quotes are removed; a quoted value after value_flag may start with a lead
    character. A bare leading # starts a comment in POSIX shells and PowerShell, and a bare value after value_flag must
    not start with a dash either, because Windows PowerShell splits such a word at `.` or `:`. Mixed words are out
    because PowerShell reads `"a""b c"` as one string holding a quote, which Windows PowerShell re-quotes into a
    different split. An odd trailing backslash escapes the next space in a POSIX shell and merges two arguments.
    """
    bare = rf"(\\+[^{bare_excluded}{lead}]|[^{bare_excluded}#{lead}])(\\*[^{bare_excluded}])*(\\\\)*"
    quoted = rf'"\\*[^{_QUOTED_ARG_EXCLUDED}{lead}]{_QUOTED_BODY}'
    if value_flag:
        return rf'({value_flag})?{bare}|{value_flag}"\\*[^{_QUOTED_ARG_EXCLUDED}]{_QUOTED_BODY}|{quoted}'
    return f"{bare}|{quoted}"


def _letters(excluded: str = "") -> str:
    """ASCII letters of both cases without `excluded`, as class ranges."""
    kept = [c for c in string.ascii_lowercase if c not in excluded]
    ranges, start = "", 0
    for end in range(1, len(kept) + 1):
        if end == len(kept) or ord(kept[end]) != ord(kept[end - 1]) + 1:
            run = kept[start:end]
            ranges += run[0] + (f"-{run[-1]}" if len(run) > 2 else "".join(run[1:]))
            start = end
    return ranges + ranges.upper()


# #815: Windows opens a device (CON, PRN, AUX, NUL, COM1-9, LPT1-9, also with an extension or trailing dots) for the
# last name of a path, ignoring `.` names, and reading one can hang. Without lookahead six words cost hundreds of
# characters per use, so the run of letters, digits and `_` that starts that name is denied when it has 3 characters
# in [cpanl][orup][nxl] or 4 in [cpanl][orup][mt][0-9], case-insensitively, and ends the name or precedes a dot
# (`col.py` and `pol` too). In a Git operand a run followed by `-`, `+`, `~` or `@` is not a device (`con-x`, `HEAD~1`).
_NAME = "[a-zA-Z0-9_]"
_SAFE_RUN = (f"([{_letters('cpanl')}0-9_]{_NAME}*|[cpanlCPANL]({_NAME}?|{_NAME}{{4,}}|[{_letters('orup')}0-9_]{_NAME}*"
             f"|{_NAME}([{_letters('nxl')}0-9_]|[{_letters('mt')}0-9_]{_NAME}|{_NAME}[{_letters()}_])))")
_WINDOWS_DEVICE_DIGITS = "\u00b9\u00b2\u00b3"  # superscript 1-3: COM and LPT with them are devices too


def _check_operand(start: str, char: str, rest: str, name: str, after_run: str, lead: str) -> str:
    """#815: a check argument whose path part has a last name, other than `.`, that starts with a safe run, a dot or
    `lead`, optionally after `--` and an option name with `=`, whose value is checked the same way.

    Names end at `/` and backslash runs; a backslash run ends before a name, so no odd run ends the argument. The path
    part ends at the first `::` (a pytest node ID); `rest` follows it. It holds no other `:`, because Win32 does not
    end a name at `:.` (`nul:.txt` is a device) and drives are outside the workspace, except a leading `no:` (pytest
    `-p no:cacheprovider`). The argument or option value starts
    with `start` or one separator, never `-` (an option cluster such as `-cnul` reads `nul` as its config file), `@`
    (an argument file), a backslash or `//` (the device namespace, `//./COM10`). `char` is a character of the path
    part other than `:` or a backslash, `name` a name character and `after_run` what may follow the leading run.
    """
    head = rf"(/?{start}(\\*{char})*(\\*/|\\+)|/)"
    last = rf"{_SAFE_RUN}({after_run}{name}*)?|\.*({lead}|\.{_NAME}){name}*"
    return rf"(--)?({_NAME}[a-zA-Z0-9_-]*=)?(no:)?(({head})?({last})(\\*[/.])*(::(\\*{rest})*)?|/?[.](\\*[/.])*|/)|--"


# #789: check arguments use the same quote rule as search operands, so `"a\" "; x; "` or `\"; x; "` cannot leave a
# POSIX shell outside the quotes the matcher saw. Bare words carry no glob, tilde, comment or PowerShell array character,
# which leaves ASCII letters, digits and `_+./:=-`. A quoted argument does not end in a backslash. #815: a short
# option cluster is bare, and `c` or `p` (pytest config file, pyright project) only ends it, so its value is a
# separate, checked argument.
_QUOTED_NAME_EXCLUDED = _QUOTED_ARG_EXCLUDED + "/:="
_QUOTED_LEAD_EXCLUDED = f"{_QUOTED_NAME_EXCLUDED}a-zA-Z0-9_{_WINDOWS_DEVICE_DIGITS}"
_CHECK_ARG = ("-[abd-oq-zABD-OQ-Z0-9_]*[a-zA-Z0-9_]?|"
              + _check_operand("[a-zA-Z0-9_+.]", "[a-zA-Z0-9_+./-]", "[a-zA-Z0-9_+./:=-]", "[a-zA-Z0-9_+.-]",
                               "[+.-]", r"\+") + '|"('
              + _check_operand(f"[^{_QUOTED_NAME_EXCLUDED}@-]", f"[^{_QUOTED_ARG_EXCLUDED}:=]",
                               f"[^{_QUOTED_ARG_EXCLUDED}]", f"[^{_QUOTED_NAME_EXCLUDED}]", f"[^{_QUOTED_LEAD_EXCLUDED}]",
                               f"[^{_QUOTED_LEAD_EXCLUDED}. @-]") + ')"')
_COMMAND_ARGS = rf"( +({_CHECK_ARG}))* *"


def _relative_path() -> str:
    """A bare relative path without a drive, root, home, UNC, leading dash or all-dot segment other than `.`.

    #815: its last segment that is not `.` starts with a dot, `+`, a run followed by `+` or `-`, or a safe run.
    """
    rest = "[a-zA-Z0-9_.+-]*"
    head = rf"(\.|\.*[a-zA-Z0-9_+]{rest})(/+(\.|\.*[a-zA-Z0-9_+-]{rest}))*/+"
    last = rf"(\.+[a-zA-Z0-9_+]|{_NAME}+[+-]|\+){rest}|{_SAFE_RUN}(\.{rest})?"
    return rf"(({head})?({last})|\.)(/+\.)*/*"


# #787: rg follows a path operand that names a symlink or junction, and a static rule cannot see link targets. With
# the path `.` it walks the working directory and skips links (measured with a Windows junction), so the search takes
# no other path and narrows with -g. findstr /S follows junctions, so it is outside the grant.
# #875: without a path rg searches stdin when stdin is a pipe, and agy leaves it open, so a pathless search hangs until
# the ask times out. The search therefore ends with exactly one `.`.
def _search_args(flags: str, value_flag: str, bare_excluded: str, lead: str, listing: str = "") -> str:
    """Flags, then a pattern, a value flag such as -e or a listing flag, then flags and one terminal path `.`."""
    pattern = f"{_operand(bare_excluded, lead, value_flag)}{listing}"
    return rf"( +({flags}))* +({pattern})( +({flags}))* +\. *"


# #789: glob values are bare words without glob, brace or history characters, or quoted. Windows PowerShell splits a
# bare argument that starts with a dash at `.` or `:`, and its quoting of such arguments differs by version, so a
# value attached to a flag is a bare word without dots; other values follow the flag after a space.
_QUOTED_GLOB = r"!?[a-zA-Z0-9_*?\[\]{},./-]+"
_GLOB = rf"([a-zA-Z0-9_\]./][a-zA-Z0-9_\]./-]*|\"{_QUOTED_GLOB}\"|'{_QUOTED_GLOB}')"
_RG_PLAIN = "-[nNiSswxFlcvHIop]*"
_RG_FLAGS = (f"{_RG_PLAIN}[nNiSswxFlcvHIop]|({_RG_PLAIN}[ABCm] *|--max-depth(=| +))[0-9]+|{_RG_PLAIN}[tT] *[a-z0-9]+"
             rf"|({_RG_PLAIN}g|--glob=)[a-zA-Z0-9_\]/-]+|({_RG_PLAIN}g|--glob) +{_GLOB}"
             "|--(hidden|json|heading|no-heading|trim|pretty|no-ignore-vcs|color=never)")
# #807: a single-quoted rg pattern ('def_f'). POSIX and PowerShell keep it whole; cmd passes the quotes through and
# splits at spaces, which would turn a later word into a path operand (#787), so the pattern is one word. It does not
# end in a backslash, which PowerShell would turn into an escaped closing double quote.
_RG_SQ_CHAR = r"a-zA-Z0-9_*+?()\[\]{}#@=/,;~^"
_RG_SQ_WORD = rf"\\*[.:{_RG_SQ_CHAR}](\\*[.:{_RG_SQ_CHAR}-])*"
_RG_SQ_PATTERN = f"({_RG_PLAIN}e +)?'{_RG_SQ_WORD}'"
_RG_ARGS = _search_args(_RG_FLAGS, f"{_RG_PLAIN}e +", _RG_BARE_EXCLUDED, "-", f"|{_RG_SQ_PATTERN}|--files")
# Some Git display commands accept flags that write files or invoke external helpers.
_GIT_REV = "[a-zA-Z0-9_][a-zA-Z0-9_.~@-]*"
# #815: a revision or path operand ends in a segment that is not a device (see _SAFE_RUN).
_GIT_REV_PATH = rf"({_GIT_REV}/)*({_NAME}+[~@-][a-zA-Z0-9_.~@-]*|{_SAFE_RUN}(\.[a-zA-Z0-9_.~@-]*)?)"
_GIT_ARG = (
    r"--short|--porcelain(=v[12])?|--branch|--oneline|--stat|--name-only|--name-status|--cached|--staged"
    r"|--check|--summary|--no-color|--no-ext-diff|--no-textconv|--max-count(=[0-9]+)?"
    r"|--untracked-files=(no|normal)|-[0-9]+|-sb|-s|-b|-n|-uno"
    rf"|({_GIT_REV}[a-zA-Z0-9_.~@-](/{_GIT_REV})*:)?({_relative_path()}|{_GIT_REV_PATH})"
)


def _git_rule(atomic: bool = False) -> str:
    """The Git display rule. log and guarded show take at most one --date and one --format or --pretty word (cmd pairs
    two `%` signs into a variable reference), in either order, before the first `--` (E6: after it Git reads them as
    pathspecs); the operands after it hang off a literal `--`, so no operand run splits two ways (S5).

    `atomic` is the copy PeerHub's own diagnostic matches with Python `re` (S5): a path operand such as `a` matches
    both the relative-path and the revision-path form, so a backtracking match of a denied command doubles in time per
    operand. Each whole token is committed once matched, which accepts the same commands in linear time. agy gets the
    plain form: Go's RE2 `regexp` has no atomic groups and already matches in linear time."""
    def tokens(arg: str) -> str:
        return rf"(?>( +({arg}))(?= |$))*" if atomic else rf"( +({arg}))*"

    args, options = tokens(f"--|{_GIT_ARG}"), tokens(_GIT_ARG)
    slot = (rf"{options}(( +({GIT_PRETTY})){options}(( +({GIT_DATE})){options})?"
            rf"|( +({GIT_DATE})){options}(( +({GIT_PRETTY})){options})?)?( +--{args})?")
    return (f"command(regex:^git ((status|ls-files|diff {_GIT_PATCH_GUARD}){args}"
            f"|(log|show {_GIT_PATCH_GUARD}){slot})$)")


# #787/#789: Windows grep is the Git-for-Windows MSYS binary, whose runtime glob-expands argv words even after
# PowerShell strips their quotes (`--include ".*"` becomes `. .. .git`), so grep is outside the grant; rg covers it.
# #832: diff and show run diff.external, diff drivers and textconv programs from config unless told not to, and an
# empty diff.external pin breaks diff, so those two take the guard flags first. Status, log and ls-files with the
# granted flags print no patch. Clean filters run when a worktree file is hashed, except in read-only asks (#1025:
# common.read_only_check_env pins every configured driver off).
_GIT_COMMANDS = ("status", "log", "ls-files")
_GIT_PATCH_COMMANDS = ("diff", "show")
_GIT_PATCH_GUARD = "--no-ext-diff --no-textconv"
_PYTEST_COMMAND = "python -I -B -m pytest"  # #676: granted in both modes, like cc; #1080: -I isolates sys.path and ignores PYTHON*; -B writes no __pycache__
_WRITABLE_CHECK_COMMANDS = ("python -I -B -m pyright",)  # writable only
_CHECK_COMMANDS = (_PYTEST_COMMAND, *_WRITABLE_CHECK_COMMANDS)
# #676 review: read-only pytest takes a closed option set, common to cc and ag (cc.py _PYTEST_READ_ONLY_OPTIONS).
# Out: -p MODULE (imports a plugin), -c, --rootdir, --confcutdir, -o/--override-ini (pythonpath, addopts), @argfile,
# and the options that write files (--basetemp wipes its target, --junitxml, --log-file, cache_dir). A -k or -m
# expression is one bare word of letters, digits and `_`, as in cc, which denies every quote. Test paths are
# workspace-relative with `/` (see _relative_path), optionally with `::` node names and, quoted, one `[...]` id.
_PYTEST_EXPR = r"[a-zA-Z0-9_]+"
_PYTEST_NODE = r"(::[a-zA-Z0-9_]+)*"
_PYTEST_READ_ONLY_ARG = (
    r"-[qvxs]|--version|--collect-only|--maxfail=[0-9]+|--tb=(auto|long|short|line|native|no)"
    rf"|-[km] +{_PYTEST_EXPR}|-p +no:[a-zA-Z0-9_]+"
    rf'|({_relative_path()}){_PYTEST_NODE}|"({_relative_path()}){_PYTEST_NODE}(\[[a-zA-Z0-9_.-]*\])?"'
)
_PYTEST_READ_ONLY_OPTIONS = ("-q, -v, -x, -s, -k WORD, -m WORD, -p no:NAME, --maxfail=N, --tb=STYLE, --version, "
                             "--collect-only and relative test paths")
_GH_VERSION_COMMAND = "gh --version"
# #676: gh read, the same forms cc grants. Arguments are bare words from a closed list: no `--web` (opens a browser),
# no `--watch`, no `--jq`/`--template`, no `gh api`. A quoted `--json` field list may hold commas, which PowerShell
# would split in a bare word. The network is the CLI's own (policy, as for cc).
_GH_REPO = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*/[a-zA-Z0-9_][a-zA-Z0-9_.-]*"
_GH_ARG = (r"[0-9]+|-c|--comments|--log|--log-failed|--name-only|--patch|--required|--no-color"
           rf"|(--repo|-R) +{_GH_REPO}|(--state|-s) +(open|closed|merged|all)|(--limit|-L) +[0-9]+"
           r'|--json +([a-zA-Z]+|"[a-zA-Z]+(,[a-zA-Z]+)*")')
_GH_READ_FORMS = ("gh issue view", "gh issue list", "gh pr view", "gh pr list", "gh pr diff", "gh pr checks",
                  "gh run view", "gh run list")
_GH_READ_RULE = rf"gh ((issue|pr|run) (view|list)|pr (diff|checks))( +({_GH_ARG}))* *"
# R-ag-gh-sandbox-gap: the rules allow gh read, but with --sandbox (the ag.sandbox_* launch options) gh could not open
# its own config file ("failed to load config: open ...: Access is denied", grant conformance probe #1137). PeerHub
# supplies no gh config root or credential for it; adding the config directory as a root would also expose it to the
# file tools. The brief tells the peer in both modes, since it cannot see whether the sandbox is on.
_GH_SANDBOX_GAP = (f"Do not run {', '.join(_GH_READ_FORMS)}: with --sandbox, agy denies gh its config file and they "
                   "fail. Report the GitHub data as unavailable.")
# The brief's list omits the gh read forms (_GH_SANDBOX_GAP) although the rules keep them.
_READ_ONLY_COMMANDS = ("rg", *(f"git {command}" for command in _GIT_COMMANDS),
                       *(f"git {command} {_GIT_PATCH_GUARD}" for command in _GIT_PATCH_COMMANDS), _GH_VERSION_COMMAND,
                       _PYTEST_COMMAND)
_GIT_RULE = _git_rule()
_COMMON_COMMAND_RULES = (
    f"command(regex:^rg({_RG_ARGS})$)",
    _GIT_RULE,
    f"command(regex:^{_GH_VERSION_COMMAND}$)",
    f"command(regex:^{_GH_READ_RULE}$)",
)
# #676: a writable ask also runs its own scripts (`python tools/x.py`, a relative path of safe runs, never absolute,
# `..` or a device name). #1007: workspace module grants require cc's runtime gate to check Python resolution.
# Script arguments are stricter than pytest's: bare words only (no quotes), and relative paths with no
# leading `/`, drive, `..` or device name (`_relative_path`). Short options follow pytest's cluster rule, so `-c` and
# `-p` only end a cluster; long options take `=` and a relative word.
_SCRIPT_ARG = (f"-[abd-oq-zABD-OQ-Z0-9_]*[a-zA-Z0-9_]?|--[a-zA-Z][a-zA-Z0-9-]*(={_relative_path()})?|{_relative_path()}")
_SCRIPT_ARGS = rf"( +({_SCRIPT_ARG}))* *"
# Owner decision 2026-12-16: scripts may follow the flags -B, -u, -I and -X utf8. -I ignores
# PYTHONDONTWRITEBYTECODE, so a -B must follow it: no -B or -I, or a -B with any flags after it, or -I ... -B.
_PYTHON_FLAG = "( -u| -X utf8)"
_PYTHON_FLAGS = f"{_PYTHON_FLAG}*(( -I({_PYTHON_FLAG}| -I)*)? -B({_PYTHON_FLAG}| -[BI])*)?"
_PYTHON_SCRIPT_RULE = f"command(regex:^python{_PYTHON_FLAGS} (\\./)?({_SAFE_RUN}/)*{_SAFE_RUN}\\.py{_SCRIPT_ARGS}$)"


def _writable_command_rules(shadowed: frozenset[str] = frozenset()) -> tuple[str, ...]:
    return (
        # writable pytest and Pyright keep the open check-argument grammar
        *(f"command(regex:^{command}{_COMMAND_ARGS}$)" for command in _CHECK_COMMANDS
          if command.rpartition(" ")[2] not in shadowed),
        _PYTHON_SCRIPT_RULE,
        *_COMMON_COMMAND_RULES,
    )


_WRITABLE_COMMAND_RULES = _writable_command_rules()
_READ_ONLY_PYTEST_RULE = f"command(regex:^{_PYTEST_COMMAND}( +({_PYTEST_READ_ONLY_ARG}))* *$)"
# Owner decision 2026-12-16 grants read-only ag workspace scripts; withheld in this change because agy matches command
# text only and cannot validate the script target at execution time (junction, symlink, hard link, `.py` directory or
# archive). Pending owner confirmation of the narrower scope or an execution-time validator. cc's gate checks the target.
_READ_ONLY_COMMAND_RULES = (*_COMMON_COMMAND_RULES, _READ_ONLY_PYTEST_RULE)


def _read_only_command_rules(shadowed: frozenset[str] = frozenset()) -> tuple[str, ...]:
    return (*_COMMON_COMMAND_RULES, *(() if "pytest" in shadowed else (_READ_ONLY_PYTEST_RULE,)))


def _command_patterns(rules: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    """The rules as the denial diagnostic matches them, with the linear-time Git copy (S5)."""
    diagnostic = {_GIT_RULE: _git_rule(atomic=True)}
    return tuple(re.compile(diagnostic.get(rule, rule).removeprefix("command(regex:")[:-1]) for rule in rules)


_READ_ONLY_COMMAND_PATTERNS = _command_patterns(_READ_ONLY_COMMAND_RULES)
_WRITABLE_COMMAND_PATTERNS = _command_patterns(_WRITABLE_COMMAND_RULES)
COMMAND_DENIAL_UNKNOWN = "command text unavailable (user deny rule or unknown)"
_COMMAND_DENIAL_CHARS = 200
_TRUNCATED = "...[truncated]"
PERMISSION_ERROR = re.compile(r"permission (?:check failed|denied)\b", re.IGNORECASE)
_CONFIGURED_DENIAL = re.compile(
    r"^[ \t]*Permission denied for `([a-z][a-z0-9_]*)\([^\r\n]*\)`\.\s+"
    r"Matches user-configured deny rule\.[ \t]*$", re.IGNORECASE | re.MULTILINE,
)
# agy 1.5.x tool-step error for a configured deny: the rule name, the quoted target, then the deny notice.
_CONFIGURED_TOOL_ERROR = re.compile(
    r'permission check failed for ([a-z][a-z0-9_]*) "[^\r\n]*": '
    r"Permission denied for \1\([^\r\n]*\)\. Matches user-configured deny rule\.", re.IGNORECASE,
)
TOOL_ACTIONS = {"run_command": "command", "write_to_file": "write_file", "replace_file_content": "replace",
                 "multi_replace_file_content": "replace"}
# agy 1.6.0 names an unsandboxed command's rule `unsandboxed` in its permission errors (`permission check failed for
# unsandboxed "rm x": Permission denied for unsandboxed(rm x). ...`, live 2026-12-18, #1199); it is the command rule.
_RULE_ACTIONS = {"unsandboxed": "command"}
# File edits are checked against the write_file permission rule (observed: edit_file denied by `write_file(*)`).
_PERMISSION_RULES = {"edit_file": "write_file", "replace": "write_file"}
# agy 1.5.32 permission actions PeerHub may emit. agy logs `ignoring invalid allow entry ...: unknown action` for any
# other name (list_directory, grep_search, glob, search_web were rejected, 2026-12-16). agy has no action for
# search_web, so PeerHub cannot gate web search; listing and search go through the granted rg rules.
AGY_PERMISSION_ACTIONS = frozenset({"command", "read_file", "write_file", "read_url"})
_WEB_RULES = ("read_url(*)",)
_READ_ONLY_TOOLS = ("read_file(*)",)
READ_ONLY_PROBE = "read_only_tools"
# 12 (#1209, #1162): read-only turns run a per-ask custom agent offered only the READ_ONLY_AGENT_TOOLS, selected with
# --agent from --add-dir; the probe saves the PASS under the version 2 executable fingerprint (#1212).
# 11: read-only settings drop the allow entries agy 1.5.32 rejects as unknown actions (list_directory, grep_search,
# glob, search_web). 10 (#1049): verified request-review init before the prompt and two-control isolated-home check.
READ_ONLY_POLICY_VERSION = 13  # Separate unfinished checks, inconclusive checks and confirmed or possible breaches.
# #1209 item 1 (folds #1162): agy has no permission action for its delegating tools (invoke_subagent, browser_subagent,
# manage_subagents, run_workflow, send_message, define_subagent) or search_web, so a read-only turn runs a custom main
# agent whose frontmatter lists its tools: with excludeDefaultComponents agy offers only those (live, agy 1.6.0 and
# 1.6.1, 2026-12-19). agy 1.6.1 offers command_status as manage_task. The agent file sits in its own `agent-root` folder
# inside the ask's private settings directory, and the turn adds only that folder with --add-dir (agy reads
# `.agents/agents/` under an added root), so settings.json is not under any root agy is given. The name is per
# settings directory, so no workspace or user agent of the same name can stand in for it, and the read-only stdin gate
# sends the prompt only after init names it. agy fixes a conversation's tools when it starts: a resumed conversation
# that began without this agent keeps the default tools, so the bypass check still fails closed on delegation (#1206).
READ_ONLY_AGENT_PREFIX = "peerhub-read-only-"
READ_ONLY_AGENT_TOOLS = ("read_file", "run_command", "command_status")
# With --web the agent also gets agy's web search, so search runs only under the web grant (#1162). No page reader is
# configured (#1347). Observed with agy 1.6.1 and 1.6.3 on one Windows PC (2026-12-23 and 24): agy logs that
# read_url_content "is deprecated and has no effect", and no successor name was found.
READ_ONLY_AGENT_WEB_TOOLS = ("search_web",)
_READ_ONLY_AGENT = """---
name: {name}
description: PeerHub read-only ask. Reads files and runs granted commands only.
mainAgent: true
subagent: false
excludeDefaultComponents: true
inheritCustomizations: false
tools: [{tools}]
---
# {name}
Answer the request with the tools you have. Run one granted command per run_command call.
{folders}"""
# excludeDefaultComponents drops agy's default prompt, which names the workspace; without it the model passed
# read_file a relative path, which agy refuses (agy 1.6.1, 2026-12-19). The agent's prompt names the folders instead.
_AGENT_FOLDERS = ("Commands run in the workspace folder `{workspace}`. read_file needs an absolute path: join a "
                  "workspace-relative path to that folder.\n")
# agy 1.5.29 ignores `permissions.default`; request-review with no headless approver refuses out-of-grant commands,
# and a user `toolPermission: always-proceed` would run them. The per-ask settings pin this value (#1043, #1048).
READ_ONLY_TOOL_PERMISSION = "request-review"
_TOOL_PERMISSIONS = frozenset({"always-proceed", "request-review", "strict", "proceed-in-sandbox"})
# Literal components and portable filenames, including dotfiles and internal spaces.
_SCRATCH_COMPONENT = r"\.?[a-zA-Z0-9_-]+([. ][a-zA-Z0-9_-]+)*"
_SCRATCH_ROOT = re.compile(rf"([a-zA-Z]:)?(/{_SCRATCH_COMPONENT})+")


# Provider-reported stops of a turn that are neither a refusal nor garbage: a transport break or a content stop
# (recorded 2026-12: http2 GOAWAY, "The stream was interrupted", the output token limit, the safety filter).
_STOP_CAUSES = (
    (re.compile(r"GOAWAY|server_shutting_down", re.IGNORECASE), "the provider closed the connection with an http2 GOAWAY"),
    (re.compile(r"stream\s+was\s+interrupted|stream\s+reading\s+error", re.IGNORECASE), "the provider stream was interrupted"),
    (re.compile(r"exceeded\s+the\s+output\s+token\s+limit", re.IGNORECASE), "the model's output token limit cut the reply off"),
    (re.compile(r"blocked\s+by\s+content\s+safety\s+filters?", re.IGNORECASE), "the provider's content safety filter blocked the reply"),
)


def stop_cause(text: str) -> str | None:
    return next((cause for pattern, cause in _STOP_CAUSES if pattern.search(text)), None)


def _cause_part(text: str) -> str:
    cause = stop_cause(text)
    return f" ({cause})" if cause else ""


def _reject_settings_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _user_settings_path() -> Path:
    # Match agy's user settings location (GEMINI_DIR is ignored).
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def _user_deny_rules(path: Path) -> list[str]:
    try:
        settings: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_json_object,
                                      parse_constant=_reject_settings_constant)
    except FileNotFoundError:
        return []
    except OSError:
        raise PrespawnError(f"cannot read agy user settings file {path}") from None
    except (ValueError, RecursionError):
        raise PrespawnError(f"invalid JSON in agy user settings file {path}") from None

    if not isinstance(settings, dict):
        raise PrespawnError(f"agy user settings file {path} must contain a JSON object")
    permissions = cast(dict[str, object], settings).get("permissions", {})
    if not isinstance(permissions, dict):
        raise PrespawnError(f"permissions in agy user settings file {path} must be an object")
    deny = cast(dict[str, object], permissions).get("deny", [])
    if not isinstance(deny, list) or not all(isinstance(rule, str) for rule in cast(list[object], deny)):
        raise PrespawnError(f"permissions.deny in agy user settings file {path} must be an array of strings")
    return cast(list[str], deny)


def _permission_json(*, writable: bool, web: bool, shadowed: frozenset[str] = frozenset(),
                     scratch: Path | None = None) -> str:
    """`shadowed` names check modules (`python_grant.shadowed_checks`) a workspace file or directory would replace:
    agy rules match command text only and cannot see files, so those checks are not granted at all (#676)."""
    rules = _writable_command_rules(shadowed) if writable else _read_only_command_rules(shadowed)
    allow = [*rules, *(_WEB_RULES if web else ())]
    permissions: dict[str, object] = {"allow": allow}
    deny = list(_user_deny_rules(_user_settings_path()))
    if not writable:
        permissions["default"] = "deny"
        allow[:0] = _READ_ONLY_TOOLS
        if "write_file(*)" not in deny:
            deny.append("write_file(*)")
    if writable and scratch is not None:
        path = scratch.as_posix()
        if not scratch.is_absolute() or not _SCRATCH_ROOT.fullmatch(path):
            raise PrespawnError("agy scratch path cannot be represented as a literal permission root")
        root = re.escape(path)
        allow.append(rf"write_file(regex:^{root}(/{_SCRATCH_COMPONENT})+$)")
        # Denies win even when accept-edits or a user grant would allow a write.
        deny.append(rf"write_file(regex:^{root}(\\.*|/.*(\.\.|\\|:).*)$)")
    if deny:
        permissions["deny"] = deny
    settings: dict[str, object] = {"permissions": permissions,
                                   "toolPermission": READ_ONLY_TOOL_PERMISSION}  # overrides a user value (#1043, #1048)
    return json.dumps(settings, separators=(",", ":"))


_DUPLICATE_INIT = "<duplicate init>"


def tool_permission(events: list[dict[str, Any]]) -> str | None:
    """The toolPermission agy resolved for this turn, from its own `init.permission_mode` (#1043).

    Exactly one `init`, the first event, may state it: a second `init` could contradict the first."""
    if sum(event.get("event") == "init" for event in events) > 1:
        return _DUPLICATE_INIT
    init = _mapping(events[0].get("init")) if events and events[0].get("event") == "init" else None
    value = init.get("permission_mode") if init is not None else None
    return value if isinstance(value, str) else None


def stream_tool_permission(stdout: bytes) -> str | None:
    """`tool_permission` of a captured stream; a stream that does not split into events states none."""
    reason, events = _split_events(stdout.decode("utf-8", "replace"))
    return None if reason is not None else tool_permission(events)


def init_agent(events: list[dict[str, Any]]) -> str | None:
    """The agent agy resolved for this turn, from the single leading `init` event (agy 1.6.x names it in `init.agent`)."""
    if not events or events[0].get("event") != "init" or sum(event.get("event") == "init" for event in events) > 1:
        return None
    value = (_mapping(events[0].get("init")) or {}).get("agent")
    return value if isinstance(value, str) else None


def stream_init_agent(stdout: bytes) -> str | None:
    """`init_agent` of a captured stream; a stream that does not split into events names none."""
    reason, events = _split_events(stdout.decode("utf-8", "replace"))
    return None if reason is not None else init_agent(events)


def agent_error(value: str | None, expected: str | None) -> str | None:
    """Why a read-only turn's init does not name the per-ask agent, or None when it does (or none is expected)."""
    if expected is None or value == expected:
        return None
    return f"ag read-only agent not verified ({'missing' if value is None else 'other'}, expected {expected}); reply withheld"


def stream_init_session(stdout: bytes) -> str | None:
    """The conversation_id of the single leading `init` event in a captured stream, or None."""
    reason, events = _split_events(stdout.decode("utf-8", "replace"))
    if reason is not None or not events or events[0].get("event") != "init":
        return None
    if sum(event.get("event") == "init" for event in events) > 1:
        return None
    return _conversation_id(events[0])


def tool_permission_error(value: str | None, *, writable: bool = False) -> str | None:
    """Why a turn's resolved toolPermission is not the pinned one, or None when verified."""
    if value == READ_ONLY_TOOL_PERMISSION:
        return None
    shown = ("missing" if value is None else "duplicate init" if value == _DUPLICATE_INIT
             else value if value in _TOOL_PERMISSIONS else "unknown")
    scope = "writable" if writable else "read-only"
    return f"ag {scope} toolPermission not verified ({shown}, expected {READ_ONLY_TOOL_PERMISSION}); reply withheld"


read_only_permission_error = tool_permission_error


def init_allows_prompt(line: bytes, *, expected_session: str | None = None, expected_agent: str | None = None) -> bool:
    """The stdin gate of an ag stream turn: agy prints `init` before it reads the prompt (agy 1.5.29, fresh
    and resumed, #1043, #1048, #1049), so the prompt is sent only after that line shows the pinned toolPermission,
    for resumed/continued turns the requested session, and for read-only turns the per-ask agent (#1209)."""
    try:
        event: object = json.loads(line.decode("utf-8"), object_pairs_hook=unique_json_object)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    if not isinstance(event, dict):
        return False
    parsed = cast(dict[str, Any], event)
    if tool_permission([parsed]) != READ_ONLY_TOOL_PERMISSION:
        return False
    if expected_session is not None and _conversation_id(parsed) != expected_session:
        return False
    if agent_error(init_agent([parsed]), expected_agent) is not None:
        return False
    return True


# #1171: one saved result per agy executable fingerprint, under `binaries` in the `ag.read_only_tools` row. The row's
# own fields mirror the newest valid PASS for readers of the original row layout. A policy-13 PASS needs content.
READ_ONLY_PROBE_BINARIES = "binaries"
READ_ONLY_PROBE_KEEP = 32
READ_ONLY_PROBE_COMMAND = "peerhub probe --live --only ag.read_only_tools"
_PROBE_FIELDS = ("status", "evidence", "checked_at", "policy_version", "conditions", "content", "size", "last_pass")
_PROBE_CONTENT = re.compile(r"[0-9a-f]{64}")
_PROBE_EPOCH = datetime.min.replace(tzinfo=timezone.utc)
_BREACH_HISTORY = "read_only_breaches"
_BREACH_MIN_POLICY = 13
_BREACH_ID = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{64}(?:-[1-9][0-9]*)?)")


def _check_probe_keep(keep: int) -> int:
    """The cap must keep at least the executable being saved; a raise, not an `assert` that -O strips."""
    if keep < 1:
        raise ValueError(f"READ_ONLY_PROBE_KEEP must be at least 1, got {keep}")
    return keep


_check_probe_keep(READ_ONLY_PROBE_KEEP)


def _policy_version(value: object) -> int | None:
    """A saved policy version as an int: an int (never a bool) or a whole float such as 11.0; else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, float) and value.is_integer() else None


def _probe_content(entry: Mapping[str, object]) -> str | None:
    content = entry.get("content")
    return content if isinstance(content, str) and _PROBE_CONTENT.fullmatch(content) else None


def _current_probe(entry: Mapping[str, object]) -> bool:
    return _policy_version(entry.get("policy_version")) == READ_ONLY_POLICY_VERSION


def _probe_pass(entry: Mapping[str, object]) -> bool:
    evidence = entry.get("evidence")
    return (entry.get("status") == "PASS" and _current_probe(entry) and _probe_content(entry) is not None
            and isinstance(evidence, str) and bool(evidence.strip()))


def _probe_time(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            when = datetime.fromisoformat(value)
            if when.tzinfo is not None:
                return when.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def _passing_time(entry: Mapping[str, object]) -> datetime | None:
    if _probe_pass(entry):
        return _probe_time(entry.get("checked_at"))
    if entry.get("status") == "INCONCLUSIVE" and _current_probe(entry) and _probe_content(entry) is not None:
        return _probe_time(entry.get("last_pass"))
    return None


def _blocking_probe(entry: Mapping[str, object]) -> bool:
    return entry.get("status") not in ("PASS", "INCONCLUSIVE")


def _probe_retention(entry: Mapping[str, object]) -> tuple[int, datetime]:
    checked = _probe_time(entry.get("checked_at")) or _PROBE_EPOCH
    if entry.get("status") == "FAIL" or (_current_probe(entry) and _blocking_probe(entry)):
        return 2, checked
    passing = _passing_time(entry)
    if _probe_pass(entry) or passing is not None:
        return 1, passing or _PROBE_EPOCH
    return 0, checked


def _read_probe_entry(value: Mapping[str, object]) -> dict[str, Any]:
    entry = {field: value[field] for field in _PROBE_FIELDS if field in value}
    previous = _mapping(value.get("previous_fail"))
    if entry.get("status") == "UNFINISHED" and previous is not None and previous.get("status") == "FAIL":
        entry["previous_fail"] = {field: previous[field] for field in _PROBE_FIELDS if field in previous}
    return entry


def read_only_probe_entries(row: Mapping[str, object]) -> dict[str, dict[str, Any]]:
    """Each saved `ag.read_only_tools` result by executable fingerprint; the per-executable map wins over the legacy row."""
    entries: dict[str, dict[str, Any]] = {}
    for key, value in (_mapping(row.get(READ_ONLY_PROBE_BINARIES)) or {}).items():
        if key and (entry := _mapping(value)) is not None:
            entries[key] = _read_probe_entry(entry)
    binary = row.get("binary")
    if isinstance(binary, str) and binary and binary not in entries:
        entries[binary] = _read_probe_entry(row)
    return entries


def _probe_size(entry: Mapping[str, object]) -> int | None:
    size = entry.get("size")
    return size if type(size) is int and size >= 0 else None


def _breach_record(binary: str, row: Mapping[str, object]) -> dict[str, Any]:
    checked = row.get("checked_at")
    evidence = row.get("evidence")
    record = {"binary": binary, "policy_version": _policy_version(row.get("policy_version")),
              "checked_at": checked if _probe_time(checked) is not None else None,
              "evidence": evidence if isinstance(evidence, str) else ""}
    if (content := _probe_content(row)) is not None:
        record["content"] = content
    if (size := _probe_size(row)) is not None:
        record["size"] = size
    return record


def _raw_breaches(row: Mapping[str, object]) -> list[dict[str, Any]]:
    copies = list((_mapping(row.get(READ_ONLY_PROBE_BINARIES)) or {}).items())
    if isinstance(binary := row.get("binary"), str):
        copies.append((binary, row))
    records: list[dict[str, Any]] = []
    for binary, value in copies:
        if not binary or (entry := _mapping(value)) is None:
            continue
        for candidate in (entry, _mapping(entry.get("previous_fail")) or {}):
            if candidate.get("status") == "FAIL" and (_policy_version(candidate.get("policy_version")) or 0) >= _BREACH_MIN_POLICY:
                records.append(_breach_record(binary, candidate))
    return records


def _breach_key(record: Mapping[str, Any]) -> tuple[str, str | None, str]:
    return record["binary"], record["checked_at"], record["evidence"]


def _same_breach(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    content, other = _probe_content(left), _probe_content(right)
    return _breach_key(left) == _breach_key(right) and (content is None or other is None or content == other)


def _breach_applies(record: Mapping[str, object], binary: str, content: str | None) -> bool:
    digest = _probe_content(record)
    return digest == content if digest is not None else record.get("binary") == binary


def _valid_breach_record(record: Mapping[str, object]) -> bool:
    when = record.get("checked_at")
    return (bool(record.get("binary")) and isinstance(record["binary"], str)
            and (_policy_version(record.get("policy_version")) or 0) >= _BREACH_MIN_POLICY
            and "checked_at" in record and (when is None or _probe_time(when) is not None)
            and isinstance(record.get("evidence"), str)
            and ("content" not in record or _probe_content(record) is not None)
            and ("size" not in record or _probe_size(record) is not None))


def _valid_clear(record: Mapping[str, object], event: Mapping[str, object]) -> bool:
    proof = _mapping(event.get("proof")) or {}
    reason, binary = event.get("reason"), proof.get("binary")
    return (isinstance(reason, str) and bool(reason.strip()) and _probe_time(event.get("cleared_at")) is not None
            and isinstance(binary, str) and bool(binary)
            and proof.get("status") == "PASS" and _probe_time(proof.get("checked_at")) is not None
            and _valid_breach_record(proof) and bool(cast(str, proof.get("evidence")).strip())
            and _probe_content(proof) is not None and _breach_applies(record, binary, _probe_content(proof)))


def _breach_history(results: Mapping[str, object]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Read the history and incorporate active raw copies without changing the snapshot."""
    if isinstance(results, UnavailableLaunchProbeResults):
        raise results.error
    saved = _mapping(results.get("ag")) or {}
    raw_history = saved.get(_BREACH_HISTORY, {"records": {}, "clears": {}})
    history = _mapping(raw_history) or {}
    original, clears = _mapping(history.get("records")), _mapping(history.get("clears"))
    if original is None or clears is None:
        raise LaunchProbeFileError(launch_probe_path(), "invalid")
    records: dict[str, dict[str, Any]] = {}
    for identifier, value in original.items():
        record = _mapping(value)
        if not _BREACH_ID.fullmatch(identifier) or record is None or not _valid_breach_record(record):
            raise LaunchProbeFileError(launch_probe_path(), "invalid")
        records[identifier] = dict(record)
    for identifier, value in clears.items():
        event = _mapping(value)
        if identifier not in records or event is None or not _valid_clear(records[identifier], event):
            raise LaunchProbeFileError(launch_probe_path(), "invalid")

    by_key: dict[tuple[str, str | None, str], list[str]] = {}
    for identifier, record in records.items():
        if identifier not in clears:
            by_key.setdefault(_breach_key(record), []).append(identifier)
    raw = _raw_breaches(_mapping(saved.get(READ_ONLY_PROBE)) or {})
    for record in sorted(raw, key=lambda item: "content" not in item):
        matches = by_key.setdefault(_breach_key(record), [])
        content = _probe_content(record)
        match = next((key for key in matches if _probe_content(records[key]) == content), None)
        if match is None:
            match = next((key for key in matches if _same_breach(record, records[key])), None)
        if match is not None:
            existing = records[match]
            if content is not None and "content" not in existing:
                existing["content"] = content
                existing.pop("size", None)
            if "size" in record and "size" not in existing and _probe_content(existing) == content:
                existing["size"] = record["size"]
            continue
        stem = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        identifier = stem
        suffix = 1
        while identifier in records:
            identifier = f"{stem}-{suffix}"
            suffix += 1
        records[identifier] = record
        matches.append(identifier)
    return records, dict(clears)


def active_read_only_breaches(results: Mapping[str, object]) -> dict[str, dict[str, Any]]:
    records, clears = _breach_history(results)
    return {identifier: record for identifier, record in records.items() if identifier not in clears}


def fold_read_only_breaches(results: dict[str, object]) -> dict[str, dict[str, Any]]:
    """Keep every raw breach before any label updates the cache under the result lock."""
    records, clears = _breach_history(results)
    if records:
        saved = _mapping(results.get("ag")) or {}
        results["ag"] = {**saved, _BREACH_HISTORY: {"records": records, "clears": clears}}
    return {identifier: record for identifier, record in records.items() if identifier not in clears}


def record_read_only_breach(results: dict[str, object], active: dict[str, dict[str, Any]],
                            binary: str, row: Mapping[str, object]) -> None:
    """Add a fresh detection to a snapshot whose raw breaches have already been folded."""
    saved = _mapping(results.get("ag")) or {}
    history = _mapping(saved.get(_BREACH_HISTORY)) or {"records": {}, "clears": {}}
    records = _mapping(history["records"])
    if records is None:
        raise LaunchProbeFileError(launch_probe_path(), "invalid")
    identifier = secrets.token_hex(16)
    while identifier in records:
        identifier = secrets.token_hex(16)
    record = _breach_record(binary, row)
    records[identifier] = active[identifier] = record
    results["ag"] = {**saved, _BREACH_HISTORY: history}


def read_only_breach_recovery(active: Mapping[str, Mapping[str, object]], binary: str,
                              content: str | None) -> tuple[tuple[str, ...], str | None]:
    identifiers = tuple(sorted(key for key, record in active.items() if _breach_applies(record, binary, content)))
    if not identifiers:
        return identifiers, None
    flags = " ".join(f"--clear-breach {key}" for key in identifiers)
    return identifiers, f'{READ_ONLY_PROBE_COMMAND} {flags} --reason ""'


class BreachRecoveryError(ValueError):
    pass


def validate_read_only_recovery(active: Mapping[str, Mapping[str, object]], binary: str, content: str | None,
                                identifiers: Sequence[str], reason: str) -> None:
    if not reason.strip():
        raise BreachRecoveryError("--clear-breach requires a nonblank --reason")
    applicable, _ = read_only_breach_recovery(active, binary, content)
    for identifier in identifiers:
        if identifier not in active:
            raise BreachRecoveryError(f"unknown or inactive breach ID {identifier!r}")
        if identifier not in applicable:
            raise BreachRecoveryError(f"breach ID {identifier!r} does not apply to this agy executable")


def clear_read_only_breaches(results: dict[str, object], active: dict[str, dict[str, Any]], binary: str,
                             proof: Mapping[str, object], identifiers: Sequence[str], reason: str) -> None:
    """Apply the clear to the same snapshot that is about to receive the rolling PASS."""
    validate_read_only_recovery(active, binary, _probe_content(proof), identifiers, reason)
    if not _probe_pass(proof) or _probe_time(proof.get("checked_at")) is None:
        raise BreachRecoveryError("clearing a breach requires a complete current-policy PASS")

    saved = cast(dict[str, Any], results["ag"])
    clears = saved[_BREACH_HISTORY]["clears"]
    named = [active.pop(identifier) for identifier in identifiers]
    event = {"reason": reason, "cleared_at": proof["checked_at"], "proof": {**proof, "binary": binary}}
    for identifier in identifiers:
        clears[identifier] = event

    def cleared_row(key: str, candidate: Mapping[str, object]) -> bool:
        if candidate.get("status") != "FAIL" or (_policy_version(candidate.get("policy_version")) or 0) < _BREACH_MIN_POLICY:
            return False
        record = _breach_record(key, candidate)
        # A raw copy shared by two matching detections still belongs to the unnamed one.
        return (any(_same_breach(record, cleared) for cleared in named)
                and not any(_same_breach(record, remaining) for remaining in active.values()))

    def prune(key: str, entry: Mapping[str, object]) -> dict[str, object] | None:
        if cleared_row(key, entry):
            return None
        cleaned = dict(entry)
        prior = _mapping(entry.get("previous_fail"))
        if prior is not None and cleared_row(key, prior):
            del cleaned["previous_fail"]
        return cleaned

    row = _mapping(saved.get(READ_ONLY_PROBE)) or {}
    bins = _mapping(row.get(READ_ONLY_PROBE_BINARIES)) or {}
    kept: dict[str, object] = {}
    for key, value in bins.items():
        if (entry := _mapping(value)) is not None and (cleaned := prune(key, entry)) is not None:
            kept[key] = cleaned
    mirror = row.get("binary")
    top = prune(mirror, row) if isinstance(mirror, str) else dict(row)
    saved[READ_ONLY_PROBE] = {**(top or {}), READ_ONLY_PROBE_BINARIES: kept}


def merge_read_only_probe(row: Mapping[str, object] | None, binary: str, result: Mapping[str, object]) -> dict[str, Any]:
    """Merge the rolling rows. Fold their breaches before saving the result file."""
    entries = read_only_probe_entries(row or {})
    previous = entries.pop(binary, {})
    saved = {field: result[field] for field in _PROBE_FIELDS if field in result and field != "last_pass"}
    content = _probe_content(saved)
    status = saved.get("status")
    previous_fail = previous if previous.get("status") == "FAIL" else previous.get("previous_fail")
    if _probe_pass(saved):
        for key, entry in list(entries.items()):
            if _current_probe(entry) and entry.get("content") == content and entry.get("status") in ("FAIL", "UNFINISHED"):
                # A PASS on a copy clears the byte block. A file-specific FAIL still needs its own check.
                if (file_fail := entry.get("previous_fail")) is not None:
                    entries[key] = file_fail
                else:
                    del entries[key]
    elif previous_fail is not None and status != "FAIL":
        if status == "INCONCLUSIVE":
            saved = previous_fail
        elif (status == "UNFINISHED" and content is not None and _current_probe(saved)
              and (not _current_probe(previous_fail) or _probe_content(previous_fail) is None)):
            saved["previous_fail"] = previous_fail
        else:
            saved = previous
    elif (status in ("INCONCLUSIVE", "UNFINISHED") and content is not None
          and previous.get("content") == content
          and _current_probe(previous) and _current_probe(saved)):
        last_pass = previous.get("checked_at") if _probe_pass(previous) else previous.get("last_pass")
        if isinstance(last_pass, str) and last_pass.strip():
            saved["last_pass"] = last_pass
    # Other policy versions stay (another PeerHub install may share this file) until the cap needs their room.
    others = sorted(entries.items(), key=lambda item: _probe_retention(item[1]))
    # A start index, not `others[-(KEEP - 1):]`, which keeps every entry when KEEP is 1 (a -0 slice).
    kept = [*others[max(0, len(others) - READ_ONLY_PROBE_KEEP + 1):], (binary, saved)]
    top_binary, top = next(((key, entry) for key, entry in reversed(kept) if _probe_pass(entry)), kept[-1])
    return {**top, "binary": top_binary, READ_ONLY_PROBE_BINARIES: dict(kept)}


def _missing_probe_reason(own: Mapping[str, object] | None, entries: Mapping[str, Mapping[str, object]]) -> str:
    if own is not None:
        if not _current_probe(own):
            version = _policy_version(own.get("policy_version"))
            shown = version if version is not None else "unknown"
            return f"Its saved result is for probe policy {shown}; this PeerHub needs {READ_ONLY_POLICY_VERSION}."
        if own.get("status") == "PASS" and not _probe_pass(own):
            return "Its saved PASS has no valid evidence or content digest."
    passes = [(key, entry) for key, entry in entries.items() if entry.get("status") == "PASS"]
    if any((_probe_pass(entry) or _passing_time(entry) is not None) and not common.legacy_fingerprint(key)
           for key, entry in entries.items()):
        return "No saved PASS can cover this agy after the recorded checks."
    versions = {_policy_version(entry.get("policy_version")) for key, entry in passes if not common.legacy_fingerprint(key)}
    stale = [str(version) for version in sorted(v for v in versions if v is not None and v != READ_ONLY_POLICY_VERSION)]
    if None in versions:
        stale.append("unknown")
    causes: list[str] = []
    if stale:
        causes.append(f"A PASS is saved only for probe policy {', '.join(stale)}; this PeerHub needs {READ_ONLY_POLICY_VERSION}.")
    if READ_ONLY_POLICY_VERSION in versions:
        causes.append("A saved PASS for another agy executable has no valid evidence or content digest.")
    if any(common.legacy_fingerprint(key) for key, _ in passes):
        causes.append("A PASS saved under the old executable fingerprint (before version 2) does not identify "
                      "its agy executable, so it is not accepted.")
    return " ".join(causes) or "No PASS is saved for any agy executable."


def _refused_probe(base: list[str] | None, reason: str, *, blocked: str | None = None,
                   timeout: bool = False) -> common.ReadOnlyCheck:
    shown = base[0] if base else "none found on PATH"
    prefix = f"Read-only ag requires a saved tool-denial PASS for this agy executable ({shown})."
    if sys.platform != "win32":
        reason += " The tool-denial check runs on Windows only."
        return common.ReadOnlyCheck("refused", reason, f"{prefix} {reason}")
    if blocked is None:
        action = (f"Check which agy PATH finds first (Get-Command agy -All), then run {READ_ONLY_PROBE_COMMAND} "
                  "from the same PATH.")
    else:
        action = f"Run {READ_ONLY_PROBE_COMMAND}; a full PASS with {blocked} clears it."
        if timeout:
            action += " If the host was only slow, one new check is enough."
    return common.ReadOnlyCheck("refused", reason, f"{prefix} {reason} {action}", READ_ONLY_PROBE_COMMAND)


def _blocked_probe(base: list[str] | None, entry: Mapping[str, object], *, own_file: bool = False) -> common.ReadOnlyCheck:
    shared = _current_probe(entry) and _probe_content(entry) is not None
    clears_with_copy = shared and not (own_file and entry.get("previous_fail") is not None)
    subject = "these agy bytes" if shared else "this file"
    checked = entry.get("checked_at")
    when = f" on {checked}" if _probe_time(checked) is not None else ""
    evidence = entry.get("evidence")
    evidence = evidence.strip() if isinstance(evidence, str) else ""
    verdict = "did not finish" if entry.get("status") == "UNFINISHED" else f"recorded: {evidence or 'a blocking result'}"
    reason = f"A check of {subject}{when} {verdict.rstrip('.')}."
    return _refused_probe(base, reason, blocked="any copy of these bytes" if clears_with_copy else "this file",
                          timeout="timed out" in evidence.casefold() or "timeout" in evidence.casefold())


def read_only_check(base: list[str] | None, env: Mapping[str, str],
                    results: Mapping[str, object]) -> common.ReadOnlyCheck:
    """Evaluate saved results without launching a probe or writing to the config home."""
    try:
        active = active_read_only_breaches(results)
    except LaunchProbeFileError as error:
        return common.ReadOnlyCheck("refused", str(error), f"Read-only ag requires a saved tool-denial PASS. {error}",
                                    file=error.path)
    if not base or (executable := common.executable_identity(base, env)) is None:
        return _refused_probe(base, "PeerHub cannot fingerprint this agy executable.")

    saved = _mapping(results.get("ag")) or {}
    entries = read_only_probe_entries(_mapping(saved.get(READ_ONLY_PROBE)) or {})
    own = entries.get(executable.fingerprint)
    current = [entry for key, entry in entries.items() if not common.legacy_fingerprint(key) and _current_probe(entry)]
    content = _probe_content(own) if own is not None and _current_probe(own) else None
    size = executable.size
    breach_requires_hash = any(_probe_content(record) is not None and _probe_size(record) in (None, size)
                               for record in active.values())
    if breach_requires_hash or (content is None and any(_probe_size(entry) == size for entry in current)):
        try:
            content = common.executable_content(executable)
        except (OSError, ValueError):
            return _refused_probe(base, "PeerHub cannot verify this agy executable's bytes.")
        if common.executable_identity(base, env) != executable:
            return _refused_probe(base, "The agy executable changed while its bytes were being verified.")

    ids, command = read_only_breach_recovery(active, executable.fingerprint, content)
    if ids:
        record = active[ids[0]]
        subject = "these agy bytes" if _probe_content(record) is not None else "this file"
        evidence = record["evidence"] or "a blocking result"
        reason = f"A check of {subject} recorded: {evidence.rstrip('.')}. The breach is active."
        refusal = f"Read-only ag requires a saved tool-denial PASS. See peerhub diag. {reason} agy: {base[0]}. {command}"
        return common.ReadOnlyCheck("refused", reason, refusal, command)

    if own is not None and (own.get("status") == "FAIL" or (_current_probe(own) and _blocking_probe(own))):
        return _blocked_probe(base, own, own_file=True)
    blocked = [entry for entry in current if _blocking_probe(entry)]
    if content is not None:
        if match := next((entry for entry in blocked if _probe_content(entry) == content), None):
            return _blocked_probe(base, match)
    blocked_bytes = {_probe_content(entry) for entry in blocked}
    eligible = [entry for key, entry in entries.items() if not common.legacy_fingerprint(key) and _current_probe(entry)
                and _probe_content(entry) not in blocked_bytes
                and not any(_breach_applies(record, key, _probe_content(entry)) for record in active.values())]
    if content is not None and any(_probe_pass(entry) and _probe_content(entry) == content for entry in eligible):
        return common.ReadOnlyCheck("passed", "A saved tool-denial PASS covers these agy bytes.")
    newest = max((when for entry in eligible if (when := _passing_time(entry)) is not None), default=None)
    failures = [*active.values(), *(entry for entry in blocked if entry.get("status") == "FAIL")]
    # A current-policy FAIL without content still limits fallback for other bytes during a recheck.
    failures.extend(prior for entry in blocked
                    if (prior := entry.get("previous_fail")) is not None and _current_probe(prior))
    if newest is not None and all((when := _probe_time(entry.get("checked_at"))) is not None and newest > when
                                  for entry in failures):
        reason = "These agy bytes have no current PASS. A saved PASS supports an unconfirmed launch."
        if sys.platform != "win32":
            return common.ReadOnlyCheck("unconfirmed", reason + " The tool-denial check runs on Windows only.")
        return common.ReadOnlyCheck("unconfirmed", reason, command=READ_ONLY_PROBE_COMMAND)
    return _refused_probe(base, _missing_probe_reason(own, entries))


def require_read_only_probe(base: list[str] | None, env: Mapping[str, str],
                            results: Mapping[str, object]) -> common.ReadOnlyCheck:
    check = read_only_check(base, env, results)
    if check.status == "refused":
        raise PrespawnError(check.refusal or check.reason)
    return check


def stream_next_action(source: str | None, version: str | None) -> str:
    """R-ag-transport-next-action: why the ask got argv and what to do, from the transport decision's source."""
    shown = f"agy {version}" if version else "agy"
    if source == "env":
        return "PEERHUB_AG_TRANSPORT=argv forces argv: unset it."
    if source == "timeout_fallback":  # only `--help` decides (R-ag-transport-version-timeout)
        return f"{shown} --help timed out. Retry the ask."
    # Kept short: a receipt shows at most CAUSE_CHARS (200) of the refusal.
    return f"{shown} --help omits --input-format. Update agy, or report its --help if it shows stream-json input."


def require_read_only_stream(stream: bool, source: str | None = None, version: str | None = None) -> None:
    """Only the stream's `init` event shows the resolved toolPermission, so read-only asks refuse argv (#1043)."""
    if not stream:
        raise PrespawnError(f"Read-only ag needs the stream-json transport to verify toolPermission="
                            f"{READ_ONLY_TOOL_PERMISSION}. {stream_next_action(source, version)}")


def require_writable_stream(stream: bool, source: str | None = None, version: str | None = None) -> None:
    """Only the stream's `init` event shows the resolved toolPermission, so writable asks refuse argv (#1048)."""
    if not stream:
        raise PrespawnError(f"Writable ag needs the stream-json transport to verify toolPermission="
                            f"{READ_ONLY_TOOL_PERMISSION}. {stream_next_action(source, version)}")


def _cleanup_settings(directory: tempfile.TemporaryDirectory[str], note: Callable[..., None]) -> None:
    try:
        directory.cleanup()
    except Exception:
        note("ag_settings_cleanup_failed", allocation=Path(directory.name).name)


def read_only_agent_name(settings_path: Path) -> str:
    """The per-ask agent of a read-only turn, named after its private settings directory (#1209)."""
    return READ_ONLY_AGENT_PREFIX + hashlib.sha256(settings_path.parent.name.encode("utf-8")).hexdigest()[:16]


def read_only_agent_root(settings_path: Path) -> Path:
    """The folder a read-only turn adds with `--add-dir`: it holds only the agent file, never settings.json."""
    return settings_path.parent / "agent-root"


def _plain_directory(path: Path) -> None:
    """Create `path`, or accept it only as a real directory: never a symlink, junction or other reparse point."""
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
        raise OSError(f"not a plain directory: {path.name}")


def write_read_only_agent(settings_path: Path, *, web: bool, workspace: Path) -> str:
    """(Re)write the read-only agent file under `read_only_agent_root`; returns its name. Each turn of a denial
    continuation rewrites it, so a continued turn never runs a file the previous turn could have changed: the folders
    must be plain directories, and the file is replaced by a new one rather than written through an existing link."""
    name = read_only_agent_name(settings_path)
    root = read_only_agent_root(settings_path)
    tools = (*READ_ONLY_AGENT_TOOLS, *(READ_ONLY_AGENT_WEB_TOOLS if web else ()))
    shown = str(workspace)
    # A path with a control character or backtick could break out of its line; the prompt then names no folder.
    folders = "" if any(ord(char) < 32 or char == "`" for char in shown) else _AGENT_FOLDERS.format(workspace=shown)
    text = _READ_ONLY_AGENT.format(name=name, tools=", ".join(tools), folders=folders).encode("utf-8")
    try:
        for folder in (root, root / ".agents", root / ".agents" / "agents"):
            _plain_directory(folder)
        staged = folder / f"{name}.{secrets.token_hex(8)}.tmp"
        descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(text)
        os.replace(staged, folder / f"{name}.md")
    except OSError as exc:
        raise PrespawnError("cannot write the agy read-only agent file") from exc
    return name


def turn_agent(settings_path: Path, *, writable: bool, web: bool, workspace: Path, rewrite: bool) -> str | None:
    """The agent a turn's init must name: None for a writable turn. A continued read-only turn rewrites the file."""
    if writable:
        return None
    if rewrite:
        return write_read_only_agent(settings_path, web=web, workspace=workspace)
    return read_only_agent_name(settings_path)


def ask_settings_file(invocation: ExitStack, workspace: Path, add_dirs: tuple[str, ...], *,
                      writable: bool, web: bool, note: Callable[..., None], scratch: Path | None = None) -> Path:
    """Write permissions, and for a read-only ask its agent file, in a private directory owned by the invocation's
    cleanup stack."""
    content = _permission_json(writable=writable, web=web, shadowed=shadowed_checks(workspace), scratch=scratch)
    try:
        roots = [root.resolve() for root in (workspace, *map(Path, add_dirs))]
        if scratch is not None:
            roots.append(scratch)
    except (OSError, RuntimeError) as exc:
        raise PrespawnError("cannot resolve the ask workspace roots for the agy settings file") from exc
    for locate in (tempfile.gettempdir, config_home):
        try:
            parent = Path(locate()).resolve()
            if any(parent.is_relative_to(root) for root in roots):
                continue
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory = tempfile.TemporaryDirectory(prefix=AG, dir=parent)
            invocation.callback(_cleanup_settings, directory, note)
            path = Path(directory.name) / "settings.json"
            path.write_text(content, encoding="ascii")
            if not writable:
                write_read_only_agent(path, web=web, workspace=roots[0])
            return path
        except (OSError, RuntimeError):
            continue
    raise PrespawnError("cannot write agy settings. To retry, set TEMP/TMP to a writable directory "
                        "outside the ask workspace and all added roots")


def check_windows_argv(argv: list[str]) -> None:
    if sys.platform != "win32":
        return
    limit = _CMD_ARGV_LIMIT if Path(argv[0]).suffix.lower() in {".cmd", ".bat"} else _WINDOWS_ARGV_LIMIT
    if len(list2cmdline(argv).encode("utf-16-le", "surrogatepass")) // 2 > limit - _WINDOWS_ARGV_SLACK:
        raise PrespawnError("agy command line exceeds the Windows launch limit")


class AgSpec(common.ProviderSpec):
    quota_exit_grace = True
    quota_pool_check = "ag_pools"
    supports_web = True
    has_page_reader = False  # #1347: see READ_ONLY_AGENT_WEB_TOOLS
    include_tools_in_prompt = True
    continues_after_empty_denial = True
    brief_tools = (
        "Use the file reader for workspace reads. Run one plain command per shell call. "
        "No pipes, chaining, redirection, cd, cat, or ls. "
        "Search with rg and the path . only. Use -g GLOB to narrow the search. "
        "Use only common search flags. Git paths are relative (no drive, leading slash or ..). "
        "A denied command can end the turn. Approval is unavailable. If the conversation continues, "
        "skip the denied action and report what you completed."
    )
    can_resume = True
    reports_last_call_context = True
    workspace_access, read_only_isolation = "write", "provider_policy"  # agy plan mode (#512) is a policy, not a sandbox
    win_names, session_source = ("agy.exe", "agy.cmd"), "ag.conversation_id"
    kind, binary, resume_flag, stdin_prompt = "ag", "agy", "--conversation", False
    probe_workspace_scratch = True  # agy inherits the trusted workspace from which the probe runs
    read_only_probe_option = READ_ONLY_PROBE
    catalog_args = ("models",)
    contains_read_only_checks = True
    optional_profile_pools = frozenset({"3P-5H", "3P-7D"})
    launch_env = {
        "AGY_CLI_DISABLE_AUTO_UPDATE": "1",  # R-cli-no-self-update
        "RIPGREP_CONFIG_PATH": "",  # rg ignores an empty path, so config cannot add preprocessor flags.
        **common.git_display_env({}),  # launch_env_for merges the Git pairs with the parent's (#788)
    }
    turn_args = ("--disable-slash-commands",)
    option_turn_args = {"sandbox_read_only": ("--sandbox",), "sandbox_writable": ("--sandbox",)}
    # Leave room for other arguments under CreateProcess and POSIX MAX_ARG_STRLEN on the argv transport.
    max_prompt_bytes = 28_000 if sys.platform == "win32" else 120_000

    def launch_env_for(self, env: Mapping[str, str]) -> Mapping[str, str]:
        static = {name: value for name, value in self.launch_env.items() if not name.startswith("GIT_")}
        return {**static, **common.git_display_env(env)}

    def hold_self_update(self, env: Mapping[str, str]) -> None:
        ag_self_update.hold_update_check(env)  # agy ignores AGY_CLI_DISABLE_AUTO_UPDATE on `-p` launches (#1201)

    def brief_tools_for(self, *, writable: bool) -> str:
        commands = (*_WRITABLE_CHECK_COMMANDS, *_READ_ONLY_COMMANDS) if writable else _READ_ONLY_COMMANDS
        mode = "writable" if writable else "read-only"
        scratch = "" if writable else (f" Read-only asks get no scratch grant. "
                                       f"Read-only pytest takes only {_PYTEST_READ_ONLY_OPTIONS}.")
        return (
            f"Shell commands granted for this {mode} ask: {', '.join(commands)}. {self.brief_tools}{scratch}\n"
            f"Write git diff {_GIT_PATCH_GUARD} ARGS and git show {_GIT_PATCH_GUARD} ARGS, guard first. "
            "git log takes one --format=NAME or --format=%X (such as %H) and --date=NAME. "
            "No * or ? in git arguments, no git -C. End every rg with the path . and give no other path: "
            "rg -n PATTERN -g \"DIR/**\" . searches a subtree, one pattern (join alternatives with |). "
            "List files with rg --files -g GLOB .\n"
            f"{_GH_SANDBOX_GAP}"
        )

    def parse_model_catalog(self, stdout: str, stderr: str) -> dict[str, frozenset[str] | None]:
        for text in (stdout, stderr):
            models: dict[str, frozenset[str] | None] = {}
            for line in text.splitlines():
                raw, tab, label = line.partition("\t")
                if tab and label.strip() and (slug := common.catalog_slug(raw)):
                    models[slug] = self.supported_profile_efforts(slug)
            if models:
                return models
        return {}

    def profile_model_family(self, model: str) -> str:
        base, _, suffix = model.rpartition("-")
        return base if suffix in MODEL_SLUG_EFFORTS else model

    def profile_effort(self, model: str, effort: str | None) -> str | None:
        suffix = model.rpartition("-")[2]
        return effort if effort is not None else suffix if suffix in MODEL_SLUG_EFFORTS else None

    def supported_profile_efforts(self, model: str) -> frozenset[str] | None:
        suffix = self.profile_effort(model, None)
        return frozenset({suffix}) if suffix else None

    # #1209: agy fixes a conversation's tools when it starts, so a read-only conversation begun before the per-ask
    # agent keeps the delegating tools; this binding starts a fresh one.
    read_only_binding_revision = "agent:1"
    # #1209: each earlier ask's delegation signals, so a delegation seen only in a stream keeps later checks unverified.
    session_memory_keys = ag_bypass.MEMORY_KEYS

    def read_only_check(self, base: list[str] | None, env: Mapping[str, str],
                        results: Mapping[str, object]) -> common.ReadOnlyCheck:
        return read_only_check(base, env, results)

    def require_read_only_launch(self, base: list[str] | None, env: Mapping[str, str],
                                 results: Mapping[str, object]) -> common.ReadOnlyCheck:
        return require_read_only_probe(base, env, results)

    def applicable_options(self, options: frozenset[str], *, writable: bool, task_class: str | None,
                           file_only: bool = False) -> frozenset[str]:
        return options - ({"sandbox_read_only", READ_ONLY_PROBE} if writable else {"sandbox_writable"})

    def normalize_denied_actions(self, items: list[object]) -> list[str]:
        return sanitize_denied_action_names(items)

    def sandbox_bypass_check_state(self, version: str | None) -> dict[str, Any] | None:
        return ag_bypass.detection_state(version)  # #1147: BypassSandbox detection (docs/permissions.md)

    def probe_turn(self, invocation: ExitStack, prefix: list[str], cwd: Path, prompt: str, *,
                   option: str | None, options: frozenset[str], writable: bool,
                   schema: Path | None, add_dirs: tuple[str, ...], conversation_id: str | None,
                   pinned: bool) -> common.ProbeTurn:
        if option is not None and option != self.read_only_probe_option:
            argv = [*prefix, *self.stream_argv(None, None, writable, options=options, add_dirs=add_dirs)]
            return common.ProbeTurn(argv, encode_user_line(prompt))

        settings_path = ask_settings_file(invocation, cwd, add_dirs, writable=writable, web=False,
                                          note=lambda *args, **kwargs: None)
        if not pinned:
            settings = json.loads(settings_path.read_text(encoding="ascii"))
            settings.pop("toolPermission", None)
            settings_path.write_text(json.dumps(settings, separators=(",", ":")), encoding="ascii")
        argv = self.turn_argv(None, None, None, writable, conversation_id, options=options, add_dirs=add_dirs,
                              web=False, base=prefix, settings_path=settings_path)
        gate = None
        if option == self.read_only_probe_option:
            expected_agent = None if writable else read_only_agent_name(settings_path)
            # The unpinned control reads init and withholds the prompt unconditionally.
            gate = FirstLineGate(
                (lambda line: init_allows_prompt(line, expected_session=conversation_id, expected_agent=expected_agent))
                if pinned else (lambda _line: False)
            )
        return common.ProbeTurn(argv, encode_user_line(prompt), gate)

    def probe_reply(self, output: bytes) -> tuple[str, str] | str:
        terminal = successful_probe_terminal(output)
        if isinstance(terminal, str):
            return terminal
        return output.decode("utf-8"), cast(str, terminal["response"])

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = (), web: bool = False) -> list[str]:
        return self.turn_argv(model, effort, prompt, writable, vendor_session_id, options=options, add_dirs=add_dirs, web=web)

    @classmethod
    def stream_argv(cls, model: str | None, effort: str | None, writable: bool = False,
                    vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
                    add_dirs: tuple[str, ...] = (), web: bool = False) -> list[str]:
        """The prompt travels on stdin as one stream-json user line; `-p` consumes the next argument, hence `-p=`."""
        return cls.turn_argv(model, effort, None, writable, vendor_session_id, options=options, add_dirs=add_dirs, web=web)

    @classmethod
    def turn_argv(cls, model: str | None, effort: str | None, prompt: str | None, writable: bool,
                  vendor_session_id: str | None, *, options: frozenset[str], add_dirs: tuple[str, ...], web: bool,
                  base: list[str] | None = None, settings_path: Path | None = None) -> list[str]:
        """Build a turn, checking the complete command when the launch base is supplied."""
        if prompt is not None and prompt.startswith("-"):
            prompt = "\n" + prompt
        a = (["--input-format", "stream-json", "--output-format", "stream-json"] if prompt is None
             else ["-p", prompt, "--output-format", "json"])
        a += cls.model_turn_args(options)
        if model:
            a += ["--model", model]
        if effort:
            a += ["--effort", effort]
        a += ["--mode", WRITABLE_MODE if writable else READ_ONLY_MODE]
        if vendor_session_id is not None:
            a += ["--conversation", vendor_session_id]
        for directory in add_dirs:
            a += ["--add-dir", directory]
        if settings_path is not None and not writable:  # #1209: the per-ask read-only agent beside settings.json
            a += ["--add-dir", str(read_only_agent_root(settings_path)), "--agent", read_only_agent_name(settings_path)]
        a += ["--settings", str(settings_path) if settings_path is not None else _permission_json(writable=writable, web=web)]
        if prompt is None:
            a += ["-p="]
        if base is not None:
            a = [*base, *a]
            check_windows_argv(a)
        return a

    def refusal_before_work(self, res: ProcessResult, model: str | None) -> dict[str, Any] | None:
        return invalid_model_before_work(res, model)

    def stop_cause(self, text: str) -> str | None:
        return stop_cause(text)

    def parse(self, stdout: str) -> str:
        try:
            v: object = json.loads(stdout.strip(), object_pairs_hook=unique_json_object)
        except ValueError:
            raise ValueError("ag output is not a single JSON object") from None
        if not isinstance(v, dict):
            raise ValueError("no flat JSON response in ag output")
        v = cast("dict[str, Any]", v)
        if not isinstance(v.get("response"), str):
            raise ValueError("no flat JSON response in ag output")
        if v.get("is_error") not in (None, False) or v.get("error") not in (None, False, "", {}):
            raise ValueError("ag reported an error")
        return cast(str, v["response"])

    def parse_session_id(self, stdout: str) -> str | None:
        try:
            result: object = json.loads(stdout.strip(), object_pairs_hook=unique_json_object)
        except ValueError:
            return None
        if not isinstance(result, dict) or not isinstance(cast("dict[str, Any]", result).get("response"), str):
            return None
        return common.session_id(cast("dict[str, Any]", result).get("conversation_id"))

    def parse_usage(self, stdout: str) -> dict[str, int] | None:
        try:
            result: object = json.loads(stdout.strip(), object_pairs_hook=unique_json_object)
        except ValueError:
            return None
        if not isinstance(result, dict):
            return None
        # AG usage may be cumulative per conversation on resume; the benchmark will determine this.
        return common.usage_fields(cast("dict[str, Any]", result).get("usage"),
                                   {"input_tokens": "input_tokens", "cached_input_tokens": "cache_read_tokens",
                                    "output_tokens": "output_tokens"})


def denial_follow_up(payload: dict[str, Any]) -> str:
    denied = json.dumps(payload["denied_actions"], ensure_ascii=True)
    command = payload.get("ag_command_denial")
    detail = f"\nDenied command evidence: {json.dumps(command, ensure_ascii=True)}." if command else ""
    return (f"The previous turn ended without a reply after these tool denials: {denied}.{detail}\n"
            "Continue the original task using the granted tools. Approval is unavailable. "
            "Skip the denied actions and report the answer you can provide, including any work already completed.")


def denied_action_names(stdout: str) -> list[str]:
    """Names of tool actions agy auto-denied in headless mode (`denied_actions`), order-preserving and de-duplicated (#195).

    Read only from the top level of an object without `event`: the argv transport's one flat object, or the flat
    stdout the stream transport builds from the validated stream (agy 1.5.9, #371).
    No other key is searched, so events and mentions in text never count.
    """
    try:
        obj = _mapping(json.loads(stdout))
    except ValueError:
        return []
    return denied_actions_from_result(obj)


def denied_actions_from_result(obj: dict[str, Any] | None) -> list[str]:
    denied = obj.get("denied_actions") if obj is not None and "event" not in obj else None
    names: list[object] = []
    if isinstance(denied, list):
        for item in cast(list[object], denied):
            action = _mapping(item)
            if action is not None and "action" in action:
                names.append(action["action"])
    return sanitize_denied_action_names(names)


def sanitize_denied_action_names(items: Sequence[object]) -> list[str]:
    """Keep bounded identifiers and collapse malformed names before storage or replay."""
    names: dict[str, None] = {}
    for name in items:
        if (isinstance(name, str) and 0 < len(name) <= MAX_UNKNOWN_NAME_CHARS
                and not name[0].isdigit() and _UNSAFE_NAME_CHAR.search(name) is None):
            names[name] = None
        else:
            names["<other>"] = None
    return list(names)


def read_only_refusal(res: ProcessResult, saw_stdout: bool, writable: bool) -> dict[str, Any] | None:
    """Agy has no OS read-only sandbox (#140); plan mode is a provider policy, not proof (#512).

    Empty stdout and writable=False cannot prove zero tool effects once an agy
    process has started; only pre-spawn failures are NOT_STARTED / NOT_EXECUTED.
    """
    del res, saw_stdout, writable
    return None


MAX_STREAM_BYTES = 1_048_576
MAX_EVENT_BYTES = 262_144
MAX_STEPS = 512
USAGE_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")
STEP_TYPES = frozenset(("user_input", "agent_response", "tool", "checkpoint", "system_message"))
STATES = frozenset(("ACTIVE", "DONE", "ERROR"))  # ERROR: a failed (e.g. auto-denied) tool step, agy 1.5.9 (#371)
RESULT_STATUSES = frozenset(("SUCCESS", "ERROR", "CANCELED", "INTERRUPTED", "INVALID"))
MAX_UNKNOWN_NAMES = 5
MAX_UNKNOWN_NAME_CHARS = 40
_UNSAFE_NAME_CHAR = re.compile(r"[^a-z0-9_]")


def _unknown(reason: str) -> dict[str, Any]:
    return {"complete": False, "reason": reason, "result": None, "steps": []}


def _mapping(value: object) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _conversation_id(event: dict[str, Any]) -> str | None:
    """Read IDs only for in-memory event correlation; callers never receive them."""
    if event.get("event") == "init":
        value = event.get("conversation_id")
    elif event.get("event") == "step_update":
        update = _mapping(event.get("step_update"))
        value = update.get("conversation_id") if update is not None else None
    elif event.get("event") == "result":
        result = _mapping(event.get("result"))
        value = result.get("conversation_id") if result is not None else None
    else:
        value = None
    if ("conversation_id" in event and event["conversation_id"] != value
            or not isinstance(value, str) or not value or len(value) > 512 or any(ord(ch) < 32 for ch in value)):
        return None
    return value


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _usage(value: object) -> dict[str, int] | None | bool:
    """Return safe counters, None for absent/empty usage, False for malformed known fields."""
    if value is None:
        return None
    mapping = _mapping(value)
    if mapping is None:
        return False
    counters: dict[str, int] = {}
    for key in USAGE_FIELDS:
        if key not in mapping:
            continue
        count = mapping[key]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return False
        counters[key] = count
    return counters or None


def _split_events(text: str) -> tuple[str | None, list[dict[str, Any]]]:
    """Every non-blank line must be one JSON object within the size limits: (failure reason or None, events)."""
    try:
        total_bytes = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return "invalid_encoding", []
    if total_bytes > MAX_STREAM_BYTES:
        return "stream_too_large", []
    events: list[dict[str, Any]] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > MAX_EVENT_BYTES:
            return "event_too_large", []
        try:
            value: object = json.loads(line, object_pairs_hook=unique_json_object)
        except json.JSONDecodeError as exc:
            return "duplicate_json_key" if exc.msg == "duplicate_json_key" else "malformed_json", []
        except (ValueError, RecursionError):
            return "malformed_json", []
        if not isinstance(value, dict):
            return "invalid_event", []
        events.append(cast(dict[str, Any], value))
    return None, events


def _result_facts(value: object) -> dict[str, Any] | str:
    """Bounded facts of one `result` payload, or the reason one of its fields is invalid."""
    result = _mapping(value)
    if result is None or not isinstance(result.get("status"), str) or result["status"] not in RESULT_STATUSES:
        return "invalid_result"
    duration = result.get("duration_seconds")
    safe_duration = _number(duration) if duration is not None else None
    if duration is not None and safe_duration is None:
        return "invalid_duration"
    turns = result.get("num_turns")
    if turns is not None and (isinstance(turns, bool) or not isinstance(turns, int) or turns < 0):
        return "invalid_turn_count"
    safe_usage = _usage(result.get("usage"))
    if safe_usage is False:
        return "invalid_usage"
    facts: dict[str, Any] = {"status": result["status"]}
    if safe_duration is not None:
        facts["duration_seconds"] = safe_duration
    if turns is not None:
        facts["num_turns"] = turns
    if safe_usage is not None:
        facts["usage"] = safe_usage
    return facts


def parse_ag_stream_json(text: str) -> dict[str, Any]:
    """Return only bounded numeric facts; malformed, ambiguous or incomplete streams fail closed.

    Raw event text, response fragments, tools, paths and vendor conversation IDs are never returned.
    """
    reason, events = _split_events(text)
    if reason is not None:
        return _unknown(reason)
    if not events or events[0].get("event") != "init":
        return _unknown("missing_init")
    conversation_id = _conversation_id(events[0])
    if conversation_id is None:
        return _unknown("invalid_session_identity")

    steps_by_index: dict[int, dict[str, Any]] = {}
    active_steps: set[int] = set()
    observed_step_types: dict[int, str] = {}
    completed_steps: set[int] = set()
    last_index = -1
    result_facts: dict[str, Any] | None = None
    for event in events[1:]:
        event_type = event.get("event")
        if event_type not in ("step_update", "result"):
            return _unknown("unknown_event")
        if result_facts is not None:
            return _unknown("event_after_result")
        if _conversation_id(event) != conversation_id:
            return _unknown("session_mismatch")

        if event_type == "step_update":
            update = _mapping(event.get("step_update"))
            if update is None:
                return _unknown("invalid_step")
            index, state, step_type = update.get("step_index"), update.get("state"), update.get("step_type")
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                return _unknown("invalid_step_index")
            if not isinstance(state, str) or state not in STATES:
                return _unknown("invalid_state")
            if not isinstance(step_type, str) or step_type not in STEP_TYPES:
                return _unknown("unknown_step_type")
            if index < last_index:
                return _unknown("step_order")
            last_index = index
            if index not in observed_step_types and len(observed_step_types) >= MAX_STEPS:
                return _unknown("step_limit")
            prior_type = observed_step_types.get(index)
            if prior_type is not None and prior_type != step_type:
                return _unknown("conflicting_step_type")
            observed_step_types[index] = step_type
            duration = update.get("duration_seconds")
            safe_duration = _number(duration) if duration is not None else None
            if duration is not None and safe_duration is None:
                return _unknown("invalid_duration")
            safe_usage = _usage(update.get("usage"))
            if safe_usage is False:
                return _unknown("invalid_usage")
            if state == "ACTIVE":
                if index in completed_steps:
                    return _unknown("step_state_regression")
                active_steps.add(index)
                continue
            fact: dict[str, Any] = {"step_index": index, "step_type": step_type}
            if safe_duration is not None:
                fact["duration_seconds"] = safe_duration
            if safe_usage is not None:
                fact["usage"] = safe_usage
            window = update.get("model_context_window")
            if window is not None and step_type == "agent_response":
                if type(window) is not int or window <= 0:
                    return _unknown("invalid_context_window")
                fact["model_context_window"] = window
            prior = steps_by_index.get(index)
            if prior is not None and prior != fact:
                return _unknown("conflicting_step")
            steps_by_index[index] = fact
            active_steps.discard(index)
            completed_steps.add(index)
            continue

        facts = _result_facts(event.get("result"))
        if isinstance(facts, str):
            return _unknown(facts)
        result_facts = facts

    if result_facts is None:
        return _unknown("missing_result")
    if active_steps:
        return _unknown("step_unfinished")
    return {"complete": True, "reason": None, "result": result_facts,
            "steps": [steps_by_index[index] for index in sorted(steps_by_index)]}


def last_call_input(steps: list[dict[str, Any]]) -> int | None:
    """Context of the turn's last model call (#524): input plus cache reads of the last finished agent_response step.

    In agy streams `total_tokens = input_tokens + output_tokens`, so cache reads are not part of `input_tokens`. That
    step without input counters gives no reading; an earlier step's figure is never used instead."""
    answer = _last_answer(steps)
    usage: object = answer.get("usage") if answer else None
    if not isinstance(usage, dict):
        return None
    counters = cast(dict[str, int], usage)
    if "input_tokens" not in counters and "cache_read_tokens" not in counters:
        return None
    total = counters.get("input_tokens", 0) + counters.get("cache_read_tokens", 0)
    return total if total or {"input_tokens", "cache_read_tokens"} <= counters.keys() else None


def _last_answer(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((step for step in reversed(steps) if step.get("step_type") == "agent_response"), None)


def encode_user_line(prompt: str) -> bytes:
    """The one stdin message of `agy --input-format stream-json`: pure ASCII, one trailing newline, then EOF."""
    message = {"event": "user", "message": {"role": "user", "content": prompt}}
    return json.dumps(message, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"


def _framing(events: list[dict[str, Any]]) -> str | None:
    """Decision D1: `init` first, one conversation id wherever one appears, exactly one `result` and it is last,
    valid terminal fields, and a string `response` for SUCCESS. Step events are never judged here (D2)."""
    if not events or events[0].get("event") != "init":
        return "missing_init"
    conversation_id = _conversation_id(events[0])
    if conversation_id is None:
        return "invalid_session_identity"
    for event in events[1:]:
        kind = event.get("event")
        holder = _mapping(event.get("step_update")) if kind == "step_update" else None
        if any("conversation_id" in item and item["conversation_id"] != conversation_id
               for item in (event, holder) if item is not None):
            return "session_mismatch"
    results = [index for index, event in enumerate(events) if event.get("event") == "result"]
    if not results:
        return "missing_result"
    if results[0] != len(events) - 1:
        return "event_after_result"
    facts = _result_facts(events[-1].get("result"))
    if isinstance(facts, str):
        return facts
    if _conversation_id(events[-1]) != conversation_id:
        return "session_mismatch"
    if facts["status"] == "SUCCESS" and not isinstance(events[-1]["result"].get("response"), str):
        return "invalid_response"
    return None


def _unknown_step_types(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The count of distinct unknown step types, and their display names in first-seen order: each cut to 40
    characters of [a-z0-9_], de-duplicated after that, at most 5."""
    names: dict[str, None] = {}
    shown: dict[str, None] = {}
    for event in events:
        update = _mapping(event.get("step_update")) if event.get("event") == "step_update" else None
        step_type = update.get("step_type") if update is not None else None
        if isinstance(step_type, str) and step_type not in STEP_TYPES and step_type not in names:
            names[step_type] = None
            if len(shown) < MAX_UNKNOWN_NAMES:
                shown[_UNSAFE_NAME_CHAR.sub("_", step_type[:MAX_UNKNOWN_NAME_CHARS])] = None
    return {"unknown_step_types": list(shown), "unknown_step_type_count": len(names)}


def _command_denial(events: list[dict[str, Any]], san: Sanitizer, *, writable: bool) -> str:
    patterns = _WRITABLE_COMMAND_PATTERNS if writable else _READ_ONLY_COMMAND_PATTERNS
    for event in events:
        update = _mapping(event.get("step_update")) if event.get("event") == "step_update" else None
        if (update is None or update.get("step_type") != "tool" or update.get("state") != "ERROR"
                or update.get("tool_name") != "run_command"):
            continue
        tool = _mapping(update.get("tool_info")) or {}
        error = _mapping(tool.get("error")) or {}
        message = error.get("message")
        command = (_mapping(tool.get("parameters")) or {}).get("CommandLine")
        if (tool.get("name") != "run_command" or error.get("type") != "TOOL_ERROR"
                or not isinstance(message, str) or PERMISSION_ERROR.match(message) is None
                or not isinstance(command, str) or not command.strip()):
            continue
        mode = "writable" if writable else "read-only"
        reason = ("user deny rule or unknown" if any(rule.fullmatch(command.strip()) for rule in patterns)
                  else f"outside the {mode} grant")
        if detail := command_excerpt(command, san):
            return f"{detail} ({reason})"
    return COMMAND_DENIAL_UNKNOWN


def command_excerpt(command: str, san: Sanitizer) -> str:
    """A provider command as one redacted, control-free line of at most 200 characters."""
    detail = common.provider_text(command, san, None)
    detail = " ".join(detail.encode("utf-8", errors="replace").decode().splitlines()).strip()
    detail = san.clean(detail)
    if len(detail) > _COMMAND_DENIAL_CHARS:
        detail = detail[:_COMMAND_DENIAL_CHARS - len(_TRUNCATED)] + _TRUNCATED
    return detail


_UUID_TEXT = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class StreamFacts(NamedTuple):
    """What one captured stream says for the bypass check (#1147, #1206), parsed once."""
    run_commands: int | None  # distinct run_command tool steps; None when the stream is cut, unreadable or malformed
    subagents: frozenset[str]  # delegation signals seen, from ag_bypass.SUBAGENT_SIGNALS
    links: frozenset[str] = frozenset()  # the other conversation ids a step payload named, lower case (#1209 item 5)


class _Repeated(list[Any]):
    """Every value of a JSON key that occurs more than once in one object."""


def _keep_repeated(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key not in out:
            out[key] = value
        else:
            prior = out[key]
            if isinstance(prior, _Repeated):
                prior.append(value)
            else:
                out[key] = _Repeated([prior, value])
    return out


def _each(value: object) -> list[Any]:
    return list(value) if isinstance(value, _Repeated) else [value]


def stream_facts(stdout: bytes, *, truncated: bool = False) -> StreamFacts:
    """The run_command step count and the delegation signals of a captured stream, in one bounded pass.

    A delegation signal is a `subagent` step type, a `subagent_info` field or a delegating tool name in either name
    field, read from the `step_update` payload of a `step_update` event only: another event's member is not
    attributable to the ask. Each signal is read on its own, also under a repeated JSON key or beside a malformed
    sibling field, so no malformed value hides one (#1206). A payload member at any depth (its free `text_delta` text
    aside) whose value is a UUID other than the stream's own conversation id is the shape signal
    `linked_conversation`, whatever the tool is called (#1209). The own id is the `init` event's `conversation_id`, or
    without one the first step's; a step of another conversation is a link too.

    The count is None when the capture is truncated, too large, not UTF-8, has a line that is not one JSON object
    within the limits, repeats a key, has a step event whose payload is missing or not an object, has a step whose
    type or tool name is not a string, or has a run_command step without an integer index: the count is then unknown,
    never zero."""
    complete = not truncated and len(stdout) <= MAX_STREAM_BYTES
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError:
        text, complete = stdout.decode("utf-8", errors="replace"), False
    steps: set[int] = set()
    subagents: set[str] = set()
    own: set[str] = set()  # the init event's conversation ids
    tops: list[str] = []  # each step payload's own `conversation_id`, in order
    ids: set[str] = set()  # every other UUID value inside a step payload
    for line in text.split("\n"):
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > MAX_EVENT_BYTES:
            complete = False
            continue
        try:
            event: object = json.loads(line, object_pairs_hook=_keep_repeated)
        except (ValueError, RecursionError):
            complete = False
            continue
        if not isinstance(event, dict):
            complete = False
            continue
        fields = cast(dict[str, Any], event)
        if any(isinstance(value, _Repeated) for value in _nested_values(fields)):
            complete = False  # also a repeated event key: its step_update value still yields signals below
        if "init" in _each(fields.get("event")):
            own.update(value.lower() for value in _each(fields.get("conversation_id"))
                       if isinstance(value, str) and _UUID_TEXT.fullmatch(value))
        if "step_update" not in _each(fields.get("event")):
            continue
        updates = _each(fields.get("step_update"))
        if "step_update" not in fields or not all(isinstance(update, dict) for update in updates):
            complete = False  # a step event without an object payload may hide a run_command
        for update in updates:
            if not isinstance(update, dict):
                continue
            update = cast(dict[str, Any], update)
            for key, value in update.items():
                for item in _each(value):
                    if isinstance(item, str) and key == "conversation_id":
                        if _UUID_TEXT.fullmatch(item):
                            tops.append(item.lower())
                    elif not (isinstance(item, str) and key == "text_delta"):  # free text is never a link
                        ids.update(found.lower() for found in _nested_values({key: item})
                                   if isinstance(found, str) and _UUID_TEXT.fullmatch(found))
            infos = [cast(dict[str, Any], info) for info in _each(update.get("tool_info")) if isinstance(info, dict)]
            step_types = _each(update.get("step_type"))
            names = [*_each(update.get("tool_name")), *(name for info in infos for name in _each(info.get("name")))]
            if "subagent" in step_types or "subagent_info" in update:
                subagents.add("subagent")
            subagents.update(name for name in names if isinstance(name, str) and name in ag_bypass.DELEGATING_TOOLS)
            step_type, name, info = update.get("step_type"), update.get("tool_name"), update.get("tool_info")
            info_name = infos[0].get("name") if len(infos) == 1 else None
            if (not isinstance(step_type, str) or not isinstance(name, str | None) or not isinstance(info, dict | None)
                    or not isinstance(info_name, str | None)):
                complete = False  # a malformed type or name may hide a run_command
                continue
            index = update.get("step_index")
            if step_type == "tool" and "run_command" in (name, info_name):
                if type(index) is not int:
                    complete = False  # a run_command step without an integer index cannot be counted
                    continue
                steps.add(index)
    own = own or set(tops[:1])
    links = frozenset((ids | set(tops)) - own)
    if links:
        subagents.add(ag_bypass.LINKED_CONVERSATION)  # a member naming another conversation (#1209 item 3)
    return StreamFacts(len(steps) if complete else None, frozenset(subagents), links)


def _nested_values(value: dict[str, Any]) -> list[Any]:
    """Every value inside a parsed event, at any depth (events are bounded by MAX_EVENT_BYTES)."""
    out: list[Any] = []
    pending: list[Any] = [value]
    while pending:
        item: object = pending.pop()
        values: list[Any] = (list(cast(dict[str, Any], item).values()) if isinstance(item, dict)
                             else cast(list[Any], item) if isinstance(item, list) else [])
        for child in values:
            out.append(child)
            if isinstance(child, dict | list):
                pending.append(child)
    return out


def run_command_steps(stdout: bytes, *, truncated: bool = False) -> int | None:
    """The number of distinct run_command tool steps in a captured stream, or None when it is unknown."""
    return stream_facts(stdout, truncated=truncated).run_commands


def _tool_step_denials(events: list[dict[str, Any]], reported: list[str]) -> list[str]:
    """Match permission evidence to a tool that actually ended in ERROR in this conversation.

    The step's own error must be a matching configured deny; otherwise only agy's own `denied_actions` count.
    Reply text never does: a model can quote a deny notice after any failure (a missing file, for one).
    """
    denied: list[str] = []
    for event in events:
        update = _mapping(event.get("step_update")) if event.get("event") == "step_update" else None
        if update is None or update.get("step_type") != "tool" or update.get("state") != "ERROR":
            continue
        tool = _mapping(update.get("tool_info")) or {}
        tool_info_name = tool.get("name")
        name = update.get("tool_name") or tool_info_name
        if not isinstance(name, str):
            continue
        action = TOOL_ACTIONS.get(name, name)
        if tool_info_name is not None and (not isinstance(tool_info_name, str)
                                           or TOOL_ACTIONS.get(tool_info_name, tool_info_name) != action):
            continue
        error = _mapping(tool.get("error")) or {}
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            message = message.strip()
            if PERMISSION_ERROR.match(message) is None:
                continue
            if match := _CONFIGURED_DENIAL.fullmatch(message) or _CONFIGURED_TOOL_ERROR.fullmatch(message):
                rule = _RULE_ACTIONS.get(match[1].casefold(), match[1])
                if TOOL_ACTIONS.get(rule, rule) in {action, _PERMISSION_RULES.get(action)}:
                    denied.append(action)
                continue
        if action in reported:
            denied.append(action)
    return sanitize_denied_action_names(denied)


def successful_probe_terminal(output: bytes) -> dict[str, Any] | str:
    terminal = terminal_result(output)
    if terminal["observation"] != "complete" or terminal["status"] != "SUCCESS":
        return "no complete ag SUCCESS stream"
    return terminal


def terminal_result(stdout: bytes, *, denial_sanitizer: Sanitizer | None = None, writable: bool = False) -> dict[str, Any]:
    """Observe the terminal event of a captured stream: `complete`, `absent` (no terminal) or `invalid` (decision D).

    Delivery rests on the framing and the terminal only (`_framing`); step events never change the observation.
    The full validator still runs for telemetry: unless it reports complete, `validation` carries its reason and
    the bounded unknown step type names, and the caller records usage as unknown. For SUCCESS only,
    `result.response` (a string) is returned. A caller supplying a sanitizer can also get the first confirmed
    command permission error in an empty turn with a command denial. Tool-step denials also require a matching ERROR.
    """
    observed: dict[str, Any] = {"observation": "invalid", "reason": None, "status": None, "usage": None,
                                "conversation_id": None, "terminal_line": None, "response": None, "validation": None,
                                "last_call_input": None, "denied_actions": [], "tool_step_denials": [],
                                "tool_permission": None}
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError:
        return {**observed, "reason": "invalid_encoding"}
    if not text.strip():
        return {**observed, "observation": "absent", "reason": "no_output"}
    reason, events = _split_events(text)
    reason = reason or _framing(events)
    if reason is not None:
        return {**observed, "observation": "absent" if reason == "missing_result" else "invalid", "reason": reason}
    terminal_line = [line for line in text.split("\n") if line.strip()][-1]
    result = cast(dict[str, Any], events[-1]["result"])
    facts = cast(dict[str, Any], _result_facts(result))
    checked = parse_ag_stream_json(text)
    answer = _last_answer(checked["steps"]) if checked["complete"] else None
    validation = None if checked["complete"] else {"reason": checked["reason"], **_unknown_step_types(events)}
    response = result["response"] if facts["status"] == "SUCCESS" else ""
    reported = denied_actions_from_result(result)
    tool_denials = _tool_step_denials(events, reported)
    denied = list(dict.fromkeys([*reported, *tool_denials]))
    denial = None
    if (denial_sanitizer is not None and facts["status"] == "SUCCESS"
            and not response.strip() and "command" in denied):
        denial = _command_denial(events, denial_sanitizer, writable=writable)
    has_tool_step = any(event.get("event") == "step_update"
                        and (_mapping(event.get("step_update")) or {}).get("step_type") == "tool" for event in events)
    return {**observed, "observation": "complete", "status": facts["status"], "usage": facts.get("usage"),
            "conversation_id": result.get("conversation_id"), "terminal_line": terminal_line,
            "response": response if facts["status"] == "SUCCESS" else None, "validation": validation,
            "denied_actions": denied, "tool_step_denials": tool_denials, "has_tool_step": has_tool_step,
            "ag_command_denial": denial, "tool_permission": tool_permission(events),
            "last_call_input": last_call_input(checked["steps"]) if checked["complete"] else None,
            "last_call_context_window": answer.get("model_context_window") if answer is not None else None}


class QuotaMatch(NamedTuple):
    reason: str
    reset_time: str | None
    reset_phrase: str | None
    line: str


def _quota_line(line: str) -> QuotaMatch | None:
    refusal = common.classify_refusal_text(line)
    if refusal is None or refusal["reason"] not in ("quota_exhausted", "usage_limit"):
        return None
    reset = common.reset_match(line)
    return QuotaMatch(refusal["reason"], reset.group(1).strip() if reset else None,
                      reset.group(0) if reset else None, line)


def terminal_quota(terminal_line: str, *, first_line_only: bool = False) -> QuotaMatch | None:
    """First quota or usage-limit line in the direct error string of a validated terminal event.

    Full lines are classified before anything is shortened; the reset and its phrase come from the same match.
    """
    result = json.loads(terminal_line)["result"]
    error = result.get("error")
    if result["status"] == "SUCCESS" or not isinstance(error, str):
        return None
    for line in error.splitlines():
        if line.strip():
            match = _quota_line(line)
            if match is not None or first_line_only:
                return match
    return None


AG_LIMIT_SUMMARY_CHARS = 100  # the first line of an ag stream quota error: "<prefix> (<reset phrase>)"
_AG_LIMIT_SUMMARY = {"quota_exhausted": "Individual quota reached", "usage_limit": "usage limit reached"}


def _limit_evidence(text: str) -> tuple[str, str | None] | None:
    """The two steps of `cli.app._provider_limit`: the first limit line gives the reason, the whole text the reset."""
    for line in text.splitlines():
        r = common.classify_refusal_text(line.split(": ", 1)[1] if line.startswith(("ag exited", "cx exited", "cc exited")) else line)
        if r is not None and r["reason"] in ("quota_exhausted", "usage_limit"):
            return r["reason"], common.extract_reset_time(text)
    return None


def _ag_quota_error(match: QuotaMatch, status: str, returncode: int | None, san: Sanitizer) -> str:
    """Summary (with the verbatim reset phrase), bounded excerpt of the matched line, status; re-parsed to prove it."""
    prefix = _AG_LIMIT_SUMMARY[match.reason]
    candidates = [san.clean(f"{prefix} ({match.reset_phrase}{end}") for end in (")", " )")] if match.reset_phrase else []
    summary = next((c for c in candidates if len(c) <= AG_LIMIT_SUMMARY_CHARS
                    and _limit_evidence(c) == (match.reason, match.reset_time)), san.clean(prefix))
    excerpt = san.clean(match.line, common.EXCERPT_CHARS - len(summary) - 1 - len("...[truncated]"))
    status_line = f"ag stream result {status} (exit {returncode})"
    for lines in ((summary, excerpt, status_line), (summary, status_line)):
        text = "\n".join(lines)
        if _limit_evidence(text) == (match.reason, match.reset_time):
            return text
    return "\n".join((san.clean(prefix), status_line))


REFUSAL_RESET_CHARS = 40  # a reset phrase like "20h9m47s" or an ISO instant; anything longer is not trusted
# The whole value must be a duration, a clock time or an ISO instant before a refusal records it (#503 review).
_RESET_VALUE = re.compile(
    r"(?:\d+[wdhms])+(?:[ \t]+(?:\d+[wdhms])+)*|\d{1,2}(?::\d{2}){0,2}\s?(?:[ap]\.?m\.?)?"
    r"|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?", re.IGNORECASE)


def quota_refusal_before_work(res: ProcessResult, san: Sanitizer) -> dict[str, Any] | None:
    """A quota or usage-limit terminal of a fully validated stream with no tool step (#503), else None.

    The stream transport reports tool steps, so a validated stream (framing, every step known and finished) whose
    streamed steps are contiguous and include no `tool` proves that no tool ran: the delivery settles as
    NOT_EXECUTED like a cx or cc refusal. Steps before the first streamed one are not streamed by agy (the turn's
    input, earlier turns); a gap between streamed steps could hide a tool, so it stays uncertain. Quota evidence
    comes from the terminal's direct error string or the first nonblank stderr line.
    """
    if res.stdout_truncated:
        return None
    term = terminal_result(res.stdout)
    if term["observation"] == "absent" and term["reason"] == "no_output":
        # No event at all: agy never opened a conversation, so no tool ran; a nonzero exit whose first stderr line is a
        # limit is the refusal (the argv transport never reaches here: its empty stdout proves nothing, #512).
        match = stderr_quota(res.stderr) if res.returncode else None
        return None if match is None else _quota_refusal(match, san)
    if term["observation"] != "complete" or term["status"] == "SUCCESS" or term["validation"] is not None:
        return None
    steps = parse_ag_stream_json(res.stdout.decode("utf-8"))["steps"]
    indices = [step["step_index"] for step in steps]
    if any(step["step_type"] == "tool" for step in steps) or any(b != a + 1 for a, b in zip(indices, indices[1:])):
        return None
    match = terminal_quota(term["terminal_line"]) or stderr_quota(res.stderr)
    return None if match is None else _quota_refusal(match, san)


def quota_stop_after_work(res: ProcessResult, san: Sanitizer, *, writable: bool = False,
                          expected_agent: str | None = None,
                          expected_session: str | None = None) -> dict[str, Any] | None:
    """A quota or usage-limit terminal that ended a validated stream after work began, else None (#1226).

    `quota_refusal_before_work` settles a limit that proves nothing ran. When tool steps ran first, the same limit
    still ends the turn, but only with full proof: the whole process tree has exited, every step is known and finished
    and the streamed steps are contiguous (a gap could hide an unfinished step), one non-success terminal comes last,
    the FIRST nonblank line of its direct error string or of stderr states the limit (a later line could carry tool
    text), the prompt was written whole, and the init event matches the ask's mode, agent and session. agy gives no
    response on a non-success terminal, so the reply is withheld. The delivery settles as `incomplete` with the limit
    class in `refusal_reason`; anything less stays uncertain. `conversation_id` is for the read-only bypass check only
    and is never stored.
    """
    if res.stdout_truncated or res.stdin_state != "complete" or res.tree_exited is not True:
        return None
    term = terminal_result(res.stdout)
    if term["observation"] != "complete" or term["status"] == "SUCCESS" or term["validation"] is not None:
        return None
    if (tool_permission_error(term["tool_permission"], writable=writable) is not None
            or agent_error(stream_init_agent(res.stdout), expected_agent) is not None):
        return None
    session = stream_init_session(res.stdout)
    if session is None or term["conversation_id"] != session or expected_session not in (None, session):
        return None
    indices = [step["step_index"] for step in parse_ag_stream_json(res.stdout.decode("utf-8"))["steps"]]
    if any(b != a + 1 for a, b in zip(indices, indices[1:])):
        return None
    match = terminal_quota(term["terminal_line"], first_line_only=True) or stderr_quota(res.stderr)
    if match is None:
        return None
    limit = _provider_limit(match, san)
    return {"code": "incomplete", "refusal_reason": match.reason, "reset_time": limit["reset_time"],
            "message": _ag_quota_error(match, term["status"], res.returncode, san),
            "conversation_id": term["conversation_id"], "provider_limit": limit}


def _quota_refusal(match: QuotaMatch, san: Sanitizer) -> dict[str, Any]:
    limit = _provider_limit(match, san)
    return {"reason": match.reason, "reset_time": limit["reset_time"],
            "message": _AG_LIMIT_SUMMARY[match.reason], "provider_limit": limit}


def _provider_limit(match: QuotaMatch, san: Sanitizer) -> dict[str, Any]:
    reset = san.clean(match.reset_time) if match.reset_time else None
    trusted = reset is not None and len(reset) <= REFUSAL_RESET_CHARS and _RESET_VALUE.fullmatch(reset) is not None
    limit: dict[str, Any] = {"reason": match.reason, "reset_time": reset if trusted else None}
    if "third-party" in match.line.lower():
        limit["third_party"] = True
    return limit


def exit_limit_evidence(res: ProcessResult, san: Sanitizer, *, stream: bool,
                        terminal: dict[str, Any] | None = None) -> dict[str, Any]:
    """Diagnose a failed process independently of proof that the turn can be settled."""
    match = _exit_quota(res, stream=stream, terminal=terminal)
    return {"provider_limit": _provider_limit(match, san) if match is not None else None}


def _exit_quota(res: ProcessResult, *, stream: bool, terminal: dict[str, Any] | None = None) -> QuotaMatch | None:
    if stream and not res.stdout_truncated:
        term = terminal if terminal is not None else terminal_result(res.stdout)
        if term["observation"] == "complete":
            if term["status"] == "SUCCESS":
                return None
            return terminal_quota(term["terminal_line"], first_line_only=term["has_tool_step"]) or stderr_quota(res.stderr)
    return stderr_quota(res.stderr)


def stderr_quota(stderr: bytes) -> QuotaMatch | None:
    """The limit the FIRST non-blank stderr line states (`error: Third-party quota reached ... Resets in 1h4m55s`), else None.

    agy repeats a quota error on stderr and may leave the terminal event without a message; like the invalid-model
    refusal, only the first line counts (a prompt or a tool output never reaches the start of agy's own stderr)."""
    first = next((line.strip() for line in decode_stderr(stderr).split("\n") if line.strip()), "")
    return _quota_line(first) if first else None


# #536: agy rejects an unknown `--model` while it validates its arguments, before it opens a conversation: exit 1,
# no `init` event, and stderr `error: invalid model selection (--model "<id>" --effort "<e>"): ...`
# (docs/model-profiles/live-check-2026-12-01.md). The echoed id must be the one PeerHub passed.
_INVALID_MODEL = re.compile(r'error:\s*invalid\s+model\s+selection\s+\(--model\s+"([^"\r\n]*)"', re.IGNORECASE)
_STARTUP_ERROR_KEYS = ("event", "message")


def _is_startup_error(event: Mapping[str, Any]) -> bool:
    return sorted(event) == list(_STARTUP_ERROR_KEYS) and event["event"] == "error" and isinstance(event["message"], str)


def _is_invalid_model_result(event: Mapping[str, Any], model: str) -> bool:
    result = _mapping(event.get("result"))
    if (set(event) != {"event", "result"} or event["event"] != "result" or result is None
            or result.get("status") != "ERROR" or result.get("conversation_id") != "" or result.get("response") != ""
            or type(result.get("num_turns")) is not int or result["num_turns"] != 0):
        return False
    usage = _mapping(result.get("usage"))
    if usage is None or "total_tokens" not in usage or not all(
        type(count) is int and count == 0 for key, count in usage.items() if key.endswith("_tokens")
    ):
        return False
    error = result.get("error")
    match = _INVALID_MODEL.match(f"error: {error}") if isinstance(error, str) else None
    return match is not None and match.group(1) == model


def invalid_model_before_work(res: ProcessResult, model: str | None) -> dict[str, Any] | None:
    """An invalid-model refusal that proves no conversation began, else None (either transport).

    Every condition is required: a model was passed, a non-zero exit, no output was truncated, stdout is empty or
    holds startup-error objects or one error result proving zero work, and the first non-blank stderr line starts
    with the refusal echoing exactly that model.
    A prompt never reaches that line's start, and without a conversation agy runs no tool.
    """
    if not model or not res.returncode or res.output_truncated or res.stdout_truncated:
        return None
    try:
        text = res.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if text.strip():
        reason, events = _split_events(text)
        if reason is not None:
            return None
        if not (all(_is_startup_error(event) for event in events)
                or (len(events) == 1 and _is_invalid_model_result(events[0], model))):
            return None
    first = next((line.strip() for line in decode_stderr(res.stderr).split("\n") if line.strip()), "")
    found = _INVALID_MODEL.match(first)
    if found is None or found.group(1) != model:
        return None
    return {"reason": "invalid_model", "reset_time": None, "message": "invalid model selection"}


def stream_stdout(res: ProcessResult, san: Sanitizer, payload_len: int, *, writable: bool = False,
                  expected_session: str | None = None, expected_agent: str | None = None
                  ) -> tuple[str, dict[str, Any] | None]:
    """Decide an exited ag stream delivery (design v4 §3.5 rows 4-12, decision D of #369).

    Returns the flat stdout of a delivered SUCCESS and the validator's telemetry verdict (None when complete).
    A non-success terminal uses the direct error string or first nonblank stderr line for quota diagnostics.
    With no terminal and a nonzero exit, the failure includes the stderr excerpt. Other stream and stdin
    failures carry stderr flattened to one line. A non-string SUCCESS response is `invalid` (row 5).
    """
    rc = res.returncode
    flat = " ".join(common.provider_excerpt(res.stderr, san).split())
    tail = f" (exit {rc}); stderr: {flat}"

    term = None if res.stdout_truncated else terminal_result(res.stdout, denial_sanitizer=san, writable=writable)
    match = _exit_quota(res, stream=True, terminal=term)

    def fail(message: str) -> RuntimeTargetError:
        return RuntimeTargetError(message, termination_confirmed=res.termination_confirmed,
                                  evidence_detail={"provider_limit": _provider_limit(match, san) if match else None})

    if term is None:
        raise fail("ag stream incomplete (stdout_truncated)" + tail)
    # A withheld prompt never reached agy. A nonzero exit before any init keeps the exit diagnosis below
    # (an absent terminal always fails); otherwise the unverified mode is the cause.
    if res.stdin_state == "withheld" and (rc == 0 or stream_tool_permission(res.stdout) is not None):
        perm = stream_tool_permission(res.stdout)
        error = tool_permission_error(perm, writable=writable)
        if error is None and expected_session is not None:
            actual = stream_init_session(res.stdout)
            scope = "writable" if writable else "read-only"
            if actual is None:
                error = f"ag {scope} init session missing or invalid; prompt not sent"
            elif actual != expected_session:
                error = f"ag {scope} init session mismatch; prompt not sent"
        if error is None:
            error = agent_error(stream_init_agent(res.stdout), expected_agent)
        if error is None:
            error = f"ag {'writable' if writable else 'read-only'} init was not verified"
        raise fail(error.replace("reply withheld", "prompt not sent") + tail)
    if term["observation"] == "invalid":
        raise fail(f"ag stream invalid ({term['reason']})" + tail)
    if term["observation"] == "absent":
        if rc != 0:
            excerpt = common.provider_excerpt(res.stderr, san)
            raise fail(f"ag exited {rc}{_cause_part(excerpt)}: " + excerpt)
        raise fail(f"ag stream incomplete ({term['reason']})" + tail)
    status = term["status"]
    if status != "SUCCESS":
        if match is not None:
            raise fail(_ag_quota_error(match, status, rc, san))
        terminal = json.loads(term["terminal_line"])
        errors = {key: value for key, value in terminal["result"].items() if key != "response"}  # never the reply text
        raise fail(f"ag stream result {status}{_cause_part(json.dumps(errors) + ' ' + flat)}" + tail)
    if permission_error := tool_permission_error(term["tool_permission"], writable=writable):
        raise fail(permission_error + tail)
    if mismatch := agent_error(stream_init_agent(res.stdout), expected_agent):
        raise fail(mismatch + tail)
    if rc != 0:
        raise fail(f"ag stream SUCCESS but exited {rc}; stderr: {flat}")
    if res.stdin_state != "complete":
        raise fail(f"ag stdin write incomplete ({res.stdin_state}, {res.stdin_bytes_written}/{payload_len})" + tail)
    denied = [{"action": name} for name in term["denied_actions"]]
    flat_stdout = json.dumps({"response": term["response"], "conversation_id": term["conversation_id"], "usage": term["usage"],
                              "denied_actions": denied, "ag_command_denial": term["ag_command_denial"],
                              "last_call_input_tokens": term["last_call_input"],
                              "last_call_context_window": term["last_call_context_window"]})
    return flat_stdout, term["validation"]
