"""#789: the token-level oracle for ag's command grant.

agy enforces only the static regex rules PeerHub passes in --settings; it offers PeerHub no per-command hook, so the
shared token classifier (`grant_classifier`, which cc enforces at run time through its PreToolUse gate) cannot run at
ag enforcement time. These tests are therefore a differential check: every command the ag regex grants must also pass
the classifier, which is the single source of the allowed set.
"""
from __future__ import annotations

import json
import os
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


# #875 (a1 review P1): without a path rg reads a piped stdin and hangs, so every search ends with the path `.`.
PATHLESS = (
    "rg -n name", "rg --files", 'rg --files -g "tests/*update*"', 'rg -n -g "peerhub/**" name', "rg -i -e name",
    'rg -nS -A 2 -t py -g "*.py" name', "rg --json --max-depth=2 -e name", "rg x -g '*.md'", 'rg "[ab]?"',
    'rg -n "pre-pr|pre_pr|ci_local"', r'rg -n "def ask\("', "rg -n 'abc'", r"rg 'a\.\.'", 'rg "a b" -g src/x.py',
    'rg "\u00e9\u00e8 \ud55c\uae00"', "rg --files --hidden", 'rg -F -e "--pre text"', "rg /api/", "rg -C 3 name",
    "rg x -g .",
)
GRANTED = (
    'rg -n "^## " .', 'rg -n -e "B2|^## |^### " -g docs/x.md .', "rg --files -g src/x .", "rg . .",
    *(f"{command} ." for command in PATHLESS if command != "rg x -g ."), "rg -i needle .",
    "git status", "git status --short", "git diff --no-ext-diff --no-textconv HEAD -- peerhub/x.py", "git log -5 --oneline",
    "git show --no-ext-diff --no-textconv HEAD~1:peerhub/x.py", "git log main..HEAD -- docs", "git diff --no-ext-diff --no-textconv origin/main -- .github",
    "git ls-files", "git status --untracked-files=normal",
    # #815: names that only start like a device, and a device name that is not the last name
    "git log console.py", "git log CONTRIBUTING.md", "git log nullable/", "git log con-x", "git log com",
    "git log main..HEAD~1", "git log CON/x",
)
# The #780, #807 and #815 bypass corpus, the #787 link operands and shell syntax around granted commands.
DENIED = (
    *PATHLESS, "rg needle . .", "rg needle . -i", "rg --files . -g x", "rg --pre helper name", "rg -n --pre=helper name", "rg --pre-glob *.txt name", "rg -z name", "rg -nz name",
    "rg --search-zip name", "rg --hostname-bin=whoami.exe needle", "rg -H --hyperlink-format=x needle", "rg -L name",
    "rg --follow name", "rg x *", "rg -F ../*", "rg x a{b,../c}", "rg x -g ../{a,b}", "rg x ~", r"rg -F x\ -g ../o.txt",
    r"rg x\ ../y", "rg needle ..", "rg needle ./x", "rg needle . x", "rg . .x", "rg -n -e a -e b .", "rg needle C:/x", "rg needle /etc/passwd", r"rg -n needle \\host\share",
    "rg x jlink", "rg x ./jlink", "rg 'a b' f", "rg 'a jlink'", "rg -e 'a b' x", "rg --files jlink", "grep -rn x jlink",
    "findstr /S x *.txt", 'rg \u201cx"; calc; "\u201d', "rg x\u00a0--pre=calc", "rg \u2013-pre=calc", "rg @{a=calc}",
    "rg x; calc", "rg x && calc", "rg x | calc", "rg x > out", "rg $(calc)", "rg `calc`", "(rg x)", "FOO=1 rg x",
    "rg %COMSPEC%", "rg !V!", "rg x ^& calc", 'rg "a" "|" b"', "rg \"$(whoami)\"", "git -c core.fsmonitor=x status",
    "git diff --output=out", "git diff --ext-diff", "git diff -- ../x", "git show HEAD:../x", "git log C:/x",
    "git diff -- C:x", "python -I -B -m pyright", "rg #x", "rg -e #x", "rg -gx.md x", "rg --glob=x.md x", "rg -ex.y",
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
    'python -I -B -m pytest "x\\" "; calc; "', 'python -I -B -m pytest \\"; calc; "', "python -I -B -m pytest *", "python -I -B -m pytest ~",
    "python -I -B -m pytest a,b", "python -I -B -m pytest #x", "python -I -B -m pytest x; calc", "python -I -B -m pytest $(calc)",
    'python -I -B -m pytest "$(calc)"', "python -c pass", "python -m pip install x", "python -I -m pytest", "python -I -m pyright",
    # #815: Windows device names as a path, option value or quoted name (reading one can hang)
    "python -I -B -m pytest CON", "python -I -B -m pytest con.txt", "python -I -B -m pytest sub/Nul", "python -I -B -m pytest COM1.log",
    r"python -I -B -m pytest tests\CON", "python -I -B -m pytest -c CON", "python -I -B -m pytest --rootdir=nul", "python -I -B -m pytest CON/.",
    'python -I -B -m pytest "x/CON "', 'python -I -B -m pytest "CON .txt"', 'python -I -B -m pytest "LPT\u00b2"', 'python -I -B -m pyright "aux"',
    # #815 review: an argument file, a device file before a pytest `::`, an attached config or project file, and the
    # Windows device namespace
    'python -I -B -m pytest "@CON"', "python -I -B -m pytest CON.py::test_a", "python -I -B -m pytest tests/nul.py::t",
    "python -I -B -m pytest -cCON", "python -I -B -m pytest -cnul", "python -I -B -m pytest -qcnul", 'python -I -B -m pytest "-cCON"',
    "python -I -B -m pyright -pCON", r"python -I -B -m pytest \\.\COM10", r'python -I -B -m pytest "\\.\pipe\x"',
    "python -I -B -m pytest //./COM10", "python -I -B -m pytest --rootdir=//./COM10", r"python -I -B -m pytest --rootdir=\\.\COM10",
    r'python -I -B -m pytest "--basetemp=\\.\pipe\x"', 'python -I -B -m pytest "--rootdir=@x"', "python -I -B -m pytest --rootdir=x/nul",
    "python -I -B -m pytest -o cache_dir=//./x", "python -I -B -m pytest -c CON:.ini", "python -I -B -m pytest con:.py",
    "python -I -B -m pytest --rootdir=CON:.x", "python -I -B -m pyright -p CON:.json", "python -I -B -m pytest C:/x/y.py",
)
GRANTED_WRITABLE = (
    "python -I -B -m pytest console.py", "python -I -B -m pytest CONTRIBUTING.md", "python -I -B -m pytest nullable/",
    "python -I -B -m pytest -q --tb=line tests/x.py", 'python -I -B -m pytest -k "not slow"', r"python -I -B -m pytest tests\unit\x.py",
    'python -I -B -m pytest "tests/x.py::test_a[b-c]" -q', "python -I -B -m pytest -p no:cacheprovider", "python -I -B -m pytest .",
    "python -I -B -m pytest -c pytest.ini", "python -I -B -m pytest -qc x.ini", "python -I -B -m pytest tests/x.py::CON",
    "python -I -B -m pytest -rsxX", "python -I -B -m pytest -W error::DeprecationWarning", "python -I -B -m pytest /x/y.py",
    "python -I -B -m pytest --",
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
                        f"python x.py {spelling}.txt", f"python -m peerhub.{spelling}", f"python -I -B -m pytest {spelling}"):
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
        assert not any(rule.fullmatch(f"python -I -B -m {module} -q") for rule in rules), (namesake, writable)
        assert any(rule.fullmatch("git status") for rule in rules)
    other = "pytest" if module == "pyright" else "pyright"
    assert any(re.fullmatch(rule[len("command(regex:"):-1], f"python -I -B -m {other} -q") for rule in allowed(True))


# Owner decision 2026-12-16: relative scripts may follow the interpreter flags -B, -u, -I and -X utf8. ag grants them
# to writable asks only: agy cannot check the target at run time (S1 review), cc's gate can.
GRANTED_SCRIPTS = (
    "python tools/x.py", "python -B tools/x.py", "python -u x.py -q", "python -X utf8 x.py", "python -I -B x.py",
    "python -B -I x.py", "python -u -I -X utf8 -B tools/x.py arg", "python -B -u -B ./x.py", "python -X utf8 -u x.py",
)
# -I ignores PYTHONDONTWRITEBYTECODE, so it needs -B; no other flag, -X value or attached form; no workspace module.
DENIED_SCRIPT_FLAGS = (
    "python -I x.py", "python -I -u x.py", "python -I -I x.py", "python -X x.py", "python -X dev x.py",
    "python -X importtime x.py", "python -X utf8=0 x.py", "python -Xutf8 x.py", "python -Bu x.py", "python -E x.py",
    "python -s x.py", "python -O x.py", "python -W error x.py", "python -i x.py", "python -B -c pass", "python -B",
    "python -u -m os", "python -B ../x.py", "python -X utf8 -i x.py", "python -B -m peerhub", "python -I -B -m peerhub",
    "python -u -m pytest", "python -B  x.py", "python -B x.py; calc", "python -X utf8 con.py", "python -B -I",
)


@pytest.mark.parametrize("command", GRANTED_SCRIPTS)
def test_ag_python_script_grant_stays_writable_only(command):
    """R-read-only-python-run: writable ag asks take the flags; read-only ag asks get no script rule."""
    assert _regex_allows(command, True) and oracle_allows(command, True), command
    assert not _regex_allows(command, False), command


def test_ag_read_only_settings_run_no_linked_or_archived_script(tmp_path):
    """S1 review: a script path through a junction or symlink, a hard link, a `.py` directory or a `.py` archive runs
    code that is not a plain workspace source; agy cannot see that, so the effective read-only settings grant none."""
    import zipfile

    from tests.communication.adapters.test_native_resume_adapters import _dir_link

    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    (outside / "tools").mkdir(parents=True)
    (outside / "tools" / "probe.py").write_text("print('outside')\n")
    (workspace / "tools").mkdir(parents=True)
    _dir_link(workspace / "linked", outside / "tools")
    os.link(outside / "tools" / "probe.py", workspace / "tools" / "hard.py")
    (workspace / "tools" / "dir.py").mkdir()
    (workspace / "tools" / "dir.py" / "__main__.py").write_text("print('dir')\n")
    with zipfile.ZipFile(workspace / "tools" / "zipped.py", "w") as archive:
        archive.writestr("__main__.py", "print('archive')\n")
    commands = ["python -B linked/probe.py", "python tools/hard.py", "python -u tools/dir.py", "python tools/zipped.py"]
    try:
        (workspace / "tools" / "filelink.py").symlink_to(outside / "tools" / "probe.py")
        commands.append("python -X utf8 tools/filelink.py")
    except OSError:
        pass  # file symlinks need a privilege on Windows; the junction covers the link case
    with ExitStack() as stack:
        path = ag_module.ask_settings_file(stack, workspace, (), writable=False, web=False, note=lambda *a, **k: None)
        rules = json.loads(path.read_text(encoding="utf-8"))["permissions"]["allow"]
    patterns = [re.compile(rule[len("command(regex:"):-1]) for rule in rules if rule.startswith("command(regex:")]
    assert any(pattern.fullmatch("git status") for pattern in patterns)
    for command in commands:
        assert not any(pattern.fullmatch(command) for pattern in patterns), command


@pytest.mark.parametrize("command", DENIED_SCRIPT_FLAGS)
def test_python_script_flags_are_a_closed_set(command):
    for writable in (False, True):
        assert not _regex_allows(command, writable), (command, writable)


@pytest.mark.parametrize("command", ["python -m peerhub", "python -m peerhub.cli", "python -m tools.traceability"])
def test_ag_writable_settings_exclude_workspace_modules(command):
    workspace = Path(__file__).resolve().parents[3]
    assert {"peerhub", "tools"} <= set(workspace_packages(workspace))
    with ExitStack() as stack:
        path = ag_module.ask_settings_file(stack, workspace, (), writable=True, web=False, note=lambda *a, **k: None)
        rules = json.loads(path.read_text(encoding="ascii"))["permissions"]["allow"]
    patterns = [re.compile(rule[len("command(regex:"):-1]) for rule in rules if rule.startswith("command(regex:")]

    for granted in ("python -I -B -m pytest -q", "python -I -B -m pyright peerhub", "python tools/traceability.py"):
        assert any(pattern.fullmatch(granted) for pattern in patterns), granted
    for unflagged in ("python -m pytest -q", "python -m pyright peerhub", "python -I -m pytest -q", "python -I -m pyright peerhub"):
        assert not any(pattern.fullmatch(unflagged) for pattern in patterns), unflagged
    assert _cc_grant_allows(command, writable=True, workspace=workspace)
    assert not any(pattern.fullmatch(command) for pattern in patterns), command


# #676: the read-only grant has pytest and gh read, the same capability as cc and cx; pyright stays writable-only.
GRANTED_READ_ONLY_CHECKS = (
    "python -I -B -m pytest", "python -I -B -m pytest -q -p no:cacheprovider tests/x.py", "python -I -B -m pytest -k slow -q",
    'python -I -B -m pytest "tests/x.py::test_a[b-c]"', "python -I -B -m pytest console.py",
    "gh issue view 676", "gh issue list", "gh issue list --state all --limit 20", "gh pr view 12 --comments",
    "gh pr list -R owner/repo -s open", "gh pr diff 12", "gh pr diff 12 --name-only --patch", "gh pr checks 12 --required",
    "gh run view 99 --log", "gh run view 99 --log-failed", "gh run list -L 5 --json status",
    'gh pr view 12 --json "title,state"', "gh --version", 'gh pr view 12 --json "title"',
    "python -I -B -m pytest --version", "python -I -B -m pytest --collect-only -q", "python -I -B -m pytest -x --maxfail=2 --tb=short",
    "python -I -B -m pytest -m serial tests", "python -I -B -m pytest -s -v tests/x.py::TestA::test_b",
    "python -I -B -m pytest -p no:cacheprovider -p no:randomly .", "python -I -B -m pytest -k test_a -m slow ./tests",
)
# #676 review: options outside the closed read-only pytest set: plugin and config loading, file writes, argument files.
DENIED_READ_ONLY_PYTEST = (
    "python -I -B -m pytest -p xdist", "python -I -B -m pytest -p pytest_cov", "python -I -B -m pytest -p no", "python -I -B -m pytest -pxdist",
    "python -I -B -m pytest -p nox", "python -I -B -m pytest -c pytest.ini", "python -I -B -m pytest -c x.ini tests",
    "python -I -B -m pytest -qc x.ini", "python -I -B -m pytest --rootdir=x", "python -I -B -m pytest --rootdir x",
    "python -I -B -m pytest --confcutdir=x", "python -I -B -m pytest -o addopts=-x", "python -I -B -m pytest -o pythonpath=x",
    "python -I -B -m pytest --override-ini=pythonpath=x", "python -I -B -m pytest -o cache_dir=x", "python -I -B -m pytest @args.txt",
    'python -I -B -m pytest "@args.txt"', "python -I -B -m pytest --basetemp=x", "python -I -B -m pytest --basetemp x",
    "python -I -B -m pytest --junitxml=x.xml", "python -I -B -m pytest --junit-xml=x.xml", "python -I -B -m pytest --log-file=x",
    "python -I -B -m pytest --log-file x", "python -I -B -m pytest -qx", "python -I -B -m pytest -rsxX", "python -I -B -m pytest -W error",
    "python -I -B -m pytest --import-mode=append", "python -I -B -m pytest --pyargs x", "python -I -B -m pytest -p n",
    "python -I -B -m pytest -p n -q", "python -I -B -m pytest -kx", "python -I -B -m pytest ../x.py", "python -I -B -m pytest /x/y.py",
    r"python -I -B -m pytest tests\x.py", "python -I -B -m pytest C:/x.py", 'python -I -B -m pytest "x.py[a]::b"', "python -I -B -m pytest --cov=peerhub", "python -I -B -m pytest --version=x",
    "python -I -B -m pytest --collect-onlyx", "python -I -B -m pytest --co-x", "python -I -B -m pytest ---version",
    # Round 2: -k and -m take bare words only; Bash quoting rebuilds options from pieces (cc denies every quote).
    'python -I -B -m pytest -k "not slow"', 'python -I -B -m pytest -m "not slow"', "python -I -B -m pytest -k 'a or b'",
    'python -I -B -m pytest "--basetemp=x"', "python -I -B -m pytest '--basetemp=x'", 'python -I -B -m pytest "--rootdir=x"',
    'python -I -B -m pytest "-c" x', "python -I -B -m pytest '-c' x", 'python -I -B -m pytest "-p" evil', "python -I -B -m pytest '-p' evil",
    'python -I -B -m pytest "@argfile"', "python -I -B -m pytest '@argfile'", 'python -I -B -m pytest -p "evil"',
    "python -I -B -m pytest -p 'evil'", 'python -I -B -m pytest -q"o" cache_dir=x', "python -I -B -m pytest -q'o' cache_dir=x",
    'python -I -B -m pytest --"basetemp=x"', r"python -I -B -m pytest \-c x", "python -I -B -m pytest -p $X", "python -I -B -m pytest -p `x`",
)
DENIED_READ_ONLY_CHECKS = (
    "python -I -B -m pyright", "python -I -B -m pyright peerhub", "python -I -B -m pytest CON", "python -I -B -m pytest -cnul",
    'python -I -B -m pytest "x\\" "; calc; "', "python -I -B -m pytest *", "python -I -B -m pytest; calc", "python -c pass",
    "python -m pip install x", "python -m http.server", "python -I -m pytest", "python -I -m pytest --version",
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
                                     if command.startswith("python -I -B -m pytest") and '"' not in command])
def test_cc_read_only_grants_the_common_pytest_set(command):
    """cc denies every quote, so only the unquoted forms are shared (cc grants `python -m pytest`, ag grants `python -I -B -m pytest`)."""
    assert _cc_grant_allows(command.replace("python -I -B -m ", "python -m ", 1), writable=False), command


@pytest.mark.parametrize("command", DENIED)
def test_bypass_corpus_is_outside_the_grant(command):
    assert not _regex_allows(command, False) and not oracle_allows(command, False), command


@pytest.mark.parametrize("command", DENIED_WRITABLE)
def test_check_command_bypasses_are_outside_the_writable_grant(command):
    assert not _regex_allows(command, True) and not oracle_allows(command, True), command


_HEADS = ("rg", "grep", "git status", "git diff", "git log", "git show", "git ls-files", "python -I -B -m pytest",
          "python -m pytest", "python tools/x.py", "python x.py", "python -m peerhub", "python -m peerhub.cli",
          "python -m tools.x", "python", "python -m", "python -c", "python ../x.py", "python -m os",
          "python -I -B -m pyright", "python -m pyright", "python -B", "python -I -B", "python -u -X utf8", "python -I",
          "gh pr view", "gh issue list", "gh run view", "gh pr diff",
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
