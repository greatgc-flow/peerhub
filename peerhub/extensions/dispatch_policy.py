"""Owner dispatch exclusions, host admission, and advisory pool freshness."""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.core.load_limits import free_ram_bytes
from peerhub.core.peer_kinds import QUOTA_CAPABLE_PEERS, quota_account_scope
from peerhub.extensions.adapters.profiles import DISPATCH_KEY, inspect_profile, known_model_pools, profile_pool_mapping
from peerhub.extensions.caller import detect_caller
from peerhub.extensions.diag import REFRESH_OMITTED_KEY, ReadonlyDiag
from peerhub.extensions.diag_read_model import plan_pools
from peerhub.extensions.liveness import PROCESSES_DEAD, ask_process_state, claim_wrapper_alive


class DispatchExcluded(ValueError):
    code = "dispatch_excluded"
    exit_code = INVALID_ARGUMENTS_EXIT


def check_dispatch(peer: str, kind: str | None, sources: dict[str, list[Path]]) -> None:
    if kind is not None and kind in sources:
        files = ", ".join(map(str, sources[kind]))
        raise DispatchExcluded(f"peer {peer!r} (adapter {kind}) excluded by {DISPATCH_KEY} in {files}")


PACT_PATH_ENV = "PEERHUB_WORKSPACE_PACT"
PACT_WORKSPACE_ENV = "PEERHUB_WORKSPACE_ID"
_GIB = 1024 ** 3
_KEY = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_CALLER_FIELDS = ("v", "host", "ns", "ask_pid", "ask_created", "ask_identity")
_PROCESS_FIELDS = ("provider_pid", "provider_created", "provider_identity", "provider_job")
_RESERVATIONS = """CREATE TABLE IF NOT EXISTS reservations (
    workspace TEXT NOT NULL, invocation TEXT NOT NULL, peer TEXT NOT NULL,
    owner TEXT NOT NULL, process TEXT,
    PRIMARY KEY (workspace, invocation)
)"""


@dataclass(frozen=True)
class StartDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class WorkspacePact:
    path: Path
    workspace: str

    @classmethod
    def configured(cls) -> WorkspacePact | None:
        path = os.environ.get(PACT_PATH_ENV)
        return None if path is None else cls(Path(path), os.environ.get(PACT_WORKSPACE_ENV, ""))

    @property
    def ledger(self) -> Path:
        path = self.path.resolve()
        return path.with_name(path.name + ".slots.sqlite3")

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        mode = "ro" if readonly else "rwc"
        return sqlite3.connect(f"{self.ledger.as_uri()}?mode={mode}", uri=True, timeout=2)

    def preview(self, peers: Iterable[str]) -> dict[str, StartDecision]:
        """Use one read-only snapshot and the dispatch decision for each candidate."""
        candidates = tuple(peers)
        try:
            _, early = self._policy()
            if early is not None:
                return dict.fromkeys(candidates, early)
            try:
                self.ledger.stat()
            except FileNotFoundError:
                return self._decide(candidates, [])
            with closing(self._connect(readonly=True)) as conn:
                conn.execute("BEGIN")
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reservations'").fetchone()
                return self._decide(candidates, self._live(conn, reconcile=False) if exists else [])
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return dict.fromkeys(candidates, StartDecision(False, "workspace pact state unavailable"))

    def caps(self) -> tuple[int, dict[str, int]] | None:
        """The total and per-peer start caps when a valid pact covers this workspace, else None (#796)."""
        limits, _ = self._policy()
        return None if limits is None else (limits.total, dict(limits.caps))

    def reserve(self, peer: str, invocation: str) -> tuple[StartDecision, SlotReservation | None]:
        """Commit a unique slot before starting. SQLite serializes contenders on the host."""
        try:
            _, early = self._policy()
            if early is not None:
                return early, None
            with closing(self._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(_RESERVATIONS)
                decision = self._decide((peer,), self._live(conn, reconcile=True))[peer]
                if not decision.allowed or decision.reason == "workspace outside pact":
                    return decision, None
                owner = detect_caller()
                if owner.get("ask_pid") is None or not (owner.get("ask_created") or owner.get("ask_identity")):
                    return StartDecision(False, "workspace pact process identity unavailable"), None
                cursor = conn.execute("INSERT OR IGNORE INTO reservations VALUES (?,?,?,?,NULL)",
                                      (self.workspace, invocation, peer,
                                       json.dumps({key: owner.get(key) for key in _CALLER_FIELDS})))
                if not cursor.rowcount:
                    return StartDecision(False, "invocation already holds a workspace pact slot"), None
                return decision, SlotReservation(self.ledger, self.workspace, invocation)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return StartDecision(False, "workspace pact state unavailable"), None

    def _policy(self) -> tuple[_PactLimits | None, StartDecision | None]:
        try:
            if not self.path.is_absolute() or not _KEY.fullmatch(self.workspace):
                raise ValueError("invalid pact configuration")
            raw: object = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
            workspaces, caps, total, minimum, pause, expires = _parse_pact(raw)
        except (OSError, ValueError, OverflowError, RecursionError):
            return None, StartDecision(False, "invalid workspace pact")
        if self.workspace not in workspaces:
            return None, StartDecision(True, "workspace outside pact")
        return _PactLimits(caps, total, minimum, pause, expires), None

    def _decide(self, peers: tuple[str, ...], live: list[str]) -> dict[str, StartDecision]:
        limits, early = self._policy()
        if early is not None:
            return dict.fromkeys(peers, early)
        assert limits is not None
        caps, total, minimum, pause, expires = limits.caps, limits.total, limits.minimum, limits.pause, limits.expires
        if time.time() >= expires:
            return dict.fromkeys(peers, StartDecision(False, "workspace pact expired"))
        if pause is not None:
            return dict.fromkeys(peers, StartDecision(False, f"workspace pact paused: {pause}"))
        if len(live) >= total:
            return dict.fromkeys(peers, StartDecision(False, "workspace pact total cap reached"))
        ram = free_ram_bytes()
        if ram is None or ram < minimum * _GIB:
            reason = "workspace pact free RAM unavailable" if ram is None else f"workspace pact requires {minimum} GiB free RAM"
            return dict.fromkeys(peers, StartDecision(False, reason))
        return {peer: (StartDecision(False, "workspace pact peer cap reached") if peer in caps and live.count(peer) >= caps[peer]
                       else StartDecision(True, "workspace pact slot available")) for peer in peers}

    @staticmethod
    def _live(conn: sqlite3.Connection, *, reconcile: bool) -> list[str]:
        peers: list[str] = []
        for workspace, invocation, peer, owner, process in conn.execute("SELECT * FROM reservations").fetchall():
            # NULL is pre-launch. Even empty process evidence means launch may have occurred.
            gone = (claim_wrapper_alive(owner) is False if process is None else
                    ask_process_state(owner, process, require_parent_exit=False) == PROCESSES_DEAD)
            if not gone:
                peers.append(cast(str, peer))
            elif reconcile:
                conn.execute("DELETE FROM reservations WHERE workspace=? AND invocation=?", (workspace, invocation))
        return peers


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate pact field")
    return fields


@dataclass(frozen=True)
class _PactLimits:
    caps: dict[str, int]
    total: int
    minimum: int
    pause: str | None
    expires: float


def _parse_pact(raw: object) -> tuple[set[str], dict[str, int], int, int, str | None, float]:
    if not isinstance(raw, dict):
        raise ValueError("invalid pact document")
    fields = cast(dict[str, object], raw)
    if fields.keys() != {"version", "workspaces", "peer_caps", "total_cap", "min_free_ram_gib", "pause_reason", "expires_at"}:
        raise ValueError("invalid pact fields")
    if type(fields["version"]) is not int or fields["version"] != 1:
        raise ValueError("unsupported pact version")
    workspaces, caps = fields["workspaces"], fields["peer_caps"]
    total, minimum = fields["total_cap"], fields["min_free_ram_gib"]
    pause, expires = fields["pause_reason"], fields["expires_at"]
    if not isinstance(workspaces, list) or not workspaces or not isinstance(caps, dict):
        raise ValueError("invalid pact workspaces or peer caps")
    workspace_ids = cast(list[object], workspaces)
    peer_caps = cast(dict[object, object], caps)
    if (any(not isinstance(key, str) or not _KEY.fullmatch(key) for key in workspace_ids)
            or any(not isinstance(key, str) or not _KEY.fullmatch(key) or type(limit) is not int or limit < 0
                   for key, limit in peer_caps.items())
            or type(total) is not int or total < 0 or type(minimum) is not int or not 1 <= minimum <= 2**31
            or (pause is not None and (not isinstance(pause, str) or not pause.isprintable() or not pause.strip()))
            or type(expires) not in (int, float) or not math.isfinite(cast(float, expires))):
        raise ValueError("invalid pact values")
    return set(cast(list[str], workspace_ids)), cast(dict[str, int], caps), total, minimum, pause, cast(float, expires)


@dataclass(frozen=True)
class SlotReservation:
    ledger: Path
    workspace: str
    invocation: str

    def record_process(self, process: Mapping[str, object]) -> bool:
        evidence = json.dumps({key: process[key] for key in _PROCESS_FIELDS if key in process})
        return self._write("UPDATE reservations SET process=? WHERE workspace=? AND invocation=?", (evidence,))

    def release_unlaunched(self) -> None:
        self._write("DELETE FROM reservations WHERE workspace=? AND invocation=? AND process IS NULL", ())

    def release(self) -> None:
        self._write("DELETE FROM reservations WHERE workspace=? AND invocation=?", ())

    def _write(self, sql: str, values: tuple[str, ...]) -> bool:
        try:
            with closing(sqlite3.connect(self.ledger.as_uri() + "?mode=rw", uri=True, timeout=2)) as conn, conn:
                return conn.execute(sql, (*values, self.workspace, self.invocation)).rowcount == 1
        except sqlite3.Error:
            # Keep the slot on a failed lifecycle update. A later admission can retry reconciliation.
            return False


def stale_pool_warning(db: str | Path, profiles: Iterable[tuple[str, str, str, Path]],
                       open_snapshot: Callable[[Path], sqlite3.Connection]) -> str | None:
    """One warning for the selected pools, using the same stored freshness and omission facts as the plan."""
    selected = {(peer, kind, profile, workspace) for peer, kind, profile, workspace in profiles
                if kind in QUOTA_CAPABLE_PEERS}
    if not selected or not Path(db).is_file():
        return None
    try:
        # The cached probes measure the ambient account. A bound login has a separate quota.
        bound: set[str] = set()
        with closing(open_snapshot(Path(db).resolve())) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_bindings'").fetchone():
                from peerhub.extensions.accounts import get_binding
                bound = {peer for peer in {row[0] for row in selected} if get_binding(db, peer, conn=conn) is not None}
        refs: dict[str, str] = {}
        for peer, kind, profile, workspace in selected:
            if peer in bound:
                continue
            fields = inspect_profile(profile, workspace, include_pool_source=True)["fields"]
            pools, _ = profile_pool_mapping(fields, known_model_pools(workspace))
            for pool in pools:
                refs[pool if pool.startswith("quota:") else f"quota:{kind}:{pool}"] = kind
        if not refs:
            return None
        report = ReadonlyDiag(db, connection_factory=lambda path: open_snapshot(Path(path).resolve()),
                              quota_scope=lambda peer: quota_account_scope(peer, probe=True)).render(
            ["resource_pools", "observations"])
        stale_rows = {str(row["resource_pool_ref"]): row for _, row, health in plan_pools(report)
                      if health["stale"] and row["resource_pool_ref"] in refs}
    except Exception:  # Cache inspection is advisory and must never refuse an otherwise valid ask.
        return None
    if not stale_rows:
        return None
    stale = sorted(stale_rows)
    # #1201: a pool the newest, still fresh refresh left out would be left out again; suggesting a refresh only
    # brings more probes.
    retry = [ref for ref in stale if stale_rows[ref].get(REFRESH_OMITTED_KEY) is None]
    warning = f"Warning: stale pool reading: {', '.join(stale)}."
    if omitted := [ref for ref in stale if ref not in retry]:
        warning += f" Not reported by the last refresh: {', '.join(omitted)}."
    if retry:
        warning += f" Refresh: peerhub observation refresh --peers {' '.join(sorted({refs[ref] for ref in retry}))}"
    return warning
