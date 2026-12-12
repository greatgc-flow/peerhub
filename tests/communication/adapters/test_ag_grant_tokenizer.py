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

import pytest

from peerhub.extensions.adapters import ag as ag_module
from peerhub.extensions.adapters.grant_classifier import allows
from peerhub.extensions.adapters.python_grant import DEVICE_NAMES

PACKAGES = ("peerhub", "tools")


def oracle_allows(command: str, writable: bool) -> bool:
    return allows(command, writable=writable, packages=PACKAGES)


def _patterns(writable: bool) -> list[re.Pattern[str]]:
    """The ask's allow rules for a workspace holding the packages in PACKAGES (#676)."""
    rules = json.loads(ag_module._permission_json(writable=writable, web=False, packages=PACKAGES))["permissions"]["allow"]
    return [re.compile(rule[len("command(regex:"):-1]) for rule in rules]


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
    "git diff -- C:x", "python -m pytest", "rg #x", "rg -e #x", "rg -gx.md x", "rg --glob=x.md x", "rg -ex.y",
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
    'python -m pytest "x\\" "; calc; "', 'python -m pytest \\"; calc; "', "python -m pytest *", "python -m pytest ~",
    "python -m pytest a,b", "python -m pytest #x", "python -m pytest x; calc", "python -m pytest $(calc)",
    'python -m pytest "$(calc)"', "python -c pass", "python -m pip install x",
    # #815: Windows device names as a path, option value or quoted name (reading one can hang)
    "python -m pytest CON", "python -m pytest con.txt", "python -m pytest sub/Nul", "python -m pytest COM1.log",
    r"python -m pytest tests\CON", "python -m pytest -c CON", "python -m pytest --rootdir=nul", "python -m pytest CON/.",
    'python -m pytest "x/CON "', 'python -m pytest "CON .txt"', 'python -m pytest "LPT\u00b2"', 'python -m pyright "aux"',
    # #815 review: an argument file, a device file before a pytest `::`, an attached config or project file, and the
    # Windows device namespace
    'python -m pytest "@CON"', "python -m pytest CON.py::test_a", "python -m pytest tests/nul.py::t",
    "python -m pytest -cCON", "python -m pytest -cnul", "python -m pytest -qcnul", 'python -m pytest "-cCON"',
    "python -m pyright -pCON", r"python -m pytest \\.\COM10", r'python -m pytest "\\.\pipe\x"',
    "python -m pytest //./COM10", "python -m pytest --rootdir=//./COM10", r"python -m pytest --rootdir=\\.\COM10",
    r'python -m pytest "--basetemp=\\.\pipe\x"', 'python -m pytest "--rootdir=@x"', "python -m pytest --rootdir=x/nul",
    "python -m pytest -o cache_dir=//./x", "python -m pytest -c CON:.ini", "python -m pytest con:.py",
    "python -m pytest --rootdir=CON:.x", "python -m pyright -p CON:.json", "python -m pytest C:/x/y.py",
)
GRANTED_WRITABLE = (
    "python -m pytest console.py", "python -m pytest CONTRIBUTING.md", "python -m pytest nullable/",
    "python -m pytest -q --tb=line tests/x.py", 'python -m pytest -k "not slow"', r"python -m pytest tests\unit\x.py",
    'python -m pytest "tests/x.py::test_a[b-c]" -q', "python -m pytest -p no:cacheprovider", "python -m pytest .",
    "python -m pytest -c pytest.ini", "python -m pytest -qc x.ini", "python -m pytest tests/x.py::CON",
    "python -m pytest -rsxX", "python -m pytest -W error::DeprecationWarning", "python -m pytest /x/y.py",
    "python -m pytest --",
    # #676: workspace packages and relative scripts
    "python -m peerhub profile check", "python -m peerhub", "python -m peerhub.extensions.ask --x", "python -m tools.probe -q",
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
                        f"python x.py {spelling}.txt", f"python -m peerhub.{spelling}", f"python -m pytest {spelling}"):
            assert not _regex_allows(command, True) and not oracle_allows(command, True), command


def test_python_grant_is_writable_only_and_needs_discovered_packages():
    assert not _regex_allows("python tools/x.py", False) and not _regex_allows("python -m peerhub x", False)
    assert _regex_allows("python tools/x.py", True)
    rules = json.loads(ag_module._permission_json(writable=True, web=False))["permissions"]["allow"]
    assert not any(re.fullmatch(rule[len("command(regex:"):-1], "python -m peerhub") for rule in rules)


@pytest.mark.parametrize("command", DENIED)
def test_bypass_corpus_is_outside_the_grant(command):
    assert not _regex_allows(command, False) and not oracle_allows(command, False), command


@pytest.mark.parametrize("command", DENIED_WRITABLE)
def test_check_command_bypasses_are_outside_the_writable_grant(command):
    assert not _regex_allows(command, True) and not oracle_allows(command, True), command


_HEADS = ("rg", "grep", "git status", "git diff", "git log", "git show", "git ls-files", "python -m pytest",
          "python tools/x.py", "python x.py", "python -m peerhub", "python -m peerhub.cli", "python -m tools.x", "python",
          "python -m", "python -c", "python ../x.py", "python -m os",
          "git diff --no-ext-diff --no-textconv", "git show --no-ext-diff --no-textconv")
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
