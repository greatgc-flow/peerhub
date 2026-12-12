"""Fail-closed check for Codex execpolicy `.rules` files before a cx ask (#978).

cx asks pass `--ignore-rules` because an `allow` rule runs its command outside the sandbox without asking. That flag
also drops `forbidden` and `prompt` rules, so a deny the owner wrote would silently stop applying. Before launch this
scans the rule files Codex would load; any decision other than `allow` refuses the ask unless the owner opts out with
`PEERHUB_CX_KEEP_RULES=1`, which launches without `--ignore-rules` (rules, including allow rules, then apply).
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path

KEEP_RULES_ENV = "PEERHUB_CX_KEEP_RULES"
# Internal per-delivery launch option: never configured, only set when the owner opted out above.
KEEP_RULES_OPTION = "keep_execpolicy_rules"
_MAX_RULE_BYTES = 1 << 20
_DECISION = re.compile(r"""\bdecision\s*=\s*(?:"([^"\n]*)"|'([^'\n]*)')""")


class RulesRefusal(ValueError):
    """A rule file PeerHub cannot honour under `--ignore-rules`; the message names the file."""


def keep_rules(env: Mapping[str, str]) -> bool:
    return next((value for name, value in env.items() if name.upper() == KEEP_RULES_ENV), "").strip() == "1"


def rule_directories(workspace: Path, env: Mapping[str, str]) -> list[Path]:
    """The user rules folder plus every project `.codex/rules` from the workspace upward (a superset is safe)."""
    codex_home = next((value for name, value in env.items() if name.upper() == "CODEX_HOME" and value), None)
    directories = [Path(codex_home) / "rules" if codex_home else Path.home() / ".codex" / "rules"]
    try:
        start = workspace.resolve()
    except OSError:
        start = workspace.absolute()
    directories += [folder / ".codex" / "rules" for folder in (start, *start.parents)]
    return list(dict.fromkeys(directories))


def _rule_files(directory: Path) -> Iterator[Path]:
    try:
        if not directory.is_dir():
            return
        entries = sorted(directory.iterdir())
    except OSError as exc:
        raise RulesRefusal(f"cannot list Codex rules folder {directory}: {exc.strerror or exc}") from exc
    yield from (entry for entry in entries if entry.suffix == ".rules")


def _decisions(path: Path) -> list[str]:
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_RULE_BYTES + 1)
    except OSError as exc:
        raise RulesRefusal(f"cannot read Codex rules file {path}: {exc.strerror or exc}") from exc
    if len(data) > _MAX_RULE_BYTES:
        raise RulesRefusal(f"Codex rules file {path} is larger than {_MAX_RULE_BYTES} bytes and was not scanned")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RulesRefusal(f"Codex rules file {path} is not UTF-8 and was not scanned") from exc
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return [double or single for double, single in _DECISION.findall(code)]


def check_rules(workspace: Path, env: Mapping[str, str]) -> None:
    """Raise RulesRefusal when a rule Codex would load decides anything other than `allow`."""
    for directory in rule_directories(workspace, env):
        for path in _rule_files(directory):
            blocking = sorted({decision for decision in _decisions(path) if decision.strip() != "allow"})
            if blocking:
                raise RulesRefusal(
                    f"Codex rules file {path} has {'/'.join(blocking)} rules. PeerHub launches cx asks with "
                    f"--ignore-rules for sandbox safety (an allow rule runs outside the sandbox), which would drop "
                    f"them. Remove those rules, or set {KEEP_RULES_ENV}=1 to launch with all your rules applied, "
                    f"allow rules included.")
