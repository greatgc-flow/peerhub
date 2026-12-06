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
