"""Pure parsing of Claude Code's statusline JSON input and terminal width budget."""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, BinaryIO, TextIO, cast

from peerhub.core.scalars import finite_number

MAX_INPUT_BYTES = 1024 * 1024  # 1 MiB
DEFAULT_COLUMNS = 80
WIDTH_MARGIN = 4


def use_unicode(mode: str, *, stdout_encoding: str | None) -> bool:
    """Decide whether to use Unicode glyphs."""
    if mode == "unicode":
        return True
    if mode == "ascii":
        return False
    return (stdout_encoding or "").lower().startswith("utf")


@dataclass(frozen=True)
class SessionInput:
    """Optional session fields extracted from Claude Code's statusline JSON."""

    model: str | None = None
    effort: str | None = None
    used_pct: float | None = None
    input_tokens: int | None = None
    context_window_size: int | None = None
    current_dir: str | None = None
    session_id: str | None = None


def _non_empty_str(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


def _non_neg_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _pos_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _as_mapping(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def parse_session_input(raw: bytes | str) -> SessionInput:
    """Parse one Claude Code statusline JSON object. Invalid or missing fields are omitted."""
    if not raw:
        return SessionInput()
    if isinstance(raw, bytes):
        if len(raw) > MAX_INPUT_BYTES:
            return SessionInput()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return SessionInput()
    else:
        if len(raw.encode("utf-8", errors="ignore")) > MAX_INPUT_BYTES:
            return SessionInput()
        text = raw
    text = text.strip()
    if not text:
        return SessionInput()
    try:
        loaded = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return SessionInput()
    if not isinstance(loaded, dict):
        return SessionInput()
    data = cast(dict[str, Any], loaded)

    model_obj = _as_mapping(data.get("model"))
    model = _non_empty_str(model_obj.get("display_name")) or _non_empty_str(model_obj.get("id"))

    effort_obj = _as_mapping(data.get("effort"))
    effort = _non_empty_str(effort_obj.get("level"))

    ctx_obj = _as_mapping(data.get("context_window"))
    raw_pct = finite_number(ctx_obj.get("used_percentage"), overflow_is_missing=True)
    used_pct = raw_pct if raw_pct is not None and raw_pct >= 0 else None
    input_tokens = _non_neg_int(ctx_obj.get("total_input_tokens"))
    context_window_size = _pos_int(ctx_obj.get("context_window_size"))

    ws_obj = _as_mapping(data.get("workspace"))
    current_dir = _non_empty_str(ws_obj.get("current_dir")) or _non_empty_str(data.get("cwd"))
    session_id = data.get("session_id")

    return SessionInput(
        model=model,
        effort=effort,
        used_pct=used_pct,
        input_tokens=input_tokens,
        context_window_size=context_window_size,
        current_dir=current_dir,
        session_id=session_id if isinstance(session_id, str) else None,
    )


def read_session_input(
    stream: BinaryIO | TextIO | None,
    *,
    is_tty: bool | None = None,
    max_bytes: int = MAX_INPUT_BYTES,
) -> SessionInput:
    """Read at most `max_bytes` from `stream` when it is not a terminal and parse it."""
    if stream is None:
        return SessionInput()
    try:
        tty = is_tty if is_tty is not None else stream.isatty()
    except (OSError, ValueError):
        return SessionInput()
    if tty:
        return SessionInput()
    try:
        chunk = stream.read(max_bytes + 1)
    except (OSError, ValueError):
        return SessionInput()
    if not chunk or len(chunk) > max_bytes:
        return SessionInput()
    return parse_session_input(chunk)


def resolve_columns(env: Mapping[str, str] | None = None, *, fallback: int | None = None) -> int:
    """Return the terminal column width from `COLUMNS`, else `fallback`, else 80."""
    source = os.environ if env is None else env
    raw = source.get("COLUMNS")
    try:
        value = int(raw) if raw is not None else 0
    except ValueError:
        value = 0
    if value > WIDTH_MARGIN:
        return value
    if isinstance(fallback, int) and fallback > WIDTH_MARGIN:
        return fallback
    try:
        # shutil.get_terminal_size would consult COLUMNS again.
        detected = os.get_terminal_size().columns
        if detected > WIDTH_MARGIN:
            return detected
    except (OSError, ValueError):
        pass
    return DEFAULT_COLUMNS


def resolve_budget(env: Mapping[str, str] | None = None, *, fallback: int | None = None) -> int:
    """Return the usable width from COLUMNS, the terminal, or the default."""
    return resolve_columns(env, fallback=fallback) - WIDTH_MARGIN
