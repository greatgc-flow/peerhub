"""#789/#676: the token-level command grant shared by every adapter: one policy, one code path.

The classifier splits a command the way each candidate runner would (POSIX sh, PowerShell, and cmd followed by MSVC
argv rules) and checks every resulting token against per-command flag, value and operand rules. A tokenizer that meets
anything it cannot classify (expansion, operators, unbalanced quotes, PowerShell parameter quirks) denies, and the
readings must agree on the number of arguments.

cc enforces it at run time through a PreToolUse hook (`cc_bash_gate`). agy offers no per-command hook, so the ag grant
stays a static regex and its tests check every command the regex grants against this classifier (#789).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Collection

from peerhub.extensions.adapters.python_grant import DEVICE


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


_PS_SINGLE = "'‘’‚‛"
_PS_DOUBLE = '"“”„'


def _ps_words(line: str, strict: bool = True) -> list[str]:
    """PowerShell argument mode for a native command, then the value checks its re-quoting needs."""
    words: list[str] = []
    word: str | None = None
    bare_dash = False  # the token started with a bare dash: Windows PowerShell splits such tokens at '.' and ':'
    raw = ""
    i = 0
    while i < len(line):
        c = line[i]
        if c.isspace() or c in "᠎​":
            if word is not None:
                words.append(_ps_value(word, bare_dash, raw, strict))
            word, raw = None, ""
            i += 1
            continue
        if word is None:
            bare_dash = c == "-"
            if c in "@#–—―":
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
        elif c in "|&;<>(){}$`,–—―" or not c.isascii():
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
            or (strict and bare_dash and re.search(r"[.:'\"‘-„]", raw))):
        raise Unclassified  # dropped empty args, re-quoting of quotes or odd backslashes, stop-parsing, split tokens
    return word


def _cmd_words(line: str) -> list[str]:
    """cmd's pass over the line (quote state toggled by every double quote), then MSVC argv splitting."""
    out, quoted, i = "", False, 0
    while i < len(line):
        c = line[i]
        if c == "!" or (c == "%" and line.count("%") > 1):
            raise Unclassified  # variable expansion, also inside quotes; one unpaired `%` stays literal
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


# (operand, may_be_new): a plain file or directory inside the workspace, reached through no link. It must exist unless
# `may_be_new`, which a command that writes passes for the names it may create.
PathCheck = Callable[[str, bool], bool]


def _search_allowed(args: list[str], switches: str, value_flags: str, long_values: set[str], listing: bool,
                    path_ok: PathCheck | None = None) -> bool:
    """Switches, value flags, one pattern (positional or -e) or --files, then at least one path: `.`, or any operand
    `path_ok` checks on the filesystem (the cc gate), since a path can name a link (#787). Without a path rg and grep
    read a piped stdin and hang (#875). Paths come last: one terminal `.` without `path_ok` (ag), else checked
    paths only."""
    pattern = files = path = False
    i = 0
    while i < len(args):
        arg = args[i]
        name, eq, value = arg.partition("=")
        if path and (path_ok is None or arg.startswith("-")):
            return False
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
        elif pattern or files:
            if arg != "." and (path_ok is None or not path_ok(arg, False)):
                return False  # a path operand can name a link (#787)
            path = True
        else:
            pattern = True
        i += 1
    return pattern != files and path


_GIT_FLAGS = {"--short", "--porcelain", "--porcelain=v1", "--porcelain=v2", "--branch", "--oneline", "--stat",
              "--name-only", "--name-status", "--cached", "--staged", "--check", "--summary", "--no-color",
              "--no-ext-diff", "--no-textconv", "--max-count", "--untracked-files=no", "--untracked-files=normal",
              "-sb", "-s", "-b", "-n", "-uno", "--"}  # #832: all-untracked status lists names behind a junction
_GIT_GUARD = ["--no-ext-diff", "--no-textconv"]
_REV = r"[A-Za-z0-9_][A-Za-z0-9_.~@-]*(/[A-Za-z0-9_][A-Za-z0-9_.~@-]*)*"
_PATH_SEGMENT = re.compile(r"\.|\.*[A-Za-z0-9_+-][A-Za-z0-9_.+-]*")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def names_device(arg: str, separators: str) -> bool:
    """#815: Windows opens a device for a last name, ignoring `.` names, whose part before the first dot is reserved.

    Trailing spaces before the dot do not count. Only the last name matters: `con/x` is a file in a folder.
    """
    names = [name for name in re.split(f"[{re.escape(separators)}]", arg) if name not in ("", ".")]
    return bool(names) and DEVICE.fullmatch(names[-1].split(".")[0].rstrip(" ")) is not None


# Named formats and dates, or one placeholder without `%G` (signature checks run gpg). cmd leaves one unpaired `%`.
GIT_PRETTY = r"--(format|pretty)=(oneline|short|medium|full|fuller|reference|raw|%[HhTtPpsbBdDNe]|%[ac][nNeElLdDrtiIsh])"
GIT_DATE = r"--date=(relative|local|iso|iso-strict|rfc|short|raw|human|unix|default)"


def _git_operand(arg: str) -> bool:
    if arg in _GIT_FLAGS or re.fullmatch(r"-[0-9]+|--max-count=[0-9]+", arg):
        return True
    rev, colon, rest = arg.partition(":")
    if colon and (re.fullmatch(_REV, rev) is None or len(rev.split("/")[0]) < 2):
        return False  # a one-letter prefix is a drive
    rest = rest if colon else arg
    if names_device(rest, "/"):
        return False
    if re.fullmatch(_REV, rest):
        return True
    segments = [segment for segment in rest.split("/") if segment]
    return (rest[:1] not in ("", "/", "-") and bool(segments)
            and all(_PATH_SEGMENT.fullmatch(segment) for segment in segments))


# cc only: `git grep` (no -O pager, untracked or no-index search), `git mv` and gh read commands.
_GIT_GREP_FLAG = re.compile(r"-[nilwvcEFIhHLqz]+|-[ABCm][0-9]+|--(count|name-only|files-with-matches|ignore-case|"
                            r"line-number|word-regexp|invert-match|heading|break|cached|fixed-strings|extended-regexp|"
                            r"max-depth=[0-9]+)|--")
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
            if i >= len(rest) or rule is None or re.fullmatch(rule, rest[i]) is None:
                return False
        else:
            return False
        i += 1
    return True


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
                    or names_device(path, "/")):
                return False
        i += 1
    return True


_GIT_LOG_PATCH = re.compile(r"-[pwRu]+|--patch|-U[0-9]+|--unified=[0-9]+|--diff-merges=[a-z0-9-]+")


def _guarded_log_allowed(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-G", "-S"):
            i += 1
            if i >= len(args) or args[i][:1] in ("-", "@"):
                return False
        elif line_range := re.fullmatch(r"-L[0-9]+,[0-9]+:(.+)", arg):
            if ":" in line_range.group(1) or not _git_operand(line_range.group(1)):
                return False
        elif not (_GIT_LOG_PATCH.fullmatch(arg) or _git_operand(arg)):
            return False
        i += 1
    return True


def _git_grep_allowed(args: list[str]) -> bool:
    pattern = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-e", "-A", "-B", "-C", "-m"):
            i += 1
            if i >= len(args) or (arg != "-e" and not args[i].isdigit()) or args[i].startswith("-"):
                return False
            pattern = pattern or arg == "-e"
        elif _GIT_GREP_FLAG.fullmatch(arg):
            pass
        elif not pattern:
            if arg[:1] in ("-", "@"):
                return False
            pattern = True
        elif not _git_operand(arg) or ":" in arg:
            return False
        i += 1
    return pattern


def _display_args(args: list[str]) -> list[str] | None:
    """log and guarded show: at most one `--date=` and one `--format=`/`--pretty=` word, removed; None for a second
    or for one after the first `--` (E6: Git reads it as a pathspec there)."""
    pretty = [arg for arg in args if re.fullmatch(GIT_PRETTY, arg)]
    dates = [arg for arg in args if re.fullmatch(GIT_DATE, arg)]
    after = args[args.index("--") + 1:] if "--" in args else []
    if len(pretty) > 1 or len(dates) > 1 or set(after) & {*pretty, *dates}:
        return None
    return [arg for arg in args if arg not in (*pretty, *dates)]


def _classify(words: list[str], writable: bool, windows: bool, packages: Collection[str], read_only_checks: bool,
              path_ok: PathCheck | None = None) -> bool:
    # After the first `--` Git takes every word as an operand. The forms below would still read a dash word there as a
    # flag, or as an option with a value, and leave an operand unchecked.
    if words[:1] == ["git"] and "--" in words and any(word.startswith("-") for word in words[words.index("--") + 1:]):
        return False
    if words[:1] == ["rg"]:
        return _search_allowed(words[1:], _RG_SWITCHES, "ABCmtTg", {"--glob", "--max-depth"}, True, path_ok)
    if words[:1] == ["grep"]:
        # Windows grep is an MSYS binary whose runtime glob-expands each argv word after PowerShell drops its quotes,
        # so a glob character anywhere is a runner expansion the oracle cannot classify.
        if any(set(word) & set("*?[{") for word in words):
            return False
        return _search_allowed(words[1:], _GREP_SWITCHES, "ABCm", {"--include"}, False)
    # #832: behind the guard flags, log patches and pickaxe searches run no textconv or external diff (cc grant).
    if words[:1] == ["git"] and len(words) > 3 and words[1] == "log" and words[2:4] == _GIT_GUARD:
        rest = _display_args(words[4:])
        return rest is not None and _guarded_log_allowed(rest)
    if words[:1] == ["git"] and len(words) > 1 and words[1] in ("status", "log", "ls-files"):
        rest = _display_args(words[2:]) if words[1] == "log" else words[2:]
        return rest is not None and all(_git_operand(arg) for arg in rest)
    # #832: diff and show run configured diff programs unless the guard flags come first.
    if words[:1] == ["git"] and len(words) > 3 and words[1] in ("diff", "show") and words[2:4] == _GIT_GUARD:
        rest = _display_args(words[4:]) if words[1] == "show" else words[4:]
        return rest is not None and all(_git_operand(arg) for arg in rest)
    if words[:2] == ["git", "grep"]:
        return _git_grep_allowed(words[2:])
    if writable and words[:2] == ["git", "mv"]:
        operands = [arg for arg in words[2:] if arg not in ("-f", "-k", "-n", "-v", "--")]
        # Git writes through a link on the way to the source or the destination, so each operand is checked on disk.
        return path_ok is not None and len(operands) >= 2 and all(
            ":" not in arg and _git_operand(arg) and arg not in _GIT_FLAGS and path_ok(arg, True) for arg in operands)
    if words[:2] == ["gh", "--version"]:
        return len(words) == 2
    if words[:1] == ["gh"]:
        return _gh_allowed(words[1:])
    if (python := python_command(words)) is None:
        return False
    flags, check_words = python
    # -I ignores PYTHONDONTWRITEBYTECODE, so it needs -B to keep __pycache__ out of the workspace (#1080).
    if "-I" in flags and "-B" not in flags:
        return False
    # #676: pytest is granted in both modes, with a closed option set when read-only (common to cc and ag); Pyright
    # when writable, and for cc read-only asks without its file-writing options. #1080: ag passes -I -B (isolated mode, no bytecode).
    if check_words[:2] == ["-m", "pytest"] and not writable:
        return _pytest_read_only_allowed(check_words[2:])
    if check_words[:2] == ["-m", "pyright"] and not writable:
        return (read_only_checks and _read_only_check_args(check_words[2:])
                and all(_check_argument(word, windows) for word in check_words[2:]))
    if len(check_words) > 1 and check_words[0] == "-m" and check_words[1] in ("pytest", "pyright"):
        return all(_check_argument(word, windows) for word in check_words[2:])
    # #676 (read-only too, owner 2026-12-16): `python -m <workspace package>[.sub]*` and `python <relative script>.py`,
    # never `-c` or another module. -I drops the workspace from sys.path, so -m would run an installed namesake.
    if check_words[:1] == ["-m"] and "-I" not in flags:
        names = (check_words[1] if len(check_words) > 1 else "").split(".")
        known = (names[0] in packages and all(_IDENTIFIER.fullmatch(name) for name in names)
                 and not any(DEVICE.fullmatch(name) for name in names[1:]))
        return known and all(_script_argument(word, windows) for word in check_words[2:])
    if check_words and script_path(check_words[0]):
        return all(_script_argument(word, windows) for word in check_words[1:])
    return False


# #676 owner decision 2026-12-16: interpreter flags that change no grant, allowed before the script or module.
_PYTHON_FLAGS = frozenset({"-B", "-u", "-I"})


def python_command(words: list[str]) -> tuple[frozenset[str], list[str]] | None:
    """For `python [-B|-u|-I|-X utf8]... REST`: the flags given (`-X` for `-X utf8`) and REST; None for another
    command. Any other option, including another `-X` value, starts REST, where nothing grants it."""
    if words[:1] != ["python"]:
        return None
    flags: set[str] = set()
    i = 1
    while i < len(words):
        if words[i] in _PYTHON_FLAGS:
            flags.add(words[i])
            i += 1
        elif words[i:i + 2] == ["-X", "utf8"]:
            flags.add("-X")
            i += 2
        else:
            break
    return frozenset(flags), words[i:]


# #786: report, cache and config options that write files, denied to read-only check runs; `-o` (ini override) and
# bundled short options (a cluster can end in `-o`) too.
_READ_ONLY_WRITE_OPTIONS = ("--junitxml", "--junit-xml", "--result-log", "--resultlog", "--basetemp", "--rootdir",
                            "--override-ini", "--html", "--log-file", "--json-report", "--cov", "--debug",
                            "--cache-clear", "cache_dir", "addopts", "log_file", "--outputjson", "--createstub")


def _read_only_check_args(args: list[str]) -> bool:
    return not any(option in arg for arg in args for option in _READ_ONLY_WRITE_OPTIONS) and not any(
        re.match(r"-(o|[A-Za-z]{2})", arg) for arg in args)


def _script_argument(word: str, windows: bool) -> bool:
    """Script and module arguments: the check rules, short options of plain letters, and every path part relative
    (no root, drive, `..`, `:` or backslash), also after `=`."""
    if word.startswith("-") and not word.startswith("--"):
        return re.fullmatch(r"-[A-Za-z0-9_]*", word) is not None and _check_argument(word, windows)
    value = word.partition("=")[2] if word.startswith("--") else word
    return (_check_argument(word, windows) and ":" not in word and "\\" not in word and not value.startswith("/")
            and ".." not in value.split("/") and not names_device(value, "/"))


def script_path(arg: str) -> bool:
    """A relative `.py` path of plain names: no root, drive, home, `..`, backslash, `:` or device name."""
    segments = arg.split("/")
    return (arg.endswith(".py") and arg[:1] not in ("-", "/", "~", "@", "\\") and ":" not in arg and "\\" not in arg
            and all(segment and segment != ".." and re.fullmatch(r"[A-Za-z0-9_.+-]+", segment) for segment in segments)
            and not names_device(arg, "/\\:="))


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
    if ":" in value.split("::")[0].removeprefix("no:"):
        return False
    return not (windows and names_device(word.split("::")[0], "/\\:="))


# cc profile (#786, #831): plain unquoted words only (the headless note says so), no findstr (/S follows junctions) or
# grep (an MSYS program on Windows, which can follow emulated links the gate's Win32 lstat sees as files), and every
# argument relative: no root, `..` name or drive. The gate checks rg path operands on the filesystem
# (`cc_bash_gate.path_check`); rg is a native program with the gate's path semantics.
_CC_SHELL_CHARS = frozenset("{}~$%`\"'\\")
_CC_DENIED_HEADS = frozenset({"grep", "findstr"})


def _cc_word_ok(word: str) -> bool:
    for value in (word, word.partition("=")[2]):
        if value.startswith("/") or ".." in value.split("/") or re.match(r"[A-Za-z]:", value):
            return False
    return True


def _cc_allowed(command: str, words: list[str]) -> bool:
    return (not _CC_SHELL_CHARS & set(command) and words[:1] != [] and words[0] not in _CC_DENIED_HEADS
            and all(_cc_word_ok(word) for word in words[1:]))


def _readings(command: str, bash_only: bool) -> list[list[str]] | None:
    if _CONTROL.search(command):
        return None
    try:
        if bash_only:
            words = _posix_words(command)
            return [words] if _cc_allowed(command, words) else None
        # A garbled check argument cannot widen writable test execution, so only search and Git commands use the
        # empty-argument and dash rules.
        strict = not command.startswith("python ")
        readings = [_posix_words(command), _ps_words(command, strict), _cmd_words(command)]
    except Unclassified:
        return None
    # Some PowerShell versions drop a bare `--` before native arguments; only Git accepts it, as a no-op separator.
    if len({len([word for word in words if word != "--" or words[0] != "git"]) for words in readings}) != 1:
        return None
    # E4: the lone `%` cmd keeps literal belongs only in one log or show `--format=%X` placeholder
    percent = [word for word in readings[0] if "%" in word]
    if percent and (readings[0][:2] not in (["git", "log"], ["git", "show"]) or len(percent) > 1
                    or not re.fullmatch(GIT_PRETTY, percent[0])):
        return None
    return readings


def command_words(command: str, *, bash_only: bool = False) -> list[str] | None:
    """The command's arguments when every runner reading agrees on them, else None."""
    readings = _readings(command, bash_only)
    return None if readings is None else readings[0]


def allows(command: str, *, writable: bool, packages: Collection[str] = (), read_only_checks: bool = False,
           bash_only: bool = False, path_ok: PathCheck | None = None) -> bool:
    """True when every runner reading of `command` is a granted command. `packages` are the workspace packages the
    ask may run with `python -m`; `read_only_checks` also grants Pyright to read-only asks (cc).

    `bash_only` is the cc profile. cc's Bash tool always runs a POSIX shell, so the command is read only as POSIX sh,
    with the Windows device checks still on (Git Bash on Windows opens devices too), and cc's stricter shell rules
    apply (`_cc_allowed`). ag's runner varies, so ag reads all three. `path_ok` checks `rg` and `git mv` path operands
    on the filesystem; without it (ag, whose static rules cannot) every `rg` path but `.` and every `git mv` is denied.
    """
    readings = _readings(command, bash_only)
    if readings is None:
        return False
    return all(_classify(words, writable, bash_only or index > 0, packages, read_only_checks, path_ok)
               for index, words in enumerate(readings))
