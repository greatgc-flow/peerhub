"""Fail-closed check for Codex execpolicy `.rules` files before a cx launch (#978).

cx asks pass `--ignore-rules` because an `allow` rule runs its command outside the sandbox without asking. That flag
also drops `forbidden` and `prompt` rules, so a deny the owner wrote would silently stop applying. Before launch this
scans the rule files Codex would load. A file counts as allow-only when every `decision` in it is provably the literal
`"allow"`; anything else (another value, a computed or parenthesised value, a construct the scanner cannot classify)
refuses the launch and names the file. The owner may opt out with `PEERHUB_CX_KEEP_RULES=1`, which launches without
`--ignore-rules` (rules, including allow rules, then apply). The ask opt-out requires a single writable ask.
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

KEEP_RULES_ENV = "PEERHUB_CX_KEEP_RULES"
# Internal per-delivery launch option: never configured, only set when the owner opted out above.
KEEP_RULES_OPTION = "keep_execpolicy_rules"
KEEP_RULES_CHAIN_REFUSAL = (f"{KEEP_RULES_ENV}=1 applies to a single ask only; a chain launches every step with "
                            f"--ignore-rules. Unset it for chains, or run the steps as separate asks.")
_MAX_RULE_BYTES = 1 << 20
# The only spellings accepted as an allow decision: the keyword and a bare one-quoted literal, nothing else.
_ALLOW_KEYWORD = re.compile(r"""decision\s*=\s*(?:"allow"|'allow')""")
# Names whose use would let a rule reach `prefix_rule` or another file indirectly.
_RULE_FUNCTION = "prefix_rule"
_UNSAFE_CALLS = frozenset({"load", "getattr", "eval", "exec"})


class RulesRefusal(ValueError):
    """PeerHub cannot honour a rule file or the keep-rules opt-out for this launch."""


def keep_rules(env: Mapping[str, str]) -> bool:
    return next((value for name, value in env.items() if name.upper() == KEEP_RULES_ENV), "").strip() == "1"


def _env_value(env: Mapping[str, str], wanted: str) -> str | None:
    return next((value for name, value in env.items() if name.upper() == wanted and value), None)


def rule_directories(workspace: Path, env: Mapping[str, str]) -> list[Path]:
    """The user rules folder plus every project `.codex/rules` from the workspace upward (a superset is safe).

    A relative CODEX_HOME is resolved the way the child resolves it: against its launch directory, the workspace.
    """
    try:
        start = workspace.resolve()
    except OSError:
        start = workspace.absolute()
    codex_home = _env_value(env, "CODEX_HOME")
    directories = [start / codex_home / "rules" if codex_home else Path.home() / ".codex" / "rules"]
    directories += [folder / ".codex" / "rules" for folder in (start, *start.parents)]
    return list(dict.fromkeys(directories))


def _rule_files(directory: Path) -> Iterator[Path]:
    # Only a missing folder means "no rules". Anything else (denied, not a folder) is unknown, so refuse.
    try:
        entries = sorted(directory.iterdir())
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RulesRefusal(f"cannot list Codex rules folder {directory}: {exc.strerror or exc}") from exc
    yield from (entry for entry in entries if entry.suffix == ".rules")


def _read(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_RULE_BYTES + 1)
    except OSError as exc:
        raise RulesRefusal(f"cannot read Codex rules file {path}: {exc.strerror or exc}") from exc
    if len(data) > _MAX_RULE_BYTES:
        raise RulesRefusal(f"Codex rules file {path} is larger than {_MAX_RULE_BYTES} bytes and was not scanned")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RulesRefusal(f"Codex rules file {path} is not UTF-8 and was not scanned") from exc


def blocking_decisions(text: str) -> list[str]:
    """Why `text` is not provably allow-only; empty when every decision is the literal "allow".

    Starlark is parsed with Python's grammar. Text that does not parse, or any construct that could set a decision
    without a literal `decision="allow"` keyword, is reported rather than guessed at.
    """
    try:
        tree = ast.parse(text, mode="exec")
    except (SyntaxError, ValueError):
        return ["unparseable content"]
    found: list[str] = []
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if isinstance(node, ast.keyword):
            if node.arg is None:
                found.append(f"keyword unpacking (**) at line {line}")
            elif node.arg == "decision":
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value != "allow":
                    found.append(f"{value.value} rules")
                elif not _ALLOW_KEYWORD.fullmatch(ast.get_source_segment(text, node) or ""):
                    found.append(f"a decision that is not the literal \"allow\" at line {line}")
        elif isinstance(node, ast.Starred):
            found.append(f"argument unpacking (*) at line {line}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _UNSAFE_CALLS:
                found.append(f"{func.id}() at line {line}")
            elif isinstance(func, ast.Name) and func.id == _RULE_FUNCTION and len(node.args) > 1:
                found.append(f"a positional decision at line {line}")  # prefix_rule(pattern, decision, ...)
            elif not isinstance(func, ast.Name):
                found.append(f"an indirect call at line {line}")
        elif isinstance(node, ast.Name) and node.id in ("decision", _RULE_FUNCTION) and id(node) not in called:
            found.append(f"an indirect use of {node.id} at line {line}")
        elif isinstance(node, ast.arg) and node.arg == "decision":
            found.append(f"a decision parameter at line {line}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "decision" in node.value:
            found.append(f"a \"decision\" string at line {line}")
    return list(dict.fromkeys(found))


def check_rules(workspace: Path, env: Mapping[str, str]) -> None:
    """Raise RulesRefusal unless every rule Codex would load is provably an `allow` decision."""
    for directory in rule_directories(workspace, env):
        for path in _rule_files(directory):
            blocking = blocking_decisions(_read(path))
            if blocking:
                raise RulesRefusal(
                    f"Codex rules file {path} has {'; '.join(blocking)}. PeerHub launches cx with --ignore-rules "
                    f"for sandbox safety (an allow rule runs outside the sandbox), which would drop any rule that is "
                    f"not a literal allow. Remove those rules, or set {KEEP_RULES_ENV}=1 to launch a single writable ask "
                    f"with all your rules applied, allow rules included.")


def execpolicy_guard(workspace: Path, env: Mapping[str, str], *, writable: bool = True, chain: bool = False) -> bool:
    """Run the pre-launch check; True means keep rules (launch without `--ignore-rules`).

    Raises RulesRefusal when ignoring rules would drop a non-allow rule, or when keep-rules is set for a
    read-only ask or a chain. Standalone tools omit the ask-specific `writable` argument.
    """
    if keep_rules(env):
        if chain:
            raise RulesRefusal(KEEP_RULES_CHAIN_REFUSAL)
        if not writable:
            raise RulesRefusal(f"{KEEP_RULES_ENV}=1 requires a writable cx ask. Unset it for a read-only ask.")
        return True
    check_rules(workspace, env)
    return False


def ignore_rules_args(workspace: Path, env: Mapping[str, str]) -> list[str]:
    """`["--ignore-rules"]`, or `[]` under the keep-rules opt-out, for direct `codex exec` launches (tools)."""
    return [] if execpolicy_guard(workspace, env) else ["--ignore-rules"]
