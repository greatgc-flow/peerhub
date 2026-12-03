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
    | Final and fallback buffers | The selected buffer retained every fragment. |
    | Oversized records | Discard in a multi-fragment answer leaves a gap. An intact authoritative single result can supersede an earlier event. |
    | Stdout cap | An intact reply must be recovered by the incremental parser. |
    | Stderr and live display | Caps and previews do not cut the authoritative reply. Plain output suppresses the settled text only if the display delivered the same text. |
    | Malformed, partial or invalid UTF-8 records | An unclassified gap defeats proof. |
    | Parser reset or feed after close | A discontinuous parse cannot prove completeness. |
    | Multiple turns or missing completion | Require one unambiguous completed answer and no unfinished fragments. |
    | API response | Require a successful complete outcome and unambiguous text blocks. |
    | Output transformations | Masking replaces secrets explicitly. Display slicing never supplies the stored body. |

    | Consumer | Reply policy |
    | --- | --- |
    | Ledger materialization | Attach the terminal proof to the immutable response Record. |
    | Record read and exact locator | Expose proof and an omission marker for a reply without verification. |
    | Catch-up and chained delivery | Budget and inject omission markers. Unverified responses cannot start a chained delivery. |
    | Ask plain, final-only and diagnostic JSON | Replay an exact unverified stored reply with a visible indicator. Omit known incomplete text. |
    | Compact and response files | Require current proof and attribution. Never replace a file with an unverified reply. |
    | Batch and review receipts | Require proof for completion or a verdict, including after store recovery. |
    | Monitor open and reply metrics | Open only shows prompts. Metrics require proof to count a reply as usable. |
    | MCP record reads and stream resources | Show the same omission marker and verification as record read. |
    | Search | Index and show reply text only with current proof, including for hits in old indexes. |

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
