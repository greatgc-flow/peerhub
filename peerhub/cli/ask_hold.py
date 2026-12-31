"""Compact rendering of the independent-work action on an orphan hold."""
from collections.abc import Mapping

from peerhub.core.shell import format_shell_command


def worker_exit_advice(reason: object, provider_limit: object) -> tuple[str, ...]:
    if reason != "worker_exit_error" or provider_limit:
        return ()
    return (
        "Check whether the old ask is still running in the same store with peerhub diag running.",
        "Use a new stream only for genuinely separate work after the old ask stops.",
    )


def render_hold_receipt(result: Mapping[str, object]) -> str | None:
    action, peer = result.get("next"), result.get("peer_id")
    if action != "fresh_stream_for_independent_work" or not isinstance(peer, str):
        return None
    argv = ["peerhub", "ask", peer, "--fresh", "--stream", "NEW_UNIQUE_STREAM",
            "--request-id", "NEW_REQUEST", "--query-file", "HANDOFF.md"]
    return f"{action} | {format_shell_command(argv)}"
