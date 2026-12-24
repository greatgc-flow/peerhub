"""Save the files a verified peer reply lists (#987, `peerhub download`).

A model that read the web wrote the list, so nothing in it is trusted. The whole list is checked first, the owner's
file names the folders, the caller names the hosts, and the files go into a new folder that is held open while they are
written. Saving is Windows only: the hold (`exclusive_root.held`) is a Windows mechanism. Saved files are never opened."""
from __future__ import annotations

import hashlib
import email.errors
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Generator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, cast
from urllib.parse import quote, urljoin

from peerhub._model_config import config_home
from peerhub.extensions.adapters.exclusive_root import held, in_git_checkout, link_free_entry
from peerhub.extensions.adapters import low_integrity
from peerhub.extensions.adapters.read_dirs import path_within, peerhub_folders, plain_folder, plain_name

SUPPORTED = sys.platform == "win32"
ROOTS_NAME = "download-roots.toml"
RECEIPT_NAME = "00-receipt.json"
FILE_TYPES = ("pdf hwp hwpx doc docx xls xlsx ppt pptx odt ods odp rtf epub txt md csv tsv json xml html zip gz png jpg "
              "jpeg gif webp tif tiff")
MAX_FILES = 20
_FENCE = "```peerhub-download"
_PART_STAYS = "its .part file stays"
_BLOCK_BYTES = 64 << 10
_URL_CHARS = 2048
_NAME_CHARS = 80
_FOLDER_CHARS = 150  # the longest file, with `.part:Zone.Identifier`, then has 255
_ROOTS_BYTES = 256 << 10
_FILE_BYTES, _RUN_BYTES = 100 << 20, 500 << 20
_FILE_SECONDS, _RUN_SECONDS, _WAIT_SECONDS = 300, 900, 30
_REDIRECTS = 5
_CA_FILE: str | None = None  # test seam; None: the certificates this computer trusts

_HOST = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
# The scheme and host are matched as ASCII: without that, letter case alone turns other letters into `s` or `k`.
_URL = re.compile(rf"(?ai:https://({_HOST}))(/[^\s\\\x00-\x20\x7f-\x9f\ud800-\udfff]*)?")
_ASCII = "".join(map(chr, range(0x21, 0x7f)))
# Possessive and atomic: a server chooses these bytes, and with plain repeats a row of comments takes exponential time.
_HTML = re.compile(rb"(?:\xef\xbb\xbf)?\s*+(?:<\?xml[^>]*+>\s*+)?(?><!--.*?-->\s*+)*+<(?:!doctype\s+html|html)[\s>]",
                   re.I | re.S)


class DownloadRefusal(ValueError):
    """A refusal before any server is contacted. `reason` is the stable code listed by `explain download_refused`."""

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
        origin = {"url": self.url} if status == "listed" else {"host": self.host}
        return {"n": self.n, "name": self.name, **origin, "status": status, "reason": None, "detail": None,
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

    lines = reply.split("\n") if isinstance(reply, str) else []
    starts = [index for index, line in enumerate(lines) if line.rstrip(" \t\r") == _FENCE]
    if len(starts) > 1:
        raise DownloadRefusal("request", f"the reply has {len(starts)} peerhub-download blocks; it must have one")
    first = starts[0] + 1 if starts else len(lines)
    last = next((index for index in range(first, len(lines)) if lines[index].rstrip(" \t\r") == "```"), None)
    if last is None:
        raise DownloadRefusal("request", "the reply has no complete peerhub-download block")
    text = "\n".join(lines[first:last])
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
        form = "; the owner lists folders in it: version = 1, roots = ['D:\\Refs']"
        return DownloadRefusal("roots", {
            "missing": f"{path} is missing{form}", "invalid": f"{path} is not valid: {why}{form}",
            "unsafe": f"{path} is not safe: {why}", "writable": f"the roots file is not safe: {why}"}[kind])

    try:
        data = low_integrity.read_protected(path, refuse, max_bytes=_ROOTS_BYTES)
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

    def bad_parent(why: str) -> DownloadRefusal:
        return refuse(f"has an invalid parent: {why}")

    target, changed = Path(given), refuse("changed while it was made")
    if not plain_name(target.name) or target.name == "..":
        raise not_plain("its own name may use only ASCII letters, digits, Hangul, space and ._()&,'-")
    if len(str(target)) > _FOLDER_CHARS:
        raise not_plain(f"it is longer than {_FOLDER_CHARS} characters")
    parent = plain_folder(str(target.parent), bad_parent)  # judged before it is opened: it could be on another computer
    with ExitStack() as holds:
        try:
            holds.enter_context(held(parent))
            parent = plain_folder(str(parent), bad_parent)
            if not _approved(parent, roots):
                raise refuse(f"is not below an approved root ({', '.join(roots)})")
            if in_git_checkout(parent) or any(path_within(parent, kept) for _, kept in peerhub_folders(db)):
                raise refuse("is in a Git checkout, the store or the config folder")
            folder = parent / target.name
            try:
                low_integrity.create_private_dir(folder, low=False)
            except FileExistsError:
                raise refuse("already exists") from None
            except OSError:
                raise refuse("cannot be made") from None
            created = folder.lstat()
            holds.enter_context(held(folder))
            entry = link_free_entry(folder)
            if (entry is None or not stat.S_ISDIR(entry.st_mode) or not os.path.samestat(created, entry)
                    or not low_integrity.is_private_dir(folder, low=False)
                    or low_integrity.untrusted_writers(folder) or os.listdir(folder)
                    or os.path.normcase(os.path.realpath(folder, strict=True)) != os.path.normcase(folder)):
                raise changed
        except OSError:
            raise changed from None
        yield folder


# ---------------------------------------------------------------- the transfer


@dataclass
class _Run:
    """What all files of one run share."""
    hosts: frozenset[str]
    end: float
    bytes_left: int
    tls: ssl.SSLContext


def _lookup(host: str) -> list[str]:
    return [str(place[0]) for _, _, _, _, place in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            if len(place) == 2 or (len(place) == 4 and not place[3])]


def _connect(number: str, timeout: float) -> socket.socket:
    address = ipaddress.ip_address(number)
    if isinstance(address, ipaddress.IPv6Address):
        if address.scope_id is not None:
            raise OSError("scoped address")
        family, place = socket.AF_INET6, (str(address), 443, 0, 0)
    else:
        family, place = socket.AF_INET, (str(address), 443)
    channel = socket.socket(family, socket.SOCK_STREAM)
    try:
        channel.settimeout(timeout)
        channel.connect(place)
        peer = channel.getpeername()
        if ipaddress.ip_address(peer[0]) != address or (len(peer) == 4 and peer[3]):
            raise OSError("peer address differs from the checked address")
    except BaseException:
        channel.close()
        raise
    return channel


def _tls_context() -> ssl.SSLContext:
    # Mirror the server-auth defaults without create_default_context's SSLKEYLOGFILE side effect.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if sys.version_info >= (3, 13):
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    if _CA_FILE is None:
        context.load_default_certs()
    else:
        context.load_verify_locations(cafile=_CA_FILE)
    return context


def _public(number: str) -> bool:
    try:
        address = ipaddress.ip_address(number)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):  # global unicast only: no mapped, 6to4 or Teredo form
        return (address.scope_id is None and address in ipaddress.IPv6Network("2000::/3") and address.is_global
                and address.sixtofour is None and address.teredo is None)
    return address.is_global and not address.is_multicast


def _left(end: float) -> float:
    """How long the next wait may last."""
    left = end - time.monotonic()
    if left <= 0:
        raise _Failed("timeout")
    return min(_WAIT_SECONDS, left)


def _address(host: str, end: float) -> str:
    """The first public number of the host. The connection goes to this number, so no later answer can change it."""
    answers: list[list[str]] = []

    def look() -> None:
        try:
            answers.append(_lookup(host))
        except (OSError, UnicodeError):
            answers.append([])

    wait = _left(end)
    lookup_end = time.monotonic() + wait
    # The resolver has no cancellation API. A timed-out lookup thread can outlive the run.
    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    thread.join(wait)
    if not answers or time.monotonic() >= min(end, lookup_end):
        raise _Failed("timeout")
    for number in answers[0]:
        if _public(number):
            return number
    raise _Failed("address")


_BROKEN_HEADERS = (email.errors.MissingHeaderBodySeparatorDefect, email.errors.FirstHeaderLineIsContinuationDefect,
                   email.errors.MisplacedEnvelopeHeaderDefect, email.errors.InvalidHeaderDefect)


class _Response(http.client.HTTPResponse):
    def _chunk_line(self) -> bytes:
        assert self.fp is not None
        line = self.fp.readline(1 << 16)
        if not line.endswith(b"\r\n"):
            raise http.client.IncompleteRead(b"")
        return line[:-2]

    def _get_chunk_left(self) -> int | None:
        # http.client discards two bytes after each chunk without checking the delimiter.
        if self.chunk_left:
            return self.chunk_left
        assert self.fp is not None
        if self.chunk_left == 0 and self.fp.read(2) != b"\r\n":
            raise http.client.IncompleteRead(b"")
        size = self._chunk_line().partition(b";")[0].rstrip(b" \t")
        if not re.fullmatch(rb"[0-9A-Fa-f]+", size):
            raise http.client.IncompleteRead(b"")
        self.chunk_left = int(size, 16)
        if self.chunk_left == 0:
            while self._chunk_line():
                pass
            self.close()
            self.chunk_left = None
        return self.chunk_left


def _check_framing(answer: http.client.HTTPResponse) -> None:
    # The parser drops what it cannot read, a length after a broken line included, and only notes it here.
    if any(isinstance(defect, _BROKEN_HEADERS) for defect in answer.headers.defects):
        raise _Failed("incomplete")
    lengths = answer.headers.get_all("Content-Length", [])
    codings = answer.headers.get_all("Transfer-Encoding", [])
    if (len(lengths) > 1
            or (lengths and (codings or answer.length is None or not re.fullmatch(r"[0-9]+", lengths[0].strip(" \t"))))
            or (codings and [coding.strip(" \t").lower() for coding in codings] != ["chunked"])):
        raise _Failed("incomplete")
    if codings:
        answer.chunked, answer.chunk_left, answer.length = True, None, None


@contextmanager
def _answer(run: _Run, host: str, target: str, end: float) -> Generator[tuple[http.client.HTTPResponse, Callable[[], None]]]:
    """The server's answer to one GET, and a function to call before each read. An error while it is open becomes the
    file's reason; past the time limit that is always `timeout`."""
    number = _address(host, end)
    late = threading.Event()
    reason, detail = "connect", None
    connection = http.client.HTTPSConnection(host, context=run.tls)
    connection.response_class = _Response
    connection.auto_open = 0  # never a connection by name
    timer: threading.Timer | None = None
    try:
        # A connection cut without the TLS goodbye is an error: a body without a length would look complete.
        channel = run.tls.wrap_socket(_connect(number, _left(end)), server_hostname=host, do_handshake_on_connect=False,
                                      suppress_ragged_eofs=False)
        connection.sock = channel

        def expire() -> None:  # the waits below restart with every byte; this does not
            late.set()
            try:
                socket.socket.shutdown(channel, socket.SHUT_RDWR)
            except OSError:
                pass

        def before_read() -> None:
            if channel.fileno() >= 0:
                channel.settimeout(_left(end))

        timer = threading.Timer(max(end - time.monotonic(), 0), expire)
        timer.daemon = True
        timer.start()
        reason = "tls"
        before_read()
        channel.do_handshake()
        reason = "incomplete"
        before_read()
        connection.request("GET", target, headers={"Accept": "*/*", "Accept-Encoding": "identity", "Connection": "close",
                                                   "User-Agent": "peerhub"})
        before_read()
        answer = connection.getresponse()
        try:
            _check_framing(answer)
            yield answer, before_read
        finally:
            answer.close()
        if late.is_set():
            raise _Failed("timeout")
        _left(end)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if late.is_set() or isinstance(exc, TimeoutError) or time.monotonic() >= end:
            raise _Failed("timeout") from None
        if isinstance(exc, ssl.SSLCertVerificationError):
            detail = "certificate"
        raise _Failed(reason, detail) from None
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def _next_place(host: str, target: str, answer: http.client.HTTPResponse, run: _Run) -> tuple[str, str]:
    """Where a redirect leads. It is judged before its host is looked up."""
    place = quote((answer.getheader("Location") or "").encode("latin-1", "replace"), safe=_ASCII)
    try:
        parts = split_url(urljoin(f"https://{host}{target}", place)) if place else None
    except ValueError:
        parts = None
    if parts is None or len("https://") + len(parts[0]) + len(parts[1]) > _URL_CHARS:
        raise _Failed("redirect", "invalid")
    if parts[0] not in run.hosts:
        raise _Failed("redirect", parts[0])
    return parts


def _receive(answer: http.client.HTTPResponse, before_read: Callable[[], None], out: BinaryIO, run: _Run, *,
             html: bool) -> tuple[int, str]:
    if answer.status != 200:
        raise _Failed("status", str(answer.status))
    if (answer.getheader("Content-Encoding") or "identity").lower() != "identity":
        raise _Failed("encoding")
    limit, announced = min(_FILE_BYTES, run.bytes_left), answer.length
    if announced is not None and announced > limit:
        raise _Failed("too_large")
    size, digest, head = 0, hashlib.sha256(), b""
    while True:
        before_read()
        chunk = answer.read1(min(1 << 16, limit - size + 1))
        if not chunk:
            break
        size += len(chunk)
        run.bytes_left -= len(chunk)
        if size > limit:
            raise _Failed("too_large")
        head += chunk[:max(1024 - len(head), 0)]
        digest.update(chunk)
        try:
            out.write(chunk)
        except OSError:
            raise _Failed("write") from None
    if announced is not None and size != announced:
        raise _Failed("incomplete", f"{size} of {announced} bytes")
    if not html and _HTML.match(head):
        raise _Failed("html")
    return size, digest.hexdigest()


def _fetch(item: Item, out: BinaryIO, run: _Run, end: float) -> dict[str, Any]:
    host, target = item.host, item.target
    for _ in range(_REDIRECTS + 1):
        with _answer(run, host, target, end) as (answer, before_read):
            if answer.status not in (301, 302, 303, 307, 308):
                size, digest = _receive(answer, before_read, out, run, html=item.name.lower().endswith(".html"))
                return {"final_host": host, "bytes": size, "sha256": digest}
            host, target = _next_place(host, target, answer, run)
    raise _Failed("redirect", f"more than {_REDIRECTS}")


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
        end = min(time.monotonic() + _FILE_SECONDS, run.end)
        _left(end)
        try:
            with open(part, "xb") as out:
                made = True
                _mark(part)
                known = _fetch(item, out, run, end)
            _left(end)
            os.rename(part, folder / item.name)  # on Windows it refuses an existing name
        except OSError:
            raise _Failed("write") from None
    except _Failed as failed:
        detail = failed.detail
        if made and not _removed(part):
            detail = f"{detail}, {_PART_STAYS}" if detail else _PART_STAYS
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
        if made and not _removed(part):
            result["receipt_detail"] = f"{part.name} stays"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _result(status: str, ids: dict[str, str], hosts: Sequence[str], files: list[dict[str, Any]], **known: Any) -> dict[str, Any]:
    return {"schema_version": 1, "status": status, **ids, "to": None, "roots_file": None, "hosts": list(hosts),
            "receipt": None, "receipt_detail": None, "started_at": None, "finished_at": None, **known, "files": files}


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
