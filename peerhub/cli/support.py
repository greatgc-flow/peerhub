"""Shared CLI warning and error output."""
from __future__ import annotations

import json
import sys
from typing import Any

from peerhub.core.shell import format_shell_command
from peerhub.core.store import StoreChangedError, StoreUnsettledError, is_storage_busy
from peerhub.core.text import clean_text


def print_warnings(result: dict[str, Any]) -> None:
    for w in result.get("warnings", []):
        print(f"warning: {w}", file=sys.stderr, flush=True)


_NON_SENTENCE_DOT_PREFIXES = (".", " ", "/", "\\", ":", "=")


def _strip_sentence_period(text: str) -> str:
    if len(text) > 1 and text.endswith(".") and text[-2] not in _NON_SENTENCE_DOT_PREFIXES:
        return text[:-1]
    return text


def error_line(code: str, message: str, hint: str | None = None) -> None:
    hint = hint or f"peerhub explain {code}"
    clean_msg = _strip_sentence_period(" ".join(str(message).split()))
    print(f"[{code}] {clean_msg}; next: {' '.join(hint.split())}", file=sys.stderr)


def not_found(kind: str, name: str, db: str, *, explicit_db: bool, json_output: bool) -> int:
    """The one answer for an unknown stream or peer ID: `<kind>_not_found`, rc 1."""
    code = f"{kind}_not_found"
    message = f"{kind} {clean_text(name)} does not exist in {db}"
    if json_output:
        print(json.dumps({"status": "NOT_FOUND", "error": {"code": code, "message": message}}, ensure_ascii=True))
    error_line(code, message, format_shell_command(["peerhub", *(["--db", db] if explicit_db else []), kind, "list"]))
    return 1


def read_fault_code(exc: BaseException) -> str | None:
    """`store_unsettled` or `storage_busy` for a read that a sidecar, a change or a lock stopped; else None."""
    if isinstance(exc, StoreUnsettledError):
        return "store_unsettled"
    return "storage_busy" if isinstance(exc, StoreChangedError) or is_storage_busy(exc) else None


def store_busy_line(exc: BaseException, db: str, *, explicit_db: bool) -> str:
    """The message of a command that a locked store stopped. It keeps the replay warning: `run work` reaches it too."""
    health = format_shell_command(["peerhub", *(["--db", db] if explicit_db else []), "diag", "health"])
    return (f"STORAGE BUSY: {exc}; retry after the lock clears, but inspect the stream "
            f"({health}) before replaying provider work")
