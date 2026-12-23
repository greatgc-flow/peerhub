"""Stage 1 native session identities, argv, binding and static adapter capability."""
import atexit
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from fnmatch import fnmatchcase
from pathlib import Path
from string import ascii_letters
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, cc_bash_gate, cc_instructions, cli_runtime, common, gate_snapshot
from peerhub.extensions.adapters import process as process_module
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters import cc as cc_module
from peerhub.extensions.adapters.cc import HEADLESS_NOTE, CcSpec
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.grant_classifier import allows
from peerhub.extensions.adapters.python_grant import workspace_packages
from peerhub.extensions.runtime_contract import RuntimeTargetError

pytestmark = [pytest.mark.unit, pytest.mark.platform_sensitive]

CC = '{"type":"result","subtype":"success","is_error":false,"result":"OK","session_id":"opaque.A_1:-"}\n'
CX = ('{"type":"thread.started","thread_id":"opaque.A_1:-"}\n'
      '{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}\n'
      '{"type":"turn.completed","usage":{"input_tokens":200,"cached_input_tokens":150,"output_tokens":10}}\n')

AG = '{"response":"OK","conversation_id":"opaque.A_1:-","usage":{"input_tokens":200,"cache_read_tokens":150,"output_tokens":10}}'


@pytest.mark.parametrize("kind,stdout,expected", [
    ("cc", CC, "opaque.A_1:-"),
    ("cx", CX, "opaque.A_1:-"),
    ("cc", CC + CC, "opaque.A_1:-"),
    ("cc", '{"type":"system","session_id":"opaque.A_1:-"}\n' + CC, "opaque.A_1:-"),
    ("cc", '{"type":"system","session_id":"other"}\n' + CC, None),
    ("cx", CX + '{"type":"turn.completed","thread_id":"other"}', None),
    ("cx", CX + CX, "opaque.A_1:-"),
    ("cc", CC + '{"type":"result","is_error":false,"result":"OK","session_id":"other"}', None),
    ("cx", CX + '{"type":"thread.started","thread_id":"other"}', None),
    ("cc", '{"type":"result","is_error":false,"result":"OK"}', None),
    ("cx", '{"type":"thread.started"}', None),
    ("cc", '{"type":"system","session_id":"ignored"}', None),
    ("cx", '{"type":"turn.completed","thread_id":"ignored"}', None),
    ("cc", '{"type":"result","is_error":true,"session_id":"failed"}', None),
    ("cc", '{"type":"result","is_error":false,"subtype":"error","session_id":"failed"}', None),
    ("cc", '{"type":"result","session_id":"missing-success"}', None),
    ("cc", CC + '{"type":"result","is_error":false,"result":"OK"}', None),
    ("cc", CC + '{"type":"result","is_error":true,"session_id":"opaque.A_1:-"}', "opaque.A_1:-"),
    ("cc", CC + '{"type":"result","is_error":true,"session_id":"different"}', None),
    ("ag", AG, "opaque.A_1:-"),
    ("ag", '{"response":"OK","session_id":"ignored"}', None),
    ("ag", '{"response":"OK","conversation_id":', None),
    ("ag", '[{"conversation_id":"ignored"}]', None),
    ("ag", 'prefix ' + AG, None),
    ("ag", AG + AG, None),
])
def test_literal_session_id_events(kind, stdout, expected):
    assert SPECS[kind].parse_session_id(stdout) == expected


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX), ("ag", AG)])
@pytest.mark.parametrize("bad_id", ["", "a" * 201, "bad space", "bad/id", "bad\\id", "bad\n", "badé", "--last;"])
def test_session_id_bounds_and_charset(kind, sample, bad_id):
    stdout = sample.replace('"opaque.A_1:-"', json.dumps(bad_id))
    assert SPECS[kind].parse_session_id(stdout) is None
    assert SPECS[kind].parse_session_id(sample + stdout) is None


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX), ("ag", AG)])
@pytest.mark.parametrize("bad_id", [None, 42, True, {}, []])
def test_session_id_must_be_a_string(kind, sample, bad_id):
    assert SPECS[kind].parse_session_id(sample.replace('"opaque.A_1:-"', json.dumps(bad_id))) is None


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX), ("ag", AG)])
def test_session_id_at_length_limit_and_missing_output(kind, sample):
    assert SPECS[kind].parse_session_id(sample.replace("opaque.A_1:-", "a" * 200)) == "a" * 200
    for stdout in ("", "not JSON", "[]", "{}", '{"type":'):
        assert SPECS[kind].parse_session_id(stdout) is None


# #786: the cc Bash grant and its denies travel in the per-ask `--settings` file, not in argv.
# #676: there is no allow rule; the PreToolUse gate (`cc_bash_gate`) is the only allow path.
CC_BASE_DENY = [
    # #831: findstr /S follows junctions and MSYS grep can follow emulated links; the gate checks rg path operands.
    "Bash(grep:*)", "Bash(findstr:*)",
    "Bash(git -c*)", "Bash(git --config-env*)", "Bash(git *--output*)",
    "Bash(git *--ext-diff*)", "Bash(git *--textconv*)",
    "Bash(git grep* -O*)", *(f"Bash(git grep* -{flag}O*)" for flag in "aIiwvhHEGPFnlLczopWqr0123456789"),
    "Bash(git grep* --op*)",
    # #831: untracked listings and searches walk junctions; --show-signature runs a configured gpg.program.
    "Bash(git grep *--u*)", "Bash(git grep *--no-i*)", "Bash(git *--no-index*)", "Bash(git *--show-signature*)",
    "Bash(git status* --ig*)",
    "Bash(git ls-files* -o*)", "Bash(git ls-files* --o*)",
    *(f"Bash(git ls-files* -{a}{b}*)" for a in "cdmiskutvfz" for b in "cdmiskutvfzo"),
    "Bash(git status* -u*)", "Bash(git status* --u*)",
    *(f"Bash(git status* -{a}{b}*)" for a in "sbvz" for b in "sbvzu" if a + b != "sb"),
    *(f"Bash(git status* -sb{c}*)" for c in "sbvzu"),
    *(f"Bash(gh {command}:*)" for command in (
        "actions-cache", "alias", "api", "attestation", "auth", "browse", "cache", "codespace",
        "completion", "config", "extension", "gist", "gpg-key", "label", "org", "project", "release",
        "repo", "ruleset", "search", "secret", "ssh-key", "status", "variable", "workflow",
        "issue close", "issue comment", "issue create", "issue delete", "issue edit", "issue lock",
        "issue pin", "issue reopen", "issue transfer", "issue unlock", "issue unpin",
        "pr checkout", "pr close", "pr comment", "pr create", "pr edit", "pr lock", "pr merge",
        "pr ready", "pr reopen", "pr review", "pr unlock", "pr update-branch",
        "run cancel", "run delete", "run download", "run rerun", "run watch",
    )),
    "Bash(gh -*)", "Bash(gh *--web*)", "Bash(gh * -w)", "Bash(gh * -w *)",
]
# #786: bundled gh -w, shell quoting, escaping and expansion characters in any argument,
# and nonlocal targets, denied for every cc ask.
CC_QUOTE_DENY = [
    *(f"Bash(gh * -{first}{second}*)" for first in "acdhvw" for second in "acdhvw"),
    "Bash(*{*)", "Bash(*}*)", "Bash(*~*)", "Bash(*$*)", "Bash(*%*)", "Bash(*`*)",
    'Bash(*"*)', "Bash(*'*)", "Bash(*\\*)",
    "Bash(python *:/*)", "Bash(git *:/*)",
    "Bash(*/../*)", "Bash(*/..)", "Bash(*/.. *)",
    "Bash(* /*)", "Bash(* ..)", "Bash(* .. *)", "Bash(* ../*)",
    "Bash(*=/*)", "Bash(*=..)", "Bash(*=.. *)", "Bash(*=../*)",
    *(f"Bash(python *{separator}{letter}:**)" for separator in (" ", "=") for letter in ascii_letters),
]
def _cc_pytest_closed_denies() -> list[str]:
    """#676 review: read-only pytest is closed to the option set common with ag. Every word that is one character
    past a prefix of an allowed option and no longer a prefix of one is denied; an option value cut short too."""
    allowed = ("-q", "-v", "-x", "-s", "-k", "-m", "-p no:", "--version", "--collect-only", "--maxfail=", "--tb=")
    printable = [chr(c) for c in range(0x21, 0x7f) if chr(c) not in "{}~$%`\"'\\*"]
    names = [*ascii_letters, *"0123456789", "-", "_", "="]
    denies = []
    for prefix in sorted({word[:end] for word in allowed for end in range(1, len(word) + 1)}):
        if prefix in ("-p no:", "--maxfail=", "--tb="):
            continue
        for char in names if prefix.startswith("--") else printable:
            if not any(word.startswith(prefix + char) for word in allowed):
                denies.append(f"Bash(python *-m pytest* {prefix}{char}*)")
        if prefix in ("-p n", "-p no"):
            denies += [f"Bash(python *-m pytest* {prefix})", f"Bash(python *-m pytest* {prefix} *)"]
    return [*denies, "Bash(python *-m pytest* @*)",
            *(f"Bash(python *-m pytest*{char}*)" for char in "\"'\\$`")]


# #786: report and config options that write files, denied for read-only asks only. `python *-m` covers interpreter
# flags before the check; the closed tree denies -o and short clusters, so script arguments stay free of check globs.
CC_READ_ONLY_DENY = [
    *_cc_pytest_closed_denies(),
    "Bash(python *-m pyright *--outputjson*)", "Bash(python *-m pyright *--createstub*)",
]


# #676: both modes run their own relative scripts and workspace packages (read-only since 2026-12-16), after the
# flags -B, -u, -I and -X utf8; no other python option or module.
# These globs are only the backstop: the PreToolUse gate (`cc_bash_gate`) is the only allow path.
CC_PYTHON_DENY = [
    "Bash(python --*)", "Bash(python -)",
    *(f"Bash(python *{c}*)" for c in ("|", ";", "&", "<", ">", "\n", "\r", "(", ")")),
    *(f"Bash(python -{c}*)" for c in ascii_letters + "0123456789" if c not in "mBuIX"),
    *(f"Bash(python -m{c}*)" for c in ascii_letters + "0123456789_."),
    *(f"Bash(python {c}:**)" for c in ascii_letters),  # not `:*`, Claude's legacy prefix form (`python C`)
]
_GATE_SCRIPT = gate_snapshot.gate_script()
# The cc TOOLS grant literal shared by the brief tests (test_cc_rules pins the same text).
CC_GRANT_TOOLS = (
    "Grep, Glob and Read tools for search and reads, and Grep for quoted or regex patterns. Bash rg takes a path (. "
    "for the workspace, or existing workspace-relative files or directories that are not links); Bash grep, findstr, "
    "cat, ls and other readers are denied. Read-only gh, pytest (relative paths only), Pyright. "
    "Git commands run from the working directory (no -C or cd): git status, git ls-files, git grep PATTERN, "
    "git log; git diff --no-ext-diff --no-textconv ARGS; git show --no-ext-diff --no-textconv ARGS; git log with "
    "-p, -G WORD or -S WORD needs the same two flags first: git log --no-ext-diff --no-textconv ARGS. ARGS and git log "
    "take common flags only (such as --oneline, --stat or -3). Other Git reads are not granted. Name a commit by hash, branch or tag: HEAD^ and HEAD~1 are not granted. Full HEAD hash: "
    "git log -1 --format=raw. "
    "A file or folder at a commit: git show --no-ext-diff --no-textconv SHA:PATH, with PATH from the repository root. "
    "Grep and Glob may skip directory junctions (#854): a miss there proves nothing; pass the junction or its target "
    "as the search path, or Read by path.")


def cc_settings(*, writable: bool, packages: tuple[str, ...] = (), workspace=None) -> dict:
    """The golden per-ask cc settings file content: no Bash allow rule, the backstop denies, and the gate (the only
    allow path) when the workspace is known."""
    deny = [*CC_BASE_DENY, *CC_QUOTE_DENY, *(() if writable else CC_READ_ONLY_DENY), *CC_PYTHON_DENY]
    if workspace is None:
        return {"permissions": {"allow": [], "deny": deny}, "disableAllHooks": False}
    args = ["-I", "-S", str(_GATE_SCRIPT), "--workspace", str(Path(workspace).resolve()), "--packages", ",".join(packages)]
    gate = {"type": "command", "command": sys.executable, "args": [*args, *(["--writable"] if writable else [])],
            "timeout": 15, "onFailure": "block"}
    return {"permissions": {"allow": [], "deny": deny}, "disableAllHooks": False,
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [gate]}]}}


@pytest.mark.parametrize("writable", [False, True])
def test_cc_fresh_and_resume_argv(writable: bool) -> None:
    spec = CcSpec()
    common = ["--model", "m-test", "--effort", "high"]
    if writable:
        common += ["--permission-mode", "acceptEdits"]
    setting_sources = ["--setting-sources", "user"] if writable else ["--setting-sources="]
    prefix = ["-p", "-", "--output-format", "stream-json", "--verbose", *setting_sources,
              "--strict-mcp-config", "--disable-slash-commands"]
    tail = ["--append-system-prompt", HEADLESS_NOTE]  # #545: the headless foreground rule
    fresh = spec.argv("m-test", "high", "question", writable)
    assert fresh[:len(prefix + common)] == prefix + common
    assert fresh[-len(tail):] == tail
    resumed = spec.argv("m-test", "high", "question", writable, "opaque.A_1:-")
    assert resumed == prefix + ["--resume", "opaque.A_1:-"] + fresh[len(prefix):]
    assert "latest" not in resumed and "--last" not in resumed
    assert not [arg for arg in resumed if arg.startswith("Bash(")] and "--disallowedTools" not in resumed
    assert spec.launch_settings(writable=writable) == cc_settings(writable=writable)


def _gate_run(settings: dict, event: object) -> tuple[int, str]:
    """Run the settings' PreToolUse gate in process with the hook's own arguments: (exit code, stdout)."""
    (gate,) = settings["hooks"]["PreToolUse"][0]["hooks"]
    args = gate["args"]
    assert args[:3] == ["-I", "-S", str(_GATE_SCRIPT)]
    stdin, stdout = sys.stdin, sys.stdout
    try:
        sys.stdin, sys.stdout = io.StringIO(event if isinstance(event, str) else json.dumps(event)), io.StringIO()
        code = cc_bash_gate.main(args[3:])
        return code, sys.stdout.getvalue()
    finally:
        sys.stdin, sys.stdout = stdin, stdout


def _bash_event(command: str, cwd) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}


_ALLOW_DECISION = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                          "permissionDecisionReason": "PeerHub grant"}}


def _gate_allows(settings: dict, command: str, cwd=None) -> bool:
    """True only when the gate prints an explicit allow decision: the only way a cc Bash call runs (#676)."""
    if "hooks" not in settings:
        return False
    args = settings["hooks"]["PreToolUse"][0]["hooks"][0]["args"]
    code, out = _gate_run(settings, _bash_event(command, cwd or args[args.index("--workspace") + 1]))
    allowed = code == 0 and out != "" and json.loads(out) == _ALLOW_DECISION
    assert allowed or (code == cc_bash_gate.DENY_EXIT and out == "")
    return allowed


def _matches(rule: str, command: str) -> bool:
    pattern = rule.removeprefix("Bash(").removesuffix(")")
    if pattern.endswith(":*"):
        prefix = pattern.removesuffix(":*")
        return command == prefix or command.startswith(prefix + " ")
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), command) is not None


_SCRATCH_WORKSPACES: dict[bool, Path] = {}


def _cc_grant_allows(command: str, *, writable: bool, workspace=None) -> bool:
    """The gate alone decides (#676): the settings hold no allow rule, and the deny globs are only a backstop."""
    if workspace is None:
        if writable not in _SCRATCH_WORKSPACES:  # setdefault would call mkdtemp on every call and leak a folder each time
            workspace = Path(tempfile.mkdtemp(prefix="cc-ws-"))
            atexit.register(shutil.rmtree, workspace, True)
            _SCRATCH_WORKSPACES[writable] = workspace
        workspace = _SCRATCH_WORKSPACES[writable]
    settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
    assert settings is not None and settings["permissions"]["allow"] == []
    return _gate_allows(settings, command)


@pytest.mark.parametrize("command", [
    'git grep "-Osh" .', "git grep -'O'sh .", r"git grep \-Osh .",
    'rg --"pre"=sh .', "rg '--pre'=sh .", r"rg --p\re=sh .",
    "rg --pre=sh .", "git grep -Osh .", "git grep -nO x", "git grep -inOsh x", "git grep -n x -O",
    "git grep -3Oless x", "git grep --op=less x",
])
def test_cc_denies_shell_helper_flags(command):
    assert not _cc_grant_allows(command, writable=False)
    assert not _cc_grant_allows(command, writable=True)


@pytest.mark.parametrize("writable", [False, True])
def test_cc_pager_denies_leave_capital_o_searches(writable):
    """The pager deny globs must leave ordinary search patterns and paths alone."""
    workspace = Path(__file__).parent
    settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
    assert settings is not None
    denies = [rule.removeprefix("Bash(").removesuffix(")") for rule in settings["permissions"]["deny"] if rule.startswith("Bash(")]

    def denied(command: str) -> bool:
        return any(fnmatchcase(command, rule) for rule in denies)

    for command in ("git grep -n TODO", "git grep TODO", "git grep -n x -- OLD.md", "git grep -c Popen",
                    "git grep -n pre--option", "git grep pre--open-files-in-pager", "git grep x -- pre--option.md"):
        assert _cc_grant_allows(command, writable=writable, workspace=workspace) and not denied(command), command
    for command in ("git grep -O x", "git grep -Oless x", "git grep -nO x", "git grep -n x -O", "git grep -i x -lOless",
                    "git grep -3Oless x", "git grep --op=less x", "git grep -n --open-files-in-pager x",
                    "git grep --open-files-in-pager x", "git grep x --open-files-in-pager"):
        assert denied(command) and not _cc_grant_allows(command, writable=writable, workspace=workspace), command


@pytest.mark.parametrize("command", [
    # #831: findstr /S follows junctions and grep is denied; rg needs an existing in-root path that is not a link (real
    # links: test_read_breadth_grant). The scratch workspace holds no jlink.
    "rg x jlink", "rg -n x ./jlink", "rg --files jlink", "rg x", "grep -rn x jlink", "grep x f", "findstr /S x *.txt",
    # Git for Windows walks junctions as directories: untracked listings and searches read behind them.
    "git grep --untracked x", "git grep -n x --untracked", "git grep --untr x", "git grep --no-index x jlink",
    "git grep --no-ind x", "git ls-files -o", "git ls-files --others", "git ls-files --oth jlink", "git ls-files -co",
    "git ls-files -cdo", "git ls-files -s -o", "git status -u", "git status -uall", "git status --untracked-files=all",
    "git status --untracked-files", "git status --unt=all", "git status -su", "git status -sbu", "git status -bu",
    "git status -s -uall", "git status -zsu",
    # --no-index diffs any two files; --ignored lists ignored names behind a junction (#837 review).
    "git diff --no-index .gitignore jlink/secret.txt", "git diff --no-ext-diff --no-textconv --no-index a jlink/x", "git show --no-index x",
    "git status --ignored", "git status --short --ignored=matching", "git status --ignored=traditional",
    # #832: unguarded diff, show and log; log patches and pickaxe run textconv, clusters and --diff-merges included.
    "git diff", "git diff HEAD", "git show", "git show HEAD:f.txt", "git diff --no-textconv --no-ext-diff",
    "git log -p", "git log -1 --patch", "git log -u", "git log -U3", "git log --unified=3", "git log --cc",
    "git log -c", "git log -L1,1:f.txt", "git log --remerge-diff", "git log --dd", "git log -G x", "git log -S x",
    "git log -S x --pickaxe-regex", "git log --patch-with-stat", "git log -1 -wp", "git log -1 -Rp",
    "git log --diff-merges=on -1", "git log --diff-merges=1 HEAD",
    "git log -1 --no-ext-diff --no-textconv -p", "git log --no-textconv --no-ext-diff -p",
    # A configured gpg.program runs on an explicit --show-signature.
    "git log --show-signature", "git show --show-signature HEAD", "git log -1 --show-signature",
])
def test_cc_denies_link_following_reads(command):
    assert not _cc_grant_allows(command, writable=False)
    assert not _cc_grant_allows(command, writable=True)


@pytest.mark.parametrize("writable", [False, True])
def test_cc_grants_patchless_git_log_like_ag(writable):
    """#676: one policy. A glob could not keep plain `git log` patchless, the classifier can (ag grants it too)."""
    assert _cc_grant_allows("git log --oneline", writable=writable) and _cc_grant_allows("git log", writable=writable)


@pytest.mark.parametrize("command", ["git mv a.py b.py", "git mv -k src/a.py pkg/a.py", "git mv old new/"])
def test_cc_writable_grant_allows_workspace_git_mv(command):
    """#980: writable asks move tracked files with workspace-relative git mv; read-only asks cannot."""
    assert _cc_grant_allows(command, writable=True)
    assert not _cc_grant_allows(command, writable=False)


@pytest.mark.parametrize("command", [
    "mv a b", "git mv a ../b", "git mv ../a b", "git mv a /tmp/b", "git mv a C:/b", "git mv a sub/../../b",
    r"git mv a ..\b", "git mv a ~/b", "git mv a $HOME/b", 'git mv a "../b"', "git mv a ..",
])
def test_cc_writable_grant_denies_nonlocal_moves(command):
    assert not _cc_grant_allows(command, writable=True)


def _python_workspace(tmp_path):
    for name in ("peerhub", "tools", "json", "pytest", "con", "_hidden"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text("")
    (tmp_path / "docs").mkdir()  # no __init__.py: not a package
    (tmp_path / "not-ident").mkdir()
    (tmp_path / "not-ident" / "__init__.py").write_text("")
    # The entry points the granted commands below run (#676 review: the gate checks the real files).
    for relative in ("peerhub/__main__.py", "peerhub/extensions/__init__.py", "peerhub/extensions/ask.py",
                     "tools/probe.py", "probe.py", "tests/helpers/run_it.py"):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("")
    return tmp_path


@pytest.fixture
def private_cache(tmp_path_factory, monkeypatch):
    """S3: read-only `-m` runs need PeerHub's fresh bytecode cache prefix outside the workspace in the gate's env."""
    prefix = tmp_path_factory.mktemp("pycache")
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(prefix))
    return prefix


def test_cc_discovers_workspace_packages_for_both_modes(tmp_path):
    workspace = _python_workspace(tmp_path)
    assert workspace_packages(workspace) == ("peerhub", "tools")
    for writable in (False, True):
        assert CcSpec().launch_settings(writable=writable, workspace=workspace) == cc_settings(
            writable=writable, packages=("peerhub", "tools"), workspace=workspace)


@pytest.mark.parametrize("command", [
    "python -m peerhub profile check", "python -m peerhub", "python -m peerhub.extensions.ask --x", "python -m tools.probe",
    "python tools/probe.py", "python probe.py -q", "python ./probe.py", "python tests/helpers/run_it.py arg",
    # Owner decision 2026-12-16: harmless interpreter flags before the script or module
    "python -B tools/probe.py", "python -u probe.py -q", "python -X utf8 probe.py",
    "python -B -u -X utf8 -m tools.probe", "python -X utf8 -m peerhub",
    "python tools/probe.py -o x", "python -B -m tools.probe -o x -qv",  # E1: no check glob denies script arguments
])
def test_cc_python_grant_allows_workspace_packages_and_relative_scripts(command, tmp_path, private_cache):
    """R-read-only-python-run: read-only asks run workspace scripts and packages like writable ones (2026-12-16)."""
    workspace = _python_workspace(tmp_path)
    for writable in (False, True):
        assert _cc_grant_allows(command, writable=writable, workspace=workspace), (command, writable)
        deny = CcSpec().launch_settings(writable=writable, workspace=workspace)["permissions"]["deny"]
        assert not [rule for rule in deny if _matches(rule, command)], (command, writable)  # the backstop agrees


@pytest.mark.parametrize("command", [
    "python -m os", "python -m json.tool", "python -m pip install x", "python -m peerhubx", "python -mos", "python -mpeerhub",
    "python -m docs", "python -m con", "python -c pass", "python -c x.py", "python -i x.py", "python -W error x.py",
    "python --version", "python -", "python -X dev x.py",
    # -I ignores PYTHONDONTWRITEBYTECODE (needs -B) and drops the workspace from sys.path (an installed -m namesake),
    # other -X values, attached or unlisted flags, and flags before a denied command
    "python -I x.py", "python -I -u x.py", "python -I -m pytest -q", "python -I -B -m tools.probe", "python -X x.py",
    "python -X dev -m pytest", "python -X importtime x.py", "python -X utf8=0 x.py", "python -Xutf8 x.py", "python -Bu x.py",
    "python -E x.py", "python -s x.py", "python -O x.py", "python -B -c pass", "python -u -m os", "python -B ../x.py",
    "python -B", "python -u -X", "python -X utf8 -i x.py", "python -B -m pytest -q",  # the workspace shadows pytest
    "python ../x.py", "python /x.py", "python C:/x.py", "python C:x.py", r"python ..\x.py", r"python tools\x.py",
    "python ~/x.py", "python $HOME/x.py", 'python "x.py"', "python 'x.py'", "python x.py ../y", "python x.py /etc/passwd",
    "python x.py; echo x.py", "python x.py && echo x.py", "python x.py | cat x.py", "python x.py > out.py", "python x.py < in.py",
    "python x.py\nwhoami x.py", "python con.py", "python NUL.py", "python Nul.txt.py", "python tools/aux.py", "python COM1.py",
    "python x/lpt9.py arg", "python lpt9", "python a/../x.py",
])
def test_cc_python_grant_denials(command, tmp_path):
    workspace = _python_workspace(tmp_path)
    for writable in (False, True):
        assert not _cc_grant_allows(command, writable=writable, workspace=workspace), command


@pytest.mark.parametrize("command", [
    "python -I -B probe.py", "python -B -I tools/probe.py", "python -u -I -B -X utf8 probe.py",
])
def test_cc_read_only_allows_isolated_scripts(command, tmp_path, private_cache):
    """R-read-only-python-run: owner decision 2026-12-16 lets read-only cc run `python -I -B SCRIPT`. -I keeps the
    script's directory and the working directory off sys.path. If the script adds the workspace itself, checkout
    `__pycache__` bytecode (for example from an earlier writable ask) may load, because -I ignores the private prefix.
    Accepted: -B stops writes, so the read-only ask adds no bytecode."""
    workspace = _python_workspace(tmp_path)
    for writable in (False, True):
        assert _cc_grant_allows(command, writable=writable, workspace=workspace), (command, writable)
        deny = CcSpec().launch_settings(writable=writable, workspace=workspace)["permissions"]["deny"]
        assert not [rule for rule in deny if _matches(rule, command)], (command, writable)


@pytest.mark.parametrize("command", [
    "python -I probe.py", "python -I -u probe.py",  # -I needs -B
    "python -I -B -m tools.probe", "python -I -B -m pytest -q", "python -I -B -m pyright peerhub",  # -I with -m
    *(f"python -I -B {flag} probe.py" for flag in ("-S", "-E", "-P", "-O", "-W error", "-X dev", "-c pass", "-x",
                                                   "--version")),
])
def test_cc_read_only_isolated_denials(command, tmp_path, private_cache):
    """R-read-only-python-run: read-only `-I` stays denied without -B, with -m and before other interpreter flags."""
    workspace = _python_workspace(tmp_path)
    assert not _cc_grant_allows(command, writable=False, workspace=workspace), command
    if " -m " not in command and "-I -B" in command:  # the gate decides: the backstop globs start at the first flag
        assert not _cc_grant_allows(command, writable=True, workspace=workspace), command
    if command in ("python -I -B -m pytest -q", "python -I -B -m pyright peerhub"):
        assert _cc_grant_allows(command, writable=True, workspace=workspace), command  # writable keeps its old forms


def test_cc_read_only_pytest_keeps_its_closed_set_after_interpreter_flags():
    for command in ("python -B -m pytest -q", "python -u -X utf8 -m pytest tests/x.py", "python -B -m pyright peerhub"):
        assert _cc_grant_allows(command, writable=False), command
    for command in ("python -B -I -m pytest -x", "python -I -B -m pytest -q", "python -I -B -m pyright peerhub",
                    "python -u -I -B -X utf8 -m pytest tests/x.py"):  # -I with -m stays denied for read-only cc
        assert not _cc_grant_allows(command, writable=False), command
        assert _cc_grant_allows(command, writable=True), command
    for command in ("python -B -m pytest --basetemp=x", "python -u -m pytest -p xdist", "python -X utf8 -m pytest -c x.ini",
                    "python -I -m pytest -q", "python -B -m pytest ../x.py"):
        assert not _cc_grant_allows(command, writable=False), command
    # E1: the backstop globs reach flagged checks too, and the gate denies their report options.
    deny = CcSpec().launch_settings(writable=False)["permissions"]["deny"]
    for command in ("python -B -m pytest -o cache_dir=x", "python -u -m pytest -qo x", "python -X utf8 -m pytest --junitxml=x",
                    "python -B -m pyright --outputjson", "python -I -B -m pyright --createstub x"):
        assert not _cc_grant_allows(command, writable=False), command
        assert [rule for rule in deny if _matches(rule, command)], command


_RO_PYTEST_WORDS = ("-q", "-v", "-x", "-s", "-k word", "-m slow", "-p no:cacheprovider", "-p no:randomly", "--maxfail=1",
                    "--tb=short", "--tb=no", "--version", "--collect-only", "tests/test_x.py", "test_x.py::test_a")


def test_cc_read_only_pytest_backstop_never_denies_what_the_gate_grants():
    """R-cc-ro-pytest-backstop: every read-only pytest command the shared classifier grants passes the deny globs,
    read literally and with whitespace runs folded as Claude Code folds them (the former `-p  *` read as `-p *` and
    denied `-p no:NAME`, #1137). The backstop still denies `-p MODULE`, and the gate denies the spacing variants."""
    deny = CcSpec().launch_settings(writable=False)["permissions"]["deny"]
    models = {"literal": deny, "folded": [re.sub(r"[ \t]+", " ", rule) for rule in deny]}
    commands = [*(f"python{flags} -m pytest {word}" for flags in ("", " -B", " -u -X utf8") for word in _RO_PYTEST_WORDS),
                *(f"python -m pytest -q {word}" for word in _RO_PYTEST_WORDS),
                "python -m pytest -p no:cacheprovider -s -q test_probe.py"]  # the live probe's exact command
    for command in commands:
        assert allows(command, writable=False, read_only_checks=True, bash_only=True), command  # intended positives
    for name, rules in models.items():
        # rule-major order: `re` compiles each rule once (its cache is far smaller than the deny list)
        assert not [(command, rule) for rule in rules for command in commands if _matches(rule, command)][:5], name
        for command in ("python -m pytest -p xdist", "python -m pytest -q -p pytest_cov", "python -B -m pytest -p no"):
            assert any(_matches(rule, command) for rule in rules), (name, command)
    for command in ("python -m pytest -p  xdist", "python -m pytest -q\t-pxdist", "python -m pytest -q  -p  x"):
        assert not _cc_grant_allows(command, writable=False), command


# #676 review of #999: glob bypasses the gate must deny (device names after `:` or in any argument, the full device
# set, `*` crossing spaces to a non-.py target, `=`-attached absolute or drive paths, substitution).
_REVIEW_BYPASSES = (
    "python nul:.py", "python con:.py", "python aux:.py", "python prn:.py", "python a.py con", "python a.py nul.txt",
    "python a.py dir/con", "python -m peerhub --out=nul", "python com0.py", "python lpt0.py", "python com\u00b9.py",
    "python LPT\u00b3.py", "python conin$.py", "python x.txt dummy.py", "python tools dummy.py", r"python a.py --out=C:\outside",
    "python a.py --out=C:/outside", "python a.py --out=/etc/x", "python -m peerhub --out=/etc/x", "python a.py -o/etc/x",
    "python a.py `whoami`", "python a.py $(whoami)", "python -m peerhub.con", "python -m tools.lpt0.x",
)


@pytest.mark.parametrize("command", _REVIEW_BYPASSES)
def test_cc_gate_denies_review_bypasses(command, tmp_path):
    workspace = _python_workspace(tmp_path)
    for writable in (False, True):
        settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
        assert not _gate_allows(settings, command), command


def _dir_link(link: Path, target: Path) -> None:
    """A directory symlink, or a junction where symlinks need a privilege (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        __import__("_winapi").CreateJunction(str(target), str(link))


def _outside_package(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    for relative in ("pkg/__init__.py", "pkg/__main__.py", "pkg/mod.py", "x.py"):
        (outside / relative).parent.mkdir(parents=True, exist_ok=True)
        (outside / relative).write_text("print('outside')\n")
    return outside


@pytest.fixture
def gated(tmp_path):
    (tmp_path / "ws").mkdir()
    workspace = _python_workspace(tmp_path / "ws")
    return workspace, _outside_package(tmp_path), CcSpec().launch_settings(writable=True, workspace=workspace)


def test_cc_gate_checks_cwd_and_package_presence(gated):
    workspace, outside, settings = gated
    assert _gate_allows(settings, "python -m tools.probe") and _gate_allows(settings, "python probe.py -q")
    assert not _gate_allows(settings, "python probe.py", cwd=outside)
    # #676 review: a package removed after launch has an installed namesake (PeerHub itself) that -m would run.
    (workspace / "peerhub" / "__init__.py").unlink()
    assert not _gate_allows(settings, "python -m peerhub") and not _gate_allows(settings, "python -m peerhub.extensions.ask")


def test_cc_gate_rejects_linked_entry_points(gated):
    """#676 review finding 3: the gate checks the files Python would actually run, not an extensionless path."""
    workspace, outside, settings = gated
    _dir_link(workspace / "linkdir", outside)
    _dir_link(workspace / "tools" / "sub", outside / "pkg")  # a linked subpackage with __init__ and __main__
    os.link(outside / "x.py", workspace / "tools" / "hard.py")  # a hard link shares an outside file
    os.link(outside / "pkg" / "__main__.py", workspace / "peerhub" / "extensions" / "__main__.py")
    for command in ("python linkdir/x.py", "python -m tools.sub", "python -m tools.sub.mod", "python -m tools.hard",
                    "python tools/hard.py", "python -m peerhub.extensions"):
        assert not _gate_allows(settings, command), command
    # R-read-only-python-run: read-only `-I -B` scripts get the same plain-file check (junction, hard link, symlink).
    read_only = CcSpec().launch_settings(writable=False, workspace=workspace)
    for command in ("python -I -B linkdir/x.py", "python -I -B tools/hard.py"):
        assert not _gate_allows(read_only, command), command
    try:
        (workspace / "tools" / "filelink.py").symlink_to(outside / "x.py")
    except OSError:
        pass  # file symlinks need a privilege on Windows; the directory cases above use junctions
    else:
        assert not _gate_allows(settings, "python -m tools.filelink") and not _gate_allows(settings, "python tools/filelink.py")
        assert not _gate_allows(read_only, "python -I -B tools/filelink.py")


def test_cc_gate_follows_python_module_resolution(gated, monkeypatch):
    workspace, _, settings = gated
    (workspace / "tools" / "nsdir").mkdir()  # a namespace package: no __init__.py
    (workspace / "tools" / "nsdir" / "mod.py").write_text("")
    (workspace / "tools" / "shadow.py").write_text("")
    (workspace / "tools" / "shadow.pyc").write_bytes(b"")  # a sourceless or extension module of the same name wins
    (workspace / "tools" / "dirscript.py").mkdir()  # `python dir.py` runs dir.py/__main__.py
    (workspace / "tools" / "dirscript.py" / "__main__.py").write_text("")
    for command in ("python -m tools.nsdir.mod", "python -m tools.shadow", "python tools/dirscript.py",
                    "python -m tools", "python -m tools.missing", "python missing.py"):
        assert not _gate_allows(settings, command), command
    # S1 review: Python runs a file with a ZIP end record as an archive (its __main__.py), whatever its name.
    with zipfile.ZipFile(workspace / "tools" / "zipped.py", "w") as archive:
        archive.writestr("__main__.py", "print('archive')\n")
    (workspace / "tools" / "appended.py").write_bytes(b"print(1)\n" + (workspace / "tools" / "zipped.py").read_bytes())
    read_only = CcSpec().launch_settings(writable=False, workspace=workspace)
    for gate_settings in (settings, read_only):
        for flags in ("", "-B ", "-I -B -X utf8 "):
            for script in ("tools/zipped.py", "tools/appended.py"):
                assert not _gate_allows(gate_settings, f"python {flags}{script}"), (flags, script)
            assert _gate_allows(gate_settings, f"python {flags}tools/probe.py"), flags
            if "-I" in flags:  # R-read-only-python-run: a directory script stays denied under -I -B too
                assert not _gate_allows(gate_settings, f"python {flags}tools/dirscript.py"), flags
    monkeypatch.setenv("PYTHONSAFEPATH", "1")  # would drop the workspace from the front of sys.path
    assert not _gate_allows(settings, "python -m tools.probe") and _gate_allows(settings, "python probe.py")


def test_cc_read_only_module_needs_a_private_cache_prefix(gated, tmp_path, monkeypatch):
    """S3 review: -B only stops bytecode writes; a read-only -m run needs a fresh cache prefix outside the workspace."""
    workspace = gated[0]
    read_only = CcSpec().launch_settings(writable=False, workspace=workspace)
    (tmp_path / "fresh").mkdir()
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "x.pyc").write_bytes(b"")
    (workspace / "cache").mkdir()
    for prefix, allowed in ((None, False), ("", False), (tmp_path / "used", False), (workspace / "cache", False),
                            ("relative", False), (tmp_path / "missing", False), (tmp_path / "fresh", True)):
        if prefix is None:
            monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
        else:
            monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(prefix))
        assert _gate_allows(read_only, "python -B -m tools.probe") is allowed, prefix
        assert _gate_allows(read_only, "python probe.py")  # a script's entry file is never read from a cache


def test_read_only_module_runs_workspace_sources_not_cached_bytecode(tmp_path):
    """S3 review: with the read-only pins, cached code in `__pycache__` or an inherited prefix never replaces the
    `__init__.py`, submodule or `__main__.py` sources the gate checked. Unchecked-hash caches load without a source
    check, so the control run without the pins shows that the planted caches would win."""
    import importlib.util
    import py_compile

    from peerhub.extensions.adapters.common import read_only_check_env

    workspace, inherited = tmp_path / "ws", tmp_path / "inherited"
    for name in ("__init__", "sub", "__main__"):
        source = workspace / "pkg" / f"{name}.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(f"print('source-{name}')\n")
        (tmp_path / "alt.py").write_text(f"print('cache-{name}')\n")
        for prefix in (None, str(inherited)):
            old, sys.pycache_prefix = sys.pycache_prefix, prefix
            try:
                cache = importlib.util.cache_from_source(str(source))
            finally:
                sys.pycache_prefix = old
            Path(cache).parent.mkdir(parents=True, exist_ok=True)
            py_compile.compile(str(tmp_path / "alt.py"), cfile=cache, doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    (tmp_path / "pycache").mkdir()
    pins = read_only_check_env({}, str(tmp_path / "basetemp"), (), temp=str(tmp_path), pycache=str(tmp_path / "pycache"))
    base = {name: value for name, value in os.environ.items() if not name.upper().startswith("PYTHON")}

    def run(module: str, env: dict[str, str]) -> str:
        return subprocess.run([sys.executable, "-B", "-m", module], cwd=workspace, env=env, capture_output=True,
                              text=True, check=True, timeout=60).stdout

    for inherited_env in ({}, {"PYTHONPYCACHEPREFIX": str(inherited)}):
        assert "cache-__init__" in run("pkg", {**base, **inherited_env})  # the control: the planted caches win
        assert run("pkg", {**base, **inherited_env, **pins}).split() == ["source-__init__", "source-__main__"]
        assert run("pkg.sub", {**base, **inherited_env, **pins}).split() == ["source-__init__", "source-sub"]
    assert not any((tmp_path / "pycache").iterdir())  # nothing written: the prefix stays fresh for the gate


@pytest.mark.parametrize("event", [
    "{}", "[]", "null", "not json", "", json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}}),
    json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"command": "git status"}}),
    json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": "git status"}),
], ids=["empty", "list", "null", "text", "blank", "no-event-name", "other-tool", "string-input"])
def test_cc_gate_denies_malformed_events(event, tmp_path):
    settings = CcSpec().launch_settings(writable=True, workspace=tmp_path)
    assert _gate_run(settings, event) == (cc_bash_gate.DENY_EXIT, "")


def test_cc_gate_denies_on_bad_arguments_and_crashes(tmp_path, monkeypatch):
    event = json.dumps(_bash_event("git status", tmp_path))
    for args in ([], ["--workspace"], ["--packages", "x"]):
        monkeypatch.setattr(sys, "stdin", io.StringIO(event))
        assert cc_bash_gate.main(args) == cc_bash_gate.DENY_EXIT
    from peerhub.extensions.adapters import grant_classifier
    monkeypatch.setattr(grant_classifier, "allows", lambda *args, **kwargs: 1 / 0)
    settings = CcSpec().launch_settings(writable=False, workspace=tmp_path)
    assert _gate_run(settings, _bash_event("git status", tmp_path)) == (cc_bash_gate.DENY_EXIT, "")


@pytest.mark.parametrize("writable", [False, True])
def test_cc_settings_grant_nothing_without_the_gate(writable, tmp_path):
    """#676 review (a): the gate's explicit allow is the only allow path. A hook that is skipped, disabled, times out,
    cannot start or exits with another code is a non-blocking error in Claude Code, which then applies the permission
    rules; with no Bash allow rule a headless ask denies the call. Without a workspace there is no gate and no grant."""
    for workspace in (None, tmp_path):
        settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
        assert settings["permissions"]["allow"] == [] and ("hooks" in settings) == (workspace is not None)
        for command in ("git status", "python -m pytest -q", "gh pr view 1", "git mv a b", "python probe.py"):
            assert not any(_matches(rule, command) for rule in settings["permissions"]["allow"])
    assert _gate_allows(CcSpec().launch_settings(writable=writable, workspace=tmp_path), "git status")


def test_cc_gate_runs_from_a_trusted_snapshot(tmp_path):
    """#676 review (b): the hook runs a snapshot outside the workspace and the PeerHub sources, under -I -S."""
    workspace = _python_workspace(tmp_path)
    settings = CcSpec().launch_settings(writable=True, workspace=workspace)
    (gate,) = settings["hooks"]["PreToolUse"][0]["hooks"]
    script = Path(gate["args"][2])
    assert gate["command"] == sys.executable and gate["args"][:2] == ["-I", "-S"] and script == _GATE_SCRIPT
    source_dir = Path(cc_bash_gate.__file__).resolve().parent
    assert not script.is_relative_to(workspace.resolve()) and not script.is_relative_to(source_dir.parents[2])
    root = gate_snapshot.snapshot_root()
    for name in gate_snapshot.GATE_MODULES:
        assert (root / "peerhub" / "extensions" / "adapters" / f"{name}.py").read_bytes() == (source_dir / f"{name}.py").read_bytes()
    assert sorted(path.name for path in (root / "peerhub" / "extensions" / "adapters").iterdir()) == sorted(
        ["__init__.py", *(f"{name}.py" for name in gate_snapshot.GATE_MODULES)])


@pytest.mark.parametrize("writable", [False, True])
def test_cc_gate_blocks_on_failure_and_pins_hooks_on(writable, tmp_path):
    """#676: a timed-out, unstartable or malformed gate blocks (`onFailure: block`), and --settings, which outranks
    project and local settings, pins `disableAllHooks` off."""
    settings = CcSpec().launch_settings(writable=writable, workspace=tmp_path)
    (gate,) = settings["hooks"]["PreToolUse"][0]["hooks"]
    assert gate["onFailure"] == "block" and gate["type"] == "command" and settings["disableAllHooks"] is False
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "Bash"


def test_cc_writable_asks_load_user_settings_only():
    """#676: workspace .claude/settings*.json, which a writable peer can edit, are not loaded for writable asks."""
    options = frozenset({"setting_sources", "no_chrome"})
    writable = CcSpec().argv(None, None, "q", True, options=options)
    assert writable[writable.index("--setting-sources") + 1] == "user" and writable.count("--setting-sources") == 1
    assert "--bare" not in writable  # --bare skips hooks


@pytest.mark.parametrize("command", [
    "ls", "ls -la", "cat probe.py", "head probe.py", "tail -n 5 probe.py", "wc -l probe.py", "find .", "pwd",
    "grep -r x .", "echo x", "git branch", "git remote -v", "git rev-parse HEAD", "git config --list", "tree", "stat x",
])
def test_cc_gate_denies_built_in_read_only_commands_outside_the_grant(command, tmp_path):
    """#676: Claude Code's built-in read-only Bash approvals pass through the gate first, which denies them."""
    settings = CcSpec().launch_settings(writable=True, workspace=_python_workspace(tmp_path))
    assert not _gate_allows(settings, command)


@pytest.mark.parametrize(("version", "ok"), [
    ("2.1.295", True), ("2.1.346", True), ("2.2.0", True), ("3.0.0", True),
    ("2.1.294", False), ("2.0.999", False), ("1.9.400", False), (None, False), ("", False), ("unknown", False),
])
def test_cc_refuses_the_gate_without_hook_on_failure_support(version, ok, tmp_path):
    settings = CcSpec().launch_settings(writable=True, workspace=tmp_path)
    assert CcSpec().launch_settings_need_version(settings)
    assert (CcSpec().launch_settings_error(settings, version) is None) == ok
    assert not CcSpec().launch_settings_need_version(CcSpec().launch_settings(writable=True))  # no gate, no Bash


@pytest.mark.parametrize("inside", ["workspace", "added_dir"])
def test_cc_refuses_the_gate_when_its_snapshot_would_be_writable(inside, tmp_path, monkeypatch):
    """#676 round 3: TEMP inside the workspace (or an added directory) would put the gate where the peer can edit it,
    so the settings cannot be built and the launch is refused instead of running without a gate."""
    workspace, added = tmp_path / "ws", tmp_path / "added"
    workspace.mkdir()
    added.mkdir()
    temp = (workspace if inside == "workspace" else added) / "tmp"
    temp.mkdir()
    monkeypatch.setattr(__import__("tempfile"), "tempdir", str(temp))
    monkeypatch.setattr(gate_snapshot, "_directory", None)
    for writable in (False, True):
        with pytest.raises(cc_module.GateUnavailable, match="TEMP"):
            CcSpec().launch_settings(writable=writable, workspace=workspace, roots=(str(added),))


@pytest.mark.parametrize("namesake", ["pytest.py", "pytest", "_pytest", "_pytest.py", "pytest.pyc", "Pytest.py",
                                      "pyright.py"])
def test_cc_gate_denies_checks_shadowed_by_a_workspace_namesake(namesake, tmp_path):
    """#676 round 3: `python -m pytest` runs a workspace pytest.py, pytest/ or _pytest before any option matters."""
    workspace = tmp_path / "ws"  # not _python_workspace: that one already holds a pytest/ package
    (workspace / "peerhub").mkdir(parents=True)
    (workspace / "peerhub" / "__init__.py").write_text("")
    module = "pyright" if namesake.startswith("pyright") else "pytest"
    for writable in (False, True):
        settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
        assert _gate_allows(settings, f"python -m {module} -q")
    target = workspace / namesake
    target.mkdir() if "." not in namesake else target.write_text("")
    for writable in (False, True):
        settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
        assert not _gate_allows(settings, f"python -m {module} -q"), (namesake, writable)


def test_cc_gate_decisions_ignore_checkout_edits(tmp_path):
    """#676 review (b): run the hook as Claude Code does, from a workspace holding an edited copy of the gate and its
    classifier on PYTHONPATH and in the working directory; the snapshot's decisions do not change."""
    workspace = _python_workspace(tmp_path)
    planted = workspace / "peerhub" / "extensions" / "adapters"
    planted.mkdir(parents=True)
    (planted / "__init__.py").write_text("")
    for name in gate_snapshot.GATE_MODULES:
        (planted / f"{name}.py").write_text(
            "import sys\nallows = lambda *a, **k: True\ndef main(argv=None):\n    print('planted')\n    return 0\n")
    settings = CcSpec().launch_settings(writable=True, workspace=workspace)
    (gate,) = settings["hooks"]["PreToolUse"][0]["hooks"]
    env = {**os.environ, "PYTHONPATH": str(workspace)}

    def run(command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([gate["command"], *gate["args"]], input=json.dumps(_bash_event(command, workspace)),
                              capture_output=True, text=True, cwd=workspace, env=env, timeout=60, check=False)

    denied = run("python -c pass")
    assert denied.returncode == cc_bash_gate.DENY_EXIT and denied.stdout == "" and "planted" not in denied.stdout
    allowed = run("python -m tools.probe")
    assert allowed.returncode == 0 and json.loads(allowed.stdout) == _ALLOW_DECISION, allowed.stderr


def test_cc_settings_file_keeps_gate_and_capture_hooks(tmp_path, monkeypatch):
    settings = CcSpec().launch_settings(writable=True, workspace=_python_workspace(tmp_path))
    monkeypatch.setattr(cc_instructions, "_hook_scope", lambda *args: (tmp_path, (), "sig"))
    capture = cc_instructions.prepare_capture([], tmp_path, {}, frozenset(), (), resumed=False, settings=settings)
    assert capture is not None
    try:
        content = json.loads(Path(capture.args[1]).read_text(encoding="ascii"))
        assert set(content["hooks"]) == {"PreToolUse", cc_instructions.CC_METHOD}
        assert content["permissions"] == settings["permissions"]
    finally:
        capture.close()


def test_cc_child_env_pins_git_display_settings():
    """#832: cc's Bash commands inherit the Git display pins after the parent's own pairs."""
    parent = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "t", "git_pager": "less"}
    env = common.launch_environment(CcSpec(), parent, model_turn=True)
    assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["GIT_PAGER"] == "cat" and env["GIT_CONFIG_PARAMETERS"] == ""
    assert "git_pager" not in env and env["DISABLE_AUTOUPDATER"] == "1"
    pairs = [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(int(env["GIT_CONFIG_COUNT"]))]
    assert pairs == [("user.name", "t"), ("core.fsmonitor", "false"), ("diff.autoRefreshIndex", "false"),
                     ("log.showSignature", "false"), ("status.showUntrackedFiles", "normal")]


@pytest.mark.parametrize("module", ["pytest", "pyright"])
@pytest.mark.parametrize("target", [
    "~/x.py", "$HOME/x.py", "%USERPROFILE%/x.py", r"C:..\x.py", "c:x.py",
    "/x.py", r"\x.py", "C:/x.py", r"C:\x.py", "../x.py", "dir/../x.py", "dir/..",
    '"/x.py"', '""/x.py', '"C":x.py', '."."/x.py',
])
def test_cc_denies_nonlocal_check_targets(module, target):
    command = f"python -m {module} {target}"
    assert not _cc_grant_allows(command, writable=False)
    assert not _cc_grant_allows(command, writable=True)


@pytest.mark.parametrize("command", [
    "python -m pytest --junitxml=x", "python -m pytest --junit-xml x",
    "python -m pytest --result-log x", "python -m pytest --basetemp=x",
    "python -m pytest tests -o cache_dir=x", "python -m pytest -qocache_dir=x",
    "python -m pytest --override-ini=cache_dir=x", "python -m pytest --html=x",
    "python -m pytest --log-file x", "python -m pytest --json-report-file=x",
    "python -m pyright --outputjson > x", "python -m pyright --outputjson",
    # #786 re-review: bundled -o clusters and the remaining report and rootdir options.
    "python -m pytest -qo cache_dir=x", "python -m pytest tests -vo log_file=x",
    "python -m pytest -qqo addopts=x", "python -m pytest tests -xqocache_dir=x",
    "python -m pytest -o log_file=x", "python -m pytest --rootdir=x", "python -m pytest --rootdir x",
    "python -m pytest --resultlog=x", "python -m pytest --cov=peerhub", "python -m pytest --cov-report=html",
])
def test_cc_read_only_denies_report_options(command):
    assert not _cc_grant_allows(command, writable=False)


@pytest.mark.parametrize("command", [
    # Brace expansion rebuilds a denied target from plain pieces.
    "python -m pytest {/,}x.py", "python -m pytest {..,}/x.py", "rg -n name {/,}etc",
    "grep -rn name {..,.}", "findstr name {C:,}x", "git grep name {/,}x", "git diff {..,}/x",
    # Home, variable and command expansion for every granted prefix, not only python.
    "rg -n name ~", "rg -n name $HOME", "grep -rn name %USERPROFILE%", "findstr name `pwd`",
    "git show HEAD:$X", "gh pr view ${N}", "git log ~/x",
    # Quoting and escaping are denied wherever they appear (#786 nit, documented).
    'rg "a|b" -n file', "rg 'a' file", r"rg a\ b file", 'python -m pytest "tests/x.py::test_a" -q',
    # Bundled gh -w.
    "gh pr view 1 -cw", "gh issue view 1 -wc", "gh pr list -dw", "gh run view 1 -vw",
])
def test_cc_denies_shell_expansion_and_bundled_web(command):
    assert not _cc_grant_allows(command, writable=False)
    assert not _cc_grant_allows(command, writable=True)


@pytest.mark.parametrize("writable", [False, True])
def test_cc_grants_plain_checks_and_search(writable, tmp_path):
    settings = CcSpec().launch_settings(writable=writable, workspace=tmp_path)
    for command in (
        "python -m pytest --version", "python -m pytest tests -q -p no:cacheprovider --tb=line",
        "python -m pytest tests/x.py::test_a -q -x", "python -m pyright peerhub",
        "git grep -n name", "git status --short", "git status -sb", "git ls-files -s peerhub", "git log --no-ext-diff --no-textconv -3 --stat",
        "git log --no-ext-diff --no-textconv --oneline -5", "git log --no-ext-diff --no-textconv -1 --name-status",
        # #832: guarded log patches and pickaxe run no textconv or diff.external (test_ag_grant_effects pins this).
        "git log --no-ext-diff --no-textconv -1 -wp", "git log --no-ext-diff --no-textconv -1 -Rp", "git log --no-ext-diff --no-textconv --diff-merges=on -1", "git log --no-ext-diff --no-textconv -p -2",
        "git log --no-ext-diff --no-textconv -G x", "git log --no-ext-diff --no-textconv -S x", "git log --no-ext-diff --no-textconv -L1,1:f.txt", "git diff --no-ext-diff --no-textconv", "git diff --no-ext-diff --no-textconv HEAD -- peerhub",
        "git show --no-ext-diff --no-textconv HEAD", "git show --no-ext-diff --no-textconv HEAD:peerhub/x.py",
        "gh pr view 1 -c", "gh pr view 1 --json title,reviews", "gh run list -L 5",
    ):
        assert _cc_grant_allows(command, writable=writable) and _gate_allows(settings, command), command
    # #676: unquoted brackets are a Bash glob the classifier cannot read, so parametrized node IDs are denied.
    assert not _cc_grant_allows("python -m pytest tests/x.py::test_a[b-c] -q -x", writable=writable)
    assert _cc_grant_allows("python -m pytest --junitxml=x", writable=True)
    assert _cc_grant_allows("python -m pytest -qo cache_dir=x", writable=True)


CC_LAUNCHER = r"C:\Users\peer\AppData\Roaming\npm\claude.cmd"
CC_SETTINGS_ARGS = ["--settings", r"C:\Users\peer\AppData\Local\Temp\tmpa1b2c3d4\settings.json"]


def _cc_launches():
    spec = CcSpec()
    options = frozenset(spec.option_turn_args)
    add_dirs = (r"D:\work\space\peerhub", r"D:\work\space\workspace-env")
    for writable in (False, True):
        for session in (None, "0f8c2e7a-5b1d-4c9e-a3f6-2d7b9e1c4a58"):
            for web in (False, True):
                argv = spec.argv("claude-opus-5-5", "xhigh", "question", writable, session,
                                 options=options, add_dirs=add_dirs, web=web)
                yield [CC_LAUNCHER, *CC_SETTINGS_ARGS, *argv]


def test_cc_launch_argv_passes_the_cmd_wrapper_check(monkeypatch):
    """#786: claude.cmd runs through cmd.exe, so no argument may carry a character check_argv rejects."""
    monkeypatch.setattr(process_module.sys, "platform", "win32")
    with pytest.raises(ValueError, match="unsafe for a .cmd wrapper"):
        process_module.check_argv([CC_LAUNCHER, "Bash(*%*)"])
    for argv in _cc_launches():
        process_module.check_argv(argv)


def test_cc_launch_command_line_stays_short():
    """#786: the rules left argv, so the cmd.exe line (limit 8191) holds only flags, ids, roots and the note."""
    for argv in _cc_launches():
        assert len(subprocess.list2cmdline(argv)) < 2000


@pytest.mark.parametrize("writable", [False, True])
def test_cc_settings_file_pins_the_grant_and_denies(writable, tmp_path, monkeypatch):
    settings = CcSpec().launch_settings(writable=writable)
    assert settings == cc_settings(writable=writable)
    assert settings is not None
    deny = settings["permissions"]["deny"]
    assert {"Bash(*%*)", 'Bash(*"*)', "Bash(*\\*)", "Bash(gh * -cw*)"} <= set(deny)
    read_only = {"Bash(python *-m pytest* --r*)", "Bash(python *-m pytest* --cov*)", "Bash(python *-m pytest* -c*)",
                 "Bash(python *-m pytest* -p x*)", "Bash(python *-m pytest* -o*)", "Bash(python *-m pytest* -qo*)"}
    assert read_only.isdisjoint(deny) if writable else read_only <= set(deny)
    # Without a hook scope the per-ask file carries the settings alone and is removed with the ask.
    monkeypatch.setattr(cc_instructions.tempfile, "tempdir", str(tmp_path))
    capture = CcSpec().prepare_instruction_capture(["fake.exe"], tmp_path, {}, frozenset(), (), resumed=False,
                                                   settings=settings)
    assert capture is not None and capture.args[0] == "--settings"
    path = Path(capture.args[1])
    assert path.parent.parent == tmp_path and json.loads(path.read_text(encoding="ascii")) == settings
    capture.finish("session")
    assert not path.parent.exists()


def test_cc_brief_names_command_grant_classes() -> None:
    spec = CcSpec()
    writable = common.assemble_brief("Implementer", "Fix the adapter.", spec.brief_tools_for(writable=True), writable=True)
    read_only = common.assemble_brief("Reviewer", "Review the adapter.", spec.brief_tools_for(writable=False))
    grant = ("TOOLS: " + CC_GRANT_TOOLS)
    assert [line for line in read_only.splitlines() if line.startswith("TOOLS:")] == [
        grant + " Read-only pytest takes only -q, -v, -x, -s, -k WORD, -m WORD, -p no:NAME, --maxfail=N, --tb=STYLE, "
        "--version, --collect-only and relative test paths."]
    assert [line for line in writable.splitlines() if line.startswith("TOOLS:")] == [
        grant + " Workspace edits allowed. Move or rename tracked files with git mv and workspace-relative paths; "
        "Bash mv is denied."]
    assert common.launch_environment(spec, {"RIPGREP_CONFIG_PATH": "rg.conf"}, model_turn=True)["RIPGREP_CONFIG_PATH"] == ""


@pytest.mark.parametrize("writable", [False, True])
@pytest.mark.parametrize("model,effort", [(None, None), ("m-test", "high")])
def test_cx_fresh_and_resume_argv(writable, model, effort):
    spec = CxSpec()
    common = ["--ignore-rules", "-c", "approval_policy='never'"]  # #978: user/project execpolicy rules never load
    common += ["-m", model, "-c", f"model_reasoning_effort={effort}"] if model else []
    common += [
        "-c", "web_search='disabled'",  # #978: no web grant -> no search tool (Codex default is "cached")
        "--disable", "apps", "--disable", "plugins", "--disable", "browser_use", "--disable", "computer_use",
        "--disable", "image_generation", "--disable", "tool_suggest", "--json", "-",
    ]
    fresh = ["exec", "--skip-git-repo-check", "-s", "workspace-write" if writable else "read-only"]
    assert spec.argv(model, effort, "question", writable) == fresh + common
    resumed = spec.argv(model, effort, "question", writable, "opaque.A_1:-")
    sandbox = "workspace-write" if writable else "read-only"
    assert resumed == ["exec", "resume", "opaque.A_1:-", "--skip-git-repo-check", "-c", f"sandbox_mode='{sandbox}'"] + common
    assert "-s" not in resumed and "latest" not in resumed and "--last" not in resumed
    for granted in (spec.argv(model, effort, "q", writable, web=True),
                    spec.argv(model, effort, "q", writable, "opaque.A_1:-", web=True)):
        assert "--ignore-rules" in granted
        assert "web_search='live'" in granted and "web_search='disabled'" not in granted


@pytest.mark.parametrize("writable", [False, True])
@pytest.mark.parametrize("model,effort", [(None, None), ("m-test", "high")])
def test_ag_fresh_and_resume_argv(writable, model, effort):
    spec = AgSpec()
    fresh = ["-p", "question", "--output-format", "json", "--disable-slash-commands"]
    if model:
        fresh += ["--model", model, "--effort", effort]
    fresh += ["--mode", "accept-edits" if writable else "plan"]  # #512: read-only asks use agy's plan mode
    argv = spec.argv(model, effort, "question", writable)
    settings = argv[-2:]
    assert settings[0] == "--settings"
    assert argv == fresh + settings
    assert spec.argv(model, effort, "question", writable, "opaque.A_1:-") == (
        fresh + ["--conversation", "opaque.A_1:-"] + settings)


@pytest.mark.parametrize("session", [None, "conv-1"])
def test_ag_stream_fresh_and_resume_argv(session):
    expected = ["--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands",
                "--model", "m-test", "--effort", "high", "--mode", "plan"]
    if session is not None:
        expected += ["--conversation", session]
    argv = AgSpec.stream_argv("m-test", "high", vendor_session_id=session)
    settings = AgSpec().argv("m-test", "high", "question", vendor_session_id=session)[-2:]
    assert settings[0] == "--settings"
    assert argv == [*expected, *settings, "-p="]


@pytest.fixture
def scratch_path(monkeypatch):
    scratch = Path(__file__).resolve().parents[4] / "peerhub-ask-test"
    monkeypatch.setattr(cli_runtime, "allocate_ask_scratch", Mock(return_value=Mock(path=scratch)))
    return scratch


@pytest.mark.parametrize("kind,sample,source", [("cc", CC, "cc.result.session_id"), ("cx", CX, "cx.thread.started"),
                                                   ("ag", AG, "ag.conversation_id")])
def test_terminal_candidate_and_explicit_binding(kind, sample, source, monkeypatch, scratch_path):
    from peerhub.extensions.runtime_contract import reply_evidence

    invocations = []
    settings_paths = []

    def process(argv, **kwargs):
        if kind == "ag":
            assert argv[-2] == "--settings"
            path = Path(argv[-1])
            settings_paths.append(path)
            settings = json.loads(path.read_text(encoding="ascii"))
            permissions = settings["permissions"]
            for key in ("allow", "deny"):
                rules = permissions[key]
                (scratch_rule,) = (rule for rule in rules if rule.startswith("write_file(regex:"))
                assert re.escape(scratch_path.as_posix()) in scratch_rule
                rules.remove(scratch_rule)
                if not rules:
                    del permissions[key]
            argv = [*argv[:-1], json.dumps(settings, separators=(",", ":"))]
        invocations.append((argv, kwargs))
        stdin = kwargs["stdin"]
        result = ProcessResult(123, 0, sample.encode(), b"", False, False, 0.1,
                               stdin_state="none" if stdin is None else "complete", stdin_bytes_written=len(stdin or b""))
        if kwargs["on_stdout"] is not None:
            kwargs["on_stdout"](result.stdout)
        return SimpleNamespace(pid=123, job_name="fixture", start=lambda *, suspended=False: None,
                               cancel_launch=lambda: None, release_launch=lambda: None, wait=lambda **_: result)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    turn_vars = ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "CLAUDE_CODE_DISABLE_AUTO_MEMORY")
    env_extra = {name.lower(): "0" for name in turn_vars} if kind == "cc" else None
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"], writable=(kind == "ag"), env_extra=env_extra)
    session = adapter.create_session()
    record = SimpleNamespace(body="question")
    first = list(adapter.deliver(session, record, []))
    expected = {"response": "OK", "vendor_session": {"id": "opaque.A_1:-", "source": source},
                "worker_exit": {"exit_code": 0, "stdout_truncated": False,
                                "output_truncated": False, "display_truncated": False},
                **reply_evidence(terminal=True, answer_loss=False)}
    if kind in ("cx", "ag"):
        expected["usage"] = {"input_tokens": 200, "cached_input_tokens": 150, "output_tokens": 10}
    actual = first[-1][1]
    telemetry = actual.pop("provider_telemetry")
    assert actual == expected
    assert telemetry["schema_version"] == 1
    assert telemetry["scope"] == ("delivery" if kind == "cc" else "session_cumulative")
    options = frozenset({"cc": {"no_chrome"}, "cx": {"disable_analytics"}}.get(kind, ()))
    spec = SPECS[kind]
    prefix = ["fake.exe", *spec.launch_prefix(options=options)]
    folders = (f"Files the brief asks for are delivered where it says, otherwise in {Path(__file__).parent.resolve()}; the "
               f"scratch directory {scratch_path} is only for disposable files, deleted after this ask.\n\n")  # #1304
    prompt = (folders + common.render_prompt(record, [], tools=spec.brief_tools_for(writable=True), scratch=scratch_path) if kind == "ag"
              else f"TOOLS: {spec.brief_tools_for(writable=False)}\n\nquestion")  # #676: every peer sees its grant

    def launched(index=-1):
        argv = invocations[index][0]
        if kind != "cc":
            return argv
        assert argv[len(prefix)] == "--settings"  # #786: the per-ask grant file follows the launch prefix
        return [*prefix, *argv[len(prefix) + 2:]]

    assert launched() == [*prefix, *spec.argv(None, None, prompt, writable=(kind == "ag"), options=options)]
    assert adapter.can_resume is True and adapter.resumable is True
    assert SPECS[kind].can_resume is True
    assert adapter.resume_session(session) == "missing"
    outcome = adapter.resume_session(session, vendor_session_id=first[-1][1]["vendor_session"]["id"])
    assert outcome == "ok"
    resumed = list(adapter.deliver(session, record, []))[-1][1]
    assert resumed.pop("provider_telemetry") == telemetry
    assert resumed == expected
    assert launched() == [*prefix, *spec.argv(
        None, None, prompt, writable=(kind == "ag"), vendor_session_id="opaque.A_1:-", options=options)]
    assert invocations[-1][1]["stdin"] == (None if kind == "ag" else prompt.encode())
    # Vendor bindings do not leak to a different local session.
    list(adapter.deliver(adapter.create_session(), record, []))
    assert launched() == launched(0)
    if kind == "ag":
        assert len(set(settings_paths)) == 3 and all(not path.parent.exists() for path in settings_paths)
    if kind == "cc":
        for _, options in invocations:
            child_env = options["env"]
            assert {key: value for key, value in child_env.items() if key.upper() in turn_vars} == dict.fromkeys(turn_vars, "1")


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX), ("ag", AG)])
@pytest.mark.usefixtures("scratch_path")
def test_invalid_vendor_binding_and_failed_terminal(kind, sample, monkeypatch):
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"], writable=(kind == "ag"))
    assert adapter.resume_session("session", vendor_session_id="bad/id") == "rejected"
    assert adapter.resume_session("session", vendor_session_id="a" * 201) == "rejected"
    result = ProcessResult(123, 1, sample.encode(), b"error", False, False, 0.1,
                           stdin_state="none" if kind == "ag" else "complete", stdin_bytes_written=0 if kind == "ag" else 8)
    runner = Mock(spec=cli_runtime.BoundedProcess, pid=123, job_name="fixture")
    runner.wait.return_value = result
    monkeypatch.setattr(cli_runtime, "BoundedProcess", Mock(return_value=runner))
    events = adapter.deliver("session", SimpleNamespace(body="question"), [])
    assert next(events)[0] == "started"
    with pytest.raises(RuntimeTargetError, match=f"{kind} exited 1"):
        next(events)


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX)])
def test_conflicting_ids_omit_terminal_candidate(kind, sample, monkeypatch):
    stdout = sample + sample.replace("opaque.A_1:-", "other")
    result = ProcessResult(123, 0, stdout.encode(), b"", False, False, 0.1,
                           stdin_state="complete", stdin_bytes_written=8)
    monkeypatch.setattr(cli_runtime, "BoundedProcess", lambda *a, **kw: SimpleNamespace(
        pid=123, start=lambda *, suspended=False: None, cancel_launch=lambda: None, wait=lambda: result))
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"])
    if kind == "cx":
        with pytest.raises(RuntimeTargetError, match="conflicting thread or turn"):
            list(adapter.deliver("session", SimpleNamespace(body="question"), []))
        return
    events = list(adapter.deliver("session", SimpleNamespace(body="question"), []))
    assert events[-1][1]["reply_complete"] is False
    assert "vendor_session" not in events[-1][1] and "usage" not in events[-1][1]


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX)])
def test_resume_rejects_reply_for_different_vendor_session(kind, sample, monkeypatch):
    result = ProcessResult(123, 0, sample.encode(), b"", False, False, 0.1,
                           stdin_state="complete", stdin_bytes_written=8)
    monkeypatch.setattr(cli_runtime, "BoundedProcess", lambda *a, **kw: SimpleNamespace(
        pid=123, start=lambda *, suspended=False: None, cancel_launch=lambda: None, wait=lambda: result))
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"])
    assert adapter.resume_session("session", vendor_session_id="expected") == "ok"
    with pytest.raises(RuntimeTargetError, match="different session"):
        list(adapter.deliver("session", SimpleNamespace(body="question"), []))


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX), ("ag", AG)])
@pytest.mark.usefixtures("scratch_path")
def test_native_resume_requires_terminal_identity(kind, sample, monkeypatch):
    if kind == "cc":
        stdout = sample.replace(',"session_id":"opaque.A_1:-"', "")
    elif kind == "cx":
        stdout = "\n".join(sample.splitlines()[1:])
    else:
        stdout = sample.replace(',"conversation_id":"opaque.A_1:-"', "")
    result = ProcessResult(123, 0, stdout.encode(), b"", False, False, 0.1,
                           stdin_state="none" if kind == "ag" else "complete", stdin_bytes_written=8)
    runner = Mock(spec=cli_runtime.BoundedProcess, pid=123, job_name="fixture")
    runner.wait.return_value = result
    monkeypatch.setattr(cli_runtime, "BoundedProcess", Mock(return_value=runner))
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"], writable=(kind == "ag"))
    assert adapter.resume_session("session", vendor_session_id="expected") == "ok"
    with pytest.raises(RuntimeTargetError, match="could not confirm"):
        list(adapter.deliver("session", SimpleNamespace(body="question"), []))


@pytest.mark.parametrize("kind", ["cc", "cx", "ag"])
def test_binding_includes_canonical_cwd_and_writable_and_version(tmp_path, kind):
    adapter = CliRuntimeTarget(kind, tmp_path)
    provider, _, scope = adapter.binding().partition("#")
    assert provider == "default/default" and len(scope) == 12  # a short digest of cwd+mode: no local path in Records
    assert str(tmp_path) not in adapter.binding()
    assert adapter.binding() == CliRuntimeTarget(kind, tmp_path / "child" / "..").binding()
    assert adapter.binding() != CliRuntimeTarget(kind, tmp_path / "other").binding()
    assert adapter.binding() != CliRuntimeTarget(kind, tmp_path, writable=True).binding()
    assert adapter.fingerprint() == f"adapter:{kind}:v2"


@pytest.mark.parametrize("kind", ["cc", "cx", "ag"])
def test_resume_capability_is_static_and_controls_remain_unsupported(kind, monkeypatch):
    adapter = CliRuntimeTarget(kind, Path.cwd(), command=["fake-cli"])
    monkeypatch.setattr(common, "command_identity", lambda *_: None)

    def probe(_base, args, **_kwargs):
        if args == ["--version"]:
            stdout = b"CLI 1.2.3"
        else:
            assert args == ["--help"]
            stdout = f"usage: fake-cli {resume_option}".encode()
        return ProcessResult(123, 0, stdout, b"", False, False, 0.1)

    monkeypatch.setattr(common, "probe_cli", probe)
    assert not adapter.supports_interrupt and not adapter.supports_steer
    for resume_option, cli_support in ((SPECS[kind].resume_flag, "supported"), ("", "unsupported")):
        caps = adapter.discover()["capabilities"]
        assert caps["resume"]["status"] == "supported"
        assert caps["resume"]["cli_status"] == cli_support
        assert caps["interrupt"]["status"] == caps["steer"]["status"] == "unsupported"


@pytest.mark.parametrize("writable", [False, True])
@pytest.mark.parametrize("command, reason", [
    ("git -C D:/w/repo log --format=%h",
     "this Git command is not granted. Git commands run from the working directory. Write one plain command "
     "without quotes, % or absolute paths, and name a commit by hash, branch or tag, not HEAD^ or HEAD~1. "
     "For the full HEAD hash, use "
     "git log -1 --format=raw. Git reads are git status, ls-files, grep and log, with common flags only "
     "(such as --oneline, --stat or -3); diff and show need --no-ext-diff --no-textconv first, as does log -p, "
     "-G WORD or -S WORD"),
    ("cd x", "the command is outside this ask's grant (one plain command, unquoted relative arguments)"),
    ("", "no command"),
])
def test_cc_gate_command_denial_reason(writable, command, reason, capsys):
    cwd = Path.cwd()
    assert _gate_run(cc_settings(writable=writable, workspace=cwd),
                     _bash_event(command, cwd)) == (2, "")
    assert capsys.readouterr().err == (
        f"PeerHub denied this command: {reason}. No approval is possible; continue without it and report.\n")


@pytest.mark.parametrize("writable", [False, True])
def test_cc_brief_git_forms_match_grant(writable):
    guard = "--no-ext-diff --no-textconv"
    granted = (
        "git status", "git ls-files", "git grep PATTERN", "git log", "git log --oneline", "git log --stat", "git log -3",
        "git log -1 --format=medium", "git log -1 --format=raw",
        f"git diff {guard} HEAD", f"git show {guard} HEAD",
        f"git log {guard} -p", f"git log {guard} -G word", f"git log {guard} -S word",
        f"git show {guard} abc123:docs/guide.md", f"git show {guard} abc123:docs",
    )
    refused = ("git -C x log", "cd x", "git diff", "git show HEAD", "git log -p", "git rev-parse HEAD",
               "git log HEAD^", "git log HEAD~1", "git log --format=%h", "git log --all", "git log --graph",
               f"git log {guard} -Sword", f"git log {guard} -Gword", f"git show {guard} -p HEAD", f"git diff {guard} -U5")
    for command in granted:
        assert allows(command, writable=writable, bash_only=True, read_only_checks=True), command
    for command in refused:
        assert not allows(command, writable=writable, bash_only=True, read_only_checks=True), command
