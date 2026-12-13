"""#789: the token-level oracle for ag's command grant.

agy enforces only the static regex rules PeerHub passes in --settings; it offers PeerHub no per-command hook, so the
shared token classifier (`grant_classifier`, which cc enforces at run time through its PreToolUse gate) cannot run at
ag enforcement time. These tests are therefore a differential check: every command the ag regex grants must also pass
the classifier, which is the single source of the allowed set.
"""
from __future__ import annotations

import json
import random
import re
from contextlib import ExitStack
from pathlib import Path

import pytest

from peerhub.extensions.adapters import ag as ag_module
from peerhub.extensions.adapters.grant_classifier import allows
from peerhub.extensions.adapters.python_grant import DEVICE_NAMES, workspace_packages
from tests.communication.adapters.test_native_resume_adapters import _cc_grant_allows

PACKAGES = ("peerhub", "tools")


def oracle_allows(command: str, writable: bool) -> bool:
    return allows(command, writable=writable, packages=PACKAGES)


def _patterns(writable: bool) -> list[re.Pattern[str]]:
    rules = json.loads(ag_module._permission_json(writable=writable, web=False))["permissions"]["allow"]
    return [re.compile(rule[len("command(regex:"):-1]) for rule in rules if rule.startswith("command(regex:")]


def _regex_allows(command: str, writable: bool) -> bool:
    return any(pattern.fullmatch(command) for pattern in _patterns(writable))


GRANTED = (
    "rg -n name", "rg --files", 'rg -n "^## " .', 'rg -n -e "B2|^## |^### " -g docs/x.md .', "rg --files -g src/x .", 'rg --files -g "tests/*update*"', 'rg -n -g "peerhub/**" name', "rg -i -e name",
    'rg -nS -A 2 -t py -g "*.py" name', "rg --json --max-depth=2 -e name", "rg x -g '*.md'", 'rg "[ab]?"',
    'rg -n "pre-pr|pre_pr|ci_local"', r'rg -n "def ask\("', "rg -n 'abc'", r"rg 'a\.\.'", 'rg "a b" -g src/x.py',
    'rg "\u00e9\u00e8 \ud55c\uae00"', "rg --files --hidden", 'rg -F -e "--pre text"', "rg /api/", "rg -C 3 name",
    "git status", "git status --short", "git diff --no-ext-diff --no-textconv HEAD -- peerhub/x.py", "git log -5 --oneline",
    "git show --no-ext-diff --no-textconv HEAD~1:peerhub/x.py", "git log main..HEAD -- docs", "git diff --no-ext-diff --no-textconv origin/main -- .github",
    "git ls-files", "git status --untracked-files=normal",
    # #815: names that only start like a device, and a device name that is not the last name
    "git log console.py", "git log CONTRIBUTING.md", "git log nullable/", "git log con-x", "git log com",
    "git log main..HEAD~1", "git log CON/x",
)
# The #780, #807 and #815 bypass corpus, the #787 link operands and shell syntax around granted commands.
DENIED = (
    "rg --pre helper name", "rg -n --pre=helper name", "rg --pre-glob *.txt name", "rg -z name", "rg -nz name",
    "rg --search-zip name", "rg --hostname-bin=whoami.exe needle", "rg -H --hyperlink-format=x needle", "rg -L name",
    "rg --follow name", "rg x *", "rg -F ../*", "rg x a{b,../c}", "rg x -g ../{a,b}", "rg x ~", r"rg -F x\ -g ../o.txt",
    r"rg x\ ../y", "rg needle ..", "rg needle ./x", "rg needle . x", "rg . .x", "rg -n -e a -e b .", "rg needle C:/x", "rg needle /etc/passwd", r"rg -n needle \\host\share",
    "rg x jlink", "rg x ./jlink", "rg 'a b' f", "rg 'a jlink'", "rg -e 'a b' x", "rg --files jlink", "grep -rn x jlink",
    "findstr /S x *.txt", 'rg \u201cx"; calc; "\u201d', "rg x\u00a0--pre=calc", "rg \u2013-pre=calc", "rg @{a=calc}",
    "rg x; calc", "rg x && calc", "rg x | calc", "rg x > out", "rg $(calc)", "rg `calc`", "(rg x)", "FOO=1 rg x",
    "rg %COMSPEC%", "rg !V!", "rg x ^& calc", 'rg "a" "|" b"', "rg \"$(whoami)\"", "git -c core.fsmonitor=x status",
    "git diff --output=out", "git diff --ext-diff", "git diff -- ../x", "git show HEAD:../x", "git log C:/x",
    "git diff -- C:x", "python -P -m pyright", "rg #x", "rg -e #x", "rg -gx.md x", "rg --glob=x.md x", "rg -ex.y",
    # MSYS grep globbing: --include ".*" becomes `. .. .git`, "*" lists links as paths, ".*" makes `..` a path
    'grep -rn -e needle --include ".*"', 'grep -rn -e x --include "*"', 'grep -rn ".*"',
    # #832: diff and show without the leading guard flags; all-untracked status
    "git diff", "git show HEAD", "git diff --no-textconv --no-ext-diff", "git diff HEAD --no-ext-diff --no-textconv",
    "git status --untracked-files=all", "git status -uall",
    # #815: Windows device names, with any case, extension, trailing dot or trailing slash
    "git log CON", "git ls-files COM1", "git diff --no-ext-diff --no-textconv -- CON",
    "git show --no-ext-diff --no-textconv HEAD:CON", "git log con.txt", "git log sub/Nul", "git log COM1.log",
    "git log aux.", "git log x/lpt9/", "git log CON/.", "git diff --no-ext-diff --no-textconv -- ./prn",
)
# Writable check commands: a POSIX shell reads an escaped quote where the matcher saw a closing one.
DENIED_WRITABLE = (
    'python -P -m pytest "x\\" "; calc; "', 'python -P -m pytest \\"; calc; "', "python -P -m pytest *", "python -P -m pytest ~",
    "python -P -m pytest a,b", "python -P -m pytest #x", "python -P -m pytest x; calc", "python -P -m pytest $(calc)",
    'python -P -m pytest "$(calc)"', "python -c pass", "python -m pip install x",
    # #815: Windows device names as a path, option value or quoted name (reading one can hang)
    "python -P -m pytest CON", "python -P -m pytest con.txt", "python -P -m pytest sub/Nul", "python -P -m pytest COM1.log",
    r"python -P -m pytest tests\CON", "python -P -m pytest -c CON", "python -P -m pytest --rootdir=nul", "python -P -m pytest CON/.",
    'python -P -m pytest "x/CON "', 'python -P -m pytest "CON .txt"', 'python -P -m pytest "LPT\u00b2"', 'python -P -m pyright "aux"',
    # #815 review: an argument file, a device file before a pytest `::`, an attached config or project file, and the
    # Windows device namespace
    'python -P -m pytest "@CON"', "python -P -m pytest CON.py::test_a", "python -P -m pytest tests/nul.py::t",
    "python -P -m pytest -cCON", "python -P -m pytest -cnul", "python -P -m pytest -qcnul", 'python -P -m pytest "-cCON"',
    "python -P -m pyright -pCON", r"python -P -m pytest \\.\COM10", r'python -P -m pytest "\\.\pipe\x"',
    "python -P -m pytest //./COM10", "python -P -m pytest --rootdir=//./COM10", r"python -P -m pytest --rootdir=\\.\COM10",
    r'python -P -m pytest "--basetemp=\\.\pipe\x"', 'python -P -m pytest "--rootdir=@x"', "python -P -m pytest --rootdir=x/nul",
    "python -P -m pytest -o cache_dir=//./x", "python -P -m pytest -c CON:.ini", "python -P -m pytest con:.py",
    "python -P -m pytest --rootdir=CON:.x", "python -P -m pyright -p CON:.json", "python -P -m pytest C:/x/y.py",
)
GRANTED_WRITABLE = (
    "python -P -m pytest console.py", "python -P -m pytest CONTRIBUTING.md", "python -P -m pytest nullable/",
    "python -P -m pytest -q --tb=line tests/x.py", 'python -P -m pytest -k "not slow"', r"python -P -m pytest tests\unit\x.py",
    'python -P -m pytest "tests/x.py::test_a[b-c]" -q', "python -P -m pytest -p no:cacheprovider", "python -P -m pytest .",
    "python -P -m pytest -c pytest.ini", "python -P -m pytest -qc x.ini", "python -P -m pytest tests/x.py::CON",
    "python -P -m pytest -rsxX", "python -P -m pytest -W error::DeprecationWarning", "python -P -m pytest /x/y.py",
    "python -P -m pytest --",
    # #676: relative scripts
    "python tools/probe.py", "python x.py -q", "python tests/helpers/run_it.py arg", "python ./x.py", "python pkg/console.py",
)
DENIED_PYTHON = (
    "python -m os", "python -m peerhubx", "python -m peerhub.", "python -m peerhub..x", "python -m json.tool", "python -m pip install x",
    "python -c pass", "python -c x.py", "python -c", "python -m peerhub.con.x", "python -m tools.nul",
    "python ../x.py", "python /x.py", "python C:/x.py", "python C:x.py", r"python ..\x.py", r"python tools\x.py",
    "python ~/x.py", "python @x.py", "python -x.py", "python --x.py", "python x.py; calc", "python x.py && calc",
    "python x.py | calc", "python x.py > out", "python x.py $(calc)", "python x.py `calc`", "python x.py %X%",
    "python x.py ../y", "python x.py /etc/passwd", 'python "x.py"', "python 'x.py'", "python x.py \"a\"",
    "python con.py", "python NUL.py", "python tools/aux.py", "python COM1.txt.py", "python lpt\u00b2.py", "python x.txt",
    "python x.py -cCON", "python //./pipe/x.py", "python x.py\nwhoami", "python a/../x.py", "python . x.py",
    # #676 review of #999: device names after `:` and in any argument, the full device set, non-.py targets,
    # `=`-attached absolute or drive paths
    "python nul:.py", "python con:.py", "python a.py con", "python a.py nul.txt", "python a.py dir/con",
    "python -m peerhub --out=nul", "python com0.py", "python LPT0.py", "python com\u00b9.py", "python x.txt dummy.py",
    "python a.py --out=C:/outside", "python a.py --out=/etc/x", "python -m peerhub --out=/etc/x", "python a.py -o/etc/x",
)


@pytest.mark.parametrize("command", GRANTED)
def test_granted_commands_pass_the_tokenizer_oracle(command):
    for writable in (False, True):
        assert _regex_allows(command, writable) and oracle_allows(command, writable), command


@pytest.mark.parametrize("command", GRANTED_WRITABLE)
def test_granted_check_commands_pass_the_tokenizer_oracle(command):
    assert _regex_allows(command, True) and oracle_allows(command, True), command


@pytest.mark.parametrize("command", DENIED_PYTHON)
def test_python_grant_denials_hold_in_both_modes(command):
    for writable in (False, True):
        assert not _regex_allows(command, writable), command
        # The oracle sees through quotes (`"x.py"` is the word x.py), so only the regex must deny quoted words.
        assert '"' in command or "'" in command or not oracle_allows(command, writable), command


@pytest.mark.parametrize("name", DEVICE_NAMES)
def test_every_canonical_device_name_is_denied_by_ag_and_the_classifier(name):
    """One device set: ag's static `_SAFE_RUN` and the classifier deny every name in `python_grant.DEVICE_NAMES`."""
    for spelling in (name, name.upper()):
        for command in (f"python {spelling}.py", f"python x/{spelling}.py", f"python x.py {spelling}",
                        f"python x.py {spelling}.txt", f"python -m peerhub.{spelling}", f"python -P -m pytest {spelling}"):
            assert not _regex_allows(command, True) and not oracle_allows(command, True), command


@pytest.mark.parametrize("namesake", ["pytest.py", "pytest", "_pytest", "PYTEST.PY", "pytest.pyc", "pyright.py"])
def test_ag_drops_checks_a_workspace_namesake_would_shadow(namesake, tmp_path):
    """#676 round 3: agy rules match command text only, so a check whose module a workspace file or directory would
    replace (`python -m pytest` puts the working directory first on sys.path) is not granted at launch."""
    module = "pyright" if namesake.startswith("pyright") else "pytest"
    target = tmp_path / namesake
    target.mkdir() if "." not in namesake else target.write_text("")

    def allowed(writable: bool) -> list[str]:
        with ExitStack() as stack:
            path = ag_module.ask_settings_file(stack, tmp_path, (), writable=writable, web=False, note=lambda *a, **k: None)
            rules = json.loads(path.read_text(encoding="utf-8"))["permissions"]["allow"]
            return [rule for rule in rules if rule.startswith("command(regex:")]  # not read-only tool rules

    for writable in (False, True):
        rules = [re.compile(rule[len("command(regex:"):-1]) for rule in allowed(writable)]
        assert not any(rule.fullmatch(f"python -P -m {module} -q") for rule in rules), (namesake, writable)
        assert any(rule.fullmatch("git status") for rule in rules)
    other = "pytest" if module == "pyright" else "pyright"
    assert any(re.fullmatch(rule[len("command(regex:"):-1], f"python -P -m {other} -q") for rule in allowed(True))


def test_python_script_grant_is_writable_only():
    assert not _regex_allows("python tools/x.py", False)
    assert _regex_allows("python tools/x.py", True)


@pytest.mark.parametrize("command", ["python -m peerhub", "python -m peerhub.cli", "python -m tools.traceability"])
def test_ag_writable_settings_exclude_workspace_modules(command):
    workspace = Path(__file__).resolve().parents[3]
    assert {"peerhub", "tools"} <= set(workspace_packages(workspace))
    with ExitStack() as stack:
        path = ag_module.ask_settings_file(stack, workspace, (), writable=True, web=False, note=lambda *a, **k: None)
        rules = json.loads(path.read_text(encoding="ascii"))["permissions"]["allow"]
    patterns = [re.compile(rule[len("command(regex:"):-1]) for rule in rules if rule.startswith("command(regex:")]

    for granted in ("python -P -m pytest -q", "python -P -m pyright peerhub", "python tools/traceability.py"):
        assert any(pattern.fullmatch(granted) for pattern in patterns), granted
    for unflagged in ("python -m pytest -q", "python -m pyright peerhub"):
        assert not any(pattern.fullmatch(unflagged) for pattern in patterns), unflagged
    assert _cc_grant_allows(command, writable=True, workspace=workspace)
    assert not any(pattern.fullmatch(command) for pattern in patterns), command


# #676: the read-only grant has pytest and gh read, the same capability as cc and cx; pyright stays writable-only.
GRANTED_READ_ONLY_CHECKS = (
    "python -P -m pytest", "python -P -m pytest -q -p no:cacheprovider tests/x.py", "python -P -m pytest -k slow -q",
    'python -P -m pytest "tests/x.py::test_a[b-c]"', "python -P -m pytest console.py",
    "gh issue view 676", "gh issue list", "gh issue list --state all --limit 20", "gh pr view 12 --comments",
    "gh pr list -R owner/repo -s open", "gh pr diff 12", "gh pr diff 12 --name-only --patch", "gh pr checks 12 --required",
    "gh run view 99 --log", "gh run view 99 --log-failed", "gh run list -L 5 --json status",
    'gh pr view 12 --json "title,state"', "gh --version", 'gh pr view 12 --json "title"',
    "python -P -m pytest --version", "python -P -m pytest --collect-only -q", "python -P -m pytest -x --maxfail=2 --tb=short",
    "python -P -m pytest -m serial tests", "python -P -m pytest -s -v tests/x.py::TestA::test_b",
    "python -P -m pytest -p no:cacheprovider -p no:randomly .", "python -P -m pytest -k test_a -m slow ./tests",
)
# #676 review: options outside the closed read-only pytest set: plugin and config loading, file writes, argument files.
DENIED_READ_ONLY_PYTEST = (
    "python -P -m pytest -p xdist", "python -P -m pytest -p pytest_cov", "python -P -m pytest -p no", "python -P -m pytest -pxdist",
    "python -P -m pytest -p nox", "python -P -m pytest -c pytest.ini", "python -P -m pytest -c x.ini tests",
    "python -P -m pytest -qc x.ini", "python -P -m pytest --rootdir=x", "python -P -m pytest --rootdir x",
    "python -P -m pytest --confcutdir=x", "python -P -m pytest -o addopts=-x", "python -P -m pytest -o pythonpath=x",
    "python -P -m pytest --override-ini=pythonpath=x", "python -P -m pytest -o cache_dir=x", "python -P -m pytest @args.txt",
    'python -P -m pytest "@args.txt"', "python -P -m pytest --basetemp=x", "python -P -m pytest --basetemp x",
    "python -P -m pytest --junitxml=x.xml", "python -P -m pytest --junit-xml=x.xml", "python -P -m pytest --log-file=x",
    "python -P -m pytest --log-file x", "python -P -m pytest -qx", "python -P -m pytest -rsxX", "python -P -m pytest -W error",
    "python -P -m pytest --import-mode=append", "python -P -m pytest --pyargs x", "python -P -m pytest -p n",
    "python -P -m pytest -p n -q", "python -P -m pytest -kx", "python -P -m pytest ../x.py", "python -P -m pytest /x/y.py",
    r"python -P -m pytest tests\x.py", "python -P -m pytest C:/x.py", 'python -P -m pytest "x.py[a]::b"', "python -P -m pytest --cov=peerhub", "python -P -m pytest --version=x",
    "python -P -m pytest --collect-onlyx", "python -P -m pytest --co-x", "python -P -m pytest ---version",
    # Round 2: -k and -m take bare words only; Bash quoting rebuilds options from pieces (cc denies every quote).
    'python -P -m pytest -k "not slow"', 'python -P -m pytest -m "not slow"', "python -P -m pytest -k 'a or b'",
    'python -P -m pytest "--basetemp=x"', "python -P -m pytest '--basetemp=x'", 'python -P -m pytest "--rootdir=x"',
    'python -P -m pytest "-c" x', "python -P -m pytest '-c' x", 'python -P -m pytest "-p" evil', "python -P -m pytest '-p' evil",
    'python -P -m pytest "@argfile"', "python -P -m pytest '@argfile'", 'python -P -m pytest -p "evil"',
    "python -P -m pytest -p 'evil'", 'python -P -m pytest -q"o" cache_dir=x', "python -P -m pytest -q'o' cache_dir=x",
    'python -P -m pytest --"basetemp=x"', r"python -P -m pytest \-c x", "python -P -m pytest -p $X", "python -P -m pytest -p `x`",
)
DENIED_READ_ONLY_CHECKS = (
    "python -P -m pyright", "python -P -m pyright peerhub", "python -P -m pytest CON", "python -P -m pytest -cnul",
    'python -P -m pytest "x\\" "; calc; "', "python -P -m pytest *", "python -P -m pytest; calc", "python -c pass",
    "python -m pip install x", "python -m http.server",
    "gh pr view 12 --web", "gh pr view 12 -w", "gh issue view 1 --web", "gh run view 1 --web", "gh pr checks 1 --watch",
    "gh run watch 1", "gh pr view 1 --jq .title", "gh pr view 1 --template x", "gh api repos/o/r", "gh pr create",
    "gh pr merge 1", "gh pr comment 1", "gh pr checkout 1", "gh pr edit 1", "gh issue create", "gh issue close 1",
    "gh issue comment 1", "gh run rerun 1", "gh run cancel 1", "gh run download 1", "gh workflow run x",
    "gh repo view", "gh repo clone o/r", "gh auth status", "gh auth token", "gh alias set x y", "gh extension install x",
    "gh pr view 1 --repo ../x", "gh pr view 1 --repo C:/x", "gh pr view 1 -R owner", "gh pr view 1 --json a,b",
    'gh pr view 1 --json "a;b"', 'gh pr view 1 --json "$x"', 'gh pr view 1 --json ","', 'gh pr view 1 --json ",title"',
    'gh pr view 1 --json "title,"', 'gh pr view 1 --json "a,,b"', "gh pr view 1 --json", "gh pr view 1 --limit x",
    "gh pr view 1; calc", "gh pr view 1 && calc", "gh pr view 1 | calc", "gh pr view 1 > out", "gh pr view $(calc)",
    "gh pr view `calc`", "gh pr view %COMSPEC%", "gh pr view !V!", "gh pr view 1 ^& calc", "gh pr view #1",
    "gh pr view 1\u00a0--web", "gh pr view 1 \u2013-web", "gh pr view @{a=calc}", "gh --version; calc", "gh --version x",
    "gh issue diff 1", "gh run diff 1", "gh pr", "gh", "gh pr  view  1  -c  x",
)


@pytest.mark.parametrize("command", GRANTED_READ_ONLY_CHECKS)
def test_read_only_pytest_and_gh_read_pass_the_tokenizer_oracle(command):
    for writable in (False, True):
        assert _regex_allows(command, writable) and oracle_allows(command, writable), command


@pytest.mark.parametrize("command", DENIED_READ_ONLY_CHECKS)
def test_read_only_pytest_and_gh_bypasses_stay_outside_the_grant(command):
    assert not _regex_allows(command, False) and not oracle_allows(command, False), command
    if "pyright" not in command:
        assert not _regex_allows(command, True) and not oracle_allows(command, True), command


@pytest.mark.parametrize("command", DENIED_READ_ONLY_PYTEST)
def test_read_only_pytest_options_are_a_closed_set(command):
    assert not _regex_allows(command, False) and not oracle_allows(command, False), command
    assert not _cc_grant_allows(command, writable=False), command  # the set is common to cc and ag


@pytest.mark.parametrize("command", [command for command in GRANTED_READ_ONLY_CHECKS
                                     if command.startswith("python -P -m pytest") and '"' not in command])
def test_cc_read_only_grants_the_common_pytest_set(command):
    """cc denies every quote, so only the unquoted forms are shared (cc grants `python -m pytest`, ag grants `python -P -m pytest`)."""
    assert _cc_grant_allows(command.replace("python -P -m ", "python -m ", 1), writable=False), command


@pytest.mark.parametrize("command", DENIED)
def test_bypass_corpus_is_outside_the_grant(command):
    assert not _regex_allows(command, False) and not oracle_allows(command, False), command


@pytest.mark.parametrize("command", DENIED_WRITABLE)
def test_check_command_bypasses_are_outside_the_writable_grant(command):
    assert not _regex_allows(command, True) and not oracle_allows(command, True), command


_HEADS = ("rg", "grep", "git status", "git diff", "git log", "git show", "git ls-files", "python -P -m pytest",
          "python -m pytest", "python tools/x.py", "python x.py", "python -m peerhub", "python -m peerhub.cli",
          "python -m tools.x", "python", "python -m", "python -c", "python ../x.py", "python -m os",
          "python -P -m pyright", "python -m pyright", "gh pr view", "gh issue list", "gh run view", "gh pr diff",
          "gh pr checks", "git diff --no-ext-diff --no-textconv", "git show --no-ext-diff --no-textconv")
_FRAGMENTS = (
    "-n", "-i", "-e", "-g", "-t", "py", "-A", "2", "--files", "--glob", "--glob=", "--include", "--include=",
    "--max-depth=", "--hidden", "--pre=x", "-L", "--", "-", "--%", "x", "name", "a.b", "src", "src/", "jlink", "HEAD",
    "HEAD~1:", "main..HEAD", ".", "..", "/", "\\", "C:", "~", "'", '"', "*", "?", "[", "]", "{", "}", ",", "!", "$",
    "`", "%", "^", "&", "|", ";", "<", ">", "(", ")", "#", "@", ":", "=", " ", "\t", "\u00a0", "\u2013", "\u201c",
    "\u2018", "\u00e9", "\U0001f600", "\\\"", "''", '""', "Con", "nul.txt", "com1", "-c", "::", ":.",  # #815
    "com0", "lpt\u00b9", "nul:",  # #676 review
)
# Few characters joined into longer words reach quote adjacency, escaped quotes and dash words more often.
_FOCUSED = ("-e", "-g", "--include", '"', '""', "-", ".", ":", "a", " ", "\\", "'", "#", "--", "-n", "x y", "/", "*")


@pytest.mark.parametrize(("fragments", "length"), [(_FRAGMENTS, 3), (_FOCUSED, 5)], ids=["broad", "focused"])
@pytest.mark.parametrize("writable", [False, True])
def test_every_regex_grant_passes_the_tokenizer_oracle(writable, fragments, length):
    """Differential fuzz: the regex must never grant a command the token-level oracle denies."""
    rng = random.Random(789)
    patterns = _patterns(writable)
    escapes = []
    for _ in range(50_000):
        words = ["".join(rng.choices(fragments, k=rng.randint(1, length))) for _ in range(rng.randint(0, 5))]
        command = " ".join([rng.choice(_HEADS), *words])
        if any(pattern.fullmatch(command) for pattern in patterns) and not oracle_allows(command, writable):
            escapes.append(command)
    assert not escapes, escapes[:10]
