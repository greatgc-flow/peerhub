"""Provider asks and corrections to stored ask outcomes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub._reply_completeness import REPLY_TEXT_UNAVAILABLE, stored_reply_diagnosis
from peerhub._model_config import (ASK_ADMISSION_SECONDS, ASK_USAGE_PHASES, UNSET, WRITABLE_EFFORT_TOTAL_SECONDS, batch_timeout_scope, decode_batch_timeouts,
                                   format_timeout_event, format_timeout_policy, packaged_total_seconds, positive_seconds)
from peerhub.cli.arguments import WORKSPACE_OPTIONS, ArgumentParser
from peerhub.cli.ask_capture_hint import incomplete_hint
from peerhub.cli.ask_hold import render_hold_receipt, worker_exit_advice
from peerhub.cli.output import emit
from peerhub.cli.support import error_line
from peerhub.cli.terminal_marker import emit_terminal_marker
from peerhub.core import load_limits
from peerhub.core.peer_kinds import BUILTIN_PEER_CHOICES, BUILTIN_PEER_LABELS, TASK_CLASSES

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers
    from peerhub.extensions.bridge_claims import ClaimToken


ASK_QUERY_FILE_OPTIONS = ("--query-file", "--prompt-file", "--brief-file", "--delta-file")


def parse_timeout_seconds(value: str) -> float:
    try:
        return positive_seconds(float(value), "timeout")
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected finite positive seconds") from exc


def parse_silence_seconds(value: str) -> float | None:
    return None if value == "off" else parse_timeout_seconds(value)


def register_ask_parser(subparsers: Subparsers) -> None:
    ask_parser = subparsers.add_parser("ask", help="Deliver one prompt through the durable Session Bridge",
                                     description="Reuse the latest compatible retained session of this peer/stream; otherwise start fresh with bounded catch-up. Select --fresh or an exact --session HANDLE. Results include a session handle and mode.")
    ask_parser.add_argument("peer", help=f"Peer ID (built-ins: {', '.join(BUILTIN_PEER_LABELS)})")
    ask_parser.add_argument("prompt", nargs="?", help="Prompt text (exclusive with --query-file or --prompt-file)")
    ask_parser.add_argument(*ASK_QUERY_FILE_OPTIONS, action="append", metavar="PATH",
                            help="Repeatable UTF-8 prompt file, exclusive with prompt. Files are joined in order with one blank line.")
    ask_parser.add_argument("--role-file", metavar="PATH",
                            help="Prepend a UTF-8 role and the adapter's tools line to query files")
    ask_parser.add_argument("--stream", dest="stream_id", help="Conversation Stream (default: peer:<id>:chat; ca, oa and ga: peer:<id>:<request-id>, one ask per stream). Use a new stream ID for an independent vote or a new task")
    ask_parser.add_argument("--request-id", help="Reuse on retries; uncertain execution is never replayed automatically")
    ask_parser.add_argument("--fresh", action="store_true", help="Allocate a fresh session with bounded Stream catch-up. An independent vote or new task needs a new stream ID")
    ask_parser.add_argument("--session", metavar="HANDLE", help="Reuse this exact retained handle; incompatible sessions are rejected")
    ask_parser.add_argument("--downstream-of", metavar="OLD", help="Start a downstream stream from a stopped, blocked or tainted stream; requires --stream OLD~N, --fresh and a new --request-id")
    ask_parser.add_argument("--author-peer", dest="author", default="user", help="Peer ID recorded as the prompt author (auto-registered)")
    ask_parser.add_argument(*WORKSPACE_OPTIONS, help="Provider working directory; default: current directory")
    ask_parser.add_argument("--model", help="Model to run; overrides the profile model")
    ask_parser.add_argument("--effort", help="Provider-specific reasoning effort override (default: use the selected profile's effort if set)")
    ask_parser.add_argument("-p", "--profile", help="Explicit Runtime Target profile; model/effort override its defaults")
    ask_parser.add_argument("--web", action="store_true", help="Grant web tools to a read-only CLI peer (default %(default)s)")
    ask_parser.add_argument("--writable", action="store_true", help="Let the peer write files in the workspace (default: read-only)")
    ask_parser.add_argument("--exclusive-writable-root", metavar="DIR",
                            help="Windows, writable cx: DIR is the workspace and the only folder the peer can write; "
                                 "the user's Codex config and hooks do not apply (peerhub explain exclusive_root_refused)")
    ask_parser.add_argument("--capabilities", action="store_true",
                            help="With --json and no prompt: report what PEER supports, starting and writing nothing")
    ask_parser.add_argument("--add-dir", action="append", default=[], metavar="DIR",
                            help="Add an existing workspace directory (repeatable; cc, cx or ag). "
                                 "Under --writable, eligible roots enter the provider's writable scope "
                                 "(cc --permission-mode acceptEdits, ag --mode accept-edits, cx --add-dir or "
                                 "writable_roots on resume; Windows cx drops roots under PEERHUB_TEST_SCRATCH), "
                                 "subject to provider policy and filesystem permissions.")
    ask_parser.add_argument("--read-dir", dest="read_dirs", action="append", default=[], metavar="DIR",
                            help="Windows, writable cc 2.1.357+: give Claude Code two rules for a folder outside the "
                                 "workspace: its file tools may read there and may not edit, by its full path, not 8.3 "
                                 "aliases (repeatable). Other user or managed rules can block the reads, managed rules "
                                 "can switch both off, and scripts are not limited (peerhub explain read_dir_refused)")
    ask_parser.add_argument("--class", dest="task_class", choices=TASK_CLASSES, default=None,
                            help="Task class recorded with the ask, so profile stats compare like with like")
    ask_parser.add_argument("--usage-phase", choices=ASK_USAGE_PHASES,
                            help="Attribute usage to a readiness or work attempt in ask JSON")
    ask_parser.add_argument("--expect-paths", "--expect-glob", action="append", default=[], metavar="GLOB",
                            help="Post-write check with --writable: report changes outside the globs as scope_breach. Other files stay writable. Repeat or separate globs with commas.")
    ask_parser.add_argument("--host-check", metavar="ID",
                            help="Windows, writable cx with --expect-paths: after the turn, run this owner-approved entry of "
                                 "the user's host-checks.toml on the host at Low integrity and record the result as host_check "
                                 "(peerhub explain host_check)")
    ask_parser.add_argument("--host-check-arg", action="append", default=[], metavar="NAME=VALUE",
                            help="A value for a slot of the --host-check entry (repeatable)")
    ask_parser.add_argument("--host-check-retries", type=int, default=0, metavar="N",
                            help="Resume the cx session with a failed check's output and check again, up to N times "
                                 "(0 to 3, default %(default)s), within the ask's total limit and quota gate")
    ask_parser.add_argument("--allow-heavy", action="store_true",
                            help="Resume a session at or above its resumed-turn budget instead of refusing (recorded)")
    ask_parser.add_argument("--timeout-seconds", type=parse_timeout_seconds, default=UNSET,
                            help="Override the total from ask_timeouts config. Packaged seconds by class: "
                                 + ", ".join(f"{name} {packaged_total_seconds(name):g}" for name in TASK_CLASSES)
                                 + f". Writable effort profiles have a packaged minimum of {WRITABLE_EFFORT_TOTAL_SECONDS} seconds.")
    ask_parser.add_argument("--silence-timeout-seconds", type=parse_silence_seconds, default=UNSET,
                            help="Override the silence limit with positive seconds or off. "
                                 "Default follows ask_timeouts config (packaged: off).")
    ask_parser.add_argument("--max-output-bytes", type=int, default=1_000_000,
                            help="Stop collecting reply output after this many bytes (default %(default)s)")
    ask_parser.add_argument("--dry-run", action="store_true",
                            help="Print the resolved ask without contacting a provider or writing the store; "
                                 "read-only CLI asks still refuse with read_only_workspace_contains_store when checked "
                                 "workspace roots (-w or the current directory, --add-dir, ancestor .git entries) overlap store-owned paths")
    ask_parser.add_argument("--final-only", action="store_true",
                            help="Print only the final response, status, ask ID and session handle as compact JSON (execution only)")
    ask_parser.add_argument("--receipt-only", action="store_true",
                            help="Print bounded status and review evidence as compact JSON. "
                                 "Read a stored reply with peerhub result ID --full, using rows[0].response_record_id "
                                 "or, if absent, rows[0].evidence_ref (the prompt ID).")
    ask_parser.add_argument("--quiet", action="store_true", help="Print one ASK-RESULT line and the final reply (execution only)")
    ask_parser.add_argument("--verbose", action="store_true", help="Show the reply and detailed execution notices")
    ask_parser.add_argument("--response-out", metavar="FILE", help="Write the final reply as UTF-8 and suppress its text on stdout")
    ask_parser.add_argument("--probe-quota", action="store_true", help="Bypass the cached quota gate for an explicit probe")
    ask_parser.add_argument("--json", action="store_true")
    ask_parser.add_argument("--deliver-followups", action="store_true",
                            help="After a successful turn, send this caller's queued follow-ups for this stream as one "
                                 "more turn, with the same options and within the same total limit. Spends quota only "
                                 "when something is queued.")


def register_outcome_parser(subparsers: Subparsers) -> None:
    outcome = subparsers.add_parser("outcome", help="Append an outcome correction to a stored ask")
    outcome.add_argument("ask_id", help="Ask ID from the receipt or requested_record_id in ask JSON")
    outcome_meanings = {"accepted": "used the result", "rejected": "discarded the result as unusable",
                        "retried": "attempted the ask again"}
    outcome.add_argument("outcome", choices=list(outcome_meanings), metavar="{" + ",".join(outcome_meanings) + "}",
                         help="Record how you handled the ask. "
                              + ", ".join(f"{choice} ({meaning})" for choice, meaning in outcome_meanings.items())
                              + ". Leave sound unused replies unmarked.")


def validate_ask_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from peerhub.extensions.ask import validate_downstream_options
    from peerhub.extensions.bridge_sessions import normalize_session_selector
    from peerhub.extensions.runtime_contract import InvalidWebGrant

    InvalidWebGrant.check_mode(web=args.web, writable=args.writable)
    if args.stream_id is not None and not args.stream_id.strip():
        parser.error("argument --stream must not be blank")
    validate_downstream_options(args.downstream_of, args.stream_id, args.request_id, fresh=args.fresh, session=args.session)
    normalize_session_selector(fresh=args.fresh, session=args.session)
    if getattr(args, "capabilities", False):
        if not args.json or args.prompt is not None or args.query_file is not None:
            parser.error("ask --capabilities needs --json and takes no prompt")
        return
    if (root := getattr(args, "exclusive_writable_root", None)) is not None:
        from peerhub.extensions.adapters.exclusive_root import same_folder

        if args.workspace is None or same_folder(args.workspace, root):
            args.workspace = root  # #1301: before profiles, timeouts and replay metadata; another folder is refused
    if (args.prompt is None) == (args.query_file is None):
        opts = "--query-file or --prompt-file"
        hint = f'peerhub ask {args.peer} "prompt" (or --query-file PATH)'
        if args.prompt is not None and args.query_file and args.expect_paths:
            parser.error("ask received a positional prompt with a brief file; repeat --expect-paths for each path or use a comma-separated list")
        if isinstance(parser, ArgumentParser):
            parser.error(f"ask requires exactly one of prompt or {opts}", hint=hint)
        parser.error(f"ask requires exactly one of prompt or {opts}")
    if args.role_file is not None and not args.query_file:
        parser.error("ask --role-file requires query files")
    if getattr(args, "deliver_followups", False) and (args.json or args.final_only or args.receipt_only or args.quiet
                                                      or args.dry_run or args.host_check is not None):
        parser.error("ask --deliver-followups cannot be combined with --json, --final-only, --receipt-only, --quiet, "
                     "--dry-run or --host-check")
    if args.receipt_only and (args.dry_run or args.final_only or args.json or args.quiet or args.response_out):
        parser.error("ask --receipt-only requires execution and cannot be combined with other output options")
    if args.dry_run and (args.quiet or args.response_out):
        parser.error("ask --quiet and --response-out apply to execution")
    args.expect_paths = [glob.strip() for value in args.expect_paths for glob in value.split(",")]
    if "" in args.expect_paths:
        parser.error("ask --expect-paths requires nonempty globs")
    host_check = getattr(args, "host_check", None)
    if host_check is None and (getattr(args, "host_check_arg", None) or getattr(args, "host_check_retries", 0)):
        parser.error("ask --host-check-arg and --host-check-retries need --host-check")
    if host_check is not None and not 0 <= args.host_check_retries <= 3:
        parser.error("ask --host-check-retries takes 0 to 3")
    if host_check is not None and (not args.writable or not args.expect_paths):
        parser.error("ask --host-check needs --writable and --expect-paths")


def _record(value: object) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _records(value: object) -> list[Any]:
    return list(cast(list[Any], value)) if isinstance(value, list) else []


def _own_turn_ran(result: dict[str, Any]) -> bool:
    return bool(result.get("record_id") and result["record_id"] == result.get("requested_record_id")
                and result.get("certainty") != "NOT_STARTED"
                and result.get("status") not in ("not_executed", "blocked_uncertain"))


def _retry_host_check(args: argparse.Namespace, result: dict[str, Any], call: Callable[..., dict[str, Any]],
                      notice: Callable[[str], None]) -> dict[str, Any]:
    """#1213 T11: resume the same cx stream with a failed check's sanitized output, up to --host-check-retries times.
    Each retry shares the first ask's total limit, passes the quota gate again and is gated against the first launch
    HEAD. Return the last turn's result with all host-check attempts and workspace evidence."""
    from peerhub.extensions.adapters import host_check as host_checks

    first = _record(result.get("host_check"))
    if first is None:
        return result
    base, attempts = first.get("base"), _records(first.get("attempts"))
    policy = _record(result.get("timeout_policy"))
    total: object = policy.get("total_seconds") if policy is not None else None
    started = float(getattr(args, "ask_started_at", time.monotonic()))
    retried: list[dict[str, Any]] = []
    comparisons: list[dict[str, Any]] = []
    stop: str | None = None
    current = result
    for _ in range(int(args.host_check_retries)):
        check = _record(current.get("host_check"))
        if check is None or check.get("status") != "fail" or current.get("status") != "delivered":
            break
        remaining = (total - (time.monotonic() - started)) if isinstance(total, (int, float)) else None
        if remaining is None or remaining < 30:
            stop = "deadline"
            break
        notice(f"Host check {check.get('id')} failed; resuming the cx session ({len(retried) + 1}/{args.host_check_retries}).")
        try:
            following = call(host_checks.feedback(check), stream_id=current.get("stream_id"), timeout_s=remaining,
                             _host_check_base=base)
        except Exception as exc:  # the first result stays authoritative
            from peerhub.extensions.quota_refusal import QuotaBlockedError
            reason: object = getattr(exc, "reason", None)
            stop = "quota" if isinstance(exc, QuotaBlockedError) else str(reason) if reason else type(exc).__name__
            break
        retried.append({"request_id": current.get("request_id"), "status": check.get("status")})
        comparisons.append(_record(current.get("workspace_changes")) or {})
        current = following
        followed = _record(current.get("host_check"))
        if followed is not None:
            attempts += _records(followed.get("attempts"))
    final = dict(current)
    check = dict(_record(final.get("host_check")) or first)
    check["attempts"] = attempts
    if retried:
        check["retried_requests"] = retried
        if _own_turn_ran(final):
            comparisons.append(_record(final.get("workspace_changes")) or {})
        final["workspace_changes"] = _merge_workspace_comparisons(comparisons)
    if stop is not None:
        check["retry_skipped"] = stop
    final["host_check"] = check
    return final


def _merge_workspace_comparisons(comparisons: list[dict[str, Any]]) -> dict[str, Any]:
    from peerhub.extensions.workspace_changes import DisplayChangeEvidence

    observed = [evidence for evidence in comparisons if evidence.get("status") == "observed"]
    if not observed:
        return {"status": "unavailable", "partial": True, "comparison_complete": False,
                "summary": "changed: unknown (comparison unavailable)"}
    files = {item["path"]: item for evidence in observed for item in evidence["files"]}
    display_paths = {path: name for evidence in observed if isinstance(evidence, DisplayChangeEvidence)
                     for path, name in evidence.display_paths.items()}
    # A truncated turn's full count still bounds the union from below.
    count = max(len(files), *(evidence["count"] for evidence in observed))
    missing_comparison = len(observed) != len(comparisons)
    partial = missing_comparison or any(evidence["partial"] for evidence in observed)
    merged = dict(status="observed", count=None if partial and count == 0 else count,
                  files=[files[path] for path in sorted(files)],
                  head_changed=any(evidence["head_changed"] for evidence in observed),
                  partial=partial,
                  comparison_complete=(not missing_comparison
                                       and all(evidence.get("comparison_complete") is True for evidence in observed)))
    return DisplayChangeEvidence(merged, display_paths)


def report_ask_parse_error(exc: SystemExit) -> int:
    from peerhub.cli.recovery_render import make_guidance_payload
    argument = getattr(exc, "argument_error", "").split(":", 1)[0]
    guidance_code = "ask_selector_error" if argument in ("argument --session", "argument --fresh") else "invalid_arguments"
    print(json.dumps(dict(status="error", response=None, session=None,
                          error=dict(code="invalid_arguments", message="Invalid ask arguments."),
                          guidance=make_guidance_payload(guidance_code))))
    return INVALID_ARGUMENTS_EXIT


def report_ask_validation_error(exc: SystemExit) -> int:
    from peerhub.cli.recovery_render import make_guidance_payload
    message = getattr(exc, "argument_error", "") or "Invalid ask arguments."
    hint = getattr(exc, "argument_hint", None)
    guidance = make_guidance_payload("invalid_arguments")
    if isinstance(hint, str) and hint:
        guidance["summary"] = f"Next: {hint}."
    print(json.dumps(dict(status="error", response=None, session=None,
                          error=dict(code="invalid_arguments", message=message),
                          guidance=guidance), ensure_ascii=True))
    return 2


def report_ask_error(
    args: argparse.Namespace,
    code: str,
    message: str,
    session: dict[str, Any] | None,
    exception: BaseException | None,
    rc: int,
    *,
    action: str | None = None,
    provider_kind: str | None = None,
    own_code: bool = False,
) -> None:
    from peerhub.cli.recovery_render import make_guidance_payload, render_exception_guidance_hint
    from peerhub.extensions.recovery_classification import select_guidance_code
    # own_code: a refusal with no exception reports `code` itself, not the unexpected-failure guidance.
    guidance_code = "" if own_code else select_guidance_code(exception=exception)
    db_arg = getattr(args, "db", None)
    sid = getattr(args, "stream_id", None)
    downstream = getattr(exception, "downstream", None)
    if guidance_code == "ask_downstream_unavailable":
        sid = getattr(args, "downstream_of", None) or sid
    if sid is None and getattr(args, "peer", None):  # the stream this ask used, by the rule `ask` itself applies
        from peerhub.extensions.adapters.api import API_TARGETS
        from peerhub.extensions.ask import default_stream
        try:
            kind = provider_kind or resolve_peer_kind(db_arg, args.peer, offline=getattr(args, "dry_run", False))
            sid = default_stream(args.peer, getattr(args, "request_id", None), stateless=kind in API_TARGETS)
        except Exception:  # any failure the lookup itself does not handle: the error being reported wins, and no stream is named
            sid = None
    hint = action or render_exception_guidance_hint(guidance_code or code, exception)
    if downstream is not None:
        hint = downstream.get("inspect_command", hint)
    result: dict[str, Any] = {"status": "error", "response": None, "session": session, "stream_id": sid}
    facts = _outcome_facts(result, message, exception)
    if reason := facts.get("reason"):
        result["error"] = {"reason": reason}
    if isinstance(exception, sqlite3.DatabaseError):
        from peerhub.core.text import clean_text

        cause = exception.__cause__
        sqlite_error = cause if isinstance(cause, sqlite3.DatabaseError) else exception
        storage = {
            "sqlite_errorcode": getattr(sqlite_error, "sqlite_errorcode", None),
            "sqlite_errorname": getattr(sqlite_error, "sqlite_errorname", None),
            "store": db_arg if getattr(args, "db_source", None) is not None else None,
            "send_state": getattr(args, "ask_send_state", "not_sent"),
        }
        result.setdefault("error", {})["storage"] = storage
        message += " (" + ", ".join(f"{key}={clean_text(value) if value is not None else 'unknown'}"
                                    for key, value in storage.items()) + ")"
    _set_output_error(result, hint, code=code, message=message)
    if _summary(args) or _compact(args):
        if facts["class"] == "failed" and (_summary(args) or action is not None):
            facts["class"] = code
        _print_ask_result(args, result, facts, rc, hint,
                          prespawn_reason=_prespawn_reason(result, message, exception))
        if _compact(args):
            if isinstance(exception, sqlite3.DatabaseError):
                error_line(guidance_code or code, message, hint)
            mark_ask_terminal(args, rc, code)
            return
    if args.receipt_only:
        emit_receipt(args, {**result, "reason": code}, rc)
    elif args.final_only:
        _print_final_result(result)
    elif args.json:
        payload = {key: value for key, value in result.items() if key != "stream_id"}
        if downstream is not None:
            payload["downstream"] = downstream
        if guidance_code:
            guidance = make_guidance_payload(guidance_code, db_path=db_arg, stream_id=sid)
            payload["guidance"] = guidance
        payload.update(facts)
        payload["stderr"] = getattr(args, "ask_stderr", "")
        print(json.dumps(payload, ensure_ascii=True))
    error_line(guidance_code or code, message, hint)
    if not (args.json or args.final_only or args.receipt_only or _summary(args)):
        if session is not None:
            print(_session_trailer(session))
    mark_ask_terminal(args, rc, code)


def with_writable(argv: list[str]) -> list[str]:
    """Add --writable before a "--" separator (else at the end), so a dash-leading prompt stays a prompt (#359)."""
    if "--" in argv:
        cut = argv.index("--")
        return [*argv[:cut], "--writable", *argv[cut:]]
    return [*argv, "--writable"]


def resolve_peer_kind(db: str | None, peer: str, *, offline: bool = False, require_read: bool = False) -> str | None:
    """The provider kind of a peer by the rule `ask` uses: the adapter registered in `db` (read-only) decides, else
    the name of a builtin peer; None when it is not known. A store that cannot be read (missing, a directory, locked,
    corrupt or not a database) counts as no registration for display. Dispatch policy requires a successful read
    of existing registrations."""
    from peerhub.core.peer_kinds import peer_kind

    adapter_ref: str | None = None
    if db and Path(db).is_file():
        try:
            if offline:
                from peerhub.extensions.ask import open_ask_snapshot
                conn = open_ask_snapshot(Path(db).resolve())
            else:
                conn = sqlite3.connect(Path(os.path.abspath(db)).as_uri() + "?mode=ro", uri=True)
            try:
                if not require_read or conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='peers'").fetchone():
                    row = conn.execute("SELECT adapter_ref FROM peers WHERE peer_id = ?", (peer,)).fetchone()
                    adapter_ref = row[0] if row else None
            finally:
                conn.close()
        except sqlite3.DatabaseError:  # OperationalError (cannot open, locked) and a corrupt or foreign file
            if require_read:
                raise
    return peer_kind(adapter_ref, peer)


def resolve_dispatch_kind(db: str, peer: str, workspace: Path, *, offline: bool = False) -> str | None:
    from peerhub.extensions.adapters.profiles import dispatch_exclusions
    from peerhub.extensions.dispatch_policy import check_dispatch

    exclusions = dispatch_exclusions(workspace)
    kind = resolve_peer_kind(db, peer, offline=offline, require_read=bool(exclusions))
    check_dispatch(peer, kind, exclusions)
    return kind


def _provider_limit(detail_error: str | None) -> dict[str, Any] | None:
    """Limit evidence in a failed ask's error text; informational only, the ask stays uncertain (#186)."""
    from peerhub.extensions.adapters.common import classify_refusal_text, extract_reset_time
    limit = None
    for line in (detail_error or "").splitlines():
        r = classify_refusal_text(line.split(": ", 1)[1] if line.startswith(("ag exited", "cx exited", "cc exited")) else line)
        if r is not None and r["reason"] in ("quota_exhausted", "usage_limit"):
            if limit is None:
                limit = {"reason": r["reason"], "reset_time": r.get("reset_time")}
    if limit is not None:
        limit["reset_time"] = extract_reset_time(detail_error or "")
    return limit


def _compact(args: argparse.Namespace) -> bool:
    """--quiet or --response-out: one result line, with checkpoint and reply diagnostics on stderr."""
    return bool((args.quiet or args.response_out) and not (args.json or args.final_only))


def _summary(args: argparse.Namespace) -> bool:
    """The default caller output: one result line instead of the reply and success detail; errors, warnings and
    recovery advice still print as in --verbose."""
    return not (args.verbose or args.dry_run or args.json or args.final_only or args.receipt_only or args.quiet or args.response_out)


def mark_ask_terminal(args: argparse.Namespace, rc: int, reason: str | None) -> None:
    if os.environ.get("PEERHUB_TERMINAL_MARKER") != "1" or (
        args.json or args.final_only or args.receipt_only or args.dry_run
    ):
        return
    sys.stdout.flush()
    emit_terminal_marker(completed=rc == 0, reason=reason)


def report_compact_missing_store(args: argparse.Namespace) -> bool:
    """Print the result line for a missing store; True when that is the whole report (the default mode also
    prints the missing-store error)."""
    if not (_compact(args) or _summary(args)) or Path(args.db).is_file():
        return False
    _print_ask_result(args, {}, {"class": "store_missing"}, 5, "peerhub explain store-missing")
    return _compact(args)


def _outcome_facts(result: dict[str, Any], message: str | None,
                   exception: BaseException | None = None) -> dict[str, Any]:
    from peerhub.extensions.bridge_claims import ClaimHeldError
    from peerhub.extensions.quota_refusal import QuotaBlockedError, reset_in_seconds
    from peerhub.extensions.adapters.common import reset_match
    from peerhub.extensions.adapters.exclusive_root import ExclusiveRootRefusal
    from peerhub.extensions.adapters.read_dirs import ReadDirRefusal
    from peerhub.extensions.runtime_contract import InvalidWebGrant, ReadOnlyWorkspaceStoreError

    if isinstance(exception, (InvalidWebGrant, ReadOnlyWorkspaceStoreError)):
        return {"class": exception.code}
    if isinstance(exception, (ExclusiveRootRefusal, ReadDirRefusal)):
        return {"class": exception.code, "cause": exception.reason, "reason": exception.reason}
    if isinstance(exception, QuotaBlockedError):
        return {"class": "quota", "reset_in": exception.reset_in, "pool": exception.pool}
    if isinstance(exception, ClaimHeldError):
        return {"class": "claim_held", "held_by": exception.owner_id}
    if result.get("timeout_event"):
        return {"class": "timeout"}
    message = message or result.get("message") or result.get("refusal_reason")
    limit = result["provider_limit"] if "provider_limit" in result else _provider_limit(message)
    reason = result.get("reason")
    if limit or reason in ("quota_exhausted", "usage_limit"):
        reset = result.get("reset_time") or (limit or {}).get("reset_time")
        reset_text = "" if "provider_limit" in result and limit else message or ""
        match = reset_match(reset_text)
        reset_label = reset or (match.group(1) if match else None)
        seconds = reset_in_seconds(reset_text) or (reset_in_seconds(f"resets in {reset}") if reset else None)
        return {"class": "quota", "reset_in": reset_label if seconds else None,
                "resets_at": result.get("resets_at") or (reset_label if not seconds else None), "pool": result.get("quota_pool")}
    if "denied_partial" in (result.get("status"), result.get("processed_status")):
        return {"class": "denied_partial"}
    if "denied_empty" in (result.get("status"), result.get("processed_status")):
        return {"class": "tool_denied"}
    if "transport" in (message or "").lower() or "cannot determine agy stdin support" in (message or "").lower():
        return {"class": "transport"}
    if result.get("empty_response") or result.get("response") == "" or reason == "empty_response":
        return {"class": "empty_response"}
    return {"class": "ok" if result.get("status") in ("delivered", "recovered_terminal") else "failed"}


def _prespawn_reason(result: dict[str, Any], detail_error: str | None = None,
                     exception: BaseException | None = None) -> str | None:
    from peerhub.core.text import one_line_cause
    from peerhub.extensions.runtime_contract import PrespawnError, ReadOnlyWorkspaceStoreError

    if result.get("status") != "failed_not_started" and not isinstance(exception, (PrespawnError, ReadOnlyWorkspaceStoreError)):
        return None
    raw: object = detail_error
    if not raw and isinstance(result.get("detail"), dict):
        raw = cast("dict[str, object]", result["detail"]).get("error")
    if not raw and isinstance(result.get("error"), dict):
        raw = cast("dict[str, object]", result["error"]).get("message")
    if not isinstance(raw, str) or raw.startswith("Execution ended as "):
        return None
    return one_line_cause(raw) or None


def _bypass_text(result: dict[str, Any]) -> str | None:
    """The commands agy ran outside its sandbox (#1147), joined for one output line."""
    from peerhub.core.text import clean_text

    commands = result.get("ag_sandbox_bypass")
    if not isinstance(commands, list) or not commands:
        return None
    return "; ".join(clean_text(str(command)) for command in cast("list[object]", commands))


def _bypass_check_status(result: dict[str, Any]) -> str | None:
    check = result.get("ag_bypass_check")
    status = cast("dict[str, object]", check).get("status") if isinstance(check, dict) else None
    return status if isinstance(status, str) else None


def _bypass_notices(result: dict[str, Any]) -> list[str]:
    """Text-mode lines that keep the #1147 detection state visible: the bypassed commands and an unverified check."""
    from peerhub.core.text import clean_text

    lines: list[str] = []
    if bypass := _bypass_text(result):
        lines.append(f"ag sandbox bypass: {bypass}")
    check = result.get("ag_bypass_check")
    if _bypass_check_status(result) == "unverified":
        reason = cast("dict[str, object]", check).get("reason")
        lines.append("ag bypass check: unverified" + (f" ({clean_text(reason)})" if isinstance(reason, str) else ""))
    return lines


def _utc_now() -> str:
    """The `started_at` form. From `datetime`, not `ask_cmd.time`, which tests replace."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def quote_result_value(raw: object) -> str:
    """One value of an ASK-RESULT or FOLLOWUP-RESULT line."""
    from peerhub.core.text import clean_text

    cleaned = clean_text(raw)
    return cleaned if cleaned and all(c.isascii() and (c.isalnum() or c in "._:/-+?%~") for c in cleaned) else json.dumps(cleaned)


def result_safety_fields(result: dict[str, Any], expect_paths: list[str]) -> dict[str, Any]:
    """The facts of a turn the caller must act on, for the FOLLOWUP-RESULT line; None where there is nothing."""
    breach: dict[str, Any] = result.get("scope_breach") or {}
    count = breach.get("count")
    observed = expect_paths and breach.get("status") == "observed" and type(count) is int and count > 0
    return {"breach": count if observed else None,
            "denied": ",".join(result.get("denied_actions") or []) or None,
            "cc_local_settings": result.get("cc_local_settings"), "ag_command_denial": result.get("ag_command_denial"),
            "ag_sandbox_bypass": _bypass_text(result), "ag_bypass_check": _bypass_check_status(result)}


def _print_ask_result(args: argparse.Namespace, result: dict[str, Any], facts: dict[str, Any],
                      rc: int, hint: str | None = None, *, reply_chars: int = 0,
                      metrics: dict[str, Any] | None = None,
                      prespawn_reason: str | None = None) -> None:
    value = quote_result_value
    if prespawn_reason is None:
        prespawn_reason = _prespawn_reason(result)
    metrics = metrics or {}
    profile = metrics.get("profile") or getattr(args, "receipt_profile", args.profile) or "?"
    model = metrics.get("model") or args.model or "?"
    answering_model = result.get("answering_model")
    read_only = _record(result.get("read_only_check"))
    read_only_status = "unconfirmed" if read_only and read_only.get("status") == "unconfirmed" else None
    timing = getattr(args, "ask_started_at", None)
    elapsed_ms = round((time.monotonic() - timing) * 1000) if timing is not None else 0
    breach: dict[str, Any] = result.get("scope_breach") or {}
    if _summary(args):
        job = result.get("requested_record_id") or args.request_id or "-"
        stream = result.get("stream_id")
        position = result.get("response_position")
        failure = facts["class"]
        if failure == "failed":
            error: object = result.get("error")
            code: object = cast("dict[str, object]", error).get("code") if isinstance(error, dict) else None
            reason: object = result.get("reason")
            failure = str(reason or code or failure)
        detail = f"class={value(failure)}" + (f" cause={value(facts['cause'])}" if facts.get("cause") else "")
        if rc == 0 and stream:
            detail = f"reply={value(stream)}@{position}" if type(position) is int and position > 0 else f"stream={value(stream)}"
        if facts["class"] == "quota":
            detail += "".join(f" {key}={value(facts[key])}" for key in ("pool", "reset_in", "resets_at") if facts.get(key))
        count = breach.get("count")
        if args.expect_paths and breach.get("status") == "observed" and type(count) is int and count > 0:
            detail += f" breach={count}"
        status = failure if failure == "response_output_failed" else result.get("status") or "error"
        if (rules := result.get("cc_local_settings")) is not None:
            detail += f" cc_local_settings={value(rules)}"
        if (check := _record(result.get("host_check"))) is not None:
            detail += f" host_check={value(check.get('status'))}"
            if check.get("reason"):
                detail += f" host_check_reason={value(check.get('reason'))}"
        if (denial := result.get("ag_command_denial")) is not None:
            detail += f" ag_command_denial={value(denial)}"
        if bypass := _bypass_text(result):
            detail += f" ag_sandbox_bypass={value(bypass)}"
        if (check := _bypass_check_status(result)) is not None:
            detail += f" ag_bypass_check={value(check)}"
        if read_only_status:
            detail += f" read_only_check={read_only_status}"
        if issue := result.get("reply_issue"):
            detail += f" reply_issue={value(issue)}"
        if prespawn_reason is not None:
            detail += f" reason={value(prespawn_reason)}"
        if timing is not None:
            detail += f" profile={value(profile)} model={value(model)} ms={elapsed_ms}"
        if answering_model is not None:
            detail += f" answering_model={value(answering_model)}"
        print(f"ASK-RESULT id={value(job)} status={value(status)} {detail}")
        return

    changes: dict[str, Any] = result.get("workspace_changes") or {}
    changed_count = changes.get("count")
    uncertain = result.get("status") in ("uncertain", "blocked_uncertain") or result.get("processed_status") == "blocked_uncertain"
    state = "OK" if rc == 0 else "UNCERTAIN" if uncertain else "FAILED"
    fields: dict[str, object] = {"rc": rc, "class": facts.get("class"), "cause": facts.get("cause"), "reset_in": facts.get("reset_in"),
              "resets_at": facts.get("resets_at"), "pool": facts.get("pool"), "held_by": facts.get("held_by"),
              "state": state, "ask": result.get("requested_record_id"), "peer": args.peer,
              "profile": profile, "stream": result.get("stream_id"),
              "request": result.get("request_id") or args.request_id,
              "started_at": getattr(args, "ask_started_at_utc", None) or _utc_now(), "ms": elapsed_ms,
              "chars": reply_chars, "out": result.get("response_out"),
              "changed": "?" if changed_count is None else changed_count, "outside": breach.get("count"),
              "denied": ",".join(result.get("denied_actions") or []) or None,
              "denied_outside_roots": ",".join(result.get("denied_outside_roots") or []) or None,
              "scratch_unavailable": (scratch.get("reason") if (scratch := _record(result.get("test_scratch"))) is not None
                                      and scratch.get("status") == "unavailable" else None),
              "cc_local_settings": result.get("cc_local_settings"),
              "ag_command_denial": result.get("ag_command_denial"),
              "ag_sandbox_bypass": _bypass_text(result), "ag_bypass_check": _bypass_check_status(result),
              "read_only_check": read_only_status,
              "transport": "argv_fallback" if result.get("ag_transport_source") == "timeout_fallback" else None,
              "response_output_code": result.get("response_output_code"),
              "reply_issue": result.get("reply_issue"),
              "reason": prespawn_reason,
              "next": hint, "model": model, "answering_model": answering_model}
    print("ASK-RESULT " + " ".join(f"{key}={value(raw)}" for key, raw in fields.items() if raw is not None))


_REPLY_LOCK_SECONDS = 2.0  # no new replace attempt after this long


def _write_response(path: Path, data: bytes) -> None:
    """Publish the whole response at once, preserving an earlier file if writing fails."""
    pending: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".peerhub-reply-", delete=False) as file:
            pending = Path(file.name)
            file.write(data)
        deadline, delay = time.monotonic() + _REPLY_LOCK_SECONDS, 0.05
        while True:
            try:
                pending.replace(path)
                break
            except OSError as exc:
                # Windows: 5 access denied, 32 sharing violation; a scanner holding either file gives these briefly.
                left = deadline - time.monotonic()
                if getattr(exc, "winerror", None) not in (5, 32) or left <= 0:
                    raise
                time.sleep(min(delay, left))
                if time.monotonic() >= deadline:
                    raise
                delay = min(delay * 2, 0.5)
        pending = None
    finally:
        if pending is not None:
            with suppress(OSError):  # a file still held stays; report why the write failed, not this
                pending.unlink(missing_ok=True)


def _write_code(exc: OSError | UnicodeError) -> str:
    """A failed reply write as a short ASCII code: no system text and no path."""
    if not isinstance(exc, OSError):
        return "encoding_error"
    if winerror := getattr(exc, "winerror", None):
        return f"winerror_{winerror}"
    return f"errno_{exc.errno}" if exc.errno else "os_error"


def _session_trailer(session: dict[str, Any]) -> str:
    suffix = ""
    if session["mode"] == "fresh":
        fallback = " fallback" if session.get("prior_handle") and session["reason"] not in ("no_prior", "explicit_fresh") else ""
        suffix = f"{fallback} reason={session['reason']}"
    return f"session: {session['handle']} {session['mode']} gen{session['generation']}{suffix}"


def _print_final_result(result: dict[str, Any]) -> None:
    session: object = result.get("session")
    payload = {
        "response": result.get("response"),
        "status": result["status"],
        "requested_record_id": result.get("requested_record_id"),
        "session": cast("dict[str, Any]", session).get("handle") if isinstance(session, dict) else None,
    }
    payload.update({key: result[key] for key in ("reply_verification", "reply_omission", "response_output_cause",
                                                  "response_output_code", "reply_issue", "unknown_event_types",
                                                  "next_action") if key in result})
    if result.get("response_output_cause") in ("reply_incomplete", "reply_missing"):
        payload["response_output_error"] = result["response_output_error"]
    if error := result.get("error"):
        payload["error"] = error
        if reason := result.get("reason"):
            payload["reason"] = reason
    print(json.dumps(payload, separators=(",", ":"), ensure_ascii=True))


def _set_output_error(result: dict[str, Any], hint: str, *, code: str = "delivery_failed",
                      message: str | None = None) -> None:
    raw_error = result.get("error")
    error = _record(raw_error) or {}
    existing_message = raw_error if isinstance(raw_error, str) else error.get("message")
    result["error"] = {
        **error,
        "code": error.get("code") or code,
        "message": existing_message or message or f"Execution ended as {result['status']}.",
        "next": " ".join(hint.split()),
    }


ASK_RESOURCE_WAIT_SECONDS = ASK_ADMISSION_SECONDS
ASK_RESOURCE_POLL_SECONDS = load_limits.RESOURCE_POLL_SECONDS


def emit_receipt(args: argparse.Namespace, result: dict[str, Any], rc: int, workspace: str | None = None) -> int:
    from peerhub.cli.ask_receipts import emit_receipt as render

    return render(args, result, rc, workspace)


def _wait_for_ask_resources(
    acquire: Callable[[bool], ClaimToken | None],
    *,
    resource_reader: Callable[[], load_limits.ResourceSample] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    notice: Callable[[str], None] | None = None,
) -> ClaimToken:
    resource_reader = resource_reader or load_limits.read_resources
    if notice is None:
        notice = lambda message: print(message, file=sys.stderr, flush=True)
    deadline: float | None = None
    warned: set[str] = set()
    while True:
        facts = resource_reader().facts()
        warnings = load_limits.load_warnings(facts)
        low_ram = facts.get("ram_ok") is False
        new_warnings = [w for w in warnings if ("cpu" if w.startswith("CPU ") else "ram") not in warned]
        token = acquire(low_ram)
        if token is not None:
            if new_warnings:
                notice(f"Warning: {'; '.join(new_warnings)}. Starting ask.")
            return token
        now = monotonic()
        if deadline is None:
            deadline = now + ASK_RESOURCE_WAIT_SECONDS
        remaining = deadline - now
        if remaining <= 0:
            token = acquire(False)
            assert token is not None
            notice(f"Warning: {'; '.join(warnings)}. Starting ask.")
            return token
        if new_warnings:
            notice(f"Warning: {'; '.join(new_warnings)}; waiting up to {ASK_RESOURCE_WAIT_SECONDS:g}s for active asks.")
            warned.update("cpu" if w.startswith("CPU ") else "ram" for w in new_warnings)
        sleep(min(ASK_RESOURCE_POLL_SECONDS, remaining))


def _pre_dispatch_warning(args: argparse.Namespace, message: str) -> None:
    args.ask_stderr = "\n".join(filter(None, (getattr(args, "ask_stderr", ""), message)))
    if args.final_only or not (args.quiet or args.response_out):  # final-only output has no stderr field
        print(message, file=sys.stderr, flush=True)


def read_ask_prompt(args: argparse.Namespace) -> str | None:
    """Resolve the prompt after argument validation, before opening or selecting a store."""
    query_files: list[str] = args.query_file or []
    if args.role_file is not None:
        try:
            args.brief_role = Path(args.role_file).read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise ValueError("cannot read --role-file as UTF-8") from exc
    if query_files:
        parts: list[str] = []
        total_bytes = 0
        for index, path in enumerate(query_files):
            try:
                contents = Path(path).read_bytes()
                part = contents.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            except (OSError, ValueError) as exc:
                reason = (str(exc.strerror or type(exc).__name__).lower()
                          if isinstance(exc, OSError) else "not valid UTF-8")
                message = f"cannot read --query-file {path}: {reason}"
                hint = f"check the path {path} (or run peerhub ask --help)"
                if _compact(args) or _summary(args):
                    _print_ask_result(args, {}, {"class": "invalid_arguments"}, INVALID_ARGUMENTS_EXIT, hint)
                if _compact(args):
                    return None
                if args.receipt_only:
                    emit_receipt(args, {"status": "error", "reason": "invalid_arguments"}, INVALID_ARGUMENTS_EXIT)
                elif args.final_only:
                    _print_final_result({"status": "error", "session": None})
                elif args.json:
                    from peerhub.cli.recovery_render import make_guidance_payload
                    guidance = make_guidance_payload("invalid_arguments")
                    guidance["summary"] = f"Next: {hint}."
                    print(json.dumps(dict(status="error", response=None, session=None,
                                          error=dict(code="invalid_arguments", message=message),
                                          guidance=guidance), ensure_ascii=True))
                error_line("invalid_arguments", message, hint)
                return None
            if args.role_file is not None and not part.strip():
                raise ValueError("each query file in a role-file brief must contain nonempty text")
            total_bytes += len(contents)
            if index:
                part = part.lstrip("\n")
            if index < len(query_files) - 1:
                part = part.rstrip("\n")
            parts.append(part)
        if total_bytes > 64 * 1024:
            _pre_dispatch_warning(args, "Warning: inlined query exceeds 64 KB. Consider paths or a diff.")
        return "\n\n".join(parts)
    return cast(str, args.prompt)


def _explicit_db(args: argparse.Namespace) -> str | None:
    """The store an outcome hint must name: only an explicit --db; the environment and discovery repeat by themselves."""
    return str(args.db) if getattr(args, "db_source", None) == "explicit" else None


def _direct_ask[AskFn: Callable[..., dict[str, Any]]](ask: AskFn) -> AskFn:
    """Route an ask through the follow-up direct-ask path: its clean settlement advances waiting queue frontiers and
    then wakes the run worker. Without the follow-up extension the ask runs unchanged."""
    try:
        from peerhub.extensions.followup_delivery import direct_ask
    except ImportError:
        return ask
    from peerhub.cli.run_scope import worker_wake

    def routed(db: str, peer: str, prompt: str, **options: Any) -> dict[str, Any]:
        return direct_ask(db, peer, prompt, wake=worker_wake(db), ask_fn=ask, **options)

    return cast(AskFn, routed)


def run_capabilities(args: argparse.Namespace) -> int:
    """#1301: what this peer supports, from the store as --dry-run reads it; nothing starts and nothing is written."""
    from peerhub.extensions.adapters.exclusive_root import supported
    from peerhub.extensions.adapters.profiles import qualified_profile, resolve_profile
    from peerhub.extensions.ask import provider_traits

    kind = resolve_peer_kind(args.db, args.peer, offline=True, require_read=True)
    if kind is None:
        raise ValueError(f"unknown peer {args.peer!r}: register it with --adapter {BUILTIN_PEER_CHOICES}")
    profile = None
    if args.profile:
        profile = qualified_profile(kind, args.profile)
        resolve_profile(kind, profile, args.workspace or Path.cwd())
    emit({"schema_version": 1, "peer": args.peer, "profile": profile,
          "exclusive_writable_root": supported(provider_traits(kind))}, True)
    return 0


def run_ask(args: argparse.Namespace) -> int:
    if getattr(args, "capabilities", False):
        return run_capabilities(args)
    from peerhub.cli.monitor_refresh import refresh_dispatch_quota
    from peerhub.extensions.adapters.profiles import DispatchConfigError, qualified_profile
    from peerhub.extensions.ask import ask, open_ask_snapshot
    from peerhub.extensions.dispatch_policy import DispatchExcluded, stale_pool_warning

    query_files: list[str] = args.query_file or []
    compact = _compact(args)
    summary = _summary(args)
    json_output = args.json and not args.final_only
    text_output = not (args.json or args.final_only or args.receipt_only or compact or summary)
    terminal_notices = not args.dry_run and (text_output or summary) and sys.stderr.isatty() and os.environ.get("PEERHUB_NO_RECEIPT") != "1"
    has_streamed = False
    output_has_newline = False
    streamed_digest = hashlib.sha256()
    args.ask_started_at = time.monotonic()
    args.ask_started_at_utc = _utc_now()
    deliver_followups = bool(getattr(args, "deliver_followups", False))
    if deliver_followups:  # both refusals come before any provider call
        from peerhub.cli.run_scope import run_caller_id
        from peerhub.extensions import caller

        try:
            import peerhub.extensions.followup_queue as _available  # noqa: F401  # pyright: ignore[reportUnusedImport]
        except ImportError:
            report_ask_error(args, "followup_unavailable", "the follow-up queue extension is unavailable", None, None, 5,
                             action="peerhub guide", own_code=True)
            return 5
        if not run_caller_id(caller.detect_caller()):
            report_ask_error(args, "followup_caller_unidentified",
                             "no session or owner token; a label is not an identity", None, None, 2,
                             action="peerhub explain caller-ownership", own_code=True)
            return 2

    def notice(message: str, *, checkpoint: bool = False, output_failure: bool = False) -> None:
        args.ask_stderr = "\n".join(filter(None, (getattr(args, "ask_stderr", ""), message)))
        if not json_output and (checkpoint or output_failure if compact else not (summary and checkpoint)):
            print(message, file=sys.stderr, flush=True)

    closed_unstarted: list[dict[str, str]] = []

    def report_closed(rows: list[dict[str, str]]) -> None:
        from peerhub.core.text import clean_text
        from peerhub.extensions.bridge_ledger import closed_prompt_advice

        closed_unstarted.extend(rows)
        for row in rows:  # #1308: not through notice(), which drops it under --quiet, --response-out and --json
            advice = closed_prompt_advice(args.db, row["record_id"]) or "Send it again with a new request ID."
            message = (f"Closed an earlier ask that never started: record {row['record_id']}, request ID "
                       f"{clean_text(row['request_id'])}. {advice}")
            args.ask_stderr = "\n".join(filter(None, (getattr(args, "ask_stderr", ""), message)))
            print(message, file=sys.stderr, flush=True)

    def show_output(text: str) -> None:
        nonlocal has_streamed, output_has_newline
        has_streamed = True
        output_has_newline = text.endswith("\n")
        print(text, end="", flush=True)
        streamed_digest.update(text.encode("utf-8", "surrogatepass"))

    def show_budget_warning(budget: dict[str, Any]) -> None:
        grant = " --writable" if args.writable else " --web" if args.web else ""
        profile = f" --profile {args.profile}" if args.profile else ""
        print(f"Stream budget reached ({budget['resumed_turns']}/{budget['turn_budget']} resumed turns); the next resume is "
              f"refused. Use `peerhub ask {args.peer}{profile}{grant} --fresh --stream NEW_STREAM --query-file HANDOFF.md` "
              "with a handoff covering decisions, open work, and file refs, or --allow-heavy.", file=sys.stderr)

    metrics: dict[str, Any] = {}

    def show_receipt(result: dict[str, Any]) -> None:
        if terminal_notices:
            from peerhub.cli.profile_stats import render_ask_receipt

            ask_id = result.get("requested_record_id")
            print(render_ask_receipt(ask_id, args.profile, {**metrics, "answering_model": result.get("answering_model")},
                                     db=_explicit_db(args)), file=sys.stderr)

    try:
        workspace = Path(args.workspace or Path.cwd())
        output = Path(args.response_out) if args.response_out else None
        if output is not None:
            brief_files = [*query_files, *([args.role_file] if args.role_file is not None else [])]
            protected = [*map(Path, brief_files), *(Path(f"{args.db}{suffix}") for suffix in ("", "-wal", "-shm", "-journal")),
                         Path(args.db).parent / "workspace.generation"]
            if any(output.resolve() == path.resolve() or (output.exists() and path.exists() and output.samefile(path))
                   for path in protected):
                raise ValueError("--response-out must differ from the store and brief files")
            if not output.parent.is_dir() or output.is_dir():
                raise ValueError("--response-out requires a file path in an existing directory")
        batch_timeouts = None
        if (payload := getattr(args, "batch_timeout_payload", None)) is not None:
            if args.timeout_seconds is not UNSET or args.silence_timeout_seconds is not UNSET:
                raise ValueError("batch timeout policy conflicts with timeout flags")
            scope = batch_timeout_scope(os.environ.get("PEERHUB_BATCH_ID"), os.environ.get("PEERHUB_BATCH_TASK"),
                                        args.db, args.stream_id, args.request_id, args.peer, workspace)
            batch_timeouts = decode_batch_timeouts(payload, scope, args.task_class)
        from peerhub.extensions.adapters.registry import SPECS

        kind = None
        if args.profile or args.role_file or args.add_dir:
            kind = resolve_peer_kind(args.db, args.peer, offline=args.dry_run,
                                     require_read=bool(args.add_dir and not args.writable))
        spec = SPECS.get(kind) if kind else None
        if spec is not None and spec.checks_venv_base and args.task_class in ("implement", "review"):
            from peerhub.extensions.venv_base import base_interpreter_issue, format_issue
            if (venv_issue := base_interpreter_issue(workspace)) is not None:
                _pre_dispatch_warning(args, "WARNING " + format_issue(venv_issue))
        caller_text = "\n".join(filter(None, (args.brief_role if args.role_file is not None else None, args.prompt)))
        if args.role_file is not None:
            from peerhub.extensions.adapters.common import assemble_brief

            tools = spec.brief_tools_for(writable=args.writable) if spec else None
            args.prompt = assemble_brief(args.brief_role, args.prompt, tools, writable=args.writable)
        if batch_timeouts is None:  # a validated batch worker leaves the advisory to its parent
            from peerhub.core.helper_python import format_site_forced_issue, site_forced_issue
            if (forced_issue := site_forced_issue()) is not None:  # #1188: warn only, no launch changes
                _pre_dispatch_warning(args, format_site_forced_issue(forced_issue))
            from peerhub.cli.prompt_roots import host_roots, nested_git_advisory, outside_root_paths, outside_roots_warning
            from peerhub.extensions.adapters.profiles import enabled_launch_options
            from peerhub.extensions.adapters.read_dirs import supported as read_dirs_supported

            roots: list[str | Path] = [workspace, *(args.add_dir or [])]
            outside = outside_root_paths(caller_text, host_roots(roots))
            advisory_kind = None
            if outside or not args.writable:  # the only asks whose advice depends on the peer
                with suppress(OSError, RuntimeError, sqlite3.DatabaseError):
                    advisory_kind = resolve_peer_kind(args.db, args.peer, offline=args.dry_run)
            advisory_spec = SPECS.get(advisory_kind) if advisory_kind else None
            # These CLIs gate added reads and Git through provider permissions.
            policy_cli = advisory_spec if advisory_spec is not None and advisory_spec.read_only_isolation == "provider_policy" else None
            action, scope = "inline the content", "the workspace and --add-dir roots"
            if outside and policy_cli is not None:
                # Dispatch owns launch configuration errors. Inline input can be advised without that configuration.
                with suppress(DispatchConfigError):
                    if "add_dir" in enabled_launch_options(policy_cli.kind, workspace):
                        if args.writable and read_dirs_supported(policy_cli):  # #997: reading without edits
                            action = ("add `--read-dir DIR` for each directory that is only read, `--add-dir DIR` for "
                                      "each that may also be changed, or inline the content")
                            read_dirs: list[str] = getattr(args, "read_dirs", None) or []
                            if read_dirs:  # only here can this ask have them
                                outside = outside_root_paths(caller_text, host_roots([*roots, *read_dirs]))
                                scope = "the workspace, --add-dir and --read-dir roots"
                        else:
                            change = " (the peer may then also change it)" if args.writable else ""
                            action = f"add `--add-dir DIR` for each needed directory{change} or inline the content"
            if warning := outside_roots_warning(outside, scope=scope, action=action):
                _pre_dispatch_warning(args, warning)
            if not args.writable and policy_cli is not None and (advisory := nested_git_advisory(workspace)):
                _pre_dispatch_warning(args, advisory)
        if kind and args.profile:
            args.receipt_profile = qualified_profile(kind, args.profile)
            warning = stale_pool_warning(args.db, [(args.peer, kind, args.receipt_profile, workspace)],
                                         open_ask_snapshot)
            if warning:
                _pre_dispatch_warning(args, warning)
        worker_options: dict[str, Any] = {"_batch_timeouts": batch_timeouts} if batch_timeouts is not None else {}
        if (chain_binding := getattr(args, "chain_binding_payload", None)) is not None:
            worker_options["_chain_binding"] = chain_binding
        if args.downstream_of is not None:
            worker_options["downstream_of"] = args.downstream_of
        if getattr(args, "host_check", None) is not None:
            worker_options.update(host_check=args.host_check, host_check_args=args.host_check_arg)
        def wait_for_resources(acquire: Callable[[bool], ClaimToken | None]) -> ClaimToken:
            claim = _wait_for_ask_resources(acquire, notice=notice)
            args.ask_send_state = "unknown"  # from here the ask can dispatch before handing back a receipt
            return claim

        def checkpoint_notice(remaining: float) -> None:
            notice(f"Ask checkpoint: {remaining:.0f}s until the total limit. Keep the request ID for recovery.",
                   checkpoint=True)

        # The options a queued follow-up repeats, so it resumes this ask's session with this ask's grant.
        turn_options: dict[str, Any] = dict(
            author=args.author, workspace=args.workspace, model=args.model, effort=args.effort, profile=args.profile,
            silence_timeout_s=args.silence_timeout_seconds, writable=args.writable, add_dirs=args.add_dir, web=args.web,
            task_class=args.task_class, usage_phase=args.usage_phase, expect_paths=args.expect_paths,
            max_bytes=args.max_output_bytes, launch_gate=wait_for_resources, before_dispatch=refresh_dispatch_quota,
            on_timeout_checkpoint=checkpoint_notice, orphan_receipts=True)
        if getattr(args, "exclusive_writable_root", None) is not None:
            turn_options["exclusive_writable_root"] = args.exclusive_writable_root
        if getattr(args, "read_dirs", None):
            turn_options["read_dirs"] = args.read_dirs

        def dispatch(prompt: str, **options: Any) -> dict[str, Any]:
            args.ask_send_state = "not_sent"
            result = _direct_ask(ask)(args.db, args.peer, prompt, **options)
            if result.get("record_id") and result["record_id"] == result.get("requested_record_id"):
                if result.get("certainty") == "NOT_STARTED" or result.get("status") == "not_executed":
                    args.ask_send_state = "not_sent"
                elif result.get("certainty") == "TERMINAL":
                    args.ask_send_state = "sent"
            return result

        result = dispatch(args.prompt, stream_id=args.stream_id, request_id=args.request_id,
                          allow_heavy=args.allow_heavy, timeout_s=args.timeout_seconds,
                          fresh=args.fresh, session=args.session, query_file=query_files[-1] if query_files else None,
                          on_output=show_output if text_output else None, on_stream_budget=None,
                          notice_alias=terminal_notices, probe_quota=args.probe_quota,
                          dry_run=bool(args.dry_run), on_closed=report_closed, **turn_options, **worker_options)
        if getattr(args, "host_check_retries", 0) and not args.dry_run:
            def retry_ask(prompt: str, **options: Any) -> dict[str, Any]:
                return dispatch(
                    prompt, author=args.author, workspace=args.workspace, model=args.model,
                    effort=args.effort, profile=args.profile, silence_timeout_s=args.silence_timeout_seconds,
                    writable=args.writable, add_dirs=args.add_dir, task_class=args.task_class,
                    usage_phase=args.usage_phase, expect_paths=args.expect_paths, max_bytes=args.max_output_bytes,
                    on_output=show_output if text_output else None,
                    launch_gate=wait_for_resources,
                    before_dispatch=refresh_dispatch_quota, notice_alias=terminal_notices, orphan_receipts=True,
                    host_check=args.host_check, host_check_args=args.host_check_arg, on_closed=report_closed, **options)
            result = _retry_host_check(args, result, retry_ask, notice)
        if closed_unstarted:  # a host-check retry replaces the result of the ask that closed them
            result["closed_unstarted"] = closed_unstarted
    except (DispatchConfigError, DispatchExcluded) as exc:
        hint = f"peerhub explain {exc.code}"
        failure = dict(status="error", response=None, session=None)
        _set_output_error(failure, hint, code=exc.code, message=str(exc))
        if compact or summary:
            _print_ask_result(args, {}, {"class": exc.code}, exc.exit_code, hint)
        if compact:
            mark_ask_terminal(args, exc.exit_code, exc.code)
            return exc.exit_code
        if args.receipt_only:
            emit_receipt(args, {**failure, "reason": exc.code}, exc.exit_code)
        elif args.final_only:
            _print_final_result(failure)
        elif args.json:
            from peerhub.cli.recovery_render import make_guidance_payload
            print(json.dumps(dict(failure,
                                  guidance=make_guidance_payload(exc.code, db_path=_explicit_db(args)),
                                  stderr=getattr(args, "ask_stderr", ""))))
        error_line(exc.code, str(exc), hint)
        mark_ask_terminal(args, exc.exit_code, exc.code)
        return exc.exit_code
    except Exception:
        if has_streamed and not output_has_newline:
            print()
        if not args.dry_run:
            show_receipt({})
        raise
    if args.dry_run and "store_exists" in result:
        from peerhub.extensions.diag_running import sample_load
        load = (sample_load(args.db, connection_factory=lambda path: open_ask_snapshot(Path(path).resolve()))
                if result["store_exists"] else load_limits.load_snapshot({}, load_limits.read_resources()))
        warnings = load_limits.load_warnings(load)
        if args.json:
            emit({**result, "load": load, "resource_warnings": warnings, "stderr": getattr(args, "ask_stderr", "")}, True)
        else:
            for key, value in result.items():
                if key == "timeout_policy":
                    print(format_timeout_policy(value))
                    continue
                print(f"{key}: {json.dumps(value) if not isinstance(value, str) or not value.isprintable() else value}")
            print(load_limits.format_load(load))
            for warning in warnings:
                print(f"Warning: {warning}", file=sys.stderr)
        return 0
    from peerhub.cli.recovery_render import get_guidance, make_guidance_payload, render_guidance_hint
    from peerhub._reply_completeness import unresolved_reply_lifecycle
    from peerhub.extensions.recovery_classification import read_only_verdict, select_guidance_code
    from peerhub.extensions.runtime_contract import CX_SANDBOX_START_FAILED, REPLY_OMISSION, reply_verification
    if result.get("status") in ("delivered", "recovered_terminal") and (reason := unresolved_reply_lifecycle(result)):
        result.update(status="uncertain", reason=reason, response=None, response_record_id=None, reply_complete=False)
        result.pop("response_position", None)
    is_success = result.get("status") in ("delivered", "recovered_terminal") and result.get("error") is None
    denied = result.get("denied_actions")
    ag_denied = cast(list[str], denied) if (
        isinstance(denied, list) and denied and resolve_peer_kind(args.db, args.peer) == "ag"
    ) else []
    guidance_entry = None
    detail_error: str | None = None
    if not is_success:
        detail_obj: Any = result.get("detail")
        raw_detail_err: Any = cast(dict[str, Any], detail_obj).get("error") if isinstance(detail_obj, dict) else None
        if not raw_detail_err and isinstance(result.get("error"), dict):
            raw_detail_err = result["error"].get("message")
        detail_error = raw_detail_err if isinstance(raw_detail_err, str) else None
        guidance_code = select_guidance_code(
            status=result.get("status"),
            processed_status=result.get("processed_status"),
            certainty=result.get("certainty"),
            reason=result.get("reason"),
            detail_error=detail_error,
        )
        if "provider_limit" not in result and result.get("status") == "uncertain":
            if limit := _provider_limit(detail_error):
                result["provider_limit"] = limit
        if guidance_code:
            sid = result.get("stream_id") or getattr(args, "stream_id", None)
            ag_command_denied = "command" in ag_denied
            ag_read_denied = "read_file" in ag_denied
            result["guidance"] = make_guidance_payload(guidance_code, db_path=args.db, stream_id=sid,
                                                       ag_command_denied=ag_command_denied, ag_read_denied=ag_read_denied,
                                                       ag_denied_actions=ag_denied)
            guidance_entry = get_guidance(guidance_code, db_path=args.db, stream_id=sid,
                                          ag_command_denied=ag_command_denied, ag_read_denied=ag_read_denied,
                                          ag_denied_actions=ag_denied)
    if isinstance(ask_id := result.get("requested_record_id"), str):
        from peerhub.cli.profile_stats import outcome_command
        result["outcome_command"] = outcome_command(ask_id, db=_explicit_db(args))  # how to record whether the result was used
        if compact or summary or terminal_notices:
            from peerhub.extensions.profile_stats import read_receipt_measurements
            metrics = read_receipt_measurements(args.db, ask_id)
    error = _record(result.get("error"))
    rc = 0 if is_success else 1
    if error is not None and error.get("code") != "session_lost" and (error.get("code") == "legacy_selector_unsupported" or str(error.get("code", "")).startswith("session_")):
        rc = 2
    facts = _outcome_facts(result, detail_error)
    response = result.get("response")
    record_id = result.get("record_id")
    verification = reply_verification(result)
    attributed = (is_success and result.get("certainty") == "TERMINAL"
        and isinstance(record_id, str) and record_id and record_id == result.get("requested_record_id")
    )
    settled_response = response if attributed and isinstance(response, str) and verification == "complete" else None
    legacy_response = (response if attributed and isinstance(response, str) and verification == "unverified"
                       and result.get("status") == "recovered_terminal" and result.get("response_record_id")
                       and type(result.get("response_position")) is int and result["response_position"] > 0
                       and output is None and not args.quiet and not args.receipt_only else None)
    display_response = settled_response if legacy_response is None else legacy_response
    if is_success and verification != "complete":
        result["reply_verification"] = verification
        if legacy_response is None:
            result["response"] = None
            result["reply_omission"] = REPLY_OMISSION[verification]
        elif text_output:
            notice("Historical reply is unverified.")
    if is_success and display_response is None and (verification != "complete" or attributed or text_output or compact or summary or output is not None or args.final_only):
        rc = 1
        cause = "reply_unattributed" if not attributed else "reply_missing" if verification == "complete" else f"reply_{verification}"
        facts = {"class": "response_output_failed", "cause": cause}
        result["response_output_cause"] = cause
        if cause == "reply_incomplete":
            if "reply_issue" not in result:
                result["reply_issue"], result["response_output_error"] = stored_reply_diagnosis({})
            if text_output or compact or summary:
                notice(result["response_output_error"], output_failure=True)
                if names := result.get("unknown_event_types"):
                    notice(f"unknown_event_types: {', '.join(names)}", output_failure=True)
        elif cause == "reply_missing":
            result["response_output_error"] = f"The requested reply record is missing. {REPLY_TEXT_UNAVAILABLE}"
            if text_output or compact or summary:
                notice(result["response_output_error"], output_failure=True)
        else:
            result.pop("reply_issue", None)
            result["response_output_error"] = "No complete reply is available for the requested record."
            notice(result.get("reply_omission", result["response_output_error"]))
    if output is not None and settled_response is not None:
        try:
            _write_response(output, settled_response.encode("utf-8"))
            result["response_out"] = str(output)
        except (OSError, UnicodeError) as exc:
            rc = 1
            facts = {"class": "response_output_failed", "cause": "write_error"}
            result.update(response_output_cause="write_error", response_output_error=str(exc))
            result["response_output_code"] = _write_code(exc)
            cause = exc.strerror if isinstance(exc, OSError) else None
            notice(f"Cannot write response file {output}: {cause or type(exc).__name__}")
    if text_output and facts["class"] == "response_output_failed":
        print(f"class=response_output_failed cause={facts['cause']}", file=sys.stderr)
    action_hint = render_hold_receipt(result)
    if result.get("reason") == CX_SANDBOX_START_FAILED:
        advice = (provider.sandbox_start_advice(detail_error) for provider in SPECS.values())
        if cause_hint := next(filter(None, advice), None):
            action_hint = cause_hint
            result["next_action"] = "inspect_output"
    incomplete = "reply_incomplete" in (result.get("reason"), facts.get("cause"))
    if incomplete:
        explain = "peerhub explain reply_incomplete"
        if result.get("reply_issue") == "non_json_output":
            result["next_action"] = "fix_stdout_wrapper"
            action_hint = f"Fix the stdout wrapper before asking again. Details: {explain}."
        else:
            result["next_action"] = "resume_report_only"
            stream = result.get("stream_id") or args.stream_id
            action_hint = (f"{incomplete_hint(args.peer, stream)} Details: {explain}."
                           if isinstance(stream, str) else explain)

    terminal_reason = facts.get("cause") or result.get("reason") or (error or {}).get("code") or result.get("status")
    hint = action_hint or ("retry with the same request ID and a writable --response-out path"
            if facts["class"] == "response_output_failed" and settled_response is not None
            else "inspect the requested record with --json" if facts["class"] == "response_output_failed"
            else render_guidance_hint(guidance_entry) if guidance_entry is not None else None)
    limit = None if read_only_verdict(result.get("status"), result.get("reason")) else result.get("provider_limit")
    if limit:
        result["next_action"] = "check_quota"
        hint = f"Check provider quota before new work. {hint or ''}".rstrip()
    error_code = guidance_entry.code if guidance_entry is not None else str(result.get("status") or "delivery_failed")
    # Batch classifies worker JSON using error. Preserve its absence for replies that may have run.
    if rc and (result.get("error") is not None or result.get("certainty") == "NOT_STARTED"):
        _set_output_error(
            result, hint or f"peerhub explain {error_code}",
            message=detail_error or result.get("message") or result.get("reason"))

    def deliver_queued() -> None:
        if deliver_followups:
            from peerhub.cli.followup_cmd import deliver_after_ask

            deliver_after_ask(args, result, rc, turn_options, show_budget_warning)

    workspace_state = None
    changes = _record(result.get("workspace_changes"))
    retried = (_record(result.get("host_check")) or {}).get("retried_requests")
    if (args.writable and "workspace_changes" in result and (_own_turn_ran(result) or retried)
            and result.get("status") not in ("delivered", "recovered_terminal")):
        observed = changes if changes and changes.get("status") == "observed" else {}
        count = observed.get("count")
        head_moved = observed.get("head_changed") is True
        scan_root = workspace.resolve()
        outside_roots = any(not Path(root).resolve().is_relative_to(scan_root) for root in args.add_dir or ())
        incomplete_coverage = ("writable added roots outside the scan" if outside_roots else
                               "comparison incomplete" if observed.get("comparison_complete") is not True else None)
        workspace_state = "unknown"
        if (type(count) is int and count > 0) or head_moved:
            workspace_state = "changed"
            line = observed.get("summary") if type(count) is int and count > 0 else "changed: HEAD moved"
            if not isinstance(line, str):
                line = f"changed: {count} file{'s' if count != 1 else ''}"
            if incomplete_coverage:
                line += " (not everything was compared)"
        elif changes and changes.get("reason") == "replay":
            line = "changed: not compared again (replay)"
        elif count is None and observed.get("partial") is True:
            line = f"changed: unknown ({incomplete_coverage or 'comparison incomplete'})"
        elif type(count) is not int or count != 0 or observed.get("head_changed") is not False:
            line = "changed: unknown (comparison unavailable)"
        elif incomplete_coverage or observed.get("partial") is not False:
            line = f"changed: unknown ({incomplete_coverage or 'comparison incomplete'})"
        else:
            workspace_state = "none_seen"
            line = "changed: none seen by Git in -w (ignored files and other folders are outside the scan)"
        if not compact:
            notice(f"{line}. The ask gave no reply: inspect before new work.")

    if compact:
        _print_ask_result(args, result, facts, rc, hint, reply_chars=len(settled_response or "") if rc == 0 else 0,
                          metrics=metrics)
        if output is None and settled_response:
            print(settled_response, end="" if settled_response.endswith("\n") else "\n")
        sys.stdout.flush()
        deliver_queued()
        mark_ask_terminal(args, rc, terminal_reason)
        return rc
    if args.receipt_only:
        rc = emit_receipt(args, result, rc, workspace_state)
    elif args.final_only:
        final = {**result, "response": display_response}
        if facts["class"] == "response_output_failed":
            final["status"] = "response_output_failed"
        _print_final_result(final)
    elif args.json:
        result.update(facts, stderr=getattr(args, "ask_stderr", ""), started_at=args.ask_started_at_utc,
                      ms=round((time.monotonic() - args.ask_started_at) * 1000))
        print(json.dumps(result, indent=2, ensure_ascii=True))
    elif summary:
        _print_ask_result(args, result, facts, rc, metrics=metrics)
    elif display_response is not None:
        if display_response == "":
            print("note: empty response (see --json)", file=sys.stderr)
        # Live provider text can be intermediate or omit separators in the settled reply.
        same_as_streamed = (has_streamed and not result.get("display_truncated")
                            and streamed_digest.digest() == hashlib.sha256(display_response.encode("utf-8", "surrogatepass")).digest())
        if same_as_streamed:
            if not output_has_newline:
                print()
        else:
            if has_streamed:
                print()
            print(display_response, end="" if legacy_response is not None and display_response.endswith("\n") else "\n")
    advice = text_output or summary  # stderr the caller must act on, kept by the default one-line output
    if advice and os.environ.get("PEERHUB_NO_RECEIPT") != "1":
        if text_output and "timeout_policy" in result:
            print(format_timeout_policy(result["timeout_policy"]), file=sys.stderr)
        if event_line := format_timeout_event(result):
            print(event_line, file=sys.stderr)
    if text_output and (old := result.get("from_stream")) is not None:
        print(f"from_stream: {old}", file=sys.stderr)
    downstream: object = result.get("downstream")
    if advice and isinstance(downstream, dict):
        facts = cast(dict[str, Any], downstream)
        if child := facts.get("suggested_stream"):
            print(f"downstream candidate: {child}", file=sys.stderr)
        if command := facts.get("inspect_command"):
            print(command, file=sys.stderr)
    if (workspace_state is None and not (args.json or args.final_only) and changes
            and (not summary or (retried and changes.get("partial") is True))):
        if isinstance(changed := changes.get("summary"), str):
            print(changed, file=sys.stderr)  # #515
    if not args.json and not args.final_only and isinstance(result.get("stream_budget"), dict):
        show_budget_warning(result["stream_budget"])  # sync P1: the next resume of this session is refused
    if not args.json and not args.final_only and (cost := result.get("peer_resume_budget")):
        if cost.get("resume_costly"):
            estimate = cost.get("resume_estimate")
            if cast(dict[str, Any], cost.get("estimate") or {}).get("verdict") == "fresh":
                print(f"Advisory: resume_costly: {estimate}; consider --fresh.", file=sys.stderr)
            else:  # the owner's token rule
                print(f"Advisory: resume_costly: last turn used {cost['last_turn_input_tokens']} input tokens; "
                      "consider --fresh." + (f" {estimate}" if estimate else ""), file=sys.stderr)
        elif cost.get("review_resume_advised"):
            print(f"Review resume cost: last turn used {cost['last_turn_input_tokens']} input tokens. "
                  "Check stream health before resuming.", file=sys.stderr)
    breach: object = result.get("scope_breach")
    if not (args.json or args.final_only or summary) and isinstance(breach, dict):
        breach = cast(dict[str, Any], breach)
        if breach.get("count"):
            from peerhub.core.text import clean_text
            listed = cast(list[object], breach.get("files") or [])
            shown = ", ".join(clean_text(str(path)) for path in listed[:5]) + (f" +{len(listed) - 5}" if len(listed) > 5 else "")
            print(f"scope breach: {breach['count']} file{'s' if breach['count'] != 1 else ''} outside --expect-paths ({shown})",
                  file=sys.stderr)
    host: object = result.get("host_check")
    if not (args.json or args.final_only or summary) and isinstance(host, dict):
        from peerhub.core.text import clean_text
        host = cast(dict[str, Any], host)
        attempts = _records(host.get("attempts"))
        last = (_record(attempts[-1]) if attempts else None) or {}
        reason = f" ({clean_text(str(host['reason']))})" if host.get("reason") else ""
        code = f" rc={last.get('rc')}" if "rc" in last else ""
        print(f"host check {clean_text(str(host.get('id')))}: {clean_text(str(host.get('status')))}{reason}{code}"
              + (" (inspect: peerhub explain host_check)" if host.get("inspect") or host.get("status") != "pass" else ""),
              file=sys.stderr)
    if advice and is_success and isinstance(denied, list) and denied:
        from peerhub.core.text import clean_text
        print(f"denied: {', '.join(clean_text(str(action)) for action in cast(list[object], denied))}", file=sys.stderr)
    if advice and not summary:
        for line in _bypass_notices(result):
            print(line, file=sys.stderr)
    if advice and (check := _record(result.get("read_only_check"))) and check.get("status") == "unconfirmed":
        from peerhub.core.text import clean_text
        line = f"read-only check: unconfirmed. {clean_text(check['reason'])}"
        if check.get("command"):
            line += f" Run {clean_text(check['command'])}."
        print(line, file=sys.stderr)
    if not is_success:
        if ((text_output or summary) and result.get("status") == "incomplete" and result.get("reason") == CX_SANDBOX_START_FAILED
                and result.get("requested_record_id") and result.get("requested_record_id") == result.get("record_id")
                and isinstance(partial := result.get("partial_response"), str) and partial):
            print(f"Partial Codex reply\n{partial}", file=sys.stderr)
        error_obj = result.get("error")
        message = cast("dict[str, object]", error_obj).get("message") if isinstance(error_obj, dict) else error_obj
        detail = message or detail_error or result.get("reason") or result.get("status")
        if error_code == "ask_prompt_too_large" and detail_error:
            detail = detail_error
        if result.get("status") == "not_executed":
            refusal_reason = str(result.get("reason") or "refusal")
            reason_label = {
                "usage_limit": "usage limit / quota exhausted", "quota_exhausted": "usage limit / quota exhausted",
                "invalid_model": "invalid model selection", "auth_failure": "authentication failure",
            }.get(refusal_reason, refusal_reason.replace("_", " "))
            reset_time = result.get("reset_time") or result.get("resets_at")
            reset_note = f"; reset: {reset_time}" if reset_time else ""
            detail = f"Task outcome: NOT_EXECUTED (provider refusal: {reason_label}{reset_note}; no tool execution observed)"
        if limit and result.get("status") == "uncertain":
            detail = (f"{detail}; provider reported {limit['reason']}" + (f" (reset: {limit['reset_time']})" if limit.get("reset_time") else "")
                      + "; the stream may remain quota-blocked after reset; check the workspace for partial edits and follow uncertain-stream recovery")
        error_line(error_code, str(detail), hint or f"peerhub explain {error_code}")
        if text_output or summary:
            for line in worker_exit_advice(result.get("reason"), limit):
                print(line, file=sys.stderr)
    elif advice and incomplete:
        print(f"next: {action_hint}", file=sys.stderr)
    session = result.get("session")
    if text_output and isinstance(session, dict):
        session = cast("dict[str, Any]", session)
        if has_streamed and not output_has_newline and display_response is None:
            print()
        from peerhub.extensions.ask import default_stream
        if args.stream_id is None and result.get("stream_id") not in (None, default_stream(args.peer, None, stateless=False)):
            print(f"stream: {result['stream_id']}")  # ca/oa/ga (#378): the stream this ask got; the next ask needs another
        print(_session_trailer(session))
    show_receipt(result)
    sys.stdout.flush()  # a closed pipe after settlement is an output failure, not a delivery failure
    deliver_queued()
    mark_ask_terminal(args, rc, terminal_reason)
    return rc


def run_outcome(args: argparse.Namespace) -> int:
    from peerhub.extensions.profile_stats import mark_outcome

    mark_outcome(args.db, args.ask_id, args.outcome)
    payload = {"ask_id": args.ask_id, "outcome": args.outcome}
    emit(payload, True) if args.json else print(f"{args.ask_id} {args.outcome}")
    return 0
