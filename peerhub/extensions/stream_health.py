"""Session health of a stream (#522) and the HEAVY guard before a resume (sync design P1).

Facts come from the store and repository files; PeerHub gives the verdict and the facts, the AI decides. Only a
resume of a session at or above the resumed-turn budget is refused, before any provider call (`--allow-heavy`
overrides it). See docs/design/remaining-0.29-2026-11-29.md, D2 and D3.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, cast

from peerhub.core.shell import format_shell_command

VERDICTS = ("OK", "HEAVY", "DRIFTED", "TAINTED", "UNKNOWN")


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


def stream_health(db_path: str | Path, stream_id: str, *, peer: str | None = None,
                  workspace: str | Path | None = None) -> dict[str, Any]:
    """The `health` object of `diag health --stream`; read-only."""
    from peerhub.extensions.adapters.api import API_TARGETS

    budget = _budget(workspace or Path.cwd())
    facts: dict[str, Any] = {"peer_id": peer, "session_handle": None, "generation": None, "resumed_turns": None,
                             "turn_budget": budget, "context_tokens": None, "context_source": None,
                             "head_at_last_turn": None, "head_now": None}
    unknown = {"verdict": "UNKNOWN", "reasons": ["no_session"], "action": "-", "facts": facts}
    db = Path(db_path).resolve()
    uri = f"{db.as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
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
            from peerhub.extensions.bridge_recovery import WorkspaceGenerationError, read_abandon_generation, stranded
            blocked = None
            with suppress(WorkspaceGenerationError):
                blocked = stranded(conn, stream_id, peer, read_abandon_generation(db))
            if blocked is not None:
                record = blocked["record_id"]
                selector = [f"--stream={stream_id}"] if stream_id.startswith("-") else ["--stream", stream_id]
                closure_action = format_shell_command(["peerhub", "--db", str(db), "monitor", "abandon",
                                                       *selector, "--ask", record])
                facts.update(record_id=record, delivery_id=blocked["delivery_id"])
                unknown = {"verdict": "TAINTED", "reasons": ["blocked_uncertain"], "action": closure_action, "facts": facts}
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
            path = _mapping(json.loads(delivery["metadata_json"] or "{}")).get("ask_workspace")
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
                evidence = conn.execute("SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='session_telemetry' "
                                        "ORDER BY seq DESC LIMIT 1", (delivery["delivery_id"],)).fetchone()
                detail = _mapping(json.loads(evidence["detail"]) if evidence else None)
                if isinstance(detail.get("last_input_tokens"), int):
                    facts.update(context_tokens=detail["last_input_tokens"], context_source=detail.get("source"))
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
    return {"verdict": verdict, "reasons": reasons, "action": action, "facts": facts}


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
    inner = f" ({'; '.join(details)})" if details else ""
    return f"health: {health.get('verdict')}{inner} -> {health.get('action')}"
