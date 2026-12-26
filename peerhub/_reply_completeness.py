"""Reply evidence shared by record views, delivery, and provider adapters."""
from __future__ import annotations

import re
from typing import Literal, Mapping, cast


REPLY_COMPLETENESS_VERSION = 4
REPLY_EVIDENCE_KEYS = ("reply_complete", "reply_completeness_version")
MAX_UNKNOWN_EVENT_TYPES = 8  # unknown provider type names kept in terminal evidence (#1154)
MAX_UNKNOWN_EVENT_TYPE_CHARS = 64  # each kept name is truncated to this length
_NOT_PRINTABLE_ASCII = re.compile(r"[^\x20-\x7e]")


def clean_unknown_type_name(name: str) -> str:
    """Provider-controlled names reach terminals and JSON: truncate, then keep printable ASCII only."""
    return _NOT_PRINTABLE_ASCII.sub("?", name[:MAX_UNKNOWN_EVENT_TYPE_CHARS])


BRIDGE_RESPONSE_KEY_PREFIX = "bridge-response:"
_LIFECYCLE_FAILURES = ("cancelled", "kill_unconfirmed", "stdout_open", "stderr_open", "killed",
                       "stdout_read_failed", "stderr_read_failed",
                       "uncertain", "timeout", "timeout_total", "timeout_silence", "timeout_batch_watchdog",
                       "processes_dead", "orphan_timeout_requested", "orphan_timeout_signalled")
ReplyVerification = Literal["complete", "incomplete", "unverified"]
REPLY_OMISSION = {
    "incomplete": "[Incomplete reply omitted]",
    "unverified": "[Unverified reply omitted]",
}

# In descending order of diagnostic priority.
REPLY_ISSUE_MESSAGES = {
    "turn_unattributed": "The events could not be assigned to one completed turn.",
    "capture_gap": "A capture limit prevented PeerHub from verifying the whole reply.",
    "unsupported_event": "The stream used an unsupported event, item or phase.",
    "invalid_record": "The stream contained a damaged JSON event.",
    "non_json_output": "Provider stdout contained a line outside the JSON event stream.",
    "invalid_reply_item": "A reply item had missing, invalid or conflicting fields.",
    "open_reply_item": "A reply item started and did not complete.",
    "commentary_only": "The stream contained commentary or analysis without a final reply.",
    "detail_unavailable": "No complete reply was verified. The specific cause is unavailable.",
}
REPLY_TEXT_UNAVAILABLE = "Whether reply text was found is unavailable."
REPLY_TEXT_NOT_FOUND = "No reply text was found."
REPLY_TEXT_WITHHELD = "Reply text was found and withheld."


def safe_unknown_event_types(stored: object) -> list[str]:
    items = cast(list[object], stored) if isinstance(stored, list) else []
    return sorted({clean_unknown_type_name(item) for item in items if isinstance(item, str) and item})[:MAX_UNKNOWN_EVENT_TYPES]


def stored_reply_diagnosis(stored: Mapping[str, object]) -> tuple[str, str]:
    """Explain an incomplete read using the original terminal evidence alone."""
    if stored.get("reply_complete") is not False:
        return reply_diagnosis(None)
    finding = REPLY_TEXT_UNAVAILABLE
    if stored.get("empty_response") is True:
        finding = REPLY_TEXT_NOT_FOUND
    elif ("empty_response" not in stored and isinstance(response := stored.get("response"), str)
          and response.strip()):
        finding = REPLY_TEXT_WITHHELD
    return reply_diagnosis(
        stored.get("reply_issue"),
        legacy_unknown_events="reply_issue" not in stored and bool(safe_unknown_event_types(stored.get("unknown_event_types"))),
        finding=finding,
    )


def reply_diagnosis(
    code: object, *, legacy_unknown_events: bool = False, finding: str = REPLY_TEXT_UNAVAILABLE,
) -> tuple[str, str]:
    if isinstance(code, str) and code in REPLY_ISSUE_MESSAGES:
        issue = code
    else:
        issue = "unsupported_event" if legacy_unknown_events else "detail_unavailable"
    message = REPLY_ISSUE_MESSAGES[issue]
    if issue != "detail_unavailable":
        message = f"Expected a complete reply on provider stdout. {message}"
    return issue, f"{message} {finding}"


def reply_evidence(*, terminal: bool, answer_loss: bool) -> dict[str, bool | int]:
    """Derive the persisted reply decision from the selected answer and its terminal proof.

    | Path | Evidence required |
    | --- | --- |
    | Final and fallback buffers | The selected buffer retained every fragment. Identified items inherit phase and allow only identical retransmissions. |
    | Oversized records | Discard in a multi-fragment answer leaves a gap. An intact authoritative single result can supersede an earlier event. |
    | Stdout cap and pipe drains | An intact reply requires observed EOF and the selected incremental buffer when stdout caps. |
    | Stderr and live display | Caps and previews do not cut the authoritative reply. Plain output suppresses the settled text only if the display delivered the same text. |
    | Malformed, partial or invalid UTF-8 records | An unclassified gap defeats proof. |
    | Parser reset or feed after close | A discontinuous parse cannot prove completeness. |
    | Multiple turns or missing completion | Require one unambiguous completed answer and no unfinished fragments. |
    | Terminal events and API response | Require main-turn results, consistent session and item identities, a successful complete outcome and unambiguous answer text. |
    | Output transformations | Masking replaces secrets explicitly. Display slicing never supplies the stored body. |

    | Consumer | Reply policy |
    | --- | --- |
    | Ledger materialization | Reject contradictory error or unresolved lifecycle evidence. Attach proof to the exact immutable response Record. |
    | Record read and exact locator | Verify the delivery pointer, stream, author, parent, execution and body before exposing a usable reply. |
    | Fresh, native and local catch-up and runtime prompt rendering | Verify linkage in the store snapshot before budgeting or injecting text. Render an omission for detached records. |
    | Chained delivery | Check linkage on both selection and execution of previously allocated response records. |
    | Ask plain, final-only and diagnostic JSON | Verify linkage and stored bytes, including after interrupted materialization. Exact historical replies display with an unverified indicator. |
    | Compact and response files | Require current proof and attribution. Never replace a file with an unverified reply. |
    | Batch and review receipts | Require scheduled-task attribution and closure of both worker pipes. Unresolved lifecycle requires inspection. Preserve timeout confirmation and signal attribution. |
    | Monitor activity, monitor open and profile stats | Verify materialization for both input and outcome previews and usable counts. Open shows prompts. Preserve recorded failure causes. |
    | MCP record reads and stream resources | Show the same omission marker and verification as record read. |
    | Search | Rebuild authored and verified responses from authoritative records. Revalidate indexed reply bytes and linkage before matching or ranking. |

    Core storage, execution evidence and backups preserve original data for audit and recovery.
    """
    return {"reply_complete": terminal and not answer_loss, "reply_completeness_version": REPLY_COMPLETENESS_VERSION}


def reply_verification(result: Mapping[str, object]) -> ReplyVerification:
    """Interpret proof for the exact body. Older positive decisions cannot verify a reply."""
    version = result.get("reply_completeness_version")
    complete = result.get("reply_complete")
    if complete is False:
        return "incomplete"
    if complete is True and type(version) is int and version == REPLY_COMPLETENESS_VERSION:
        return "complete"
    return "unverified"


def has_complete_reply(result: Mapping[str, object]) -> bool:
    return reply_verification(result) == "complete"


def unresolved_reply_lifecycle(result: Mapping[str, object]) -> str | None:
    """A reply cannot settle uncertainty about the process that produced it."""
    reason = result.get("reason")
    if reason in _LIFECYCLE_FAILURES:
        return str(reason)
    event = result.get("timeout_event")
    uncertain = result.get("status") in ("uncertain", "blocked_uncertain", "UNCERTAIN")
    if isinstance(event, Mapping):
        timeout = cast(Mapping[str, object], event)
        if uncertain or timeout.get("termination_confirmed") is not True:
            kind = timeout.get("kind")
            return f"timeout_{kind}" if kind in ("total", "silence", "batch_watchdog") else "timeout"
    if result.get("termination_confirmed") is False:
        return "kill_unconfirmed"
    if uncertain:
        return "uncertain"
    return None


def reply_record_omission(kind: object, metadata: Mapping[str, object], idempotency_key: object = None) -> dict[str, str]:
    """A Bridge-managed reply needs proof. Explicitly authored records retain their ordinary semantics."""
    if not managed_reply(kind, metadata, idempotency_key):
        return {}
    state = reply_verification(metadata)
    return {"reply_verification": state, "body": REPLY_OMISSION[state]} if state != "complete" else {}


def managed_reply(kind: object, metadata: Mapping[str, object], idempotency_key: object = None) -> bool:
    return kind == "response" and ("delivery_id" in metadata or any(key in metadata for key in REPLY_EVIDENCE_KEYS)
                                   or isinstance(idempotency_key, str) and idempotency_key.startswith(BRIDGE_RESPONSE_KEY_PREFIX))


def projected_reply_omission(record: object) -> dict[str, str]:
    """A record detached from its verified snapshot carries no usable positive proof."""
    kind, body = getattr(record, "kind", None), getattr(record, "body", None)
    key = getattr(record, "idempotency_key", None)
    metadata = cast(Mapping[str, object], getattr(record, "metadata", {}))
    if (managed_reply(kind, metadata, key) and has_complete_reply(metadata)
            and (not isinstance(body, str) or getattr(record, "_linked_reply", None) != (getattr(record, "record_id", None), body))):
        return {"reply_verification": "incomplete", "body": REPLY_OMISSION["incomplete"]}
    return reply_record_omission(kind, metadata, key)


def reply_proof_sql(column: str) -> str:
    return (f"CASE WHEN json_valid({column}) THEN CASE "
            f"WHEN json_type({column},'$.reply_complete')='false' THEN 'incomplete' "
            f"WHEN json_type({column},'$.reply_complete')='true' AND "
            f"json_type({column},'$.reply_completeness_version')='integer' AND "
            f"json_extract({column},'$.reply_completeness_version')={REPLY_COMPLETENESS_VERSION} THEN 'complete' "
            "ELSE 'unverified' END ELSE 'unverified' END")


def reply_link_sql(delivery: str, record: str) -> str:
    """Match the terminal result to its exact response Record in the same SQLite snapshot."""
    d, r = delivery, record
    # SQLite takes the first duplicate member while Python decodes the last one.
    delivery_keys = ("'response','reply_complete','reply_completeness_version','status','reason','error',"
                     "'partial_response','timeout_event','termination_confirmed'")
    record_keys = "'delivery_id','execution_id','reply_complete','reply_completeness_version'"
    return (f"{d}.certainty='TERMINAL' AND {r}.record_id={d}.response_record_id AND {r}.stream_id={d}.stream_id "
            f"AND {r}.kind='response' AND {r}.author_peer_id={d}.peer_id AND {r}.reply_to={d}.record_id "
            f"AND (CASE WHEN json_valid({r}.metadata_json) AND json_valid({r}.body_json) AND json_valid({d}.result_json) THEN "
            f"json_extract({r}.metadata_json,'$.delivery_id')={d}.delivery_id "
            f"AND json_type({r}.metadata_json,'$.execution_id') IS NOT NULL "
            f"AND json_extract({r}.metadata_json,'$.execution_id') IS {d}.execution_id "
            f"AND json_type({r}.body_json)='text' AND json_type({d}.result_json,'$.response')='text' "
            f"AND json_extract({r}.body_json,'$')=json_extract({d}.result_json,'$.response') "
            f"AND NOT EXISTS(SELECT 1 FROM json_each({d}.result_json) WHERE key IN ({delivery_keys}) GROUP BY key HAVING count(*)>1) "
            f"AND NOT EXISTS(SELECT 1 FROM json_each({r}.metadata_json) WHERE key IN ({record_keys}) GROUP BY key HAVING count(*)>1) END)")


def linked_reply_proof_sql(delivery: str, record: str) -> str:
    """Record and delivery must independently attest to the same linked body."""
    stored = reply_proof_sql(f"{delivery}.result_json")
    materialized = reply_proof_sql(f"{record}.metadata_json")
    d = delivery
    failures = ",".join(f"'{reason}'" for reason in _LIFECYCLE_FAILURES)
    return (f"CASE WHEN NOT COALESCE(({reply_link_sql(delivery, record)}),0) THEN 'incomplete' "
            f"WHEN json_extract({d}.result_json,'$.reason') IN ({failures}) "
            f"OR json_type({d}.result_json,'$.termination_confirmed')='false' "
            f"OR json_extract({d}.result_json,'$.status') IN ('uncertain','blocked_uncertain','UNCERTAIN') "
            f"OR (json_type({d}.result_json,'$.timeout_event')='object' "
            f"AND json_type({d}.result_json,'$.timeout_event.termination_confirmed') IS NOT 'true') "
            f"OR {unresolved_lifecycle_evidence_sql(f'{d}.delivery_id')} THEN 'incomplete' "
            f"WHEN json_type({d}.result_json,'$.error') <> 'null' "
            f"OR json_type({d}.result_json,'$.partial_response') <> 'null' THEN 'incomplete' "
            f"WHEN ({stored})='incomplete' OR ({materialized})='incomplete' THEN 'incomplete' "
            f"WHEN ({stored})='complete' THEN CASE WHEN ({materialized})='complete' THEN 'complete' "
            "ELSE 'incomplete' END ELSE 'unverified' END")


def unresolved_lifecycle_evidence_sql(delivery_id: str) -> str:
    # These events end the runtime invocation without a terminal reply. A new
    # authorized attempt has a different delivery ID and its own evidence.
    return (f"EXISTS(SELECT 1 FROM bridge_evidence be WHERE be.delivery_id={delivery_id} "
            "AND be.kind IN ('start_uncertain','runtime_timeout','runtime_disconnect','runtime_error','no_terminal',"
            "'invocation_unresolved_recovered','fenced_mid_delivery','processes_dead','orphan_timeout_requested',"
            "'orphan_timeout_signalled','cancelled_before_invoke','operator_closed','refusal_detected','request_rejected'))")


def record_reply_proof_sql(record: str) -> str:
    """Locate a managed record's delivery by its metadata key."""
    return (f"COALESCE((SELECT {linked_reply_proof_sql('rd', record)} FROM bridge_deliveries rd "
            f"WHERE rd.delivery_id=json_extract(CASE WHEN json_valid({record}.metadata_json) THEN {record}.metadata_json END,"
            "'$.delivery_id')),'incomplete')")
