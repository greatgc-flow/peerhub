"""Terminal output and display cells."""
from __future__ import annotations

import codecs
import os
import re
import shutil
import sys
import unicodedata
from collections.abc import Mapping
from os import get_terminal_size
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

    def write(self, frame: str) -> None:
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
                        return
                    prefix = ""
                body += "\x1b[J" if full else ""
            else:
                body = "\x1b[K\r\n".join(frame.splitlines()) + "\x1b[K\x1b[J"
            # Buffer one complete frame and erase shorter rows and old tail rows.
            sys.stdout.write(prefix + body)
            sys.stdout.flush()
        else:
            print(frame, flush=True)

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
_CSI_KEYS = {"A": "up", "B": "down", "Z": "shift-tab", "5": "pgup", "6": "pgdn"}
_CSI_KEY = re.compile(r"\x1b[\[O](?:([56])~|([ABZ]))")
_SGR_CLICK = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
_WIN_KEYS = {0x09: "tab", 0x0D: "enter", 0x1B: "esc", 0x20: "space", 0x21: "pgup", 0x22: "pgdn", 0x26: "up", 0x28: "down"}


def parse_keys(data: str) -> list[str]:
    """Translate terminal input bytes to key names; `click:ROW:COL` is a left press (1-based cells)."""
    keys: list[str] = []
    i = 0
    while i < len(data):
        char = data[i]
        if char == "\x1b":
            click = _SGR_CLICK.match(data, i)
            if click:
                i = click.end()
                if click[4] == "M" and int(click[1]) == 0:
                    keys.append(f"click:{click[3]}:{click[2]}")
                continue
            named = _CSI_KEY.match(data, i)
            if named:
                keys.append(_CSI_KEYS[named[1] or named[2]])
                i = named.end()
                continue
            keys.append("esc")
        elif char == "\t":
            keys.append("tab")
        elif char in "\r\n":
            keys.append("enter")
        elif char == " ":
            keys.append("space")
        elif char == "\x03":
            keys.append("ctrl-c")
        i += 1
    return keys


class KeyReader:
    """Timed key input for the live monitor. `open` returns None unless stdin and stdout are terminals, so pipes, finite
    watch and dumb terminals install nothing. `close` restores the saved input mode and mouse reporting."""

    def __init__(self, mouse: bool = False) -> None:
        self.mouse = mouse
        self._saved: Any = None
        self._handle: Any = None
        self._kernel: Any = None

    @classmethod
    def open(cls, *, mouse: bool = False) -> KeyReader | None:
        try:
            if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM", "").lower() == "dumb":
                return None
        except (AttributeError, OSError, ValueError):
            return None
        reader = cls(mouse)
        try:
            reader._install()
        except (ImportError, OSError, ValueError):
            reader.close()
            return None
        return reader

    def _install(self) -> None:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetStdHandle.restype = wintypes.HANDLE
            self._kernel, self._handle = kernel, kernel.GetStdHandle(-10)
            mode = wintypes.DWORD()
            if not kernel.GetConsoleMode(self._handle, ctypes.byref(mode)):
                raise OSError("no console input")
            self._saved = mode.value
            # Keep ENABLE_PROCESSED_INPUT so Ctrl-C still interrupts; drop line input and echo.
            new = (mode.value & ~0x0002 & ~0x0004) | 0x0001
            new = (new & ~0x0040) | 0x0090 if self.mouse else new
            kernel.SetConsoleMode(self._handle, new)
        else:
            import termios
            import tty

            fd = sys.stdin.fileno()
            self._saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        if self.mouse:
            sys.stdout.write(MOUSE_ON)
            sys.stdout.flush()

    def wait(self, timeout: float) -> list[str]:
        """Block until input arrives or `timeout` seconds pass; return the keys read (empty on timeout)."""
        timeout = max(0.0, timeout)
        return self._wait_windows(timeout) if os.name == "nt" else self._wait_posix(timeout)

    def _wait_posix(self, timeout: float) -> list[str]:
        import select

        fd = sys.stdin.fileno()
        if not select.select([fd], [], [], timeout)[0]:
            return []
        data = os.read(fd, 256).decode("utf-8", "ignore")
        if data == "\x1b" and select.select([fd], [], [], 0.03)[0]:
            data += os.read(fd, 256).decode("utf-8", "ignore")
        return parse_keys(data)

    def _wait_windows(self, timeout: float) -> list[str]:
        import ctypes
        from ctypes import wintypes

        class KeyEvent(ctypes.Structure):
            _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD), ("vk", wintypes.WORD),
                        ("scan", wintypes.WORD), ("char", wintypes.WCHAR), ("state", wintypes.DWORD)]

        class MouseEvent(ctypes.Structure):
            _fields_ = [("x", wintypes.SHORT), ("y", wintypes.SHORT), ("buttons", wintypes.DWORD),
                        ("state", wintypes.DWORD), ("flags", wintypes.DWORD)]

        class Union(ctypes.Union):
            _fields_ = [("key", KeyEvent), ("mouse", MouseEvent), ("pad", ctypes.c_byte * 16)]

        class Record(ctypes.Structure):
            _fields_ = [("type", wintypes.WORD), ("event", Union)]

        kernel = self._kernel
        if kernel.WaitForSingleObject(self._handle, int(timeout * 1000)) != 0:
            return []
        count = wintypes.DWORD()
        kernel.GetNumberOfConsoleInputEvents(self._handle, ctypes.byref(count))
        records = (Record * max(1, min(count.value, 64)))()
        read = wintypes.DWORD()
        if not kernel.ReadConsoleInputW(self._handle, records, len(records), ctypes.byref(read)):
            return []
        keys: list[str] = []
        for record in records[:read.value]:
            if record.type == 1 and record.event.key.down:
                key = record.event.key
                shift = bool(key.state & 0x0010)
                if key.char == "\x03":
                    keys.append("ctrl-c")
                elif key.vk == 0x09 and shift:
                    keys.append("shift-tab")
                elif key.vk in _WIN_KEYS:
                    keys.append(_WIN_KEYS[key.vk])
            elif record.type == 2 and record.event.mouse.buttons & 1 and not record.event.mouse.flags:
                mouse = record.event.mouse  # a press, not a move or a double-click repeat
                keys.append(f"click:{mouse.y + 1}:{mouse.x + 1}")
        return keys

    def close(self) -> None:
        if self.mouse:
            try:
                sys.stdout.write(MOUSE_OFF)
                sys.stdout.flush()
            except (OSError, ValueError):
                pass
        saved, self._saved = self._saved, None
        if saved is None:
            return
        if os.name == "nt":
            self._kernel.SetConsoleMode(self._handle, saved)
        else:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, saved)
