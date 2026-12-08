"""Read retained ask evidence in the selected caller and workspace scope."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, TYPE_CHECKING

from peerhub._reply_completeness import linked_reply_proof_sql
from peerhub.cli.store_select import report_missing_store
from peerhub.cli.support import error_line
from peerhub.core.load_limits import MINE
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.store import storage_errors
from peerhub.core.text import one_line_cause, strip_terminal_controls

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_show_parser(subparsers: Subparsers) -> None:
    show = subparsers.add_parser("show", help="Show retained job evidence")
    subjects = show.add_subparsers(dest="show_subject", required=True)
    ask = subjects.add_parser("ask", help="Show the verified response to an ask prompt")
    ask.add_argument("record_id", metavar="PROMPT_ID")
    ask.add_argument("--full", action="store_true", required=True, help="Return the full verified response")


def register_result_parser(subparsers: Subparsers) -> None:
    result = subparsers.add_parser("result", help="Read a verified ask result")
    result.add_argument("record_id", metavar="ID", help="Prompt ID, reply ID, STREAM@POSITION or run ID")
    result.add_argument("--full", action="store_true", help="Include the full verified reply")


def _completed_run_prompt(conn: sqlite3.Connection, run_id: str) -> tuple[str, None] | None:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is None:
        return None
    run = conn.execute("SELECT d.record_id FROM runs u JOIN bridge_deliveries d ON u.receipt_ref='bridge:'||d.seq "
                       "WHERE u.run_id=? AND u.state='completed'", (run_id,)).fetchone()
    return (run[0], None) if run else None


def _result_target(conn: sqlite3.Connection, identifier: str) -> tuple[str, str | None] | None:
    projection = "SELECT record_id, kind, reply_to FROM records WHERE "
    row = conn.execute(projection + "record_id=?", (identifier,)).fetchone()
    if row is None:
        stream, _, position = identifier.rpartition("@")
        if stream and 0 < len(position) <= 19 and position.isascii() and position.isdecimal():
            seq = int(position)
            if 0 < seq <= (1 << 63) - 1:
                row = conn.execute(projection + "stream_id=? AND position=?", (stream, seq)).fetchone()
    if row is None:
        return _completed_run_prompt(conn, identifier)
    if row["kind"] == "prompt":
        return row["record_id"], None
    if row["kind"] == "response" and row["reply_to"]:
        return row["reply_to"], row["record_id"]
    return None


def _verified_response(
    conn: sqlite3.Connection, record_id: str, generation: str, *, aliases: bool,
) -> sqlite3.Row | None:
    from peerhub.extensions.delivery_reads import invocation_marker_join, invocation_process_fields

    if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                    "AND name IN ('records','bridge_deliveries','bridge_evidence')").fetchone()[0] != 3:
        return None
    target = _result_target(conn, record_id) if aliases else (record_id, None)
    if target is None:
        return None
    prompt_id, reply_id = target
    proof = linked_reply_proof_sql("d", "r")
    row = conn.execute(
        "SELECT r.record_id, r.body_json, r.stream_id, r.position, p.record_id AS prompt_id, d.delivery_id, "
        "p.stream_id AS prompt_stream, p.position AS prompt_position, "
        f"(d.acked=1 AND {proof}='complete') AS verified, "
        + invocation_process_fields("d.delivery_id")
        + "FROM records p JOIN bridge_deliveries d ON d.record_id=p.record_id AND d.stream_id=p.stream_id "
        + ("LEFT " if aliases else "") + "JOIN records r ON r.record_id=d.response_record_id "
        + invocation_marker_join("d.delivery_id")
        + "WHERE p.record_id=? AND p.kind='prompt' AND (? IS NULL OR r.record_id=?) "
        "AND json_extract(CASE WHEN json_valid(p.metadata_json) THEN p.metadata_json END,'$.workspace_generation')=? "
        + ("" if aliases else f"AND d.acked=1 AND {proof}='complete' ")
        + "ORDER BY d.seq DESC, d.delivery_id DESC LIMIT 1",
        (prompt_id, reply_id, reply_id, generation),
    ).fetchone()
    # Only the prompt side of an unverified exchange is held; a claimed reply ID stays unknown.
    return row if row is None or row["verified"] or (aliases and reply_id is None) else None


def _unavailable(reason: str) -> int:
    print(json.dumps({"reason": reason, "records_returned": 0}))
    error_line(reason, "workspace generation changed during the read" if reason == "scope_changed" else "unknown ask ID")
    return 1


def _read_verified(
    args: argparse.Namespace, *, aliases: bool,
) -> tuple[int, sqlite3.Row | None, dict[str, Any] | None]:
    db = Path(args.db).resolve()
    source = getattr(args, "db_source", None)

    def missing_store() -> bool:
        return report_missing_store(db, json_output=getattr(args, "json", False),
                                    selected=source in ("explicit", "env"), source=source)

    if missing_store():
        return 5, None, None

    from peerhub.extensions.ask import open_ask_snapshot
    from peerhub.extensions.caller import caller_facts, caller_relation, detect_caller
    from peerhub.extensions.delivery_reads import running_workspace_generation

    reader = detect_caller()
    lineage = running_workspace_generation(db)
    meter = None
    with storage_errors():
        try:
            conn = open_ask_snapshot(db)
        except sqlite3.OperationalError:
            if missing_store():
                return 5, None, None
            raise
        with closing(conn):
            conn.execute("BEGIN")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SUPPORTED_SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
            row = _verified_response(conn, args.record_id, lineage, aliases=aliases) if lineage else None
            if row is not None and caller_relation(reader, caller_facts(row["caller_detail"]) or {})[0] != MINE:
                row = None
            if aliases and args.json and row is not None and row["verified"]:
                from peerhub.extensions.ask_budgets import read_phase_usage

                meter = read_phase_usage(conn, row["delivery_id"])
    if running_workspace_generation(db) != lineage:
        return _unavailable("scope_changed"), None, None
    if row is None:
        return _unavailable("unknown_id"), None, None
    return 0, row, meter


def run_show(args: argparse.Namespace) -> int:
    code, row, _ = _read_verified(args, aliases=False)
    if row is None:
        return code
    print(json.dumps({"requested_record_id": args.record_id, "response_record_id": row["record_id"],
                      "response": json.loads(row["body_json"]), "stream": row["stream_id"],
                      "response_position": row["position"]}))
    return 0


def run_result(args: argparse.Namespace) -> int:
    code, row, meter = _read_verified(args, aliases=True)
    if row is None:
        return code
    if not row["verified"]:
        locator = f"{row['prompt_stream']}@{row['prompt_position']}"
        if args.json:
            print(json.dumps({"prompt_id": row["prompt_id"], "locator": locator, "status": "held",
                              "verification": "unverified"}))
        else:
            print(f"held unverified {one_line_cause(locator)}")
        return 3
    response: object = json.loads(row["body_json"])
    text = response if isinstance(response, str) else json.dumps(response)
    first_line = next((line for line in strip_terminal_controls(text).splitlines() if line.strip()), "")
    hand_back = one_line_cause(first_line)
    locator = f"{row['stream_id']}@{row['position']}"
    if args.json:
        payload = {"prompt_id": row["prompt_id"], "response_record_id": row["record_id"], "locator": locator,
                   "status": "verified", "hand_back": hand_back, "usage": meter}
        if args.full:
            payload["response"] = response
        print(json.dumps(payload))
    else:
        print(f"verified {one_line_cause(locator)}")
        print(strip_terminal_controls(text).replace("\r\n", "\n").replace("\r", "\n") if args.full else hand_back)
    return 0
