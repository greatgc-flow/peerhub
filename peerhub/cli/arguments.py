"""Shared argparse behavior for the PeerHub CLI."""
from __future__ import annotations

import argparse
from typing import Any, NoReturn, TYPE_CHECKING, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.cli.support import error_line

WORKSPACE_OPTIONS = ("-w", "--workspace")


class ArgumentParser(argparse.ArgumentParser):
    _chosen: ArgumentParser | None = None  # the subcommand this parse chose

    def parse_known_args(self, *args: Any, **kwargs: Any) -> Any:
        self._chosen = None
        return super().parse_known_args(*args, **kwargs)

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
                command = f"{self.prog} {next(iter(choices))}" if len(choices) == 1 else self.prog
                self.error(str(exc), hint=f"{command} --help")
            raise
        if choices is not None:
            choices[value].prog = f"{self.prog} {value}"  # The shared parser advertises the name used on this invocation.
            self._chosen = choices[value]

    def error(self, message: str, hint: str | None = None) -> NoReturn:
        deepest = self
        while deepest._chosen is not None:
            deepest = deepest._chosen
        error_line("invalid_arguments", message, hint or f"{deepest.prog} --help")
        exc = SystemExit(INVALID_ARGUMENTS_EXIT)
        setattr(exc, "argument_error", message)
        setattr(exc, "argument_hint", hint)
        raise exc


if TYPE_CHECKING:
    Subparsers = argparse._SubParsersAction[ArgumentParser]  # pyright: ignore[reportPrivateUsage]
