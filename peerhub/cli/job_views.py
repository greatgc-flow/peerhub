"""Read retained ask evidence in the selected caller and workspace scope."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from peerhub._reply_completeness import linked_reply_proof_sql
from peerhub.cli.store_select import report_missing_store
from peerhub.cli.support import error_line
from peerhub.core.load_limits import MINE
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.store import storage_errors

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_show_parser(subparsers: Subparsers) -> None:
    show = subparsers.add_parser("show", help="Show retained job evidence")
    subjects = show.add_subparsers(dest="show_subject", required=True)
    ask = subjects.add_parser("ask", help="Show the verified response to an ask prompt")
    ask.add_argument("record_id", metavar="PROMPT_ID")
    ask.add_argument("--full", action="store_true", required=True, help="Return the full verified response")


def register_result_parser(subparsers: Subparsers) -> None:
    result = subparsers.add_parser("result", help="Show the result for a prompt, reply or run ID")
    result.add_argument("record_id", metavar="ID", help="Prompt ID, reply ID, STREAM@POSITION or run ID")
    result.add_argument("--full", action="store_true", help="Return the verified reply content")
    result.add_argument("--json", action="store_true", help="Emit JSON")


def _verified_response(conn: sqlite3.Connection, record_id: str, generation: str) -> sqlite3.Row | None:
    from peerhub.extensions.delivery_reads import invocation_marker_join, invocation_process_fields

    if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                    "AND name IN ('records','bridge_deliveries','bridge_evidence')").fetchone()[0] != 3:
        return None
    return conn.execute(
        "SELECT r.record_id, r.body_json, r.stream_id, r.position, " + invocation_process_fields("d.delivery_id")
        + "FROM records p JOIN bridge_deliveries d ON d.record_id=p.record_id AND d.stream_id=p.stream_id "
        "JOIN records r ON r.record_id=d.response_record_id "
        + invocation_marker_join("d.delivery_id")
        + "WHERE p.record_id=? AND p.kind='prompt' AND d.acked=1 "
        "AND json_extract(CASE WHEN json_valid(p.metadata_json) THEN p.metadata_json END,'$.workspace_generation')=? "
        f"AND {linked_reply_proof_sql('d', 'r')}='complete' ORDER BY d.seq DESC, d.delivery_id DESC LIMIT 1",
        (record_id, generation),
    ).fetchone()


def _unavailable(reason: str) -> int:
    print(json.dumps({"reason": reason, "records_returned": 0}))
    error_line(reason, "workspace generation changed during the read" if reason == "scope_changed" else "unknown ask ID")
    return 1


def run_show(args: argparse.Namespace) -> int:
    db = Path(args.db).resolve()
    source = getattr(args, "db_source", None)

    def missing_store() -> bool:
        return report_missing_store(db, json_output=getattr(args, "json", False),
                                    selected=source in ("explicit", "env"), source=source)

    if missing_store():
        return 5

    from peerhub.extensions.ask import open_ask_snapshot
    from peerhub.extensions.caller import caller_facts, caller_relation, detect_caller
    from peerhub.extensions.delivery_reads import running_workspace_generation

    reader = detect_caller()
    lineage = running_workspace_generation(db)
    with storage_errors():
        try:
            conn = open_ask_snapshot(db)
        except sqlite3.OperationalError:
            if missing_store():
                return 5
            raise
        with closing(conn):
            conn.execute("BEGIN")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SUPPORTED_SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
            row = _verified_response(conn, args.record_id, lineage) if lineage else None
    if running_workspace_generation(db) != lineage:
        return _unavailable("scope_changed")
    if row is None or caller_relation(reader, caller_facts(row["caller_detail"]) or {})[0] != MINE:
        return _unavailable("unknown_id")
    print(json.dumps({"requested_record_id": args.record_id, "response_record_id": row["record_id"],
                      "response": json.loads(row["body_json"]), "stream": row["stream_id"],
                      "response_position": row["position"]}))
    return 0


def _prompt_for(conn: sqlite3.Connection, ident: str) -> tuple[str, str | None] | None:
    """Map a prompt ID, reply ID, STREAM@POSITION locator or run ID to (prompt ID, claimed reply ID)."""
    def record(sql: str, args: tuple[object, ...]) -> tuple[str, str | None] | None:
        row = conn.execute(sql, args).fetchone()
        if row is None:
            return None
        if row[1] == "prompt":
            return row[0], None
        return (row[2], row[0]) if row[1] == "response" and row[2] else None

    base = "SELECT record_id,kind,reply_to FROM records WHERE "
    found = record(base + "record_id=?", (ident,))
    stream, sep, position = ident.rpartition("@")
    if found is None and sep and position.isdigit():
        found = record(base + "stream_id=? AND position=?", (stream, int(position)))
    if found is None and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
        run = conn.execute("SELECT d.record_id FROM runs u JOIN bridge_deliveries d "
                           "ON u.receipt_ref='bridge:'||d.seq WHERE u.run_id=? AND u.state='completed'", (ident,)).fetchone()
        found = (run[0], None) if run else None
    return found


def _result_row(conn: sqlite3.Connection, ident: str, generation: str) -> sqlite3.Row | None:
    from peerhub.extensions.delivery_reads import invocation_marker_join, invocation_process_fields

    if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                    "AND name IN ('records','bridge_deliveries','bridge_evidence')").fetchone()[0] != 3:
        return None
    target = _prompt_for(conn, ident)
    if target is None:
        return None
    row = conn.execute(
        "SELECT p.record_id AS prompt_id, p.stream_id, p.position AS prompt_position, d.certainty, d.acked, "
        "d.response_record_id, r.body_json, r.position AS reply_position, r.metadata_json AS reply_metadata, "
        + invocation_process_fields("d.delivery_id")
        + f"{linked_reply_proof_sql('d', 'r')} AS proof "
        "FROM records p JOIN bridge_deliveries d ON d.record_id=p.record_id AND d.stream_id=p.stream_id "
        "LEFT JOIN records r ON r.record_id=d.response_record_id "
        + invocation_marker_join("d.delivery_id")
        + "WHERE p.record_id=? AND p.kind='prompt' "
        "AND json_extract(CASE WHEN json_valid(p.metadata_json) THEN p.metadata_json END,'$.workspace_generation')=? "
        "ORDER BY d.seq DESC, d.delivery_id DESC LIMIT 1",
        (target[0], generation),
    ).fetchone()
    if row is not None and target[1] is not None and row["response_record_id"] != target[1]:
        return None
    return row


def _usage(metadata_json: str | None) -> dict[str, int | None]:
    try:
        usage = json.loads(metadata_json or "{}").get("usage")
        normalized = usage["normalized"] if usage["coverage"]["state"] == "MEASURED" else {}
    except (ValueError, TypeError, KeyError, AttributeError):
        normalized = {}

    def count(*names: str) -> int | None:
        for name in names:
            value = normalized.get(name)
            if type(value) is int and value >= 0:
                return value
        return None

    return {"input_tokens": count("provider_input_tokens"), "output_tokens": count("output_tokens"),
            "cache_read_tokens": count("cache_read_input_tokens", "cached_input_tokens")}


def _result_fields(row: sqlite3.Row, full: bool) -> dict[str, object]:
    verified = bool(row["acked"]) and row["proof"] == "complete"
    locator = f"{row['stream_id']}@{row['reply_position'] if verified else row['prompt_position']}"
    fields: dict[str, object] = {"prompt_id": row["prompt_id"], "locator": locator}
    if not verified:
        status = "held" if row["certainty"] == "TERMINAL" else str(row["certainty"]).lower()
        fields.update(status=status, verification="unverified",
                      next_action=f"inspect stream {row['stream_id']} at {locator}; no reply is available")
        return fields
    reply = json.loads(row["body_json"])
    text = reply if isinstance(reply, str) else json.dumps(reply)
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    fields.update(status="verified", verification="verified", hand_back=first[:200],
                  usage=_usage(row["reply_metadata"]),
                  next_action=("use the reply" if full else f"peerhub result {row['prompt_id']} --full"))
    if full:
        fields["response"] = reply
    return fields


def _print_result(fields: dict[str, object]) -> None:
    def show(value: object) -> str:
        return "unknown" if value is None else str(value)

    print(f"prompt: {fields['prompt_id']}")
    print(f"status: {fields['status']}  verification: {fields['verification']}")
    if "hand_back" in fields:
        print(f"hand-back: {fields['hand_back']}")
        usage = fields["usage"]
        assert isinstance(usage, dict)
        print(f"usage this turn: input {show(usage['input_tokens'])}, output {show(usage['output_tokens'])}, "
              f"cache {show(usage['cache_read_tokens'])}")
    else:
        print(f"recovery locator: {fields['locator']}")
    print(f"next: {fields['next_action']}")
    if "response" in fields:
        print(fields["response"] if isinstance(fields["response"], str) else json.dumps(fields["response"]))


def run_result(args: argparse.Namespace) -> int:
    """Resolve one returned ID under the caller and generation checks used by show ask."""
    db = Path(args.db).resolve()
    source = getattr(args, "db_source", None)
    if report_missing_store(db, json_output=args.json, selected=source in ("explicit", "env"), source=source):
        return 5

    from peerhub.extensions.ask import open_ask_snapshot
    from peerhub.extensions.caller import caller_facts, caller_relation, detect_caller
    from peerhub.extensions.delivery_reads import running_workspace_generation

    reader = detect_caller()
    lineage = running_workspace_generation(db)
    with storage_errors(), closing(open_ask_snapshot(db)) as conn:
        conn.execute("BEGIN")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
        row = _result_row(conn, args.record_id, lineage) if lineage else None
    if running_workspace_generation(db) != lineage:
        return _unavailable("scope_changed")
    if row is None or caller_relation(reader, caller_facts(row["caller_detail"]) or {})[0] != MINE:
        return _unavailable("unknown_id")
    fields = _result_fields(row, args.full)
    if args.json:
        print(json.dumps(fields))
    else:
        _print_result(fields)
    return 0 if fields["verification"] == "verified" else 3
