"""Public PeerHub CLI; one entrypoint, no dynamic attribute forwarding."""
from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .arguments import ArgumentParser

__all__ = ["build_parser", "main"]


def build_parser(prog: str = "peerhub") -> ArgumentParser:
    from .app import build_parser as build
    return build(prog)


def _is_statusline_draw(argv: list[str]) -> bool:
    # Only root options can precede the command. The shared parser still validates the full draw invocation.
    tokens = iter(argv)
    for arg in tokens:
        if arg == "--db":
            next(tokens, None)
        elif arg.startswith("--db=") or arg == "--json":
            continue
        else:
            return arg == "statusline" and not {"install", "uninstall", "status", "--help", "-h"}.intersection(tokens)
    return False


def main(args: list[str] | None = None) -> int:
    from peerhub.core.git_program import block_current_folder_search

    block_current_folder_search()  # #1233: a program a peer leaves in the current folder never runs by bare name
    argv = sys.argv[1:] if args is None else args
    if _is_statusline_draw(argv):
        from peerhub._model_config import BATCH_CHAIN_ENV, BATCH_TIMEOUT_ENV

        if not any(key.upper() in (BATCH_CHAIN_ENV, BATCH_TIMEOUT_ENV) for key in os.environ):
            from .statusline_cmd import run_statusline_draw
            return run_statusline_draw(argv)
    from .app import main as run
    return run(argv)
