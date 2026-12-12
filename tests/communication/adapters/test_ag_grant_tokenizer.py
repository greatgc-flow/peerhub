"""#789: a token-level oracle for ag's command grant.

agy enforces only the static regex rules PeerHub passes in --settings; it offers PeerHub no per-command hook, so a
Python tokenizer cannot run at enforcement time. This oracle is therefore a differential check, not runtime protection:
every command the regex grants must also pass after splitting it the way each candidate runner would (POSIX sh,
PowerShell, and cmd followed by MSVC argv rules) and checking every resulting token against per-command flag, value and
operand rules. A tokenizer that meets anything it cannot classify (expansion, operators, unbalanced quotes, PowerShell
parameter quirks) denies, and the interpretations must agree on the number of arguments.
"""
from __future__ import annotations

import random
import re

import pytest

from peerhub.extensions.adapters.ag import AgSpec
from tests.communication.adapters.test_native_resume_adapters import _cc_grant_allows
from tests.communication.adapters.test_tool_grants import _ag_command_patterns


class Unclassified(Exception):
    """A tokenizer met syntax whose meaning it does not model."""


_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


def _posix_words(line: str) -> list[str]:
    words: list[str] = []
    word: str | None = None
    i = 0
    while i < len(line):
        c = line[i]
        if c in " \t":
            if word is not None:
                words.append(word)
            word = None
        elif c == "'":
            end = line.find("'", i + 1)
            if end < 0:
                raise Unclassified
            word, i = (word or "") + line[i + 1:end], end
        elif c == '"':
            word, i = word or "", i + 1
            while True:
                if i >= len(line) or line[i] in "$`":
                    raise Unclassified
                if line[i] == '"':
                    break
                if line[i] == "\\" and i + 1 < len(line) and line[i + 1] in '$`"\\':
                    i += 1
                word, i = word + line[i], i + 1
        elif c == "\\":
            if i + 1 >= len(line):
                raise Unclassified
            word, i = (word or "") + line[i + 1], i + 1
        elif c in "|&;<>()$`*?[{}!" or (c == "#" and word is None) or (c == "~" and (word or "=")[-1] in "=:"):
            raise Unclassified  # operators, substitution, globbing, braces, history, comments, tilde expansion
        else:
            word = (word or "") + c
        i += 1
    return [*words, word] if word is not None else words


_PS_SINGLE = "'\u2018\u2019\u201a\u201b"
_PS_DOUBLE = '"\u201c\u201d\u201e'


def _ps_words(line: str, strict: bool = True) -> list[str]:
    """PowerShell argument mode for a native command, then the value checks its re-quoting needs."""
    words: list[str] = []
    word: str | None = None
    bare_dash = False  # the token started with a bare dash: Windows PowerShell splits such tokens at '.' and ':'
    raw = ""
    i = 0
    while i < len(line):
        c = line[i]
        if c.isspace() or c in "\u180e\u200b":
            if word is not None:
                words.append(_ps_value(word, bare_dash, raw, strict))
            word, raw = None, ""
            i += 1
            continue
        if word is None:
            bare_dash = c == "-"
            if c in "@#\u2013\u2014\u2015":
                raise Unclassified  # splatting, comments, dash-like parameter prefixes
        raw += c
        if c in _PS_SINGLE or c in _PS_DOUBLE:
            quotes, word, i = (_PS_SINGLE if c in _PS_SINGLE else _PS_DOUBLE), word or "", i + 1
            while True:
                if i >= len(line) or (quotes == _PS_DOUBLE and line[i] in "$`"):
                    raise Unclassified
                if line[i] in quotes:
                    if i + 1 < len(line) and line[i + 1] in quotes:
                        word, i = word + line[i], i + 2  # a doubled quote is literal
                        continue
                    break
                raw, word, i = raw + line[i], word + line[i], i + 1
        elif c in "|&;<>(){}$`,\u2013\u2014\u2015" or not c.isascii():
            raise Unclassified
        else:
            word = (word or "") + c
        i += 1
    if word is not None:
        words.append(_ps_value(word, bare_dash, raw, strict))
    return words


def _ps_value(word: str, bare_dash: bool, raw: str, strict: bool) -> str:
    trailing = len(word) - len(word.rstrip("\\"))
    if ('"' in word or trailing % 2 or word == "--%" or (strict and not word)
            or (strict and bare_dash and re.search(r"[.:'\"\u2018-\u201e]", raw))):
        raise Unclassified  # dropped empty args, re-quoting of quotes or odd backslashes, stop-parsing, split tokens
    return word


def _cmd_words(line: str) -> list[str]:
    """cmd's pass over the line (quote state toggled by every double quote), then MSVC argv splitting."""
    out, quoted, i = "", False, 0
    while i < len(line):
        c = line[i]
        if c in "%!":
            raise Unclassified  # variable expansion, also inside quotes
        if c == '"':
            quoted = not quoted
        elif not quoted and c in "&|<>":
            raise Unclassified
        elif not quoted and c == "^":
            if i + 1 >= len(line) or line[i + 1] == '"':
                raise Unclassified
            i += 1
            c = line[i]
        out += c
        i += 1
    if quoted:
        raise Unclassified
    return _msvc_split(out)


def _msvc_split(s: str) -> list[str]:
    words: list[str] = []
    word: str | None = None
    quoted, i = False, 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            n = len(s[i:]) - len(s[i:].lstrip("\\"))
            if i + n < len(s) and s[i + n] == '"':
                word = (word or "") + "\\" * (n // 2) + ('"' if n % 2 else "")
                i += n + (n % 2)
            else:
                word, i = (word or "") + "\\" * n, i + n
            continue
        if c == '"':
            if quoted and i + 1 < len(s) and s[i + 1] == '"':
                word, i = (word or "") + '"', i + 2
                continue
            quoted, word = not quoted, word or ""
        elif c in " \t" and not quoted:
            if word is not None:
                words.append(word)
            word = None
        else:
            word = (word or "") + c
        i += 1
    return [*words, word] if word is not None else words


_GLOB_VALUE = re.compile(r"'?!?[A-Za-z0-9_*?\[\]{},./-]+'?")  # cmd keeps single quotes: a harmless filter
_RG_SWITCHES = "nNiSswxFlcvHIop"
_RG_LONG = {"--hidden", "--json", "--heading", "--no-heading", "--trim", "--pretty", "--no-ignore-vcs", "--color=never"}
_GREP_SWITCHES = "niwxFElLcvHhoqsrI"
_VALUE_RULES = {"A": r"[0-9]+", "B": r"[0-9]+", "C": r"[0-9]+", "m": r"[0-9]+", "t": r"[a-z0-9]+", "T": r"[a-z0-9]+",
                "g": _GLOB_VALUE.pattern, "--glob": _GLOB_VALUE.pattern, "--include": _GLOB_VALUE.pattern,
                "--max-depth": r"[0-9]+"}


def _search_allowed(args: list[str], switches: str, value_flags: str, long_values: set[str], listing: bool) -> bool:
    """Switches, value flags, one pattern (positional or -e) or --files; any further operand is a path (#787)."""
    pattern = files = False
    i = 0
    while i < len(args):
        arg = args[i]
        name, eq, value = arg.partition("=")
        if arg in _RG_LONG and listing:
            pass
        elif arg == "--files" and listing and not (pattern or files):
            files = True
        elif arg.startswith("--") and name in long_values:
            if not eq:
                i += 1
                if i >= len(args):
                    return False
                value = args[i]
            if re.fullmatch(_VALUE_RULES[name], value) is None:
                return False
        elif match := re.fullmatch(rf"-[{switches}]*([{value_flags}e]?)(.*)", arg, re.DOTALL):
            flag, value = match.groups()
            if arg == "-" or (not flag and value):
                return False
            if flag:
                if not value:
                    i += 1
                    if i >= len(args):
                        return False
                    value = args[i]
                if flag == "e":
                    if pattern or files:
                        return False
                    pattern = True
                elif re.fullmatch(_VALUE_RULES[flag], value) is None:
                    return False
        elif arg.startswith("-"):
            return False
        elif arg == "." and (pattern or files):
            pass  # the working directory keeps rg off a piped stdin (#875)
        elif pattern or files:
            return False  # a path operand can name a link (#787)
        else:
            pattern = True
        i += 1
    return pattern != files


_GIT_FLAGS = {"--short", "--porcelain", "--porcelain=v1", "--porcelain=v2", "--branch", "--oneline", "--stat",
              "--name-only", "--name-status", "--cached", "--staged", "--check", "--summary", "--no-color",
              "--no-ext-diff", "--no-textconv", "--max-count", "--untracked-files=no", "--untracked-files=normal",
              "-sb", "-s", "-b", "-n", "-uno", "--"}  # #832: all-untracked status lists names behind a junction
_GIT_GUARD = ["--no-ext-diff", "--no-textconv"]
_REV = r"[A-Za-z0-9_][A-Za-z0-9_.~@-]*(/[A-Za-z0-9_][A-Za-z0-9_.~@-]*)*"
_PATH_SEGMENT = re.compile(r"\.|\.*[A-Za-z0-9_+-][A-Za-z0-9_.+-]*")
_DEVICE = re.compile(r"con|prn|aux|nul|(com|lpt)[0-9\u00b9\u00b2\u00b3]|conin\$|conout\$", re.IGNORECASE)


def _names_device(arg: str, separators: str) -> bool:
    """#815: Windows opens a device for a last name, ignoring `.` names, whose part before the first dot is reserved.

    Trailing spaces before the dot do not count. Only the last name matters: `con/x` is a file in a folder.
    """
    names = [name for name in re.split(f"[{re.escape(separators)}]", arg) if name not in ("", ".")]
    return bool(names) and _DEVICE.fullmatch(names[-1].split(".")[0].rstrip(" ")) is not None


def _git_operand(arg: str) -> bool:
    if arg in _GIT_FLAGS or re.fullmatch(r"-[0-9]+|--max-count=[0-9]+", arg):
        return True
    rev, colon, rest = arg.partition(":")
    if colon and (re.fullmatch(_REV, rev) is None or len(rev.split("/")[0]) < 2):
        return False  # a one-letter prefix is a drive
    rest = rest if colon else arg
    if _names_device(rest, "/"):
        return False
    if re.fullmatch(_REV, rest):
        return True
    segments = [segment for segment in rest.split("/") if segment]
    return (rest[:1] not in ("", "/", "-") and bool(segments)
            and all(_PATH_SEGMENT.fullmatch(segment) for segment in segments))


def _classify(words: list[str], writable: bool, windows: bool) -> bool:
    if words[:1] == ["rg"]:
        return _search_allowed(words[1:], _RG_SWITCHES, "ABCmtTg", {"--glob", "--max-depth"}, True)
    if words[:1] == ["grep"]:
        # Windows grep is an MSYS binary whose runtime glob-expands each argv word after PowerShell drops its quotes,
        # so a glob character anywhere is a runner expansion the oracle cannot classify.
        if any(set(word) & set("*?[{") for word in words):
            return False
        return _search_allowed(words[1:], _GREP_SWITCHES, "ABCm", {"--include"}, False)
    if words[:1] == ["git"] and len(words) > 1 and words[1] in ("status", "log", "ls-files"):
        return all(_git_operand(arg) for arg in words[2:])
    # #832: diff and show run configured diff programs unless the guard flags come first.
    if words[:1] == ["git"] and len(words) > 3 and words[1] in ("diff", "show") and words[2:4] == _GIT_GUARD:
        return all(_git_operand(arg) for arg in words[4:])
    if words[:2] == ["gh", "--version"]:
        return len(words) == 2
    if words[:1] == ["gh"]:
        return _gh_allowed(words[1:])
    # #676: pytest is granted in both modes, with a closed option set when read-only; pyright only when writable.
    if words[:3] == ["python", "-m", "pytest"] and not writable:
        return _pytest_read_only_allowed(words[3:])
    return ((words[:3] == ["python", "-m", "pytest"] or (writable and words[:3] == ["python", "-m", "pyright"]))
            and all(_check_argument(word, windows) for word in words[3:]))


_PYTEST_SWITCHES = {"-q", "-v", "-x", "-s", "--version", "--collect-only"}
_PYTEST_ATTACHED = re.compile(r"--maxfail=[0-9]+|--tb=(auto|long|short|line|native|no)")
_PYTEST_VALUES = {"-k": r"[A-Za-z0-9_]+", "-m": r"[A-Za-z0-9_]+", "-p": r"no:[A-Za-z0-9_]+"}
_PYTEST_TARGET = re.compile(r"([^:\[]*)((::[A-Za-z0-9_]+)*)(\[[A-Za-z0-9_.-]*\])?")


def _pytest_read_only_allowed(args: list[str]) -> bool:
    """#676 review: closed read-only pytest options. No -p MODULE, -c, --rootdir, --confcutdir, -o, @argfile or
    writing option; a target is a workspace-relative `/` path that names no device, with node names and one id."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in _PYTEST_SWITCHES or _PYTEST_ATTACHED.fullmatch(arg):
            pass
        elif arg in _PYTEST_VALUES:
            i += 1
            if i >= len(args) or re.fullmatch(_PYTEST_VALUES[arg], args[i]) is None:
                return False
        elif not (target := _PYTEST_TARGET.fullmatch(arg)):
            return False
        else:
            path = target.group(1)
            segments = [segment for segment in path.split("/") if segment]
            if (path[:1] in ("", "/", "-") or not all(_PATH_SEGMENT.fullmatch(segment) for segment in segments)
                    or _names_device(path, "/")):
                return False
        i += 1
    return True


_GH_FORMS = {("issue", "view"), ("issue", "list"), ("pr", "view"), ("pr", "list"), ("pr", "diff"), ("pr", "checks"),
             ("run", "view"), ("run", "list")}
_GH_SWITCHES = {"-c", "--comments", "--log", "--log-failed", "--name-only", "--patch", "--required", "--no-color"}
_GH_VALUES = {"--repo": r"[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", "-R": None,
              "--state": r"open|closed|merged|all", "-s": None, "--limit": r"[0-9]+", "-L": None,
              "--json": r"[A-Za-z]+(,[A-Za-z]+)*"}
_GH_ALIAS = {"-R": "--repo", "-s": "--state", "-L": "--limit"}


def _gh_allowed(args: list[str]) -> bool:
    """#676: a read form, then numbers, switches from a closed list and value flags with checked values.

    Anything that opens a browser (`--web`), follows a run (`--watch`), runs a template or jq program, or calls the API
    is outside the list, as is every write form.
    """
    if tuple(args[:2]) not in _GH_FORMS:
        return False
    rest, i = args[2:], 0
    while i < len(rest):
        arg = rest[i]
        if arg in _GH_SWITCHES or re.fullmatch(r"[0-9]+", arg):
            pass
        elif arg in _GH_VALUES:
            i += 1
            rule = _GH_VALUES[_GH_ALIAS.get(arg, arg)]
            if i >= len(rest) or re.fullmatch(rule, rest[i]) is None:
                return False
        else:
            return False
        i += 1
    return True


def _check_argument(word: str, windows: bool) -> bool:
    """#815: no argument file (`@x`), device namespace (`//./x`) or config or project file attached to a short option.

    A path part (before a pytest `::`) or option value (`--rootdir=nul`) must not name a device. Devices exist only on
    Windows, so the POSIX reading, which drops the backslash of `c\\on`, is not checked for them.
    """
    if re.match(r"-[^-cp]*[cp].", word):
        return False
    value = word.partition("=")[2] if "=" in word.split("::")[0] else word
    if any(part.startswith("@") or re.match(r"[/\\]{2}", part) for part in {word, value}):
        return False
    # Win32 does not end a name at `:.` (`nul:.txt` is a device), so a path part holds no `:` but a leading `no:`.
    # The regex also denies `=` and a leading `-` in option values (`-o addopts=-x`), which this oracle allows.
    if ":" in value.split("::")[0].removeprefix("no:"):
        return False
    return not (windows and _names_device(word.split("::")[0], "/\\:="))


def oracle_allows(command: str, writable: bool) -> bool:
    if _CONTROL.search(command):
        return False
    try:
        # A garbled check argument cannot widen writable test execution, so only search and Git commands use the
        # empty-argument and dash rules.
        strict = not command.startswith("python ")
        readings = [_posix_words(command), _ps_words(command, strict), _cmd_words(command)]
    except Unclassified:
        return False
    # Some PowerShell versions drop a bare `--` before native arguments; only Git accepts it, as a no-op separator.
    if len({len([word for word in words if word != "--" or words[0] != "git"]) for words in readings}) != 1:
        return False
    return all(_classify(words, writable, windows=index > 0) for index, words in enumerate(readings))


def _regex_allows(command: str, writable: bool) -> bool:
    patterns = _ag_command_patterns(AgSpec().argv(None, None, "x", writable=writable))
    return any(pattern.fullmatch(command) for pattern in patterns)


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
    "git diff -- C:x", "python -m pyright", "rg #x", "rg -e #x", "rg -gx.md x", "rg --glob=x.md x", "rg -ex.y",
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
)


@pytest.mark.parametrize("command", GRANTED)
def test_granted_commands_pass_the_tokenizer_oracle(command):
    for writable in (False, True):
        assert _regex_allows(command, writable) and oracle_allows(command, writable), command


@pytest.mark.parametrize("command", GRANTED_WRITABLE)
def test_granted_check_commands_pass_the_tokenizer_oracle(command):
    assert _regex_allows(command, True) and oracle_allows(command, True), command


# #676: the read-only grant has pytest and gh read, the same capability as cc and cx; pyright stays writable-only.
GRANTED_READ_ONLY_CHECKS = (
    "python -m pytest", "python -m pytest -q -p no:cacheprovider tests/x.py", "python -m pytest -k slow -q",
    'python -m pytest "tests/x.py::test_a[b-c]"', "python -m pytest console.py",
    "gh issue view 676", "gh issue list", "gh issue list --state all --limit 20", "gh pr view 12 --comments",
    "gh pr list -R owner/repo -s open", "gh pr diff 12", "gh pr diff 12 --name-only --patch", "gh pr checks 12 --required",
    "gh run view 99 --log", "gh run view 99 --log-failed", "gh run list -L 5 --json status",
    'gh pr view 12 --json "title,state"', "gh --version", 'gh pr view 12 --json "title"',
    "python -m pytest --version", "python -m pytest --collect-only -q", "python -m pytest -x --maxfail=2 --tb=short",
    "python -m pytest -m serial tests", "python -m pytest -s -v tests/x.py::TestA::test_b",
    "python -m pytest -p no:cacheprovider -p no:randomly .", "python -m pytest -k test_a -m slow ./tests",
)
# #676 review: options outside the closed read-only pytest set: plugin and config loading, file writes, argument files.
DENIED_READ_ONLY_PYTEST = (
    "python -m pytest -p xdist", "python -m pytest -p pytest_cov", "python -m pytest -p no", "python -m pytest -pxdist",
    "python -m pytest -p nox", "python -m pytest -c pytest.ini", "python -m pytest -c x.ini tests",
    "python -m pytest -qc x.ini", "python -m pytest --rootdir=x", "python -m pytest --rootdir x",
    "python -m pytest --confcutdir=x", "python -m pytest -o addopts=-x", "python -m pytest -o pythonpath=x",
    "python -m pytest --override-ini=pythonpath=x", "python -m pytest -o cache_dir=x", "python -m pytest @args.txt",
    'python -m pytest "@args.txt"', "python -m pytest --basetemp=x", "python -m pytest --basetemp x",
    "python -m pytest --junitxml=x.xml", "python -m pytest --junit-xml=x.xml", "python -m pytest --log-file=x",
    "python -m pytest --log-file x", "python -m pytest -qx", "python -m pytest -rsxX", "python -m pytest -W error",
    "python -m pytest --import-mode=append", "python -m pytest --pyargs x", "python -m pytest -p n",
    "python -m pytest -p n -q", "python -m pytest -kx", "python -m pytest ../x.py", "python -m pytest /x/y.py",
    r"python -m pytest tests\x.py", "python -m pytest C:/x.py", 'python -m pytest "x.py[a]::b"', "python -m pytest --cov=peerhub", "python -m pytest --version=x",
    "python -m pytest --collect-onlyx", "python -m pytest --co-x", "python -m pytest ---version",
    # Round 2: -k and -m take bare words only; Bash quoting rebuilds options from pieces (cc denies every quote).
    'python -m pytest -k "not slow"', 'python -m pytest -m "not slow"', "python -m pytest -k 'a or b'",
    'python -m pytest "--basetemp=x"', "python -m pytest '--basetemp=x'", 'python -m pytest "--rootdir=x"',
    'python -m pytest "-c" x', "python -m pytest '-c' x", 'python -m pytest "-p" evil', "python -m pytest '-p' evil",
    'python -m pytest "@argfile"', "python -m pytest '@argfile'", 'python -m pytest -p "evil"',
    "python -m pytest -p 'evil'", 'python -m pytest -q"o" cache_dir=x', "python -m pytest -q'o' cache_dir=x",
    'python -m pytest --"basetemp=x"', r"python -m pytest \-c x", "python -m pytest -p $X", "python -m pytest -p `x`",
)
DENIED_READ_ONLY_CHECKS = (
    "python -m pyright", "python -m pyright peerhub", "python -m pytest CON", "python -m pytest -cnul",
    'python -m pytest "x\\" "; calc; "', "python -m pytest *", "python -m pytest; calc", "python -c pass",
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
                                     if command.startswith("python -m pytest") and '"' not in command])
def test_cc_read_only_grants_the_common_pytest_set(command):
    """cc denies every quote, so only the unquoted forms are shared."""
    assert _cc_grant_allows(command, writable=False), command


@pytest.mark.parametrize("command", DENIED)
def test_bypass_corpus_is_outside_the_grant(command):
    assert not _regex_allows(command, False) and not oracle_allows(command, False), command


@pytest.mark.parametrize("command", DENIED_WRITABLE)
def test_check_command_bypasses_are_outside_the_writable_grant(command):
    assert not _regex_allows(command, True) and not oracle_allows(command, True), command


_HEADS = ("rg", "grep", "git status", "git diff", "git log", "git show", "git ls-files", "python -m pytest",
          "python -m pyright", "gh pr view", "gh issue list", "gh run view", "gh pr diff", "gh pr checks",
          "git diff --no-ext-diff --no-textconv", "git show --no-ext-diff --no-textconv")
_FRAGMENTS = (
    "-n", "-i", "-e", "-g", "-t", "py", "-A", "2", "--files", "--glob", "--glob=", "--include", "--include=",
    "--max-depth=", "--hidden", "--pre=x", "-L", "--", "-", "--%", "x", "name", "a.b", "src", "src/", "jlink", "HEAD",
    "HEAD~1:", "main..HEAD", ".", "..", "/", "\\", "C:", "~", "'", '"', "*", "?", "[", "]", "{", "}", ",", "!", "$",
    "`", "%", "^", "&", "|", ";", "<", ">", "(", ")", "#", "@", ":", "=", " ", "\t", "\u00a0", "\u2013", "\u201c",
    "\u2018", "\u00e9", "\U0001f600", "\\\"", "''", '""', "Con", "nul.txt", "com1", "-c", "::", ":.",  # #815
)
# Few characters joined into longer words reach quote adjacency, escaped quotes and dash words more often.
_FOCUSED = ("-e", "-g", "--include", '"', '""', "-", ".", ":", "a", " ", "\\", "'", "#", "--", "-n", "x y", "/", "*")


@pytest.mark.parametrize(("fragments", "length"), [(_FRAGMENTS, 3), (_FOCUSED, 5)], ids=["broad", "focused"])
@pytest.mark.parametrize("writable", [False, True])
def test_every_regex_grant_passes_the_tokenizer_oracle(writable, fragments, length):
    """Differential fuzz: the regex must never grant a command the token-level oracle denies."""
    rng = random.Random(789)
    patterns = _ag_command_patterns(AgSpec().argv(None, None, "x", writable=writable))
    escapes = []
    for _ in range(50_000):
        words = ["".join(rng.choices(fragments, k=rng.randint(1, length))) for _ in range(rng.randint(0, 5))]
        command = " ".join([rng.choice(_HEADS), *words])
        if any(pattern.fullmatch(command) for pattern in patterns) and not oracle_allows(command, writable):
            escapes.append(command)
    assert not escapes, escapes[:10]
