"""Incremental provider event parsing for bounded stdout capture."""
from __future__ import annotations

import codecs
import json
import re
from hashlib import sha256
from collections import deque
from typing import Any, cast

from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.process import DEFAULT_MAX_BYTES
from peerhub.extensions.adapters.telemetry import CC_EVENT_TYPES, cc_main_event, cx_event_ids
from peerhub.extensions.runtime_contract import unique_json_object

MAX_EVENT_BYTES = 262_144  # 256 KB
MAX_OPEN_REPLY_ITEMS = 64
_CX_TOOL_ITEMS = frozenset({"command_execution", "file_change", "mcp_tool_call", "web_search", "todo_list",
                            "collab_tool_call", "dynamic_tool_call"})
_CX_ITEM_EVENTS = (b"item.started", b"item.updated", b"item.completed")
_STRING_STOP = re.compile(rb'["\\]')
_SCALAR = re.compile(rb"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null")
_SCALAR_BYTES = frozenset(b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.+-")
_SCAN_CAP = 64  # longest key or selector the scan keeps
_SCAN_DEPTH = 64
_BAD = b"\x00"  # a selector reading that is not plain text


class _CxLineScan:
    """Read the keys of one cx record that the parser cannot keep, without keeping its body (#642).

    A record qualifies as a tool item event only if it is one valid UTF-8 JSON object, and every top-level
    and item-level reading agrees. That means type and item only at the top, no scope field in the item,
    and plain unescaped keys and selectors. Anything else stays an unclassified gap.
    """

    def __init__(self) -> None:
        self.ok, self.done, self.started = True, False, False
        self.frames: list[list[Any]] = []  # [is_object, role, state, key]
        self.in_string = self.escape = self.escaped = self.is_key = False
        self.capture: str | None = None
        self.buf, self.scalar = bytearray(), bytearray()
        self.keys: dict[str, list[bytes | None]] = {"top": [], "item": []}
        self.types: dict[str, list[bytes]] = {"top": [], "item": []}
        self.items: list[bool] = []
        self.utf8 = codecs.getincrementaldecoder("utf-8")()

    def feed(self, data: bytes) -> None:
        try:
            self.utf8.decode(data)
        except UnicodeDecodeError:
            self.ok = False
        i, n = 0, len(data)
        while i < n and self.ok:
            if self.in_string:
                if self.escape:
                    self.escape, i = False, i + 1
                    continue
                match = _STRING_STOP.search(data, i)
                j = match.start() if match else n
                if self.capture is not None and len(self.buf) <= _SCAN_CAP:
                    self.buf += data[i:min(j, i + _SCAN_CAP + 1)]
                if match is None:
                    break
                if data[j] == 0x5C:
                    self.escaped = self.escape = True
                else:
                    self.in_string = False
                    self._end_string()
                i = j + 1
                continue
            byte = data[i]
            i += 1
            if byte in _SCALAR_BYTES:
                if not self.scalar:
                    self._begin_value(b"0")
                self.scalar.append(byte)
                self.ok = self.ok and len(self.scalar) <= _SCAN_CAP
                continue
            if self.scalar:
                self._end_scalar()
            if byte in b" \t\r\n" or not self.ok:
                continue
            self._structural(byte)

    def _structural(self, byte: int) -> None:
        frame = self.frames[-1] if self.frames else None
        if byte == 0x22:  # a key or a string value starts
            if frame is not None and frame[0] and frame[2] in ("open", "key"):
                frame[2], self.is_key = "colon", True
                self.capture = frame[1]
            else:
                self._begin_value(b'"')
                self.is_key = False
            self.in_string, self.escaped = True, False
            self.buf.clear()
        elif byte in b"{[":
            self._begin_value(bytes([byte]))
            role = "top" if frame is None else "item" if frame[1] == "top" and frame[3] == b"item" and byte == 0x7B else None
            if role == "item":
                self.items[-1] = True
            self.frames.append([byte == 0x7B, role, "open", None])
            self.ok = self.ok and len(self.frames) <= _SCAN_DEPTH
        elif byte in b"}]" and frame is not None and frame[0] == (byte == 0x7D) and frame[2] in ("open", "next"):
            self.frames.pop()
            self._value_done()
        elif byte == 0x3A and frame is not None and frame[2] == "colon":
            frame[2] = "value"
        elif byte == 0x2C and frame is not None and frame[2] == "next":
            frame[2] = "key" if frame[0] else "value"
        else:
            self.ok = False

    def _begin_value(self, kind: bytes) -> None:
        frame = self.frames[-1] if self.frames else None
        self.capture = None
        if frame is None:  # the record is exactly one object
            self.ok = self.ok and not self.started and kind == b"{"
            self.started = True
            return
        if frame[2] not in (("value",) if frame[0] else ("open", "value")):
            self.ok = False
            return
        role, key = frame[1], frame[3]
        if role is not None and key == b"type":
            if kind == b'"':
                self.capture = role
            else:
                self.types[role].append(_BAD)
        if role == "top" and key == b"item":
            self.items.append(False)  # replaced when the value is an object

    def _end_string(self) -> None:
        frame, text = self.frames[-1], bytes(self.buf)
        plain = not self.escaped and len(text) <= _SCAN_CAP
        if self.is_key:
            frame[3] = text if plain else None
            if frame[1] is not None:
                self.ok = self.ok and not self.escaped
                self.keys[frame[1]].append(frame[3])
        elif self.capture is not None:
            self.types[self.capture].append(text if plain else _BAD)
        self.capture = None
        if not self.is_key:
            self._value_done()

    def _end_scalar(self) -> None:
        self.ok = self.ok and _SCALAR.fullmatch(self.scalar) is not None
        self.scalar.clear()
        self._value_done()

    def _value_done(self) -> None:
        if not self.frames:
            self.done = True
            return
        self.frames[-1][2] = "next"

    def event(self) -> dict[str, Any] | None:
        """Return the tool item event the whole record names, or None when any reading is ambiguous."""
        if self.scalar:
            self._end_scalar()
        try:
            self.utf8.decode(b"", final=True)
        except UnicodeDecodeError:
            return None
        if not (self.ok and self.done and not self.in_string and not self.frames):
            return None
        events, kinds = self.types["top"], self.types["item"]
        if set(self.keys["top"]) != {b"type", b"item"} or self.items != [True]:
            return None
        if {b"thread_id", b"turn_id"} & set(self.keys["item"]) or not kinds:
            return None
        if any(value != events[0] for value in events) or any(value != kinds[0] for value in kinds):
            return None
        kind = kinds[0].decode("ascii", "replace")
        if events[0] not in _CX_ITEM_EVENTS or kind not in _CX_TOOL_ITEMS:
            return None
        return {"type": events[0].decode(), "item": {"type": kind}}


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
        self._cx_line_scan: _CxLineScan | None = None
        self._cx_unclassified_oversized = 0
        self.truncated = False
        self.parser_failed = False
        self._answer_gap = False
        self._closed = False

        # cc state (bounded)
        self.cc_results: deque[dict[str, Any]] = deque(maxlen=10)
        self.cc_candidate_session_id: str | None = None
        self._cc_observed_session_id: str | None = None
        self._cc_session_id_conflict = False
        self._cc_oversized_unresolved = False

        # cx state (bounded)
        self.cx_candidate_thread_id: str | None = None
        self._cx_scope: dict[str, str] = {}
        self._cx_thread_conflict = False
        self._cx_oversized_unresolved = False
        self._cx_agent_messages_head: list[str] = []
        self._cx_agent_messages_tail: deque[str] = deque()
        self._cx_head_bytes: int = 0
        self._cx_tail_bytes: int = 0
        self._cx_agent_evicted = False
        self.cx_turn_completed: dict[str, Any] | None = None
        self._cx_has_completed_item = False
        self._cx_saw_progress = False
        self._cx_latest_activity_has_turn_completed = False
        self._cx_turn_started = False
        self._cx_open_reply_items: set[str] = set()
        self._cx_phases: dict[str, str] = {}
        self._cx_completions: dict[str, tuple[str, bytes]] = {}
        self._cx_final_messages_head: list[str] = []
        self._cx_final_messages_tail: deque[str] = deque()
        self._cx_final_head_bytes: int = 0
        self._cx_final_tail_bytes: int = 0
        self._cx_final_tail_started = False
        self._cx_final_evicted = False
        self.cx_errors: deque[str] = deque(maxlen=10)
        self._cx_tail_started = False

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
        self.has_success = False
        self.turn_attribution_lost = False
        self.saw_stdout = False

    @property
    def cx_agent_messages(self) -> list[str]:
        return self._cx_agent_messages_head + list(self._cx_agent_messages_tail)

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
        evicted = self._cx_final_evicted if self._cx_has_final_reply else self._cx_agent_evicted
        progress_only = self._cx_saw_progress and not (self._cx_has_final_reply or self.cx_agent_messages)
        return bool(not self._closed or self.parser_failed or self._answer_gap or self._ag_invalid_top_level
                    or self._cc_oversized_unresolved or self._cc_session_id_conflict or evicted or progress_only or self._cx_thread_conflict
                    or self._cx_open_reply_items or self._ag_conv_conflict or self.turn_attribution_lost)

    @property
    def _cx_has_final_reply(self) -> bool:
        return bool(self._cx_final_messages_head or self._cx_final_tail_started)

    def _add_cx_agent_message(self, text: str) -> None:
        text_bytes = max(1, len(text.encode("utf-8", "replace")))
        head_limit = max(0, self.max_bytes // 2)
        tail_limit = max(0, self.max_bytes - head_limit)
        if not self._cx_tail_started and self._cx_head_bytes + text_bytes <= head_limit:
            self._cx_agent_messages_head.append(text)
            self._cx_head_bytes += text_bytes
        elif not self._cx_tail_started and not self._cx_agent_messages_head and head_limit > 0:
            self._cx_agent_messages_head.append(text)
            self._cx_head_bytes += text_bytes
            if self._cx_head_bytes > head_limit:
                self.truncated = True
                self._cx_tail_started = True
        else:
            self.truncated = True
            self._cx_tail_started = True
            if tail_limit > 0:
                self._cx_agent_messages_tail.append(text)
                self._cx_tail_bytes += text_bytes
                while self._cx_tail_bytes > tail_limit and len(self._cx_agent_messages_tail) > 1:
                    popped = self._cx_agent_messages_tail.popleft()
                    self._cx_tail_bytes -= max(1, len(popped.encode("utf-8", "replace")))
                    self._cx_agent_evicted = True
            else:
                self._cx_agent_evicted = True

    @property
    def cx_final_messages(self) -> list[str]:
        return self._cx_final_messages_head + list(self._cx_final_messages_tail)

    def _add_cx_final_message(self, text: str) -> None:
        text_bytes = max(1, len(text.encode("utf-8", "replace")))
        head_limit = max(0, self.max_bytes // 2)
        tail_limit = max(0, self.max_bytes - head_limit)
        if not self._cx_final_tail_started and self._cx_final_head_bytes + text_bytes <= head_limit:
            self._cx_final_messages_head.append(text)
            self._cx_final_head_bytes += text_bytes
        elif not self._cx_final_tail_started and not self._cx_final_messages_head and head_limit > 0:
            self._cx_final_messages_head.append(text)
            self._cx_final_head_bytes += text_bytes
            if self._cx_final_head_bytes > head_limit:
                self.truncated = True
                self._cx_final_tail_started = True
        else:
            self.truncated = True
            self._cx_final_tail_started = True
            if tail_limit > 0:
                self._cx_final_messages_tail.append(text)
                self._cx_final_tail_bytes += text_bytes
                while self._cx_final_tail_bytes > tail_limit and len(self._cx_final_messages_tail) > 1:
                    popped = self._cx_final_messages_tail.popleft()
                    self._cx_final_tail_bytes -= max(1, len(popped.encode("utf-8", "replace")))
                    self._cx_final_evicted = True
            else:
                self._cx_final_evicted = True

    def _begin_oversized(self, part: bytes) -> None:
        self.oversized_count += 1
        if self.kind == "cx":  # decide at the end of the record whether it names only a tool item
            self._cx_line_scan = _CxLineScan()
            self._cx_line_scan.feed(bytes(self.pending))
            self._cx_line_scan.feed(part)
            self.pending.clear()
        else:
            self._note_oversized()

    def _end_oversized(self, part: bytes) -> None:
        scan, self._cx_line_scan = self._cx_line_scan, None
        if scan is not None:
            scan.feed(part)
            tool = scan.event()
            if tool is None:
                self._note_oversized()
            else:
                self._handle_event(tool)

    def _note_oversized(self) -> None:
        if self.kind == "cx":
            self._cx_unclassified_oversized += 1
            # An intact suffix can recover diagnostic text, but cannot repair a gap
            # in the selected multi-fragment answer.
            self._answer_gap = True
            self._cx_oversized_unresolved = True
            self._cx_latest_activity_has_turn_completed = False
            self.cx_turn_completed = None
        elif self.kind == "cc":
            # A gap after an earlier result makes it stale; only a later intact result resolves it (#325).
            self._cc_oversized_unresolved = True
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
            self._answer_gap = True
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
                    if self._cx_line_scan is not None:
                        self._cx_line_scan.feed(part)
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
            if self._cx_line_scan is not None:  # an unterminated record stays unclassified
                self._cx_line_scan = None
                self._note_oversized()
            return
        if self.pending:
            line = bytes(self.pending)
            self.pending.clear()
            self._handle_line(line)

    def _handle_line(self, line_bytes: bytes) -> None:
        try:
            line = line_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            self._answer_gap = True
            line = line_bytes.decode("utf-8", "replace").strip()
        if not line:
            return
        if not line.startswith("{"):
            self.refusal_evidence_incomplete = True
            self._answer_gap = True
            return
        try:
            v: object = json.loads(line, object_pairs_hook=unique_json_object)
        except ValueError as exc:
            if self.kind == "cx" and getattr(exc, "msg", None) == "duplicate_json_key":
                scan = _CxLineScan()
                scan.feed(line_bytes)
                if (tool := scan.event()) is not None:
                    self._handle_event(tool)
                    return
            self.refusal_evidence_incomplete = True
            self._answer_gap = True
            return
        if not isinstance(v, dict):
            self.refusal_evidence_incomplete = True
            self._answer_gap = True
            return
        event = cast("dict[str, Any]", v)
        self._handle_event(event)

    def _handle_event(self, event: dict[str, Any]) -> None:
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
            message = event.get("message")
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
                self.terminal_error_summary = f"{err_code}: {' '.join(msg_texts)}" if msg_texts else err_code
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
                for candidate in candidates:
                    if isinstance(candidate, str):
                        if candidate.strip():
                            self.terminal_error_summary = candidate.strip()
                        r = common.classify_refusal_text(candidate)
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
            if ev_type in ("turn.started", "item.started", "item.updated", "item.completed"):
                if self._cx_latest_activity_has_turn_completed or (ev_type == "turn.started" and self._cx_turn_started):
                    self.turn_attribution_lost = True
                self._cx_turn_started = True
                self._cx_latest_activity_has_turn_completed = False
                self.cx_turn_completed = None
            if ev_type not in ("thread.started", "turn.started", "turn.completed", "turn.failed", "error",
                               "item.started", "item.updated", "item.completed"):
                self.refusal_evidence_incomplete = True
                self._answer_gap = True
            if ev_type in ("item.started", "item.updated", "item.completed"):
                item = event.get("item")
                item_type = cast("dict[str, Any]", item).get("type") if isinstance(item, dict) else None
                if not isinstance(item_type, str):
                    self.refusal_evidence_incomplete = True
                    self._answer_gap = True
                elif item_type not in ("agent_message", "reasoning", "error"):
                    # Unknown future items cannot establish absence of execution.
                    self.has_tool_calls = True
                    if item_type not in _CX_TOOL_ITEMS:
                        self._answer_gap = True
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
                    if r is not None and not self.has_tool_calls and not self.refusal_event:
                        self.refusal_event = r
            elif ev_type == "item.completed":
                self._cx_has_completed_item |= isinstance(event.get("item"), dict)
            elif ev_type == "turn.completed":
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

    def _cx_reply_item(self, item: dict[str, Any], completed: bool) -> None:
        phase = common.reply_phase(item.get("phase"))
        item_id = common.session_id(item.get("id"))
        if phase == "unknown" or (item_id is None and item.get("id") is not None):
            self._answer_gap = True
            return
        if item_id is not None:
            prior = self._cx_phases.get(item_id)
            if prior is None and len(self._cx_phases) >= MAX_OPEN_REPLY_ITEMS:
                self._answer_gap = True
                return
            explicit = item.get("phase")
            if prior not in (None, "") and explicit is not None and explicit != prior:
                self._answer_gap = True
                return
            if explicit is None and prior:
                phase = common.reply_phase(prior)
            self._cx_phases[item_id] = str(explicit) if explicit is not None else (prior or "")
            if completed or phase == "progress":
                self._cx_open_reply_items.discard(item_id)
            else:
                if item_id in self._cx_completions:
                    self._answer_gap = True
                self._cx_open_reply_items.add(item_id)
        elif not completed and phase != "progress":
            self._answer_gap = True
        if phase == "progress":
            self._cx_saw_progress = True
        if not completed:
            return
        text = item.get("text")
        if not isinstance(text, str):
            self._answer_gap = True
            return
        if item_id is not None:
            value = (phase, sha256(text.encode("utf-8", "surrogatepass")).digest())
            previous = self._cx_completions.setdefault(item_id, value)
            if previous is not value:
                if previous != value:
                    self._answer_gap = True
                return
        if phase != "progress":
            self._cx_oversized_unresolved = False
            if phase == "final":
                self._add_cx_final_message(text)
            else:
                self._add_cx_agent_message(text)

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
        if self.kind == "cx":  # a classified tool record carries no session or usage field
            return self._cx_unclassified_oversized > 0
        return self.oversized_count > 0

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


def parse_provider_events(spec: common.ProviderSpec, stdout: str) -> IncrementalEventParser:
    raw = stdout.encode("utf-8", "surrogatepass")
    parser = IncrementalEventParser(spec.kind, max_bytes=len(raw), spec=spec)
    parser.feed(raw)
    parser.close()
    return parser


def parse_event_reply(spec: common.ProviderSpec, stdout: str) -> str:
    return parse_provider_events(spec, stdout).parse()
