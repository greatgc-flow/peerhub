"""Shared Wave-1 test helpers (test-side only)."""
from __future__ import annotations

# A fake CLI that exits (or fails) without reading its stdin races the adapter's prompt write (#539): the write can see
# a closed pipe and report "stdin write incomplete" instead of the output under test. Prefix such a script with this
# drain; the adapter closes the pipe after the prompt (or at once without one), so the read never blocks.
STDIN_DRAIN = "import sys\nsys.stdin.buffer.read()\n"


def drain_stdin(script: str) -> str:
    """Return a fake-CLI `-c` script that consumes its whole stdin before doing anything else."""
    return STDIN_DRAIN + script


CONTROL_KINDS = ("control.pause", "control.resume", "control.redirect", "control.cancel", "context.boundary")


def seed(h, peers=("a", "b"), stream="s", members=None):
    for p in peers:
        h.create_peer({"peer_id": p})
    return h.create_stream({"stream_id": stream, "members": list(peers if members is None else members)})


def req(body="x", key="k", author="a", stream="s", **extra):
    return {"created_at": "2026-10-01T00:00:00Z", "stream_id": stream, "author_peer_id": author, "kind": "message",
            "body": body, "idempotency_key": key, **extra}


def append_n(h, n, stream="s", author="a", prefix="r"):
    return [h.append_record(req(body=i, key=f"{prefix}{i}", stream=stream, author=author)) for i in range(n)]
