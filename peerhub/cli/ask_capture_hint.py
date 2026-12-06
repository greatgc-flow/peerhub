"""Operator guidance for a retained turn with incomplete reply capture."""
from __future__ import annotations


def incomplete_hint(peer: str, stream: str) -> str:
    """Request a report of the prior turn on its retained stream."""
    return f"Ask {peer!r} on the same stream {stream!r} with a new request ID for a report-only turn about the prior work."
