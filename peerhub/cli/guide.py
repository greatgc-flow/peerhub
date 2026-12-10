"""PeerHub guide (0.25.0 plan D5): decisions only, at most 1600 bytes of ASCII.

Rare hazards, the store and upgrade steps, batch resources, discovery commands and the API peers moved to
`peerhub explain <topic>` (peerhub/config_data/lessons.toml); the profile table is `peerhub profile list`.
The guide uses only packaged data and reads no store, profile file or provider.
"""
from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from peerhub.cli.output import emit

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


GUIDE_MAX_BYTES = 1600  # enforced by tests/communication/e2e/test_cli_guide.py


def render_guide() -> str:
    """The decisions a caller needs before its first ask."""
    from peerhub.cli.lessons import load_lessons

    lessons = load_lessons()
    topics = {lesson.get("guide_order"): lesson["id"] for lesson in lessons}
    return "\n".join([
        "PeerHub guide (decisions only)",
        "`peerhub diag --plan` once per turn. Refresh and reread if a launch depends on stale quota.",
        '`peerhub --db DB ask <peer> "prompt" --profile <profile> --stream ID --request-id R1 --verbose`',
        "Eligible peers: freshness, task fit (capability and minimum tier), then PACE for similar pools.",
        "PICK - with ok pools? Unverified mappings or top-tier exclusion? `peerhub profile show PROFILE`.",
        "Votes: `peerhub batch run --to <peer1>:<profile1> --to <peer2>:<profile2>\n"
        "       --prompt-file F --batch-id ID --max-parallel n --class vote --responses`",
        "For up to 8 tasks: `peerhub batch run <manifest> --batch-id ID --max-parallel n --receipt-only`",
        "Batch: Larger batch? Omit --receipt-only or use --responses. --max-parallel n = up to n at once.",
        "Wait for the host job receipt. Notices vary. Lost caller? `peerhub diag running` (same store).",
        "Ask --response-out FILE? Read FILE. `peerhub result ID --full` uses receipt response_record_id.",
        "Mark a reply when you discard it as unusable. An unused but sound reply is not marked.",
        "OK% is an upper bound on usefulness and cannot establish correctness.",
        f"More: `peerhub explain {topics[2]}` | `peerhub explain {topics[3]}` | "
        f"`peerhub explain {topics[1]}` | `peerhub explain {topics[12]}` | `peerhub explain {topics[6]}` | "
        "`peerhub explain api-peers` | `peerhub explain ask-timeouts` | Full index: `peerhub explain lessons`. "
        f"Stop uncertain streams. See `peerhub explain {topics[4]}`. "
        "`peerhub diag readiness`. Defer if no profile fits. Human watch: `peerhub monitor`.",
    ])


def register_guide_parser(subparsers: Subparsers) -> None:
    guide_parser = subparsers.add_parser("guide", help="Print the offline quick reference")
    guide_parser.description = "Print the offline quick reference. Use peerhub profile list for model profiles."


def run_guide(args: argparse.Namespace) -> int:
    emit({"guide": render_guide()}, True) if args.json else print(render_guide())
    return 0
