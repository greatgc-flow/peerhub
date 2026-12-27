"""Shared argparse behavior for the PeerHub CLI."""
from __future__ import annotations

import argparse
import re
import sys
from typing import Any, NoReturn, TYPE_CHECKING, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.cli.support import error_line

WORKSPACE_OPTIONS = ("-w", "--workspace")


class ArgumentParser(argparse.ArgumentParser):
    _chosen: ArgumentParser | None = None  # the subcommand this parse chose
    _parent: ArgumentParser | None = None  # the parser that chose this one

    def parse_known_args(self, *args: Any, **kwargs: Any) -> Any:
        self._chosen = None
        return super().parse_known_args(*args, **kwargs)

    def _elsewhere(self, value: str) -> str | None:
        """The full command when exactly one listed subcommand of another level has this name."""
        top = self
        while top._parent is not None:
            top = top._parent
        found: list[str] = []
        todo = [(top, top.prog)]
        while todo:
            parser, path = todo.pop()
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage]
                    group = cast("Subparsers", action)
                    for listed in group._choices_actions:  # pyright: ignore[reportPrivateUsage]
                        if listed.dest == value:
                            found.append(f"{path} {listed.dest}")
                        todo.append((group.choices[listed.dest], f"{path} {listed.dest}"))
        return found[0] if len(found) == 1 else None

    def _check_value(self, action: argparse.Action, value: str) -> None:
        choice_action = action
        choices = (
            cast("Subparsers", choice_action).choices
            if isinstance(choice_action, argparse._SubParsersAction)  # pyright: ignore[reportPrivateUsage]
            else None
        )
        try:
            super()._check_value(action, value)  # pyright: ignore[reportPrivateUsage]
        except argparse.ArgumentError as exc:
            if choices is not None:
                command = self._elsewhere(value) or (
                    f"{self.prog} {next(iter(choices))}" if len(choices) == 1 else self.prog)
                self.error(str(exc), hint=f"{command} --help")
            raise
        if choices is not None:
            choices[value].prog = f"{self.prog} {value}"  # The shared parser advertises the name used on this invocation.
            choices[value]._parent = self
            self._chosen = choices[value]

    def error(self, message: str, hint: str | None = None) -> NoReturn:
        deepest = self
        while deepest._chosen is not None:
            deepest = deepest._chosen
        error_line("invalid_arguments", message, hint or f"{deepest.prog} --help")
        if re.fullmatch(r"argument -\S+: expected one argument", message):
            explanation = "Your shell may have dropped an empty value."
            if deepest.prog.endswith(" ask"):
                explanation += " Nothing was sent."
            print(explanation, file=sys.stderr)
        elif deepest.prog.endswith(" ask") and message == "argument --stream must not be blank":
            print("Omit --stream to use the default stream.", file=sys.stderr)
        exc = SystemExit(INVALID_ARGUMENTS_EXIT)
        setattr(exc, "argument_error", message)
        setattr(exc, "argument_hint", hint)
        raise exc


if TYPE_CHECKING:
    Subparsers = argparse._SubParsersAction[ArgumentParser]  # pyright: ignore[reportPrivateUsage]


def command_parser(prog: str) -> tuple[ArgumentParser, Subparsers]:
    from peerhub._version import __version__
    from peerhub.cli.store_select import DEFAULT_DB_PATH

    description = "PeerHub CLI"
    parser = ArgumentParser(
        prog=prog, description=description,
        epilog='Advanced: stream, record, offset. Start with peerhub guide and peerhub explain setup. '
               'First ask: peerhub --db DB ask <peer> "prompt" --profile <profile> '
               '--stream ID --request-id R1 --verbose',
    )
    parser.add_argument("--version", "-v", "-V", action="version", version=f"peerhub {__version__}")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to SQLite database")
    subparsers = parser.add_subparsers(dest="subcommand", required=True, metavar="COMMAND")
    return parser, subparsers


def configure_command_options(parser: ArgumentParser, prog: str) -> None:
    def configure_options(node: argparse.ArgumentParser) -> None:
        if "--json" not in node._option_string_actions:
            node.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        node._option_string_actions["--json"].default = argparse.SUPPRESS
        node._option_string_actions["--json"].help = "Machine-readable JSON output"  # one text for every --json (#401)
        for action in node._actions:
            if action.dest == "record_id" and node.prog == f"{prog} show ask":
                action.help = "ID of the retained ask prompt"
            choices = cast(object, action.choices)
            if isinstance(choices, dict):
                for child in cast(dict[str, object], choices).values():
                    if isinstance(child, argparse.ArgumentParser):
                        configure_options(child)
    configure_options(parser)
    parser.set_defaults(json=False)
