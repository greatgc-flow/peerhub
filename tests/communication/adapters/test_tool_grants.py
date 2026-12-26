"""Pin per-ask web grants and agy's command rules."""
from __future__ import annotations

import hashlib
import json
import tempfile
import re
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from uuid import uuid4

from peerhub.cli import ask_receipts
from peerhub.cli.app import main
from peerhub.core.store import IdempotencyConflictError
from peerhub.extensions import ask as ask_module, batch
from peerhub.extensions.adapters import SPECS, CliRuntimeTarget, ag, cli_runtime
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.cc import CcSpec
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.runtime_contract import PrespawnError
from tests.communication.adapters.conftest import FAKE
from tests.communication.adapters.test_native_resume_adapters import (
    CC_BASE_DENY, CC_PYTHON_DENY, CC_QUOTE_DENY, CC_READ_ONLY_DENY, CX,
)
from tests.communication.helpers import READ_ONLY_HOST

WORKSPACE = Path(__file__).parent


@pytest.mark.parametrize("session", [None, "prior"])
@pytest.mark.parametrize("web", [False, True])
def test_cli_web_argv(session, web):
    cx = SPECS["cx"].argv(None, None, "research", vendor_session_id=session, web=web)
    live = "web_search='live'"
    assert (live in cx) == web
    if web:
        assert cx[cx.index(live) - 1] == "-c"
    assert ("resume" in cx) == (session is not None)
    assert ("sandbox_mode='read-only'" if session else "read-only") in cx

    cc = SPECS["cc"].argv(None, None, "research", vendor_session_id=session, web=web)
    assert cc.count("--allowedTools") == (1 if web else 0) and "--disallowedTools" not in cc
    allowed = cc[cc.index("--allowedTools") + 1:cc.index("--append-system-prompt")] if web else []
    assert allowed == (["WebSearch", "WebFetch"] if web else [])
    # #676: no Bash allow rule; the per-ask PreToolUse gate is the only allow path.
    assert SPECS["cc"].launch_settings(writable=False)["permissions"]["allow"] == []

    for argv in (AgSpec().argv(None, None, "research", vendor_session_id=session, web=web),
                 AgSpec.stream_argv(None, None, vendor_session_id=session, web=web)):
        assert argv[argv.index("--mode") + 1] == "plan"
        assert argv.count("--settings") == 1
        rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
        assert [rule for rule in rules if not rule.startswith("command(")] == (
            ["read_file(*)"] + (["read_url(*)"] if web else [])
        )


@pytest.mark.parametrize(("peer", "options", "hint"), [
    ("cx", ["--writable"], "Remove --writable"),
    ("cc", ["--writable"], "Remove --writable"),
    ("ag", ["--writable"], "Remove --writable"),
    ("ca", [], "Remove --web"),
    ("oa", [], "Remove --web"),
    ("ga", [], "Remove --web"),
])
def test_web_refused_before_launch(monkeypatch, capsys, peer, options, hint):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid web grant reached a launch")

    monkeypatch.setattr(ask_module, "CliRuntimeTarget", unexpected)
    if peer in ask_module.API_TARGETS:
        monkeypatch.setitem(ask_module.API_TARGETS, peer, unexpected)
    db = WORKSPACE / "unused-web-grant.db"
    assert main(["--db", str(db), "ask", peer, "research", "--web", "--json", *options]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["error"]["code"] == "invalid_web_grant"
    assert hint in result["error"]["message"]
    assert not db.exists()


@pytest.mark.parametrize("session", [None, "prior"])
def test_ag_read_only_denies_file_writes(monkeypatch, session):
    user_denies = ["read_file(private.txt)"]
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: user_denies.copy())
    for writable in (False, True):
        for argv in (AgSpec().argv(None, None, "task", writable=writable, vendor_session_id=session),
                     AgSpec.stream_argv(None, None, writable=writable, vendor_session_id=session)):
            permissions = json.loads(argv[argv.index("--settings") + 1])["permissions"]
            assert permissions["deny"] == (user_denies if writable else [*user_denies, "write_file(*)"])
            assert permissions.get("default") == (None if writable else "deny")


_AG_SCRATCH = Path("C:/scratch/peerhub-ask-ab" if sys.platform == "win32" else "/tmp/peerhub-ask-ab")


@pytest.mark.parametrize("web", [False, True])
@pytest.mark.parametrize(("writable", "scratch"), [(False, None), (True, None), (True, _AG_SCRATCH)])
def test_ag_settings_emit_only_measured_agy_actions(monkeypatch, writable, scratch, web):
    """R-ag-read-only-mode-pin: agy 1.5.32 ignores allow entries with an unknown action, so PeerHub emits none."""
    user_denies = ["unknown_tool(private.txt)"]  # copied from the user's settings, not PeerHub's to check
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: user_denies.copy())
    permissions = json.loads(ag._permission_json(writable=writable, web=web, scratch=scratch))["permissions"]
    added_denies = permissions.get("deny", [])[len(user_denies):]
    assert permissions.get("deny", [])[:len(user_denies)] == user_denies
    assert len(added_denies) == (0 if writable and scratch is None else 1)
    if scratch is not None:
        assert any(rule.startswith("write_file(regex:") for rule in permissions["allow"])
    for rule in [*permissions["allow"], *added_denies]:
        assert rule.partition("(")[0] in ag.AGY_PERMISSION_ACTIONS, rule
    # Pinned literally so a name added to the constant alone fails here (measured on agy 1.5.32).
    assert ag.AGY_PERMISSION_ACTIONS == {"command", "read_file", "write_file", "read_url"}


@pytest.mark.parametrize("web", [False, True])
def test_ag_read_only_allow_names_only_agy_tools(monkeypatch, web):
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: [])
    allow = json.loads(ag._permission_json(writable=False, web=web))["permissions"]["allow"]
    tools = [rule for rule in allow if not rule.startswith("command(")]
    assert tools == ["read_file(*)", *(["read_url(*)"] if web else [])]
    dropped = ("list_directory", "grep_search", "glob", "search_web")
    assert not [rule for rule in allow if rule.partition("(")[0] in dropped]
    writable = json.loads(ag._permission_json(writable=True, web=web))["permissions"]["allow"]
    assert [rule for rule in writable if not rule.startswith("command(")] == (["read_url(*)"] if web else [])


@pytest.mark.parametrize("session", [None, "prior"])
@pytest.mark.parametrize("options", [frozenset(), frozenset({"sandbox_read_only"})])
def test_ag_read_only_keeps_mode_plan_pin_with_slash_commands_disabled(session, options):
    """R-ag-read-only-mode-pin: agy 1.5.32 warns that --mode plan has no effect with slash commands disabled, but
    without --mode it runs headless asks in Auto, which ran an out-of-grant command. Do not drop --mode."""
    for writable in (False, True):
        mode = "accept-edits" if writable else "plan"
        for argv in (AgSpec().argv(None, None, "task", writable=writable, vendor_session_id=session, options=options),
                     AgSpec.stream_argv(None, None, writable=writable, vendor_session_id=session, options=options)):
            assert "--disable-slash-commands" in argv
            assert argv.count("--mode") == 1 and argv[argv.index("--mode") + 1] == mode


@pytest.mark.parametrize("change", [{}, {"status": "FAIL"}, {"binary": "other"}, {"policy_version": 0}, {"policy_version": 8}])
def test_ag_read_only_probe_must_match_executable_and_policy(tmp_path, monkeypatch, change):
    binary = tmp_path / "agy.exe"
    binary.write_bytes(b"fixture")
    base = [str(binary)]
    fingerprint = ag.common.executable_fingerprint(base, {})
    assert fingerprint is not None
    saved = {"status": "PASS", "evidence": "observed", "binary": fingerprint, "policy_version": ag.READ_ONLY_POLICY_VERSION,
             "content": hashlib.sha256(b"fixture").hexdigest(), "size": 7}
    monkeypatch.setattr(cli_runtime, "read_launch_probe_results", lambda: {"ag": {ag.READ_ONLY_PROBE: saved | change}})
    target = CliRuntimeTarget("ag", WORKSPACE, command=base)
    if change:
        with pytest.raises(PrespawnError, match="saved tool-denial PASS"):
            target.validate_execution_policy()
    else:
        target.validate_execution_policy()
    monkeypatch.setattr(cli_runtime, "read_launch_probe_results", dict)
    with pytest.raises(PrespawnError, match="saved tool-denial PASS"):
        target.validate_execution_policy()


def test_ag_writable_command_grant():
    ag = AgSpec()
    commands = (
        'rg -g "*.py" term', "rg --files", 'rg --files -g "tests/*update*"',
        'rg --files --glob "tests/file[0-9]?.py"', "rg --files -g x --hidden", 'rg --files --glob "!tests/{old,new}_*.py"',
        "rg -n name", "rg -e z", "rg --pretty -g \"*.py\" name", 'rg -F -e "--pre text"',
        'rg "name" -g "peerhub/**"', r'rg "C:\path with spaces\\"',
        "git status --short", "git diff --no-ext-diff --no-textconv HEAD -- file",
        "git log -5 --oneline", "git show --no-ext-diff --no-textconv HEAD:file", "git ls-files", "gh --version",
        # #746: quoted search patterns with alternation, groups and escapes
        'rg -n "pre-pr|pre_pr|ci_local" -g "tools/**"', r'rg -n "def ask\(" -g peerhub/ask.py',
    )
    # #875: every search ends with the path `.` (a pathless rg reads a piped stdin)
    commands = tuple(f"{command} ." if command.startswith("rg ") else command for command in commands)
    # #676: pytest and gh read are granted in both modes; pyright and relative scripts only when writable (ag cannot
    # check a script's target at run time, 2026-12-16 review)
    commands += ("python -I -B -m pytest --version", 'python -I -B -m pytest "tests/x.py::test_a[b-c]" -q',
                 "python -I -B -m pytest -q -p no:cacheprovider tests/x.py",
                 "gh issue view 676", "gh issue list --state open --limit 5", "gh pr view 12 --comments",
                 "gh pr list -R owner/repo", "gh pr diff 12 --name-only", "gh pr checks 12", "gh run view 99 --log-failed",
                 "gh run list --json status", 'gh pr view 12 --json "title,state"')
    writable_only = ("python -I -B -m pyright peerhub", "python tools/probe.py", "python probe.py -q",
                     "python tests/helpers/run_it.py arg", "python -I -B -X utf8 tools/probe.py")
    for writable, mode, rule_count in ((True, "accept-edits", 7), (False, "plan", 5)):
        for argv in (ag.argv(None, None, "task", writable=writable), ag.stream_argv(None, None, writable=writable)):
            assert argv[argv.index("--mode") + 1] == mode
            patterns = _ag_command_patterns(argv)
            assert len(patterns) == rule_count
            _assert_ag_command_grant(argv, commands + (writable_only if writable else ()))
            denied = ("gh pr create", "gh --version; x", "gh api", "gh --version extra", "gh pr view 1 --web",
                      "gh pr checks 1 --watch", "gh pr merge 1", "gh issue comment 1", "gh run download 1",
                      "gh run rerun 1", "gh api repos/o/r", "gh pr view 1 --jq .x", "gh issue list --repo ../x",
                      "gh pr view 1; x", "gh pr view $(x)", "gh pr view 1 | cat", "gh pr view 1 > out",
                      'gh pr view 1 --json "a;b"', "gh pr view 1 --json a,b", "gh issue diff 1", "gh run diff 1",
                      "gh pr checkout 1", "python -c pass", "python -m pytest; calc", "python -m pip install x",
                      "python -m peerhub", "python -m peerhub.cli", "python -m tools.traceability")
            if not writable:
                denied += writable_only
            assert all(not pattern.fullmatch(command) for pattern in patterns for command in denied)


@pytest.mark.parametrize("command", [
    'rg “x"; calc; "”', 'grep “x"; calc; "” file', 'findstr „x"; calc; "” file',
    "rg \u2018x; calc\u2019 file", 'rg "a\u201d; calc; \u201cb" file', "rg n \u201cfile\u201d",
    # PowerShell whitespace splits a bare word into a flag; @{...} values run as statements; dashes prefix parameters.
    *(f"rg x{ws}--pre=calc ." for ws in "\x0b\x0c\x85\xa0\u1680\u180e\u2003\u202f\u205f\u3000"),
    "grep x\u00a0-r .", "findstr x\u00a0/G:C:/secret .", "python -I -B -m pytest @{a=calc}", "findstr @{a=calc} .",
    "rg \u2013-pre=calc .",
])
def test_ag_grant_denies_curly_quotes_powershell_reads_as_quotes(command):
    """#815: PowerShell treats curly quotes as quotes; the matcher must not read them as bare characters."""
    ag = AgSpec()
    for argv in (ag.argv(None, None, "edit", writable=True), ag.argv(None, None, "review")):
        assert not any(pattern.fullmatch(command) for pattern in _ag_command_patterns(argv))


def test_ag_search_grant_is_an_allowlist_of_flags_and_relative_paths():
    """#780: rg --hostname-bin runs a program and absolute or parent paths read outside the workspace."""
    ag = AgSpec()
    allowed = ("rg -n name", 'rg --files -g "tests/*update*"', "git diff --no-ext-diff --no-textconv -- peerhub/x.py",
               'rg -nS -A 2 -t py -g "*.py" name -g "peerhub/**"', "rg --json --max-depth=2 -e name",
               'rg --files -g "*.py"', "rg x -g '*.md'", 'rg "[ab]?"',
               'rg -l name -g "peerhub/adapters/**"', "rg /api/", 'rg -F -e "-x"',
               "git show --no-ext-diff --no-textconv HEAD~1:peerhub/x.py", "git log main..HEAD -- docs",
               "git diff --no-ext-diff --no-textconv origin/main -- .github",
               # #807: one-word single-quoted rg patterns
               "rg -n 'def_truncated_display'", "rg -n 'abc'", r"rg -n '^def\(x\b' -g '*.py'",
               "rg -e 'a'", "rg -n 'x' -g '*.md'", r"rg 'a\.\.'", r"rg -F 'a\.py'")
    # #875: every search ends with the path `.`; the pathless forms read a piped stdin
    pathless = tuple(command for command in allowed if command.startswith("rg "))
    allowed = tuple(f"{command} ." if command.startswith("rg ") else command for command in allowed)
    denied = (*pathless,
        "rg -H --hyperlink-format=x://{host}{path} --hostname-bin=C:/Windows/System32/whoami.exe needle .",
        'rg -H "--hyperlink-format=x://{host}{path}" --hostname-bin=C:/Windows/System32/whoami.exe needle .',
        "rg --hostname-bin=whoami.exe needle .", "rg --hostname-bin whoami.exe needle", "rg --hostname-b=x needle",
        "rg --hostname needle", "rg --hyperlink-format=x needle", "rg -L name", "rg --follow name", "rg -f list",
        "rg --ignore-file=x name", "rg --type-add=x:*.y name", "rg --no-config name", "rg -u name", "rg -n,x name",
        "rg needle C:/Users/x/.codex/auth.json", "rg needle /etc/passwd", r"rg -n needle \\host\share",
        "rg needle ..", "rg needle ../x", "rg needle peerhub/../..", r"rg needle .\..\x", "rg needle ...",
        "rg needle ~/x", "rg needle D:x", "rg -e needle C:/x", "rg --files C:/Users", "rg --files ..", "rg -e a -e b C:/x", "rg --type-list",
        "rg -e needle /etc/passwd", "rg needle x,/etc/passwd", "rg -g a,/etc/passwd needle .",
        "rg -F ../*", "rg x ../*", "rg -F /*", "rg x *", r"rg -e x ..\*",
        "rg -F ../file{1..2}", "rg x a{b,../c}", "rg x -g ../{a,b}", "rg x ~", "rg x a~b", r"rg -F x\ -g ../outside.txt", r"rg x\ ../y", r"rg -e x\ ../y",
        "rg x?", 'rg "x"[ab]', "rg --files -g *.py", "rg x --glob=[ab].md",
        # #807: cmd splits single-quoted words, so each later word is an operand; PowerShell escapes a trailing backslash
        "rg 'a ../x' .", "rg 'a --pre=x' .", "rg '--pre=x' .", "rg -e '-x' .", "rg 'a C:/x' .", "rg 'a C:x' .",
        "rg 'a /etc/passwd' f", r"rg 'a \\host\s' f", "rg 'a ~/x' f", "rg 'a b..' f", "rg 'a b.' f", "rg 'a x/../..' f",
        r"rg 'a\' x", r"rg 'a b\' x", r"rg 'a\' --pre=x 'b' .", "rg 'a' ../x", "rg 'a' /etc", "rg 'a'b f", "rg a'b' f",
        "rg 'a b' 'c' f", "rg 'a|b' f", "rg 'a&b' f", "rg 'a>b' f", "rg '%x%' f", "rg '!x!' f", "rg '$(x)' f",
        "rg 'a`b' f", "rg 'a\"b' f", "rg 'a’b' f", "rg 'a' -g 'x y'", "rg ''", "rg ' a' f", "rg 'a  -x' f",
        r"grep -r needle ..\x", "grep -r needle ../x", "grep needle /etc/passwd", "grep -r .* peerhub",
        "grep -f /etc/passwd x", "grep -R needle .", "grep -e x C:/x",
        r"findstr needle C:\x", r"findstr needle ..\x", r"findstr /D:C:\ needle x", "findstr /G:x needle y",
        "findstr /F:list needle", r'findstr /C:"a" C:\x', r"findstr -D:C:\ needle x",
        "git diff -- /etc/passwd", "git diff -- ../x", "git show HEAD:../x", "git log C:/x", "git diff -- C:x",
        "git log -- peerhub/../..",
        # #787: any search path operand can name a symlink or junction; findstr /S follows junctions
        "rg -n name peerhub", "rg -l name ./peerhub/adapters", "rg --files peerhub", "rg -ez name file",
        'rg "name" .\\peerhub\\', "rg -n 'def f' src", "rg -e 'a b' x", "rg 'a b'", "rg -n 'x' jlink",
        "grep -rn name peerhub", "grep -n name file", "grep -rn name .", "findstr /S /N /I name *.py",
        r'findstr /C:"a b" peerhub\x.py', "findstr name x",
        # #789: Windows PowerShell splits a dash word at . or :, and re-quotes "a""b c" into a different split
        'rg --pretty -g"*.py" name', 'rg --files --glob="!x"', "rg -gx.md x", "rg --glob=x.md x", "rg -ez",
        "grep -rn --include=*.py name", "rg -e --glob.x",
        # Windows grep is an MSYS binary that glob-expands words PowerShell has unquoted, so grep is outside the grant
        'grep -rn -e needle --include ".*"', 'grep -rn -e x --include "*"', 'grep -rn ".*"', "grep -rn name",
        'grep -rn --include "*.py" name', 'grep -rn "a; b & c <d>"', 'rg "a""b jlink"', 'grep "a""b jlink"', "rg #x",
    )
    for argv in (ag.argv(None, None, "edit", writable=True), ag.argv(None, None, "review")):
        _assert_ag_command_grant(argv, allowed)
        patterns = _ag_command_patterns(argv)
        for command in denied:
            assert all(not pattern.fullmatch(command) for pattern in patterns), command


def _ag_command_patterns(argv: list[str]) -> list[re.Pattern[str]]:
    assert argv.count("--settings") == 1
    permissions = json.loads(argv[argv.index("--settings") + 1])
    read_only = argv[argv.index("--mode") + 1] == "plan"
    assert permissions.pop("toolPermission", None) == "request-review"  # #1043, #1048
    assert list(permissions) == ["permissions"]
    assert permissions["permissions"].keys() <= {"allow", "deny", "default"}
    prefix = "command(regex:"
    rules = [rule for rule in permissions["permissions"]["allow"] if rule.startswith("command(")]
    for rule in rules:
        assert rule.startswith(prefix + "^") and rule.endswith("$)")
    return [re.compile(rule[len(prefix):-1]) for rule in rules]


def _assert_ag_command_grant(argv: list[str], commands: tuple[str, ...]) -> None:
    patterns = _ag_command_patterns(argv)
    for command in commands:
        assert sum(pattern.fullmatch(command) is not None for pattern in patterns) == 1
        for suffix in (" ; echo x", " | echo x", " && echo x", " $(echo x)", "\nwhoami",
                       " %COMSPEC%", " ^echo", " !VAR!"):
            assert all(not pattern.fullmatch(command + suffix) for pattern in patterns)
    for command in ("python -c pass", "git push", "git diff --output=out", "git diff --ext-diff", "git diff *",
                    "git diff --no-ext-diff --no-textconv --output=out", "git show --no-ext-diff --no-textconv --ext-diff", "git diff --no-textconv --no-ext-diff",
                    "git ls-files tests/*update*", "rg --files -g x --pre=y", "rg --files -g x --pre-glob=y", 'rg -F "--pre text" file',
                    'rg --"files" -g x --pre=y', 'rg --files -g "x y"',
                    'rg --files -g "!V!"',
                    "git diff \"--output=out\"", "gh pr", "curl --version",
                    # quoted strings that still expand, unbalanced quotes, PowerShell single-quote escapes
                    'rg "$(whoami)" f', 'rg "%COMSPEC%" f', 'rg "!V!" f', 'rg "a`" f', 'rg "a|b',
                    'rg "a" "|" b"', "rg '\"'|calc'\"'", "rg 'a|b' f", 'rg "a"|calc',
                    "rg --pre helper name", "rg -n --pre=helper name", "rg --pre-glob *.txt name",
                    "rg --pre-g name", "rg --pre-gl name", "rg --pre-glo name", 'rg "--pre-gl" name',
                    "rg -z name file", "rg -nz name file", "rg -zn name file", "rg --search-zip name file",
                    "rg --files -z", "rg --search-z name file", "rg --search-zi name file", "rg -ze name file", 'rg "-nz" name file', "rg --search-zip=x name",
                    "rg --pre-glob=*.txt name", 'rg "--pre=helper" name', 'rg --"pre" helper name',
                    'rg ""--pre-glob=*.txt name', 'rg "--pre"-glob=*.txt name',
                    r'rg \--pre=helper name', r'rg pattern\" --pre=helper \" file'):
        assert all(not pattern.fullmatch(command) for pattern in patterns)

    for char in "|;&<>$`()":
        for glob in (f"x{char}y", f'"x{char}y"'):
            assert all(not pattern.fullmatch(f"rg --files -g {glob}") for pattern in patterns)


def test_ag_child_env_disables_ripgrep_config(monkeypatch):
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", "parent-rg-config")
    target = CliRuntimeTarget("ag", WORKSPACE, command=["fake.exe"])
    assert not target.env.get("RIPGREP_CONFIG_PATH")


def test_batch_web_reaches_worker_argv(monkeypatch, capsys):
    doc = {"tasks": [{"task_id": "research", "peer": "cx", "prompt": "research", "web": True}]}
    [task] = batch.parse_manifest(doc, base=WORKSPACE, batch_id="web")
    db = Path(tempfile.gettempdir()) / f"peerhub-{uuid4().hex}" / "unused-batch-web.db"  # #1052: outside the workspace
    worker = batch.default_argv_builder(task, stream="web", request_id="web", db=str(db), query_file=Path(__file__))
    launched: list[list[str]] = []
    targets: list[CliRuntimeTarget] = []

    def process(argv, **kwargs):
        launched.append(argv)
        result = ProcessResult(123, 0, CX.encode(), b"", False, False, 0.1,
                               stdin_state="complete", stdin_bytes_written=len(kwargs["stdin"]))
        return SimpleNamespace(pid=123, start=lambda **_: None, cancel_launch=lambda: None, wait=lambda: result)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)

    def build(*args, **kwargs):
        assert kwargs["web"] is True
        target = CliRuntimeTarget(*args, command=["fake.exe"], **kwargs)
        targets.append(target)
        return target

    monkeypatch.setattr(ask_module, "build_ask_target", build)
    assert main([*worker[worker.index("--db"):], "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["web"] is True
    assert not launched and not db.exists()
    [target] = targets
    session = target.create_session()
    for record_web in (False, True):
        record = SimpleNamespace(body="research", stream_id="web", metadata={"web": record_web})
        list(target.deliver(session, record, []))
    queued, requested = launched
    assert "web_search='live'" not in queued and "web_search='live'" in requested
    doc["tasks"][0]["web"] = "true"
    with pytest.raises(batch.ManifestError, match="web must be true or false"):
        batch.parse_manifest(doc, base=WORKSPACE, batch_id="web")


def test_queued_web_prompt_needs_its_original_grant():
    target = CliRuntimeTarget("cx", WORKSPACE, command=["fake.exe"])
    record = SimpleNamespace(body="research", stream_id="web", metadata={"web": True})
    with pytest.raises(PrespawnError, match="requires --web"):
        list(target.deliver(target.create_session(), record, []))


@READ_ONLY_HOST
def test_web_record_receipt_and_replay(tmp_path, monkeypatch):
    db = tmp_path / "core.db"
    log = tmp_path / "launch.jsonl"
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", "--template="], cwd=workspace, check=True, capture_output=True)
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, workspace, **kwargs: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE],
        env_extra={"FAKE_KIND": kind, "FAKE_LAUNCH_LOG": str(log)}, **kwargs))
    options = dict(workspace=workspace, stream_id="research", timeout_s=120)
    first = ask_module.ask(db, "cx", "local", request_id="first", **options)
    second = ask_module.ask(db, "cx", "research", request_id="second", web=True, **options)
    replay = ask_module.ask(db, "cx", "research", request_id="second", web=True, **options)
    args = SimpleNamespace(task_class=None, expect_paths=[])
    for result, expected in ((first, False), (second, True), (replay, True)):
        assert result["status"] in ("delivered", "recovered_terminal") and result["web"] is expected
        assert json.loads(ask_receipts._receipt_bytes(args, result))["rows"][0]["web"] is expected
        with closing(ask_module.open_ask_snapshot(db)) as conn:
            metadata, = conn.execute("SELECT metadata_json FROM records WHERE record_id=?",
                                     (result["requested_record_id"],)).fetchone()
        assert json.loads(metadata)["web"] is expected
    with pytest.raises(IdempotencyConflictError):
        ask_module.ask(db, "cx", "research", request_id="second", **options)
    fresh, resumed = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert "web_search='live'" not in fresh and "web_search='live'" in resumed and "resume" in resumed


@pytest.mark.parametrize("session", [None, "prior"], ids=["fresh", "resume"])
@pytest.mark.parametrize("web", [False, True])
def test_cc_readonly_preapproves_only_the_enumerated_shell_grant_and_claims_no_compound_enforcement(session, web):
    """#786 replaces "no shell approval" with a fixed per-ask Bash prefix grant; nothing beyond it is approved."""
    argv = SPECS["cc"].argv(None, None, "review", vendor_session_id=session, web=web)
    assert "--permission-mode" not in argv and "--disallowedTools" not in argv
    assert argv.count("--append-system-prompt") == 1
    end = argv.index("--append-system-prompt")
    assert argv[argv.index("--allowedTools") + 1:end] == ["WebSearch", "WebFetch"] if web else "--allowedTools" not in argv
    # #786: the shell grant and its denies travel in the per-ask settings file.
    permissions = SPECS["cc"].launch_settings(writable=False)["permissions"]
    # #676: no allow rule at all; the PreToolUse gate's explicit allow is the only shell approval.
    assert permissions["allow"] == []
    assert permissions["deny"] == [*CC_BASE_DENY, *CC_QUOTE_DENY, *CC_READ_ONLY_DENY, *CC_PYTHON_DENY]
    note = argv[end + 1]
    assert "one plain command per call" in note
    assert "compound" not in note.lower() and "compound" not in CcSpec().brief_tools_for(writable=False).lower()
