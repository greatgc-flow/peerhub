"""Public PeerHub CLI; one entrypoint, no dynamic attribute forwarding."""
from __future__ import annotations

from .app import build_parser

__all__ = ["build_parser", "main"]


def main(args: list[str] | None = None) -> int:
    from peerhub.core.git_program import block_current_folder_search

    block_current_folder_search()  # #1233: a program a peer leaves in the current folder never runs by bare name
    from .app import main as run
    return run(args)
