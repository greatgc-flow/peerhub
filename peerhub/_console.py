"""Terminal output and display cells."""
from __future__ import annotations

import codecs
import ctypes
import json
import os
import re
import shutil
import sys
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from math import ceil
from os import get_terminal_size
from time import monotonic, sleep
from typing import Any, TextIO

from peerhub.core.text import ANSI_ESCAPE as ANSI_ESCAPE, strip_controls

_warned_encoding = False


class _EncodingWarningStream:
    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    def write(self, text: str) -> int:
        global _warned_encoding
        encoding = self._stream.encoding
        if encoding and not _warned_encoding:
            try:
                text.encode(encoding, "strict")
            except UnicodeEncodeError:
                _warned_encoding = True
                sys.stderr.write(f"WARNING: output encoding {encoding} cannot show some characters; "
                                 "they are replaced; use UTF-8 or --json\n")
        if encoding and self._stream.errors == "strict":
            text = text.encode(encoding, "replace").decode(encoding)
        return self._stream.write(text)

    def writelines(self, lines: list[str]) -> None:
        for line in lines:
            self.write(line)


def tolerant_streams() -> None:
    """Never crash on text the console encoding cannot represent (REL-002/REL-011), without forcing an encoding.

    The stream keeps the user's encoding (locale default or an explicit PYTHONIOENCODING); only characters that cannot be encoded
    are replaced ('?') by default. Honor explicit handlers and keep strict ASCII output usable with a replacement fallback."""
    explicit_errors = ":" in os.environ.get("PYTHONIOENCODING", "")
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if isinstance(stream, _EncodingWarningStream):
            continue
        try:
            if not explicit_errors:
                stream.reconfigure(errors="replace")  # type: ignore[union-attr]
            strict_ascii = stream.errors == "strict" and stream.encoding and codecs.lookup(stream.encoding).name == "ascii"
            if stream.errors == "replace" or strict_ascii:
                setattr(sys, name, _EncodingWarningStream(stream))
        except (AttributeError, ValueError, OSError):
            pass


def enable_vt() -> bool:
    """Enable Windows VT processing; a failed console call means append mode."""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel.GetStdHandle(-11)
        mode = wintypes.DWORD()
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(mode))
                    and kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        return False


def _console_mode() -> int | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetConsoleMode.restype = wintypes.BOOL
        mode = wintypes.DWORD()
        return int(mode.value) if kernel.GetConsoleMode(kernel.GetStdHandle(-11), ctypes.byref(mode)) else None
    except (AttributeError, OSError):
        return None


def _restore_console_mode(mode: int | None) -> None:
    if mode is None or os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.SetConsoleMode.restype = wintypes.BOOL
        kernel.SetConsoleMode(kernel.GetStdHandle(-11), mode)
    except (AttributeError, OSError):
        pass


NO_AUTOWRAP, AUTOWRAP = "\x1b[?7l", "\x1b[?7h"  # DECAWM off while a row-anchored frame is live
FULL_REPAINT_FRAMES = 60  # live frames between full repaints; the others rewrite only changed rows


class FrameOutput:
    """Overwrite VT terminals and append elsewhere, with exception-safe cleanup."""

    def __init__(self, interactive: bool = True, *, overwrite: bool = True, anchor_rows: bool = False,
                 alternate: bool | None = None) -> None:
        self.original_console_mode = _console_mode() if interactive and os.name == "nt" else None
        self.vt = (interactive and sys.stdout.isatty()
                   and os.environ.get("TERM", "").lower() != "dumb" and enable_vt())
        self.live = self.vt and overwrite
        self.anchor_rows = anchor_rows
        # Row-anchored frames (the monitor) own the whole screen: the alternate screen has no command line above the
        # frame, so a pinned command (VS Code sticky scroll) can never cover the first line (ATTN).
        self.alt_screen = anchor_rows if alternate is None else alternate
        self.started = False
        self.last_frame = ""
        self.painted_rows: list[str] = []
        self.frames = 0
        self.painted_size: os.terminal_size | None = None

    def write(self, frame: str) -> bool:
        """Write a frame and report whether any output was emitted."""
        if self.live:
            self.last_frame = frame
            if not self.started:
                self.started = True
                # Row-anchored frames turn auto-wrap off (DECAWM): a row wider than the terminal (ambiguous-width
                # glyphs drawn double-width on CJK consoles) is clipped at the edge instead of spilling onto the next
                # row, where a row that did not change would keep the spill until the next full repaint.
                prefix = (("\x1b[?1049h" if self.alt_screen else "") + "\x1b[?25l"
                          + (NO_AUTOWRAP if self.anchor_rows else "") + "\x1b[H\x1b[2J")
            else:
                prefix = "\x1b[H"
            if self.anchor_rows:
                # For height-bounded frames only: a wider rich glyph must not push
                # later rows down and scroll ATTN away. Unbounded diag frames keep
                # CRLF below, since terminal row addresses clamp at the bottom.
                # Only changed rows are rewritten: a full repaint every second (colour
                # and hyperlinks included) piled up in the VS Code terminal until the
                # window hung after a day of watching.
                # A changed row count (resize) or every FULL_REPAINT_FRAMES-th frame repaints in full,
                # which also repairs anything a resize reflowed.
                lines = frame.splitlines()
                self.frames += 1
                # A resize clears the screen: the terminal reflows or keeps old cells beyond the new width, and a
                # row that did not change would keep those leftovers.
                size = shutil.get_terminal_size((100, 24))
                if self.painted_size is not None and size != self.painted_size:
                    prefix = "\x1b[H\x1b[2J"
                self.painted_size = size
                full = (prefix != "\x1b[H" or len(lines) != len(self.painted_rows)
                        or self.frames % FULL_REPAINT_FRAMES == 0)
                old = self.painted_rows
                self.painted_rows = lines
                body = "".join(f"\x1b[{row};1H{line}\x1b[K"
                               for row, line in enumerate(lines, 1) if full or old[row - 1] != line)
                if not full:
                    if not body:
                        return False
                    prefix = ""
                body += "\x1b[J" if full else ""
            else:
                body = "\x1b[K\r\n".join(frame.splitlines()) + "\x1b[K\x1b[J"
            # Buffer one complete frame and erase shorter rows and old tail rows.
            sys.stdout.write(prefix + body)
            sys.stdout.flush()
        else:
            print(frame, flush=True)
        return True

    def close(self) -> None:
        try:
            if self.started:
                wrap = AUTOWRAP if self.anchor_rows else ""
                if self.alt_screen:
                    sys.stdout.write("\x1b[?1049l" + wrap + "\x1b[0m\x1b[?25h" + self.last_frame)
                else:
                    sys.stdout.write(wrap + "\x1b[0m\x1b[?25h" + ("\r\n" if self.anchor_rows else ""))
                sys.stdout.flush()
                self.started = False
        finally:
            _restore_console_mode(self.original_console_mode)

    @staticmethod
    def width() -> int:
        """Keep the append-mode width policy, including an explicit COLUMNS override."""
        return shutil.get_terminal_size((100, 24)).columns

    @staticmethod
    def geometry() -> tuple[int, int]:
        """Read live TTY dimensions without honoring stale COLUMNS/LINES overrides."""
        try:
            if not sys.stdout.isatty():
                return 100, 24
        except (AttributeError, OSError):
            return 100, 24
        try:
            size = get_terminal_size(sys.stdout.fileno())
            if size.columns > 0 and size.lines > 0:
                return size.columns, size.lines
        except (AttributeError, OSError, ValueError):
            return 100, 24
        return 100, 24


def visible_len(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
               for c in ANSI_ESCAPE.sub("", text))


def ellipsize(text: str, limit: int, unicode: bool = True) -> str:
    if visible_len(text) <= limit:
        return text
    mark = "…" if unicode else "..."
    mark = mark[:max(0, limit)]
    kept = ""
    for char in text:
        if visible_len(kept + char + mark) > limit:
            break
        kept += char
    return kept + mark


def pad_cell(text: str, width: int) -> str:
    return text + " " * max(0, width - visible_len(text))


def format_text_cell(text: str, width: int) -> str:
    """Fit a data label to a fixed number of terminal columns."""
    return pad_cell(ellipsize(strip_controls(text), width, unicode=False), width)


def use_color(stream_is_tty: bool, env: Mapping[str, str]) -> bool:
    """Colour requires a terminal; presence of NO_COLOR always wins."""
    return stream_is_tty and "NO_COLOR" not in env


MOUSE_ON, MOUSE_OFF = "\x1b[?1000h\x1b[?1006h", "\x1b[?1006l\x1b[?1000l"
_CHAR_KEYS = {"\t": "tab", "\r": "enter", "\n": "enter", " ": "space", "\x03": "ctrl-c",
              "e": "e", "?": "?", "q": "q"}
_CSI_KEYS = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end",
             "Z": "shift-tab", "1~": "home", "4~": "end", "5~": "pgup", "6~": "pgdn",
             "7~": "home", "8~": "end"}
_SGR_CLICK = re.compile(r"<0;([0-9]{1,5});([0-9]{1,5})M")
_WIN_KEYS = {0x09: "tab", 0x0D: "enter", 0x1B: "esc", 0x20: "space", 0x21: "pgup", 0x22: "pgdn",
             0x23: "end", 0x24: "home", 0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down"}
_KEY_NAMES = frozenset((*_CHAR_KEYS.values(), *_CSI_KEYS.values(), *_WIN_KEYS.values()))
_ESCAPE, _ESC_SECONDS, _MAX_SEQUENCE = "\x1b", 0.030, 48
_PASTE_END = "\x1b[201~"


class KeyDecoder:
    """Incremental CSI, SS3 and mouse decoder shared by both terminal readers."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = monotonic if clock is None else clock
        self._prefix = ""
        self._escape_until = 0.0
        self._sequence = ""
        self._discard = False
        self._paste_index: int | None = None

    @property
    def pending(self) -> bool:
        return bool(self._prefix) or self._paste_index is not None

    @property
    def pending_escape(self) -> bool:
        return self._prefix == _ESCAPE

    def wait_time(self, timeout: float) -> float:
        if self.pending_escape:
            return min(timeout, max(0.0, self._escape_until - self._clock()))
        return timeout

    def expire(self, *, force: bool = False, received_at: float | None = None) -> list[str]:
        if self.pending_escape and (force or (self._clock() if received_at is None else received_at) >= self._escape_until):
            self._prefix = ""
            return ["esc"]
        return []

    def feed(self, data: str, *, received_at: float | None = None) -> list[str]:
        when = self._clock() if received_at is None else received_at
        keys = self.expire(received_at=when)
        for char in data:
            if key := self._accept(char, when):
                keys.append(key)
        return keys

    def _accept(self, char: str, received_at: float) -> str | None:
        if self._paste_index is not None:
            if char == _PASTE_END[self._paste_index]:
                self._paste_index += 1
                if self._paste_index == len(_PASTE_END):
                    self._paste_index = None
            else:
                self._paste_index = int(char == _ESCAPE)
            return None
        if char == _ESCAPE:
            previous_escape = self._prefix == _ESCAPE
            self._prefix = _ESCAPE
            self._escape_until = received_at + _ESC_SECONDS
            self._sequence = ""
            self._discard = False
            return "esc" if previous_escape else None
        if not self._prefix:
            return _CHAR_KEYS.get(char)
        if self._prefix == _ESCAPE:
            self._prefix = char if char in "[O" else ""
            return "ctrl-c" if char == "\x03" else None
        if not (" " <= char <= "~"):
            self._prefix = ""
            return "ctrl-c" if char == "\x03" else None
        if char < "@":
            if len(self._sequence) < _MAX_SEQUENCE:
                self._sequence += char
            else:
                self._discard = True
            return None

        prefix, self._prefix = self._prefix, ""
        sequence, self._sequence = self._sequence + char, ""
        discard, self._discard = self._discard, False
        if discard:
            return None
        if prefix == "[":
            if sequence == "200~":
                self._paste_index = 0
                return None
            if click := _SGR_CLICK.fullmatch(sequence):
                return f"click:{click[2]}:{click[1]}"
        return _CSI_KEYS.get(sequence)


def parse_keys(data: str) -> list[str]:
    """Decode a complete key batch, including a trailing standalone Escape."""
    decoder = KeyDecoder()
    return decoder.feed(data) + decoder.expire(force=True)


_TRACE_LIMIT = 256
_ROW_KINDS = frozenset({"heading", "row", "fold", "action"})


@dataclass(frozen=True)
class TraceView:
    row_id: str | None
    row_kind: str | None
    top: int
    body_height: int


def _trace_key(key: str) -> str:
    if key in _KEY_NAMES:
        return key
    return "click" if key.startswith("click:") else "other"


class KeyTrace:
    """Retain bounded diagnostics with no raw character or row identity in emitted events."""

    def __init__(self, *, enabled: bool | None = None) -> None:
        self.enabled = os.getenv("PEERHUB_MONITOR_KEY_TRACE") == "1" if enabled is None else enabled
        self.open_error: str | None = None
        self._events: deque[dict[str, object]] = deque(maxlen=_TRACE_LIMIT)
        self._rows: OrderedDict[bytes, int] = OrderedDict()
        self._next_row = 0
        self._repaints = 0

    def _add(self, stage: str, **fields: object) -> None:
        if self.enabled:
            self._events.append({"stage": stage, **fields})

    def opened(self, backend: str, error: str | None, *, before: int | None = None,
               requested: int | None = None, read_back: int | None = None) -> None:
        self.open_error = error
        self._add("open", backend=backend, ok=error is None, reason=error,
                  before=before, requested=requested, read_back=read_back)

    def read(self, **facts: str | int | bool | None) -> None:
        self._add("read", **facts)

    def restored(self, backend: str, *, ok: bool) -> None:
        self._add("restore", backend=backend, ok=ok)

    def decoded(self, keys: list[str]) -> None:
        if self.enabled:
            for key in dict.fromkeys(map(_trace_key, keys)) if keys else ("dropped",):
                self._add("decode", key=key)

    def _view(self, point: TraceView) -> dict[str, object]:
        row = None
        if point.row_id is not None:
            identity = sha256(point.row_id.encode("utf-8", "surrogatepass")).digest()
            number = self._rows.get(identity)
            if number is None:
                self._next_row += 1
                number = self._next_row
                self._rows[identity] = number
            self._rows.move_to_end(identity)
            # Each retained apply event references at most two rows.
            if len(self._rows) > _TRACE_LIMIT * 2:
                self._rows.popitem(last=False)
            row = f"r{number}"
        return {"row": row, "kind": point.row_kind if point.row_kind in _ROW_KINDS else None,
                "top": point.top, "body_height": point.body_height}

    def view(self, cause: str, before: TraceView, after: TraceView, repainted: bool) -> None:
        """Record an applied key, tick or resize. Pass a named application event only."""
        if self.enabled:
            event = cause if cause in ("tick", "resize") else f"key:{_trace_key(cause.removeprefix('key:'))}"
            self._repaints += int(repainted)
            self._add("apply", cause=event, before=self._view(before), after=self._view(after),
                      repainted=repainted, repaint_count=self._repaints)

    def emit(self) -> None:
        """Drain the trace to stderr after both console modes have been restored."""
        if not self._events:
            return
        try:
            for event in self._events:
                print(json.dumps(event, separators=(",", ":")), file=sys.stderr)
        except (OSError, ValueError):
            pass
        finally:
            self._events.clear()


# Windows uses these field widths regardless of the host running the decoder tests.
class _KeyRecord(ctypes.Structure):
    _fields_ = [("down", ctypes.c_int32), ("repeat", ctypes.c_uint16), ("vk", ctypes.c_uint16),
                ("scan", ctypes.c_uint16), ("char", ctypes.c_uint16), ("state", ctypes.c_uint32)]


class _MouseRecord(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int16), ("y", ctypes.c_int16), ("buttons", ctypes.c_uint32),
                ("state", ctypes.c_uint32), ("flags", ctypes.c_uint32)]


class _InputEvent(ctypes.Union):
    _fields_ = [("key", _KeyRecord), ("mouse", _MouseRecord)]


class _InputRecord(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint16), ("event", _InputEvent)]


_WIN_PROCESSED, _WIN_LINE_ECHO, _WIN_VT = 0x0001, 0x0006, 0x0200
_WIN_QUICK_EDIT, _WIN_MOUSE_EXT = 0x0040, 0x0090
_WIN_SHIFT, _WIN_POLL_TIMEOUT = 0x0010, 258
_WIN_RECORDS_PER_READ = 64
_WIN_REPEATS_PER_WAIT = 128
_WIN_RESTORE_ATTEMPTS = 2
_WIN_CTRL_C = 0x03


def _input_signatures(kernel: Any) -> None:
    handle, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32
    out_dword = ctypes.POINTER(dword)
    kernel.GetStdHandle.argtypes = [dword]
    kernel.GetStdHandle.restype = handle
    kernel.GetConsoleMode.argtypes = [handle, out_dword]
    kernel.GetConsoleMode.restype = boolean
    kernel.SetConsoleMode.argtypes = [handle, dword]
    kernel.SetConsoleMode.restype = boolean
    kernel.WaitForSingleObject.argtypes = [handle, dword]
    kernel.WaitForSingleObject.restype = dword
    kernel.GetNumberOfConsoleInputEvents.argtypes = [handle, out_dword]
    kernel.GetNumberOfConsoleInputEvents.restype = boolean
    kernel.ReadConsoleInputW.argtypes = [handle, ctypes.POINTER(_InputRecord), dword, out_dword]
    kernel.ReadConsoleInputW.restype = boolean


class _InputSetupError(OSError):
    """Setup failure with a local, display-safe description."""


class KeyReader:
    """Timed key input for the live monitor. Pipes, finite watch and dumb terminals install nothing."""

    def __init__(self, mouse: bool = False, *, kernel: Any = None, trace: KeyTrace | None = None) -> None:
        self.mouse = mouse
        self._mouse_enabled = False
        self._saved: Any = None
        self._handle: Any = None
        self._kernel = kernel
        self._backend = "win-records" if os.name == "nt" or kernel is not None else "posix"
        self._trace = trace if trace is not None else KeyTrace(enabled=False)
        self._decoder = KeyDecoder()
        self._pending_records: deque[tuple[_InputRecord, int]] = deque()
        self._windows_received_at = 0.0
        self._requested_mode: int | None = None
        self._read_back_mode: int | None = None

    @classmethod
    def open(cls, *, mouse: bool = False, kernel: Any = None, trace: KeyTrace | None = None) -> KeyReader | None:
        reader = cls(mouse, kernel=kernel, trace=trace)
        try:
            if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM", "").lower() == "dumb":
                raise _InputSetupError("interactive terminal required")
            reader._install()
            reader._report_open(None)
        except (AttributeError, ImportError, OSError, ValueError) as error:
            try:
                reader._report_open(str(error) if isinstance(error, _InputSetupError) else "terminal setup failed")
            finally:
                reader.close()
            return None
        except BaseException:
            reader.close()
            raise
        return reader

    def _report_open(self, error: str | None) -> None:
        self._trace.opened(self._backend, error, before=self._saved if self._backend != "posix" else None,
                           requested=self._requested_mode, read_back=self._read_back_mode)

    def _install(self) -> None:
        if os.name == "nt" or self._kernel is not None:
            self._install_windows()
        else:
            import termios
            import tty

            self._handle = sys.stdin.fileno()
            self._saved = termios.tcgetattr(self._handle)
            tty.setcbreak(self._handle)
        if self.mouse:
            self._mouse_enabled = True
            sys.stdout.write(MOUSE_ON)
            sys.stdout.flush()

    def _install_windows(self) -> None:
        if self._kernel is None:
            self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel = self._kernel
        _input_signatures(kernel)
        self._handle = kernel.GetStdHandle(-10)
        if self._handle in (None, 0, ctypes.c_void_p(-1).value):
            raise _InputSetupError("GetStdHandle failed")
        mode = ctypes.c_uint32()
        if not kernel.GetConsoleMode(self._handle, ctypes.byref(mode)):
            raise _InputSetupError("GetConsoleMode failed")
        self._saved = mode.value
        # Processed input retains Ctrl-C signal delivery.
        requested = (mode.value & ~(_WIN_LINE_ECHO | _WIN_VT)) | _WIN_PROCESSED
        if self.mouse:
            requested = (requested & ~_WIN_QUICK_EDIT) | _WIN_MOUSE_EXT
        self._requested_mode = requested
        if not kernel.SetConsoleMode(self._handle, requested):
            raise _InputSetupError("SetConsoleMode failed")
        if not kernel.GetConsoleMode(self._handle, ctypes.byref(mode)):
            raise _InputSetupError("GetConsoleMode read-back failed")
        self._read_back_mode = mode.value
        if mode.value & _WIN_LINE_ECHO or not mode.value & _WIN_PROCESSED:
            raise _InputSetupError("console did not apply unbuffered input mode")
        if mode.value & _WIN_VT:
            self._backend = "win-vt"

    def wait(self, timeout: float) -> list[str]:
        """Block up to timeout, shortened when a standalone Escape is pending."""
        if not self._buffered_vt_continuation() and (keys := self._decoder.expire()):
            self._trace.decoded(keys)
            return keys
        timeout = self._decoder.wait_time(max(0.0, timeout))
        keys = self._wait_windows(timeout) if self._backend != "posix" else self._wait_posix(timeout)
        if not self._buffered_vt_continuation():
            keys.extend(self._decoder.expire())
        if not self.mouse:
            keys = [key for key in keys if not key.startswith("click:")]
        if keys:
            self._trace.decoded(keys)
        return keys

    def _buffered_vt_continuation(self) -> bool:
        # Repaint time between drains cannot turn a received VT prefix into a lone Escape.
        return self._backend == "win-vt" and self._decoder.pending_escape and any(
            record.type == 1 and record.event.key.char not in (0, _WIN_CTRL_C)
            for record, _ in self._pending_records
        )

    def _wait_posix(self, timeout: float) -> list[str]:
        import select

        fd = self._handle
        ready = bool(select.select([fd], [], [], timeout)[0])
        self._trace.read(ready=ready)
        if not ready:
            return []
        raw = os.read(fd, 256)
        self._trace.read(bytes=len(raw))
        keys = self._decoder.feed(raw.decode("utf-8", "ignore"))
        if not keys and raw and not self._decoder.pending:
            self._trace.decoded([])
        return keys

    def _wait_windows(self, timeout: float) -> list[str]:
        if self._pending_records:
            return self._drain_windows()

        # The watch owns stdin. Another reader could consume events between the wait and read.
        kernel = self._kernel
        end = monotonic() + timeout
        wait = kernel.WaitForSingleObject(self._handle, ceil(min(timeout * 1000, 0xFFFFFFFE)))
        self._trace.read(wait_result=wait)
        if wait == _WIN_POLL_TIMEOUT:
            return []
        if wait != 0:
            return self._read_failed("WaitForSingleObject", end)
        count = ctypes.c_uint32()
        if not kernel.GetNumberOfConsoleInputEvents(self._handle, ctypes.byref(count)):
            return self._read_failed("GetNumberOfConsoleInputEvents", end)
        if count.value == 0:
            return []
        records = (_InputRecord * min(count.value, _WIN_RECORDS_PER_READ))()
        read = ctypes.c_uint32()
        if not kernel.ReadConsoleInputW(self._handle, records, len(records), ctypes.byref(read)):
            return self._read_failed("ReadConsoleInputW", end)
        self._windows_received_at = monotonic()
        self._trace.read(ok=True, count=read.value)
        for record in records[:min(read.value, len(records))]:
            self._queue_record(record)
        return self._drain_windows()

    def _queue_record(self, record: _InputRecord) -> None:
        if record.type != 1:
            self._trace.read(type=record.type)
            self._pending_records.append((record, 1))
            return
        key = record.event.key
        self._trace.read(type=record.type, down=bool(key.down), repeat=key.repeat,
                         input=key.vk if key.vk in _WIN_KEYS else "char")
        if key.down and key.repeat:
            if key.char == _WIN_CTRL_C:
                # Processed input normally signals Ctrl-C outside the queue. Honor a
                # delivered Ctrl-C record before the navigation events in its batch.
                self._pending_records.appendleft((record, key.repeat))
            else:
                self._pending_records.append((record, key.repeat))

    def _drain_windows(self) -> list[str]:
        keys: list[str] = []
        budget = _WIN_REPEATS_PER_WAIT
        while self._pending_records and budget:
            record, remaining = self._pending_records[0]
            repeat = min(budget, remaining)
            decoded = self._decode_record(record, repeat)
            keys.extend(decoded)
            if not decoded and record.type == 1 and not self._decoder.pending:
                self._trace.decoded([])
            budget -= repeat
            if repeat == remaining:
                self._pending_records.popleft()
            else:
                self._pending_records[0] = (record, remaining - repeat)
        return keys

    def _read_failed(self, api: str, end: float) -> list[str]:
        error = ctypes.get_last_error() if os.name == "nt" else None
        self._trace.read(api=api, ok=False, error=error)
        if (remaining := end - monotonic()) > 0:
            sleep(remaining)
        return []

    def _decode_record(self, record: _InputRecord, repeat: int) -> list[str]:
        if record.type == 1:
            key = record.event.key
            if key.char == _WIN_CTRL_C:
                return ["ctrl-c"] * repeat
            char = chr(key.char)
            if self._backend == "win-vt":
                return self._decoder.feed(char * repeat, received_at=self._windows_received_at) if key.char else []
            if key.vk == 0x09 and key.state & _WIN_SHIFT:
                return ["shift-tab"] * repeat
            name = _WIN_KEYS.get(key.vk) or (char if char in "e?q" else None)
            return [name] * repeat if name is not None else []
        if record.type == 2 and self.mouse:
            mouse = record.event.mouse
            if mouse.buttons & 1 and not mouse.flags and mouse.x >= 0 and mouse.y >= 0:
                return [f"click:{mouse.y + 1}:{mouse.x + 1}"]
        return []

    def _restore_windows(self, saved: int) -> bool:
        mode = ctypes.c_uint32()
        for _ in range(_WIN_RESTORE_ATTEMPTS):
            if (self._kernel.SetConsoleMode(self._handle, saved)
                    and self._kernel.GetConsoleMode(self._handle, ctypes.byref(mode))
                    and mode.value == saved):
                return True
        return False

    def close(self) -> None:
        try:
            if self._mouse_enabled:
                self._mouse_enabled = False
                sys.stdout.write(MOUSE_OFF)
                sys.stdout.flush()
        except (OSError, ValueError):
            pass
        finally:
            self._pending_records.clear()
            saved = self._saved
            if saved is not None:
                try:
                    if os.name == "nt" or self._kernel is not None:
                        ok = self._restore_windows(saved)
                    else:
                        import termios

                        termios.tcsetattr(self._handle, termios.TCSADRAIN, saved)
                        ok = True
                except (OSError, ValueError):
                    ok = False
                self._trace.restored(self._backend, ok=ok)
                if ok:
                    self._saved = None
