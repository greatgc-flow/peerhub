"""peerhub followup: queue prompts behind a stream's newest turn, and deliver them in the foreground.

Staging, listing, revising, cancelling and importing touch only the follow-up tables in the
selected store and never start a provider. No detached worker runs: a pending entry reports
queued_worker_unavailable until `peerhub ask --deliver-followups` on its stream (with that ask's
options) or `peerhub run work` (behind PEERHUB_RUN_WORKER, with default options) delivers it.
Every command resolves the same caller and workspace generation as `peerhub run`; an
unknown queue ID and another caller's queue ID fail with the same error.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager, suppress
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from peerhub.cli.run_scope import read_run_generation, run_caller_id
from peerhub.cli.support import error_line
from peerhub.core.store import UnknownReferenceError

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers
    from peerhub.extensions.followup_queue import Entry, FollowupScope

ACTIONS = ("enqueue", "list", "show", "revise", "cancel", "import")
WORKER_UNAVAILABLE = "queued_worker_unavailable"
DRAIN = "PEERHUB_RUN_WORKER=1 peerhub run work"
DRAIN_BATCH_LIMIT = 100  # batches per stream in one foreground drain; each batch consumes its entries
FOLLOWUP_MIN_SECONDS = 600.0  # `ask --deliver-followups` needs this much of its total left, or half a shorter one
NOT_FOUND = "no such follow-up in this caller and workspace generation"


class _Refused(Exception):
    def __init__(self, code: str, message: str, rc: int, hint: str | None = None) -> None:
        super().__init__(message)
        self.code, self.rc, self.hint = code, rc, hint


def normalize_argv(argv: list[str]) -> list[str]:
    """`followup STREAM ...` is shorthand for `followup enqueue STREAM ...`."""
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--db":
            index += 2
        elif token.startswith("-"):
            index += 1
        elif token != "followup":
            return argv
        else:
            index += 1
            while index < len(argv) and argv[index].startswith("-"):
                index += 1
            if index < len(argv) and argv[index] not in ACTIONS:
                return [*argv[:index], "enqueue", *argv[index:]]
            return argv
    return argv


def register_followup_parser(subparsers: Subparsers) -> None:
    action_choices = "{" + ",".join(ACTIONS) + "}"
    followup = subparsers.add_parser(
        "followup", help="Queue follow-up prompts behind a stream's newest turn (never starts a provider)",
        usage=f"%(prog)s {action_choices} ...\n"
              "       %(prog)s STREAM --prompt-file F --request-id ID",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="An ask on the stream with --deliver-followups sends queued entries with its own options.\n"
               "The drain below uses default options: read-only, default model, current directory.\n"
               "Queue and inspect in the same caller and store:\n"
               "  peerhub followup s1 --prompt-file next.md --request-id f1\n"
               "  peerhub followup list s1\n"
               "Then deliver in PowerShell:\n"
               "  $env:PEERHUB_RUN_WORKER = '1'\n"
               "  peerhub run work\n"
               "Or deliver in a POSIX shell:\n"
               f"  {DRAIN}",
    )
    actions = followup.add_subparsers(dest="followup_action", required=True, metavar=action_choices)
    enqueue = actions.add_parser("enqueue", help="Queue a prompt; `followup STREAM ...` is the same command unless "
                                                 "STREAM is named like an action, such as list")
    enqueue.add_argument("stream", help="Stream whose newest turn the prompt follows")
    enqueue.add_argument("--prompt-file", required=True, help="UTF-8 file holding the prompt")
    enqueue.add_argument("--request-id", required=True, help="Idempotency key; a retry returns the same queue ID")
    enqueue.add_argument("--peer", help="Peer that answers on the stream; required unless the stream has exactly one delivered peer")
    enqueue.add_argument("--allow-heavy", action="store_true", help="Consent to a HEAVY stream for this entry")
    listing = actions.add_parser("list", help="List queued entries in FIFO order (IDs, states and locators, no prompts)")
    listing.add_argument("stream", help="Stream to list")
    listing.add_argument("--all", action="store_true", dest="include_terminal",
                         help="Include delivered and cancelled history")
    listing.add_argument("--after", type=int, default=0, help="Sequence cursor from the previous page")
    show = actions.add_parser("show", help="Show one entry, its hold reason and next action")
    show.add_argument("queue_id", help="Queue ID")
    show.add_argument("--full", action="store_true", help="Include the current prompt text")
    revise = actions.add_parser("revise", help="Replace a pending entry's prompt at the expected revision")
    revise.add_argument("queue_id", help="Queue ID")
    revise.add_argument("--prompt-file", required=True, help="UTF-8 file holding the new prompt")
    revise.add_argument("--expected-revision", type=int, required=True, help="Revision shown by followup show")
    revise.add_argument("--request-id", required=True, help="Idempotency key for this revision")
    revise.add_argument("--allow-heavy", action="store_true", help="Consent to a HEAVY stream for this revision")
    cancel = actions.add_parser("cancel", help="Cancel a pending or held entry at the expected revision")
    cancel.add_argument("queue_id", help="Queue ID")
    cancel.add_argument("--expected-revision", type=int, required=True, help="Revision shown by followup show")
    imported = actions.add_parser(
        "import", help="Import a legacy store. Entries without verified evidence are imported as held.")
    imported.add_argument("source", help="Path to the legacy follow-up database (opened read-only)")


def run_followup(args: argparse.Namespace) -> int:
    try:
        import peerhub.extensions.followup_queue as _available  # noqa: F401  # pyright: ignore[reportUnusedImport]
    except ImportError:
        error_line("followup_unavailable", "the follow-up queue extension is unavailable", "peerhub guide")
        return 5
    json_output = bool(getattr(args, "json", False))
    try:
        if args.followup_action == "import":
            payload = _import(args.db, args.source)
            _emit(payload, json_output, _import_lines)
            return 0
        scope = resolve_scope(args.db)
        match args.followup_action:
            case "enqueue":
                payload = _enqueue(args, scope)
                _wake_worker(args.db, args.stream)
                _emit(payload, json_output, lambda p: [f"{p['queue_id']}\t{p['state']}\t{p['delivery']}"])
            case "list":
                payload = _list(args.db, scope, args.stream, args.after, args.include_terminal)
                _emit(payload, json_output, _list_lines)
            case "show":
                payload = _show(args.db, scope, args.queue_id, args.full)
                _emit(payload, json_output, _show_lines)
            case "revise":
                payload = _revise(args, scope)
                _emit(payload, json_output, lambda p: [str(p["revision"])])
            case _:
                payload = _cancel(args.db, scope, args.queue_id, args.expected_revision)
                _emit(payload, json_output, lambda p: [f"{p['queue_id']}\t{p['state']}"])
    except _Refused as refused:
        error_line(refused.code, str(refused), refused.hint)
        return refused.rc
    return 0


def _wake_worker(db: str, stream: str) -> None:
    """Hint the run worker after a committed enqueue; a lost hint is recovered by the worker's scan, never an error."""
    from peerhub.cli.run_scope import worker_wake

    try:
        if (wake := worker_wake(db)) is not None:
            wake(stream)
    except Exception:  # the entry is committed; the worker's startup and periodic scans find it
        pass


def resolve_scope(db: str) -> FollowupScope:
    from peerhub.extensions import caller
    from peerhub.extensions.followup_queue import FollowupScope

    caller_id = run_caller_id(caller.detect_caller())
    if not caller_id:
        raise _Refused("followup_caller_unidentified", "no session or owner token; a label is not an identity", 2,
                       "peerhub explain caller-ownership")
    generation = read_run_generation(db)
    if not generation:
        raise _Refused("followup_generation_missing", "workspace.generation is missing or empty beside the database", 2,
                       "peerhub diag health")
    return FollowupScope(caller_id, generation)


def _emit(payload: dict[str, Any], json_output: bool, lines: Callable[[dict[str, Any]], list[str]]) -> None:
    text = json.dumps(payload, ensure_ascii=True) if json_output else "\n".join(lines(payload))
    if text:
        print(text)


@contextmanager
def _writer(db: str) -> Generator[sqlite3.Connection]:
    from peerhub.extensions.followup_queue import ensure_schema

    with closing(sqlite3.connect(db, isolation_level=None, timeout=30)) as conn:
        conn.execute("BEGIN IMMEDIATE")  # closing without COMMIT rolls the transaction back
        ensure_schema(conn)
        yield conn
        conn.execute("COMMIT")


@contextmanager
def _reader(db: str | Path) -> Generator[sqlite3.Connection | None]:
    """A read-only connection, or None when the store holds no current follow-up tables."""
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.extensions.followup_queue import SCHEMA_VERSION, schema_layout

    with closing(sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
        layout = schema_layout(conn)
        if layout not in (0, SCHEMA_VERSION):
            raise SchemaVersionError(f"follow-up schema {layout} is not supported here: nothing was changed")
        yield conn if layout else None


def _stream_generation(conn: sqlite3.Connection, stream: str) -> str | None:
    """A stream's generation is its creation time: a deleted and recreated stream holds its old entries."""
    row = conn.execute("SELECT created_at FROM streams WHERE stream_id = ?", (stream,)).fetchone()
    return None if row is None else str(row[0])


def _read_prompt(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise _Refused("invalid_arguments", f"cannot read --prompt-file {path}: {error}", 2) from error


def _peer(conn: sqlite3.Connection, stream: str, peer: str | None) -> str:
    if peer is not None:
        if conn.execute("SELECT 1 FROM stream_members WHERE stream_id = ? AND peer_id = ?", (stream, peer)).fetchone():
            return peer
        raise _Refused("followup_peer_invalid", f"peer {peer} is not a member of stream {stream}", 2, "peerhub stream show --stream STREAM")
    delivered = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'bridge_deliveries'").fetchone()
    peers = [str(row[0]) for row in conn.execute(
        "SELECT DISTINCT peer_id FROM bridge_deliveries WHERE stream_id = ?", (stream,))] if delivered else []
    if len(peers) != 1:
        raise _Refused("followup_peer_required", f"stream {stream} has {len(peers)} delivered peers; pass --peer", 2,
                       "peerhub followup STREAM --peer PEER --prompt-file F --request-id ID")
    return peers[0]


def _enqueue(args: argparse.Namespace, scope: FollowupScope) -> dict[str, Any]:
    from peerhub.extensions.bridge_ledger import latest_turn
    from peerhub.extensions.followup_delivery import NO_TURN
    from peerhub.extensions.followup_queue import Submission, inspect_sql, stage_sql

    prompt = _read_prompt(args.prompt_file)
    with _writer(args.db) as conn:
        stream_generation = _stream_generation(conn, args.stream)
        if stream_generation is None:
            raise _Refused("stream_not_found", f"stream {args.stream} does not exist", 1, "peerhub stream list")
        stored = conn.execute(
            "SELECT stream_generation, predecessor, anchor_receipt, peer_id, binding, store_lineage FROM followups "
            "WHERE caller = ? AND generation = ? AND request_key = ?",
            (scope.caller, scope.generation, args.request_id)).fetchone()
        if stored is not None:  # a retry keeps the anchor observed at first staging
            stream_generation, anchor, receipt, peer, binding, lineage = stored
            peer = args.peer or peer
        else:
            peer = _peer(conn, args.stream, args.peer)
            other = conn.execute(
                "SELECT peer_id FROM followups WHERE caller = ? AND generation = ? AND stream = ? AND peer_id != ? "
                "AND state IN ('pending', 'held', 'claimed') LIMIT 1",
                (scope.caller, scope.generation, args.stream, peer)).fetchone()
            if other is not None:  # one stream's queue serves one peer; delivery also stops a batch at another peer
                raise _Refused("followup_peer_conflict", f"stream {args.stream} has open follow-ups for peer {other[0]}", 2,
                               f"peerhub followup list {args.stream}")
            turn = latest_turn(conn, args.stream, peer)
            anchor, receipt = (NO_TURN, None) if turn is None else (turn.record_id, f"bridge:{turn.seq}")
            binding, lineage = _recorded_binding(conn, anchor), str(Path(args.db).resolve())
        submission = Submission(store_lineage=lineage, anchor_receipt=receipt, peer_id=peer, binding=binding)
        try:
            queue_id = stage_sql(conn, scope, args.request_id, args.stream, str(stream_generation), str(anchor), prompt,
                                 allow_heavy=args.allow_heavy, submission=submission, now=time.time())
        except ValueError as error:
            raise _refusal(error) from error
        entry = inspect_sql(conn, scope, queue_id)
    assert entry is not None
    return {**entry_view(entry), "peer": peer}


def _refusal(error: ValueError) -> _Refused:
    if "exceeds" in str(error):
        return _Refused("followup_prompt_too_large", str(error), 2, "peerhub explain prompt_too_large")
    return _Refused("followup_conflict", str(error), 2, "peerhub followup list STREAM --all")


def deliver_after_ask(args: argparse.Namespace, result: dict[str, Any], rc: int, options: dict[str, Any],
                      budget_warning: Callable[[dict[str, Any]], None]) -> None:
    """`ask --deliver-followups` (#681): after the first reply is out, send this caller's queued follow-ups for the
    stream as one more turn with the ask's own options, and report it on one line. Never changes the exit code."""
    try:
        line = _follow_up(args, result, rc, options, budget_warning)
    except Exception as error:
        line = {"status": "error", "reason": type(error).__name__}
    if line is not None:
        _print_follow_up(args, result, line)


def _print_follow_up(args: argparse.Namespace, result: dict[str, Any], line: dict[str, Any]) -> None:
    from peerhub.cli.ask_cmd import quote_result_value
    from peerhub.core.shell import format_shell_command

    db = ["--db", str(args.db)] if getattr(args, "db_source", None) == "explicit" else []
    target = (["result", str(line["id"]), "--full"] if line["status"] == "delivered" and line.get("id")
              else ["followup", "list", str(result.get("stream_id"))])
    order = ("status", "reason", "entries", "id", "request", "reply", "breach", "denied", "cc_local_settings",
             "ag_command_denial", "ag_sandbox_bypass", "ag_bypass_check", "ms")
    fields = [f"reply={quote_result_value(line[key][0])}@{line[key][1]}" if key == "reply"  # quoted as in ASK-RESULT
              else f"{key}={quote_result_value(line[key])}" for key in order if line.get(key) is not None]
    fields.append(f"next={quote_result_value(format_shell_command(['peerhub', *db, *target]))}")
    try:
        print(f'FOLLOWUP-RESULT {" ".join(fields)}', flush=True)
    except OSError:  # a closed pipe: later flushes of stdout must not change the exit code either
        _discard_stdout()


def _discard_stdout() -> None:
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError):
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    finally:
        os.close(devnull)


def _open_entries(db: str, scope: FollowupScope, stream: str) -> list[tuple[str, str | None, str | None, str]]:
    """(state, peer, hold reason, anchor) of this caller's open entries on the stream, oldest first. Read-only."""
    with _reader(db) as conn:
        if conn is None:
            return []
        return conn.execute("SELECT state, peer_id, hold_reason, predecessor FROM followups WHERE caller = ? "
                            "AND generation = ? AND stream = ? AND state IN ('pending', 'held', 'claimed') ORDER BY seq",
                            (scope.caller, scope.generation, stream)).fetchall()


def _other_binding(db: str, anchors: list[str], record_id: str) -> bool:
    """True when an anchor turn does not record the same binding as this ask's prompt; a missing one differs."""
    with closing(sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
        mine = _recorded_binding(conn, record_id)
        theirs = [_recorded_binding(conn, anchor) for anchor in anchors]
    return any(binding is None or binding != mine for binding in theirs)


def _recorded_binding(conn: sqlite3.Connection, record_id: str) -> str | None:
    row = conn.execute("SELECT json_extract(CASE WHEN json_valid(metadata_json) THEN metadata_json END, '$.binding') "
                       "FROM records WHERE record_id = ?", (record_id,)).fetchone()
    return None if row is None else row[0]


def _follow_up(args: argparse.Namespace, result: dict[str, Any], rc: int, options: dict[str, Any],
               budget_warning: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
    """The fields of the FOLLOWUP-RESULT line, or None when there is nothing to report."""
    from peerhub._model_config import ASK_ADMISSION_SECONDS, UNSET
    from peerhub.extensions import ask as ask_module, followup_delivery
    from peerhub.extensions.run_launcher import owner_alive

    stream = str(result["stream_id"])
    scope = resolve_scope(args.db)
    entries = _open_entries(args.db, scope, stream)
    if not entries:
        return None
    # Recovery comes before every skip: a gone owner's batch must not stay claimed, where it cannot be cancelled.
    followup_delivery.recover_stream(args.db, scope, stream, entries[0][1] or args.peer, owner_alive=owner_alive)
    entries = _open_entries(args.db, scope, stream)
    if not entries:
        return None
    state, peer, reason, _ = entries[0]
    if state == "held":
        return {"status": "held", "reason": reason}
    if peer != args.peer:
        return {"status": "skipped", "reason": "other_peer"}
    if rc != 0:
        return {"status": "skipped", "reason": "ask_not_ok"}
    if args.task_class == "review" and any(
            text.strip().casefold() == "read-only. no tools; answer in chat." for text in args.prompt.splitlines()):
        # the batch prompt lacks the line, so cc would resume the session with more tools
        return {"status": "skipped", "reason": "no_tools_brief"}
    if args.task_class == "vote":
        return {"status": "skipped", "reason": "vote"}
    anchors = [str(anchor) for state, _peer_id, _reason, anchor in entries if state != "held" and anchor]
    if anchors and _other_binding(args.db, anchors, str(result["requested_record_id"])):
        return {"status": "skipped", "reason": "binding_changed"}
    total: object = args.timeout_seconds
    if total is UNSET:  # on a replay this is the stored policy of the original ask
        total = cast("dict[str, object]", result.get("timeout_policy") or {}).get("total_seconds")
    if not isinstance(total, (int, float)):
        return {"status": "skipped", "reason": "time_limit"}
    remaining = total - (time.monotonic() - float(args.ask_started_at))
    if remaining < min(FOLLOWUP_MIN_SECONDS, total / 2):
        return {"status": "skipped", "reason": "time_limit"}
    with _reader(args.db) as conn:
        generation = None if conn is None else _stream_generation(conn, stream)
    sent: dict[str, Any] = {}

    def send(db: str | Path, peer_id: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        request = str(kwargs["request_id"])
        with closing(sqlite3.connect(db)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM followups WHERE batch_id = ?",
                                 (request.removeprefix(followup_delivery.REQUEST_PREFIX),)).fetchone()[0]
        sent.update(entries=count, request=request, started=time.monotonic())
        with suppress(OSError):  # printed directly: the ask's notice hides checkpoint-like lines in the default mode
            print(f"Delivering {count} queued follow-up(s) on stream {stream} (request {request}). "
                  "Keep this ID for recovery.", file=sys.stderr, flush=True)
        try:
            reply = ask_module.ask(db, peer_id, prompt, **kwargs)
        finally:
            sent["ms"] = round((time.monotonic() - sent["started"]) * 1000)
        sent["result"] = reply
        if isinstance(reply.get("stream_budget"), dict):
            with suppress(OSError):
                budget_warning(reply["stream_budget"])
        return reply

    outcome = followup_delivery.deliver_next(
        args.db, scope, stream, args.peer, stream_generation=str(generation), ask_fn=send,
        lease_sec=ASK_ADMISSION_SECONDS + followup_delivery.WORKER_LEASE_SECONDS, timeout_s=remaining, **options)
    if outcome.status == "idle":
        return None
    return _outcome_line(outcome.status, outcome.reason, sent, args.expect_paths)


def _outcome_line(status: str, reason: str | None, sent: dict[str, Any], expect_paths: list[str]) -> dict[str, Any]:
    from peerhub.cli.ask_cmd import result_safety_fields

    reply: dict[str, Any] = sent.get("result") or {}
    line: dict[str, Any] = {"status": status, "reason": reason, "entries": sent.get("entries"),
                            "request": sent.get("request"), "ms": sent.get("ms"),
                            "id": reply.get("requested_record_id"), **result_safety_fields(reply, expect_paths)}
    if status == "delivered":
        if reply.get("error") is not None or reply.get("status") not in ("delivered", "recovered_terminal"):
            line["reason"] = reply.get("status")  # a clean turn can still be a failed ask, for example denied_empty
        position = reply.get("response_position")
        if type(position) is int and position > 0:
            line["reply"] = (str(reply.get("stream_id")), position)
    return line


def entry_view(entry: Entry) -> dict[str, Any]:
    """The public receipt of one entry: IDs, state, reason, locators and next action; never the prompt."""
    view = {key: value for key, value in asdict(entry).items() if key not in ("prompt", "submission_digest")}
    view["delivery"] = {"pending": WORKER_UNAVAILABLE}.get(entry.state, entry.state)
    view["next"] = next_action(entry)
    return view


def next_action(entry: Entry) -> str | None:
    match entry.state:
        case "pending":
            return DRAIN
        case "held":
            from peerhub.cli.recovery import REGISTRY

            if entry.hold_reason in REGISTRY:
                return f"peerhub explain {entry.hold_reason}"
            return f"peerhub followup show {entry.queue_id}"
        case "claimed":
            return f"wait for batch {entry.batch_id}; {DRAIN} reconciles it after its owner exits"
        case "delivered" if entry.prompt_ref:
            return f"peerhub result {entry.prompt_ref}"
        case _:
            return None


def _list(db: str, scope: FollowupScope, stream: str, after: int, include_terminal: bool) -> dict[str, Any]:
    from peerhub.extensions.followup_queue import list_page_sql

    with _reader(db) as conn:
        known = _known_stream(db, stream)
        if not known and (conn is None or not list_page_sql(conn, scope, stream, limit=1, include_terminal=True).entries):
            raise UnknownReferenceError(f"unknown stream {stream!r}", kind="stream", name=stream)
        if conn is None:
            return {"stream": stream, "entries": [], "next_after": None}
        page = list_page_sql(conn, scope, stream, after_seq=after, include_terminal=include_terminal)
    return {"stream": stream, "entries": [entry_view(entry) for entry in page.entries], "next_after": page.next_after}


def _known_stream(db: str, stream: str) -> bool:
    """Whether the store has the stream, with or without follow-up tables."""
    with closing(sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='streams'").fetchone() is None:
            return False
        return _stream_generation(conn, stream) is not None


def _list_lines(payload: dict[str, Any]) -> list[str]:
    lines = [f"{e['seq']}\t{e['queue_id']}\t{e['state']}\trev {e['revision']}\t{e['hold_reason'] or e['delivery']}"
             f"\t{e['locator'] or '-'}" for e in payload["entries"]]
    if payload["next_after"] is not None:
        lines.append(f"next: peerhub followup list {payload['stream']} --after {payload['next_after']}")
    return lines


def _show(db: str, scope: FollowupScope, queue_id: str, full: bool) -> dict[str, Any]:
    from peerhub.extensions.followup_queue import inspect_sql

    with _reader(db) as conn:
        entry = None if conn is None else inspect_sql(conn, scope, queue_id, with_prompt=full)
    if entry is None:
        raise _Refused("followup_not_found", NOT_FOUND, 1, "peerhub followup list STREAM --all")
    view = entry_view(entry)
    if full:
        view["prompt"] = entry.prompt
    return view


def _show_lines(payload: dict[str, Any]) -> list[str]:
    from peerhub.core.text import strip_terminal_controls

    keys = ("queue_id", "stream", "state", "revision", "hold_reason", "delivery", "anchor", "batch_id", "locator",
            "receipt_ref", "legacy_note", "next")
    lines = [f"{key}: {'-' if payload.get(key) is None else payload[key]}" for key in keys]
    if "prompt" in payload:
        lines += ["prompt:", strip_terminal_controls(str(payload["prompt"]))]
    return lines


def _revise(args: argparse.Namespace, scope: FollowupScope) -> dict[str, Any]:
    from peerhub.extensions.followup_queue import inspect_sql, revise_sql

    prompt = _read_prompt(args.prompt_file)
    with _writer(args.db) as conn:
        entry = inspect_sql(conn, scope, args.queue_id)
        if entry is None:
            raise _Refused("followup_not_found", NOT_FOUND, 1, "peerhub followup list STREAM --all")
        try:
            revision = revise_sql(conn, scope, args.queue_id, args.request_id, args.expected_revision, prompt,
                                  allow_heavy=args.allow_heavy, now=time.time())
        except ValueError as error:
            raise _refusal(error) from error
    if revision is None:
        raise _stale(entry)
    return {"queue_id": args.queue_id, "revision": revision}


def _stale(entry: Entry) -> _Refused:
    return _Refused("followup_revision_conflict", f"follow-up is {entry.state} at revision {entry.revision}", 3,
                    f"peerhub followup show {entry.queue_id}")


def _cancel(db: str, scope: FollowupScope, queue_id: str, expected_revision: int) -> dict[str, Any]:
    from peerhub.extensions.followup_queue import cancel_sql, inspect_sql

    with _writer(db) as conn:
        entry = inspect_sql(conn, scope, queue_id)
        if entry is None:
            raise _Refused("followup_not_found", NOT_FOUND, 1, "peerhub followup list STREAM --all")
        repeated = entry.state == "cancelled" and entry.revision == expected_revision
        if not repeated and not cancel_sql(conn, scope, queue_id, expected_revision=expected_revision, now=time.time()):
            raise _stale(entry)
    return {"queue_id": queue_id, "state": "cancelled", "revision": expected_revision}


def _import(db: str, source: str) -> dict[str, Any]:
    from peerhub.extensions.followup_import import ImportConflict, import_legacy_store

    if not Path(source).is_file():
        raise _Refused("followup_import_source_missing", f"source {source} does not exist", 5, "peerhub followup import --help")
    with closing(sqlite3.connect(db, isolation_level=None, timeout=30)) as conn:
        try:
            report = import_legacy_store(conn, source)
        except ImportConflict as error:
            raise _Refused("followup_import_conflict", str(error), 2, "peerhub followup list STREAM --all") from error
    return {"source_db_identity": report.source_db_identity, "snapshot_digest": report.snapshot_digest.hex(),
            "created": report.created, "entries": [asdict(entry) for entry in report.entries]}


def _import_lines(payload: dict[str, Any]) -> list[str]:
    lines = [f"{e['queue_id']}\t{e['state']}\t{e['hold_reason'] or '-'}\t{'created' if e['created'] else 'existing'}"
             for e in payload["entries"]]
    held = sum(e["state"] == "held" for e in payload["entries"])
    return [*lines, f"imported {payload['created']} new of {len(payload['entries'])}; {held} held for owner reconciliation"]


def _targets(db: str, scope: FollowupScope) -> list[tuple[str, str, str | None]]:
    with _reader(db) as conn:
        if conn is None:
            return []
        return [(str(stream), str(peer), _stream_generation(conn, str(stream))) for stream, peer, _first in conn.execute(
            "SELECT stream, peer_id, MIN(seq) FROM followups WHERE caller = ? AND generation = ? AND peer_id IS NOT NULL "
            "AND state IN ('pending', 'claimed') GROUP BY stream, peer_id ORDER BY 3", (scope.caller, scope.generation))]


def drain(db: str, scope: FollowupScope, *, ask_fn: Callable[..., dict[str, Any]]) -> list[dict[str, Any]]:
    """Recover, then deliver each queued (stream, peer) in the foreground; repeat while a pass delivers.

    FIFO is per stream, so a batch stops at another peer's entry and that peer's turn comes later in the pass or
    in the next one. A failure on one stream is reported as an error outcome and the drain continues."""
    from peerhub.extensions import followup_delivery
    from peerhub.extensions.run_launcher import owner_alive

    if not Path(db).is_file():
        return []
    results: list[dict[str, Any]] = []
    recovered: set[tuple[str, str]] = set()
    budget = DRAIN_BATCH_LIMIT
    while budget > 0:
        progressed = False
        for stream, peer, generation in _targets(db, scope):
            row: dict[str, Any] = {"stream": stream, "peer": peer, "recovered": {}, "outcomes": []}
            results.append(row)
            try:
                if (stream, peer) not in recovered:
                    recovered.add((stream, peer))
                    row["recovered"] = followup_delivery.recover_stream(db, scope, stream, peer, owner_alive=owner_alive)
                if generation is None:
                    row["outcomes"].append({"status": "refused", "reason": "unknown_stream", "batch_id": None,
                                            "receipt_ref": None})
                while generation is not None and budget > 0:
                    budget -= 1
                    outcome = followup_delivery.deliver_next(db, scope, stream, peer, stream_generation=generation,
                                                             ask_fn=ask_fn)
                    row["outcomes"].append(asdict(outcome))
                    if outcome.status != "delivered":
                        break
                    progressed = True
            except Exception as error:  # reported per stream; a started batch is reconciled, never replayed
                row["outcomes"].append({"status": "error", "reason": type(error).__name__, "batch_id": None,
                                        "receipt_ref": None})
        if not progressed:
            break
    return results


def queue_health(db: str, stream: str) -> dict[str, Any] | None:
    """The caller's queue on one stream for diag health, or None when nothing is queued there. Read-only."""
    try:
        from peerhub.extensions.followup_queue import list_page_sql
    except ImportError:
        return None
    try:
        with _reader(db) as conn:
            if conn is None:
                return None
            try:
                scope = resolve_scope(db)
            except _Refused:
                return None  # without a caller scope nothing is shown, not even whether others queued entries
            count = conn.execute("SELECT COUNT(*) FROM followups WHERE caller = ? AND generation = ? AND stream = ? "
                                 "AND state IN ('pending', 'claimed', 'held')",
                                 (scope.caller, scope.generation, stream)).fetchone()[0]
            if not count:
                return None
            page = list_page_sql(conn, scope, stream)
    except Exception:  # diag stays read-only and never fails on the optional queue line
        return None
    head = page.entries[0] if page.entries else None
    return {"count": int(count), "head": None if head is None else {
        "queue_id": head.queue_id, "state": head.state, "reason": head.hold_reason, "next": next_action(head)}}


def queue_health_line(health: dict[str, Any]) -> str:
    head = health.get("head")
    if not head:
        return f"followups: {health['count']} queued"
    reason = f" ({head['reason']})" if head.get("reason") else ""
    return f"followups: {health['count']} queued; head {head['state']}{reason}; next: {head['next'] or '-'}"
