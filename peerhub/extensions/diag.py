"""PeerHub first-party extension: Readonly Diag (observer only; its own module so ARCH-004 can check the whole module).

Allowed: read Stream/Record/Offset/Observation/log. Forbidden: append/refresh/interrupt/resume/repair/restart/route.
- Every handle is a read-only SQLite URI handle with `PRAGMA query_only=ON`, verified; a handle that is not read-only fails the render closed.
- One render = ONE read transaction (one committed snapshot across all sections, also under a concurrent writer).
- Sections are independent: a malformed observation / unreadable log degrades only its own section (TD-07).
- No migration, repair, recreate or retry: a store read failure is reported as FAILED/ERROR (TD-15).
"""

from __future__ import annotations

import math
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Mapping
from typing import cast, Any, Callable

from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.read_only_probe import probe_table_roots
from peerhub.core.peer_kinds import API_PEER_KINDS, peer_kind
from peerhub.extensions.billing_port import billing_consumer
from peerhub.extensions.delivery_reads import running_delivery_rows, running_progress_evidence
from peerhub.extensions.quota_refill import quota_payload_at_capture
from peerhub.extensions.quota_restarts import read_early_restarts
from peerhub.extensions.observation_model import (
    INCONCLUSIVE_QUOTA_STATES,
    FreshnessPolicy,
    ObservationCorruptError,
    ObservationView,
    changed_account_plan,
    quota_projection_sample_count,
    effective_us,
    evaluate,
    read_only_authorizer,
    row_to_observation,
)

SECTION_ORDER = ("peers", "streams", "resource_pools", "observations", "log")
OPTIONAL_SECTIONS = ("activity",)  # computed on request only: the default render stays the five sections above
ACTIVITY_WINDOW = 50  # newest asks per peer that the activity section summarises
ASK_OK_STATUSES = ("delivered", "recovered_terminal")
LOG_TAIL_BYTES = 65536
LOG_TAIL_LINES = 50


class DiagReadOnlyError(RuntimeError):
    """The connection could not be proven read-only; nothing was read through it."""


@dataclass(frozen=True)
class Section:
    name: str
    status: str  # OK | ERROR | UNAVAILABLE
    data: dict[str, Any] = field(default_factory=dict[str, Any])
    errors: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class DiagnosticReport:
    status: str  # OK | PARTIAL (some section ERROR) | FAILED (no snapshot could be established)
    read_at: float
    snapshot: dict[str, Any]
    sections: dict[str, Section]
    error: str | None = None


_ObsKey = tuple[str, str, str | None, str | None]
PRIOR_SCAN_ROWS = 256  # newest conclusive rows of a pool searched for its last conclusive reading
OWN_SCAN_ROWS = 4096  # newest rows of a pool searched for the reader's own last reading behind other scopes (#852)


def _quota_scope(obs: Any) -> str | None:
    """The account scope a quota row was captured under; None for other kinds and unscoped (pre-B09) rows."""
    scope = obs.payload.get("account_scope") if obs.kind == "quota" else None
    return scope if isinstance(scope, str) and scope else None


def _key_order(key: _ObsKey) -> tuple[str, str, str, str]:
    return key[0], key[1], key[2] or "", key[3] or ""


REFRESH_OMITTED_KEY = "last_refresh_omitted_s"


def mark_refresh_omissions(items: list[dict[str, Any]]) -> None:
    """#1201: when a subject's newest quota capture is fresh but partial, tag each of that account's pools the capture
    left out with the capture's age (REFRESH_OMITTED_KEY). Another refresh would most likely omit them again, so
    refresh hints skip them while the capture stays fresh; a failed, complete or aged capture tags nothing."""
    newest: dict[tuple[object, object], dict[str, Any]] = {}
    for item in items:
        payload = item.get("payload")
        if item.get("kind") != "quota" or not isinstance(payload, dict):
            continue
        key = item.get("subject_ref"), cast(dict[str, Any], payload).get("account_scope")
        if key not in newest or item["capture_seq"] > newest[key]["capture_seq"]:
            newest[key] = item
    for key, latest in newest.items():
        newest_id = latest["payload"].get("quota_capture_id")
        # An unscoped capture (statusline fallback, legacy rows) proves nothing about the account's own probe.
        if (key[1] is None or latest.get("source") == "agy_statusline" or not newest_id
                or latest["payload"].get("capture_complete") is not False
                or latest.get("stored_state") != "MEASURED" or latest.get("state") != "MEASURED"):
            continue
        for item in items:
            raw = item.get("payload")
            payload = cast(dict[str, Any], raw) if isinstance(raw, dict) else None
            if (payload is not None and item.get("kind") == "quota" and item.get("resource_pool_ref")
                    and (item.get("subject_ref"), payload.get("account_scope")) == key
                    and payload.get("quota_capture_id") != newest_id and item["capture_seq"] < latest["capture_seq"]):
                item[REFRESH_OMITTED_KEY] = latest["age_seconds"]


def _default_factory(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _default_open_log(path: Path):
    return open(path, "rb")


def _err(e: BaseException, **extra: Any) -> dict[str, Any]:
    return {**extra, "error": f"{type(e).__name__}: {e}"}


def integrity_check(db_path: str | Path) -> dict[str, Any]:
    """Run SQLite's full integrity scan only when explicitly requested."""
    conn = _default_factory(str(db_path))
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(read_only_authorizer(allow_transactions=True))
        found = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if found > SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(found, SUPPORTED_SCHEMA_VERSION))
        rows = [str(row[0]) for row in conn.execute("PRAGMA quick_check").fetchall()]
        has_rollups = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_rollups'"
        ).fetchone() is not None
        has_activity = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_rollups'"
        ).fetchone() is not None
        projection_status = "UNAVAILABLE"
        if has_rollups and has_activity:
            expected_rollups = [tuple(row) for row in conn.execute(
                "SELECT subject_ref, kind, pool_key, latest_capture_seq, row_count FROM ("
                "SELECT subject_ref, kind, COALESCE(resource_pool_ref, '') AS pool_key, capture_seq, "
                "FIRST_VALUE(capture_seq) OVER (PARTITION BY subject_ref, kind, COALESCE(resource_pool_ref, '') "
                "ORDER BY effective_at_us DESC, capture_seq DESC) AS latest_capture_seq, "
                "COUNT(*) OVER (PARTITION BY subject_ref, kind, COALESCE(resource_pool_ref, '')) AS row_count, "
                "ROW_NUMBER() OVER (PARTITION BY subject_ref, kind, COALESCE(resource_pool_ref, '') "
                "ORDER BY effective_at_us DESC, capture_seq DESC) AS rn FROM observations) WHERE rn=1 "
                "ORDER BY subject_ref, kind, pool_key"
            ).fetchall()]
            actual_rollups = [tuple(row) for row in conn.execute(
                "SELECT subject_ref, kind, pool_key, latest_capture_seq, row_count FROM observation_rollups "
                "ORDER BY subject_ref, kind, pool_key"
            ).fetchall()]
            expected_activity = [tuple(row) for row in conn.execute(
                "SELECT subject_ref, capture_seq FROM (SELECT subject_ref, capture_seq, "
                "ROW_NUMBER() OVER (PARTITION BY subject_ref ORDER BY capture_seq DESC) AS rn "
                "FROM observations WHERE kind='activity') WHERE rn <= ? ORDER BY subject_ref, capture_seq DESC",
                (ACTIVITY_WINDOW,),
            ).fetchall()]
            actual_activity = [tuple(row) for row in conn.execute(
                "SELECT subject_ref, capture_seq FROM activity_rollups ORDER BY subject_ref, capture_seq DESC"
            ).fetchall()]
            projection_status = "OK" if expected_rollups == actual_rollups and expected_activity == actual_activity else "ERROR"
        status = "OK" if rows == ["ok"] and projection_status != "ERROR" else "ERROR"
        return {"status": status, "sqlite": rows, "observation_projections": projection_status}
    finally:
        conn.close()


class ReadonlyDiag:
    def __init__(self, db_path: str | Path, *, log_path: str | Path | None = None, policy: FreshnessPolicy | None = None,
                 connection_factory: Callable[[str], Any] | None = None, open_log: Callable[[Path], Any] | None = None,
                 section_hook: Callable[[str], None] | None = None,
                 quota_scope: Callable[[str], str | None] | None = None) -> None:
        """`connection_factory`, `open_log`, `section_hook` are test seams; the factory's handle is forced to query_only and verified.
        `quota_scope` (subject -> the account scope this reader's probe records) keeps the reader's own last quota reading
        visible however old it is when other scopes record newer rows (#852)."""
        self.db_path = str(db_path)
        self.log_path = None if log_path is None else Path(log_path)
        self.policy = policy or FreshnessPolicy()
        self._factory = connection_factory or _default_factory
        self._open_log = open_log or _default_open_log
        self._hook = section_hook
        self._quota_scope = quota_scope

    # ------------------------------------------------------------------ connection
    def _open(self) -> sqlite3.Connection:
        conn = self._factory(self.db_path)
        try:
            conn.execute("PRAGMA query_only = ON")
            row = conn.execute("PRAGMA query_only").fetchone()
            if not row or row[0] != 1:
                raise DiagReadOnlyError("connection is not read-only (query_only could not be enabled)")
            conn.set_authorizer(read_only_authorizer(allow_transactions=True))  # runtime deny of every non-read statement
            conn.execute("BEGIN")
            conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()  # pins the read snapshot now
            found = conn.execute("PRAGMA user_version").fetchone()[0]
            if found > SUPPORTED_SCHEMA_VERSION:  # never interpret a schema this build does not understand (MIG-003)
                raise SchemaVersionError(future_schema_message(found, SUPPORTED_SCHEMA_VERSION))
            # A bounded root-page probe preserves fail-closed behavior for damaged
            # authoritative tables without scanning every page on every dashboard frame.
            probe_table_roots(conn)
        except BaseException:
            try:
                conn.close()
            except Exception:
                pass
            raise
        return conn

    # ------------------------------------------------------------------ sections (all read from the same snapshot)
    def _peers(self, conn: sqlite3.Connection, read_us: int) -> Section:
        rows = conn.execute("SELECT peer_id, display_name, adapter_ref, created_at FROM peers ORDER BY peer_id").fetchall()
        keys = ("peer_id", "display_name", "adapter_ref", "created_at")
        peers: list[dict[str, Any]] = [dict(zip(keys, r)) for r in rows]
        for peer in peers:
            kind = peer_kind(peer["adapter_ref"], peer["peer_id"])
            if kind in API_PEER_KINDS and (billing := billing_consumer()) is not None:
                peer["billing"] = billing.peer_billing(conn, peer["peer_id"], kind, read_us / 1_000_000, policy=self.policy)
        return Section("peers", "OK", {"peers": peers})

    @staticmethod
    def _streams(conn: sqlite3.Connection, _us: int) -> Section:
        import json
        has_bridge_evidence = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bridge_evidence'"
        ).fetchone() is not None
        streams = conn.execute("SELECT stream_id, title, state, revision FROM streams ORDER BY stream_id").fetchall()
        ids = [s[0] for s in streams]
        if not ids:
            return Section("streams", "OK", {"streams": []})
        records = {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT stream_id, COUNT(*), COALESCE(MAX(position), 0) FROM records GROUP BY stream_id"
        ).fetchall()}
        members: dict[str, list[str]] = {sid: [] for sid in ids}
        for sid, peer in conn.execute("SELECT stream_id, peer_id FROM stream_members ORDER BY stream_id, peer_id").fetchall():
            members[sid].append(peer)
        offsets: dict[str, dict[str, int]] = {sid: {} for sid in ids}
        for sid, peer, position in conn.execute("SELECT stream_id, peer_id, read_through_position FROM offsets ORDER BY stream_id, peer_id").fetchall():
            offsets[sid][peer] = position
        refusals: dict[str, str] = {}
        if has_bridge_evidence:
            for sid, raw in conn.execute(
                "SELECT stream_id, detail FROM (SELECT stream_id, detail, ROW_NUMBER() OVER (PARTITION BY stream_id ORDER BY seq DESC) AS rn "
                "FROM bridge_evidence WHERE kind = 'refusal_detected') WHERE rn = 1"
            ).fetchall():
                refusals[sid] = raw
        out: list[dict[str, Any]] = []
        for s in streams:
            sid = s[0]
            count, head = records.get(sid, (0, 0))
            stream_info: dict[str, Any] = {"stream_id": sid, "title": s[1], "state": s[2], "revision": s[3], "head_position": head,
                        "record_count": count, "members": members[sid], "offsets": offsets[sid]}
            if has_bridge_evidence:
                refusal_raw = refusals.get(sid)
                if refusal_raw:
                    try:
                        ref_detail = json.loads(refusal_raw)
                        ref_info: dict[str, Any] = {
                            "reason": ref_detail.get("reason"),
                            "task_outcome": ref_detail.get("task_outcome", "NOT_EXECUTED"),
                        }
                        if "reset_time" in ref_detail:
                            ref_info["reset_time"] = ref_detail["reset_time"]
                        elif "resets_at" in ref_detail:
                            ref_info["reset_time"] = ref_detail["resets_at"]
                        if "message" in ref_detail:
                            ref_info["message"] = ref_detail["message"]
                        stream_info["last_refusal"] = ref_info
                    except (ValueError, TypeError):
                        pass
            out.append(stream_info)
        return Section("streams", "OK", {"streams": out})

    @staticmethod
    def _pools(conn: sqlite3.Connection, _us: int) -> Section:
        has_rollups = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_rollups'"
        ).fetchone() is not None
        if has_rollups:
            counts = {r[0]: r[1] for r in conn.execute(
                "SELECT pool_key, SUM(row_count) FROM observation_rollups WHERE pool_key != '' GROUP BY pool_key"
            ).fetchall()}
        else:
            counts = {r[0]: r[1] for r in conn.execute(
                "SELECT resource_pool_ref, COUNT(*) FROM observations WHERE resource_pool_ref IS NOT NULL GROUP BY resource_pool_ref"
            ).fetchall()}
        rows = conn.execute("SELECT resource_pool_id, provider, kind, metadata_json FROM resource_pools ORDER BY resource_pool_id").fetchall()
        return Section("resource_pools", "OK", {"pools": [
            {"resource_pool_id": r[0], "provider": r[1], "kind": r[2], "metadata_json": r[3], "observation_count": counts.get(r[0], 0)} for r in rows]})

    def _observations(self, conn: sqlite3.Connection, read_us: int, *, include_quota_samples: bool = False) -> Section:
        has_rollups = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_rollups'"
        ).fetchone() is not None
        if has_rollups:
            rows = conn.execute(
                "SELECT o.capture_seq, o.observation_id, o.subject_ref, o.resource_pool_ref, o.kind, o.source, "
                "o.state, o.payload_json, o.observed_at, o.captured_at, o.effective_at_us FROM observation_rollups AS h "
                "JOIN observations AS o ON o.capture_seq = h.latest_capture_seq "
                "ORDER BY h.subject_ref, h.kind, h.pool_key"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT capture_seq, observation_id, subject_ref, resource_pool_ref, kind, source, state, payload_json, "
                "observed_at, captured_at, effective_at_us FROM observations ORDER BY capture_seq"
            ).fetchall()
        # B09/#823: quota rows partition by account scope, so another account's newer capture cannot hide this one's.
        scoped: dict[_ObsKey, ObservationView] = {}
        errors: list[dict[str, Any]] = []
        reported: set[int] = set()

        def take(batch: list[sqlite3.Row]) -> None:
            for r in batch:
                try:
                    obs, seq = row_to_observation(r)
                except ObservationCorruptError as e:  # one bad row degrades this section only; nothing is repaired or skipped silently
                    if r["capture_seq"] not in reported:
                        reported.add(r["capture_seq"])
                        errors.append(_err(e, observation_id=r["observation_id"], capture_seq=r["capture_seq"]))
                    continue
                view = evaluate(obs, seq, read_us, self.policy)
                key = (obs.subject_ref, obs.kind, obs.resource_pool_ref, _quota_scope(obs))
                prev = scoped.get(key)
                if prev is None or self._newer(view, prev):
                    scoped[key] = view

        take(rows)
        ttl = self.policy.ttl_for("quota")
        window_us = read_us - round(ttl * 1_000_000) if math.isfinite(ttl) else 0
        reader_scopes: dict[str, str | None] = {}
        if self._quota_scope is not None:
            for subject in sorted({k[0] for k in scoped if k[1] == "quota"}):
                try:
                    reader_scopes[subject] = self._quota_scope(subject)
                except (OSError, RuntimeError, ValueError, TypeError):
                    reader_scopes[subject] = None
        if has_rollups:
            # The rollup keeps one newest row per pool; when that row is scoped, read the other scopes' rows that are
            # still inside the quota freshness window (older ones could only be aged).
            for subject in sorted({k[0] for k in scoped if k[1] == "quota" and k[3] is not None}):
                take(conn.execute(
                    "SELECT capture_seq, observation_id, subject_ref, resource_pool_ref, kind, source, state, payload_json, "
                    "observed_at, captured_at, effective_at_us FROM observations WHERE subject_ref=? AND kind='quota' "
                    "AND effective_at_us>=? ORDER BY capture_seq", (subject, window_us)).fetchall())
            # #852: the rollup's newest row can be another scope's; this reader's own last reading of that pool stays
            # visible (aged) instead of vanishing, looked up among the pool's newest OWN_SCAN_ROWS rows.
            for key in sorted(k for k in scoped if k[1] == "quota" and k[2] is not None and k[3] is not None):
                own = reader_scopes.get(key[0])
                if own is None or own == key[3] or (key[0], "quota", key[2], own) in scoped:
                    continue
                take(conn.execute(
                    "SELECT * FROM (SELECT capture_seq, observation_id, subject_ref, resource_pool_ref, kind, source, state, "
                    "payload_json, observed_at, captured_at, effective_at_us FROM observations WHERE subject_ref=? "
                    "AND kind='quota' AND resource_pool_ref=? ORDER BY effective_at_us DESC,capture_seq DESC LIMIT ?) o "
                    "WHERE CASE WHEN json_valid(o.payload_json) THEN json_extract(o.payload_json,'$.account_scope') END=? "
                    "ORDER BY o.effective_at_us DESC,o.capture_seq DESC LIMIT 1",
                    (key[0], key[2], OWN_SCAN_ROWS, own)).fetchall())
        best = self._unhidden(scoped, window_us, reader_scopes)
        latest_quota: dict[str, ObservationView] = {}
        if include_quota_samples:
            for view in best.values():
                peer = view.observation.subject_ref
                previous = latest_quota.get(peer)
                if view.observation.kind == "quota" and (previous is None or self._newer(view, previous)):
                    latest_quota[peer] = view
        def item_of(v: ObservationView) -> dict[str, Any]:
            o = v.observation
            payload = quota_payload_at_capture(conn, v.capture_seq, o.payload) if o.kind == "quota" else o.payload
            return {"observation_id": o.observation_id, "subject_ref": o.subject_ref, "kind": o.kind, "resource_pool_ref": o.resource_pool_ref,
                    "source": o.source, "stored_state": v.stored_state.value, "state": v.state.value, "age_seconds": v.age_seconds,
                    "ttl_seconds": v.ttl_seconds, "basis": v.basis, "skew_seconds": v.skew_seconds, "capture_seq": v.capture_seq,
                    "observed_at": o.observed_at, "captured_at": o.captured_at, "payload": payload}

        # #504: when a pool's newest probe could not tell (for example a partial cc /usage), its last conclusive
        # reading rides along for the derived pool views; `items` keeps the newest attempt.
        priors: list[dict[str, Any]] = []
        for key in sorted(best, key=_key_order):
            o = best[key].observation
            if o.kind != "quota" or o.resource_pool_ref is None or best[key].stored_state.value not in INCONCLUSIVE_QUOTA_STATES:
                continue
            # A scoped attempt keeps only its own account's (or an unscoped) conclusive reading (#823), looked up among
            # the pool's newest PRIOR_SCAN_ROWS conclusive rows, so another account's history is never a full scan (#826).
            row = conn.execute(
                "SELECT * FROM (SELECT o.capture_seq, o.observation_id, o.subject_ref, o.resource_pool_ref, o.kind, o.source, "
                "o.state, o.payload_json, o.observed_at, o.captured_at, o.effective_at_us FROM observations o "
                "WHERE o.subject_ref=? AND o.kind='quota' AND o.resource_pool_ref=? AND o.state IN ('MEASURED','ABSENT') "
                "ORDER BY o.effective_at_us DESC,o.capture_seq DESC LIMIT ?) o "
                "WHERE (? IS NULL OR COALESCE(CASE WHEN json_valid(o.payload_json) THEN json_extract(o.payload_json,'$.account_scope') END,'') IN ('',?)) "
                "ORDER BY o.effective_at_us DESC,o.capture_seq DESC LIMIT 1",
                (o.subject_ref, o.resource_pool_ref, PRIOR_SCAN_ROWS, key[3], key[3])).fetchone()
            if row is None:
                continue
            try:
                prior, seq = row_to_observation(row)
            except ObservationCorruptError as e:
                errors.append(_err(e, observation_id=row["observation_id"], capture_seq=row["capture_seq"]))
                continue
            priors.append(item_of(evaluate(prior, seq, read_us, self.policy)))
        items: list[dict[str, Any]] = []
        for key in sorted(best, key=_key_order):
            v = best[key]
            o = v.observation
            items.append(item_of(v))
            if include_quota_samples:
                if o.kind == "quota":
                    items[-1]["effective_at_us"] = effective_us(o)
                    if o.resource_pool_ref is not None and v.state.value == "MEASURED":
                        items[-1]["projection_samples"] = quota_projection_sample_count(conn, v.capture_seq)
                elif o.kind == "account" and (quota := latest_quota.get(o.subject_ref)) is not None:
                    items[-1]["plan_changed"] = changed_account_plan(o, quota.observation) is not None
        mark_refresh_omissions(items)
        data: dict[str, Any] = {"items": items}
        if priors:
            data["conclusive_priors"] = priors
        if include_quota_samples:
            data["early_restarts"] = read_early_restarts(conn, (
                (peer, pool) for peer, kind, pool in dict.fromkeys(k[:3] for k in best) if kind == "quota" and pool is not None
            ), read_us)
        return Section("observations", "ERROR" if errors else "OK", data, tuple(errors))

    @classmethod
    def _unhidden(cls, scoped: dict[_ObsKey, ObservationView], window_us: int,
                  reader_scopes: Mapping[str, str | None] | None = None) -> dict[_ObsKey, ObservationView]:
        """Per (subject, kind, pool) the newest row stays; a row of another account scope stays beside it while it is
        inside the quota window, and the reader's own scope stays at any age (#852). Unscoped rows supersede and are
        superseded as before B09."""
        own_scopes = reader_scopes or {}
        groups: dict[tuple[str, str, str | None], list[tuple[_ObsKey, ObservationView]]] = {}
        for key, view in scoped.items():
            groups.setdefault(key[:3], []).append((key, view))
        kept: dict[_ObsKey, ObservationView] = {}
        for entries in groups.values():
            newest = max((view for _, view in entries), key=lambda v: (effective_us(v.observation), v.capture_seq))
            for key, view in entries:
                own = key[3] is not None and key[3] == own_scopes.get(key[0])
                if view is not newest and (key[3] is None or (effective_us(view.observation) < window_us and not own) or any(
                        other_key[3] is None and cls._newer(other, view) for other_key, other in entries)):
                    continue
                kept[key] = view
        return kept

    @staticmethod
    def _newer(a: ObservationView, b: ObservationView) -> bool:
        """TD-13/TD-23 ordering: effective capture time, then persisted capture ordinal."""
        ka, kb = (effective_us(a.observation), a.capture_seq), (effective_us(b.observation), b.capture_seq)
        return ka > kb

    @staticmethod
    def _activity(conn: sqlite3.Connection, read_us: int) -> Section:
        """Per peer, from the newest ACTIVITY_WINDOW `ask` activity observations: outcome counts, median duration, last ask.
        Outcomes are mutually exclusive: ok (delivered/recovered_terminal), uncertain, failed (everything else)."""
        import json
        import statistics
        from datetime import datetime

        has_activity_rollups = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_rollups'"
        ).fetchone() is not None
        if has_activity_rollups:
            rows = conn.execute(
                "SELECT o.subject_ref, o.payload_json, o.observed_at FROM activity_rollups AS h "
                "JOIN observations AS o ON o.capture_seq=h.capture_seq "
                "ORDER BY h.subject_ref, h.capture_seq DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "WITH ranked AS (SELECT subject_ref, payload_json, observed_at, capture_seq, "
                "ROW_NUMBER() OVER (PARTITION BY subject_ref ORDER BY capture_seq DESC) AS rn "
                "FROM observations WHERE kind = 'activity') "
                "SELECT subject_ref, payload_json, observed_at FROM ranked WHERE rn <= ? ORDER BY subject_ref, rn",
                (ACTIVITY_WINDOW,),
            ).fetchall()
        per: dict[str, list[tuple[str, float | None, float | None]]] = {}
        for subject, raw, observed in rows:
            bucket = per.setdefault(subject, [])
            if len(bucket) >= ACTIVITY_WINDOW:
                continue
            payload: dict[str, Any] = {}
            try:
                parsed: object = json.loads(raw) if raw else {}
                if isinstance(parsed, dict):
                    payload = cast(dict[str, Any], parsed)
            except ValueError:
                pass
            took = payload.get("operation_elapsed_seconds")
            try:
                at: float | None = datetime.fromisoformat(str(observed)).timestamp()
            except ValueError:
                at = None
            bucket.append((str(payload.get("status") or "unknown"), float(took) if isinstance(took, (int, float)) and not isinstance(took, bool) else None, at))
        peers: list[dict[str, Any]] = []
        for peer in sorted(per):
            asks = per[peer]
            ok = sum(1 for st, _, _ in asks if st in ASK_OK_STATUSES)
            unc = sum(1 for st, _, _ in asks if st == "uncertain")
            durations = [d for _, d, _ in asks if d is not None]
            last_status, last_seconds, last_at = asks[0]
            peers.append({"peer": peer, "asks": len(asks), "ok": ok, "uncertain": unc, "failed": len(asks) - ok - unc,
                          "median_seconds": statistics.median(durations) if durations else None, "last_status": last_status,
                          "last_seconds": last_seconds,
                          "last_age_seconds": None if last_at is None else max(0.0, read_us / 1_000_000 - last_at)})
        return Section("activity", "OK", {"window": ACTIVITY_WINDOW, "peers": peers})

    def _log(self, _conn: sqlite3.Connection, _us: int) -> Section:
        if self.log_path is None:
            return Section("log", "UNAVAILABLE", {}, ({"error": "log source not configured"},))
        try:
            with self._open_log(self.log_path) as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - LOG_TAIL_BYTES))
                raw = f.read()
        except FileNotFoundError as e:
            return Section("log", "UNAVAILABLE", {}, (_err(e),))
        except (OSError, ValueError) as e:  # PermissionError, IsADirectoryError, I/O errors: explicit, no chmod/repair
            return Section("log", "ERROR", {}, (_err(e),))
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if size > LOG_TAIL_BYTES and lines:
            lines = lines[1:]  # first line of a truncated tail may be partial
        return Section("log", "OK", {"lines": lines[-LOG_TAIL_LINES:], "size_bytes": size})

    # ------------------------------------------------------------------ public views
    def readiness(self, profile_ids: list[str], *, read_at: float | None = None) -> dict[str, Any]:
        """Read quota and the latest deliveries in one read-only transaction."""
        import json

        now = time.time() if read_at is None else read_at
        out: dict[str, Any] = dict(schema_version="1.0", read_at=now, status="OK", basis="cached",
                                   observations=[], deliveries=[], complete=False, error=None)
        if not Path(self.db_path).is_file():
            return dict(out, status="UNAVAILABLE", error=f"database not found: {self.db_path}")
        conn = None
        try:
            conn = self._open()
            obs = self._observations(conn, round(now * 1_000_000))
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            complete = obs.status == "OK" and {"bridge_deliveries", "bridge_evidence"} <= tables
            rows = []
            if {"bridge_deliveries", "bridge_evidence"} <= tables:
                # One uncapped batch, independent of monitor's bounded session sample.
                # Include corrupt metadata so it cannot silently certify older success.
                rows = [dict(r) for r in conn.execute(
                    "SELECT d.delivery_id,d.stream_id,d.certainty,d.result_json,d.terminal_at,"
                    "r.metadata_json,r.appended_at,e.kind,e.detail FROM bridge_deliveries d "
                    "JOIN records r ON r.record_id=d.record_id "
                    "LEFT JOIN bridge_evidence e ON e.seq=(SELECT MAX(x.seq) FROM bridge_evidence x "
                    "WHERE x.delivery_id=d.delivery_id AND x.kind IN "
                    "('terminal','refusal_detected','runtime_error','runtime_timeout','runtime_disconnect','start_uncertain')) "
                    "WHERE NOT json_valid(r.metadata_json) OR EXISTS "
                    "(SELECT 1 FROM json_each(?) p WHERE json_extract(CASE WHEN json_valid(r.metadata_json) "
                    "THEN r.metadata_json ELSE '{}' END,'$.binding') LIKE p.value || '/%') "
                    "ORDER BY d.seq DESC,d.attempt DESC,d.delivery_id DESC",
                    (json.dumps(profile_ids),))]
            return dict(out, observations=obs.data.get("items", []), deliveries=rows, complete=complete)
        except SchemaVersionError as exc:
            return dict(out, status="SCHEMA_VERSION", error=f"{type(exc).__name__}: {exc}")
        except (sqlite3.Error, OSError, DiagReadOnlyError, ValueError) as exc:
            return dict(out, status="FAILED", error=f"{type(exc).__name__}: {exc}")
        finally:
            if conn is not None:
                conn.close()

    def running(self, *, read_at: float, limit: int | None, workspace_generation: str | None = None,
                peer: str | None = None, include_progress: bool = False) -> dict[str, Any]:
        """Lease-active, unacknowledged deliveries from one read-only snapshot; None reads all rows.

        A lease is not proof of a live process. Read the newest session_call/STARTED and caller evidence per delivery.
        """
        out: dict[str, Any] = dict(status="OK", rows=[], truncated=False, error=None)
        if not Path(self.db_path).is_file():
            return dict(out, status="UNAVAILABLE", error=f"database not found: {self.db_path}")
        conn = None
        try:
            conn = self._open()
            rows = [dict(row) for row in running_delivery_rows(
                conn, read_at=read_at, limit=limit, workspace_generation=workspace_generation, peer=peer)]
            shown = rows[:limit]
            if include_progress:
                running_progress_evidence(conn, shown)
            return dict(out, rows=shown, truncated=limit is not None and len(rows) > limit)
        except SchemaVersionError as exc:
            return dict(out, status="SCHEMA_VERSION", error=f"{type(exc).__name__}: {exc}")
        except (sqlite3.Error, OSError, DiagReadOnlyError, ValueError) as exc:
            return dict(out, status="FAILED", error=f"{type(exc).__name__}: {exc}")
        finally:
            if conn is not None:
                conn.close()

    def render(self, sections: list[str] | tuple[str, ...] | None = None, read_at: float | None = None, *,
               include_quota_samples: bool = False, include_last_record: bool = False) -> DiagnosticReport:
        names = list(SECTION_ORDER) if sections is None else list(sections)
        unknown = [n for n in names if n not in SECTION_ORDER and n not in OPTIONAL_SECTIONS]
        if unknown:
            raise ValueError(f"unknown diag section(s): {unknown}")
        now = time.time() if read_at is None else read_at
        read_us = round(now * 1_000_000)
        try:
            conn = self._open()
        except (sqlite3.Error, OSError, DiagReadOnlyError, SchemaVersionError) as e:
            return DiagnosticReport("FAILED", now, {}, {}, f"{type(e).__name__}: {e}")
        impl: dict[str, Callable[[sqlite3.Connection, int], Section]] = {
            "peers": self._peers, "streams": self._streams, "resource_pools": self._pools, "activity": self._activity, "log": self._log,
            "observations": lambda c, t: self._observations(c, t, include_quota_samples=include_quota_samples),
        }
        out: dict[str, Section] = {}
        try:
            snapshot: dict[str, Any] = {}
            def observation_total() -> int:
                has_rollups = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_rollups'"
                ).fetchone() is not None
                if has_rollups:
                    return int(conn.execute("SELECT COALESCE(SUM(row_count), 0) FROM observation_rollups").fetchone()[0])
                return int(conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0])

            for key, one in (("records_total", lambda: conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]),
                             ("observations_total", observation_total)):
                try:
                    snapshot[key] = one()
                except sqlite3.Error:
                    snapshot[key] = None
            if include_last_record:  # one row by rowid; MAX(appended_at) would scan the table (#1341)
                try:
                    last = conn.execute(
                        "SELECT (SELECT appended_at FROM records ORDER BY rowid DESC LIMIT 1)").fetchone()[0]
                    snapshot["last_record_at"] = last if isinstance(last, str) else None  # a damaged store can hold a BLOB
                except sqlite3.Error:
                    snapshot["last_record_at"] = None
            for name in names:
                try:
                    out[name] = impl[name](conn, read_us)
                except sqlite3.Error as e:  # section-level isolation: other sections stay readable
                    out[name] = Section(name, "ERROR", {}, (_err(e),))
                if self._hook is not None:
                    self._hook(name)
        finally:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            conn.close()
        status = "PARTIAL" if any(s.status == "ERROR" for s in out.values()) else "OK"
        return DiagnosticReport(status, now, snapshot, out)

    def inspect_stream_health(self, stream_id: str) -> dict[str, Any]:
        rep = self.render(["streams"])
        if rep.status == "FAILED":
            return {"status": "ERROR", "stream_id": stream_id, "error": rep.error}
        sec = rep.sections["streams"]
        if sec.status != "OK":
            return {"status": "ERROR", "stream_id": stream_id, "error": sec.errors[0]["error"]}
        for s in sec.data["streams"]:
            if s["stream_id"] == stream_id:
                return {"status": "OK", **s}
        return {"status": "NOT_FOUND", "stream_id": stream_id}
