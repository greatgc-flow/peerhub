"""Session health of a stream (#522) and the HEAVY guard before a resume (sync design P1).

Facts come from the store and repository files; PeerHub gives the verdict and the facts, the AI decides. Only a
resume of a session at or above the resumed-turn budget is refused, before any provider call (`--allow-heavy`
overrides it). See docs/design/remaining-0.29-2026-11-29.md, D2 and D3.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, Sequence, cast

from peerhub.core.shell import format_shell_command
from peerhub.extensions.ask_budgets import ask_delivery_tokens
from peerhub.extensions.bridge_delivery import BridgeDelivery
from peerhub.extensions.bridge_recovery import WorkspaceGenerationError, invocation_stopped, read_abandon_generation
from peerhub.extensions.cache_estimate import estimate_text, load_layers, session_estimate
from peerhub.extensions.delivery_reads import running_delivery_rows, running_workspace_generation
from peerhub.extensions.workspace_changes import working_tree_paths

VERDICTS = ("OK", "HEAVY", "DRIFTED", "TAINTED", "UNKNOWN")
_DOWNSTREAM_SUFFIX = re.compile(r"[1-9][0-9]*")
REVIEW_RESUME_INPUT_TOKENS = 5_000_000


def resume_cost_threshold() -> int | None:
    """The owner's input-token rule for `resume_costly`; None (unset or invalid) leaves it to the estimate."""
    try:
        value = int(os.environ.get("PEERHUB_REVIEW_RESUME_INPUT_TOKENS", ""))
    except ValueError:
        return None
    return value if value >= 0 else None


def last_turn_cost(conn: sqlite3.Connection, delivery_id: str | None,
                   workspace: str | Path | None = None) -> dict[str, Any]:
    """Keep attributable input totals separate from per-call context evidence."""
    if delivery_id is None:
        detail: dict[str, Any] = {}
        tokens = None
    else:
        row = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='session_telemetry' "
                           "ORDER BY seq DESC LIMIT 1", (delivery_id,)).fetchone()
        detail = _mapping(json.loads(row[0])) if row else {}
        tokens = ask_delivery_tokens(conn, delivery_id, detail)["input_tokens"] if detail else None
    # The receipt writer validates adapter context separately from session usage.
    raw_context = detail.get("last_input_tokens")
    context = raw_context if type(raw_context) is int and raw_context >= 0 else None
    estimate = (session_estimate(conn, delivery_id, load_layers(workspace), time.time(), {})
                if delivery_id is not None else None)
    threshold = resume_cost_threshold()
    if threshold is None:
        costly = estimate is not None and estimate["verdict"] == "fresh"
    else:
        costly = tokens is not None and tokens > threshold
        if estimate is not None:
            estimate["verdict"] = None
    return dict(last_turn_input_tokens=tokens,
                context_tokens=context, context_source=detail.get("source") if context is not None else None,
                review_resume_advised=tokens is not None and tokens >= REVIEW_RESUME_INPUT_TOKENS,
                resume_costly=costly, estimate=estimate,
                resume_estimate=estimate_text(estimate) if estimate is not None else None)


def valid_downstream_name(old: str, child: str) -> bool:
    prefix = f"{old}~"
    suffix = child.removeprefix(prefix)
    return child.startswith(prefix) and suffix != "1" and _DOWNSTREAM_SUFFIX.fullmatch(suffix) is not None


def stream_option(option: str, stream: str) -> list[str]:
    return [f"{option}={stream}"] if stream.startswith("-") else [option, stream]


def stream_metadata(conn: sqlite3.Connection, stream: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT metadata_json FROM streams WHERE stream_id=?", (stream,)).fetchone()
    return _mapping(json.loads(row[0])) if row else None


def downstream_lineage(conn: sqlite3.Connection, stream: str) -> dict[str, Any] | None:
    metadata = stream_metadata(conn, stream) or {}
    old = metadata.get("from_stream")
    return dict(from_stream=old, suggested_stream=None, reason="recorded_lineage") if isinstance(old, str) else None


def next_downstream_name(conn: sqlite3.Connection, stream: str) -> str:
    prefix = f"{stream}~"
    occupied = {row[0] for row in conn.execute("SELECT stream_id FROM streams WHERE substr(stream_id,1,?)=?",
                                             (len(prefix), prefix))}
    number = 2
    while f"{prefix}{number}" in occupied:
        number += 1
    return f"{prefix}{number}"


def downstream_candidate(conn: sqlite3.Connection, db: Path, stream: str, *, peer: str | None = None,
                         generation: str | None = None, now: float | None = None,
                         tables: set[str] | None = None) -> dict[str, Any] | None:
    """Return recovery facts for a blocked predecessor in the caller's snapshot or write fence."""
    if tables is None:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "bridge_deliveries" not in tables:
        return None
    if peer is None:
        row = conn.execute("SELECT peer_id FROM bridge_deliveries WHERE stream_id=? ORDER BY seq DESC LIMIT 1", (stream,)).fetchone()
        if row is None:
            return None
        peer = str(row[0])
    blocked = BridgeDelivery.preview_gate(conn, tables, peer, stream)
    is_blocked = blocked is not None and blocked.status == "blocked_uncertain"
    latest = (conn.execute("SELECT state FROM bridge_session_history WHERE stream_id=? AND peer_id=? "
                           "ORDER BY last_seen DESC,session_generation DESC LIMIT 1", (stream, peer)).fetchone()
              if "bridge_session_history" in tables else None)
    if not is_blocked and (latest is None or latest[0] != "LOST"):
        return None
    if generation is None:
        with suppress(WorkspaceGenerationError):
            generation = read_abandon_generation(db)
    now = time.time() if now is None else now
    running = generation is None or ("bridge_claims" in tables and conn.execute(
        "SELECT 1 FROM bridge_claims WHERE stream_id=? AND workspace_generation=? AND expires_at>?",
        (stream, generation, now)).fetchone() is not None)
    if not running:
        unresolved = conn.execute(
            "SELECT d.delivery_id,d.certainty FROM bridge_deliveries d WHERE d.stream_id=? AND d.acked=0 AND d.result_json IS NULL "
            "AND d.certainty!='TERMINAL' AND d.seq=(SELECT MAX(newer.seq) FROM bridge_deliveries newer "
            "WHERE newer.stream_id=d.stream_id AND newer.peer_id=d.peer_id)", (stream,)).fetchall()
        pending = {delivery_id for delivery_id, certainty in unresolved if certainty != "NOT_STARTED" or
                   ({"bridge_invocations", "bridge_invocation_resolutions"} <= tables and
                    BridgeDelivery.open_invocation(conn, delivery_id) is not None)}
        if is_blocked and blocked is not None and blocked.delivery_id is not None:
            pending.add(blocked.delivery_id)
        running = any(not ({"bridge_invocations", "bridge_evidence"} <= tables and invocation_stopped(conn, delivery_id))
                      for delivery_id in pending)
    children = [row[0] for row in conn.execute("SELECT stream_id FROM streams WHERE json_extract(metadata_json,'$.from_stream')=? "
                                              "ORDER BY stream_id", (stream,))]
    diag = ["peerhub", "--db", str(db), "diag"]
    command = ([*diag, "running", "--peer", peer] if running else
               [*diag, "health", *stream_option("--stream", stream), "--peer", peer])
    result: dict[str, Any] = dict(from_stream=stream, suggested_stream=None, children=children,
                                  inspect_command=format_shell_command(command),
                                  reason="invocation_active_or_unverified" if running else "blocked_uncertain" if is_blocked else "tainted")
    if not running:
        child = next_downstream_name(conn, stream)
        argv = ["peerhub", "--db", str(db), "ask", peer, "PROMPT", *stream_option("--downstream-of", stream),
                *stream_option("--stream", child), "--fresh", "--request-id", "NEW_ID"]
        result.update(suggested_stream=child, ask_commands={"powershell": format_shell_command(argv, powershell=True),
                                                            "git_bash": format_shell_command(argv, powershell=False)})
    return result


class StreamHeavyError(ValueError):
    """A resume would pass the session's resumed-turn budget; nothing was stored or started."""

    code = "stream_heavy"


def workspace_head(workspace: str | Path) -> dict[str, str] | None:
    """{path, head} of the Git work tree holding `workspace`, read from the repository files (no process is started:
    asks stay free of extra subprocesses), or None outside a work tree or when the HEAD cannot be read."""
    try:
        path = Path(workspace).resolve()
        dot = next((parent / ".git" for parent in (path, *path.parents) if (parent / ".git").exists()), None)
    except OSError:
        return None
    head = _read_head(dot) if dot is not None else None
    return {"path": str(path), "head": head} if head else None


def _read_head(dot: Path) -> str | None:
    """The commit id HEAD points to: a detached id, a loose ref, or a packed ref; worktrees resolve `gitdir` and
    `commondir`. Anything unexpected gives None."""
    try:
        gitdir = dot
        if dot.is_file():  # a linked worktree or submodule: `gitdir: <path>`
            text = dot.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir:"):
                return None
            gitdir = (dot.parent / text[len("gitdir:"):].strip()).resolve()
        common = gitdir
        if (gitdir / "commondir").is_file():
            common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
        value = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if value.startswith("ref:"):
            ref = value[len("ref:"):].strip()
            if not ref.startswith("refs/") or ".." in ref:
                return None
            for base in (gitdir, common):
                if (base / ref).is_file():
                    value = (base / ref).read_text(encoding="utf-8").strip()
                    break
            else:
                packed = common / "packed-refs"
                lines = packed.read_text(encoding="utf-8").splitlines() if packed.is_file() else []
                value = next((sha for sha, _, name in (line.partition(" ") for line in lines) if name == ref), "")
    except (OSError, UnicodeDecodeError):
        return None
    return value if len(value) in (40, 64) and all(c in "0123456789abcdef" for c in value) else None


def reuse_count(conn: sqlite3.Connection, handle: str) -> int | None:
    try:
        row = conn.execute("SELECT reuse_count FROM bridge_session_monitor_stats WHERE session_handle=?", (handle,)).fetchone()
    except sqlite3.OperationalError:  # an older store without the projection
        return None
    return row[0] if row is not None and isinstance(row[0], int) else None


def heavy_turns(conn: sqlite3.Connection, handle: str | None, budget: int) -> int | None:
    """The resumed turns of `handle` (the session dispatch would select) when at or above the budget, else None."""
    turns = reuse_count(conn, handle) if handle is not None else None
    return turns if turns is not None and turns >= budget else None


def _verdict(reasons: list[str]) -> tuple[str, str]:
    verdict = ("TAINTED" if "tainted" in reasons else "HEAVY" if "turn_budget" in reasons
               else "DRIFTED" if "head_moved" in reasons else "OK")
    action = ("handoff+fresh" if "turn_budget" in reasons else "fresh" if "tainted" in reasons
              else "delta" if "head_moved" in reasons else "resume")
    return verdict, action


def _active_workspace(conn: sqlite3.Connection, db: Path, stream: str,
                      peer: str | None) -> tuple[str | None, str | None, str | None]:
    """Copy the delivery ID and recorded workspace before closing the read snapshot."""
    try:
        rows = running_delivery_rows(
            conn, read_at=time.time(), limit=1, workspace_generation=running_workspace_generation(db),
            peer=peer, stream=stream, started_only=True,
            accept=lambda row: not invocation_stopped(conn, row["delivery_id"]),
        )
    except (OSError, UnicodeError, sqlite3.Error):
        return None, None, "status_unavailable"
    if not rows:
        return None, None, "no_active_delivery"
    if len(rows) > 1:
        return None, None, "ambiguous_delivery"
    delivery_id = str(rows[0]["delivery_id"])
    try:
        workspace = _mapping(json.loads(rows[0]["metadata_json"] or "{}")).get("ask_workspace")
    except (TypeError, ValueError):
        workspace = None
    return delivery_id, workspace if isinstance(workspace, str) else None, None


def _remote_workspace(path: Path) -> bool:
    anchor = path.anchor.replace("\\", "/")
    if anchor.startswith("//") and re.fullmatch(r"//\?/[A-Za-z]:/", anchor) is None:
        return True
    if os.name == "nt":
        from ctypes import windll

        return windll.kernel32.GetDriveTypeW(path.anchor) == 4  # DRIVE_REMOTE
    return False


def _dirty_overlap(requested: Sequence[str], delivery_id: str | None, workspace: str | None,
                   reason: str | None) -> dict[str, Any]:
    dirty: list[str] | None = None
    if reason is None:
        path = Path(workspace) if workspace else None
        try:
            if path is not None and path.is_absolute() and not _remote_workspace(path):
                path = path.resolve(strict=True)
                if _remote_workspace(path):
                    path = None
                else:
                    with os.scandir(path):  # Check that the directory is accessible without reading any files.
                        pass
            else:
                path = None
        except (OSError, ValueError):
            path = None
        if path is None:
            reason = "workspace_unavailable"
        else:
            observed = working_tree_paths(path)
            if observed is None:
                reason = "status_unavailable"
            else:
                dirty = [path for path in requested if path in observed]
    return {"status": "observed" if reason is None else "unavailable", "delivery_id": delivery_id,
            "requested": list(requested), "dirty": dirty, "reason": reason}


def stream_health(db_path: str | Path, stream_id: str, *, peer: str | None = None,
                  workspace: str | Path | None = None, touches: Sequence[str] | None = None) -> dict[str, Any]:
    """The `health` object of `diag health --stream`; read-only."""
    db = Path(db_path).resolve()
    uri = f"{db.as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        health = _session_health(conn, db, stream_id, peer=peer, workspace=workspace)
        active = _active_workspace(conn, db, stream_id, peer) if touches is not None else None
    if touches is not None and active is not None:
        health["overlap"] = _dirty_overlap(touches, *active)
    return health


def _session_health(conn: sqlite3.Connection, db: Path, stream_id: str, *, peer: str | None,
                    workspace: str | Path | None) -> dict[str, Any]:
    from peerhub.extensions.adapters.api import API_TARGETS

    budget = _budget(workspace or Path.cwd())
    facts: dict[str, Any] = {"peer_id": peer, "session_handle": None, "generation": None, "resumed_turns": None,
                             "turn_budget": budget, "context_tokens": None, "context_source": None,
                             "head_at_last_turn": None, "head_now": None, "last_turn_input_tokens": None,
                             "review_resume_advised": False, "resume_costly": False, "estimate": None,
                             "resume_estimate": None, "last_turn_binding": None}
    unknown = {"verdict": "UNKNOWN", "reasons": ["no_session"], "action": "-", "facts": facts}
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    lineage = downstream_lineage(conn, stream_id) if "streams" in tables else None
    downstream = downstream_candidate(conn, db, stream_id, peer=peer, tables=tables)
    extra: dict[str, Any] = {"downstream": downstream or lineage} if downstream or lineage else {}
    if lineage:
        extra["from_stream"] = lineage["from_stream"]
    unknown.update(extra)
    if not {"bridge_deliveries", "records"} <= tables:
        return unknown
    if peer is None:
        row = conn.execute("SELECT peer_id FROM bridge_deliveries WHERE stream_id=? ORDER BY seq DESC LIMIT 1",
                           (stream_id,)).fetchone()
        peer = row["peer_id"] if row else None
        facts["peer_id"] = peer
    if peer is None:
        return unknown
    closure_action = None
    if {"bridge_evidence", "bridge_claims"} <= tables:
        from peerhub.extensions.bridge_recovery import stranded
        blocked = None
        with suppress(WorkspaceGenerationError):
            blocked = stranded(conn, stream_id, peer, read_abandon_generation(db))
        if blocked is not None:
            record = blocked["record_id"]
            selector = [f"--stream={stream_id}"] if stream_id.startswith("-") else ["--stream", stream_id]
            closure_action = format_shell_command(["peerhub", "--db", str(db), "monitor", "abandon",
                                                   *selector, "--ask", record])
            facts.update(record_id=record, delivery_id=blocked["delivery_id"])
            unknown = {"verdict": "TAINTED", "reasons": ["blocked_uncertain"], "action": closure_action, "facts": facts, **extra}
    kind = conn.execute("SELECT adapter_ref FROM peers WHERE peer_id=?", (peer,)).fetchone() if "peers" in tables else None
    if (kind["adapter_ref"] if kind else peer) in API_TARGETS:
        return unknown if closure_action else {**unknown, "reasons": ["stateless_peer"]}
    session = (conn.execute("SELECT session_handle, session_generation, state FROM bridge_session_history "
                            "WHERE stream_id=? AND peer_id=? ORDER BY last_seen DESC, session_generation DESC LIMIT 1",
                            (stream_id, peer)).fetchone() if "bridge_session_history" in tables else None)
    if session is None:
        return unknown
    handle = session["session_handle"]
    facts.update(session_handle=handle, generation=session["session_generation"], resumed_turns=reuse_count(conn, handle))
    delivery = conn.execute("SELECT d.delivery_id, r.metadata_json FROM bridge_deliveries d "
                            "JOIN records r ON r.record_id=d.record_id WHERE d.session_handle=? "
                            "ORDER BY d.seq DESC LIMIT 1", (handle,)).fetchone()
    if delivery is not None:
        metadata = _mapping(json.loads(delivery["metadata_json"] or "{}"))
        path = metadata.get("ask_workspace")
        binding = metadata.get("binding")
        if isinstance(binding, str):
            facts["last_turn_binding"] = binding
        if isinstance(path, str):  # the ask's own workspace: its turn budget, the same one the HEAVY guard uses
            facts["turn_budget"] = budget = _budget(path)
        if "bridge_evidence" in tables:
            stored = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='workspace_head' "
                                  "ORDER BY seq DESC LIMIT 1", (delivery["delivery_id"],)).fetchone()
            sha = _mapping(json.loads(stored["detail"]) if stored else None).get("head")
            if isinstance(sha, str) and isinstance(path, str):
                facts["head_at_last_turn"] = sha
                now = workspace_head(path)
                facts["head_now"] = now["head"] if now else None
            facts.update(last_turn_cost(conn, delivery["delivery_id"], path if isinstance(path, str) else workspace))
    reasons: list[str] = []
    if session["state"] == "LOST":
        reasons.append("tainted")
    if facts["resumed_turns"] is not None and facts["resumed_turns"] >= budget:
        reasons.append("turn_budget")
    if facts["head_at_last_turn"] and facts["head_now"] and facts["head_at_last_turn"] != facts["head_now"]:
        reasons.append("head_moved")
    verdict, action = _verdict(reasons)
    if closure_action:
        reasons.insert(0, "blocked_uncertain")
        verdict, action = "TAINTED", closure_action
    if downstream is not None and downstream.get("suggested_stream") is None:
        action = str(downstream["inspect_command"])
    return {"verdict": verdict, "reasons": reasons, "action": action, "facts": facts, **extra}


def _budget(workspace: str | Path) -> int:
    from peerhub.extensions.adapters.profiles import DEFAULT_STREAM_BUDGET, stream_budget
    try:
        return stream_budget(workspace)
    except (OSError, ValueError):
        return DEFAULT_STREAM_BUDGET


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def health_line(health: dict[str, Any]) -> str:
    """One text line: `health: HEAVY (resumed 12/12) -> handoff+fresh`."""
    facts = _mapping(health.get("facts"))
    reasons: list[object] = list(cast(list[object], health.get("reasons") or []))
    details = [str(reason) for reason in reasons if reason != "turn_budget"]
    if facts.get("resumed_turns") is not None:
        details.append(f"resumed {facts['resumed_turns']}/{facts['turn_budget']}")
    if facts.get("context_tokens") is not None:
        details.append(f"context {facts['context_tokens']}")
    if facts.get("last_turn_input_tokens") is not None:
        details.append(f"last turn input {facts['last_turn_input_tokens']}")
    if facts.get("review_resume_advised"):
        details.append("review resume cost")
    if facts.get("resume_costly"):
        if _mapping(facts.get("estimate")).get("verdict") == "fresh":
            details.append(f"resume_costly: {facts['resume_estimate']}; consider --fresh")
        else:  # the owner's token rule
            details.append(f"resume costly ({facts.get('last_turn_input_tokens')} input tokens; consider --fresh)")
            if facts.get("resume_estimate"):
                details.append(str(facts["resume_estimate"]))
    inner = f" ({'; '.join(details)})" if details else ""
    line = f"health: {health.get('verdict')}{inner} -> {health.get('action')}"
    downstream = _mapping(health.get("downstream"))
    if old := health.get("from_stream"):
        line += f"\nfrom_stream: {old}"
    if child := downstream.get("suggested_stream"):
        line += f"\ndownstream candidate: {child}"
    elif downstream.get("reason") == "invocation_active_or_unverified" and downstream.get("inspect_command") != health.get("action"):
        line += f"\n{downstream['inspect_command']}"
    if children := downstream.get("children"):
        line += f"\ndownstream children: {', '.join(children)}"
    return line
