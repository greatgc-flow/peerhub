"""Reply evidence shared by record views, delivery, and provider adapters."""
from __future__ import annotations

from typing import Literal, Mapping


REPLY_COMPLETENESS_VERSION = 3
REPLY_EVIDENCE_KEYS = ("reply_complete", "reply_completeness_version")
ReplyVerification = Literal["complete", "incomplete", "unverified"]
REPLY_OMISSION = {
    "incomplete": "[Incomplete reply omitted]",
    "unverified": "[Unverified reply omitted]",
}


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
    | Terminal events and API response | Require the last completed turn, a successful complete outcome and unambiguous answer text. |
    | Output transformations | Masking replaces secrets explicitly. Display slicing never supplies the stored body. |

    | Consumer | Reply policy |
    | --- | --- |
    | Ledger materialization | Reject contradictory success and error. Attach terminal proof to the exact immutable response Record. |
    | Record read and exact locator | Expose proof and an omission marker for a reply without verification. |
    | Catch-up and chained delivery | Budget and inject omission markers. Unverified responses cannot start a chained delivery. |
    | Ask plain, final-only and diagnostic JSON | Verify linkage and stored bytes, including after interrupted materialization. Exact historical replies display with an unverified indicator. |
    | Compact and response files | Require current proof and attribution. Never replace a file with an unverified reply. |
    | Batch and review receipts | Require scheduled-task attribution, a complete envelope or a settled disposition, and independent lifecycle evidence. Preserve timeout confirmation and require inspection for ambiguous review syntax. |
    | Monitor activity, open and reply metrics | Guard input and outcome previews. Open shows prompts. Preserve recorded failure causes and require proof for usable replies. |
    | MCP record reads and stream resources | Show the same omission marker and verification as record read. |
    | Search | Remove old response entries before matching or ranking. Rebuild authored and verified responses from authoritative records. |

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


def reply_record_omission(kind: object, metadata: Mapping[str, object]) -> dict[str, str]:
    """A Bridge-managed reply needs proof. Explicitly authored records retain their ordinary semantics."""
    if kind != "response" or not ("delivery_id" in metadata or any(key in metadata for key in REPLY_EVIDENCE_KEYS)):
        return {}
    state = reply_verification(metadata)
    return {"reply_verification": state, "body": REPLY_OMISSION[state]} if state != "complete" else {}
