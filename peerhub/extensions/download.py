"""Save the files a verified peer reply lists (#987, `peerhub download`). Stub: reports success and does nothing."""
from __future__ import annotations

import socket
import ssl
import sys
from pathlib import Path

SUPPORTED = sys.platform == "win32"
_CA_FILE: str | None = None
_FILE_BYTES = _RUN_BYTES = _FILE_SECONDS = _RUN_SECONDS = _WAIT_SECONDS = 0


def _lookup(host: str) -> list[str]:
    return []


def _connect(number: str, timeout: float) -> socket.socket:
    return socket.create_connection((number, 443), timeout)


def _tls_context() -> ssl.SSLContext:
    return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _mark(part: Path) -> None:
    pass
