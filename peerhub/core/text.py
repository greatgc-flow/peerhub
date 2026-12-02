"""Shared formatting and normalization for read models and their consumers."""
from __future__ import annotations

import math
import re
import unicodedata

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x07\x1b]*(?:\x1b\\|\x07)")  # SGR and OSC 8
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BIDI = {"\u061c", "\u200e", "\u200f", *[chr(code) for code in range(0x202A, 0x202F)],
         *[chr(code) for code in range(0x2066, 0x206A)]}


def strip_controls(value: object) -> str:
    """Remove terminal controls from data before adding presentation escapes."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(value))


_TERMINAL_SEQUENCE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"  # CSI, introduced by ESC [ or the single C1 character
    # OSC, DCS, SOS, PM, APC up to their terminator; one that never terminates ends at its line, so it cannot swallow later lines
    r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f])[^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)"
    r"|\x1b[@-Z\\-_]?")  # any other escape
_STRIPPED_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")  # every C0 and C1 control but tab, LF and CR
CAUSE_CHARS = 200  # the longest stored cause shown in a receipt or a batch row


def strip_terminal_controls(value: object) -> str:
    """Remove every terminal control sequence (7-bit and C1 CSI, OSC, DCS and the like) and every other C0 or C1 control
    from untrusted text before it is shown. Tab, LF and CR stay for the caller to fold. The one sanitiser for adapter text."""
    return _STRIPPED_CONTROL.sub("", _TERMINAL_SEQUENCE.sub("", str(value)))


def one_line_cause(value: object) -> str:
    """Untrusted cause text as one control-free line of at most `CAUSE_CHARS` characters (may be empty)."""
    line = " ".join(strip_terminal_controls(value).split())
    return line if len(line) <= CAUSE_CHARS else line[:CAUSE_CHARS - 3] + "..."


def clean_text(value: object) -> str:
    """Normalize untrusted text to a single printable monitor label."""
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    text = _CONTROL.sub("�", text)
    return "".join("�" if char in _BIDI or unicodedata.category(char) in {"Cf", "Cn", "Cs", "Zl", "Zp"}
                   and char != "\u200d" else char
                   for char in text).strip()


def format_duration(seconds: float, *, extra_unit: bool = False) -> str:
    total_minutes, secs = divmod(math.floor(seconds), 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d{hours:02d}h" + (f"{minutes:02d}m" if extra_unit else "")
    text = f"{hours}h{minutes:02d}m" if hours > 0 else f"{total_minutes}m"
    return text + (f"{secs:02d}s" if extra_unit else "")


def human_duration(seconds: float | None) -> str:
    """Round to minutes from two minutes onward, with an explicit marker for missing values."""
    if seconds is None or seconds < 0:
        return "?"
    whole = int(seconds) if seconds < 120 else int(seconds / 60 + 0.5) * 60
    if whole >= 3600:
        return format_duration(whole)
    minutes, secs = divmod(whole, 60)
    if not minutes:
        return f"{secs}s"
    return f"{minutes}m{secs:02d}s" if secs else f"{minutes}m"
