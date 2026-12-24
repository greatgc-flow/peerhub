"""Save the files a verified peer reply lists (#987, `peerhub download`).

A model that read the web wrote the list, so nothing in it is trusted. The whole list is checked first, the owner's
file names the folders, the caller names the hosts, and the files go into a new folder that is held open while they are
written. Saving is Windows only: the hold (`exclusive_root.held`) is a Windows mechanism. Saved files are never opened."""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import stat
import sys
import time
import tomllib
from collections.abc import Generator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, cast
from urllib.parse import quote

from peerhub._model_config import config_home
from peerhub.extensions.adapters.exclusive_root import held, in_git_checkout, link_free_entry
from peerhub.extensions.adapters.low_integrity import read_protected
from peerhub.extensions.adapters.read_dirs import path_within, peerhub_folders, plain_folder, plain_name

SUPPORTED = sys.platform == "win32"
ROOTS_NAME = "download-roots.toml"
RECEIPT_NAME = "00-receipt.json"
FILE_TYPES = ("pdf hwp hwpx doc docx xls xlsx ppt pptx odt ods odp rtf epub txt md csv tsv json xml html zip gz png jpg "
              "jpeg gif webp tif tiff")
MAX_FILES = 20
_FENCE = "```peerhub-download"
_BLOCK_BYTES = 64 << 10
_URL_CHARS = 2048
_NAME_CHARS = 80
_FOLDER_CHARS = 150  # the longest file, with `.part:Zone.Identifier`, then has 255
_ROOTS_BYTES = 256 << 10
_FILE_BYTES, _RUN_BYTES = 100 << 20, 500 << 20
_FILE_SECONDS, _RUN_SECONDS, _WAIT_SECONDS = 300, 900, 30
_CA_FILE: str | None = None  # test seam; None: the certificates this computer trusts

_HOST = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
# The scheme and host are matched as ASCII: without that, letter case alone turns other letters into `s` or `k`.
_URL = re.compile(rf"(?ai:https://({_HOST}))(/[^\s\\\x00-\x20\x7f-\x9f\ud800-\udfff]*)?")
_ASCII = "".join(map(chr, range(0x21, 0x7f)))


class DownloadRefusal(ValueError):
    """Nothing was made or contacted; `reason` is the stable code `peerhub explain download_refused` lists."""

    code = "download_refused"

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"download_refused {reason}: {message}")
        self.reason = reason


class _Failed(Exception):
    """One file was not saved. `detail` holds only fixed words, numbers and a host that matched the host form."""

    def __init__(self, reason: str, detail: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


# ---------------------------------------------------------------- the list


@dataclass(frozen=True)
class Item:
    n: int
    name: str  # with its number, so it is unique, never reserved and never a file that a program loads by itself
    url: str
    host: str
    target: str

    def result(self, status: str, **known: Any) -> dict[str, Any]:
        return {"n": self.n, "name": self.name, "url": self.url, "status": status, "reason": None, "detail": None,
                "final_host": None, "bytes": None, "sha256": None, **known}


def valid_host(text: str) -> bool:
    return len(text) <= 253 and re.fullmatch(_HOST, text, re.ASCII) is not None


def split_url(url: str) -> tuple[str, str] | None:
    """Host and request target of a URL in the accepted form, from one pattern: no second parser can read another host."""
    found = _URL.fullmatch(url.partition("#")[0])
    if found is None or not valid_host(found[1].lower()):
        return None
    return found[1].lower(), quote(found[2] or "/", safe=_ASCII)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise DownloadRefusal("request", "the peerhub-download block is not valid: a key is repeated")
    return dict(pairs)


def _item(n: int, raw: object) -> Item:
    def refuse(rule: str) -> DownloadRefusal:
        return DownloadRefusal("request", f"entry {n}: {rule}")

    entry = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    url, name = entry.get("url"), entry.get("name")
    if len(entry) != 2 or not isinstance(url, str) or not isinstance(name, str):
        raise refuse("must be an object with exactly the text fields url and name")
    parts = split_url(url)
    if parts is None:
        raise refuse("url must be https://HOST/... with a DNS name and no user, port, backslash, space or control character")
    if len("https://") + len(parts[0]) + len(parts[1]) > _URL_CHARS:
        raise refuse(f"url is longer than {_URL_CHARS} characters after encoding")
    numbered = f"{n:02d}-{name}"
    if not name or not plain_name(numbered):
        raise refuse("name may use only ASCII letters, digits, Hangul, space and ._()&,'-")
    if len(name) > _NAME_CHARS:
        raise refuse(f"name is longer than {_NAME_CHARS} characters")
    if "." not in name or name.rpartition(".")[2].lower() not in FILE_TYPES.split():
        raise refuse(f"name must end in one of: {FILE_TYPES}")
    return Item(n, numbered, url, *parts)


def read_request(reply: object) -> tuple[Item, ...]:
    """The files of the reply's one block, or DownloadRefusal `request` that never repeats text of the reply."""
    def invalid(rule: str) -> DownloadRefusal:
        return DownloadRefusal("request", f"the peerhub-download block is not valid: {rule}")

    lines = [line.rstrip(" \t\r") for line in reply.split("\n")] if isinstance(reply, str) else []
    starts = [index for index, line in enumerate(lines) if line == _FENCE]
    if len(starts) > 1:
        raise DownloadRefusal("request", f"the reply has {len(starts)} peerhub-download blocks; it must have one")
    if not starts or "```" not in lines[starts[0]:]:
        raise DownloadRefusal("request", "the reply has no complete peerhub-download block")
    assert isinstance(reply, str)
    first = starts[0] + 1
    text = "\n".join(reply.split("\n")[first:lines.index("```", first)])
    if len(text.encode("utf-8", "surrogatepass")) > _BLOCK_BYTES:
        raise invalid("it is larger than 64 KiB")
    try:
        found: object = json.loads(text, object_pairs_hook=_unique)
    except DownloadRefusal:
        raise
    except (ValueError, RecursionError):
        raise invalid("it is not JSON") from None
    entries = cast("list[object]", found) if isinstance(found, list) else []
    if not 1 <= len(entries) <= MAX_FILES:
        raise invalid(f"it must be a list of 1 to {MAX_FILES} files")
    return tuple(_item(n, raw) for n, raw in enumerate(entries, 1))


# ---------------------------------------------------------------- the folder


def read_roots(path: Path) -> tuple[str, ...]:
    """The folders the owner lists in the user configuration; there is no default."""
    def refuse(kind: str, why: str) -> DownloadRefusal:
        text = {"missing": "is missing", "unsafe": f"is not safe: {why}", "invalid": f"is not valid: {why}"}[kind]
        return DownloadRefusal("roots", f"{path} {text}; the owner lists folders in it: version = 1, roots = ['D:\\Refs']")

    try:
        data = read_protected(path, refuse, max_bytes=_ROOTS_BYTES)
    except OSError:
        raise refuse("unsafe", "it cannot be read") from None
    try:
        document = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise refuse("invalid", f"not valid UTF-8 TOML: {exc}") from None
    if unknown := sorted(set(document) - {"version", "roots"}):
        raise refuse("invalid", f"unknown key {unknown[0]!r}")
    if type(document.get("version")) is not int or document["version"] != 1:
        raise refuse("invalid", "version must be 1")
    listed: object = document.get("roots")
    items = cast("list[object]", listed) if isinstance(listed, list) else []
    roots = tuple(item for item in items if isinstance(item, str) and re.match(r"[A-Za-z]:[\\/]", item))
    if not roots or len(roots) != len(items):
        raise refuse("invalid", "roots must be a list of full local folder paths")
    return roots


def _approved(parent: Path, roots: Sequence[str]) -> bool:
    for root in roots:
        try:
            if parent.is_relative_to(plain_folder(root)):  # whole path parts, letter case ignored
                return True
        except ValueError:
            continue  # gone, a link, a short name or a drive root: it matches nothing
    return False


@contextmanager
def _new_folder(given: str, roots: Sequence[str], db: Path) -> Generator[Path]:
    """Make `given` and hold it. Its parent is held first, so that neither can be swapped for a link."""
    def refuse(why: str) -> DownloadRefusal:
        return DownloadRefusal("folder", f"{given} {why}")

    def not_plain(why: str) -> DownloadRefusal:
        return refuse(f"is not a plain local path: {why}")

    target, changed = Path(given), refuse("changed while it was made")
    if not plain_name(target.name) or target.name == "..":
        raise not_plain("its own name may use only ASCII letters, digits, Hangul, space and ._()&,'-")
    if len(str(target)) > _FOLDER_CHARS:
        raise not_plain(f"it is longer than {_FOLDER_CHARS} characters")
    parent = plain_folder(str(target.parent), not_plain)  # judged before it is opened: it could be on another computer
    with ExitStack() as holds:
        try:
            holds.enter_context(held(parent))
            parent = plain_folder(str(parent), not_plain)
            if not _approved(parent, roots):
                raise refuse(f"is not below an approved root ({', '.join(roots)})")
            if in_git_checkout(parent) or any(path_within(parent, kept) for _, kept in peerhub_folders(db)):
                raise refuse("is in a Git checkout, the store or the config folder")
            folder = parent / target.name
            try:
                os.mkdir(folder)
            except FileExistsError:
                raise refuse("already exists") from None
            except OSError:
                raise refuse("cannot be made") from None
            holds.enter_context(held(folder))
            entry = link_free_entry(folder)
            if (entry is None or not stat.S_ISDIR(entry.st_mode) or os.listdir(folder)
                    or os.path.normcase(os.path.realpath(folder, strict=True)) != os.path.normcase(folder)):
                raise changed
        except OSError:
            raise changed from None
        yield folder


# ---------------------------------------------------------------- the transfer (next commit: every file fails for now)


@dataclass
class _Run:
    """What all files of one run share."""
    hosts: frozenset[str]
    end: float
    bytes_left: int
    tls: ssl.SSLContext


def _lookup(host: str) -> list[str]:
    return []


def _connect(number: str, timeout: float) -> socket.socket:
    return socket.create_connection((number, 443), timeout)


def _tls_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=_CA_FILE)


def _left(end: float) -> float:
    left = end - time.monotonic()
    if left <= 0:
        raise _Failed("timeout")
    return min(_WAIT_SECONDS, left)


def _fetch(item: Item, out: BinaryIO, run: _Run) -> dict[str, Any]:
    raise _Failed("connect")


# ---------------------------------------------------------------- the files and the receipt


def _mark(part: Path) -> None:
    """Mark a file as from the internet, as browsers do; Windows programs can warn when it is opened."""
    with open(f"{part}:Zone.Identifier", "w", encoding="ascii", newline="") as stream:
        stream.write("[ZoneTransfer]\r\nZoneId=3\r\n")


def _removed(path: Path) -> bool:
    try:
        os.unlink(path)
    except OSError:
        return False
    return True


def _save(item: Item, folder: Path, run: _Run) -> dict[str, Any]:
    part, made = folder / f"{item.name}.part", False
    try:
        if run.bytes_left <= 0:
            raise _Failed("too_large")
        _left(run.end)
        try:
            with open(part, "xb") as out:
                made = True
                _mark(part)
                known = _fetch(item, out, run)
            os.rename(part, folder / item.name)  # on Windows it refuses an existing name
        except OSError:
            raise _Failed("write") from None
    except _Failed as failed:
        detail = failed.detail
        if made and not _removed(part):
            detail = f"{detail}, its .part file stays" if detail else "its .part file stays"
        return item.result("failed", reason=failed.reason, detail=detail)
    return item.result("saved", **known)


def _write_receipt(folder: Path, result: dict[str, Any]) -> None:
    """The last step: a run without a receipt did not finish."""
    part, made = folder / f"{RECEIPT_NAME}.part", False
    try:
        with open(part, "x", encoding="utf-8", newline="\n") as out:
            made = True
            out.write(json.dumps(result) + "\n")
        os.rename(part, folder / RECEIPT_NAME)
    except OSError:
        result["receipt"] = None
        if made:
            _removed(part)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _result(status: str, ids: dict[str, str], hosts: Sequence[str], files: list[dict[str, Any]], **known: Any) -> dict[str, Any]:
    return {"schema_version": 1, "status": status, **ids, "to": None, "roots_file": None, "hosts": list(hosts),
            "receipt": None, "started_at": None, "finished_at": None, **known, "files": files}


def preview(reply: object, ids: dict[str, str]) -> dict[str, Any]:
    """The list and its hosts. Nothing is contacted or written."""
    items = read_request(reply)
    return _result("listed", ids, list(dict.fromkeys(item.host for item in items)), [item.result("listed") for item in items])


def require_supported() -> None:
    if not SUPPORTED:
        raise DownloadRefusal("unsupported_platform", "saving works on Windows only; without --to the list is shown")


def save(reply: object, ids: dict[str, str], *, to: str, hosts: Sequence[str], db: Path) -> dict[str, Any]:
    """Save every listed file in the new folder `to`, or raise DownloadRefusal before a server is contacted."""
    require_supported()
    items = read_request(reply)
    if missing := [host for host in dict.fromkeys(item.host for item in items) if host not in hosts]:
        raise DownloadRefusal("host", f"the list needs {', '.join(missing)}; name each with --host if you trust it")
    roots_file, tls = config_home() / ROOTS_NAME, _tls_context()
    with _new_folder(to, read_roots(roots_file), db) as folder:
        started = _now()
        run = _Run(frozenset(hosts), time.monotonic() + _RUN_SECONDS, _RUN_BYTES, tls)
        files = [_save(item, folder, run) for item in items]
        saved = sum(item["status"] == "saved" for item in files)
        status = "saved" if saved == len(files) else "partial" if saved else "failed"
        result = _result(status, ids, hosts, files, to=str(folder), roots_file=str(roots_file), receipt=RECEIPT_NAME,
                         started_at=started, finished_at=_now())
        _write_receipt(folder, result)
    return result
