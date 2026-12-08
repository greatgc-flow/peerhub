"""Production launch seams for run_worker.run_pending; dispatch stays behind PEERHUB_RUN_WORKER.

BridgeLauncher implements the frozen Launcher contract over ask(). ask() takes the
bridge stream claim, and the invocation-marker transaction calls reserve(invocation_id)
before any provider can start; a refused reservation keeps no marker and starts
nothing. The request ID is derived from the run ID, so a run released to pending
continues its own stored prompt instead of appending another. The launcher returns
(invocation_id, "bridge:<seq>") only for a verified clean terminal delivery of that
invocation. bridge_receipt is the ReceiptLookup and reads only the bridge ledger.

owner_alive is the owner check: a recorded process identity must match the live
process, so a reused PID reads as gone. Without an identity a recorded creation time
must match. An owner that cannot be verified counts as alive, which keeps its claim
held and never replays it.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from peerhub.extensions.ask import ask
from peerhub.extensions.bridge_claims import read_snapshot
from peerhub.extensions.bridge_ledger import (
    ASK_KEY_PREFIX, InvocationReservationRefused, delivery_request_key, invocation_turn,
)
from peerhub.extensions.process_tree import capture_process_identity, process_created
from peerhub.extensions.run_worker import Claim, ReceiptLookup

RUN_REQUEST_PREFIX = "run-"
ASK_OPTIONS = frozenset({"model", "effort", "writable", "web", "allow_heavy", "fresh", "session", "task_class",
                         "usage_phase"})


def owner_alive(pid: int | None, identity: str | None, *, created: float | None = None,
                identity_of: Callable[[int], str | None] = capture_process_identity,
                created_of: Callable[[int], float | None] = process_created) -> bool:
    """True unless the recorded owner is proven gone: exited, or its PID now names another process."""
    if pid is None:
        return True
    try:
        if identity is not None:
            return identity_of(pid) == identity
        born = created_of(pid)
    except (OSError, ValueError):
        return True
    if born is None:
        return False
    return created is None or born == created


def bridge_receipt(db: str | Path) -> ReceiptLookup:
    """Return the ReceiptLookup over one bridge database: a verified clean terminal receipt or None."""
    path = Path(db)

    def lookup(invocation_id: int, /) -> str | None:
        try:
            with read_snapshot(path) as conn:
                turn = invocation_turn(conn, invocation_id)
        except FileNotFoundError:
            return None
        return f"bridge:{turn.seq}" if turn is not None and turn.clean else None

    return lookup


def ask_intent(ask_json: str) -> dict[str, Any] | None:
    """Decode the stored ask snapshot into ask() arguments, or None when it is not a supported ask."""
    try:
        decoded: object = json.loads(ask_json)
    except ValueError:
        return None
    if not isinstance(decoded, dict):
        return None
    intent = cast(dict[str, Any], decoded)
    if (not isinstance(intent.get("peer"), str) or not isinstance(intent.get("prompt"), str)
            or set(intent) - ASK_OPTIONS - {"peer", "prompt"}):
        return None
    return intent


class BridgeLauncher:
    """Launcher for run_pending. Extra keyword arguments (workspace, runtime, ...) pass through to ask()."""

    def __init__(self, db: str | Path, *, ask_fn: Callable[..., dict[str, Any]] = ask, **ask_options: Any) -> None:
        self._db = Path(db)
        self._ask = ask_fn
        self._options = ask_options

    def __call__(self, claim: Claim, reserve: Callable[[int], bool], /) -> tuple[int, str] | None:
        intent = ask_intent(claim.ask_json)
        if intent is None:
            return None  # nothing starts; the claim waits for owner-exit reconciliation
        reserved: list[int] = []
        request_id = f"{RUN_REQUEST_PREFIX}{claim.run_id}"

        def on_invocation(conn: sqlite3.Connection, invocation_id: int, delivery_id: str) -> bool:
            # Only this run's own prompt, and one invocation per run: a later marker (for example after a
            # pre-spawn retry) or an earlier queued record delivered first is refused.
            if (reserved or delivery_request_key(conn, delivery_id) != f"{ASK_KEY_PREFIX}{request_id}"
                    or not reserve(invocation_id)):
                return False
            reserved.append(invocation_id)
            return True

        peer, prompt = intent.pop("peer"), intent.pop("prompt")
        try:
            self._ask(self._db, peer, prompt, stream_id=claim.stream, request_id=request_id,
                      on_invocation=on_invocation, **self._options, **intent)
        except InvocationReservationRefused:
            return None
        if not reserved:
            return None
        receipt = bridge_receipt(self._db)(reserved[0])
        return None if receipt is None else (reserved[0], receipt)
