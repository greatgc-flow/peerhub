"""`diag running`: lease-active Bridge deliveries from existing tables. A lease is not proof a process is alive."""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
import textwrap
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, cast

from peerhub._model_config import WORKSPACE_SNAPSHOT_SECONDS
from peerhub.core import load_limits
from peerhub.core.load_limits import CALLER_RELATIONS, MINE, UNKNOWN, load_snapshot
from peerhub.core.scalars import finite_number
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.text import human_duration
from peerhub.extensions.caller import caller_facts, caller_relation, detect_caller
from peerhub.extensions.delivery_reads import LATEST_INVOCATION, running_delivery_rows, running_progress_evidence, running_workspace_generation
from peerhub.extensions.diag import DiagReadOnlyError, ReadonlyDiag
from peerhub.extensions.liveness import ORPHAN_RUNNING, PROCESSES_DEAD, ask_process_state, claim_wrapper_alive
from peerhub.extensions.workspace_changes import inspect_progress

MAX_ROWS = 20
STALL_SECONDS = 600
STALL_HINT = "No observed progress for 10m. Inspect the running ask."
WORKSPACE_SCOPE = ("invocation_no", "claim_generation", "workspace_generation", "workspace_id", "collector_id")


def evidence_detail(raw: object) -> dict[str, object]:
    try:
        value: object = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):
        return {}
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def workspace_invocation(conn: sqlite3.Connection, delivery: str, generation: str) -> tuple[
    dict[str, object], dict[str, object], str, str, int
] | None:
    """Select the S1 collector for the exact delivery's current invocation, within the caller's snapshot."""
    row = conn.execute(
        "SELECT e.detail,m.detail,e.stream_id,e.peer_id,e.seq FROM bridge_evidence e "
        "JOIN bridge_deliveries d USING(delivery_id) JOIN bridge_evidence m USING(delivery_id) "
        "WHERE e.delivery_id=? AND e.kind='workspace_progress_v1' AND e.seq>m.seq "
        "AND e.stream_id=d.stream_id AND e.peer_id=d.peer_id AND m.stream_id=d.stream_id AND m.peer_id=d.peer_id "
        "AND m.seq=(SELECT seq FROM bridge_evidence WHERE delivery_id=e.delivery_id "
        "AND kind='about_to_invoke' ORDER BY seq DESC LIMIT 1) "
        "AND json_extract(CASE WHEN json_valid(e.detail) THEN e.detail END,'$.progress')='invoked' "
        "ORDER BY e.seq LIMIT 1", (delivery,),
    ).fetchone()
    if row is None:
        return None
    started, marker = evidence_detail(row[0]), evidence_detail(row[1])
    number, claim = started.get("invocation_no"), started.get("claim_generation")
    if (type(number) is not int or type(claim) is not int or marker.get("invocation_no") != number
            or marker.get("claim_generation") != claim or started.get("workspace_generation") != generation
            or any(not isinstance(started.get(key), str) or not started[key] for key in WORKSPACE_SCOPE[3:])):
        return None
    try:
        current = conn.execute(
            "SELECT invocation_no,claim_generation,stream_id,peer_id FROM bridge_invocations "
            "WHERE delivery_id=? ORDER BY invocation_no DESC LIMIT 1", (delivery,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: bridge_invocations":
            raise
        return None
    if current is None or tuple(current) != (number, claim, row[2], row[3]):
        return None
    return started, marker, row[2], row[3], row[4]


def _same_clock(caller_detail: object) -> bool:
    # Prove the process that took the tick is still the same local wrapper.
    if claim_wrapper_alive(caller_detail) is not True:
        return False
    if sys.platform == "win32":
        return True  # Python 3.10+ uses the system-wide performance counter.
    if not sys.platform.startswith("linux"):
        return False
    pid = evidence_detail(caller_detail).get("ask_pid")
    try:
        return os.readlink(f"/proc/{pid}/ns/time") == os.readlink("/proc/self/ns/time")
    except OSError:
        return False


def classify_stall(*, started: float | None, last_output: float | None, now: float,
                   total_deadline: float | None, silence: float | None, same_clock: bool) -> bool | None:
    """A running hint based on observed pipe activity and the effective timeouts."""
    if (not same_clock or started is None or total_deadline is None or not math.isfinite(now)
            or started > now or total_deadline <= started
            or (last_output is not None and not started <= last_output <= now)):
        return None
    last = started if last_output is None else last_output
    return last + STALL_SECONDS <= now < total_deadline and (silence is None or now < last + silence)


def read_stall(conn: sqlite3.Connection, delivery: str, generation: str | None, *, now: float,
               tick: float, process_state: object, provider_detail: object) -> bool | None:
    if process_state != "alive" or not generation:
        return None
    invocation = workspace_invocation(conn, delivery, generation)
    if invocation is None:
        return None
    started, marker, stream, peer, seq = invocation
    lease = conn.execute(
        "SELECT generation FROM bridge_claims WHERE stream_id=? AND peer_id=? AND workspace_generation=? AND expires_at>?",
        (stream, peer, generation, now),
    ).fetchone()
    if lease is None or lease[0] != started["claim_generation"]:
        return None
    output = conn.execute(
        "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND stream_id=? AND peer_id=? AND seq>? "
        "AND kind='workspace_progress_v1' "
        "AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.invocation_no')=? "
        "AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.progress')='output' "
        "ORDER BY seq DESC LIMIT 1", (delivery, stream, peer, seq, started["invocation_no"]),
    ).fetchone()
    last_output = None
    if output is not None:
        detail = evidence_detail(output[0])
        last_output = finite_number(detail.get("observed_monotonic_s"), overflow_is_missing=True)
        if last_output is None or any(detail.get(key) != started[key] for key in WORKSPACE_SCOPE):
            return None
    policy = marker.get("timeout_policy")
    if not isinstance(policy, dict):
        return None
    policy = cast(dict[str, object], policy)
    silence = finite_number(policy.get("silence_seconds"), overflow_is_missing=True)
    if (policy.get("silence_mode") != "off" and
            (policy.get("silence_mode") != "pipe_activity" or silence is None or silence <= 0)):
        return None
    provider = evidence_detail(provider_detail)
    if provider.get("invocation_no") != started["invocation_no"]:
        return None
    return classify_stall(
        started=finite_number(started.get("observed_monotonic_s"), overflow_is_missing=True), last_output=last_output,
        now=tick, total_deadline=finite_number(provider.get("deadline_monotonic"), overflow_is_missing=True),
        silence=silence, same_clock=_same_clock(json.dumps(marker.get("caller"))),
    )


def _started_at(detail: object) -> float | None:
    """The delivery's recorded start time, or None when the evidence is absent or not a finite number."""
    if not isinstance(detail, str):
        return None
    try:
        parsed: object = json.loads(detail)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    value = parsed.get("started_at")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _binding(metadata_json: object) -> str | None:
    if not isinstance(metadata_json, str):
        return None
    try:
        meta: object = json.loads(metadata_json)
    except ValueError:
        return None
    value = meta.get("binding") if isinstance(meta, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return value if isinstance(value, str) and value else None  # pyright: ignore[reportUnknownVariableType]


_PROFILE_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\.[A-Za-z0-9_.-]*[A-Za-z0-9_-]")


def _profile(binding: str | None) -> str | None:
    """`profile/model/effort[#scope]` names a profile; a profile-less ask binds `model/effort[#scope]`, whose first part is a model.
    The profile is read from the binding alone: a custom or account-bound peer (`cc-work`) may use any builtin provider's profile."""
    if not binding:
        return None
    parts = binding.split("#", 1)[0].split("/")
    return parts[0] if len(parts) == 3 and _PROFILE_ID.fullmatch(parts[0]) else None


def _row(raw: dict[str, Any], now: float, reader: Mapping[str, Any], *,
         conn: sqlite3.Connection | None = None, generation: str | None = None, tick: float = 0) -> dict[str, Any]:
    binding = _binding(raw["metadata_json"])
    key = raw["idempotency_key"]
    started = _started_at(raw["start_detail"])
    caller = caller_facts(raw.get("caller_detail"))
    relation, basis = caller_relation(reader, caller or {})
    row: dict[str, Any] = {
        "peer_id": raw["peer_id"],
        "profile": _profile(binding),
        "binding": binding,
        "stream_id": raw["stream_id"],
        "request_id": key[len("ask:"):] if isinstance(key, str) and key.startswith("ask:") else None,
        "delivery_id": raw["delivery_id"],
        "certainty": raw["certainty"],
        "started_at": started,
        "elapsed_s": None if started is None else max(0.0, now - started),
        "lease_expires_in_s": float(raw["expires_at"]) - now,
        "caller": caller,
        "relation": relation,
        "relation_basis": basis,
    }
    process_state = ask_process_state(raw.get("caller_detail"), raw.get("provider_detail"),
                                      this_host=reader.get("host"), this_ns=reader.get("ns"))
    if process_state == PROCESSES_DEAD:
        row.update(state=PROCESSES_DEAD, certainty="UNCERTAIN", termination_confirmed=None,
                   ended_at=now, ended_exact=False, elapsed_s=None)
    elif process_state == ORPHAN_RUNNING:
        row.update(state=ORPHAN_RUNNING, certainty="UNCERTAIN", termination_confirmed=None)
    if conn is not None and raw["certainty"] == "STARTED":
        row["stall"] = read_stall(conn, raw["delivery_id"], generation, now=now, tick=tick,
                                  process_state=process_state, provider_detail=raw.get("provider_detail"))
    return row


class _ProgressDiag(ReadonlyDiag):
    def running_with_stall(self, *, now: float, limit: int | None, generation: str | None, peer: str | None,
                           reader: Mapping[str, Any], tick: float) -> dict[str, Any]:
        out: dict[str, Any] = dict(status="OK", rows=[], truncated=False, error=None)
        if not Path(self.db_path).is_file():
            return dict(out, status="UNAVAILABLE", error=f"database not found: {self.db_path}")
        try:
            with closing(self._open()) as conn:
                raw_rows = running_delivery_rows(conn, read_at=now, limit=limit, workspace_generation=generation, peer=peer)
                shown = [dict(raw) for raw in raw_rows[:limit]]
                running_progress_evidence(conn, shown)
                rows = [(_row(raw, now, reader, conn=conn, generation=generation, tick=tick), raw) for raw in shown]
                return dict(out, rows=rows, truncated=limit is not None and len(raw_rows) > limit)
        except SchemaVersionError as exc:
            return dict(out, status="SCHEMA_VERSION", error=f"{type(exc).__name__}: {exc}")
        except (sqlite3.Error, OSError, DiagReadOnlyError, ValueError) as exc:
            return dict(out, status="FAILED", error=f"{type(exc).__name__}: {exc}")


class _ClaimsDiag(ReadonlyDiag):
    def claims(self, *, now: float, generation: str | None,
               peer: str | None) -> tuple[list[dict[str, Any]], str | None]:
        """Lease-active claim holders, whether or not a delivery of theirs is still unsettled, and the read error.

        Read-only; never raises. A missing database or `bridge_claims` table is a genuine empty list with no error; an
        unreadable claim read (legacy schema, sqlite or OS fault) is `[]` with `"<ExcType>: <msg>"`."""
        if not Path(self.db_path).is_file():
            return [], None
        try:
            with closing(self._open()) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "bridge_claims" not in tables:
                    return [], None
                held = conn.execute(
                    "SELECT stream_id,peer_id,owner_id,generation,expires_at FROM bridge_claims "
                    "WHERE expires_at>? AND (? IS NULL OR workspace_generation=?) AND (? IS NULL OR peer_id=?) "
                    "ORDER BY expires_at,stream_id,peer_id", (now, generation, generation, peer, peer)).fetchall()
                out: list[dict[str, Any]] = []
                for stream, peer_id, owner, claim_generation, expires in held:
                    request_id: str | None = None
                    delivery_id: str | None = None
                    if {"bridge_deliveries", "records"} <= tables:
                        invoked = "bridge_invocations" in tables
                        gen = "COALESCE(i.claim_generation,d.claim_generation)" if invoked else "d.claim_generation"
                        latest = conn.execute(
                            "SELECT d.delivery_id,r.idempotency_key FROM bridge_deliveries d "
                            + (LATEST_INVOCATION if invoked else "")
                            + "LEFT JOIN records r ON r.record_id=d.record_id "
                            f"WHERE d.stream_id=? AND d.peer_id=? AND {gen}=? ORDER BY d.seq DESC LIMIT 1",
                            (stream, peer_id, claim_generation)).fetchone()
                        if latest is not None:
                            delivery_id = latest[0]
                            key = latest[1]
                            request_id = key[len("ask:"):] if isinstance(key, str) and key.startswith("ask:") else None
                    out.append({"stream_id": stream, "peer_id": peer_id, "owner_id": owner, "claim_generation": claim_generation,
                                "lease_expires_in_s": float(expires) - now, "request_id": request_id,
                                "delivery_id": delivery_id})
                return out, None
        except (sqlite3.Error, OSError, DiagReadOnlyError, ValueError, SchemaVersionError) as exc:
            return [], f"{type(exc).__name__}: {exc}"


def running_report(db_path: str | Path, *, read_at: float | None = None, peer: str | None = None,
                   limit: int | None = None, all_rows: bool = False, include_progress: bool = False,
                   include_reapers: bool = False,
                   connection_factory: Callable[[str], sqlite3.Connection] | None = None) -> dict[str, Any]:
    now = time.time() if read_at is None else read_at
    limit = None if all_rows else MAX_ROWS if limit is None or limit < 1 else limit
    reader = detect_caller()
    identified = bool(reader["owner"] or reader["session"])
    try:
        generation = running_workspace_generation(db_path)
    except (OSError, UnicodeError) as exc:  # unreadable, or replaced by a restore mid-read
        return {"schema_version": "1.0", "status": "FAILED", "basis": "lease", "read_at": now, "rows": [], "claims": [], "claims_error": None,
                "truncated": False, "error": f"{type(exc).__name__}: workspace.generation unreadable",
                "reader_identified": identified}
    if include_progress:
        snap = _ProgressDiag(db_path, connection_factory=connection_factory).running_with_stall(
            now=now, limit=limit, generation=generation, peer=peer, reader=reader, tick=time.monotonic())
        projected = snap["rows"]
    else:
        snap = ReadonlyDiag(db_path, connection_factory=connection_factory).running(
            read_at=now, limit=limit, workspace_generation=generation, peer=peer)
        projected = [(_row(raw, now, reader), raw) for raw in snap["rows"]]
    deadline = time.monotonic() + WORKSPACE_SNAPSHOT_SECONDS
    rows: list[dict[str, Any]] = []
    for row, raw in projected:
        if "progress" in raw and row.get("state") != PROCESSES_DEAD:
            workspace, head = raw.get("progress_workspace"), raw.get("progress_head")
            row["progress"] = {**raw["progress"], **inspect_progress(
                workspace if isinstance(workspace, str) else None, head if isinstance(head, str) else None, deadline=deadline)}
        rows.append(row)
    claims, claims_error = _ClaimsDiag(db_path, connection_factory=connection_factory).claims(
        now=now, generation=generation, peer=peer)  # a failed claim read never changes status, rows or error
    shown: set[tuple[object, object]] = {(r.get("stream_id"), r.get("peer_id")) for r in rows} if claims else set()  # rows may be partial
    for claim in claims:
        claim["shown_in_rows"] = (claim["stream_id"], claim["peer_id"]) in shown
    out: dict[str, Any] = {"schema_version": "1.0", "status": snap["status"], "basis": "lease", "read_at": now,
                           "rows": rows, "claims": claims, "claims_error": claims_error,
                           "truncated": snap["truncated"], "error": snap["error"], "limit": limit, "peer": peer,
                           "reader_identified": identified}
    if include_reapers:  # display only (#1140): the job-empty verdict still counts every job member
        from peerhub.extensions.diag_reapers import scan_reapers

        out["reapers"], out["reapers_error"] = scan_reapers(
            db_path, generation=generation, peer=peer, rows=projected,
            running=None if snap["status"] != "OK" or snap["truncated"] else {row["delivery_id"] for row in rows})
    return out


def sample_load(db_path: str | Path, *, read_at: float | None = None,
                pools_of_profile: Mapping[str, list[str]] | None = None,
                connection_factory: Callable[[str], sqlite3.Connection] | None = None) -> dict[str, Any]:
    """Sample lease-active asks per peer, pool and caller relation, and machine resources. Read-only."""
    report = running_report(db_path, read_at=read_at, all_rows=True, connection_factory=connection_factory)
    resources = load_limits.read_resources()
    if report["status"] != "OK" or report["truncated"]:  # a failed or cut-off read is not a count: show ?, never 0
        return {**load_snapshot(None, resources), "active_mine": None}
    counts: dict[str, int] = {}
    by_pool: dict[str, int] = {}
    by_relation: dict[str, int] = dict.fromkeys(CALLER_RELATIONS, 0)
    unmapped = 0
    pool_mapping = pools_of_profile or {}
    for row in report["rows"]:
        if row.get("state") == PROCESSES_DEAD:
            continue
        counts[row["peer_id"]] = counts.get(row["peer_id"], 0) + 1
        by_relation[row.get("relation", UNKNOWN)] += 1
        if pools_of_profile is None:
            continue
        pools = pool_mapping.get(row.get("profile") or "", [])
        if not pools:
            unmapped += 1
        for pool in pools:
            by_pool[pool] = by_pool.get(pool, 0) + 1
    return {**load_snapshot(counts, resources, by_pool if pools_of_profile is not None else None,
                            unmapped=unmapped, active_by_relation=by_relation),
            "active_mine": by_relation[MINE] if report.get("reader_identified") else None}


def _stamp(started_at: float | None) -> str:
    """The recorded start, UTC, or "?" when there is no valid start evidence."""
    if started_at is None:
        return "?"
    try:
        return datetime.fromtimestamp(started_at, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return "?"


def _caller_suffix(row: Mapping[str, Any]) -> str:
    facts: Mapping[str, str | int] = row["caller"] or {}
    basis = row["relation_basis"]
    parts = [f"{row['relation']}({basis})" if basis else str(row["relation"])]
    for key, value in facts.items():
        text = str(value)
        if not text.isascii() or not text.isprintable() or any(ch.isspace() for ch in text):
            text = json.dumps(text, ensure_ascii=True)
        parts.append(f"{key}={text}")
    return " ".join(parts)


def format_running(report: dict[str, Any], *, width: int | None = None) -> str:
    lines = ["Lease-active deliveries: a lease is not proof a process is alive (read-only; no provider was contacted)"]
    if report.get("reader_identified") is False:
        lines.append("reader: unidentified")
    rows: list[dict[str, Any]] = report["rows"]
    if rows:
        table = [("PEER", "PROFILE", "STREAM", "REQUEST", "DELIVERY", "CERTAINTY", "STARTED", "ELAPSED", "LEASE")]
        table += [(r["peer_id"], r["profile"] or "-", r["stream_id"], r["request_id"] or "-", r["delivery_id"],
                   r["certainty"], _stamp(r["started_at"]), human_duration(r["elapsed_s"]), human_duration(r["lease_expires_in_s"])) for r in rows]
        widths = [max(len(str(line[i])) for line in table) for i in range(len(table[0]))]
        formatted = ["  ".join(str(cell).ljust(w) for cell, w in zip(line, widths)) for line in table]
        header = formatted[0] + "  CALLER"
        callers = [_caller_suffix(row) + (f"  {row['state']}" if "state" in row else "") for row in rows]
        table_rows = [f"{line}  {caller}" for line, caller in zip(formatted[1:], callers)]
        if width is None or all(len(line) <= width for line in (header, *table_rows)):
            lines.extend((header, *table_rows))
        else:
            labels = table[0]
            for cells, caller in zip(table[1:], callers):
                lines.append("  ".join(f"{key.lower()}={value}" for key, value in zip(labels[:5], cells[:5])))
                lines.append("  " + "  ".join(f"{key.lower()}={value}" for key, value in zip(labels[5:], cells[5:])))
                lines.append(f"  caller={caller}")
        for row in rows:
            if row.get("stall") is True:
                lines.append(f"{row['delivery_id']} | {STALL_HINT}")
            progress = row.get("progress")
            if progress is None:
                continue
            count = progress["sample_count"]
            diff = progress["working_tree_diff_stat"]
            commits = progress["commits_since_request"]
            changes = "?"
            if diff is not None:
                files = diff["files"]
                changes = f"{files} file{'s' if files != 1 else ''} +{diff['insertions']}/-{diff['deletions']}"
            lines.append(f"{row['delivery_id']} progress | class {progress['task_class'] or '?'}"
                         f" median {human_duration(progress['median_elapsed_s'])} ({'?' if count is None else count} samples)"
                         f" | last output {_stamp(progress['last_provider_activity_at'])}"
                         f" | commits {'?' if commits is None else commits} | tracked diff {changes}")
    idle = [c for c in report.get("claims", []) if not c.get("shown_in_rows")]
    if idle:
        lines.append("CLAIMS held with no running row (wait for the holder or stop it; never release a live holder's claim):")
        for c in idle:
            lines.append(f"{c['peer_id']} {c['stream_id']} owner={c['owner_id']} generation={c['claim_generation']} "
                         f"request={c['request_id'] or '-'} delivery={c['delivery_id'] or '-'} "
                         f"lease={human_duration(c['lease_expires_in_s'])}")
    if report.get("claims_error"):
        detail = "" if report["claims_error"] == report.get("error") else f": {report['claims_error']}"  # the CLI prints a failed read's error once, on stderr
        lines.append(f"CLAIMS unreadable{detail} (holders unknown, not none)")
    reapers: list[dict[str, Any]] = report.get("reapers") or []
    if reapers:
        lines.append("REAPERS: orphan-deadline observers, not providers; each exits on its own:")
        for r in reapers:
            exit_in = r["latest_exit_in_s"]
            note = "  delivery settled or lease ended" if r["delivery_running"] is False else ""
            if r["in_ask_job"]:
                note += f"  in the job of {r['in_ask_job']}: keeps that ask's job non-empty until it exits"
            elif r["in_job"]:
                note += "  inside an enclosing job (breakaway refused)"
            lines.append(f"pid={r['pid']} {r['peer_id']} {r['stream_id']} delivery={r['delivery_id']} "
                         f"invocation={r['invocation_no']} age={human_duration(r['age_s'])} "
                         f"exits_within={'?' if exit_in is None else human_duration(max(0.0, exit_in))}{note}")
    if report.get("reapers_error"):
        lines.append(f"REAPERS unreadable: {report['reapers_error']} (reapers unknown, not none)")
    if report["truncated"]:
        lines.append(f"(more rows not shown; limit {report.get('limit', MAX_ROWS)})")
    elif not rows and report["status"] == "OK":
        # never "(none)" beside unknown holders or listed reapers
        lines.append("(no running rows)" if report.get("claims_error") or reapers or report.get("reapers_error") else "(none)")
    if width is not None:
        lines = [part for line in lines for part in textwrap.wrap(
            line, width=width, break_on_hyphens=False, subsequent_indent="  " if width > 2 else "")]
    return "\n".join(lines)  # a failed read prints its error once, on stderr (see the CLI), never an empty "(none)"
