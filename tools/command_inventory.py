"""Canonical public CLI command inventory, derived from the actual argparse parser.

  python tools/command_inventory.py          # print the derived inventory
  python tools/command_inventory.py --write  # regenerate docs/implementation/command_inventory.json
  python tools/command_inventory.py --check  # exit 1 when the committed file diverges from the parser
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "docs" / "implementation" / "command_inventory.json"


def _subcommands(parser: argparse.ArgumentParser) -> Iterator[tuple[str, argparse.ArgumentParser]]:
    for action in parser._actions:  # noqa: SLF001 - argparse exposes no public walker
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            yield from action.choices.items()


def help_paths(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    """Yield root help and every reachable command spelling, including aliases."""
    yield prefix
    for name, child in _subcommands(parser):
        yield from help_paths(child, (*prefix, name))


def _options(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    """Every published argument of ONE parser level: options (all aliases) and positionals (flags == [dest])."""
    out: list[dict[str, Any]] = []
    for a in parser._actions:  # noqa: SLF001 - argparse exposes no public walker
        if isinstance(a, (argparse._HelpAction, argparse._SubParsersAction)):  # noqa: SLF001
            continue
        if a.help == argparse.SUPPRESS:
            continue
        positional = not a.option_strings
        out.append({"flags": [a.dest] if positional else list(a.option_strings), "dest": a.dest, "positional": positional,
                    "required": bool(a.required) if not positional else a.nargs not in ("?", "*"),
                    "takes_value": a.nargs != 0, "default": a.default if isinstance(a.default, (str, int, float, bool, type(None))) else repr(a.default)})
    return sorted(out, key=lambda o: o["flags"][0])


def _walk(parser: argparse.ArgumentParser, path: tuple[str, ...], leaves: list[dict[str, Any]],
          groups: list[dict[str, Any]], aliases: tuple[str, ...] = ()) -> None:
    node: dict[str, Any] = {"command": " ".join(path), "options": _options(parser)}
    if aliases:
        node["aliases"] = list(aliases)
    children = list(_subcommands(parser))
    if not children:
        leaves.append(node)
        return
    if path:  # intermediate level (the root is reported as global_options)
        groups.append(node)
    names: dict[argparse.ArgumentParser, list[str]] = {}
    for name, child in children:
        names.setdefault(child, []).append(name)
    for child, (name, *other_names) in names.items():
        alias_paths = tuple(" ".join((*path, alias)) for alias in other_names)
        alias_paths += tuple(f"{parent} {child_name}" for parent in aliases for child_name in (name, *other_names))
        _walk(child, (*path, name), leaves, groups, alias_paths)


def derive(parser: argparse.ArgumentParser | None = None) -> dict[str, Any]:
    if parser is None:
        from peerhub.cli.app import build_parser

        parser = build_parser()
    leaves: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    _walk(parser, (), leaves, groups)
    inventory: dict[str, Any] = {
        "program": parser.prog, "global_options": _options(parser), "groups": sorted(groups, key=lambda c: c["command"]),
        "commands": sorted(leaves, key=lambda c: c["command"]),
    }
    if any(leaf["command"] == "explain" for leaf in leaves):
        from peerhub.cli.lessons import lesson_index

        inventory["explain_topics"] = [lesson["id"] for lesson in lesson_index()]
    return inventory


def option_keys(inv: dict[str, Any]) -> list[str]:
    """One key per published argument alias at EVERY level: '* --db', 'diag quota --json', 'peer get <positional dest>'."""
    nodes = [("*", inv["global_options"])] + [(c["command"], c["options"]) for c in inv["groups"] + inv["commands"]]
    return sorted(f"{cmd} {flag}" for cmd, opts in nodes for o in opts for flag in o["flags"])


def render(inv: dict[str, Any]) -> str:
    return json.dumps(inv, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true", help="regenerate the committed inventory file")
    ap.add_argument("--check", action="store_true", help="fail when the committed file diverges from the parser")
    a = ap.parse_args(argv)
    text = render(derive())
    if a.write:
        INVENTORY.write_text(text, encoding="utf-8", newline="\n")
    elif a.check:
        if not INVENTORY.is_file() or INVENTORY.read_text(encoding="utf-8") != text:
            print("command inventory diverges from the parser: run tools/command_inventory.py --write", file=sys.stderr)
            return 1
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
