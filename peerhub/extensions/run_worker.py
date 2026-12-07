"""Qualification run store.

Resolve run IDs within (caller, workspace generation). A process-lifetime
claim carries a fence that reserve_invocation, complete and recover must match. Commit the
bridge invocation ID before launch. Settle with its terminal receipt locator
via complete, then read the result via completion. After proving the owner
exited, reconcile any matching receipt before calling recover. Only a claim
without a reserved invocation can return to pending.
"""

from dataclasses import dataclass
import sqlite3
from typing import Literal
from uuid import uuid4


@dataclass(frozen=True)
class RunScope:
    caller: str
    generation: str


@dataclass(frozen=True)
class Claim:
    scope: RunScope
    run_id: str
    fence: int
    stream: str
    ask_json: str
    invocation_id: int | None


@dataclass(frozen=True)
class Completion:
    outcome: Literal["completed", "held"]
    invocation_id: int
    receipt_ref: str | None


class RunStore:
    """Use a dedicated qualification database and an idle connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS runs (
                    caller TEXT NOT NULL,
                    generation TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE,
                    stream TEXT NOT NULL,
                    ask_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    fence INTEGER NOT NULL DEFAULT 0,
                    invocation_id INTEGER,
                    receipt_ref TEXT,
                    PRIMARY KEY (caller, generation, request_key)
                )
            """)

    def submit(self, scope: RunScope, request_key: str, stream: str, ask_json: str) -> str:
        """Commit the serialized ask snapshot before returning its opaque ID."""
        with self._conn:
            self._conn.execute("""
                INSERT INTO runs (caller, generation, request_key, run_id, stream, ask_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (caller, generation, request_key) DO NOTHING
            """, (scope.caller, scope.generation, request_key, uuid4().hex, stream, ask_json))
            row = self._conn.execute("""
                SELECT run_id, stream, ask_json FROM runs
                WHERE caller = ? AND generation = ? AND request_key = ?
            """, (scope.caller, scope.generation, request_key)).fetchone()
            if row[1:] != (stream, ask_json):
                raise ValueError("request key already binds a different ask snapshot")
            return str(row[0])

    def claim(self, scope: RunScope, run_id: str) -> Claim | None:
        with self._conn:
            row = self._conn.execute("""
                UPDATE runs SET state = 'claimed', fence = fence + 1
                WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'pending'
                RETURNING fence, stream, ask_json
            """, (scope.caller, scope.generation, run_id)).fetchone()
            return Claim(scope, run_id, row[0], row[1], row[2], None) if row else None

    def active_claim(self, scope: RunScope, run_id: str) -> Claim | None:
        row = self._conn.execute("""
            SELECT fence, stream, ask_json, invocation_id FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'claimed'
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return Claim(scope, run_id, row[0], row[1], row[2], row[3]) if row else None

    def reserve_invocation(self, claim: Claim, invocation_id: int) -> bool:
        return self._update_claim(
            claim, "invocation_id = ?", (invocation_id,), "invocation_id IS NULL", (),
        )

    def complete(self, claim: Claim, invocation_id: int, receipt_ref: str) -> bool:
        return self._update_claim(
            claim, "state = 'completed', receipt_ref = ?", (receipt_ref,),
            "invocation_id = ?", (invocation_id,),
        )

    def recover(self, claim: Claim) -> bool:
        """Recover the observed claim after its owner exited without a receipt."""
        return self._update_claim(
            claim, "state = CASE WHEN invocation_id IS NULL THEN 'pending' ELSE 'held' END", (),
            "1 = 1", (),
        )

    def completion(self, scope: RunScope, run_id: str) -> Completion | None:
        row = self._conn.execute("""
            SELECT state, invocation_id, receipt_ref FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ? AND state IN ('completed', 'held')
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return Completion(row[0], row[1], row[2]) if row else None

    def _update_claim(
        self, claim: Claim, update: str, values: tuple[int | str, ...],
        condition: str, condition_values: tuple[int, ...],
    ) -> bool:
        with self._conn:
            result = self._conn.execute(f"""
                UPDATE runs SET {update}
                WHERE caller = ? AND generation = ? AND run_id = ? AND state = 'claimed'
                    AND fence = ? AND {condition}
            """, (*values, claim.scope.caller, claim.scope.generation, claim.run_id, claim.fence, *condition_values))
            return result.rowcount == 1
