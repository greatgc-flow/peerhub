"""Incremental provider event parsing for bounded stdout capture."""
from __future__ import annotations

import json
import re
from hashlib import sha256
from collections import deque
from typing import Any, cast

from peerhub._reply_completeness import (MAX_UNKNOWN_EVENT_TYPE_CHARS as MAX_UNKNOWN_EVENT_TYPE_CHARS,
                                         MAX_UNKNOWN_EVENT_TYPES as MAX_UNKNOWN_EVENT_TYPES, REPLY_ISSUE_MESSAGES,
                                         clean_unknown_type_name)
from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.process import DEFAULT_MAX_BYTES
from peerhub.extensions.adapters.telemetry import CC_EVENT_TYPES, CX_TOOL_ITEMS, cc_main_event, cx_event_ids
from peerhub.extensions.adapters.telemetry import tool_item_event as _tool_event
from peerhub.extensions.runtime_contract import unique_json_object

MAX_EVENT_BYTES = 262_144  # 256 KB
MAX_OPEN_REPLY_ITEMS = 64
MAX_RETIRED_REPLY_ITEMS = 65_536  # settled item ids kept only as 8-byte digests (#667)
MAX_CLASSIFIED_EVENT_BYTES = 8 * 1024 * 1024  # a longer discarded record stays an unclassified gap
MAX_COMMAND_ATTEMPTS = 4096
_CC_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}")


def _cc_model_id(value: object) -> str | None:
    return value if isinstance(value, str) and _CC_MODEL_ID.fullmatch(value) else None


def _cc_refusal(text: str) -> dict[str, Any] | None:
    # A typed rate-limit error can carry a transient server throttle instead of a usage limit.
    message = re.sub(r"^(?:(?:api\s+)?error:\s*|rate_limit_error\b:?\s*)+", "", text.strip(), flags=re.IGNORECASE)
    if message.lower().startswith("server is temporarily limiting requests (not your usage limit)"):
        return None
    return common.classify_refusal_text(message) or common.classify_refusal_text(text)


class _ReplyMessages:
    """The messages of one reply, at most `max_bytes` in total.

    Nothing is dropped before the total is over the limit. Past it, the oldest messages after the first half go first,
    so the start and the end of the reply stay. The first and the newest message are always kept.
    """

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._head: list[str] = []
        self._tail: deque[tuple[str, int]] = deque()
        self._bytes = 0
        self.truncated = False
        self.evicted = False

    @property
    def texts(self) -> list[str]:
        return [*self._head, *(text for text, _ in self._tail)]

    def add(self, text: str) -> None:
        size = max(1, len(text.encode("utf-8", "replace")))
        self._bytes += size
        if not self._head or (not self._tail and self._bytes <= self._max_bytes // 2):
            self._head.append(text)
        else:
            self._tail.append((text, size))
        if self._bytes > self._max_bytes:
            self.truncated = True
            while self._bytes > self._max_bytes and len(self._tail) > 1:
                self._bytes -= self._tail.popleft()[1]
                self.evicted = True


class IncrementalEventParser:
    """Bounded incremental JSONL event parser for adapter stdout draining.

    Lines exceeding MAX_EVENT_BYTES are bounded, marked oversized, and discarded
    so that truncated JSON prefixes are never accepted as completion evidence.
    Tracks terminal completion, refusal, usage, and session candidates while draining.
    Cumulative parser state is bounded by max_bytes; if exceeded, truncated is set.
    """

    def __init__(self, kind: str, max_bytes: int = DEFAULT_MAX_BYTES, spec: common.ProviderSpec | None = None) -> None:
        self.kind = kind
        self._spec = spec  # the provider's decoder facts; shared code names no provider (R-adapter-boundary)
        self.max_bytes = max_bytes
        self.pending = bytearray()
        self.line_oversized = False
        self.oversized_count = 0
        self._tool_items = spec.tool_item_types if spec is not None else frozenset[str]()
        self._discarded: bytearray | None = None
        self._classified_oversized = 0  # discarded records that name only a tool item
        self._cx_commands: dict[str, str | tuple[str, str | None, int | None] | None] = {}
        self._cx_command_order_lost = False
        self.parser_failed = False
        self._answer_gap = False
        self._reply_issues: set[str] = set()
        self._unknown_event_types: set[str] = set()
        self._closed = False

        # cc state (bounded)
        self.cc_results: deque[dict[str, Any]] = deque(maxlen=10)
        self.cc_candidate_session_id: str | None = None
        self._cc_observed_session_id: str | None = None
        self._cc_session_id_conflict = False
        self._cc_oversized_unresolved = False
        self._cc_init_model: str | None = None
        self._cc_assistant_model: str | None = None

        # cx state (bounded)
        self.cx_candidate_thread_id: str | None = None
        self._cx_scope: dict[str, str] = {}
        self._cx_thread_conflict = False
        self._cx_oversized_unresolved = False
        self._cx_agent_messages = _ReplyMessages(max_bytes)
        self.cx_turn_completed: dict[str, Any] | None = None
        self._cx_has_completed_item = False
        self._cx_saw_progress = False
        self._cx_latest_activity_has_turn_completed = False
        self._cx_turn_started = False
        self._cx_open_reply_items: set[str] = set()
        self._cx_open_sub_agent_items: set[str] = set()
        self._cx_sub_agent_needs_reply = False
        self._cx_phases: dict[str, str] = {}
        self._cx_completions: dict[str, tuple[str, bytes]] = {}
        self._cx_retired: set[bytes] = set()
        self._cx_final_messages = _ReplyMessages(max_bytes)
        self.cx_errors: deque[str] = deque(maxlen=10)
        self.cx_denials: deque[str] = deque(maxlen=10)

        # ag state (bounded)
        self.ag_results: deque[dict[str, Any]] = deque(maxlen=10)
        self.ag_errors: deque[str] = deque(maxlen=10)
        self._ag_observed_conv_id: str | None = None
        self._ag_conv_conflict = False
        self._ag_saw_non_whitespace = False
        self._ag_invalid_top_level = False
        self._ag_raw_buf = bytearray()
        self._ag_parsed = False
        self.has_tool_calls = False
        self.background_task = False  # the run requested a background task, which a headless turn cannot wait for (#545)
        self.refusal_event: dict[str, Any] | None = None
        self.refusal_evidence_incomplete = False
        self.terminal_error_summary: str | None = None
        self.terminal_limit: dict[str, Any] | None = None
        self.has_success = False
        self.turn_attribution_lost = False
        self.saw_stdout = False

    def _note_answer_gap(self, issue: str) -> None:
        self._answer_gap = True
        if self._spec is not None and self._spec.reply_proof_uses_item_lifecycle:
            self._reply_issues.add(issue)

    def _remember_limit(self, refusal: dict[str, Any] | None) -> None:
        if refusal is not None and refusal["reason"] in ("quota_exhausted", "usage_limit"):
            self.terminal_limit = {key: refusal[key] for key in ("reason", "reset_time")}

    def _forget_limit(self) -> None:
        self.terminal_limit = None
        if self.refusal_event is not None and self.refusal_event["reason"] in ("quota_exhausted", "usage_limit"):
            self.refusal_event = None

    def terminal_limit_evidence(self) -> dict[str, Any] | None:
        if self._spec is not None and self._spec.structured_limit_errors:
            # A null diagnosis keeps raw failure excerpts from becoming limit evidence.
            ambiguous = self.turn_attribution_lost or self._cc_session_id_conflict
            return {"provider_limit": None if ambiguous else self.terminal_limit}
        return None

    def _note_unknown_type(self, name: object) -> None:
        """Record a provider type name for diagnostics; non-string names are not recorded."""
        if isinstance(name, str) and name:
            self._unknown_event_types.add(clean_unknown_type_name(name))
            if len(self._unknown_event_types) > MAX_UNKNOWN_EVENT_TYPES:
                self._unknown_event_types.discard(max(self._unknown_event_types))  # keep the bounded sorted head

    @property
    def unknown_event_types(self) -> list[str]:
        """Sorted unique type names recorded for diagnostics (bounded)."""
        return sorted(self._unknown_event_types)[:MAX_UNKNOWN_EVENT_TYPES]

    @property
    def cx_agent_messages(self) -> list[str]:
        return self._cx_agent_messages.texts

    @property
    def cc_session_ids(self) -> list[str]:
        return [self.cc_candidate_session_id] if (self.cc_candidate_session_id and not self._cc_session_id_conflict) else []

    @property
    def cx_thread_ids(self) -> list[str]:
        return [self.cx_candidate_thread_id] if (self.cx_candidate_thread_id and not self._cx_thread_conflict) else []

    @property
    def ag_invalid_top_level(self) -> bool:
        return self._ag_invalid_top_level

    @property
    def answer_loss(self) -> bool:
        """Whether the selected reply may have lost fragments during capture."""
        return bool(not self._closed or self.parser_failed or self._answer_gap or self._ag_invalid_top_level
                    or self._cc_oversized_unresolved or self._cc_session_id_conflict or self._reply_evicted
                    or self._cx_progress_only or self._cx_thread_conflict
                    or self._cx_open_reply_items or self._ag_conv_conflict or self.turn_attribution_lost)

    @property
    def reply_issue(self) -> str | None:
        """The primary loss reason for the closed item-lifecycle parser."""
        if not self._closed or self.parser_failed or self._spec is None or not self._spec.reply_proof_uses_item_lifecycle:
            return None
        issues = self._reply_issues | {
            issue for present, issue in (
                (self.turn_attribution_lost, "turn_unattributed"),
                (self._reply_evicted, "capture_gap"),
                (bool(self._cx_open_reply_items), "open_reply_item"),
                (self._cx_progress_only, "commentary_only"),
            ) if present
        }
        return next((issue for issue in REPLY_ISSUE_MESSAGES if issue in issues), None)

    @property
    def _reply_evicted(self) -> bool:
        return (self._cx_final_messages if self._cx_has_final_reply else self._cx_agent_messages).evicted

    @property
    def _cx_progress_only(self) -> bool:
        return self._cx_saw_progress and not (self._cx_has_final_reply or self.cx_agent_messages)

    @property
    def _cx_has_final_reply(self) -> bool:
        return bool(self._cx_final_messages.texts)

    @property
    def cx_final_messages(self) -> list[str]:
        return self._cx_final_messages.texts

    @property
    def truncated(self) -> bool:
        """Whether the reply messages went over max_bytes."""
        return self._cx_agent_messages.truncated or self._cx_final_messages.truncated

    def _begin_oversized(self, part: bytes) -> None:
        self.oversized_count += 1
        if self._tool_items:  # decide at the end of the record whether it names only a tool item
            self._discarded = bytearray(self.pending)
            self.pending.clear()
            self._keep_discarded(part)
        else:
            self._note_oversized()

    def _keep_discarded(self, part: bytes) -> None:
        held = self._discarded
        if held is not None and len(held) + len(part) <= MAX_CLASSIFIED_EVENT_BYTES:
            held.extend(part)
        else:
            self._discarded = None

    def _end_oversized(self, part: bytes) -> None:
        if self._tool_items:
            self._keep_discarded(part)
            held, self._discarded = self._discarded, None
            tool = _tool_event(bytes(held), self._tool_items) if held is not None else None
            if tool is None:
                self._note_oversized()
            else:
                self._classified_oversized += 1
                self._handle_event(tool, oversized=True)

    def _note_oversized(self) -> None:
        if self.kind == "cx":
            # An intact suffix can recover diagnostic text, but cannot repair a gap
            # in the selected multi-fragment answer.
            self._note_answer_gap("capture_gap")
            self._cx_oversized_unresolved = True
            self._cx_latest_activity_has_turn_completed = False
            self.cx_turn_completed = None
        elif self.kind == "cc":
            # A gap after an earlier result makes it stale; only a later intact result resolves it (#325).
            self._cc_oversized_unresolved = True
            self._cc_assistant_model = self._cc_init_model = None
        self.pending.clear()

    def _try_parse_ag(self) -> None:
        try:
            text = self._ag_raw_buf.decode("utf-8")
        except UnicodeDecodeError:
            return
        start_idx = 0
        while start_idx < len(text) and text[start_idx].isspace():
            start_idx += 1
        if start_idx >= len(text):
            return
        if text[start_idx] != "{":
            self._ag_invalid_top_level = True
            return
        try:
            obj, end_idx = json.JSONDecoder(object_pairs_hook=unique_json_object).raw_decode(text, idx=start_idx)
        except json.JSONDecodeError as exc:
            if exc.msg == "duplicate_json_key":
                self._ag_invalid_top_level = True
            return
        if not isinstance(obj, dict):
            self._ag_invalid_top_level = True
            return
        event = cast("dict[str, Any]", obj)
        is_error = event.get("is_error") in (True,) or event.get("error") not in (None, False, "", {})
        has_response = isinstance(event.get("response"), str)
        if not has_response and not is_error:
            self._ag_invalid_top_level = True
            return
        trailing = text[end_idx:]
        if trailing.strip(" \t\n\r\v\f"):
            self._ag_invalid_top_level = True
            return
        self._ag_parsed = True
        self._handle_event(event)

    def feed(self, chunk: bytes) -> None:
        if self._closed and chunk:
            self._note_answer_gap("invalid_record")
            self._closed = False
        try:
            self._feed_chunk(chunk)
        except Exception:
            self.parser_failed = True
            raise

    def _feed_chunk(self, chunk: bytes) -> None:
        if chunk.strip():
            self.saw_stdout = True
        if self.kind == "ag":
            if self._ag_invalid_top_level:
                return
            if not self._ag_saw_non_whitespace:
                stripped = chunk.lstrip()
                if stripped:
                    self._ag_saw_non_whitespace = True
                    if not stripped.startswith(b"{"):
                        self._ag_invalid_top_level = True
                        return
                    chunk = stripped
                else:
                    return
            if not self._ag_parsed:
                # Decode at most one object's worth of bytes, then check any
                # remainder as trailing whitespace rather than charging it to the object.
                room = MAX_EVENT_BYTES - len(self._ag_raw_buf)
                self._ag_raw_buf.extend(chunk[:room])
                self._try_parse_ag()
                chunk = chunk[room:]
                if chunk and not (self._ag_parsed or self._ag_invalid_top_level):
                    self.oversized_count += 1
                    self._ag_invalid_top_level = True
            if self._ag_parsed and chunk.strip():
                self._ag_invalid_top_level = True
                self.ag_results.clear()
            return
        start = 0
        n = len(chunk)
        while start < n:
            nl_pos = chunk.find(b"\n", start)
            if nl_pos != -1:
                part = chunk[start:nl_pos]
                start = nl_pos + 1
                if self.line_oversized:
                    self.line_oversized = False
                    self.pending.clear()
                    self._end_oversized(part)
                    continue
                if len(self.pending) + len(part) > MAX_EVENT_BYTES:
                    self._begin_oversized(part)
                    self._end_oversized(b"")
                    continue
                self.pending.extend(part)
                line = bytes(self.pending)
                self.pending.clear()
                self._handle_line(line)
            else:
                part = chunk[start:]
                start = n
                if self.line_oversized:
                    if self._tool_items:
                        self._keep_discarded(part)
                    continue
                if len(self.pending) + len(part) > MAX_EVENT_BYTES:
                    self.line_oversized = True
                    self._begin_oversized(part)
                else:
                    self.pending.extend(part)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.parser_failed:
            return
        if self.kind == "ag":
            if not self._ag_parsed and not self._ag_invalid_top_level:
                self._try_parse_ag()
                if not self._ag_parsed:
                    self._ag_invalid_top_level = True
            return
        if self.line_oversized:
            self.pending.clear()
            if self._tool_items:  # an unterminated record stays unclassified
                self._discarded = None
                self._note_oversized()
            return
        if self.pending:
            line = bytes(self.pending)
            self.pending.clear()
            self._handle_line(line)
        if self._cx_sub_agent_needs_reply or self._cx_open_sub_agent_items:
            self._note_answer_gap("unsupported_event")

    def _handle_line(self, line_bytes: bytes) -> None:
        try:
            line = line_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            self._answer_gap = True
            line = line_bytes.decode("utf-8", "replace").strip()
            if line.startswith("{"):
                self._note_answer_gap("invalid_record")
        if not line:
            return
        if not line.startswith("{"):
            self.refusal_evidence_incomplete = True
            self._note_answer_gap("non_json_output")
            return
        try:
            v: object = json.loads(line, object_pairs_hook=unique_json_object)
        except ValueError as exc:
            if (self._tool_items and getattr(exc, "msg", None) == "duplicate_json_key"
                    and (tool := _tool_event(line_bytes, self._tool_items))):
                self._cx_command_order_lost |= tool["item"]["type"] == "command_execution"
                self._handle_event(tool)
                return
            self.refusal_evidence_incomplete = True
            self._note_answer_gap("invalid_record")
            return
        if not isinstance(v, dict):
            self.refusal_evidence_incomplete = True
            self._note_answer_gap("invalid_record")
            return
        event = cast("dict[str, Any]", v)
        self._handle_event(event)

    def _handle_event(self, event: dict[str, Any], *, oversized: bool = False) -> None:
        if self._spec is not None and self._spec.requests_background_task(event):
            self.background_task = True
        if self.kind == "cc":
            event_type = event.get("type")
            if not cc_main_event(event):
                self.has_tool_calls = True
                return
            if self.cc_results and (event_type in ("assistant", "user", "error", "stream_event")
                                    or (event_type == "system" and event.get("subtype") == "init")):
                self.turn_attribution_lost = True
            if event.get("type") not in CC_EVENT_TYPES:
                self.refusal_evidence_incomplete = True
            if event.get("type") in ("tool_use", "tool_result"):
                self.has_tool_calls = True
            if event.get("tool_use_result"):
                self.has_tool_calls = True
            if event_type in ("user", "error"):
                self._forget_limit()
            message = event.get("message")
            if event_type == "system" and event.get("subtype") == "init":
                self._cc_init_model = _cc_model_id(event.get("model"))
            if event_type == "assistant" and isinstance(message, dict) and not event.get("error"):
                self._forget_limit()
                model = _cc_model_id(cast("dict[str, Any]", message).get("model"))
                if model is not None:
                    self._cc_assistant_model = model
            if event.get("type") in ("assistant", "user") and not isinstance(message, dict):
                self.refusal_evidence_incomplete = True
            if isinstance(message, dict):
                content = cast("dict[str, Any]", message).get("content")
                if isinstance(content, list):
                    for blk in cast("list[Any]", content):
                        if not isinstance(blk, dict) or cast("dict[str, Any]", blk).get("type") not in ("text", "thinking", "redacted_thinking"):
                            self.has_tool_calls = True
                elif not (event.get("type") == "user" and isinstance(content, str)):
                    self.refusal_evidence_incomplete = True
            if event.get("type") == "assistant" and isinstance(event.get("error"), str) and event.get("error"):
                err_code = str(event["error"])
                msg_texts: list[str] = []
                if isinstance(message, dict) and isinstance(cast("dict[str, Any]", message).get("content"), list):
                    for blk in cast("list[Any]", cast("dict[str, Any]", message)["content"]):
                        if isinstance(blk, dict) and cast("dict[str, Any]", blk).get("type") == "text":
                            txt = cast("dict[str, Any]", blk).get("text")
                            if isinstance(txt, str) and txt.strip():
                                msg_texts.append(txt.strip())
                error_text = " ".join(msg_texts)
                self.terminal_error_summary = f"{err_code}: {error_text}" if error_text else err_code
                self._forget_limit()
                if err_code in ("rate_limit", "rate_limit_error"):
                    self._remember_limit(_cc_refusal(error_text))
            if event.get("type") == "stream_event":
                partial = event.get("event")
                if not isinstance(partial, dict):
                    self.refusal_evidence_incomplete = True
                else:
                    partial = cast("dict[str, Any]", partial)
                    if partial.get("type") == "content_block_start":
                        block = partial.get("content_block")
                        if not isinstance(block, dict) or cast("dict[str, Any]", block).get("type") not in ("text", "thinking", "redacted_thinking"):
                            self.has_tool_calls = True
                    elif partial.get("type") == "content_block_delta":
                        delta = partial.get("delta")
                        if not isinstance(delta, dict) or cast("dict[str, Any]", delta).get("type") not in ("text_delta", "thinking_delta", "signature_delta"):
                            self.has_tool_calls = True
                    elif partial.get("type") not in ("message_start", "message_delta", "message_stop", "content_block_stop"):
                        self.refusal_evidence_incomplete = True
            if event.get("type") == "result":
                if self.cc_results:
                    self.turn_attribution_lost = True
                self._cc_oversized_unresolved = False
                self.cc_results.append(event)
                if event.get("stop_reason") in ("max_tokens", "max_output_tokens", "model_context_window_exceeded", "refusal"):
                    self._answer_gap = True
                self.has_success = event.get("is_error") is False and event.get("subtype", "success") == "success"
                if self.has_success:
                    self._forget_limit()
                    self.cc_candidate_session_id = common.session_id(event.get("session_id"))
            if event.get("type") in ("error", "result") and (event.get("is_error") is True or event.get("type") == "error"):
                err_obj = cast("dict[str, Any]", event.get("error")) if isinstance(event.get("error"), dict) else {}
                candidates: list[Any] = [f"{err_obj.get('type', '')} {err_obj.get('message', '')}",
                                         err_obj.get("message"), event.get("result")]
                if event.get("type") == "error":
                    candidates.append(event.get("message"))
                errors = event.get("errors")
                if isinstance(errors, list):
                    candidates.extend(cast("list[Any]", errors))
                if any(isinstance(candidate, str) and candidate.strip() for candidate in candidates):
                    self._forget_limit()
                for candidate in candidates:
                    if isinstance(candidate, str):
                        if candidate.strip():
                            self.terminal_error_summary = candidate.strip()
                        r = _cc_refusal(candidate)
                        self._remember_limit(r)
                        if r is not None and self.refusal_event is None:
                            self.refusal_event = r
            if "session_id" in event:
                sid = common.session_id(event.get("session_id"))
                if sid is not None:
                    if self._cc_observed_session_id is None:
                        self._cc_observed_session_id = sid
                    elif self._cc_observed_session_id != sid:
                        self._cc_session_id_conflict = True
                else:
                    self._cc_session_id_conflict = True
        elif self.kind == "cx":
            ev_type = event.get("type")
            for field in ("thread_id", "turn_id"):
                for value in cx_event_ids(event, field):
                    identity = common.session_id(value)
                    if identity is None or self._cx_scope.setdefault(field, identity) != identity:
                        self._cx_thread_conflict = True
                        self.turn_attribution_lost = True
            item = event.get("item") if ev_type in ("item.started", "item.updated", "item.completed") else None
            item_type = cast("dict[str, Any]", item).get("type") if isinstance(item, dict) else None
            is_pre_turn_error_notice = (
                ev_type in ("item.started", "item.updated", "item.completed")
                and item_type == "error" and not self._cx_turn_started
            )
            if ev_type == "turn.started" or (
                ev_type in ("item.started", "item.updated", "item.completed") and not is_pre_turn_error_notice
            ):
                if self._cx_latest_activity_has_turn_completed or (ev_type == "turn.started" and self._cx_turn_started):
                    self.turn_attribution_lost = True
                self._cx_turn_started = True
                self._cx_latest_activity_has_turn_completed = False
                self.cx_turn_completed = None
                if item_type != "error":
                    self._forget_limit()
            if ev_type not in ("thread.started", "turn.started", "turn.completed", "turn.failed", "error",
                               "item.started", "item.updated", "item.completed"):
                self.refusal_evidence_incomplete = True
                self._note_answer_gap("unsupported_event")
                self._note_unknown_type(ev_type)
            if ev_type in ("item.started", "item.updated", "item.completed"):
                if item_type == "command_execution":
                    self._cx_command(ev_type, cast("dict[str, Any]", item), oversized)
                if not isinstance(item_type, str):
                    self.refusal_evidence_incomplete = True
                    self._note_answer_gap("invalid_reply_item")
                elif item_type not in ("agent_message", "reasoning", "error"):
                    # Unknown future items cannot establish absence of execution.
                    self.has_tool_calls = True
                    if item_type not in CX_TOOL_ITEMS:
                        self._note_unknown_type(f"item:{item_type}")
                        if item_type == "sub_agent_activity":
                            self._cx_sub_agent_activity(cast("dict[str, Any]", item), ev_type == "item.completed")
                        else:
                            self._note_answer_gap("unsupported_event")
                elif item_type == "agent_message":
                    self._cx_reply_item(cast(dict[str, Any], item), ev_type == "item.completed")
            if ev_type == "thread.started":
                if self._cx_turn_started or self.cx_candidate_thread_id is not None:
                    self.turn_attribution_lost = True
                self.cx_candidate_thread_id = common.session_id(event.get("thread_id"))
            elif ev_type in ("turn.failed", "error"):
                msg = event.get("message")
                if not msg and isinstance(event.get("error"), dict):
                    msg = cast("dict[str, Any]", event["error"]).get("message")
                # A retry notice (the provider's own spec decides) is progress, not a failure: only a later failure or a
                # missing completion makes the run fail; the failure inside it is still read as a possible refusal.
                notice = self._spec.retry_notice(msg) if ev_type == "error" and self._spec is not None and isinstance(msg, str) else None
                if notice is None:
                    self.cx_errors.append(str(ev_type))
                if isinstance(msg, str):
                    if msg.strip():
                        self.terminal_error_summary = msg.strip()
                    r = common.classify_refusal_text(msg if notice is None else notice)
                    if notice is None and msg.strip():
                        # A bare turn.failed preserves the preceding error from this turn.
                        self._forget_limit()
                        self._remember_limit(r)
                    if r is not None and not self.has_tool_calls and not self.refusal_event:
                        self.refusal_event = r
            elif ev_type == "item.completed":
                item = event.get("item")
                if isinstance(item, dict):
                    self._cx_has_completed_item = True
                    if self._spec is not None and (denial := self._spec.tool_denial(cast(dict[str, Any], item))):
                        self.cx_denials.append(denial)
            elif ev_type == "turn.completed":
                self._forget_limit()
                if self._cx_latest_activity_has_turn_completed:
                    self.turn_attribution_lost = True
                self.has_success = not self._cx_thread_conflict
                self.cx_turn_completed = event
                self._cx_latest_activity_has_turn_completed = True
        elif self.kind == "ag":
            if event.get("tool_calls") or event.get("tool_use"):
                self.has_tool_calls = True
            if self._ag_invalid_top_level:
                return
            if len(self.ag_results) >= 1:
                self._ag_invalid_top_level = True
                self.ag_results.clear()
                self._ag_observed_conv_id = None
                return
            if "conversation_id" in event:
                cid = common.session_id(event.get("conversation_id"))
                if cid is not None:
                    if self._ag_observed_conv_id is None:
                        self._ag_observed_conv_id = cid
                    elif self._ag_observed_conv_id != cid:
                        self._ag_conv_conflict = True
                else:
                    self._ag_conv_conflict = True
            if isinstance(event.get("response"), str):
                self.ag_results.append(event)
            if event.get("is_error") in (True,) or event.get("error") not in (None, False, "", {}):
                self.ag_errors.append("error")
                err_val = event.get("error") or event.get("message")
                if isinstance(err_val, str) and err_val.strip():
                    self.terminal_error_summary = err_val.strip()

    def _cx_command(self, event: str, item: dict[str, Any], oversized: bool) -> None:
        if self._cx_command_order_lost or self._spec is None:
            return
        attempts = self._cx_commands
        item_id = common.session_id(item.get("id"))
        if item_id is None:
            self._cx_command_order_lost = True
        elif event == "item.started":
            if (item_id in attempts or len(attempts) >= MAX_COMMAND_ATTEMPTS
                    or item.get("status") != "in_progress" or item.get("exit_code") is not None):
                self._cx_command_order_lost = True
            else:
                attempts[item_id] = None
        elif item_id not in attempts:
            self._cx_command_order_lost = True
        elif event == "item.updated":
            if attempts[item_id] not in (None, "running"):
                self._cx_command_order_lost = True
            elif oversized or (item.get("status") == "in_progress" and item.get("aggregated_output")):
                attempts[item_id] = "running"
        elif event == "item.completed":
            raw_code, raw_status = item.get("exit_code"), item.get("status")
            code = raw_code if type(raw_code) is int and -(2**31) <= raw_code < 2**32 else None
            status = raw_status if raw_status in ("completed", "failed") else None
            launched = oversized or (code is not None and code != -1 and status is not None)
            state = "launch" if launched else self._spec.command_start_failure(item) or "unresolved"
            prior = attempts[item_id]
            completed = (state, status, code)
            if prior not in (None, completed) and not (prior == "running" and state in ("launch", "unresolved")):
                self._cx_command_order_lost = True
            attempts[item_id] = completed

    def sandbox_start_failure(self) -> str | None:
        if (self.cx_turn_completed is None or self.turn_attribution_lost or self.parser_failed
                or self._answer_gap or self.refusal_evidence_incomplete or self._cx_command_order_lost or self._spec is None):
            return None
        causes: list[str] = []
        for attempt in reversed(self._cx_commands.values()):
            if not isinstance(attempt, tuple) or attempt[0] in ("launch", "unresolved"):
                break
            if attempt[0] != "neutral":
                causes.append(attempt[0])
        if len(causes) >= 2:
            preferred = self._spec.preferred_command_start_failure
            return preferred if preferred in causes else causes[0]
        return None

    def _cx_sub_agent_activity(self, item: dict[str, Any], completed: bool) -> None:
        self.refusal_evidence_incomplete = True
        self._cx_sub_agent_needs_reply = True
        item_id = common.session_id(item.get("id"))
        if item_id is None:
            self._note_answer_gap("unsupported_event")
        elif completed:
            self._cx_open_sub_agent_items.discard(item_id)
        elif item_id in self._cx_open_sub_agent_items or len(self._cx_open_sub_agent_items) < MAX_OPEN_REPLY_ITEMS:
            self._cx_open_sub_agent_items.add(item_id)
        else:
            self._note_answer_gap("unsupported_event")

    def _cx_reply_item(self, item: dict[str, Any], completed: bool) -> None:
        explicit = item.get("phase")
        phase = common.reply_phase(explicit)
        item_id = common.session_id(item.get("id"))
        if phase == "unknown":
            self._note_answer_gap("unsupported_event")
            self._note_unknown_type(f"phase:{explicit if isinstance(explicit, str) else 'non-string'}")
            return
        if item_id is None and item.get("id") is not None:
            self._note_answer_gap("invalid_reply_item")
            return
        if item_id is not None:
            prior = self._cx_phases.get(item_id)
            if prior is None and self._cx_retired and self._retired_key(item_id) in self._cx_retired:
                self._note_answer_gap("invalid_reply_item")  # its earlier text can no longer be compared
                return
            if prior is None and len(self._cx_phases) >= MAX_OPEN_REPLY_ITEMS and not self._retire_settled_item():
                self._note_answer_gap("capture_gap")
                return
            if prior not in (None, "") and explicit is not None and explicit != prior:
                self._note_answer_gap("invalid_reply_item")
                return
            if explicit is None and prior:
                phase = common.reply_phase(prior)
            self._cx_phases[item_id] = str(explicit) if explicit is not None else (prior or "")
            if completed or phase == "progress":
                self._cx_open_reply_items.discard(item_id)
            else:
                if item_id in self._cx_completions:
                    self._note_answer_gap("invalid_reply_item")
                self._cx_open_reply_items.add(item_id)
        elif not completed and phase != "progress":
            self._note_answer_gap("invalid_reply_item")
        if phase == "progress":
            self._cx_saw_progress = True
        if not completed:
            return
        text = item.get("text")
        if not isinstance(text, str):
            self._note_answer_gap("invalid_reply_item")
            return
        if item_id is not None:
            value = (phase, sha256(text.encode("utf-8", "surrogatepass")).digest())
            previous = self._cx_completions.setdefault(item_id, value)
            if previous is not value:
                if previous != value:
                    self._note_answer_gap("invalid_reply_item")
                return
        if phase != "progress":
            self._cx_oversized_unresolved = False
            if self._cx_sub_agent_needs_reply and (phase == "final" or not self._cx_has_final_reply) and text.strip():
                self._cx_sub_agent_needs_reply = False
            if phase == "final":
                self._cx_final_messages.add(text)
            else:
                self._cx_agent_messages.add(text)

    @staticmethod
    def _retired_key(item_id: str) -> bytes:
        return sha256(item_id.encode("utf-8", "surrogatepass")).digest()[:8]

    def _retire_settled_item(self) -> bool:
        """Free the oldest settled item so a long run's many progress messages stay bounded, not a gap (#667)."""
        if len(self._cx_retired) >= MAX_RETIRED_REPLY_ITEMS:
            return False
        oldest = next((key for key in self._cx_phases if key not in self._cx_open_reply_items), None)
        if oldest is None:
            return False
        self._cx_retired.add(self._retired_key(oldest))
        del self._cx_phases[oldest]
        self._cx_completions.pop(oldest, None)
        return True

    def parse(self) -> str:
        if self.parser_failed:
            raise ValueError("parser failure encountered; outcome indeterminate")
        if self.oversized_count > 0 and (
            self.kind not in ("cx", "cc")
            or (self.kind == "cx" and self._cx_oversized_unresolved)
            or (self.kind == "cc" and self._cc_oversized_unresolved)
        ):
            raise ValueError(f"oversized event encountered ({self.oversized_count} record(s)); outcome indeterminate")
        if self.kind == "cc":
            if not self.cc_results:
                raise ValueError("no result record in cc output")
            r = self.cc_results[-1]
            if r.get("is_error") is not False:
                raise ValueError("cc result is not explicitly is_error=false")
            if r.get("subtype", "success") != "success":
                raise ValueError(f"cc result subtype {r.get('subtype')!r} is not success")
            if not isinstance(r.get("result"), str):
                raise ValueError("cc result is not text")
            return cast(str, r["result"])
        elif self.kind == "cx":
            if self._cx_thread_conflict:
                raise ValueError("cx output has conflicting thread or turn identity")
            if self.cx_errors:
                raise ValueError(f"cx reported {self.cx_errors[-1]}")
            if not self._cx_latest_activity_has_turn_completed:
                raise ValueError("cx output has no turn.completed after the latest activity (incomplete)")
            if not self._cx_has_completed_item:
                raise ValueError("no agent_message in cx output")
            return common.join_reply_fragments(self.cx_final_messages, self.cx_agent_messages)
        elif self.kind == "ag":
            if self._ag_invalid_top_level:
                raise ValueError("ag output is not a well-formed top-level object")
            if self.ag_errors:
                raise ValueError("ag reported an error")
            if not self.ag_results or len(self.ag_results) != 1:
                raise ValueError("no flat JSON response in ag output")
            r = self.ag_results[0]
            if r.get("is_error") not in (None, False) or r.get("error") not in (None, False, "", {}):
                raise ValueError("ag reported an error")
            return cast(str, r["response"])
        raise ValueError(f"unknown provider kind {self.kind}")

    def _oversized_blocks_metadata(self) -> bool:
        if self.kind == "cc":
            return self._cc_oversized_unresolved
        return self.oversized_count > self._classified_oversized  # a tool record carries no session or usage field

    def cc_answering_model(self) -> str | None:
        if (not self.has_success or not self.cc_results or self.parser_failed or self.turn_attribution_lost
                or self._cc_session_id_conflict or self._cc_oversized_unresolved):
            return None
        result = self.cc_results[-1]
        model = self._cc_assistant_model or _cc_model_id(result.get("model"))
        if model is not None:
            return model
        # Turn-local usage takes precedence over the cumulative result map on resume.
        for key in ("model_usage_since_last_result", "modelUsage"):
            usage: object = result.get(key)
            if isinstance(usage, dict) and usage:
                models = cast("dict[str, object]", usage)
                return _cc_model_id(next(iter(models))) if len(models) == 1 else None
        return self._cc_init_model

    def parse_usage(self) -> dict[str, int] | None:
        if self.parser_failed or self._oversized_blocks_metadata() or self.turn_attribution_lost:
            return None
        if self.kind == "cc":
            if self._cc_session_id_conflict:
                return None
            usage = self.cc_results[-1].get("usage") if self.cc_results else None
            counters = common.usage_fields(
                usage, {"input_tokens": "input_tokens", "cached_input_tokens": "cache_read_input_tokens",
                        "cache_write_tokens": "cache_creation_input_tokens", "output_tokens": "output_tokens"})
            if counters is not None:
                if all(key in counters for key in ("input_tokens", "cached_input_tokens", "cache_write_tokens")):
                    counters["input_tokens"] += counters["cached_input_tokens"] + counters["cache_write_tokens"]
                else:
                    counters.pop("input_tokens", None)
            return counters or None
        elif self.kind == "cx":
            if self._cx_thread_conflict:
                return None
            usage = self.cx_turn_completed.get("usage") if self.cx_turn_completed else None
            return common.usage_fields(usage,
                                       {"input_tokens": "input_tokens", "cached_input_tokens": "cached_input_tokens",
                                        "cache_write_tokens": "cache_write_input_tokens", "output_tokens": "output_tokens"})
        elif self.kind == "ag":
            if self._ag_invalid_top_level or self._ag_conv_conflict or not self.ag_results or len(self.ag_results) != 1:
                return None
            return common.usage_fields(self.ag_results[0].get("usage"),
                                       {"input_tokens": "input_tokens", "cached_input_tokens": "cache_read_tokens",
                                        "output_tokens": "output_tokens"})
        return None


    def parse_session_id(self) -> str | None:
        if self.parser_failed or self._oversized_blocks_metadata():
            return None
        if self.kind == "cc":
            if self._cc_session_id_conflict or not self.cc_candidate_session_id:
                return None
            if self._cc_observed_session_id is not None and self.cc_candidate_session_id != self._cc_observed_session_id:
                return None
            return self.cc_candidate_session_id
        elif self.kind == "cx":
            if self._cx_thread_conflict or not self.cx_candidate_thread_id:
                return None
            return self.cx_candidate_thread_id
        elif self.kind == "ag":
            if self._ag_invalid_top_level or self._ag_conv_conflict or not self.ag_results or len(self.ag_results) != 1:
                return None
            cand = common.session_id(self.ag_results[0].get("conversation_id"))
            if cand is None or (self._ag_observed_conv_id is not None and cand != self._ag_observed_conv_id):
                return None
            return cand
        return None


def parse_provider_events(spec: common.ProviderSpec, stdout: str | bytes) -> IncrementalEventParser:
    """Parse output that was captured whole: a reply is never longer than the events that carry it."""
    raw = stdout.encode("utf-8", "surrogatepass") if isinstance(stdout, str) else stdout
    parser = IncrementalEventParser(spec.kind, max_bytes=len(raw), spec=spec)
    parser.feed(raw)
    parser.close()
    return parser


def parse_event_reply(spec: common.ProviderSpec, stdout: str) -> str:
    return parse_provider_events(spec, stdout).parse()
