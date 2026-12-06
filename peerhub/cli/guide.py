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
    vote = next(lesson for lesson in lessons if lesson.get("guide_order") == 1)
    topics = sorted((lesson for lesson in lessons if lesson.get("guide_order", 0) >= 2),
                    key=lambda lesson: lesson.get("guide_order", 0))
    return "\n".join([
        "PeerHub guide (decisions only)",
        f"More: `peerhub profile list`; peerhub explain <topic> for: {', '.join(topic['id'] for topic in topics)}; `peerhub explain lessons`.",
        "Among peers permitted by this workspace, consider freshness, task fit (capability and minimum tier), "
        "then PACE among comparable pools. See profile cards.",
        "AI: diag --plan | human, read once: monitor --snapshot | live watch with TTY probes: monitor",
        "Read the plan once per session. Refresh and reread only if a launch depends on a stale pool.",
        "Votes: For a batch, use `peerhub batch run --prompt-file F --to <peer1>:<profile1> --to <peer2>:<profile2> --batch-id ID --max-parallel n --responses`. "
        f"See `peerhub explain {vote['id']}`.",
        "Batch: --max-parallel n = up to n at once. See the parallel-quota lesson.",
        "For a parallel wave, launch one background batch in the host: "
        "`peerhub batch run tasks.json --batch-id ID --max-parallel n --receipt-only`.",
        "A host-background ask wakes its launcher when it finishes.",
        "Use the --response-out path you supplied. For retained evidence, run `peerhub show ask PROMPT_ID --full` with the ID in ASK-RESULT.",
        "Results: Mark a reply when you discard it as unusable. An unused but sound reply is not marked. "
        "OK% (usable%) is an upper bound on usefulness and cannot establish correctness. See `peerhub explain ask-metrics`.",
        "Timeout: --timeout-seconds N. See `peerhub explain ask-timeouts`.",
        "Uncertain: Stop the stream and see the writes-and-uncertain lesson.",
    ])


def register_guide_parser(subparsers: Subparsers) -> None:
    guide_parser = subparsers.add_parser("guide", help="Print the offline quick reference")
    guide_parser.description = "Print the offline quick reference. Use peerhub profile list for model profiles."


def run_guide(args: argparse.Namespace) -> int:
    emit({"guide": render_guide()}, True) if args.json else print(render_guide())
    return 0
