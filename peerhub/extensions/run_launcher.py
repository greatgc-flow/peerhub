"""Production launch seams for run_worker.run_pending; dispatch stays behind PEERHUB_RUN_WORKER.

BridgeLauncher implements the frozen Launcher contract over ask(). ask() takes the
bridge stream claim, and the invocation-marker transaction calls reserve(invocation_id)
before any provider can start; a refused reservation keeps no marker and starts
nothing. The request ID is derived from the run ID, so a run released to pending
continues its own stored prompt instead of appending another. The launcher returns
(invocation_id, "bridge:<seq>") only for a verified clean terminal delivery of that
invocation. bridge_receipt is the ReceiptLookup and reads only the bridge ledger; it
also requires the delivery to carry the run's own request key, because a marker
whose transaction rolled back after the run store committed leaves its invocation ID
free for another ask. Before appending, an earlier undelivered record on the stream
refuses the launch, and a stored run prompt that another ask already delivered is
adopted instead of relaunched. One that a later ask closed because it never started
(#1308) reserves NO_INVOCATION, so the run is held instead of relaunched for ever.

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

import psutil

from peerhub.extensions.ask import ask
from peerhub.extensions.bridge_claims import ClaimHeldError, read_snapshot
from peerhub.extensions.bridge_ledger import (
    ASK_KEY_PREFIX, RUN_REQUEST_PREFIX, InvocationReservationRefused, Turn, delivery_request_key, earlier_pending_record,
    invocation_turn, request_invocation, request_superseded,
)
from peerhub.extensions.process_tree import process_created, process_identity
from peerhub.extensions.run_worker import Claim, ReceiptLookup

NO_INVOCATION = 0  # bridge invocation IDs start at 1: a run reserved with this one can only be held
ASK_OPTIONS = frozenset({"model", "effort", "writable", "web", "allow_heavy", "fresh", "session", "task_class",
                         "usage_phase"})
_CREATED = "created:"


def owner_alive(pid: int | None, identity: str | None, *, created: float | None = None,
                identity_of: Callable[[int], str | None] = process_identity,
                created_of: Callable[[int], float | None] = process_created) -> bool:
    """True unless the recorded owner is proven gone: exited, or its PID now names another process.

    ``identity`` is a stable process identity or "created:<start time>" (see run_worker.owner_identity). A probe
    that cannot read the process (permission, access denied) keeps the owner alive."""
    if pid is None:
        return True
    try:
        if identity is not None and identity.startswith(_CREATED):
            created, identity = float(identity[len(_CREATED):]), None
        if identity is not None:
            return identity_of(pid) == identity
        born = created_of(pid)
    except (OSError, ValueError, IndexError, psutil.Error):
        return True
    if born is None:
        return False
    return created is None or born == created


def request_key(run_id: str) -> str:
    return f"{ASK_KEY_PREFIX}{RUN_REQUEST_PREFIX}{run_id}"


def run_invocation_turn(conn: sqlite3.Connection, invocation_id: int, run_id: str) -> Turn | None:
    """Bind the reserved invocation to the run's request in case its marker rolled back and the ID was reused."""
    turn = invocation_turn(conn, invocation_id)
    return turn if turn is not None and delivery_request_key(conn, turn.delivery_id) == request_key(run_id) else None


def bridge_receipt(db: str | Path) -> ReceiptLookup:
    """Return the ReceiptLookup over one bridge database: a verified clean terminal receipt of the run's own prompt."""
    path = Path(db)

    def lookup(invocation_id: int, run_id: str, /) -> str | None:
        try:
            with read_snapshot(path) as conn:
                turn = run_invocation_turn(conn, invocation_id, run_id)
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
        key = request_key(claim.run_id)
        peer, prompt = intent.pop("peer"), intent.pop("prompt")

        def before_append(conn: sqlite3.Connection) -> None:
            # The bridge delivers an earlier record first: appending now would strand this prompt behind it.
            if earlier_pending_record(conn, claim.stream, peer, own_key=key) is not None:
                raise ClaimHeldError("an earlier record is pending on the stream")

        def on_invocation(conn: sqlite3.Connection, invocation_id: int, delivery_id: str) -> bool:
            # Only this run's own prompt, and one invocation per run: a later marker (for example after a
            # pre-spawn retry) or an earlier record delivered first is refused.
            if reserved or delivery_request_key(conn, delivery_id) != key or not reserve(invocation_id):
                return False
            reserved.append(invocation_id)
            return True

        try:
            self._ask(self._db, peer, prompt, stream_id=claim.stream, request_id=f"{RUN_REQUEST_PREFIX}{claim.run_id}",
                      on_invocation=on_invocation, before_append=before_append, **self._options, **intent)
        except (InvocationReservationRefused, ClaimHeldError):
            pass
        if not reserved:
            # Another ask may have delivered this run's stored prompt as an earlier record: adopt that invocation
            # (nothing new starts) so the run settles from its receipt or holds, instead of relaunching forever.
            with read_snapshot(self._db) as conn:
                found = request_invocation(conn, claim.stream, key)
                closed = found is None and request_superseded(conn, claim.stream, key)
            if closed:  # #1308: a later ask closed the prompt, so nothing can start; the next drain holds the run
                reserve(NO_INVOCATION)
            if found is None or not reserve(found[0]):
                return None
            reserved.append(found[0])
        receipt = bridge_receipt(self._db)(reserved[0], claim.run_id)
        return None if receipt is None else (reserved[0], receipt)
