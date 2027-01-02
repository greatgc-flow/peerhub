"""Read retained ask evidence in the selected caller and workspace scope."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING, cast

from peerhub._reply_completeness import (
    REPLY_ISSUE_MESSAGES,
    REPLY_TEXT_NOT_FOUND,
    REPLY_TEXT_UNAVAILABLE,
    REPLY_TEXT_WITHHELD,
    linked_reply_proof_sql,
    reply_diagnosis,
    unresolved_lifecycle_evidence_sql,
)
from peerhub.cli.ask_hold import worker_exit_advice
from peerhub.cli.recovery import UNKNOWN_ID_CALLER_NOTE
from peerhub.cli.store_select import report_missing_store
from peerhub.cli.support import error_line
from peerhub.core.load_limits import MINE
from peerhub.core.models import json_digest
from peerhub.core.scalars import finite_number
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.store import storage_errors
from peerhub.core.text import clean_text, one_line_cause, strip_terminal_controls

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers
    from peerhub.cli.run_scope import ResultRun


def register_show_parser(subparsers: Subparsers) -> None:
    show = subparsers.add_parser("show", help="Show retained job evidence")
    subjects = show.add_subparsers(dest="show_subject", required=True, metavar="{ask}")
    ask = subjects.add_parser(
        "ask", help="Show the verified response to an ask prompt",
        description="A verified reply returns exit 0. An eligible held prompt returns exit 3.",
    )
    ask.add_argument("record_id", metavar="PROMPT_ID")
    ask.add_argument("--full", action="store_true", required=True, help="Return the full verified response")


def register_result_parser(subparsers: Subparsers) -> None:
    result = subparsers.add_parser(
        "result", help="Read a verified ask result",
        description="Read a verified ask result. By default, a verified result shows its locator, prompt ID, "
                    "usage and a short preview of the first nonblank reply line. Held asks looked up by prompt ID "
                    "or STREAM@POSITION show delivery certainty and any recorded failure. To look up your prompt "
                    "IDs after a restart, keep one "
                    "PEERHUB_OWNER value unique to you as a lead.",
    )
    result.add_argument("record_id", metavar="ID", help="Prompt ID, reply ID, STREAM@POSITION or run ID")
    result.add_argument("--full", action="store_true", help="Include the full verified reply")


@dataclass(frozen=True)
class _RunHold:
    run_id: str
    stream: str
    state: str


@dataclass(frozen=True)
class _DeliveryFailure:
    certainty: str = "unknown"
    reason: str | None = None
    error: str | None = None
    next_action: str | None = None

    def print_text(self) -> None:
        print(f"Delivery certainty: {self.certainty.replace('_', ' ')}.")
        print(f"Reason: {self.reason}" if self.reason else "No reason recorded.")
        print(f"Error: {self.error}" if self.error else "No error text recorded.")
        if self.next_action:
            print(self.next_action)


@dataclass(frozen=True)
class _Target:
    prompt_id: str
    reply_id: str | None = None
    delivery_id: str | None = None
    run_hold: _RunHold | None = None


_BRIDGE_RECEIPT = re.compile(r"bridge:([1-9][0-9]{0,18})")
_SQLITE_MAX_INTEGER = (1 << 63) - 1
_PROMPT_GENERATION = (
    "json_extract(CASE WHEN json_valid(p.metadata_json) THEN p.metadata_json END,'$.workspace_generation')=?"
)
RunLookup = Callable[[str], "ResultRun | None"]


def _run_target(
    conn: sqlite3.Connection, run_id: str, generation: str, lookup: RunLookup,
) -> _Target | _RunHold | None:
    from peerhub.extensions.bridge_ledger import delivery_request_key, invocation_turn
    from peerhub.extensions.run_launcher import request_key

    result = lookup(run_id)
    if result is None:
        return None
    run = result.status
    hold = _RunHold(run_id, run.stream, run.state)
    receipt = (_BRIDGE_RECEIPT.fullmatch(run.receipt_ref)
               if run.state in ("completed", "held") and isinstance(run.receipt_ref, str) else None)
    invocation_id = run.invocation_id
    if (receipt is None or int(receipt[1]) > _SQLITE_MAX_INTEGER
            or type(invocation_id) is not int or not 0 < invocation_id <= _SQLITE_MAX_INTEGER):
        return hold
    turn = invocation_turn(conn, invocation_id)
    if (turn is None or turn.seq != int(receipt[1])
            or delivery_request_key(conn, turn.delivery_id) != request_key(run_id)):
        return hold
    row = conn.execute(
        "SELECT d.peer_id, p.targets_json, p.body_json FROM bridge_invocations i "
        "JOIN bridge_deliveries d ON d.delivery_id=i.delivery_id AND d.stream_id=i.stream_id AND d.peer_id=i.peer_id "
        "JOIN records p ON p.record_id=d.record_id AND p.stream_id=d.stream_id "
        "WHERE i.rowid=? AND d.delivery_id=? AND d.seq=? AND d.stream_id=? AND p.kind='prompt' AND "
        + _PROMPT_GENERATION,
        (invocation_id, turn.delivery_id, turn.seq, run.stream, generation),
    ).fetchone()
    if row is None or not _matches_run_intent(result, row):
        return hold
    return _Target(turn.record_id, delivery_id=turn.delivery_id, run_hold=hold)


def _matches_run_intent(run: ResultRun, prompt: sqlite3.Row) -> bool:
    from peerhub.extensions.run_launcher import ask_intent
    from peerhub.extensions.run_worker import ask_digest

    if not isinstance(run.ask_json, str):
        return False
    try:
        intent = ask_intent(run.ask_json)
        if intent is None or (run.ask_digest is not None and ask_digest(run.ask_json) != run.ask_digest):
            return False
        peer, text = intent["peer"], intent["prompt"]
        normalized = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        return (peer == prompt["peer_id"] and json.loads(prompt["targets_json"]) == [peer]
                and json.loads(prompt["body_json"]) in (text, normalized))
    except (TypeError, ValueError, RecursionError):
        return False


def _result_target(
    conn: sqlite3.Connection, identifier: str, generation: str, lookup: RunLookup,
) -> _Target | _RunHold | None:
    projection = "SELECT record_id, kind, reply_to FROM records WHERE "
    row = conn.execute(projection + "record_id=?", (identifier,)).fetchone()
    if row is None:
        stream, _, position = identifier.rpartition("@")
        if stream and 0 < len(position) <= 19 and position.isascii() and position.isdecimal():
            seq = int(position)
            if 0 < seq <= _SQLITE_MAX_INTEGER:
                row = conn.execute(projection + "stream_id=? AND position=?", (stream, seq)).fetchone()
            if row is None:
                return None
    if row is None:
        return _run_target(conn, identifier, generation, lookup)
    if row["kind"] == "prompt":
        return _Target(row["record_id"])
    if row["kind"] == "response" and row["reply_to"]:
        return _Target(row["reply_to"], row["record_id"])
    return None


_TERMINAL_JSON = "CASE WHEN json_valid(d.result_json) THEN d.result_json END"
_ISSUE_CODES_SQL = ", ".join(f"'{code}'" for code in REPLY_ISSUE_MESSAGES)
# Match Python's str.strip() when testing for text inside SQLite.
_SQL_WHITESPACE = ("char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,"
                   "8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)")


def _reply_diagnosis_fields(*, include_finding: bool) -> str:
    j = _TERMINAL_JSON
    false_proof = f"json_type({j},'$.reply_complete')='false'"
    finding = ""
    if include_finding:
        # Match the committed JSON member semantics even if a damaged row has duplicates.
        false_proof += (
            f" AND NOT EXISTS(SELECT 1 FROM json_each({j}) WHERE key IN "
            "('reply_complete','reply_issue','unknown_event_types','empty_response','response') GROUP BY key HAVING count(*)>1)"
        )
        finding = (
            f"CASE WHEN {false_proof} THEN CASE "
            f"WHEN json_type({j},'$.empty_response')='true' THEN 'absent' "
            f"WHEN json_type({j},'$.empty_response') IS NULL AND json_type({j},'$.response')='text' "
            f"AND trim(json_extract({j},'$.response'),{_SQL_WHITESPACE})<>'' THEN 'found' END END AS reply_text, "
        )
    return (
        f"CASE WHEN {false_proof} AND json_extract({j},'$.reply_issue') IN ({_ISSUE_CODES_SQL}) "
        f"THEN json_extract({j},'$.reply_issue') END AS reply_issue, "
        f"({false_proof} AND json_type({j},'$.reply_issue') IS NULL "
        f"AND json_type({j},'$.unknown_event_types')='array' "
        f"AND EXISTS(SELECT 1 FROM json_each({j},'$.unknown_event_types') WHERE type='text' AND value<>'')) "
        "AS legacy_unknown_events, "
        + finding
    )


def _eligible_held_prompt_sql() -> str:
    j = _TERMINAL_JSON
    return (
        f"AND d.certainty='TERMINAL' AND json_type({j},'$.reply_complete')='false' "
        f"AND COALESCE(json_type({j},'$.reply_completeness_version'),'integer')='integer' "
        f"AND COALESCE(json_type({j},'$.error'),'null')='null' "
        f"AND COALESCE(json_type({j},'$.partial_response'),'null')='null' "
        f"AND COALESCE(json_extract({j},'$.reason'),'reply_incomplete')='reply_incomplete' "
        f"AND COALESCE(json_extract({j},'$.status'),'completed') IN ('completed','COMPLETED') "
        f"AND COALESCE(json_type({j},'$.processed_status'),'null')='null' "
        f"AND COALESCE(json_type({j},'$.termination_confirmed'),'null') IN ('null','true') "
        f"AND (COALESCE(json_type({j},'$.timeout_event'),'null')='null' "
        f"OR json_type({j},'$.timeout_event.termination_confirmed')='true') "
        f"AND NOT {unresolved_lifecycle_evidence_sql('d.delivery_id')} "
        f"AND NOT EXISTS(SELECT 1 FROM json_each({j}) WHERE key IN "
        "('reply_complete','reply_completeness_version','reason','status','processed_status','error',"
        "'partial_response','termination_confirmed','timeout_event','reply_issue','unknown_event_types',"
        "'empty_response','response') "
        "GROUP BY key HAVING count(*)>1) "
    )


def _verified_response(
    conn: sqlite3.Connection, record_id: str, generation: str, *, aliases: bool, held_prompt: bool = False,
    lookup: RunLookup | None = None,
) -> tuple[sqlite3.Row | None, _RunHold | None]:
    from peerhub.extensions.delivery_reads import invocation_caller_field, invocation_marker_join, invocation_process_fields

    if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                    "AND name IN ('records','bridge_deliveries','bridge_evidence')").fetchone()[0] != 3:
        return None, None
    target = _result_target(conn, record_id, generation, lookup or (lambda _: None)) if aliases else _Target(record_id)
    if not isinstance(target, _Target):
        return None, target
    proof = linked_reply_proof_sql("d", "r")
    verified = f"(d.acked=1 AND {proof}='complete')"
    projection = (
        ("SELECT 0 AS verified, " + _reply_diagnosis_fields(include_finding=False)
         + invocation_caller_field("d.delivery_id") + " ")
        if held_prompt else (
            "SELECT r.record_id, "
            + (f"CASE WHEN {verified} THEN r.body_json END AS body_json" if aliases else "r.body_json")
            + ", r.stream_id, r.position, p.record_id AS prompt_id, d.delivery_id, "
            "p.stream_id AS prompt_stream, p.position AS prompt_position, "
            f"{verified} AS verified, "
            + (_reply_diagnosis_fields(include_finding=True) if aliases else "")
            + ("m.seq AS invocation_marker, " if aliases else "")
            + invocation_process_fields("d.delivery_id")
        )
    )
    eligibility = _eligible_held_prompt_sql() if held_prompt else "" if aliases else f"AND d.acked=1 AND {proof}='complete' "
    delivery_join = (
        # Restrict the candidate before checking held eligibility or caller ownership.
        # Unary + keeps the stream check while making it ineligible for index selection.
        "d.delivery_id=(SELECT latest.delivery_id FROM bridge_deliveries latest "
        "WHERE latest.record_id=p.record_id AND +latest.stream_id=p.stream_id "
        "ORDER BY latest.seq DESC, latest.delivery_id DESC LIMIT 1) "
        if held_prompt else "d.record_id=p.record_id AND d.stream_id=p.stream_id "
    )
    row = conn.execute(
        projection
        + "FROM records p JOIN bridge_deliveries d ON " + delivery_join
        + ("LEFT " if aliases or held_prompt else "") + "JOIN records r ON r.record_id=d.response_record_id "
        + invocation_marker_join("d.delivery_id")
        + "WHERE p.record_id=? AND p.kind='prompt' AND (? IS NULL OR r.record_id=?) AND (? IS NULL OR d.delivery_id=?) "
        "AND " + _PROMPT_GENERATION + " "
        + eligibility
        + "ORDER BY d.seq DESC, d.delivery_id DESC LIMIT 1",
        (target.prompt_id, target.reply_id, target.reply_id, target.delivery_id, target.delivery_id, generation),
    ).fetchone()
    # Only the prompt side of an unverified exchange is held; a claimed reply ID stays unknown.
    if row is not None and not row["verified"] and not ((aliases or held_prompt) and target.reply_id is None):
        row = None
    return row, target.run_hold


def _unavailable(reason: str, aliases: bool, json_output: bool, record_id: str) -> int:
    if json_output or not aliases:  # `show ask` always answers in JSON; `result` text mode leaves stdout empty
        print(json.dumps({"reason": reason, "records_returned": 0}))
    missing = "no prompt, reply, STREAM@POSITION or run matches this ID" if aliases else "no ask matches this prompt ID"
    if not aliases or re.fullmatch(r"rec-[0-9a-f]{12}", record_id) or "@" in record_id:
        missing = f"{missing}. {UNKNOWN_ID_CALLER_NOTE}"
    error_line(reason, "workspace generation changed during the read" if reason == "scope_changed" else missing)
    return 1


def _workspace_comparison(conn: sqlite3.Connection, delivery: str, generation: str) -> dict[str, Any] | None:
    from peerhub.extensions.diag_running import WORKSPACE_SCOPE, evidence_detail, workspace_invocation
    from peerhub.extensions.workspace_changes import COMPARISON_UNKNOWN, EVIDENCE_PATH_CHARS, EVIDENCE_PATHS

    invocation = workspace_invocation(conn, delivery, generation)
    if invocation is None:
        return None
    scope, _, stream, peer, seq = invocation
    unknown = {"status": "unknown", "reason": COMPARISON_UNKNOWN, "changed_count": None}
    row = conn.execute(
        "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND stream_id=? AND peer_id=? AND seq>? "
        "AND kind='workspace_comparison_v1' "
        "AND json_extract(CASE WHEN json_valid(detail) THEN detail END,'$.invocation_no')=? ORDER BY seq LIMIT 1",
        (delivery, stream, peer, seq, scope["invocation_no"]),
    ).fetchone()
    if row is None:
        return unknown
    detail = evidence_detail(row[0])
    digest = detail.pop("digest", None)
    try:
        if digest != json_digest(detail, strict=False) or any(detail.get(key) != scope[key] for key in WORKSPACE_SCOPE):
            return unknown
    except (ValueError, RecursionError):
        return unknown
    before = finite_number(detail.get("before_at_s"), overflow_is_missing=True)
    after = finite_number(detail.get("after_at_s"), overflow_is_missing=True)
    complete, count, lower = (detail.get(key) for key in ("comparison_complete", "changed_count", "changed_count_lower_bound"))
    paths, omitted = detail.get("paths"), detail.get("paths_omitted")
    count_valid = type(count) is int and count == lower if complete is True else count is None
    if (before is None or after is None or before > after or type(complete) is not bool
            or type(lower) is not int or lower < 0 or not count_valid
            or not isinstance(paths, list) or type(omitted) is not int or omitted < 0 or len(cast("list[object]", paths)) + omitted != lower):
        return unknown
    shown = [clean_text(path)[:EVIDENCE_PATH_CHARS] for path in cast("list[object]", paths)[:EVIDENCE_PATHS] if isinstance(path, str)]
    return {"status": "complete" if complete else "partial", "comparison_complete": complete, "changed_count": count,
            "changed_count_lower_bound": lower, "paths": shown, "paths_omitted": lower - len(shown),
            "before_at_s": before, "after_at_s": after}


def _print_workspace_comparison(comparison: dict[str, Any] | None) -> None:
    if comparison is None:
        return
    if comparison["status"] == "unknown":
        print("Workspace comparison unknown (interrupted or unproven). Inspect the workspace.")
        return
    count = (str(comparison["changed_count"]) if comparison["comparison_complete"]
             else f"at least {comparison['changed_count_lower_bound']}")
    omitted = comparison["paths_omitted"]
    suffix = f" ({omitted} path{'s' if omitted != 1 else ''} omitted)" if omitted else ""
    noun = "path" if count == "1" else "paths"
    print(f"Workspace comparison found {count} changed {noun}{suffix}. Inspect the workspace.")


def _ask_certainty(conn: sqlite3.Connection, stream: str, prompt: str) -> str:
    from peerhub.extensions.bridge_control import MAY_HAVE_STARTED, NOT_STARTED, STARTED, TERMINAL
    from peerhub.extensions.bridge_ledger import BridgeLedger
    from peerhub.extensions.delivery_reads import invocation_marker_join

    tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' "
                          "AND name IN ('bridge_invocations','bridge_invocation_resolutions')").fetchone()[0]
    attempts = conn.execute("SELECT d.delivery_id, d.certainty, m.seq FROM bridge_deliveries d "
                            + invocation_marker_join("d.delivery_id")
                            + "WHERE d.stream_id=? AND d.record_id=?", (stream, prompt))
    certainty = NOT_STARTED
    for delivery, stored, marker in attempts:
        if stored in (STARTED, TERMINAL):
            return STARTED
        if stored != NOT_STARTED or (
            BridgeLedger.open_invocation(conn, delivery) is not None if tables == 2 else marker is not None
        ):
            certainty = MAY_HAVE_STARTED
    return certainty


def _delivery_failure(conn: sqlite3.Connection, row: sqlite3.Row, db: Path) -> _DeliveryFailure:
    from peerhub.cli.recovery_render import get_guidance, render_guidance_hint
    from peerhub.extensions.ask import read_delivery_failure
    from peerhub.extensions.bridge_control import NOT_STARTED, STARTED
    from peerhub.extensions.recovery_classification import select_guidance_code

    # Other attempts can only make certainty more conservative. Read cause text only
    # from the selected caller's delivery, bounded by its latest invocation marker.
    stored = _ask_certainty(conn, row["prompt_stream"], row["prompt_id"])
    certainty = {NOT_STARTED: "not_started", STARTED: "started"}.get(stored, "unknown")
    reason, error, provider_limit = read_delivery_failure(conn, row["delivery_id"], row["invocation_marker"])
    if reason in ("cancelled_before_invoke", "request_superseded"):
        return _DeliveryFailure(certainty, reason)
    advice = worker_exit_advice(reason, provider_limit)
    if advice:
        return _DeliveryFailure(certainty, reason, error, " ".join(advice))
    action = None
    if reason or error:
        code = select_guidance_code(status="failed_not_started" if stored == NOT_STARTED else None,
                                    certainty=stored, reason=reason, detail_error=error)
        if code != "ask_unexpected_failure" and (entry := get_guidance(code, db_path=db, stream_id=row["prompt_stream"])):
            action = strip_terminal_controls(render_guidance_hint(entry))
        if provider_limit:
            action = f"Check provider quota before new work. {action or ''}".rstrip()
    return _DeliveryFailure(certainty, reason, error, action)


def _read_verified(
    args: argparse.Namespace, *, aliases: bool,
) -> tuple[int, sqlite3.Row | _RunHold | None, dict[str, Any] | None, dict[str, Any] | None, _DeliveryFailure | None]:
    db = Path(args.db).resolve()
    source = getattr(args, "db_source", None)

    def missing_store() -> bool:
        return report_missing_store(db, json_output=getattr(args, "json", False),
                                    selected=source in ("explicit", "env"), source=source)

    if missing_store():
        return 5, None, None, None, None

    from peerhub.cli.run_scope import lookup_result_run, run_scope
    from peerhub.extensions.ask import open_ask_snapshot
    from peerhub.extensions.caller import caller_facts, caller_relation, detect_caller
    from peerhub.extensions.delivery_reads import running_workspace_generation

    reader = detect_caller()
    lineage = running_workspace_generation(db)
    scope = run_scope(reader, lineage) if aliases else None
    meter = None
    comparison = None
    failure = None
    with storage_errors():
        try:
            conn = open_ask_snapshot(db)
        except sqlite3.OperationalError:
            if missing_store():
                return 5, None, None, None, None
            raise
        with closing(conn):
            conn.execute("BEGIN")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SUPPORTED_SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
            row, hold = _verified_response(
                conn, args.record_id, lineage, aliases=aliases,
                lookup=lambda run_id: lookup_result_run(db, scope, run_id),
            ) if lineage else (None, None)
            if row is None and not aliases and lineage:
                row, _ = _verified_response(conn, args.record_id, lineage, aliases=False, held_prompt=True)
            if row is not None and caller_relation(reader, caller_facts(row["caller_detail"]) or {})[0] != MINE:
                row = None
            if aliases and hold is None and row is not None and not row["verified"]:
                failure = _delivery_failure(conn, row, db)
            if aliases and row is not None and row["verified"]:
                from peerhub.extensions.ask_budgets import read_phase_usage

                meter = read_phase_usage(conn, row["delivery_id"])
            if aliases and row is not None and lineage is not None:
                comparison = _workspace_comparison(conn, row["delivery_id"], lineage)
    if running_workspace_generation(db) != lineage:
        return _unavailable("scope_changed", aliases, aliases and args.json, args.record_id), None, None, None, None
    if row is None and hold is None:
        return _unavailable("unknown_id", aliases, aliases and args.json, args.record_id), None, None, None, None
    return 0, row if row is not None else hold, meter, comparison, failure


def run_show(args: argparse.Namespace) -> int:
    code, row, _, _, _ = _read_verified(args, aliases=False)
    if row is None or isinstance(row, _RunHold):
        return code
    if not row["verified"]:
        issue, _ = reply_diagnosis(row["reply_issue"], legacy_unknown_events=bool(row["legacy_unknown_events"]))
        print(json.dumps({"requested_record_id": args.record_id, "status": "held", "reason": "reply_incomplete",
                          "reply_issue": issue, "response": None}))
        return 3
    print(json.dumps({"requested_record_id": args.record_id, "response_record_id": row["record_id"],
                      "response": json.loads(row["body_json"]), "stream": row["stream_id"],
                      "response_position": row["position"]}))
    return 0


def _usage_text(meter: dict[str, Any] | None) -> str:
    counts: dict[str, Any] = (meter or {}).get("meter") or {}
    return " ".join(f"{label}={'unknown' if counts.get(key) is None else counts[key]}" for label, key in (
        ("input", "input_tokens"), ("cached", "cached_input_tokens"), ("output", "output_tokens")))


def _print_run_hold(args: argparse.Namespace, hold: _RunHold) -> int:
    if args.json:
        print(json.dumps({"run_id": hold.run_id, "stream": hold.stream, "locator": hold.run_id, "status": "held",
                          "state": hold.state, "verification": "unverified"}))
    else:
        print(f"held {hold.state} {one_line_cause(hold.run_id)} stream {one_line_cause(hold.stream)}")
    return 3


def read_result(
    args: argparse.Namespace,
) -> tuple[int, sqlite3.Row | None, dict[str, Any] | None, dict[str, Any]]:
    """The delivered reply with complete proof that `result ID` prints, its usage and evidence. Without one the row is
    None: the answer (unknown or held) is printed and the exit code is not 0."""
    code, row, meter, comparison, failure = _read_verified(args, aliases=True)
    if row is None or isinstance(row, _RunHold):
        return code if row is None else _print_run_hold(args, row), None, None, {}
    evidence = {"workspace_comparison": comparison} if comparison is not None else {}
    if not row["verified"]:
        locator = f"{row['prompt_stream']}@{row['prompt_position']}"
        finding = {"absent": REPLY_TEXT_NOT_FOUND, "found": REPLY_TEXT_WITHHELD}.get(row["reply_text"], REPLY_TEXT_UNAVAILABLE)
        issue, message = reply_diagnosis(row["reply_issue"], legacy_unknown_events=bool(row["legacy_unknown_events"]),
                                         finding=finding)
        if args.json:
            print(json.dumps({"prompt_id": row["prompt_id"], "locator": locator, "status": "held",
                              "verification": "unverified", "reply_issue": issue, **evidence,
                              **(asdict(failure) if failure else {})}))
        else:
            print(f"held unverified {one_line_cause(locator)}")
            print(message)
            if failure:
                failure.print_text()
            _print_workspace_comparison(comparison)
        return 3, None, None, {}
    return 0, row, meter, evidence


def run_result(args: argparse.Namespace) -> int:
    code, row, meter, evidence = read_result(args)
    if row is None:
        return code
    response: object = json.loads(row["body_json"])
    text = response if isinstance(response, str) else json.dumps(response)
    first_line = next((line for line in strip_terminal_controls(text).splitlines() if line.strip()), "")
    hand_back = one_line_cause(first_line)
    locator = f"{row['stream_id']}@{row['position']}"
    if args.json:
        payload = {"prompt_id": row["prompt_id"], "response_record_id": row["record_id"], "locator": locator,
                   "status": "verified", "hand_back": hand_back, "usage": meter, **evidence}
        if args.full:
            payload["response"] = response
        print(json.dumps(payload))
    else:
        print(f"verified {one_line_cause(locator)} prompt {one_line_cause(row['prompt_id'])} {_usage_text(meter)}")
        print(strip_terminal_controls(text).replace("\r\n", "\n").replace("\r", "\n") if args.full else hand_back)
        _print_workspace_comparison(evidence.get("workspace_comparison"))
    return 0
