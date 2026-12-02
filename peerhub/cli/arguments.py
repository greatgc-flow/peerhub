"""Shared argparse behavior for the PeerHub CLI."""
from __future__ import annotations

import argparse
from typing import NoReturn, TYPE_CHECKING, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.cli.support import error_line

WORKSPACE_OPTIONS = ("-w", "--workspace")


class ArgumentParser(argparse.ArgumentParser):
    def _check_value(self, action: argparse.Action, value: str) -> None:
        try:
            super()._check_value(action, value)  # pyright: ignore[reportPrivateUsage]
        except argparse.ArgumentError as exc:
            if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage]
                choices = tuple(cast("Subparsers", action).choices)
                command = f"{self.prog} {choices[0]}" if len(choices) == 1 else self.prog
                self.error(str(exc), hint=f"{command} --help")
            raise

    def error(self, message: str, hint: str | None = None) -> NoReturn:
        error_line("invalid_arguments", message, hint)
        exc = SystemExit(INVALID_ARGUMENTS_EXIT)
        setattr(exc, "argument_error", message)
        setattr(exc, "argument_hint", hint)
        raise exc


if TYPE_CHECKING:
    Subparsers = argparse._SubParsersAction[ArgumentParser]  # pyright: ignore[reportPrivateUsage]
